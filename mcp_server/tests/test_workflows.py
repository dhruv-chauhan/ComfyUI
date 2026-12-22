from contextlib import nullcontext
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from mcp.server.fastmcp.exceptions import ToolError

from foundry_workflow import inputs, workflow
from studio import Studio, path_key
from validation import validate


@pytest.fixture
def studio():
    files = {}
    def backend(request):
        path = request.url.path
        assert path.startswith("/userdata/workflows/")
        if request.method == "POST":
            if path in files and request.url.params["overwrite"] == "false":
                return httpx.Response(409)
            files[path] = request.content
            return httpx.Response(200, json=path)
        return httpx.Response(200, content=files[path])

    instance = Studio()
    instance.identity = Mock()
    instance.identity.get_token.return_value.token = "test"
    instance.client = httpx.Client(base_url="https://example.org", transport=httpx.MockTransport(backend))
    history = instance.history = Mock()
    history.get_blob_client.return_value.acquire_lease.return_value = nullcontext()
    blobs = {}
    def upload(key, data, metadata, overwrite):
        assert not overwrite and key not in blobs
        blobs[key] = SimpleNamespace(metadata=metadata, readall=lambda: data)

    history.upload_blob.side_effect = upload
    history.list_blobs.side_effect = lambda **kw: [b for k, b in blobs.items() if k.startswith(kw["name_starts_with"])]
    history.download_blob.side_effect = blobs.__getitem__
    widgets = dict.fromkeys(inputs(), ["STRING"])
    widgets.update(duration=[["5", "6"]], generate_audio=["BOOLEAN"], take=["INT", {"min": 1}])
    instance.schemas = lambda: {
        "FoundryKlingTextToVideo": {"input": {"required": widgets}, "output": ["VIDEO", "STRING"]},
        "SaveVideo": {"input": {"required": {"video": ["VIDEO"]}}, "output": []},
    }
    return instance


def test_edits(studio):
    name = "Team/Shot 01.json"
    first = studio.save(name, workflow(), "guest", "create")
    with pytest.raises(ToolError, match="already exists"):
        studio.save(name, workflow(), "owner", "create")
    edited = deepcopy(workflow())
    edited["nodes"][0]["widgets_values"][0] = "Rain at dawn"
    second = studio.save(name, edited, "owner", "update", first["revision"])
    assert studio.read(name)["workflow"] == edited
    with pytest.raises(ToolError, match="conflict"):
        studio.save(name, workflow(), "guest", "update", first["revision"])
    original = studio.historical(name, first["version"])
    restored = studio.save(name, original, "guest", "restore", second["revision"])
    assert restored["revision"] == first["revision"]
    assert studio.versions(name)[0]["actor"] == "guest"
    assert len(studio.versions(name)) == 5


@pytest.mark.parametrize("name", ["../secrets.json", "%2e%2e/x.json", "A/./x.json", "/x.json",
                                  "path\\x.json", "foo.json?x", "a/../b.json", "config.yaml", "foo./x.json",
                                  "Team/move/story.json", "move/x.json"])
def test_reject_path(name):
    with pytest.raises(ToolError):
        path_key(name)


def test_starter(studio):
    with pytest.raises(ToolError, match="reserved"):
        studio.save("FOUNDRY-kling-first-video.json", workflow(), "owner", "update", "stale")


def test_bad_graph(studio):
    graph = workflow()
    graph["nodes"][0]["widgets_values"][1] = "999"
    graph["links"][0][-1] = "AUDIO"
    errors = validate(graph, studio.schemas())
    assert len(errors) == 2
    graph["nodes"][0]["type"] = "Unknown"
    with pytest.raises(ToolError, match="not installed"):
        studio.save("broken.json", graph, "guest", "create")
    studio.history.upload_blob.assert_not_called()


def test_invalid_last_link_and_duplicate_reference(studio):
    graph = workflow()
    graph["last_link_id"] = True
    assert validate(graph, studio.schemas())
    graph["last_link_id"] = 1
    graph["nodes"][0]["outputs"][0]["links"].append(1)
    assert validate(graph, studio.schemas())
