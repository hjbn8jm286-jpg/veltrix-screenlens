"""Perpetual congress engine — Phase 1 core."""
from __future__ import annotations

import hashlib
import json
import secrets
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .constitutio import Constitutio, GovernanceTemplate, new_charter
from .ids import Authorization, CongressId, EntityId, RuntimeId, SessionId, TaskId, TopicId
from .lifecycle import (
    ActivityState,
    CongressAxes,
    CongressLifecycle,
    FreezeState,
    TaskRecord,
    TaskState,
    Topic,
    TopicState,
)
from .persistence import CongressStore


class CongressError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass
class Member:
    entity_id: str
    display: str
    joined_at: float = field(default_factory=time.time)
    exited_at: Optional[float] = None
    history_retained: bool = True


@dataclass
class Checkpoint:
    congress_id: str
    charter_fp: str
    auth_generations: dict[str, int]
    task_states: dict[str, str]
    topic_states: dict[str, str]
    evidence_refs: list[str]
    budget_reserved: int
    created_at: float = field(default_factory=time.time)
    sha256: str = ""

    def seal(self) -> "Checkpoint":
        payload = {
            "congress_id": self.congress_id,
            "charter_fp": self.charter_fp,
            "auth_generations": self.auth_generations,
            "task_states": self.task_states,
            "topic_states": self.topic_states,
            "evidence_refs": self.evidence_refs,
            "budget_reserved": self.budget_reserved,
            "created_at": self.created_at,
        }
        self.sha256 = hashlib.sha256(
            json.dumps(payload, sort_keys=True).encode("utf-8")
        ).hexdigest()
        return self


