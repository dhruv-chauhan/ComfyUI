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
from job_control import Jobs, compile_graph
from mcp_transfer import transfer
from studio import JobNotFound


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
    assert jobs.status(uid)["status"] == "cancelled"
