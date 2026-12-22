import asyncio
import base64
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from azure.core.exceptions import ResourceNotFoundError
from mcp.server.fastmcp.exceptions import ToolError

import media_store
import foundry_workflow
import media_workflow
from foundry_workflow import graph, inputs, workflow
from governance import Governance
from job_control import Jobs, compile_graph, video_inputs
from mcp_transfer import transfer
from studio import JobNotFound, JobRejected


@pytest.fixture
def media(tmp_path, monkeypatch):
    root = tmp_path / "studio"
    (root / "input").mkdir(parents=True)
    (root / "output").mkdir()
    monkeypatch.setattr(media_store, "ROOT", root)
    return root


@pytest.mark.parametrize("path", ["../state.json", "/input/x.png", "input/../output/test.png",
                                  "input/a\\b.mov", "input/.hidden.wav", "user/x.mp4", "output/x.json"])
def test_path_boundary(media, path):
    with pytest.raises(ToolError):
        media_store.resolve(path)


def test_upload(media):
    data = base64.b64encode(b"RIFF0000WAVE").decode()
    start = media_store.upload("a", "audio.wav", data, "", 0, False, "")
    assert not media_store.browse("all", "all", "", 0, 10)["items"]
    for user, offset in (("b", 12), ("a", 1)):
        with pytest.raises(ToolError):
            media_store.upload(user, "audio.wav", data, start["upload_id"], offset, True, "")
    with pytest.raises(ToolError):
        media_store.upload("a", "test.mp4", data, "", 0, True, "")
    with pytest.raises(ToolError):
        media_store.upload("a", "audio.wav", data, "", 0, True, "wrong")
    with pytest.raises(ToolError):
        media_store.upload("a", "../audio.wav", data, "", 0, True, "")


def test_round_trip(media, tmp_path):
    async def call(name, **kwargs):
        if name == "upload_media":
            return media_store.upload("a", **kwargs)
        if name == "get_media":
            return media_store.describe(media_store.resolve(kwargs["path"]))
        return media_store.read_chunk(**kwargs)

    source = tmp_path / "scene.mp4"
    source.write_bytes(b"0000ftyp" + b"x" * 1200000)
    uploaded = asyncio.run(transfer(call, "upload", source, None))
    assert media_store.browse("input", "video", "scene", 0, 5)["total"] == 1
    dest = tmp_path / "retrieved.mp4"
    downloaded = asyncio.run(transfer(call, "download", dest, uploaded["path"]))
    assert uploaded["sha256"] == downloaded["sha256"]
    assert source.read_bytes() == dest.read_bytes()
    with pytest.raises(FileExistsError):
        asyncio.run(transfer(call, "download", dest, uploaded["path"]))


@pytest.fixture
def jobs():
    blobs = {}
    studio = Mock()
    def read(key):
        if key not in blobs:
            raise ResourceNotFoundError("missing")
        return SimpleNamespace(readall=lambda: blobs[key])

    def write(key, data, overwrite):
        assert overwrite or key not in blobs
        blobs[key] = data

    studio.history.download_blob.side_effect = read
    studio.history.upload_blob.side_effect = write
    studio.read.return_value = {"workflow": workflow(), "revision": "first"}
    widgets = dict.fromkeys(inputs(), ["STRING"])
    widgets.update(duration=[["5", "6"]], generate_audio=["BOOLEAN"], take=["INT", {"min": 1}])
    studio.schemas.return_value = {
        "FoundryKlingTextToVideo": {"input": {"required": widgets}, "output": ["VIDEO", "STRING"]},
        "SaveVideo": {"input": {"required": {"video": ["VIDEO"]}}, "output": []},
    }
    return Jobs(studio, Mock(reserve=Mock(return_value=None)))


def test_compile_matches_starter(jobs):
    prompt, plan = compile_graph(workflow(), jobs.studio.schemas())
    assert prompt == graph()
    assert plan["requires_paid_confirmation"]
    bad = workflow()
    bad["nodes"][1]["widgets_values"][0] = "../escape"
    with pytest.raises(ToolError):
        compile_graph(bad, jobs.studio.schemas())