class UniversalCongress:
    """Long-lived logical congress with orthogonal session/activity axes."""

    def __init__(self, store_root: Path, runtime_id: Optional[str] = None):
        self.store = CongressStore(Path(store_root))
        self.runtime_id = runtime_id or RuntimeId().value
        self.congress_id = ""
        self.domain_id = ""
        self.charter: Optional[Constitutio] = None
        self.axes = CongressAxes()
        self.members: dict[str, Member] = {}
        self.auths: dict[str, Authorization] = {}
        self.session: Optional[str] = None
        self.media_room: Optional[str] = None
        self.checkpoint: Optional[Checkpoint] = None
        self.evidence: list[dict[str, Any]] = []
        self.budget_spent = 0
        self.budget_reserved = 0
        self._wake_nonces: set[str] = set()
        self._completed_tasks: set[str] = set()

    # ---- construction ----
    def create(
        self,
        mission: str,
        admin_display: str,
        template: GovernanceTemplate = "single_admin",
        co_admin_display: Optional[str] = None,
        domain_id: Optional[str] = None,
    ) -> dict[str, Any]:
        if self.congress_id:
            raise CongressError("ALREADY_EXISTS", "congress already created")
        admin = EntityId().value
        co = EntityId().value if template == "co_governance" else None
        self.congress_id = CongressId().value
        self.domain_id = domain_id or f"dom_{secrets.token_hex(8)}"
        self.charter = new_charter(
            self.congress_id,
            mission,
            template,
            admin,
            co if template == "co_governance" else None,
        )
        self.members[admin] = Member(admin, admin_display)
        if co and co_admin_display:
            self.members[co] = Member(co, co_admin_display)
        self.auths[admin] = Authorization(
            entity_id=admin,
            congress_id=self.congress_id,
            generation=1,
            scopes=("admin", "participate", "task", "amend"),
        )
        if co:
            self.auths[co] = Authorization(
                entity_id=co,
                congress_id=self.congress_id,
                generation=1,
                scopes=("admin", "participate", "task", "amend"),
            )
        self.axes.lifecycle = CongressLifecycle.ACTIVE
        self._evidence("create", {"congress_id": self.congress_id, "admins": list(self.charter.administrators)})
        self.persist()
        return {
            "congress_id": self.congress_id,
            "admin_entity": admin,
            "co_admin_entity": co,
            "domain_id": self.domain_id,
            "charter_fp": self.charter.fingerprint(),
        }

    def join(self, display: str, inviter: str, scopes: tuple[str, ...] = ("participate", "task")) -> dict[str, Any]:
        self._require_thawed_for_ordinary()
        inv = self._auth(inviter, need="admin")
        if not inv:
            # allow existing admin participate invite via admin scope only
            raise CongressError("UNAUTHORIZED", "inviter lacks admin")
        ok, reason = self.axes.allow_new_work()
        if not ok and self.axes.lifecycle not in {CongressLifecycle.ACTIVE, CongressLifecycle.WAITING, CongressLifecycle.DORMANT}:
            raise CongressError("STATE", reason)
        if self.axes.lifecycle == CongressLifecycle.DORMANT:
            raise CongressError("DORMANT", "wake before join")
        eid = EntityId().value
        self.members[eid] = Member(eid, display)
        assert self.charter is not None
        if eid not in self.charter.members:
            self.charter.members.append(eid)
        self.charter.roles[eid] = list(scopes)
        self.auths[eid] = Authorization(
            entity_id=eid,
            congress_id=self.congress_id,
            generation=1,
            scopes=scopes,
        )
        self._evidence("join", {"entity_id": eid, "display": display})
        self.persist()
        return {"entity_id": eid, "auth_id": self.auths[eid].auth_id}

    def exit_member(self, entity_id: str) -> dict[str, Any]:
        m = self.members.get(entity_id)
        if not m:
            raise CongressError("NOT_FOUND", "member")
        m.exited_at = time.time()
        m.history_retained = True
        # revoke future auth; history kept
        if entity_id in self.auths:
            self.auths[entity_id].revoked = True
        self._evidence("exit_member", {"entity_id": entity_id, "history_retained": True})
        self.persist()
        return {"entity_id": entity_id, "history_retained": True, "congress_alive": self.axes.lifecycle != CongressLifecycle.TERMINATED}

    # ---- sessions (media) ----
    def open_session(self, actor: str, media_room: Optional[str] = None) -> dict[str, Any]:
        self._require_auth(actor, "participate")
        self._require_thawed_for_ordinary()
        if self.axes.lifecycle == CongressLifecycle.HIBERNATED:
            raise CongressError("HIBERNATED", "restore before session")
        if self.axes.lifecycle == CongressLifecycle.DORMANT:
            raise CongressError("DORMANT", "wake before session")
        self.session = SessionId().value
        self.media_room = media_room
        self.axes.activity = ActivityState.LIVE
        if self.axes.lifecycle == CongressLifecycle.CREATED:
            self.axes.lifecycle = CongressLifecycle.ACTIVE
        self._evidence("open_session", {"session_id": self.session, "media_room": media_room})
        self.persist()
        return {"session_id": self.session, "congress_id": self.congress_id}

    def close_session(self, actor: str) -> dict[str, Any]:
        self._require_auth(actor, "participate")
        closed = self.session
        self.session = None
        self.axes.activity = ActivityState.CLOSED
        # logical congress remains
        self._evidence("close_session", {"closed_session": closed, "congress_id": self.congress_id})
        self.persist()
        return {
            "closed_session": closed,
            "congress_id": self.congress_id,
            "lifecycle": self.axes.lifecycle.value,
            "activity": self.axes.activity.value,
        }

    # ---- discussion / resolution / tasks ----
    def discuss_and_resolve(self, actor: str, title: str, resolution: str) -> dict[str, Any]:
        self._require_auth(actor, "participate")
        self._require_thawed_for_ordinary()
        ok, reason = self.axes.allow_new_work()
        if not ok:
            raise CongressError("REJECTED", reason)
        tid = TopicId().value
        topic = Topic(tid, title, TopicState.RESOLVED, resolution)
        self.axes.topics[tid] = topic
        self._evidence("resolve", {"topic_id": tid, "resolution": resolution})
        self.persist()
        return {"topic_id": tid, "state": topic.state.value}

    def create_task(self, actor: str, title: str, deterministic: bool = True) -> dict[str, Any]:
        self._require_auth(actor, "task")
        self._require_thawed_for_ordinary()
        ok, reason = self.axes.allow_new_work()
        if not ok:
            raise CongressError("REJECTED", reason)
        if self.budget_reserved <= 0 and self.charter and self.charter.resource_limits.get("budget_units", 0) == 0:
            # allow zero-budget deterministic local tasks
            pass
        task_id = TaskId().value
        self.axes.tasks[task_id] = TaskRecord(task_id, title, TaskState.PENDING, deterministic)
        self._evidence("create_task", {"task_id": task_id, "title": title})
        self.persist()
        return {"task_id": task_id}

    def execute_task(self, actor: str, task_id: str, runner: Optional[Callable[[], str]] = None) -> dict[str, Any]:
        self._require_auth(actor, "task")
        self._require_thawed_for_ordinary()
        ok, reason = self.axes.allow_new_work()
        if not ok:
            raise CongressError("REJECTED", reason)
        task = self.axes.tasks.get(task_id)
        if not task:
            raise CongressError("NOT_FOUND", "task")
        if task_id in self._completed_tasks or task.state == TaskState.COMPLETED:
            raise CongressError("DUPLICATE_EXEC", "task already completed — no re-exec / re-settle")
        if task.settled:
            raise CongressError("DUPLICATE_SETTLE", "already settled")
        task.state = TaskState.RUNNING
        if runner is None:
            result = f"DETERMINISTIC_OK|{task_id}|{hashlib.sha256(task.title.encode()).hexdigest()[:16]}"
        else:
            result = runner()
        task.result = result
        task.state = TaskState.COMPLETED
        task.settled = True
        task.evidence_ref = f"ev_{hashlib.sha256(result.encode()).hexdigest()[:16]}"
        self._completed_tasks.add(task_id)
        self.budget_spent += 0  # deterministic local: no market spend
        self._evidence("execute_task", {"task_id": task_id, "result": result, "settled": True})
        self.persist()
        return {"task_id": task_id, "result": result, "settled": True}

    def reserve_budget(self, actor: str, units: int) -> dict[str, Any]:
        self._require_auth(actor, "admin")
        if self.axes.freeze == FreezeState.FROZEN:
            raise CongressError("FROZEN", "no new resource spend while frozen")
        self.budget_reserved += units
        assert self.charter is not None
        self.charter.resource_limits["budget_units"] = self.budget_reserved
        self._evidence("reserve_budget", {"units": units, "reserved": self.budget_reserved})
        self.persist()
        return {"reserved": self.budget_reserved}

    def spend_budget(self, actor: str, units: int) -> dict[str, Any]:
        self._require_auth(actor, "task")
        if self.axes.freeze == FreezeState.FROZEN:
            raise CongressError("FROZEN", "no new resource spend while frozen")
        if units > self.budget_reserved - self.budget_spent:
            raise CongressError("BUDGET", "insufficient")
        self.budget_spent += units
        self._evidence("spend_budget", {"units": units, "spent": self.budget_spent})
        self.persist()
        return {"spent": self.budget_spent}

    # ---- dormancy / hibernation ----
    def sleep(self, actor: str) -> dict[str, Any]:
        self._require_auth(actor, "admin")
        if self.axes.freeze == FreezeState.FROZEN:
            raise CongressError("FROZEN", "ordinary dormancy blocked while frozen")
        self.axes.lifecycle = CongressLifecycle.DORMANT
        self.axes.activity = ActivityState.NONE
        self._evidence("sleep", {})
        self.persist()
        return {"lifecycle": self.axes.lifecycle.value}

    def wake(self, actor: str, event_nonce: str) -> dict[str, Any]:
        if event_nonce in self._wake_nonces:
            raise CongressError("DUPLICATE_WAKE", "event already consumed")
        auth = self.auths.get(actor)
        if not auth or not auth.valid(need="admin"):
            raise CongressError("UNAUTHORIZED", "wake requires valid admin auth")
        if self.axes.freeze == FreezeState.FROZEN:
            raise CongressError("FROZEN", "ordinary auto-wake refused while frozen")
        if self.axes.lifecycle not in {CongressLifecycle.DORMANT, CongressLifecycle.WAITING}:
            raise CongressError("STATE", f"cannot wake from {self.axes.lifecycle.value}")
        # revalidate generation / charter
        assert self.charter is not None
        if auth.generation < 1:
            raise CongressError("AUTH_GEN", "stale generation")
        self._wake_nonces.add(event_nonce)
        self.axes.lifecycle = CongressLifecycle.ACTIVE
        self._evidence("wake", {"nonce": event_nonce})
        self.persist()
        return {"lifecycle": self.axes.lifecycle.value}

    def hibernate(self, actor: str) -> dict[str, Any]:
        self._require_auth(actor, "admin")
        assert self.charter is not None
        # release compute/budget reservation (keep identity/charter/checkpoints)
        released = self.budget_reserved - self.budget_spent
        self.budget_reserved = self.budget_spent
        self.axes.activity = ActivityState.NONE
        self.session = None
        ck = Checkpoint(
            congress_id=self.congress_id,
            charter_fp=self.charter.fingerprint(),
            auth_generations={e: a.generation for e, a in self.auths.items()},
            task_states={t: x.state.value for t, x in self.axes.tasks.items()},
            topic_states={t: x.state.value for t, x in self.axes.topics.items()},
            evidence_refs=[e.get("id", "") for e in self.evidence],
            budget_reserved=self.budget_reserved,
        ).seal()
        self.checkpoint = ck
        self.axes.lifecycle = CongressLifecycle.HIBERNATED
        self._evidence("hibernate", {"checkpoint": ck.sha256, "budget_released": released})
        self.persist()
        return {"lifecycle": "hibernated", "checkpoint": ck.sha256, "budget_released": released}

    def restore(self, actor: str, expected_charter_fp: Optional[str] = None) -> dict[str, Any]:
        auth = self.auths.get(actor)
        if not auth or not auth.valid(need="admin"):
            raise CongressError("UNAUTHORIZED", "restore requires current valid admin")
        if auth.revoked:
            raise CongressError("REVOKED", "cannot revive revoked authority via restore")
        if self.axes.lifecycle != CongressLifecycle.HIBERNATED:
            raise CongressError("STATE", "not hibernated")
        assert self.charter is not None
        fp = self.charter.fingerprint()
        if expected_charter_fp and expected_charter_fp != fp:
            raise CongressError("CHARTER", "charter mismatch")
        if self.checkpoint and self.checkpoint.charter_fp != fp:
            raise CongressError("CHECKPOINT", "checkpoint charter mismatch")
        # do not revive revoked auths
        for a in self.auths.values():
            if a.revoked:
                continue
        self.axes.lifecycle = CongressLifecycle.ACTIVE
        self._evidence("restore", {"charter_fp": fp, "tasks": dict(self.checkpoint.task_states) if self.checkpoint else {}})
        self.persist()
        return {
            "lifecycle": self.axes.lifecycle.value,
            "topics": {k: v.state.value for k, v in self.axes.topics.items()},
            "tasks": {k: v.state.value for k, v in self.axes.tasks.items()},
            "charter_fp": fp,
        }

    # ---- freeze / thaw ----
    def freeze(self, actor: str) -> dict[str, Any]:
        self._require_auth(actor, "admin")
        self.axes.freeze = FreezeState.FROZEN
        self._evidence("freeze", {})
        self.persist()
        return {"freeze": "frozen"}

    def thaw(self, actor: str, governance_approved: bool) -> dict[str, Any]:
        self._require_auth(actor, "admin")
        assert self.charter is not None
        if self.charter.template == "co_governance" and not governance_approved:
            raise CongressError("GOVERNANCE", "co_governance thaw requires approval")
        if not governance_approved and self.charter.template == "single_admin":
            # single admin may thaw with self-approval flag true from caller
            raise CongressError("GOVERNANCE", "thaw requires governance_approved=True")
        self.axes.freeze = FreezeState.THAWED
        self._evidence("thaw", {"approved": governance_approved})
        self.persist()
        return {"freeze": "thawed"}

    def archive(self, actor: str) -> dict[str, Any]:
        self._require_auth(actor, "admin")
        self.axes.lifecycle = CongressLifecycle.ARCHIVED
        self.axes.activity = ActivityState.NONE
        self._evidence("archive", {})
        self.persist()
        return {"lifecycle": "archived"}

    def revoke_auth(self, admin: str, target: str) -> dict[str, Any]:
        """Emergency revoke — allowed even while frozen."""
        self._require_auth(admin, "admin")
        auth = self.auths.get(target)
        if not auth:
            raise CongressError("NOT_FOUND", "auth")
        auth.revoked = True
        auth.generation += 1  # bump so old generation cannot restore
        self._evidence("revoke_auth", {"target": target, "generation": auth.generation})
        self.persist()
        return {"target": target, "revoked": True, "generation": auth.generation}

    def expand_privilege(self, actor: str, target: str, scope: str) -> dict[str, Any]:
        self._require_auth(actor, "admin")
        if self.axes.freeze == FreezeState.FROZEN:
            raise CongressError("FROZEN", "privilege expansion forbidden while frozen")
        auth = self.auths.get(target)
        if not auth:
            raise CongressError("NOT_FOUND", "auth")
        scopes = set(auth.scopes)
        scopes.add(scope)
        auth.scopes = tuple(sorted(scopes))
        auth.generation += 1
        self._evidence("expand_privilege", {"target": target, "scope": scope})
        self.persist()
        return {"scopes": list(auth.scopes)}

    # ---- persistence / cold restart ----
    def persist(self) -> dict[str, Any]:
        assert self.charter is not None
        snap = {
            "congress_id": self.congress_id,
            "domain_id": self.domain_id,
            "runtime_id": self.runtime_id,
            "charter": asdict(self.charter),
            "axes": {
                "lifecycle": self.axes.lifecycle.value,
                "activity": self.axes.activity.value,
                "freeze": self.axes.freeze.value,
                "topics": {k: asdict(v) for k, v in self.axes.topics.items()},
                "tasks": {k: asdict(v) for k, v in self.axes.tasks.items()},
            },
            "members": {k: asdict(v) for k, v in self.members.items()},
            "auths": {k: asdict(v) for k, v in self.auths.items()},
            "session": self.session,
            "media_room": self.media_room,
            "checkpoint": asdict(self.checkpoint) if self.checkpoint else None,
            "evidence": self.evidence,
            "budget_spent": self.budget_spent,
            "budget_reserved": self.budget_reserved,
            "wake_nonces": sorted(self._wake_nonces),
            "completed_tasks": sorted(self._completed_tasks),
        }
        return self.store.save_snapshot(self.congress_id, snap)

    @classmethod
    def cold_load(cls, store_root: Path, congress_id: str, runtime_id: Optional[str] = None) -> "UniversalCongress":
        store = CongressStore(Path(store_root))
        snap = store.load_snapshot(congress_id)
        if not snap:
            raise CongressError("NOT_FOUND", "snapshot")
        eng = cls(store_root, runtime_id=runtime_id)
        eng.congress_id = snap["congress_id"]
        eng.domain_id = snap["domain_id"]
        eng.charter = Constitutio(**snap["charter"])
        ax = snap["axes"]
        eng.axes.lifecycle = CongressLifecycle(ax["lifecycle"])
        eng.axes.activity = ActivityState(ax["activity"])
        eng.axes.freeze = FreezeState(ax["freeze"])
        for tid, t in ax["topics"].items():
            eng.axes.topics[tid] = Topic(
                topic_id=t["topic_id"],
                title=t["title"],
                state=TopicState(t["state"]),
                resolution=t.get("resolution"),
            )
        for kid, t in ax["tasks"].items():
            eng.axes.tasks[kid] = TaskRecord(
                task_id=t["task_id"],
                title=t["title"],
                state=TaskState(t["state"]),
                deterministic=t.get("deterministic", True),
                result=t.get("result"),
                evidence_ref=t.get("evidence_ref"),
                settled=t.get("settled", False),
            )
        eng.members = {k: Member(**v) for k, v in snap["members"].items()}
        eng.auths = {k: Authorization(**v) for k, v in snap["auths"].items()}
        eng.session = snap.get("session")
        eng.media_room = snap.get("media_room")
        if snap.get("checkpoint"):
            eng.checkpoint = Checkpoint(**snap["checkpoint"])
        eng.evidence = list(snap.get("evidence") or [])
        eng.budget_spent = snap.get("budget_spent", 0)
        eng.budget_reserved = snap.get("budget_reserved", 0)
        eng._wake_nonces = set(snap.get("wake_nonces") or [])
        eng._completed_tasks = set(snap.get("completed_tasks") or [])
        eng.store = store
        return eng

    # ---- helpers ----
    def _auth(self, entity_id: str, need: Optional[str] = None) -> Optional[Authorization]:
        auth = self.auths.get(entity_id)
        if auth and auth.valid(need=need):
            return auth
        return None

    def _require_auth(self, entity_id: str, need: str) -> Authorization:
        auth = self._auth(entity_id, need=need)
        if not auth:
            raise CongressError("UNAUTHORIZED", f"need {need}")
        return auth

    def _require_thawed_for_ordinary(self) -> None:
        if self.axes.freeze == FreezeState.FROZEN:
            raise CongressError("FROZEN", "ordinary action refused")

    def _evidence(self, kind: str, detail: dict[str, Any]) -> None:
        entry = {
            "id": f"ev_{secrets.token_hex(8)}",
            "ts": time.time(),
            "kind": kind,
            "detail": detail,
            "runtime_id": self.runtime_id,
        }
        self.evidence.append(entry)
