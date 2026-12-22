import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from azure.core.exceptions import ResourceModifiedError, ResourceNotFoundError

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "mcp_server"), str(ROOT / "deploy/azure")]
os.environ.update(MCP_HOST="example.org", AZURE_CLIENT_ID="test",
                  HISTORY_URL="https://example.blob.core.windows.net/history",
                  STUDIO_URL="https://example.org", STUDIO_AUDIENCE="studio",
                  TENANT_ID="tenant", API_ID="api", CLIENT_IDS="codex,claude",
                  OWNER_ID="owner", CREATOR_IDS="guest", TRANSFER_ID="transfer", ADMIN_ID="admin")


class MemoryBlob:
    def __init__(self):
        self.data = None
        self.etag = 0

    def download_blob(self):
        if self.data is None:
            raise ResourceNotFoundError("No policy")
        data = self.data
        return SimpleNamespace(readall=lambda: data, properties=SimpleNamespace(etag=self.etag))

    def upload_blob(self, data, overwrite, etag=None, match_condition=None):
        if self.data and (not overwrite or not match_condition or etag != self.etag):
            raise ResourceModifiedError("Race")
        self.etag += 1
        self.data = data


@pytest.fixture
def memory_blob():
    return MemoryBlob()
