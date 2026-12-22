"""MCP policy, owner reviews and usage reservations in one conditional blob."""
import json
import logging
import time
from datetime import datetime, timezone
from typing import Literal

from azure.core import MatchConditions
from azure.core.exceptions import ResourceExistsError, ResourceModifiedError
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field

from validation import MODELS

READ = {"whoami", "get_governance", "list_foundry_models", "list_nodes", "get_node_schema", "list_workflows",
        "get_workflow", "get_workflow_version", "list_workflow_versions", "validate_workflow",
        "list_media", "get_media", "download_media", "list_jobs", "get_job"}
EDIT = {"create_workflow", "duplicate_workflow", "update_workflow", "restore_workflow", "upload_media",
        "copy_output_to_input", "preview_job"}


class Member(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    access: Literal["Owner", "Creator", "Editor", "Viewer", "Suspended"]
    daily: int | None = Field(None, ge=1, le=1000000)


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: Literal["open", "review", "paused"] = "open"
    monthly: int | None = Field(None, ge=1, le=1000000)
    blocked: list[str] = Field(default_factory=list)
    members: dict[str, Member]


class Conflict(Exception):
    """The displayed policy or approval request is no longer current."""


def event(state, actor, action, detail, uid=None):
    entry = {"at": int(time.time()), "actor": actor, "action": action, "detail": detail, "id": uid}
    state["events"] = [entry, *state["events"][:99]]


def roll(state, now):
    date = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
    if state.get("month") != date[:7]:
        state.update(month=date[:7], used=0, by_user={})
    if state.get("day") != date:
        state.update(day=date, today={})
    state["requests"] = {k: v for k, v in state["requests"].items() if v["expires"] > now}


class Governance:
    def __init__(self, container, owner, creators, names=None):
        self.blob = container.get_blob_client("governance/studio.json")
        self.owner = owner
        self.roster = {owner: "Owner", **{c: "Creator" for c in creators if c and c != owner}}
        self.names = names or {}

    def initialize(self):
        """Only the owner can explicitly initialize a new store, never overwrite one."""
        state = {"revision": 0, "policy": Policy(members={}).model_dump(), "events": [], "requests": {}}
        event(state, self.owner, "Initialized", "Owner created the initial policy")
        try:
            self.blob.upload_blob(json.dumps(state).encode(), overwrite=False)
        except ResourceExistsError as exc:
            raise Conflict("Policy already exists. Refresh the dashboard.") from exc

    def load(self):
        data = self.blob.download_blob()
        state = json.loads(data.readall())
        policy = Policy.model_validate(state["policy"])
        policy.members = {oid: policy.members.get(oid, Member(access=role)) for oid, role in self.roster.items()}
        for oid, member in policy.members.items():
            if (oid == self.owner) != (member.access == "Owner"):
                member.access = self.roster[oid]
        state["policy"] = policy.model_dump()
        roll(state, int(time.time()))
        return state, data.properties.etag

    def change(self, mutate):
        for _ in range(6):
            state, etag = self.load()
            previous = state["events"]
            result = mutate(state)
            try:
                self.blob.upload_blob(json.dumps(state).encode(), overwrite=True, etag=etag,
                                      match_condition=MatchConditions.IfNotModified)
            except (ResourceModifiedError, ResourceExistsError):
                continue
            if state["events"] is not previous:
                logging.info("governance %s", json.dumps(state["events"][0]))
            return result
        raise Conflict("Studio busy. Refresh and try again.")

    def dashboard(self):
        state, _ = self.load()
        return {**state, "names": self.names, "models": list(MODELS.values()), "owner": self.owner}

    def save(self, revision, raw):
        policy = Policy.model_validate(raw)
        if (set(policy.members) != set(self.roster) or set(policy.blocked) - set(MODELS.values())
                or any((oid == self.owner) != (m.access == "Owner") for oid, m in policy.members.items())):
            raise ValueError("Invalid members or model selection.")

        def update(state):
            if state["revision"] != revision:
                raise Conflict("Policy changed. Refresh before saving.")
            before = state["policy"]
            after = policy.model_dump()
            changes = []
            for key in ("mode", "monthly", "blocked"):
                if before[key] != after[key]:
                    changes.append(f"{key} = {after[key]}")
            for oid, member in after["members"].items():
                if before["members"][oid] != member:
                    changes.append(f"{oid} {member['access']} daily {member['daily'] or 'unlimited'}")
            state.update(policy=after, revision=revision + 1)
            for item in state["requests"].values():
                if item["status"] in ("pending", "approved"):
                    item["status"] = "invalidated"
            event(state, self.owner, "Policy saved", " · ".join(changes) or "No changes")

        self.change(update)

    def decide(self, uid, decision):
        if decision not in ("approved", "denied"):
            raise ValueError("Invalid review decision.")

        def update(state):
            item = state["requests"].get(uid)
            if not item or item["status"] != "pending":
                raise Conflict("Request expired or already decided.")
            item["status"] = decision
            event(state, self.owner, decision.capitalize(), item["path"], uid)

        self.change(update)

    def authorize(self, oid, tool):
        state, _ = self.load()
        member = state["policy"]["members"][oid]
        access = member["access"]
        if (access == "Suspended" or access == "Viewer" and tool not in READ
                or access == "Editor" and tool not in READ | EDIT):
            raise ToolError(f"Studio access is {access}. This action is unavailable.")
        return access

    def report(self, oid, uid=None):
        state, _ = self.load()
        policy = state["policy"]
        request = state["requests"].get(uid)
        return {**policy["members"][oid], "mode": policy["mode"], "blocked": policy["blocked"],
                "used_today": state["today"].get(oid, 0), "monthly": policy["monthly"],
                "studio_used_month": state["used"], "timezone": "UTC",
                "review": request["status"] if request and request["owner"] == oid else None}

    def reserve(self, uid, record, receipt, details):
        oid = receipt["owner"]
        models = receipt["models"]
        count = len(models)

        def update(state):
            policy = state["policy"]
            member = policy["members"][oid]
            today = state["today"].get(oid, 0)
            review = state["requests"].get(uid)
            path = record["path"]

            def reject(reason):
                event(state, oid, "Blocked", reason + " · " + path, uid)
                return {"error": reason}

            if record["expires"] <= time.time():
                return reject("Preview expired. Preview again.")
            if review and review["status"] == "reserved":
                event(state, oid, "Repeat prevented", path, uid)
                return {"job_id": uid, "already_attempted": True}
            if member["access"] not in ("Creator", "Owner"):
                return reject("Execution is disabled for this member.")
            if review and review["status"] in ("denied", "invalidated"):
                return reject("Review denied or policy changed. Preview again.")
            if count:
                if policy["mode"] == "paused":
                    return reject("Paid MCP submissions are paused.")
                if set(models) & set(policy["blocked"]):
                    return reject("This preview includes a disabled Foundry model.")
                if member["daily"] and today + count > member["daily"]:
                    return reject("Daily Foundry call limit reached.")
                if policy["monthly"] and state["used"] + count > policy["monthly"]:
                    return reject("Monthly studio call limit reached.")
                if policy["mode"] == "review" and oid != self.owner:
                    if not review:
                        if sum(r["status"] == "pending" for r in state["requests"].values()) >= 50:
                            return reject("Review queue full.")
                        review = {"status": "pending", "owner": oid, "path": path,
                                  "expires": record["expires"], "fingerprint": record["fingerprint"],
                                  "models": models, "inputs": list(details["inputs"]),
                                  "settings": [{k: v for k, v in m["settings"].items()
                                                if k in ("duration", "resolution", "fps", "width", "height",
                                                         "quality", "size", "take", "generate_audio")}
                                               for m in details["models"]]}
                        state["requests"][uid] = review
                        event(state, oid, "Review requested", path, uid)
                    if review["fingerprint"] != record["fingerprint"]:
                        return reject("Review does not match the preview.")
                    if review["status"] != "approved":
                        return {"preview_id": uid, "status": "pending_owner_approval", "expires": record["expires"],
                                "next": "No job queued. Check get_governance with preview_id, then submit this same preview once approved."}
                state["used"] += count
                state["today"][oid] = today + count
                state["by_user"][oid] = state["by_user"].get(oid, 0) + count
            state["requests"][uid] = {"status": "reserved", "owner": oid, "expires": record["expires"]}
            event(state, oid, "Reserved", path + " · " + (", ".join(models) or "Local"), uid)

        result = self.change(update)
        if result and "error" in result:
            raise ToolError(result["error"])
        return result
