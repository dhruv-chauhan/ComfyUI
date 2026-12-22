import time
from types import SimpleNamespace

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from governance import Conflict, Governance

MODEL = "Fal-Kling-V3-Pro"


@pytest.fixture
def gov(memory_blob):
    service = Governance(SimpleNamespace(get_blob_client=lambda _: memory_blob), "owner", ["guest"])
    service.initialize()
    return service


def reserve(gov, uid="first", oid="guest", count=1):
    return gov.reserve(uid, {"path": "film.json", "expires": int(time.time()) + 900, "fingerprint": "saved"},
                       {"owner": oid, "models": [MODEL] * count},
                       {"inputs": {}, "models": [{"settings": {"prompt": "secret", "take": 1}}] * count})


def save(gov, **changes):
    state = gov.dashboard()
    gov.save(state["revision"], {**state["policy"], **changes})


def test_review(gov):
    save(gov, mode="review")
    assert reserve(gov)["status"] == "pending_owner_approval"
    assert gov.report("guest", "first")["review"] == "pending"
    assert "secret" not in str(gov.dashboard())
    assert gov.dashboard()["used"] == 0
    gov.decide("first", "approved")
    with pytest.raises(Conflict):
        gov.decide("first", "denied")
    assert reserve(gov) is None
    assert reserve(gov)["already_attempted"]
    assert gov.dashboard()["used"] == 1
    reserve(gov, "second")
    gov.decide("second", "denied")
    with pytest.raises(ToolError, match="denied"):
        reserve(gov, "second")
    assert reserve(gov, "third", oid="owner") is None


def test_policy_change_invalidates_approval(gov):
    save(gov, mode="review")
    reserve(gov)
    gov.decide("first", "approved")
    save(gov, mode="open")
    with pytest.raises(ToolError, match="changed"):
        reserve(gov)


def test_suspension_and_roles(gov):
    for access in ["Viewer", "Editor", "Suspended"]:
        members = gov.dashboard()["policy"]["members"]
        members["guest"]["access"] = access
        save(gov, members=members)
        with pytest.raises(ToolError):
            gov.authorize("guest", "submit_job")
        if access == "Editor":
            assert gov.authorize("guest", "upload_media") == "Editor"
        else:
            with pytest.raises(ToolError):
                gov.authorize("guest", "upload_media")
        if access != "Suspended":
            assert gov.authorize("guest", "download_media") == access


def test_owner_is_fixed(gov):
    for who, access in [("guest", "Owner"), ("owner", "Creator")]:
        members = gov.dashboard()["policy"]["members"]
        members[who]["access"] = access
        with pytest.raises(ValueError):
            save(gov, members=members)
    with pytest.raises(ValueError):
        save(gov, blocked=["unknown"])
    with pytest.raises(ValueError):
        save(gov, monthly=-1)


def test_pause_and_block(gov):
    save(gov, mode="paused")
    with pytest.raises(ToolError, match="paused"):
        reserve(gov, oid="owner")
    assert reserve(gov, count=0) is None
    save(gov, mode="open", blocked=[MODEL])
    with pytest.raises(ToolError, match="disabled"):
        reserve(gov, "blocked")
    assert gov.dashboard()["used"] == 0


def test_daily_and_monthly(gov, monkeypatch):
    now = 1769817600  # 31 Jan 2026 UTC
    monkeypatch.setattr(time, "time", lambda: now)
    members = gov.dashboard()["policy"]["members"]
    members["guest"]["daily"] = 2
    save(gov, members=members, monthly=3)
    reserve(gov, count=2)
    with pytest.raises(ToolError, match="Daily"):
        reserve(gov, "second")
    with pytest.raises(ToolError, match="Monthly"):
        reserve(gov, "owner2", oid="owner", count=2)
    now += 86400
    assert gov.dashboard()["used"] == 0
    assert gov.report("guest")["used_today"] == 0
    reserve(gov, "fourth")
    now += 86400
    assert gov.report("guest")["used_today"] == 0
    assert gov.dashboard()["used"] == 1


def test_race_for_final_call(gov, memory_blob, monkeypatch):
    save(gov, monthly=1)
    upload = memory_blob.upload_blob

    def interleave(*args, **kwargs):
        monkeypatch.setattr(memory_blob, "upload_blob", upload)
        reserve(gov, "winner", "owner")
        return upload(*args, **kwargs)

    monkeypatch.setattr(memory_blob, "upload_blob", interleave)
    with pytest.raises(ToolError, match="Monthly"):
        reserve(gov, "loser")
    assert gov.dashboard()["by_user"] == {"owner": 1}
