# Deploy this ComfyUI fork to your own Azure subscription

Give Codex, Claude Code, or another coding agent this file from the **root of the fork**. A suitable request is

> Follow INSTRUCTIONS.md to deploy this checkout into my Azure subscription. Use a new resource group, show me the target tenant and access policy, install all available Foundry workflows, and verify the studio. Skip paid generations unless I ask for them. Report any unavailable models.

The result is one shared ComfyUI studio on Azure Container Apps, with an Entra-protected HTTPS URL, persistent Azure Files storage, and Azure managed identity for inference. The full setup has **14 nodes and 24 starter workflows**. No GPU, local weights, direct fal key, Comfy credits, or GitHub Actions are required.

## 1. Establish the target before creating anything

- Read [AGENTS.md](AGENTS.md). Work from a clean, trusted commit of this fork with [the custom nodes](custom_nodes/azure_foundry/) and [Azure deployment files](deploy/azure/). Run the Bash blocks in order in the same session. Keep the chosen IDs and generated names across agent tool calls.
- Identify the intended subscription, tenant, regions and users. Resolve ambiguous choices with the owner. The example uses public Azure, one **new** resource group, and three new Foundry accounts. For existing installations, see [Updates and recovery](#updates-and-recovery).
- **Access is shared.** By default, authenticated members and guests of the tenant can use the same queue, files, settings and inference budget. For a restricted audience, require assignment on the Entra enterprise application and assign the intended users or groups **before enabling external ingress**. Split the bootstrap at the public-ingress step if needed. Never expose an unauthenticated studio.
- The app runs continuously with one 2-vCPU, 4-GiB CPU replica. Budget for compute, registry, builds, file storage, logs, network and inference. Check the owner's subscription offer and regional availability. Have an authorized administrator review [fal's terms and data handling](https://learn.microsoft.com/en-us/azure/foundry/how-to/fal-ai-models/enable-fal-models) and enable **Subscriptions → Preview features → Fal.EnableDeploy** if required. Verify registration before provisioning fal. Do not accept terms for the owner.
- Use Bash, Git, Python 3.11+, Azure CLI with Bicep, Container Apps and Cognitive Services project commands, and curl. Use a signed-in operator who can create resources, grant scoped roles, build/read ACR images, and create Entra app registrations, service principals and credentials. Azure subscription ownership alone does not grant directory permissions. Check Foundry deployment permissions and quota separately.
- **Do not run the reference deployment unchanged.** [The existing runbook](deploy/azure/README.md) describes the original studio. Its subscription, GitHub federation, Foundry accounts and resource groups belong to that installation. Never copy its state, keys or IDs. Use a private local directory for generated files and keep shell tracing off.

```bash
set -euo pipefail
umask 077
git status --short
git rev-parse HEAD
az version
az bicep version
az containerapp exec --help >/dev/null
az cognitiveservices account project create --help >/dev/null
# Run az login if needed. Set SUB and TENANT to the owner's verified GUIDs.
: "${SUB:?Set the target subscription ID}" "${TENANT:?Set the target tenant ID}"
az account set --subscription "$SUB"
az account show --query '{subscription:name,id:id,tenant:tenantId,cloud:environmentName}' -o table
test "$(az account show --query id -o tsv)" = "$SUB"
test "$(az account show --query tenantId -o tsv)" = "$TENANT"
test "$(az account show --query environmentName -o tsv)" = AzureCloud
for provider in Microsoft.App Microsoft.ContainerRegistry Microsoft.Storage \
  Microsoft.OperationalInsights Microsoft.ManagedIdentity Microsoft.CognitiveServices
do
  az provider show --namespace "$provider" --query '[namespace,registrationState]' -o tsv
done
```

Register missing providers with `az provider register --namespace "$provider" --wait` for each affected namespace if authorized. Stop on any target mismatch. Keep this CLI context dedicated to the deployment since the scripts inherit its active subscription.

## 2. Prepare a private deployment copy

Use a unique lowercase suffix. Record it for recovery. This example keeps the fixed Container Apps names inside a dedicated group and gives the tenant-wide Entra registration a unique name. If either collision check fails, inspect the existing resources before proceeding. Bootstrap can otherwise replace a registration's redirect URIs.

```bash
export SUFFIX="$(python3 -c 'import secrets; print(secrets.token_hex(5))')"
export RG="rg-comfy-$SUFFIX" REGION=eastus2
export VIDEO="comfy-video-$SUFFIX" IMAGES="comfy-images-$SUFFIX" MEDIA="comfy-media-$SUFFIX"
export ENTRA_NAME="comfyui-$SUFFIX"
export STAGE="$(mktemp -d)" TAG="$(git rev-parse HEAD)"
echo "Deployment directory $STAGE, group $RG, Entra app $ENTRA_NAME"
test "$(az group exists --name "$RG" -o tsv)" = false
test "$(az ad app list --display-name "$ENTRA_NAME" --query 'length(@)' -o tsv)" = 0
git archive "$TAG" | tar -x -C "$STAGE"
export AZDIR="$STAGE/deploy/azure"
```

The following adapter operates only on the staged files. It removes the optional GitHub deployer and its trust and role grants, preserves the runtime identity, and sets every inference destination before the first app revision. It also keeps the Container App name independent of the Entra display name. If a source check fails, inspect the new template structure and adapt the copy before deploying.

```bash
export SPEECH_ID="/subscriptions/$SUB/resourceGroups/$RG/providers/Microsoft.CognitiveServices/accounts/$MEDIA"
python3 - <<'PY'
import os, re
from pathlib import Path

root = Path(os.environ['AZDIR'])
def cut(text, start, end):
    first = text.index(start)
    return text[:first] + text[text.index(end, first):]

p = root / 'foundation.bicep'
s = cut(p.read_text(), "@description('Exact GitHub OIDC", 'var suffix')
s = cut(s, 'var acrPush ', 'resource registry ')
s = cut(s, 'resource deployer ', 'output registryName ')
s = cut(s, 'output deployClientId ', 'output tenantId ')
assert not any(x in s for x in ('githubOidcSubject', 'deployer', 'federatedIdentityCredentials'))
p.write_text(s)

p = root / 'bootstrap.py'
s = p.read_text()
assert s.count("'--display-name', 'comfyui-dev'") == 2 and 'if len(apps) > 1:' in s
name = os.environ['ENTRA_NAME']
assert re.fullmatch(r'comfyui-[a-z0-9]+', name)
s = s.replace("'--display-name', 'comfyui-dev'", f"'--display-name', '{name}'")
s = s.replace('if len(apps) > 1:', 'if apps:').replace(
    'Multiple Entra apps named comfyui-dev; resolve the duplicate before bootstrap.',
    'Registration already exists. Inspect the previous bootstrap before retrying.')
assert 'if apps:' in s
p.write_text(s)

p = root / 'app.bicep'
s = p.read_text()
def endpoint(key):
    return 'https://' + os.environ[key] + '.services.ai.azure.com'

s, count = re.subn(r"param foundryVideoEndpoint string = '[^']+'",
                   f"param foundryVideoEndpoint string = '{endpoint('VIDEO')}'", s)
assert count == 1
settings = {
    'FOUNDRY_MEDIA_ENDPOINT': endpoint('MEDIA'),
    'FOUNDRY_GPT_IMAGE_ENDPOINT': endpoint('IMAGES'),
    'FOUNDRY_AUDIO_ENDPOINT': endpoint('VIDEO'),
    'FOUNDRY_SPEECH_ENDPOINT': 'https://eastus.tts.speech.microsoft.com',
    'FOUNDRY_SPEECH_RESOURCE_ID': os.environ['SPEECH_ID'],
}
anchor = "          { name: 'FOUNDRY_VIDEO_ENDPOINT', value: foundryVideoEndpoint }"
assert s.count(anchor) == 1 and all(k not in s for k in settings)
env = [f"          {{ name: '{k}', value: '{v}' }}" for k, v in settings.items()]
p.write_text(s.replace(anchor, '\n'.join([anchor, *env])))
PY
az bicep build --file "$AZDIR/foundation.bicep" --outfile "$STAGE/foundation.json"
az bicep build --file "$AZDIR/app.bicep" --outfile "$STAGE/app.json"
python3 -m py_compile "$AZDIR/bootstrap.py"
```

Inspect the two compiled templates. Expect the runtime identity and **AcrPull**, no GitHub federation, and only the selected subscription's endpoints. The image contains fallback URLs, so preserve these app environment overrides on every revision. Keep generated JSON and state out of the Docker context when building.

## 3. Provision the foundation and Foundry resources

Create the group in the studio region. Keep the deployment name `comfyui-foundation` because bootstrap and release read its outputs. Review the what-if plan for unexpected scopes, replacements or deletes. The foundation creates a Basic registry, a 100-GiB SMB share, a logging workspace, the Container Apps environment and its mount, and the runtime identity.

```bash
test "$(az account show --query id -o tsv)" = "$SUB"
az group create -n "$RG" -l "$REGION" -o none
az deployment group what-if -g "$RG" -n comfyui-foundation --template-file "$AZDIR/foundation.bicep"
```

```bash
test "$(az account show --query id -o tsv)" = "$SUB"
az deployment group create -g "$RG" -n comfyui-foundation --template-file "$AZDIR/foundation.bicep" -o none
foundation_value() {
  az deployment group show -g "$RG" -n comfyui-foundation --query "properties.outputs.$1.value" -o tsv
}
ACR="$(foundation_value registryName)"
SERVER="$(foundation_value registryServer)"
RUNTIME="$(az identity show -g "$RG" -n id-comfyui-runtime --query principalId -o tsv)"
test -n "$ACR"
test -n "$SERVER"
test -n "$RUNTIME"
```

Use the runtime **principal ID** for role assignments. Bootstrap passes its **client ID** to the container. The Entra web application is a third, separate identifier.

These [Foundry accounts and projects](https://learn.microsoft.com/en-us/azure/foundry/how-to/create-projects) reproduce the reference region layout. The group location does not constrain their regions. For a different layout, change the staged app's endpoint mapping, Speech region and full account resource ID together. Check data residency and model availability first.

```bash
create_foundry() {
  az cognitiveservices account create -g "$RG" -n "$1" -l "$2" --kind AIServices \
    --sku S0 --custom-domain "$1" --assign-identity --allow-project-management true -o none
  az cognitiveservices account project create -g "$RG" -n "$1" -l "$2" \
    --project-name "studio-$SUFFIX" -o none
  local scope
  scope="$(az cognitiveservices account show -g "$RG" -n "$1" --query id -o tsv)"
  az role assignment create --assignee-object-id "$RUNTIME" --assignee-principal-type ServicePrincipal \
    --role 'Cognitive Services User' --scope "$scope" -o none
  az cognitiveservices account list-models -g "$RG" -n "$1" \
    --query '[].{model:name,format:format,version:version,status:lifecycleStatus,skus:skus[].name}' \
    -o json > "$STAGE/$1-catalog.json"
}
create_foundry "$VIDEO" eastus2
create_foundry "$IMAGES" westus3
create_foundry "$MEDIA" eastus
```

The role is scoped to each dedicated account and includes key-read permissions. The nodes use managed identity tokens. Never put account keys in a workflow or print credentials. For an existing account, check its owner, scope, domain, deployments and role grants before reuse.

### Deploy the models

Inspect the three catalog files, quota and access for the target subscription. Use the following reference versions only where offered. If a model is unavailable, record the reason and continue with supported models. Confirm API compatibility before changing versions. Keep the **deployment names** below because the nodes use them for routing. The two MAI voices use Azure Speech directly and need no separate model deployment.

Use this block **instead of** running the original `foundry.bicep`, `media.bicep` and `media-existing.bicep` together. Those templates reference the original groups and assume Kling and Sunburst already exist. Run only the [deployment commands](https://learn.microsoft.com/en-us/cli/azure/cognitiveservices/account/deployment#az-cognitiveservices-account-deployment-create) that passed preflight. On a partial retry, inspect existing deployments and skip successful matches.

```bash
deploy_model() {
  az cognitiveservices account deployment create -g "$RG" -n "$1" \
    --deployment-name "$2" --model-name "$2" --model-format "$3" --model-version "$4" \
    --sku-name "${5:-GlobalStandard}" --sku-capacity 1 \
    --query '[name,properties.provisioningState]' -o tsv
}
deploy_model "$VIDEO" Fal-Kling-V3-Pro fal.ai 2026-11-02 DataZoneStandard
for model in Fal-LTX-2.5-Fast Fal-LTX-2.5-Pro Fal-MiniMax-H3-Max Fal-MiniMax-H3-Max-Turbo
do
  deploy_model "$VIDEO" "$model" fal.ai 2026-11-02
done
deploy_model "$VIDEO" gpt-4o-mini-tts OpenAI 2025-12-15
deploy_model "$IMAGES" gpt-image-2.5-sunburst OpenAI 2026-09-08
deploy_model "$IMAGES" gpt-image-2.5-flare OpenAI 2026-09-08
deploy_model "$MEDIA" MAI-Image-2.7 Microsoft 2026-11-02
deploy_model "$MEDIA" MAI-Image-2.7-Flash Microsoft 2026-11-02
deploy_model "$MEDIA" FLUX.2-pro 'Black Forest Labs' 1
deploy_model "$MEDIA" FLUX.2-flex 'Black Forest Labs' 1
for account in "$VIDEO" "$IMAGES" "$MEDIA"
do
  az cognitiveservices account deployment list -g "$RG" -n "$account" \
    --query '[].{deployment:name,model:properties.model.name,version:properties.model.version,sku:sku.name,state:properties.provisioningState}' -o table
done
```

Expect 6, 2 and 4 successful deployments respectively for full coverage. Check [MAI Voice 2.1 and Flash](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/mai-voices) prebuilt voice availability in the selected Speech region. If only some models are available, the installers still create every starter. Distinguish installed nodes from usable deployments in the handoff.

## 4. Build the image and bootstrap sign-in

Build only the clean committed source. The following uses Azure Container Registry Tasks and the pinned Linux CPU image. A local Linux/amd64 Docker build, [container fixture suite](deploy/azure/test-container.sh), and authenticated push to the same registry are an alternative if ACR Tasks is unavailable. Run fixtures only on disposable storage without Azure credentials. The media fixtures assume the image defaults and seed synthetic results into the cache.

```bash
mkdir "$STAGE/build"
git archive "$TAG" | tar -x -C "$STAGE/build"
az acr build --registry "$ACR" --image "comfyui:$TAG" --platform linux/amd64 \
  --file deploy/azure/Dockerfile "$STAGE/build"
DIGEST="$(az acr repository show -n "$ACR" --image "comfyui:$TAG" --query digest -o tsv)"
[[ "$DIGEST" =~ ^sha256:[0-9a-f]{64}$ ]]
IMAGE="$SERVER/comfyui@$DIGEST"
```

Run the **staged** bootstrap once for a new, tenant-wide studio. For restricted access, insert the assignment step from section 1 before `parameters['publicIngress'] = True` and verify it before continuing. The script creates a single-tenant web registration and service principal, adds a 180-day credential, configures internal ingress and Easy Auth, sets the callback, then enables public HTTPS. It uses a temporary secure parameter file. Do not log tokens, secrets, storage keys, signed URLs or raw request journals.

```bash
test "$(az account show --query id -o tsv)" = "$SUB"
python3 "$AZDIR/bootstrap.py" --resource-group "$RG" --image "$IMAGE"
URL="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["url"])' "$AZDIR/.state.json")"
az containerapp auth show -g "$RG" -n comfyui-dev \
  --query '{enabled:platform.enabled,action:globalValidation.unauthenticatedClientAction,provider:globalValidation.redirectToProvider,excluded:globalValidation.excludedPaths}' -o json
az containerapp show -g "$RG" -n comfyui-dev \
  --query "properties.template.containers[0].env[?starts_with(name,'FOUNDRY_') || name=='AZURE_CLIENT_ID'].[name,value]" -o table
curl -sS -H 'Accept: text/html' -o /dev/null -w '%{http_code}\n' "$URL/"
```

Check the exact callback `$URL/.auth/login/aad/callback`, enabled AzureActiveDirectory login, no excluded paths, and an unauthenticated browser redirect to sign-in. API requests can return 401. If anonymous requests reach ComfyUI, immediately disable external ingress and correct authentication. Verify the video and audio endpoints use `$VIDEO`, GPT images use `$IMAGES`, MAI/FLUX use `$MEDIA`, Speech uses `$SPEECH_ID` and its regional host, and Kling uses `Fal-Kling-V3-Pro`. Stop before inference if any destination is wrong.

## 5. Install and verify workflows

Open a shell in the running container from an interactive terminal.

```bash
az containerapp exec -g "$RG" -n comfyui-dev --command /bin/sh
```

Run these commands **inside the container**. Check the actual PASS messages, since a successful exec connection alone does not establish success.

```sh
python deploy/azure/smoke_test.py
python deploy/azure/foundry_workflow.py --install
python deploy/azure/media_workflow.py --install
python deploy/azure/smoke_test.py --verify-persistence
exit
```

The first test seeds the output, setting, input and workflow used by future release checks. Keep the smoke-test files and `/data/.azure-smoke-test.json`. The installers preserve existing files. On the new idle studio, restart the ready revision, wait for readiness and repeat **only** `--verify-persistence` in a new exec shell. Never interrupt someone else's queue.

```bash
REVISION="$(az containerapp show -g "$RG" -n comfyui-dev --query properties.latestReadyRevisionName -o tsv)"
az containerapp revision restart -g "$RG" -n comfyui-dev --revision "$REVISION"
```

Sign in with an intended user. Confirm the canvas connects, the queue updates over WebSockets, and a saved workflow reopens after refresh. Search Workflows for `foundry-` and the node menu for **Azure Foundry**.

| Starters | Expected result |
| --- | --- |
| 9 video | Kling text-to-video, plus text and image inputs for both LTX and both MiniMax variants |
| 12 image | Text generation and reference edits for each of six GPT Image, MAI Image and FLUX models |
| 3 speech | GPT-4o Mini TTS and two MAI Voice variants connected to Save Audio |

The smoke test checks node registration and local processing. It does not verify paid inference. With owner authorization, run **one** suitable starter, such as `foundry-kling-first-video`, and verify the saved output in `/data/output/foundry`. For CLI testing inside the container, use `python deploy/azure/foundry_workflow.py --submit --model kling` and check its prompt ID with `python deploy/azure/foundry_workflow.py --status PROMPT_ID`. Do not submit again to check progress.

## Optional agent access

Follow the [MCP setup guide](MCP_SETUP.md) to enable workflow authoring, media transfer and job control from Codex and Claude Code with individual Entra identities. Keep the studio bootstrap state. By default, all configured users can access shared media and submit billable Foundry jobs. Give the owner the [governance dashboard](MCP_SETUP.md#owner-dashboard) URL for configuring access, approvals and call limits.

## Updates and recovery

- **Routine update** — build a fresh commit tag using section 4. With the queue idle, run `python3 deploy/azure/release.py --resource-group "$RG" --registry "$ACR" --tag "$TAG"` from that checkout on a POSIX host. It checks the queue, snapshots Azure Files, updates the image, verifies persistence and installs missing starters. Preserve the foundation deployment outputs. The script restores the previous image on a failed persistence check. An installer failure needs separate attention. Do not rerun bootstrap for updates.
- **Startup or sign-in failure** — inspect revision logs, registry pull access, the SMB mount, exact redirect URI and credential expiry. After an interrupted bootstrap, reconcile the registration and credential using the staged state before retrying. Rotate the credential before expiry, verify a fresh login and then retire the old key.
- **Inference failure** — check model name, region, version, quota and the runtime role on the correct account. Allow time for role propagation. Identical completed takes reuse results. Resume a video with its original inputs. A new take or changed prompt may incur another charge. Inspect uncertain submissions under `/data/user/__foundry` privately before retrying.
- **Recovery** — roll back to the recorded digest with `az containerapp update -g "$RG" -n comfyui-dev --image "$PREVIOUS_IMAGE" -o none`. Restore persistent files separately from a snapshot as needed. The queue and history are in memory. Export valuable media before teardown. Do not delete shared resources or registrations without explicit scope.
- **Optional GitHub releases** — this path intentionally omits federation. To add it later, use the original foundation with the owner's exact [GitHub environment OIDC subject](https://docs.github.com/en/actions/reference/security/oidc#immutable-subject-claims) supplied as `githubOidcSubject`. Restrict the environment to the trusted branch, configure [release variables](deploy/azure/README.md#github-releases), and pass the actual `--resource-group` in [the workflow](.github/workflows/azure-comfyui.yml). Never apply the original federation default to a new subscription.

**Handoff** — provide the protected URL, access scope, subscription and group, region mapping, commit, image digest, ready revision, model availability, installed workflow counts, completed checks and any unverified steps. Record the credential expiry and preserve the staged configuration and `.state.json` in private operator storage before the temporary directory expires. Report any ongoing costs and whether a paid generation was run.