def starters():
    for name in foundry_workflow.NODE_IDS:
        yield foundry_workflow, name, None
        if name != "kling":
            yield foundry_workflow, name, "frame.png"
    for name in media_workflow.MODELS:
        yield media_workflow, name, None
        if not media_workflow.is_audio(name):
            yield media_workflow, name, "frame.png"


@pytest.mark.parametrize("module,model,image", list(starters()))
def test_all_starter_prompts(media, jobs, module, model, image):
    editor = module.workflow(model, image="" if image else None)
    nodes = editor["nodes"]
    fields = {k: [{str: "STRING", bool: "BOOLEAN", float: "FLOAT", int: "INT"}[type(v)]]
              for k, v in module.inputs(model=model).items()}
    schemas = {
        n["type"]: {"input": {"required": {s["name"]: [s["type"]] for s in n["inputs"]}},
                    "output": [s["type"] for s in n["outputs"]]} for n in nodes}
    model_schema = schemas[nodes[0]["type"]]
    model_schema["input"] = {"required": fields, "optional": model_schema["input"]["required"]}
    jobs.studio.read.side_effect = lambda path: {"workflow": deepcopy(editor), "revision": "saved"}
    jobs.studio.schemas.return_value = schemas
    (media / "input/frame.png").write_bytes(b"test")
    overrides = {"3": "input/frame.png"} if image else {}
    _, prompt, details, _ = jobs.plan("shot.json", overrides)
    assert prompt == module.graph(model=model, image=image)
    assert details["requires_paid_confirmation"]
    if image:
        assert editor["nodes"][2]["widgets_values"][0] == ""
        uid = jobs.preview("shot.json", "guest", overrides)["preview_id"]
        (media / "input/frame.png").write_bytes(b"changed")
        with pytest.raises(ToolError, match="changed"):
            jobs.submit(uid, "guest", True)
        jobs.studio.request.assert_not_called()


def test_preflight_and_idempotence(jobs):
    uid = jobs.preview("shot.json", "guest")["preview_id"]
    with pytest.raises(ToolError, match="Unknown preview"):
        jobs.submit(uid, "owner", True)
    with pytest.raises(ToolError, match="approval"):
        jobs.submit(uid, "guest", False)
    jobs.studio.request.assert_not_called()
    jobs.studio.request.return_value = {"prompt_id": uid}
    assert jobs.submit(uid, "guest", True)["job_id"] == uid
    assert jobs.submit(uid, "guest", True)["already_attempted"]
    jobs.studio.request.assert_called_once()


def test_creator_review_applies_to_exactly_one_submission(jobs, memory_blob):
    gov = Governance(SimpleNamespace(get_blob_client=lambda _: memory_blob), "owner", ["guest"])
    gov.initialize()
    gov.save(0, {**gov.dashboard()["policy"], "mode": "review", "monthly": 1})
    jobs.governance = gov
    uid = jobs.preview("shot.json", "guest")["preview_id"]
    assert jobs.submit(uid, "guest", True)["status"] == "pending_owner_approval"
    jobs.studio.request.assert_not_called()
    gov.decide(uid, "approved")
    jobs.studio.request.return_value = {"prompt_id": uid}
    assert jobs.submit(uid, "guest", True)["status"] == "submitted"
    assert jobs.submit(uid, "guest", True)["already_attempted"]
    second = jobs.preview("other.json", "guest")["preview_id"]
    with pytest.raises(ToolError, match="Monthly"):
        jobs.submit(second, "guest", True)
    assert gov.report("guest")["studio_used_month"] == 1
    jobs.studio.request.assert_called_once()


def test_changed_graph(jobs):
    uid = jobs.preview("shot.json", "guest")["preview_id"]
    jobs.studio.read.return_value["revision"] = "new"
    with pytest.raises(ToolError, match="changed"):
        jobs.submit(uid, "guest", True)
    jobs.studio.request.assert_not_called()


