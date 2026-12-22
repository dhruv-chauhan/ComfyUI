"""Tenant-specific delegated access for stateless Streamable HTTP."""
from contextvars import ContextVar

import jwt
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse

actor = ContextVar("actor")


class Entra:
    def __init__(self, app, settings):
        self.app = app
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

    def verify(self, token):
        key = self.keys.get_signing_key_from_jwt(token)
        claims = jwt.decode(token, key.key, algorithms=["RS256"], audience=self.audience,
                            issuer=self.base + "/v2.0", options={"require": [
                                "exp", "nbf", "tid", "oid", "azp", "ver", "scp"]})
        if claims["tid"] != self.tenant or claims["ver"] != "2.0":
            raise jwt.InvalidTokenError()
        oid = claims["oid"]
        if (not oid or oid not in self.roles or not claims["azp"]
                or claims["azp"] not in self.clients | {self.transfer_id}
                or "mcp.access" not in claims["scp"].split()):
            return None
        return {"object_id": oid, "role": self.roles[oid], "tenant": self.tenant,
                "media_only": claims["azp"] == self.transfer_id}

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        if scope["path"] in (self.metadata, self.metadata + "/mcp") and request.method == "GET":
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
