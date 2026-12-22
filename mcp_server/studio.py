"""ComfyUI API and private Azure storage for the shared studio."""
import hashlib
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import quote

import httpx
from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError
from azure.identity import ManagedIdentityCredential
from azure.storage.blob import ContainerClient
from mcp.server.fastmcp.exceptions import ToolError

from validation import validate


class JobNotFound(ToolError):
    pass


class JobRejected(ToolError):
    pass


def path_key(path):
    parts = path.split("/")
    # ComfyUI routes a POST containing /move/ to a file rename handler.
    if (len(path) > 220 or not path.endswith(".json") or "move" in path.casefold().split("/") or any(
        not re.fullmatch(r"[\w()-][\w. ()-]*", part) or part.endswith((" ", "."))
        for part in parts
    )):
        raise ToolError("Use a relative .json workflow path with letters, numbers, spaces, dots, (), - or _.")
    return hashlib.sha256(path.casefold().encode()).hexdigest()


def protected(path):
    return path.casefold().startswith("foundry-") or path.casefold() == "azure-smoke-test.json"


def revision(graph):
    data = json.dumps(graph, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(data.encode()).hexdigest()


class Studio:
    def __init__(self):
        self.identity = ManagedIdentityCredential(client_id=os.environ["AZURE_CLIENT_ID"])
        self.history = ContainerClient.from_container_url(
            os.environ["HISTORY_URL"], credential=self.identity, retry_total=1)
        self.client = httpx.Client(base_url=os.environ["STUDIO_URL"], timeout=10, trust_env=False)
        self.scope = os.environ["STUDIO_AUDIENCE"] + "/.default"
        self.lock = threading.Lock()
        self.expiry = 0

    def request(self, route, graph=None, **params):
        token = self.identity.get_token(self.scope)
        response = self.client.request("GET" if graph is None else "POST", route,
                                       headers={"Authorization": "Bearer " + token.token},
                                       params=params, json=graph)
        if response.status_code == 409:
            raise ToolError("Workflow already exists. Read its revision or choose a different name.")
        if response.status_code == 404:
            if route.startswith("/api/jobs/"):
                raise JobNotFound("Job not found in studio history.")
            raise ToolError("Workflow not found.")
        if route == "/prompt" and response.status_code == 400:
            invalid = response.json().get("node_errors", {})
            ids = ", ".join(str(n) for n in invalid if str(n).isdigit())
            raise JobRejected(f"ComfyUI rejected the graph. Check nodes {ids or 'and inputs'} and preview again.")
        if response.status_code != 200 or response.headers.get("location"):
            raise ToolError(f"Studio returned HTTP {response.status_code}.")
        return response.json()

    def schemas(self):
        with self.lock:
            if time.monotonic() >= self.expiry:
                self.nodes = self.request("/object_info")
                self.expiry = time.monotonic() + 60
            return self.nodes

    def paths(self):
        return self.request("/userdata", dir="workflows", recurse="true")

    def read(self, path):
        path_key(path)
        graph = self.request("/userdata/workflows/" + quote(path))
        return {"path": path, "revision": revision(graph), "protected": protected(path), "workflow": graph}

    def snapshot(self, key, graph, operation, oid):
        timestamp = datetime.now(timezone.utc)
        version = timestamp.strftime("%Y%m%dT%H%M%S%f") + "-" + uuid.uuid4().hex
        info = {"version": version, "revision": revision(graph), "actor": oid, "operation": operation}
        self.history.upload_blob(key + "/" + version, json.dumps(graph).encode(), metadata=info, overwrite=False)
        return info

    def versions(self, path):
        entries = self.history.list_blobs(name_starts_with=path_key(path) + "/", include=["metadata"])
        return sorted([b.metadata for b in entries], key=lambda item: item["version"], reverse=True)

    def historical(self, path, version):
        if not re.fullmatch(r"[0-9]{8}T[0-9]{12}-[0-9a-f]{32}", version):
            raise ToolError("Invalid version identifier.")
        try:
            blob = self.history.download_blob(path_key(path) + "/" + version)
            return json.loads(blob.readall())
        except ResourceNotFoundError:
            raise ToolError("Snapshot not found for this workflow.") from None

    def save(self, path, graph, oid, operation, expected=None):
        key = path_key(path)
        if protected(path):
            raise ToolError("Starter names are reserved. Duplicate to a different path.")
        errors = validate(graph, self.schemas())
        if errors:
            raise ToolError("Invalid workflow: " + " | ".join(errors))
        lock = self.history.get_blob_client("locks/" + key)
        try:
            lock.upload_blob(b"", overwrite=False)
        except ResourceExistsError:
            pass
        with lock.acquire_lease(lease_duration=60):
            if expected is not None:
                current = self.read(path)
                if current["revision"] != expected:
                    raise ToolError("Revision conflict. Read the current workflow and reapply changes.")
                self.snapshot(key, current["workflow"], "before_" + operation, oid)
            self.request("/userdata/workflows/" + quote(path), graph, overwrite=expected is not None)
            try:
                info = self.snapshot(key, graph, operation, oid)
            except Exception as exc:
                raise ToolError("Saved in ComfyUI but history write failed. Re-read before retrying.") from exc
            return {"path": path, **info}