def test_uncertain_submission(jobs):
    uid = jobs.preview("shot.json", "guest")["preview_id"]
    jobs.studio.request.side_effect = TimeoutError()
    with pytest.raises(ToolError, match="uncertain"):
        jobs.submit(uid, "guest", True)
    assert jobs.submit(uid, "guest", True)["already_attempted"]
    jobs.studio.request.assert_called_once()


def test_cancellation(jobs):
    uid = jobs.preview("shot.json", "owner")["preview_id"]
    jobs.studio.request.return_value = {"prompt_id": uid}
    jobs.submit(uid, "owner", True)
    with pytest.raises(ToolError):
        jobs.cancel(uid, {"object_id": "guest", "role": "Creator"})
    jobs.studio.request.return_value = {"cancelled": True}
    jobs.cancel(uid, {"object_id": "owner", "role": "Owner"})
    jobs.studio.request.assert_called_with(f"/api/jobs/{uid}/cancel", {})
    jobs.studio.request.side_effect = JobNotFound()
    assert jobs.status(uid)["status"] == "cancellation_requested"


def test_terminal_receipt_survives_history_loss(jobs):
    uid = jobs.preview("shot.json", "guest")["preview_id"]
    jobs.studio.request.return_value = {"prompt_id": uid}
    jobs.submit(uid, "guest", True)
    jobs.studio.request.return_value = {"id": uid, "status": "completed",
                                        "workflow": {"prompt": "PRIVATE"}, "outputs": {}}
    assert jobs.status(uid)["status"] == "completed"
    jobs.studio.request.side_effect = JobNotFound()
    cached = jobs.status(uid)
    assert cached["status"] == "completed" and cached["from_history"]
    assert "PRIVATE" not in str(cached)


def test_rejected_status(jobs):
    uid = jobs.preview("shot.json", "guest")["preview_id"]
    jobs.studio.request.side_effect = JobRejected("Check node 2")
    with pytest.raises(JobRejected):
        jobs.submit(uid, "guest", True)
    jobs.studio.request.side_effect = JobNotFound()
    assert jobs.status(uid)["status"] == "rejected"
    assert jobs.submit(uid, "guest", True)["already_attempted"]


def test_load_video_and_reuse(media, jobs):
    output = media / "output" / "shot.mp4"
    output.write_bytes(b"0000ftypmp42")
    item = media_store.reuse_output("output/shot.mp4")
    assert media_store.resolve(item["path"]).read_bytes() == output.read_bytes()
    assert media_store.reuse_output("output/shot.mp4")["path"] != item["path"]
    with pytest.raises(ToolError):
        media_store.reuse_output(item["path"])
    schema = jobs.studio.schemas()
    schema["LoadVideo"] = {"input": {"required": {"file": ["COMBO"]}}, "output": ["VIDEO"]}
    editor = workflow()
    editor["nodes"][0].update(type="LoadVideo", widgets_values=[item["input_name"]])
    prompt, details = compile_graph(editor, schema)
    assert prompt["1"]["inputs"] == {"file": item["input_name"]}
    assert not details["requires_paid_confirmation"]


def test_video_options():
    schema = {"input": {"optional": {
        k: ["COMBO", {"options": [v]}] for k, v in zip(
            ("bit_depth", "color_space", "chroma_subsampling", "codec"), (8, "sRGB", "420", "none"))}}}
    node = {"widgets_values": [24, 8, "sRGB", "420", "none"]}
    assert video_inputs(node, schema) == {"fps": 24, "bit_depth": 8, "color_space": "sRGB",
                                        "chroma_subsampling": "420", "codec": "none"}
    node["inputs"] = [{"name": "fps", "link": 2}]
    assert "fps" not in video_inputs(node, schema)
    node["widgets_values"][-1] = "invalid"
    with pytest.raises(ToolError):
        video_inputs(node, schema)


def test_reject_disconnected_paid_nodes(jobs):
    editor = workflow()
    extra = deepcopy(editor["nodes"][0])
    extra.update(id=3, outputs=[])
    editor["last_node_id"] = 3
    editor["nodes"].append(extra)
    with pytest.raises(ToolError, match="Save node"):
        compile_graph(editor, jobs.studio.schemas())
