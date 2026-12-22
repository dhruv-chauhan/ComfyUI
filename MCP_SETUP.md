# Author shared Foundry workflows from Codex or Claude Code

The remote MCP server edits **saved ComfyUI workflow files**. You and your teammates see the same files. Save browser drafts first. Close the workflow while an agent edits it, then refresh the workflow list and reopen the saved file. MCP changes do not update an open canvas.

## Connect an existing studio

Get the HTTPS URL ending in `/mcp` and the two **public** client IDs from the studio operator. Each person runs one of the following on their own computer and signs in with their own Microsoft account. An external teammate must accept the guest invitation and use the identity invited into the studio tenant. No subscription credentials, API keys or client secrets are needed.

**[Codex](https://learn.chatgpt.com/docs/extend/mcp)**

```bash
codex mcp add comfyui --url "$MCP_URL" --oauth-client-id "$CODEX_CLIENT_ID"
# If the server is already configured and needs a fresh sign-in
codex mcp login comfyui
```

The first command starts sign-in automatically on recent releases. Start a fresh session after adding the server. Use a CLI version that lists `--oauth-client-id` under `codex mcp add --help`. The server advertises its own resource through OAuth discovery.

**[Claude Code](https://code.claude.com/docs/en/mcp)**

```bash
claude mcp add --transport http --scope user --client-id "$CLAUDE_CLIENT_ID" \
  --callback-port 8765 comfyui "$MCP_URL"
claude mcp login comfyui
```

Alternatively open `/mcp` in Claude Code, select **comfyui** and authenticate. Keep port 8765 free. Use a release with the localhost callback.

### Verify the connection

Ask your agent to do the following.

> Call comfyui whoami and list_foundry_models. Show my studio role and the installed video nodes. Do not change any files.

Then try a first edit with a unique filename.

> Duplicate foundry-kling-first-video.json to Team/Sunrise-01.json. Read the copy, change only its prompt to a wide shot of a lighthouse at dawn, validate it, and save with the revision you read. Show the saved path and version. Do not run it.

If the target already exists, choose another name or deliberately edit the current file. On conflict, read the new revision, review what changed, then reapply the requested edits. Review the result in the studio before manually running any paid generation.

| Tools | Behavior |
| --- | --- |
| `whoami` | Verify the tenant, tenant-local user object ID and role |
| `list_foundry_models`, `list_nodes`, `get_node_schema` | Discover installed nodes and their input definitions, including Foundry widget order. Use an empty search to page through all types. Model names reflect the fork's defaults, not deployment health. |
| `list_workflows`, `get_workflow` | Find shared editor files and read a graph with its content revision |
| `validate_workflow` | Check the starter format, installed node types, link consistency and Foundry widget values without submitting anything |
| `duplicate_workflow`, `create_workflow` | Create an unused relative JSON path |
| `update_workflow` | Replace a complete graph using `expected_revision` |
| `list_workflow_versions`, `get_workflow_version`, `restore_workflow` | Inspect snapshots and restore one to the same file using its current revision |

MCP writes support the studio's version 0.4 editor JSON up to 1 MiB, including nested paths such as `Team/Shot 01.json`. Use letters, digits, spaces, underscores, parentheses, dots and hyphens. Avoid hidden files and folders named `move`. Root names beginning with `foundry-` and the smoke test are reserved. Static checks cannot guarantee runtime validity, asset availability or support for every custom widget, dynamic socket or frontend-only node. There are no queue, execution, delete, asset transfer or arbitrary HTTP tools.

## Deploy alongside the Azure studio

Run from the repository root after [studio setup](INSTRUCTIONS.md). The operator needs Azure access to the existing resource group, registry builds, role assignments and Entra application registration. Check the active tenant and subscription. Use the private bootstrap state from that studio. This example targets public Azure and the standard `comfyui-dev` deployment.

```bash
set -euo pipefail
umask 077
STUDIO=/private/path/to/.state.json
MCP_STATE=/private/path/to/mcp-entra.json
TENANT=$(az account show --query tenantId -o tsv)
OWNER=$(az ad signed-in-user show --query id -o tsv)  # if the operator is the intended owner
MCP_URL=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["url"].rstrip("/").replace("https://comfyui-dev.", "https://comfyui-mcp.")+"/mcp")' "$STUDIO")
python3 deploy/azure/mcp_entra.py --url "$MCP_URL" --tenant "$TENANT" --state "$MCP_STATE"
python3 deploy/azure/mcp_deploy.py --studio "$STUDIO" --entra "$MCP_STATE" \
  --owner "$OWNER" --creator "$GUEST_OBJECT_ID"
```

For an owner-only deployment omit `--creator`. Repeat the flag for **every** approved teammate. Obtain each guest's object ID from the host tenant's Entra Users page. Verify the invited identity before granting access. Rerunning deployment replaces the whole allowlist. Both roles can read, edit and restore all unprotected shared workflows. Only an Azure operator can change membership. Remove people from MCP and review their separate browser access when offboarding.

The registration step creates three dedicated single-tenant apps and preauthorizes both public clients for delegated `mcp.access`. See [Microsoft's MCP authorization guide](https://learn.microsoft.com/en-us/entra/agent-id/secure-mcp-server-with-entra-id). Keep both state files private and reuse them. Share only the MCP URL and corresponding client IDs from the registration output. The registration script uses `http://127.0.0.1/callback` for Codex and `http://localhost:8765/callback` for Claude Code.

The deployment builds a separate image in ACR, pins its digest and runs one 0.25-vCPU, 0.5-GiB replica in the existing Container Apps environment. Budget for ongoing compute, registry builds, logs and private blob storage. To redeploy a previous build or change access without rebuilding, pass `--digest sha256:...` plus the full desired membership. The existing browser app and Foundry configuration are unchanged.

A dedicated managed identity has registry pull and container-scoped Blob Data Contributor permissions. It authenticates to ComfyUI with its own app token. If the studio enterprise application requires assignment, allow the MCP identity to access that application and keep the user restrictions in place. ComfyUI's backend API has broader capabilities than the MCP tool set. Restrict administrative access to the MCP app and its identity.

Each MCP save records a timestamped snapshot in `mcp-workflow-history`. Updates and restores also save the previous contents. The actor is the Entra object ID that initiated the operation. Browser-only changes have no continuous history. A blob lease serializes MCP writers per path. Browser saves bypass the lease and can still race with an agent. Snapshots contain workflow data and persist until removed by a storage operator or lifecycle policy. Do not embed secrets in workflows.

## Checks

```bash
uv run --no-project --python 3.12 --with-requirements mcp_server/requirements.lock \
  --with pytest --with pillow python -m pytest -q mcp_server/tests
curl -i -X POST "$MCP_URL"
curl -fsS "${MCP_URL%/mcp}/.well-known/oauth-protected-resource/mcp"
```

Expect HTTP 401 and a bearer challenge on the first request, then the canonical resource URL and tenant authorization server. Verify both users independently with `whoami`. A 403 indicates the identity, client or delegated scope lacks access. Confirm the guest's host-tenant object ID, then retry with the matching client. Verify changes on a fresh copy, including rejecting a stale revision and restoring a snapshot. No generation is needed.
