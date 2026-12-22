# ComfyUI Studio in Codex

Connect once on each computer. Codex can then work with shared media, edit workflows and monitor jobs without the Azure CLI, subscription credentials or a local ComfyUI installation.

## Connect

1. Accept the studio tenant's guest invitation if needed. Sign in to the ComfyUI browser app with that same identity.
2. Install or update the [Codex CLI](https://developers.openai.com/codex/cli/) and sign in to Codex. Check `codex mcp add --help` for `--oauth-client-id`. Use the CLI in the same user profile and environment as your Codex app.
3. Replace the two placeholders below with your operator's **MCP URL** ending in `/mcp` and **Codex public client ID**. Run this in a terminal.

```bash
codex mcp add comfyui --url "<MCP_URL>" --oauth-client-id "<CODEX_CLIENT_ID>"
```

4. Complete the Microsoft prompt in your browser. If the server already exists or sign-in did not start, run `codex mcp login comfyui`. For a remote terminal use `codex mcp login comfyui --no-browser` and follow the terminal instructions privately.
5. Run `codex mcp get comfyui` to check the configured URL. Start a **new Codex conversation** so it loads the tools. In the CLI you can inspect them with `/mcp`.

## Verify without generating anything

Paste this into Codex.

> Use only the comfyui MCP server. Call whoami, get_governance and list_foundry_models. Show my role, limits and available video models. Find the Kling text-to-video starter with list_workflows, preview it and show its settings. Do not submit a job.

A successful connection returns your studio role. This studio ships with 14 Foundry models. A Viewer can browse and read workflows but cannot preview jobs. A preview does not start generation.

## Make a first shot

> Duplicate the Kling text-to-video starter into Team/Harbour-01.json. Use a unique path if it exists. Read the copy, change only the prompt to a slow dawn tracking shot along an empty harbour, validate it, then save with the revision you read. Preview the copy and wait for my approval.

When ready to pay for a generation, approve the specific preview. Ask Codex to submit once, monitor using get_job and return the authenticated media link. If owner review is required, use get_governance with that preview ID and submit the same ID after approval. Never start a new take as a timeout retry.

## Local files

Extract the operator's transfer kit and install [uv](https://docs.astral.sh/uv/getting-started/installation/). Run these from the extracted directory, or ask Codex to do so. Replace the example paths with your own. The helper uses a separate Microsoft prompt and keeps file contents out of the conversation.

```bash
uv run mcp_transfer.py --config comfyui-mcp.json upload ./frame.png
uv run mcp_transfer.py --config comfyui-mcp.json download 'output/foundry/shot_00001_.mp4' ./shot.mp4
```

Use the returned `input/…` path with preview_job. For an existing studio output use copy_output_to_input instead. Downloads require an unused local filename.

## Troubleshooting

- If the tools are absent, verify the URL, restart Codex and check `codex mcp list`. For a stale login, run `codex mcp logout comfyui` followed by `codex mcp login comfyui`.
- For a Microsoft access error, verify the invited account, the Codex client ID and the host tenant's membership. Never send login codes, callback URLs, cookies or tokens in chat.
- Save browser drafts and close the canvas before editing through Codex. Reopen the saved file after edits. If a revision conflicts, re-read and merge the intended changes.
- Review [Codex MCP documentation](https://learn.chatgpt.com/docs/extend/mcp) for client configuration. To disconnect, log out and run `codex mcp remove comfyui`.
