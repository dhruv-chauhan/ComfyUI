import json
import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from server import app

key = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def token(**overrides):
    now = int(time.time())
    claims = dict(iss=app.base + "/v2.0", aud="api", oid="owner", tid="tenant",
                  ver="2.0", scp="mcp.access", azp="codex", nbf=now - 1, exp=now + 300)
    return jwt.encode({**claims, **overrides}, key, algorithm="RS256")


@pytest.fixture(scope="module")
def client():
    app.keys.get_signing_key_from_jwt = lambda _: SimpleNamespace(key=key.public_key())
    with TestClient(app, base_url=app.origin, headers={"accept": "application/json, text/event-stream"}) as c:
        yield c


def call(client, **overrides):
    return client.post("/mcp", headers={"Authorization": "Bearer " + token(**overrides)},
                       json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": "whoami", "arguments": {}}})


def test_protected_resource(client):
    res = client.post("/mcp")
    assert res.status_code == 401
    assert app.metadata in res.headers["www-authenticate"]
    assert client.get(app.metadata + "/mcp").json()["resource"] == app.origin + "/mcp"
    assert client.get("/prompt").status_code == 404


def test_actor_is_per_request(client):
    def role(response):
        return json.loads(response.json()["result"]["content"][0]["text"])["role"]

    assert role(call(client)) == "Owner"
    assert role(call(client, oid="guest", azp="claude")) == "Creator"


def test_transfer_restriction(client):
    response = client.post("/mcp", headers={"Authorization": "Bearer " + token(azp="transfer")},
                           json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": "list_workflows", "arguments": {}}})
    result = response.json()["result"]
    assert result["isError"] and "restricted" in result["content"][0]["text"]


@pytest.mark.parametrize("kwargs,status", [
    ({"tid": "other"}, 401), ({"aud": "other"}, 401), ({"iss": "other"}, 401),
    ({"exp": 1}, 401), ({"scp": "other"}, 403), ({"oid": "other"}, 403), ({"azp": "other"}, 403)])
def test_reject(client, kwargs, status):
    assert call(client, **kwargs).status_code == status
