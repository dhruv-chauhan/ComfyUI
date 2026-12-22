# ComfyUI Studio in Claude Code

Use Claude Code on your computer to work with shared media and workflows. You need a Claude Code login and your own invited Microsoft account. No Azure subscription role, shared secret or local ComfyUI instance is needed.

## Connect

1. If invited as a guest, accept the studio tenant's invitation. Verify you can open the browser studio using that account.
2. Install or update [Claude Code](https://code.claude.com/docs/en/setup). Run `claude --version`. Use a version with `claude mcp login`, `--client-id` and `--callback-port`. The setup was checked with 2.1.355.
3. Replace the placeholders with the **Claude Code public client ID** and the operator's **MCP URL** ending in `/mcp`. Run in your terminal. User scope makes the server available across your projects on this machine.

```bash
claude mcp add --transport http --scope user --client-id "<CLAUDE_CLIENT_ID>" --callback-port 8765 comfyui "<MCP_URL>"
claude mcp login comfyui
claude mcp get comfyui
```

4. Sign in to Microsoft with the exact invited account. Leave port 8765 free for the registered `http://localhost:8765/callback` redirect. Check that the last command reports **Connected**.
5. Start a new Claude Code session. Open `/mcp` and select **comfyui** to check the server or authenticate interactively.

## Verify without generating anything

Paste into Claude Code.

> Use the comfyui MCP tools to call whoami, get_governance and list_foundry_models. Report my role and available video nodes. Browse the latest five shared images and return the protected links. Do not change anything or run a job.

A successful connection shows your studio role and available models. This studio ships with 14 Foundry models. Viewers can browse and read. Editors can upload and preview. Creators and the Owner can also submit jobs under the current policy.

## Make a first shot from an image

> Pick the reference frame I specify from list_media. If it is an output, call copy_output_to_input. Find the LTX Pro image-to-video starter, read its LoadImage node ID, and preview it with input_files mapping that ID to the new input path. Show the prompt, take, duration, resolution, and all Foundry calls. Wait for approval. Leave the starter unchanged.

Approve the exact preview only when ready to pay. Ask Claude Code to submit it once, monitor it with get_job and return the output link. If studio owner review is required, check get_governance using the same preview ID and resubmit that ID only after approval. Never start a new take as a timeout retry.

## Local files

Extract the operator's transfer kit and install [uv](https://docs.astral.sh/uv/getting-started/installation/). From that directory run the following commands as needed, or ask Claude Code to run them. Replace the example paths. The helper opens a separate Microsoft sign-in and keeps binary data out of chat.

```bash
uv run mcp_transfer.py --config comfyui-mcp.json upload ./frame.png
uv run mcp_transfer.py --config comfyui-mcp.json download 'output/foundry/shot_00001_.mp4' ./shot.mp4
```

Use the exact `input/…` or `output/…` path returned by the tools. Downloads require an unused local filename.

## Troubleshooting

- If the callback port is busy, close any earlier login attempt before retrying. For SSH, use an interactive terminal and `claude mcp login comfyui --no-browser`. Paste the redirect URL only into the trusted login prompt.
- For stale credentials, run `claude mcp logout comfyui` and then `claude mcp login comfyui`. If the server points to the wrong URL, run `claude mcp remove --scope user comfyui` and re-add it.
- Verify the Claude Code client ID and invited identity on access errors. Never share tokens, sign-in links, cookies or callback URLs in chat. No client secret is required.
- Close browser canvases before agent edits and reopen the saved workflow afterward. Re-read the latest workflow revision on conflict.
- See [Claude Code MCP documentation](https://code.claude.com/docs/en/mcp) for authentication options.
