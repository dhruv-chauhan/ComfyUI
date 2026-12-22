"""Deploy workflow authoring against an existing studio, using its bootstrap state."""
import argparse
import json
import logging
import uuid
from pathlib import Path

from bootstrap import az

ROOT = Path(__file__).resolve().parents[2]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--studio", type=Path, required=True, help="Studio .state.json")
    parser.add_argument("--entra", type=Path, required=True, help="mcp_entra.py state")
    parser.add_argument("--owner", type=uuid.UUID, required=True, help="Owner object ID in the studio tenant")
    parser.add_argument("--creator", type=uuid.UUID, action="append", default=[], help="Repeat for every allowed creator")
    parser.add_argument("--digest", help="Reuse an existing comfyui-mcp image digest instead of building")
    args = parser.parse_args()
    studio = json.loads(args.studio.read_text())
    entra = json.loads(args.entra.read_text())
    account = az("account", "show")
    group = studio["resourceGroup"]
    if (account["id"] != studio["subscriptionId"] or account["tenantId"] != studio["tenantId"]
            or entra["tenant"] != studio["tenantId"]):
        parser.error("Wrong tenant or subscription")
    env = az("containerapp", "env", "show", "-g", group, "-n", studio["environmentId"].split("/")[-1])
    domain = env["properties"]["defaultDomain"]
    if (studio["url"].rstrip("/") != f"https://comfyui-dev.{domain}"
            or entra["url"] != f"https://comfyui-mcp.{domain}/mcp"):
        parser.error("Wrong environment domain")
    registry = studio["registryName"]
    names = {}
    for oid in [args.owner, *args.creator]:
        try:
            names[str(oid)] = az("ad", "user", "show", "--id", str(oid), "--query", "displayName")
        except RuntimeError:
            logging.warning("Cannot read the display name for %s, using object ID", oid)
    deploy = ["deployment", "group", "create", "-g", group, "-n", "comfyui-mcp",
              "--template-file", str(ROOT / "deploy/azure/mcp.bicep"), "--parameters",
              "location=" + env["location"], "environmentName=" + env["name"],
              "registryName=" + registry, "storageName=" + studio["storageName"],
              "studioAudience=" + studio["entraClientId"], "apiClientId=" + entra["api"]["clientId"],
              "codexClientId=" + entra["codex"]["clientId"], "claudeClientId=" + entra["claude"]["clientId"],
              "transferClientId=" + entra["transfer"]["clientId"],
              "adminClientId=" + entra["admin"]["clientId"],
              "memberNames=" + json.dumps(names),
              "ownerId=" + str(args.owner), "creatorIds=" + ",".join(map(str, args.creator))]
    digest = args.digest
    if not digest:
        az(*deploy)
        context = ROOT / "mcp_server"
        build = az("acr", "build", "--registry", registry, "--platform", "linux/amd64", "--no-logs",
                   "--file", str(context / "Dockerfile"), "--image", "comfyui-mcp:" + uuid.uuid4().hex, str(context))
        digest = build["outputImages"][0]["digest"]
    if not digest.startswith("sha256:") or len(digest) != 71:
        parser.error("Use a sha256 image digest")
    image = studio["registryServer"] + "/comfyui-mcp@" + digest
    az(*deploy, "image=" + image)
    logging.info("Published %s using %s", entra["url"], image)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    main()
