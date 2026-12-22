# /// script
# requires-python = ">=3.11"
# dependencies = ["mcp==1.30.0", "msal==1.40.0", "httpx==0.29.0"]
# ///
"""Transfer local files over the same MCP tools without putting binary data into the conversation."""
import argparse
import asyncio
import base64
import hashlib
import json
import logging
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import msal
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

CHUNK = 1024 * 1024


async def transfer(call, operation, local, remote):
    if operation == "upload":
        if not local.is_file() or not 0 < local.stat().st_size <= 512 * CHUNK:
            raise ValueError("Choose a nonempty file up to 512 MiB.")
        size = local.stat().st_size
        digest = hashlib.sha256()
        uid, offset = "", 0
        with local.open("rb") as file:
            while offset < size:
                data = file.read(CHUNK)
                if not data:
                    raise ValueError("Local file changed during upload.")
                digest.update(data)
                final = offset + len(data) == size
                result = await call("upload_media", filename=local.name, offset=offset, upload_id=uid,
                                    data_base64=base64.b64encode(data).decode(), final=final,
                                    sha256=digest.hexdigest() if final else "")
                if final:
                    return result
                uid, offset = result["upload_id"], result["next_offset"]
    info = await call("get_media", path=remote)
    offset = 0
    digest = hashlib.sha256()
    with local.open("xb") as file:
        try:
            while offset < info["bytes"]:
                block = await call("download_media", path=remote, offset=offset, length=CHUNK)
                data = base64.b64decode(block["data_base64"], validate=True)
                if (not data or block["modified_ns"] != info["modified_ns"]
                        or block["bytes"] != info["bytes"] or block["next_offset"] != offset + len(data)):
                    raise ValueError("Remote file changed during transfer.")
                file.write(data)
                digest.update(data)
                offset += len(data)
        except BaseException:
            local.unlink(missing_ok=True)
            raise
    return {"local": str(local), "bytes": offset, "sha256": digest.hexdigest()}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path(os.getenv("COMFY_MCP_CONFIG", "~/.config/comfyui-mcp.json")).expanduser())
    commands = parser.add_subparsers(dest="operation", required=True)
    commands.add_parser("upload").add_argument("local", type=Path)
    download = commands.add_parser("download")
    download.add_argument("remote")
    download.add_argument("local", type=Path)
    args = parser.parse_args()
    config = json.loads(args.config.read_text())
    url = config["url"]
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.path != "/mcp" or parsed.query or parsed.fragment:
        parser.error("Expected the trusted studio HTTPS /mcp URL.")
    client = msal.PublicClientApplication(config["transfer"]["clientId"],
                                          authority="https://login.microsoftonline.com/" + config["tenant"])
    auth = client.acquire_token_interactive(scopes=[url + "/mcp.access"], timeout=180)
    if "access_token" not in auth:
        parser.error("Microsoft sign-in failed: " + auth.get("error", "unknown error"))
    headers = {"Authorization": "Bearer " + auth["access_token"]}
    async with httpx.AsyncClient(headers=headers, timeout=90, follow_redirects=False) as http:
        async with streamable_http_client(url, http_client=http) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()

                async def call(name, **kwargs):
                    response = await session.call_tool(name, kwargs)
                    if response.isError:
                        raise RuntimeError(response.content[0].text)
                    return json.loads(response.content[0].text)

                result = await transfer(call, args.operation, args.local, getattr(args, "remote", None))
                logging.info("%s", json.dumps(result))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("msal").setLevel(logging.WARNING)
    asyncio.run(main())
