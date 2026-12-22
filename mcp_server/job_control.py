"""Compile reviewed editor graphs and manage individual jobs on the shared queue."""
import hashlib
import json
import re
import time
import uuid

from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError
from mcp.server.fastmcp.exceptions import ToolError

from media_store import describe, kind, resolve
from studio import JobNotFound, JobRejected, revision
from validation import MODELS, validate

LOAD = {"LoadImage": "image", "LoadVideo": "video", "LoadAudio": "audio"}
SAVE = {"SaveImage", "SaveVideo", "SaveAudioAdvanced", "SaveAudio"}
LOCAL = {"ImageInvert", "ImageScale", "ImageBatch", "GetVideoComponents", "CreateVideo"}
ACTIVE = {"pending", "in_progress"}
VIDEO_OPTIONS = ("bit_depth", "color_space", "chroma_subsampling", "codec")


def video_inputs(node, schema):
    values = node.get("widgets_values", [])
    linked = {s["name"] for s in node.get("inputs", []) if s.get("link") is not None}
    if len(values) > 1 + len(VIDEO_OPTIONS):
        raise ToolError("Unexpected extra CreateVideo widgets.")
    settings = {}
    if "fps" not in linked:
        if not values or type(values[0]) not in (int, float) or not 1 <= values[0] <= 120:
            raise ToolError("CreateVideo requires a frame rate of 1–120.")
        settings["fps"] = values[0]
    for field, value in zip(VIDEO_OPTIONS, values[1:]):
        if field in linked:
            continue
        spec = schema["input"].get("optional", {}).get(field)
        if not spec or not any(type(value) is type(v) and value == v for v in spec[1]["options"]):
            raise ToolError(f"Invalid CreateVideo setting for {field}.")
        settings[field] = value
    return settings


def output_settings(name, values):
    prefix = values[0] if values else None
    if (not isinstance(prefix, str) or len(prefix) > 160
            or not all(re.fullmatch(r"[\w()-][\w ()-]*", part) for part in prefix.split("/"))):
        raise ToolError("Use a relative filename prefix with simple folder and file names.")
    settings = {"filename_prefix": prefix}
    if name == "SaveVideo":
        if values[1:2] != ["mp4"] or any(v != "auto" for v in values[2:]):
            raise ToolError("Use SaveVideo with mp4 and automatic codec.")
        settings.update({"format": "mp4", "format.codec": "auto"})
    if name == "SaveAudioAdvanced":
        if values[1:2] != ["flac"]:
            raise ToolError("Use FLAC with SaveAudioAdvanced.")
        settings["format"] = "flac"
    return settings


def compile_graph(graph, schemas):
    errors = validate(graph, schemas)
    if errors:
        raise ToolError("Invalid workflow: " + " | ".join(errors))
    links = {lid: [str(src), slot] for lid, src, slot, *_ in graph["links"]}
    prompt, media, models, saves = {}, {}, [], []
    for node in graph["nodes"]:
        name, nid = node["type"], str(node["id"])
        values = node.get("widgets_values", [])
        if node.get("mode", 0) != 0 or not isinstance(values, list):
            raise ToolError("Remove disabled or bypassed nodes and use standard widgets.")
        if name in MODELS:
            params = dict(zip(schemas[name]["input"]["required"], values, strict=True))
            models.append({"node": nid, "model": MODELS[name], "settings": params.copy()})
        elif name in LOAD:
            if not values or not isinstance(values[0], str) or not values[0]:
                raise ToolError(f"Select an input file for node {nid}.")
            file = resolve("input/" + values[0])
            if kind(file) != LOAD[name]:
                raise ToolError(f"Wrong input media type on node {nid}.")
            with file.open("rb") as stream:
                media[values[0]] = hashlib.file_digest(stream, "sha256").hexdigest()
            params = {"file" if name == "LoadVideo" else LOAD[name]: values[0]}
        elif name in SAVE:
            params = output_settings(name, values)
            saves.append({"node": nid, **params})
        elif name in LOCAL:
            params = {}
            if name == "ImageScale":
                if (len(values) != 4 or any(type(v) is not int or not 1 <= v <= 4096 for v in values[1:3])
                        or values[0] not in ("nearest-exact", "bilinear", "area", "bicubic", "lanczos")
                        or values[3] not in ("disabled", "center")):
                    raise ToolError("ImageScale requires method, width and height (1–4096), and crop mode.")
                params = dict(zip(("upscale_method", "width", "height", "crop"), values))
            elif name == "CreateVideo":
                params = video_inputs(node, schemas[name])
        else:
            raise ToolError(f"Node {name} is not enabled for MCP execution.")
        for socket in node.get("inputs", []):
            if socket.get("link") is None:
                continue
            field = socket["name"]
            linked_video_option = name == "CreateVideo" and field in ("fps", "bit_depth", "color_space")
            if field in params or (not linked_video_option and field not in {
                    "image", "images", "image1", "image2", "end_image", "video", "audio"}):
                raise ToolError(f"Unsupported linked widget or duplicate socket at node {nid}.")
            params[field] = links[socket["link"]]
        prompt[nid] = {"class_type": name, "inputs": params}
    if not saves:
        raise ToolError("Add a supported Save node.")
    # Only count nodes that contribute to an output ComfyUI can execute.
    pending = [s["node"] for s in saves]
    reachable = set()
    while pending:
        nid = pending.pop()
        if nid not in reachable:
            reachable.add(nid)
            pending.extend(v[0] for v in prompt[nid]["inputs"].values() if isinstance(v, list))
    unused = sorted(prompt.keys() - reachable)
    if unused:
        raise ToolError("Connect these nodes to a Save node or remove them before execution: " + ", ".join(unused))
    return prompt, {"models": models, "requires_paid_confirmation": bool(models), "inputs": media, "outputs": saves}


