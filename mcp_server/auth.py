"""Tenant-specific delegated access for stateless Streamable HTTP."""
from contextvars import ContextVar
from pathlib import Path

import jwt
from azure.core.exceptions import ResourceNotFoundError
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse

from governance import Conflict

actor = ContextVar("actor")


class Entra:
    def __init__(self, app, settings, governance):
        self.app = app
        self.governance = governance
        self.admin_id = settings["ADMIN_ID"]
        self.tenant = settings["TENANT_ID"]
        self.audience = settings["API_ID"]
        self.clients = set(settings["CLIENT_IDS"].split(","))
        self.transfer_id = settings.get("TRANSFER_ID")
        self.roles = {oid.strip(): "Creator" for oid in settings["CREATOR_IDS"].split(",") if oid.strip()}
        self.roles[settings["OWNER_ID"]] = "Owner"
        self.origin = "https://" + settings["MCP_HOST"]
        self.base = "https://login.microsoftonline.com/" + self.tenant
        self.keys = jwt.PyJWKClient(self.base + "/discovery/v2.0/keys", timeout=5)
        self.scope = self.origin + "/mcp/mcp.access"
        self.metadata = "/.well-known/oauth-protected-resource"

    def verify(self, token, admin=False):
        key = self.keys.get_signing_key_from_jwt(token)
        claims = jwt.decode(token, key.key, algorithms=["RS256"], audience=self.audience,
                            issuer=self.base + "/v2.0", options={"require": [
                                "exp", "nbf", "tid", "oid", "azp", "ver", "scp"]})
        if claims["tid"] != self.tenant or claims["ver"] != "2.0":
            raise jwt.InvalidTokenError()
        oid = claims["oid"]
        if admin:
            if (claims["azp"] == self.admin_id and oid == self.governance.owner
                    and "governance.manage" in claims["scp"].split()):
                return {"object_id": oid, "role": "Owner"}
            return None
        if (not oid or oid not in self.roles or not claims["azp"]
                or claims["azp"] not in self.clients | {self.transfer_id}
                or "mcp.access" not in claims["scp"].split()):
            return None
        return {"object_id": oid, "role": self.roles[oid], "tenant": self.tenant,
                "media_only": claims["azp"] == self.transfer_id}

    async def admin(self, request):
        path = request.url.path
        if request.method == "GET":
            if path == "/admin/":
                return RedirectResponse("/admin")
            if path == "/admin/config":
                return JSONResponse({"clientId": self.admin_id, "authority": self.base,
                                     "scope": self.origin + "/mcp/governance.manage"})
            name = {"/admin": "index.html", "/admin/app.css": "app.css", "/admin/app.js": "app.js",
                    "/admin/msal.js": "msal.js"}.get(path)
            if name:
                return FileResponse(Path(__file__).parent / "dashboard" / name)
        if path != "/admin/api":
            return JSONResponse({}, 404)
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        try:
            if scheme.lower() != "bearer" or not token:
                raise jwt.InvalidTokenError()
            if not await run_in_threadpool(self.verify, token, True):
                return JSONResponse({"error": "Studio owner access required."}, 403)
        except jwt.PyJWTError:
            return JSONResponse({"error": "Sign in again."}, 401)
        try:
            if request.method == "POST":
                if request.headers.get("origin") != self.origin:
                    return JSONResponse({}, 403)
                data = await request.json()
                if data["action"] == "initialize":
                    await run_in_threadpool(self.governance.initialize)
                elif data["action"] == "save":
                    await run_in_threadpool(self.governance.save, data["revision"], data["policy"])
                elif data["action"] == "review":
                    await run_in_threadpool(self.governance.decide, data["id"], data["decision"])
                else:
                    raise ValueError()
            elif request.method != "GET":
                return JSONResponse({}, 405)
            return JSONResponse(await run_in_threadpool(self.governance.dashboard))
        except (ValueError, TypeError, KeyError):
            return JSONResponse({"error": "Invalid policy or request."}, 400)
        except Conflict as exc:
            return JSONResponse({"error": str(exc)}, 409)
        except ResourceNotFoundError:
            return JSONResponse({"error": "Policy missing. Studio tools are locked.", "missing": True}, 503)
        except Exception:
            return JSONResponse({"error": "Policy store unavailable. Refresh before retrying."}, 503)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope, receive)
        if scope["path"] == "/admin" or scope["path"].startswith("/admin/"):
            response = await self.admin(request)
            response.headers.update({
                "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer", "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                    "connect-src 'self' https://login.microsoftonline.com; frame-src https://login.microsoftonline.com; "
                    "frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
            })
        elif scope["path"] in (self.metadata, self.metadata + "/mcp") and request.method == "GET":
            response = JSONResponse({
                "resource": self.origin + "/mcp",
                "authorization_servers": [self.base + "/oauth21/2026-08"],
                "scopes_supported": [self.scope], "bearer_methods_supported": ["header"],
            })
        elif scope["path"] != "/mcp":
            response = JSONResponse({"error": "not_found"}, 404)
        else:
            scheme, _, token = request.headers.get("authorization", "").partition(" ")
            try:
                if scheme.lower() != "bearer" or not token:
                    raise jwt.InvalidTokenError()
                user = await run_in_threadpool(self.verify, token)
            except jwt.PyJWTError:
                challenge = f'Bearer resource_metadata="{self.origin}{self.metadata}/mcp", scope="{self.scope}"'
                response = JSONResponse({"error": "unauthorized"}, 401, {"WWW-Authenticate": challenge})
            else:
                if user:
                    reset = actor.set(user)
                    try:
                        return await self.app(scope, receive, send)
                    finally:
                        actor.reset(reset)
                response = JSONResponse({"error": "forbidden"}, 403)
        await response(scope, receive, send)
