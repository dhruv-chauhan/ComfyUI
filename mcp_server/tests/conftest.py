import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "mcp_server"), str(ROOT / "deploy/azure")]
os.environ.update(MCP_HOST="example.org", AZURE_CLIENT_ID="test",
                  HISTORY_URL="https://example.blob.core.windows.net/history",
                  STUDIO_URL="https://example.org", STUDIO_AUDIENCE="studio",
                  TENANT_ID="tenant", API_ID="api", CLIENT_IDS="codex,claude",
                  OWNER_ID="owner", CREATOR_IDS="guest", TRANSFER_ID="transfer")