def check_id(job_id):
    try:
        if str(uuid.UUID(job_id)) == job_id:
            return
    except ValueError:
        pass
    raise ToolError("Use a canonical job UUID.")


def summary(job):
    return {k: job[k] for k in ("id", "status", "create_time", "execution_start_time",
                                 "execution_end_time", "outputs_count") if k in job}


def outputs(job):
    for node in job.get("outputs", {}).values():
        if not isinstance(node, dict):
            continue
        for items in node.values():
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict) and item.get("type") == "output" and item.get("filename"):
                    path = "/".join(filter(None, ("output", item.get("subfolder"), item["filename"])))
                    try:
                        yield describe(resolve(path))
                    except ToolError:
                        continue


class Jobs:
    def __init__(self, studio, governance):
        self.studio = studio
        self.governance = governance
        self.store = studio.history

    def record(self, key):
        try:
            return json.loads(self.store.download_blob(key).readall())
        except ResourceNotFoundError:
            return None

    def plan(self, path, input_files):
        saved = self.studio.read(path)
        loaders = {str(n["id"]): n for n in saved["workflow"]["nodes"] if n["type"] in LOAD}
        for nid, media_path in input_files.items():
            if nid not in loaders or not media_path.startswith("input/"):
                raise ToolError("Map a Load node ID to an input/ media path.")
            values = loaders[nid].setdefault("widgets_values", [])
            values[:1] = [media_path.removeprefix("input/")]
        prompt, details = compile_graph(saved["workflow"], self.studio.schemas())
        fingerprint = revision([saved["revision"], prompt, details["inputs"]])
        return saved, prompt, details, fingerprint

    def preview(self, path, oid, input_files=None):
        saved, _, details, fingerprint = self.plan(path, input_files or {})
        uid = str(uuid.uuid4())
        record = {"path": path, "owner": oid, "revision": saved["revision"], "fingerprint": fingerprint,
                  "input_files": input_files or {}, "expires": int(time.time()) + 900}
        self.store.upload_blob("previews/" + uid, json.dumps(record).encode(), overwrite=False)
        return {"preview_id": uid, **record, **details, "governance": self.governance.report(oid)}

    def submit(self, uid, oid, confirm_paid):
        check_id(uid)
        record = self.record("previews/" + uid)
        if not record or record["owner"] != oid:
            raise ToolError("Unknown preview for this user.")
        if self.record("jobs/" + uid):
            return {"job_id": uid, "already_attempted": True, "next": "Check get_job. Do not auto-resubmit."}
        if time.time() >= record["expires"]:
            raise ToolError("Preview expired. Preview the workflow again.")
        saved, prompt, details, fingerprint = self.plan(record["path"], record.get("input_files", {}))
        if fingerprint != record["fingerprint"]:
            raise ToolError("The workflow or its input media changed. Preview again.")
        if details["models"] and confirm_paid is not True:
            raise ToolError("Obtain explicit user approval for these Foundry charges before confirming.")
        # Reserve once before POST. A timeout cannot safely be retried as another generation.
        receipt = {"owner": oid, "path": record["path"], "revision": record["revision"],
                   "submitted": int(time.time()), "models": [m["model"] for m in details["models"]],
                   "inputs": details["inputs"]}
        decision = self.governance.reserve(uid, record, receipt, details)
        if decision:
            return decision
        try:
            self.store.upload_blob("jobs/" + uid, json.dumps(receipt).encode(), overwrite=False)
        except ResourceExistsError:
            return {"job_id": uid, "already_attempted": True}
        try:
            response = self.studio.request("/prompt", {
                "prompt_id": uid, "prompt": prompt, "extra_data": {"extra_pnginfo": {"workflow": saved["workflow"]}}})
        except JobRejected as exc:
            self.store.upload_blob("results/" + uid, json.dumps(
                {"id": uid, "status": "rejected", "error": str(exc), "outputs": []}).encode(), overwrite=False)
            raise
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(f"Submission uncertain. Check job {uid} before any further action.") from exc
        if response.get("prompt_id") != uid:
            raise ToolError(f"Unexpected job receipt. Check job {uid} and the queue before retrying.")
        return {"job_id": uid, "status": "submitted",
                "invalid_nodes": sorted(response.get("node_errors", {})), **receipt}

    def listing(self, status, offset, limit):
        if status not in ("all", "active", "pending", "in_progress", "completed", "failed", "cancelled"):
            raise ToolError("Invalid job status.")
        if offset < 0 or not 1 <= limit <= 100:
            raise ToolError("Use a nonnegative offset and a limit of 1–100.")
        filters = {} if status == "all" else {"status": "pending,in_progress" if status == "active" else status}
        page = self.studio.request("/api/jobs", limit=limit, offset=offset, **filters)
        return {"jobs": [summary(job) for job in page["jobs"]], "pagination": page["pagination"]}

    def status(self, uid, wait_seconds=0):
        check_id(uid)
        if not 0 <= wait_seconds <= 30:
            raise ToolError("Wait for 0–30 seconds per call.")
        receipt = self.record("jobs/" + uid)
        deadline = time.monotonic() + wait_seconds
        while True:
            try:
                job = self.studio.request("/api/jobs/" + uid)
            except JobNotFound:
                if not receipt:
                    raise
                snapshot = self.record("results/" + uid)
                if snapshot:
                    return {**snapshot, "submission": receipt, "from_history": True}
                return {"id": uid, "status": "cancellation_requested" if self.record("cancel/" + uid) else "unknown",
                        "submission": receipt}
            if job["status"] not in ACTIVE or time.monotonic() >= deadline:
                break
            time.sleep(min(2, max(0, deadline - time.monotonic())))
        result = {**summary(job), "submission": receipt, "outputs": list(outputs(job))}
        error = job.get("execution_error")
        if error:
            result["error"] = {k: error.get(k) for k in ("node_id", "node_type", "exception_type")}
        if receipt and result["status"] in {"completed", "failed", "cancelled"}:
            try:
                self.store.upload_blob("results/" + uid, json.dumps(result).encode(), overwrite=False)
            except ResourceExistsError:
                pass
        return result

    def cancel(self, uid, user):
        check_id(uid)
        receipt = self.record("jobs/" + uid)
        if not receipt or (receipt["owner"] != user["object_id"] and user["role"] != "Owner"):
            raise ToolError("Only your own MCP jobs or MCP jobs managed by the Owner can be cancelled.")
        response = self.studio.request("/api/jobs/" + uid + "/cancel", {})
        if response["cancelled"]:
            self.store.upload_blob("cancel/" + uid, json.dumps({"actor": user["object_id"]}).encode(), overwrite=True)
        return {"job_id": uid, "cancellation_dispatched": response["cancelled"],
                "notice": "Check get_job. A provider request already submitted may continue and be billed."}
