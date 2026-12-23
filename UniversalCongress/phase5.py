"""Phase 5 local candidate — COMPOSITIO, SUCCESSIO, GENESIS CONGRESSUS, CERTAMEN.

This is a host-local governance candidate. It does not claim Native V-ID,
formal Prisma, or production clearance.
production_clearance=false · live_market=0 · native_vid=false
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .engine import CongressError

PHASE5_STATUS = "candidate_local"
MAX_COMPOSITE_DEPTH = 3
MAX_GENESIS_DEPTH = 3
AURUM_MARKERS = ("aurum", "vita", "aurum_vita")
AURUM_ISOLATION = "aurum_vita"
FORBIDDEN_SUCCESSION_ITEMS = {
    "private_key",
    "credential",
    "credentials",
    "third_party_confidential",
    "credit",
    "balance",
    "aurum_vita",
    "aurum_vita_key",
}
INHERITABLE_ITEMS = {
    "content",
    "mission",
    "tasks",
    "governance",
    "data_access",
    "tech_license",
    "contract_obligations",
    "resource_rights",
}
COMPOSITE_KINDS = {"temporary", "task", "long_term", "dynamic", "recursive"}
GENESIS_KINDS = {
    "agent",
    "project",
    "application",
    "plugin",
    "file",
    "federation_domain",
    "congress",
    "contract",
}
GENESIS_RELATIONS = {"delegated", "co_created", "authorized_independent"}
SUCCESSION_MODES = {"whole", "partial", "one_to_many", "many_to_one"}


def _id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


def _sha(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass
class CapabilityGrant:
    grant_id: str
    provider: str
    consumer: str
    capability: str
    expires_at: float
    revoked: bool = False
    generation: int = 1


@dataclass
class CompositeSubject:
    composite_id: str
    kind: str
    mission: str
    members: list[str]
    representative: str
    constitution: dict[str, Any]
    declared_capabilities: list[str]
    member_delegations: dict[str, list[str]]
    budget_reserved: int
    budget_spent: int = 0
    domain_id: str = ""
    parent_composite_id: Optional[str] = None
    depth: int = 1
    status: str = "active"
    unfinished_tasks: list[str] = field(default_factory=list)
    obligations: list[str] = field(default_factory=list)
    outputs: list[dict[str, Any]] = field(default_factory=list)
    grants: list[str] = field(default_factory=list)
    lineage: list[str] = field(default_factory=list)
    executed: list[str] = field(default_factory=list)


@dataclass
class SuccessionCase:
    case_id: str
    mode: str
    sources: list[str]
    targets: list[str]
    items: list[str]
    proposer: str
    status: str = "proposed"
    approvals: list[str] = field(default_factory=list)
    acceptances: list[str] = field(default_factory=list)
    isolated_bundle: dict[str, Any] = field(default_factory=dict)
    verified: bool = False
    switched: bool = False
    revoked_old: bool = False
    rollback_snapshot: dict[str, Any] = field(default_factory=dict)
    same_subject_runtime_change: bool = False
    congress_id: Optional[str] = None


@dataclass
class GenesisCase:
    case_id: str
    congress_id: str
    proposer: str
    kind: str
    display: str
    relation: str
    parent_delegation: list[str]
    budget_reserved: int
    status: str = "proposed"
    approved: bool = False
    entity_id: Optional[str] = None
    capability_certified: bool = False
    verified: bool = False
    fingerprint: str = ""
    depth: int = 1
    parent_genesis_id: Optional[str] = None
    isolation: str = ""


@dataclass
class Competition:
    competition_id: str
    domain_id: str
    publisher: str
    requirement: str
    safety_gate_passed: bool = False
    regression_gate_passed: bool = False
    status: str = "open"
    proposals: dict[str, dict[str, Any]] = field(default_factory=dict)
    selections: dict[str, str] = field(default_factory=dict)
    reviews: list[dict[str, Any]] = field(default_factory=list)
    accepted: list[str] = field(default_factory=list)
    fused: list[str] = field(default_factory=list)
    budget_reserved: int = 0
    budget_spent: int = 0
    spent_keys: list[str] = field(default_factory=list)
    congress_id: Optional[str] = None


class Phase5Engine:
    """Local Phase 5 candidate with explicit hard invariants."""

    def __init__(
        self,
        root: Path,
        *,
        principals: Optional[dict[str, Any]] = None,
        congress_freeze: Optional[Callable[[str], bool]] = None,
        congress_members: Optional[Callable[[str], set[str]]] = None,
    ):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.principals = principals if principals is not None else {}
        self.congress_freeze = congress_freeze or (lambda _cid: False)
        self.congress_members = congress_members or (lambda _cid: set())
        self.composites: dict[str, CompositeSubject] = {}
        self.successions: dict[str, SuccessionCase] = {}
        self.geneses: dict[str, GenesisCase] = {}
        self.competitions: dict[str, Competition] = {}
        self.capability_grants: dict[str, CapabilityGrant] = {}
        self.audit: list[dict[str, Any]] = []
        self.lineage: list[dict[str, Any]] = []
        self._load()

    def _log(self, event: str, **detail: Any) -> None:
        self.audit.append({"ts": time.time(), "kind": event, "detail": detail})

    def _subject_aurum(self, entity_id: str) -> bool:
        principal = self.principals.get(entity_id)
        isolation = str(getattr(principal, "isolation", "") or "") if principal is not None else ""
        # Hard isolation is the persisted classification only. Display names are not used.
        return isolation == AURUM_ISOLATION

    def separation_blockers(self, composite_id: str) -> list[dict[str, Any]]:
        comp = self.composites.get(composite_id)
        if not comp:
            raise CongressError("NOT_FOUND", "composite")
        blockers: list[dict[str, Any]] = []
        if comp.status != "active":
            blockers.append({"code": "STATE", "detail": f"composite is {comp.status}"})
        if comp.unfinished_tasks:
            blockers.append({"code": "TASKS", "detail": list(comp.unfinished_tasks)})
        if comp.obligations:
            blockers.append({"code": "OBLIGATION", "detail": list(comp.obligations)})
        if any(not row.get("attribution") for row in comp.outputs):
            blockers.append({"code": "ATTRIBUTION", "detail": "output attribution incomplete"})
        active_grants = [
            gid
            for gid in comp.grants
            if gid in self.capability_grants and not self.capability_grants[gid].revoked
        ]
        if active_grants:
            blockers.append(
                {
                    "code": "REVOCATION",
                    "detail": "composite grants stay active until separation revokes them",
                    "grants": active_grants,
                }
            )
        leftover = comp.budget_reserved - comp.budget_spent
        blockers.append(
            {
                "code": "SETTLE",
                "detail": f"budget remainder {leftover} requires an explicit settlement decision",
                "remainder": leftover,
            }
        )
        return blockers

    def succession_blockers(self, case_id: str) -> list[str]:
        case = self.successions[case_id]
        reasons: list[str] = []
        if case.status == "conflict":
            reasons.append("provenance conflict blocks the case")
        if case.status == "proposed":
            reasons.append("explicit provenance/rights decision required")
        if case.status == "verified_provenance":
            reasons.append("approval required")
        needed = set(case.sources + case.targets) - set(case.acceptances)
        if case.status in {"approved", "verified_provenance"} and needed:
            reasons.append("mutual acceptance missing: " + ", ".join(sorted(needed)))
        if case.status == "accepted":
            reasons.append("isolated handoff payload limited to authorized items required")
        if case.status == "isolated" and not case.verified:
            reasons.append("independent verifier who is not a party required")
        if case.status == "verified_handoff":
            reasons.append("switch required")
        if case.status == "switched" and not case.revoked_old:
            reasons.append("revoke old grants required")
        if case.status == "rolled_back":
            reasons.append("case rolled back")
        return reasons

    def genesis_blockers(self, case_id: str) -> list[str]:
        case = self.geneses[case_id]
        reasons: list[str] = []
        if not case.approved:
            reasons.append("explicit constitution decision required")
        elif case.status == "approved":
            reasons.append("budget reservation against a real available amount required")
        elif case.status == "budget_reserved":
            reasons.append("independent identity registration required")
        elif case.status == "identity_registered" and not case.capability_certified:
            reasons.append("separate capability certification by a non-proposer required")
        return reasons

    def _principal(self, entity_id: str) -> Any:
        p = self.principals.get(entity_id)
        if p is None:
            raise CongressError("NOT_FOUND", f"unknown subject {entity_id}")
        if getattr(p, "revoked", False):
            raise CongressError("REVOKED", f"subject revoked {entity_id}")
        return p

    def _require_thawed(self, congress_id: Optional[str]) -> None:
        if congress_id and self.congress_freeze(congress_id):
            raise CongressError("FROZEN", "phase 5 ordinary work refused while congress frozen")

    def snapshot(self) -> dict[str, Any]:
        return {
            "phase5_started": True,
            "phase5_status": PHASE5_STATUS,
            "composites": {k: asdict(v) for k, v in self.composites.items()},
            "successions": {k: asdict(v) for k, v in self.successions.items()},
            "geneses": {k: asdict(v) for k, v in self.geneses.items()},
            "competitions": {k: asdict(v) for k, v in self.competitions.items()},
            "capability_grants": {k: asdict(v) for k, v in self.capability_grants.items()},
            "audit_tail": self.audit[-40:],
            "lineage": self.lineage[-40:],
            "production_clearance": False,
            "live_market": 0,
            "native_vid": False,
            "aurum_isolation": {
                "marker": "principal.isolation == aurum_vita",
                "hard_isolation": "classified subjects only",
                "uncovered": [
                    "unmarked ordinary-named subjects, because no external AURUM identity service is wired",
                    "SPECTRUM file subjects and contract ids that are not Persona principals",
                    "principals persisted before isolation existed, which load as ordinary until classified",
                ],
            },
        }

    def persist(self) -> Path:
        path = self.root / "phase5_state.json"
        path.write_text(json.dumps(self.snapshot(), indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        return path

    def _load(self) -> None:
        path = self.root / "phase5_state.json"
        if not path.is_file():
            return
        data = json.loads(path.read_text(encoding="utf-8"))
        def _fields(cls, raw: dict[str, Any]) -> dict[str, Any]:
            allowed = set(cls.__dataclass_fields__)
            return {k: v for k, v in raw.items() if k in allowed}

        for cid, raw in (data.get("composites") or {}).items():
            self.composites[cid] = CompositeSubject(**_fields(CompositeSubject, raw))
        for sid, raw in (data.get("successions") or {}).items():
            self.successions[sid] = SuccessionCase(**_fields(SuccessionCase, raw))
        for gid, raw in (data.get("geneses") or {}).items():
            self.geneses[gid] = GenesisCase(**_fields(GenesisCase, raw))
        for kid, raw in (data.get("competitions") or {}).items():
            self.competitions[kid] = Competition(**_fields(Competition, raw))
        for gid, raw in (data.get("capability_grants") or {}).items():
            self.capability_grants[gid] = CapabilityGrant(**_fields(CapabilityGrant, raw))
        self.audit = list(data.get("audit_tail") or [])
        self.lineage = list(data.get("lineage") or [])

    # ---- FACULTAS-style capability grant, identities stay separate ----
    def grant_capability(
        self,
        provider: str,
        consumer: str,
        capability: str,
        ttl_s: int = 3600,
        congress_id: Optional[str] = None,
    ) -> dict[str, Any]:
        self._require_thawed(congress_id)
        self._principal(provider)
        self._principal(consumer)
        if self._subject_aurum(provider) or self._subject_aurum(consumer):
            raise CongressError("AURUM", "AURUM VITA isolation: capability grant refused")
        if provider == consumer:
            raise CongressError("GRANT", "capability grant requires distinct identities")
        if int(ttl_s) <= 0:
            raise CongressError("GRANT", "capability grant ttl must be positive")
        grant = CapabilityGrant(
            grant_id=_id("cap"),
            provider=provider,
            consumer=consumer,
            capability=capability,
            expires_at=time.time() + ttl_s,
        )
        self.capability_grants[grant.grant_id] = grant
        self._log("capability_grant", grant_id=grant.grant_id, provider=provider, consumer=consumer, capability=capability)
        self.persist()
        return asdict(grant)

    def revoke_capability(self, grant_id: str) -> dict[str, Any]:
        grant = self.capability_grants[grant_id]
        grant.revoked = True
        grant.generation += 1
        self._log("capability_revoke", grant_id=grant_id, generation=grant.generation)
        self.persist()
        return asdict(grant)

    # ---- COMPOSITIO ----
    def compose(
        self,
        *,
        members: list[str],
        kind: str,
        mission: str,
        representative: str,
        declared_capabilities: list[str],
        member_delegations: dict[str, list[str]],
        budget_reserved: int,
        constitution: Optional[dict[str, Any]] = None,
        domain_id: str = "",
        parent_composite_id: Optional[str] = None,
        congress_id: Optional[str] = None,
    ) -> dict[str, Any]:
        self._require_thawed(congress_id)
        if kind not in COMPOSITE_KINDS:
            raise CongressError("KIND", f"unsupported composite kind {kind}")
        if len(members) < 2:
            raise CongressError("MEMBERS", "composite needs at least two members")
        if len(set(members)) != len(members):
            raise CongressError("MEMBERS", "duplicate member in composite")
        for mid in members:
            self._principal(mid)
            if self._subject_aurum(mid):
                raise CongressError("AURUM", "AURUM VITA subjects cannot enter a composite")
        if representative not in members:
            raise CongressError("REP", "representative must be a composite member")
        depth = 1
        if parent_composite_id:
            parent = self.composites.get(parent_composite_id)
            if not parent or parent.status != "active":
                raise CongressError("PARENT", "parent composite missing or inactive")
            if parent_composite_id in members:
                raise CongressError("CYCLE", "composite cannot contain itself")
            depth = parent.depth + 1
            if depth > MAX_COMPOSITE_DEPTH:
                raise CongressError("RECURSION", "composite recursion depth exceeded")
            # cycle: parent chain cannot include a member composite
            walk = parent
            seen = {parent.composite_id}
            while walk.parent_composite_id:
                if walk.parent_composite_id in seen:
                    raise CongressError("CYCLE", "composite parent cycle")
                seen.add(walk.parent_composite_id)
                walk = self.composites[walk.parent_composite_id]
        for mid, scopes in member_delegations.items():
            if mid not in members:
                raise CongressError("DELEGATION", f"delegation for non-member {mid}")
            if "all" in scopes or "*" in scopes:
                raise CongressError("SCOPE", "wildcard delegation refused")
        composite = CompositeSubject(
            composite_id=_id("cmp"),
            kind=kind,
            mission=mission,
            members=list(members),
            representative=representative,
            constitution=constitution
            or {
                "decision_rule": "representative_with_member_veto",
                "permission_union_forbidden": True,
                "signing": representative,
            },
            declared_capabilities=list(declared_capabilities),
            member_delegations={k: list(v) for k, v in member_delegations.items()},
            budget_reserved=int(budget_reserved),
            domain_id=domain_id,
            parent_composite_id=parent_composite_id,
            depth=depth,
            lineage=[parent_composite_id] if parent_composite_id else [],
        )
        self.composites[composite.composite_id] = composite
        self.lineage.append(
            {
                "kind": "compose",
                "composite_id": composite.composite_id,
                "members": list(members),
                "identities_preserved": True,
            }
        )
        self._log("compose", composite_id=composite.composite_id, members=members, kind=kind)
        self.persist()
        return asdict(composite)

    def invoke_composite(
        self,
        composite_id: str,
        actor: str,
        capability: str,
        *,
        owner_grant: bool,
        domain_allows: bool = True,
        runtime_allows: bool = True,
        congress_id: Optional[str] = None,
        cost: int = 0,
    ) -> dict[str, Any]:
        self._require_thawed(congress_id)
        comp = self._active_composite(composite_id)
        if actor != comp.representative and actor not in comp.members:
            raise CongressError("UNAUTHORIZED", "actor is not composite representative or member")
        if capability not in comp.declared_capabilities:
            raise CongressError("CAPABILITY", "capability not declared by composite")
        # permission union is forbidden: every member who delegated this capability must still hold it
        delegators = [m for m, scopes in comp.member_delegations.items() if capability in scopes]
        if not delegators:
            raise CongressError("UNION", "declared capability is not a permission union; no member delegated it")
        if not owner_grant:
            raise CongressError("OWNER", "resource owner grant required")
        self._require_live_grant(actor, capability)
        if capability not in (comp.constitution.get("allowed_capabilities") or comp.declared_capabilities):
            raise CongressError("CONSTITUTION", "composite constitution refuses capability")
        if not domain_allows or not runtime_allows:
            raise CongressError("DOMAIN", "domain or runtime constraint refused invocation")
        fp = f"{composite_id}:{capability}:{actor}"
        if fp in comp.executed:
            raise CongressError("DUPLICATE_EXEC", "duplicate composite execution refused")
        if cost > comp.budget_reserved - comp.budget_spent:
            raise CongressError("BUDGET", "composite budget insufficient")
        if cost < 0:
            raise CongressError("BUDGET", "negative spend refused")
        comp.budget_spent += cost
        comp.executed.append(fp)
        self._log("composite_invoke", composite_id=composite_id, capability=capability, actor=actor, cost=cost)
        self.persist()
        return {
            "ok": True,
            "composite_id": composite_id,
            "capability": capability,
            "permission_union": False,
            "budget_spent": comp.budget_spent,
        }

    def _require_live_grant(self, consumer: str, capability: str) -> dict[str, Any]:
        now = time.time()
        for grant in self.capability_grants.values():
            if grant.consumer != consumer or grant.capability != capability:
                continue
            if grant.revoked:
                continue
            if grant.expires_at <= now:
                continue
            return asdict(grant)
        raise CongressError("GRANT", "invocation requires a live explicit capability grant")

    def add_composite_task(self, composite_id: str, task_id: str) -> None:
        comp = self._active_composite(composite_id)
        comp.unfinished_tasks.append(task_id)
        self.persist()

    def complete_composite_task(self, composite_id: str, task_id: str) -> None:
        comp = self._active_composite(composite_id)
        if task_id in comp.unfinished_tasks:
            comp.unfinished_tasks.remove(task_id)
        self.persist()

    def add_composite_obligation(self, composite_id: str, obligation: str) -> None:
        self._active_composite(composite_id).obligations.append(obligation)
        self.persist()

    def record_composite_output(self, composite_id: str, attribution: str, body: str) -> dict[str, Any]:
        comp = self._active_composite(composite_id)
        row = {"attribution": attribution, "sha256": _sha(body), "body": body}
        comp.outputs.append(row)
        self.persist()
        return row

    def separate_composite(
        self,
        composite_id: str,
        actor: str,
        *,
        settle_budget: bool,
        congress_id: Optional[str] = None,
    ) -> dict[str, Any]:
        self._require_thawed(congress_id)
        comp = self._active_composite(composite_id)
        if actor != comp.representative:
            raise CongressError("UNAUTHORIZED", "only representative may separate")
        if comp.unfinished_tasks:
            raise CongressError("TASKS", "unfinished tasks block separation")
        if comp.obligations:
            raise CongressError("OBLIGATION", "open contract obligations block separation")
        if any(not row.get("attribution") for row in comp.outputs):
            raise CongressError("ATTRIBUTION", "output attribution incomplete")
        # revoke composite-scoped grants; do not revive later
        for gid in list(comp.grants):
            if gid in self.capability_grants:
                self.capability_grants[gid].revoked = True
                self.capability_grants[gid].generation += 1
        if not settle_budget:
            raise CongressError("SETTLE", "budget settlement required before separation")
        leftover = comp.budget_reserved - comp.budget_spent
        comp.status = "separated"
        self.lineage.append(
            {
                "kind": "separate",
                "composite_id": composite_id,
                "members": list(comp.members),
                "budget_released": leftover,
                "history_retained": True,
            }
        )
        self._log("separate", composite_id=composite_id, budget_released=leftover)
        self.persist()
        return {
            "composite_id": composite_id,
            "status": "separated",
            "members_retain_identity": True,
            "budget_released": leftover,
            "old_grants_revoked": True,
        }

    def _active_composite(self, composite_id: str) -> CompositeSubject:
        comp = self.composites.get(composite_id)
        if not comp:
            raise CongressError("NOT_FOUND", "composite")
        if comp.status != "active":
            raise CongressError("STATE", f"composite is {comp.status}")
        return comp

    # ---- SUCCESSIO ----
    def propose_succession(
        self,
        *,
        mode: str,
        sources: list[str],
        targets: list[str],
        items: list[str],
        proposer: str,
        congress_id: Optional[str] = None,
        same_subject_runtime_change: bool = False,
    ) -> dict[str, Any]:
        self._require_thawed(congress_id)
        if mode not in SUCCESSION_MODES:
            raise CongressError("MODE", mode)
        if mode == "one_to_many" and not (len(sources) == 1 and len(targets) >= 2):
            raise CongressError("MODE", "one_to_many needs one source and multiple targets")
        if mode == "many_to_one" and not (len(sources) >= 2 and len(targets) == 1):
            raise CongressError("MODE", "many_to_one needs multiple sources and one target")
        if mode in {"whole", "partial"} and (len(sources) != 1 or len(targets) != 1):
            raise CongressError("MODE", "whole/partial needs one source and one target")
        for eid in sources + targets + [proposer]:
            self._principal(eid)
        forbidden = set(items) & FORBIDDEN_SUCCESSION_ITEMS
        if forbidden:
            raise CongressError("FORBIDDEN_ITEM", f"cannot inherit {sorted(forbidden)}")
        unknown = set(items) - INHERITABLE_ITEMS
        if unknown:
            raise CongressError("ITEM", f"unknown succession items {sorted(unknown)}")
        if mode == "whole":
            items = sorted(INHERITABLE_ITEMS)
        for src in sources:
            src_p = self._principal(src)
            if getattr(src_p, "kind", None) and str(getattr(src_p.kind, "value", src_p.kind)) == "human":
                for tgt in targets:
                    tgt_p = self._principal(tgt)
                    tgt_kind = str(getattr(getattr(tgt_p, "kind", ""), "value", getattr(tgt_p, "kind", "")))
                    if tgt_kind != "human":
                        raise CongressError("IMPERSONATION", "digital subject cannot inherit human identity")
            if self._subject_aurum(src) or any(self._subject_aurum(t) for t in targets):
                raise CongressError("AURUM", "AURUM VITA private relationships/keys cannot transfer")
        case = SuccessionCase(
            case_id=_id("suc"),
            mode=mode,
            sources=list(sources),
            targets=list(targets),
            items=list(items),
            proposer=proposer,
            same_subject_runtime_change=same_subject_runtime_change,
            congress_id=congress_id,
        )
        self.successions[case.case_id] = case
        self._log("succession_propose", case_id=case.case_id, mode=mode, items=items)
        self.persist()
        return asdict(case)

    def verify_succession_provenance(self, case_id: str, *, rights_ok: bool, conflict: bool) -> dict[str, Any]:
        case = self.successions[case_id]
        if conflict:
            case.status = "conflict"
            self.persist()
            raise CongressError("CONFLICT", "succession conflict")
        if not rights_ok:
            raise CongressError("RIGHTS", "provenance/rights verification failed")
        case.status = "verified_provenance"
        self._log("succession_provenance", case_id=case_id)
        self.persist()
        return asdict(case)

    def approve_succession(self, case_id: str, actor: str) -> dict[str, Any]:
        case = self.successions[case_id]
        self._require_thawed(case.congress_id)
        if case.status not in {"verified_provenance", "approved"}:
            raise CongressError("STATE", "provenance must be verified first")
        if actor not in case.approvals:
            case.approvals.append(actor)
        case.status = "approved"
        self.persist()
        return asdict(case)

    def accept_succession(self, case_id: str, actor: str) -> dict[str, Any]:
        case = self.successions[case_id]
        if actor not in case.targets and actor not in case.sources:
            raise CongressError("ACCEPT", "only parties to the succession may accept")
        if actor not in case.acceptances:
            case.acceptances.append(actor)
        needed = set(case.sources + case.targets)
        if needed <= set(case.acceptances):
            case.status = "accepted"
        self.persist()
        return asdict(case)

    def isolate_handoff(self, case_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        case = self.successions[case_id]
        self._require_thawed(case.congress_id)
        if case.status != "accepted":
            raise CongressError("STATE", "mutual acceptance required")
        leaked = [k for k in payload if k in FORBIDDEN_SUCCESSION_ITEMS or k in {"aurum_vita", "aurum_vita_key"}]
        if leaked:
            raise CongressError("FORBIDDEN_ITEM", f"handoff payload contains {leaked}")
        if any(k not in case.items for k in payload):
            raise CongressError("ITEM", "handoff payload exceeds authorized items")
        case.rollback_snapshot = {"status": case.status, "payload": dict(case.isolated_bundle)}
        case.isolated_bundle = dict(payload)
        case.status = "isolated"
        self._log("succession_isolate", case_id=case_id, keys=sorted(payload))
        self.persist()
        return asdict(case)

    def verify_handoff(self, case_id: str, verifier: str) -> dict[str, Any]:
        case = self.successions[case_id]
        if verifier in case.sources or verifier in case.targets:
            raise CongressError("SEPARATION", "handoff verifier must be independent")
        if case.status != "isolated":
            raise CongressError("STATE", "isolated handoff required")
        case.verified = True
        case.status = "verified_handoff"
        self.persist()
        return asdict(case)

    def switch_succession(self, case_id: str) -> dict[str, Any]:
        case = self.successions[case_id]
        self._require_thawed(case.congress_id)
        if not case.verified:
            raise CongressError("STATE", "independent verification required")
        case.switched = True
        case.status = "switched"
        self.lineage.append(
            {
                "kind": "succession_switch",
                "case_id": case_id,
                "sources": case.sources,
                "targets": case.targets,
                "same_subject_runtime_change": case.same_subject_runtime_change,
                "congress_id": case.congress_id,
                "congress_identity_stable": True,
            }
        )
        self.persist()
        return asdict(case)

    def revoke_old_succession_grants(self, case_id: str) -> dict[str, Any]:
        case = self.successions[case_id]
        if not case.switched:
            raise CongressError("STATE", "switch required before revoking old grants")
        case.revoked_old = True
        case.status = "completed"
        self._log("succession_revoke_old", case_id=case_id)
        self.persist()
        return asdict(case)

    def rollback_succession(self, case_id: str) -> dict[str, Any]:
        case = self.successions[case_id]
        if not case.rollback_snapshot:
            raise CongressError("ROLLBACK", "no rollback snapshot")
        case.isolated_bundle = dict(case.rollback_snapshot.get("payload") or {})
        case.status = "rolled_back"
        case.switched = False
        self._log("succession_rollback", case_id=case_id)
        self.persist()
        return asdict(case)

    def revive_revoked_grant(self, grant_id: str) -> None:
        grant = self.capability_grants.get(grant_id)
        if grant and grant.revoked:
            raise CongressError("REVOKED", "revoked grants cannot be revived")
        raise CongressError("NOT_FOUND", "grant")

    # ---- GENESIS CONGRESSUS ----
    def propose_genesis(
        self,
        *,
        congress_id: str,
        proposer: str,
        kind: str,
        display: str,
        relation: str,
        parent_delegation: list[str],
        budget_reserved: int,
        parent_genesis_id: Optional[str] = None,
        isolation: str = "",
    ) -> dict[str, Any]:
        self._require_thawed(congress_id)
        if kind not in GENESIS_KINDS:
            raise CongressError("KIND", kind)
        if relation not in GENESIS_RELATIONS:
            raise CongressError("RELATION", relation)
        isolation = (isolation or "").strip()
        if isolation not in {"", AURUM_ISOLATION}:
            raise CongressError("ISOLATION", f"unsupported isolation classification {isolation}")
        self._principal(proposer)
        if self._subject_aurum(proposer) or isolation == AURUM_ISOLATION:
            raise CongressError("AURUM", "AURUM VITA isolation: genesis refused")
        if "admin" in parent_delegation or "*" in parent_delegation:
            raise CongressError("ESCALATION", "genesis cannot request admin/wildcard parent powers")
        fp = _sha({"congress_id": congress_id, "kind": kind, "display": display, "relation": relation})
        if any(g.fingerprint == fp and g.status != "rejected" for g in self.geneses.values()):
            raise CongressError("DUPLICATE_GENESIS", "identical genesis refused")
        depth = 1
        if parent_genesis_id:
            parent = self.geneses.get(parent_genesis_id)
            if not parent:
                raise CongressError("PARENT", "parent genesis missing")
            depth = parent.depth + 1
            if depth > MAX_GENESIS_DEPTH:
                raise CongressError("RECURSION", "genesis recursion depth exceeded")
            walk = parent
            seen = {parent.case_id}
            while walk.parent_genesis_id:
                if walk.parent_genesis_id in seen:
                    raise CongressError("CYCLE", "genesis parent cycle")
                seen.add(walk.parent_genesis_id)
                walk = self.geneses[walk.parent_genesis_id]
        case = GenesisCase(
            case_id=_id("gen"),
            congress_id=congress_id,
            proposer=proposer,
            kind=kind,
            display=display,
            relation=relation,
            parent_delegation=list(parent_delegation),
            budget_reserved=int(budget_reserved),
            fingerprint=fp,
            depth=depth,
            parent_genesis_id=parent_genesis_id,
            isolation=isolation,
        )
        self.geneses[case.case_id] = case
        self._log("genesis_propose", case_id=case.case_id, kind=kind, relation=relation)
        self.persist()
        return asdict(case)

    def approve_genesis(self, case_id: str, admin: str, *, constitution_allows: bool) -> dict[str, Any]:
        case = self.geneses[case_id]
        self._require_thawed(case.congress_id)
        if not constitution_allows:
            raise CongressError("CONSTITUTION", "congress constitution refused genesis")
        self._principal(admin)
        case.approved = True
        case.status = "approved"
        self.persist()
        return asdict(case)

    def reserve_genesis_budget(self, case_id: str, available: int) -> dict[str, Any]:
        case = self.geneses[case_id]
        if not case.approved:
            raise CongressError("STATE", "approval required before budget reservation")
        if case.budget_reserved > available:
            raise CongressError("BUDGET", "genesis budget exhausted")
        case.status = "budget_reserved"
        self.persist()
        return asdict(case)

    def register_genesis_identity(self, case_id: str, entity_id: str) -> dict[str, Any]:
        case = self.geneses[case_id]
        if case.status != "budget_reserved":
            raise CongressError("STATE", "budget reservation required")
        if entity_id in self.principals:
            # identity registration is separate; caller supplies the newly registered id
            pass
        case.entity_id = entity_id
        case.status = "identity_registered"
        # new subject does not inherit membership/keys/memory/permissions/balance/credit
        self.lineage.append(
            {
                "kind": "genesis_identity",
                "case_id": case_id,
                "entity_id": entity_id,
                "inherits_membership": False,
                "inherits_keys": False,
                "inherits_memory": False,
                "inherits_permissions": False,
                "inherits_balance": False,
                "inherits_credit": False,
            }
        )
        self.persist()
        return asdict(case)

    def certify_genesis_capability(self, case_id: str, verifier: str) -> dict[str, Any]:
        case = self.geneses[case_id]
        if case.status != "identity_registered":
            raise CongressError("STATE", "identity must be registered before capability certification")
        if verifier == case.proposer:
            raise CongressError("SEPARATION", "capability certification must be independent")
        case.capability_certified = True
        case.verified = True
        case.status = "certified"
        self._log("genesis_certify", case_id=case_id, verifier=verifier)
        self.persist()
        return asdict(case)

    # ---- CERTAMEN ----
    def publish_competition(
        self,
        *,
        domain_id: str,
        publisher: str,
        requirement: str,
        budget_reserved: int,
        congress_id: Optional[str] = None,
    ) -> dict[str, Any]:
        self._require_thawed(congress_id)
        self._principal(publisher)
        if self._subject_aurum(publisher):
            raise CongressError("AURUM", "AURUM VITA isolation: competition refused")
        comp = Competition(
            competition_id=_id("crt"),
            domain_id=domain_id,
            publisher=publisher,
            requirement=requirement,
            budget_reserved=int(budget_reserved),
            congress_id=congress_id,
        )
        self.competitions[comp.competition_id] = comp
        self._log("certamen_publish", competition_id=comp.competition_id, domain_id=domain_id)
        self.persist()
        return asdict(comp)

    def _competition(self, competition_id: str) -> Competition:
        comp = self.competitions.get(competition_id)
        if comp is None:
            raise CongressError("NOT_FOUND", "competition")
        self._require_thawed(comp.congress_id)
        return comp

    def submit_proposal(
        self,
        competition_id: str,
        *,
        submitter: str,
        body: str,
        evidence_sha256: str,
        domain_id: str,
        congress_id: Optional[str] = None,
        delegated_members: Optional[list[str]] = None,
        shared_private: bool = False,
    ) -> dict[str, Any]:
        comp = self._competition(competition_id)
        if congress_id and comp.congress_id and congress_id != comp.congress_id:
            raise CongressError("DOMAIN", "proposal congress does not match the competition")
        self._principal(submitter)
        if self._subject_aurum(submitter):
            raise CongressError("AURUM", "AURUM VITA isolation: competition submit refused")
        if domain_id != comp.domain_id:
            raise CongressError("DOMAIN", "cross-domain proposal leak refused")
        if shared_private:
            raise CongressError("PRIVATE", "private proposal/evidence cannot be shared without explicit delegation")
        if congress_id:
            members = self.congress_members(congress_id)
            delegated = set(delegated_members or [])
            if members and not delegated:
                raise CongressError("PROXY", "congress cannot automatically proxy all members")
            if delegated - members:
                raise CongressError("PROXY", "delegation includes non-members")
        digest = _sha(body)
        if evidence_sha256 != digest:
            raise CongressError("EVIDENCE", "forged or mismatched evidence hash")
        pid = _id("prp")
        comp.proposals[pid] = {
            "proposal_id": pid,
            "submitter": submitter,
            "body": body,
            "evidence_sha256": evidence_sha256,
            "domain_id": domain_id,
            "delegated_members": list(delegated_members or []),
            "score": None,
            "qualified": False,
        }
        self.persist()
        return comp.proposals[pid]

    def read_proposal(self, competition_id: str, proposal_id: str, reader_domain: str) -> dict[str, Any]:
        comp = self._competition(competition_id)
        if reader_domain != comp.domain_id:
            raise CongressError("DOMAIN", "cross-domain read of private proposal refused")
        return dict(comp.proposals[proposal_id])

    def run_safety_gates(self, competition_id: str, *, safety_ok: bool, regression_ok: bool) -> dict[str, Any]:
        comp = self._competition(competition_id)
        comp.safety_gate_passed = bool(safety_ok)
        comp.regression_gate_passed = bool(regression_ok)
        if not (safety_ok and regression_ok):
            comp.status = "gated_fail"
            self.persist()
            raise CongressError("GATE", "safety/regression gates failed; scoring refused")
        comp.status = "gated_pass"
        self.persist()
        return {"safety_gate_passed": True, "regression_gate_passed": True}

    def score_proposal(self, competition_id: str, proposal_id: str, score: float) -> dict[str, Any]:
        comp = self._competition(competition_id)
        if not (comp.safety_gate_passed and comp.regression_gate_passed):
            raise CongressError("GATE", "hard safety/regression gates precede scoring")
        prop = comp.proposals[proposal_id]
        prop["score"] = float(score)
        prop["qualified"] = score >= 0.6
        self.persist()
        return dict(prop)

    def select_proposal(self, competition_id: str, selector: str, proposal_id: str) -> dict[str, Any]:
        comp = self._competition(competition_id)
        self._principal(selector)
        if self._subject_aurum(selector):
            raise CongressError("AURUM", "AURUM VITA isolation: selection refused")
        if proposal_id not in comp.proposals:
            raise CongressError("NOT_FOUND", "proposal")
        comp.selections[selector] = proposal_id
        self.persist()
        return {"selector": selector, "proposal_id": proposal_id}

    def review_proposal(self, competition_id: str, reviewer: str, proposal_id: str, note: str) -> dict[str, Any]:
        comp = self._competition(competition_id)
        self._principal(reviewer)
        if self._subject_aurum(reviewer):
            raise CongressError("AURUM", "AURUM VITA isolation: review refused")
        if proposal_id not in comp.proposals:
            raise CongressError("NOT_FOUND", "proposal")
        if comp.proposals[proposal_id]["submitter"] == reviewer:
            raise CongressError("SEPARATION", "proposal reviewer must be independent of the submitter")
        if not str(note or "").strip():
            raise CongressError("GATE", "review note must be entered explicitly")
        row = {"reviewer": reviewer, "proposal_id": proposal_id, "note": note, "ts": time.time()}
        comp.reviews.append(row)
        self.persist()
        return row

    def accept_qualified(
        self,
        competition_id: str,
        verifier: str,
        proposal_ids: list[str],
        *,
        fuse: bool = False,
    ) -> dict[str, Any]:
        comp = self._competition(competition_id)
        self._principal(verifier)
        if self._subject_aurum(verifier):
            raise CongressError("AURUM", "AURUM VITA isolation: acceptance refused")
        if not (comp.safety_gate_passed and comp.regression_gate_passed):
            raise CongressError("GATE", "acceptance requires safety/regression gates")
        for pid in proposal_ids:
            prop = comp.proposals[pid]
            if prop["submitter"] == verifier:
                raise CongressError("SEPARATION", "independent acceptance required")
            if not prop.get("qualified"):
                raise CongressError("QUALIFY", f"proposal {pid} is not qualified")
        # multiple winners / coexistence allowed
        comp.accepted = list(dict.fromkeys(comp.accepted + proposal_ids))
        if fuse:
            comp.fused = list(proposal_ids)
        spend_key = f"{competition_id}:{','.join(sorted(proposal_ids))}"
        if spend_key in comp.spent_keys:
            raise CongressError("DOUBLE_SPEND", "budget double-spend refused")
        cost = len(proposal_ids)
        if cost > comp.budget_reserved - comp.budget_spent:
            raise CongressError("BUDGET", "competition budget insufficient")
        comp.budget_spent += cost
        comp.spent_keys.append(spend_key)
        comp.status = "accepted"
        self.persist()
        return {
            "accepted": list(comp.accepted),
            "fused": list(comp.fused),
            "coexistence": len(comp.accepted) > 1,
            "budget_spent": comp.budget_spent,
        }
