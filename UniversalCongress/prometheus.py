"""Phase 4 PROMETHEUS — decision → contract → task → exec → deliver → verify → writeback.

Does not expand meeting organization. Does not replace VHub/local-budget/Bridge/VERITAS cores.
production_clearance=false · live_market=0 · native_vid=false
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional

from .engine import CongressError, UniversalCongress


class ExecutorKind(str, Enum):
    DETERMINISTIC = "deterministic_program"
    LOCAL_MODEL = "local_model"
    EXTERNAL_MODEL = "external_model"
    SPECIALIST_AGENT = "specialist_agent"
    APPLICATION = "application_subject"
    FILE_SUBJECT = "file_subject"
    ENGINEERING = "engineering_subject"


class WorkflowNodeKind(str, Enum):
    SERIAL = "serial"
    PARALLEL = "parallel"
    CONDITIONAL = "conditional"


@dataclass
class Decision:
    decision_id: str
    congress_id: str
    topic_id: str
    initiator: str
    rationale: str
    authorization: list[str]
    goal: str
    acceptance: str
    budget_cap: int
    expires_at: float
    approved: bool = False
    approver: Optional[str] = None
    approved_at: Optional[float] = None
    revoked: bool = False
    content_sha256: str = ""

    def seal(self) -> "Decision":
        body = {
            "decision_id": self.decision_id,
            "congress_id": self.congress_id,
            "topic_id": self.topic_id,
            "initiator": self.initiator,
            "rationale": self.rationale,
            "authorization": self.authorization,
            "goal": self.goal,
            "acceptance": self.acceptance,
            "budget_cap": self.budget_cap,
            "expires_at": self.expires_at,
        }
        self.content_sha256 = hashlib.sha256(
            json.dumps(body, sort_keys=True).encode()
        ).hexdigest()
        return self


@dataclass
class PrismaContract:
    contract_id: str
    version: int
    decision_id: str
    delegator: str
    executor: str
    executor_kind: str
    task_body: str
    info_scopes: list[str]
    resource_limit: int
    delivery_terms: str
    acceptance_rules: str
    failure_policy: str
    revoke_conditions: str
    prisma_tip: str
    prisma_freeze_ancestor: str
    content_sha256: str = ""
    approved: bool = False
    sealed: bool = False
    revoked: bool = False

    def seal(self) -> "PrismaContract":
        payload = {k: v for k, v in asdict(self).items() if k not in {"content_sha256", "sealed"}}
        self.content_sha256 = hashlib.sha256(
            json.dumps(payload, sort_keys=True, default=str).encode()
        ).hexdigest()
        self.sealed = True
        return self


@dataclass
class DeliveryArtifact:
    artifact_id: str
    task_id: str
    kind: str
    source: str
    deliverer: str
    content_sha256: str
    path: str
    bytes_len: int
    empty: bool = False


@dataclass
class VerifyRecord:
    verify_id: str
    task_id: str
    artifact_id: str
    verifier: str
    executor: str
    passed: bool
    method: str
    notes: str
    formal_veritas: bool = False  # UC must never set True as substitute for VERITAS


@dataclass
class WorkflowNode:
    node_id: str
    kind: WorkflowNodeKind
    task_ids: list[str]
    depends_on: list[str] = field(default_factory=list)
    condition: Optional[str] = None
    max_retries: int = 1
    timeout_s: float = 60.0
    source_decision: str = ""


class PrometheusEngine:
    """Bounded decision/task workflow on top of an existing UniversalCongress."""

    MAX_GRAPH_DEPTH = 32
    PARTIAL = {
        "local_budget_closeout": "PARTIAL/BLOCKED — isolated versioned interface OK; continuous single-ledger soak not claimed",
        "bridge_cross_system": "BLOCKED — no verified remote Bridge node this host; local exec must not be labeled cross-system",
        "vmail_4h_stability": "NOT_CLAIMED — Epistula 4h stability not accepted as always-on",
        "media_multi_track": "PARTIAL",
        "native_vid": False,
        "rsfa_cross_domain": "BLOCKED",
    }

    def __init__(self, congress: UniversalCongress, root: Path):
        self.congress = congress
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.decisions: dict[str, Decision] = {}
        self.contracts: dict[str, PrismaContract] = {}
        self.artifacts: dict[str, DeliveryArtifact] = {}
        self.verifications: dict[str, VerifyRecord] = {}
        self.workflows: dict[str, WorkflowNode] = {}
        self.vhub_refs: dict[str, str] = {}  # local_task_id -> vhub task ref
        self.writebacks: list[dict[str, Any]] = []
        self.audit: list[dict[str, Any]] = []
        self._exec_fingerprints: set[str] = set()

    def _log(self, event: str, **kw: Any) -> None:
        self.audit.append({"event": event, "ts": time.time(), **kw})

    # --- Decisions ---
    def propose_decision(
        self,
        actor: str,
        topic_id: str,
        *,
        rationale: str,
        goal: str,
        acceptance: str,
        budget_cap: int,
        ttl_s: float = 3600,
        authorization: Optional[list[str]] = None,
    ) -> Decision:
        self.congress._require_auth(actor, "task")
        if self.congress.axes.freeze.value == "frozen":
            raise CongressError("FROZEN", "frozen meeting cannot form new executable decisions")
        # Ordinary chat/discussion without auth scopes cannot become commands:
        # require explicit task scope (already checked) + later admin approval.
        d = Decision(
            decision_id=f"dec_{secrets.token_hex(8)}",
            congress_id=self.congress.congress_id,
            topic_id=topic_id,
            initiator=actor,
            rationale=rationale,
            authorization=authorization or ["task"],
            goal=goal,
            acceptance=acceptance,
            budget_cap=budget_cap,
            expires_at=time.time() + ttl_s,
        ).seal()
        self.decisions[d.decision_id] = d
        self._log("decision_propose", decision_id=d.decision_id, sha=d.content_sha256)
        return d

    def approve_decision(self, admin: str, decision_id: str) -> Decision:
        self.congress._require_auth(admin, "admin")
        d = self.decisions[decision_id]
        if d.revoked:
            raise CongressError("REVOKED", "decision revoked")
        if time.time() > d.expires_at:
            raise CongressError("EXPIRED", "decision expired")
        # re-seal check — tamper detection
        expected = d.content_sha256
        d.seal()
        if d.content_sha256 != expected:
            raise CongressError("TAMPER", "decision content altered")
        d.approved = True
        d.approver = admin
        d.approved_at = time.time()
        self._log("decision_approve", decision_id=decision_id, admin=admin)
        return d

    def refuse_unapproved_execute(self, decision_id: str) -> None:
        d = self.decisions.get(decision_id)
        if not d or not d.approved:
            raise CongressError("UNAUTHORIZED", "unapproved discussion cannot become executable command")

    # --- Contracts ---
    def draft_contract(
        self,
        decision_id: str,
        *,
        delegator: str,
        executor: str,
        executor_kind: ExecutorKind,
        task_body: str,
        info_scopes: list[str],
        resource_limit: int,
        prisma_tip: str,
        prisma_freeze_ancestor: str = "57c5aa9",
        delivery_terms: str = "artifact+sha256",
        acceptance_rules: str = "independent_hash_verify",
        failure_policy: str = "fail_isolate_no_retry_beyond_max",
        revoke_conditions: str = "admin_revoke|freeze|auth_revoke",
    ) -> PrismaContract:
        self.refuse_unapproved_execute(decision_id)
        d = self.decisions[decision_id]
        if resource_limit > d.budget_cap:
            raise CongressError("BUDGET", "contract resource_limit exceeds decision budget_cap")
        c = PrismaContract(
            contract_id=f"pct_{secrets.token_hex(8)}",
            version=1,
            decision_id=decision_id,
            delegator=delegator,
            executor=executor,
            executor_kind=executor_kind.value,
            task_body=task_body,
            info_scopes=list(info_scopes),
            resource_limit=resource_limit,
            delivery_terms=delivery_terms,
            acceptance_rules=acceptance_rules,
            failure_policy=failure_policy,
            revoke_conditions=revoke_conditions,
            prisma_tip=prisma_tip,
            prisma_freeze_ancestor=prisma_freeze_ancestor,
        ).seal()
        self.contracts[c.contract_id] = c
        self._log("contract_draft", contract_id=c.contract_id, sha=c.content_sha256, tip=prisma_tip)
        return c

    def approve_contract(self, admin: str, contract_id: str) -> PrismaContract:
        self.congress._require_auth(admin, "admin")
        c = self.contracts[contract_id]
        if c.revoked:
            raise CongressError("REVOKED", "contract revoked")
        # lock against model mutation
        c.approved = True
        c.seal()
        path = self.root / "contracts" / f"{c.contract_id}.v{c.version}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(c), indent=2), encoding="utf-8")
        self._log("contract_approve", contract_id=contract_id, path=str(path))
        return c

    def mutate_approved_contract(self, contract_id: str, new_body: str) -> None:
        c = self.contracts[contract_id]
        if c.approved or c.sealed:
            raise CongressError("CONTRACT_LOCKED", "model cannot alter approved/sealed contract")
        c.task_body = new_body
        c.seal()

    # --- Workflow ---
    def add_workflow_node(
        self,
        *,
        kind: WorkflowNodeKind,
        task_ids: list[str],
        depends_on: Optional[list[str]] = None,
        source_decision: str = "",
        condition: Optional[str] = None,
        max_retries: int = 1,
    ) -> WorkflowNode:
        depends_on = depends_on or []
        if len(depends_on) + 1 > self.MAX_GRAPH_DEPTH:
            raise CongressError("GRAPH_DEPTH", "bounded task graph exceeded")
        node_id = f"wf_{secrets.token_hex(6)}"
        for dep in depends_on:
            if dep not in self.workflows:
                raise CongressError("DEPENDENCY", f"unverifiable dependency source {dep}")
        seen: set[str] = set()
        stack = list(depends_on)
        while stack:
            cur = stack.pop()
            if cur in seen:
                raise CongressError("RECURSION", "cyclic workflow dependency")
            seen.add(cur)
            stack.extend(self.workflows[cur].depends_on)
            if len(seen) > self.MAX_GRAPH_DEPTH:
                raise CongressError("GRAPH_DEPTH", "dependency walk too deep")
        node = WorkflowNode(
            node_id=node_id,
            kind=kind,
            task_ids=task_ids,
            depends_on=depends_on,
            condition=condition,
            max_retries=max_retries,
            source_decision=source_decision,
        )
        self.workflows[node_id] = node
        self._log("workflow_add", node_id=node_id, kind=kind.value, deps=depends_on)
        return node

    # --- Execution / delivery ---
    def execute_deterministic(
        self,
        actor: str,
        contract_id: str,
        *,
        runner: Optional[Callable[[], bytes]] = None,
        artifact_kind: str = "file",
        out_name: str = "result.bin",
    ) -> DeliveryArtifact:
        if self.congress.axes.freeze.value == "frozen":
            raise CongressError("FROZEN", "frozen meeting cannot execute or spend")
        c = self.contracts[contract_id]
        if not c.approved or c.revoked:
            raise CongressError("UNAUTHORIZED", "contract not executable")
        if actor != c.executor:
            raise CongressError("UNAUTHORIZED", "executor mismatch")
        auth = self.congress.auths.get(actor)
        if not auth or not auth.valid(need="task") or auth.revoked:
            raise CongressError("REVOKED", "authority revoked — execution refused")

        fp = f"{c.contract_id}:{c.content_sha256}:v{c.version}"
        if fp in self._exec_fingerprints:
            raise CongressError("DUPLICATE_EXEC", "idempotent: completed contract work already executed")

        # Prefer deterministic program
        if c.executor_kind != ExecutorKind.DETERMINISTIC.value and runner is None:
            raise CongressError("CAPABILITY", f"executor_kind={c.executor_kind} requires explicit runner")

        if runner is None:
            # Real deterministic work: expand task body into checksummed payload
            payload = (
                f"PROMETHEUS_DETERMINISTIC\ncontract={c.contract_id}\n"
                f"decision={c.decision_id}\ngoal={c.task_body}\n"
                f"tip={c.prisma_tip}\n"
            ).encode()
        else:
            payload = runner()
        if not payload:
            raise CongressError("EMPTY_ARTIFACT", "empty payload cannot masquerade as success")

        # Bind to congress task axis
        t = self.congress.create_task(actor, c.task_body, deterministic=True)
        task_id = t["task_id"]

        out_dir = self.root / "artifacts" / task_id
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / out_name
        out_path.write_bytes(payload)
        sha = hashlib.sha256(payload).hexdigest()

        def _runner() -> str:
            return f"DELIVERED|{sha}|bytes={len(payload)}|path={out_path.name}"

        exec_result = self.congress.execute_task(actor, task_id, runner=_runner)
        art = DeliveryArtifact(
            artifact_id=f"art_{secrets.token_hex(6)}",
            task_id=task_id,
            kind=artifact_kind,
            source=c.contract_id,
            deliverer=actor,
            content_sha256=sha,
            path=str(out_path),
            bytes_len=len(payload),
            empty=False,
        )
        self.artifacts[art.artifact_id] = art
        self._exec_fingerprints.add(fp)
        self._log(
            "execute_deterministic",
            task_id=task_id,
            artifact_id=art.artifact_id,
            sha=sha,
            exec=exec_result,
        )
        return art

    def verify_independent(
        self,
        verifier: str,
        artifact_id: str,
        *,
        method: str = "sha256_recompute",
    ) -> VerifyRecord:
        art = self.artifacts[artifact_id]
        if verifier == art.deliverer:
            raise CongressError("SEPARATION", "executor and verifier must be separated")
        self.congress._require_auth(verifier, "task")
        raw = Path(art.path).read_bytes()
        recomputed = hashlib.sha256(raw).hexdigest()
        passed = recomputed == art.content_sha256 and len(raw) == art.bytes_len and not art.empty
        # Check acceptance string from decision/contract if linked
        rec = VerifyRecord(
            verify_id=f"ver_{secrets.token_hex(6)}",
            task_id=art.task_id,
            artifact_id=artifact_id,
            verifier=verifier,
            executor=art.deliverer,
            passed=passed,
            method=method,
            notes=f"recomputed={recomputed}",
            formal_veritas=False,
        )
        self.verifications[rec.verify_id] = rec
        self._log("verify", **asdict(rec))
        return rec

    def writeback(
        self,
        actor: str,
        *,
        decision_id: str,
        artifact_id: str,
        verify_id: str,
        resource_spent: int,
        open_issues: Optional[list[str]] = None,
        followups: Optional[list[str]] = None,
        audience_scopes: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Write results back to congress evidence with SPECTRUM-style scope inheritance."""
        self.congress._require_auth(actor, "task")
        d = self.decisions[decision_id]
        art = self.artifacts[artifact_id]
        ver = self.verifications[verify_id]
        audience_scopes = audience_scopes or ["public"]
        if "private" in audience_scopes and actor not in d.authorization:
            # inherit: private topic outcomes not auto-broadcast
            raise CongressError("SPECTRUM", "private topic outcomes not auto-published to whole meeting")
        entry = {
            "kind": "prometheus_writeback",
            "decision_id": decision_id,
            "decision_sha": d.content_sha256,
            "task_id": art.task_id,
            "artifact_id": artifact_id,
            "artifact_sha": art.content_sha256,
            "verify_id": verify_id,
            "verify_passed": ver.passed,
            "formal_veritas": False,
            "resource_spent": resource_spent,
            "open_issues": open_issues or [],
            "followups": followups or [],
            "audience_scopes": audience_scopes,
            "ts": time.time(),
        }
        self.congress._evidence("prometheus_writeback", entry)
        self.writebacks.append(entry)
        self.congress.persist()
        self._log("writeback", decision_id=decision_id, artifact_id=artifact_id)
        return entry

    def persist(self) -> Path:
        path = self.root / "prometheus_state.json"
        payload = {
            "decisions": {k: asdict(v) for k, v in self.decisions.items()},
            "contracts": {k: asdict(v) for k, v in self.contracts.items()},
            "artifacts": {k: asdict(v) for k, v in self.artifacts.items()},
            "verifications": {k: asdict(v) for k, v in self.verifications.items()},
            "workflows": {k: {**asdict(v), "kind": v.kind.value} for k, v in self.workflows.items()},
            "vhub_refs": self.vhub_refs,
            "writebacks": self.writebacks,
            "audit_tail": self.audit[-80:],
            "partial": self.PARTIAL,
            "production_clearance": False,
            "live_market": 0,
        }
        path.write_text(json.dumps(payload, indent=2, default=str), encoding="utf-8")
        return path
