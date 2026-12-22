# Run a shared Foundry studio from Codex or Claude Code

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

If the target already exists, choose another name or deliberately edit the current file. On conflict, read the new revision, review what changed, then reapply the requested edits. Check the job preview before approving any paid generation.

| Tools | Behavior |
| --- | --- |
| `whoami` | Verify the tenant, tenant-local user object ID and role |
| `list_foundry_models`, `list_nodes`, `get_node_schema` | Discover installed nodes and their input definitions, including Foundry widget order. Use an empty search to page through all types. Model names reflect the fork's defaults, not deployment health. |
| `list_workflows`, `get_workflow` | Find shared editor files and read a graph with its content revision |
| `validate_workflow` | Check the starter format, installed node types, link consistency and Foundry widget values without submitting anything |
| `duplicate_workflow`, `create_workflow` | Create an unused relative JSON path |
| `update_workflow` | Replace a complete graph using `expected_revision` |
| `list_workflow_versions`, `get_workflow_version`, `restore_workflow` | Inspect snapshots and restore one to the same file using its current revision |

MCP writes support the studio's version 0.4 editor JSON up to 1 MiB, including nested paths such as `Team/Shot 01.json`. Use letters, digits, spaces, underscores, parentheses, dots and hyphens. Avoid hidden files and folders named `move`. Root names beginning with `foundry-` and the smoke test are reserved. Static checks cannot guarantee runtime validity, asset availability or support for every custom widget, dynamic socket or frontend-only node.

## Upload, browse and retrieve media

Both studio roles share all supported inputs and outputs. Use `list_media` with area, media type, search, offset and limit. `get_media` returns metadata and a browser link that requires studio sign-in. `upload_media` writes a new uniquely named input and returns the loader's `input_name`. `download_media` reads bytes by offset. Existing files cannot be deleted or overwritten through these tools.

For local files, have the agent run [mcp_transfer.py](deploy/azure/mcp_transfer.py) with uv. The helper calls the same remote tools in 1 MiB chunks without putting the file in chat. It opens its own Microsoft sign-in for each invocation, uses a media-only public client and keeps the token in memory. Supply the operator's public transfer configuration via `--config`, `COMFY_MCP_CONFIG` or `~/.config/comfyui-mcp.json`. Verify the endpoint and tenant before signing in.

```bash
uv run deploy/azure/mcp_transfer.py --config /path/to/comfyui-mcp.json upload ./frame.png
uv run deploy/azure/mcp_transfer.py --config /path/to/comfyui-mcp.json download 'output/foundry/shot_00001_.mp4' ./shot.mp4
```

Use the exact output path returned by `get_job` or `list_media`. Downloads require an unused local filename. Supported extensions are PNG, JPG, JPEG, WEBP, GIF, WAV, FLAC, MP3, OGG, M4A, MP4, MOV, WEBM and MKV. Uploads are limited to 512 MiB per file and check the file header. Codec support also depends on the chosen loader. Interrupted uploads remain hidden and are removed after 24 hours on a subsequent upload.

## Preview, submit and monitor jobs

> Browse shared inputs for my reference frame. Preview the LTX Pro image-to-video starter using that frame for node 3. Show me the prompt, take, resolution, duration and all billable calls. Wait for my approval before submitting. After approval, monitor the job and give me the output link.

1. Call `preview_job` with a saved workflow path. Optionally pass `input_files` such as `{"3":"input/mcp-…-frame.png"}` to bind a file to a loader for this run only. Review the returned model settings, input hashes and output prefixes. A preview lasts 15 minutes and makes no provider calls.
2. **Both Owner and Creator can spend the studio's Foundry budget.** Show the preview and obtain explicit approval before setting `confirm_paid=true` on `submit_job`. This flag is supplied by the agent. It provides no independent proof of human approval or spending cap. Use client tool approvals for `submit_job` and `cancel_job`. The preview reports potential calls, without predicting the price or guaranteeing a cache hit.
3. Submit the `preview_id` once. It doubles as the job UUID. Changes to the saved revision or input content require a fresh preview. The server reserves the ID before queuing. If the connection drops, check the same ID with `get_job` and inspect `list_jobs`. An unknown state can mean the job was never queued or ComfyUI lost history. Do not automatically resubmit. Deliberate retries require another preview. Changing the take can create another charge.
4. Use `list_jobs` with `active`, `pending`, `in_progress`, `completed`, `failed`, `cancelled` or `all`. Call `get_job` with `wait_seconds` up to 30 and repeat while active. Results include saved media paths and browser URLs. ComfyUI queue and history are transient. Use `list_media` to find saved outputs after restarts.
5. Use `cancel_job` for a single MCP job. Creators can cancel their own jobs and the Owner can cancel any MCP job. Browser jobs are visible but cannot be cancelled through MCP. Check actual status after requesting cancellation. A provider may continue processing or billing an already submitted request.

Execution supports the 24 installed Foundry starter graphs and combinations of their nodes with LoadImage, LoadAudio, LoadVideo, ImageScale, ImageInvert, ImageBatch, GetVideoComponents, CreateVideo, SaveImage, SaveAudio, SaveAudioAdvanced (FLAC) and SaveVideo (MP4 with automatic codec). Unsupported nodes and bypassed graphs fail during preview. The server exposes no raw prompt submission, global interrupt or queue clearing.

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

The registration step creates a single-tenant API and preauthorizes three public clients for delegated `mcp.access`. See [Microsoft's MCP authorization guide](https://learn.microsoft.com/en-us/entra/agent-id/secure-mcp-server-with-entra-id). Keep both state files private and reuse them, including when upgrading an earlier deployment. The callbacks are `http://127.0.0.1/callback` for Codex, `http://localhost:8765/callback` for Claude Code and `http://localhost` for the [MSAL transfer helper](https://learn.microsoft.com/en-us/entra/msal/python/getting-started/acquiring-tokens). Share the MCP URL, corresponding public client IDs and this small transfer configuration with teammates.

```bash
python3 -c 'import json,sys; s=json.load(open(sys.argv[1])); print(json.dumps({"url":s["url"],"tenant":s["tenant"],"transfer":{"clientId":s["transfer"]["clientId"]}},indent=2))' "$MCP_STATE" > comfyui-mcp.json
```

The app mounts only the existing `input` and `output` [Azure Files subpaths](https://learn.microsoft.com/en-us/azure/container-apps/storage-mounts) from `comfyui-data`. ComfyUI must support caller-supplied prompt UUIDs and the targeted `/api/jobs/{id}/cancel` endpoint. The private history container also stores preview metadata, submission receipts and cancellation records. These remain until removed by an operator or lifecycle policy.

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
