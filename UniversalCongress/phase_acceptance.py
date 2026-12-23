"""Live Mac acceptance for Phase 5 and Phase 6.

Runs the real host gates in an isolated store, including refusal cases.
A passing result is local acceptance only. It does not set production clearance.
"""
from __future__ import annotations

import hashlib
import json
import tempfile
import time
from pathlib import Path
from typing import Any, Callable

from .engine import CongressError
from .phase5 import _sha

FINGERPRINT_FILES = (
    "phase5.py",
    "phase6.py",
    "phase_acceptance.py",
    "native_host.py",
    "adapters/bridge_exec.py",
)


def code_fingerprint() -> str:
    root = Path(__file__).resolve().parent
    digest = hashlib.sha256()
    for name in FINGERPRINT_FILES:
        path = root / name
        digest.update(name.encode("utf-8"))
        digest.update(path.read_bytes() if path.is_file() else b"missing")
    return digest.hexdigest()


def _expect(code: str, fn: Callable[[], Any]) -> str:
    try:
        fn()
    except CongressError as exc:
        if exc.code != code:
            raise AssertionError(f"expected {code}, got {exc.code}: {exc}") from exc
        return exc.code
    raise AssertionError(f"expected {code}, call succeeded")


def _record(rows: list[dict[str, Any]], gate: str, fn: Callable[[], Any]) -> None:
    try:
        detail = fn()
        rows.append({"gate": gate, "ok": True, "detail": detail if isinstance(detail, (str, int, float, bool)) or detail is None else "ok"})
    except Exception as exc:  # noqa: BLE001
        rows.append({"gate": gate, "ok": False, "detail": f"{type(exc).__name__}: {exc}"})


def run_phase_acceptance(evidence_root: Path, *, include_mac: bool = False) -> dict[str, Any]:
    from .native_host import NativeCongressHost

    phase5: list[dict[str, Any]] = []
    phase6: list[dict[str, Any]] = []
    mac: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory(prefix="vlens-phase-accept-") as tmp:
        host = NativeCongressHost(Path(tmp) / "host")
        human = host.handle("register_subject", {"kind": "human", "display": "Acceptor", "isolation": ""})
        agent_a = host.handle("register_subject", {"kind": "agent", "display": "AgentA", "isolation": ""})
        agent_b = host.handle("register_subject", {"kind": "agent", "display": "AgentB", "isolation": ""})
        agent_c = host.handle("register_subject", {"kind": "agent", "display": "AgentC", "isolation": ""})
        marked = host.handle("register_subject", {"kind": "agent", "display": "ordinary-marked", "isolation": "aurum_vita"})
        host.handle("set_operator", {"entity_id": human["entity_id"]})
        congress = host.handle("create_congress", {"mission": "phase acceptance"})
        cid = congress["congress_id"]
        for subject in (agent_a, agent_b, agent_c):
            host.handle("join_congress", {"congress_id": cid, "entity_id": subject["entity_id"]})

        def compose(**extra: Any) -> dict[str, Any]:
            args = {
                "members": [agent_a["entity_id"], agent_b["entity_id"]],
                "kind": "task",
                "mission": "joint review",
                "representative": agent_a["entity_id"],
                "declared_capabilities": ["review"],
                "member_delegations": {agent_a["entity_id"]: ["review"]},
                "budget_reserved": 4,
                "congress_id": cid,
            }
            args.update(extra)
            return host.handle("phase5_compose", args)

        def grant_review() -> dict[str, Any]:
            return host.handle(
                "phase5_grant_capability",
                {"provider": agent_b["entity_id"], "consumer": agent_a["entity_id"], "capability": "review", "congress_id": cid},
            )

        _record(phase5, "compositio_preserves_members", lambda: _assert_members(compose(), agent_a, agent_b))
        def reject_permission_union() -> str:
            composed = compose(
                declared_capabilities=["review", "admin_all"],
                member_delegations={agent_a["entity_id"]: ["review"]},
            )
            return _expect(
                "UNION",
                lambda: host.handle(
                    "phase5_invoke",
                    {
                        "composite_id": composed["composite_id"],
                        "actor": agent_a["entity_id"],
                        "capability": "admin_all",
                        "owner_grant": True,
                        "domain_allows": True,
                        "runtime_allows": True,
                    },
                ),
            )

        _record(phase5, "compositio_rejects_permission_union", reject_permission_union)
        _record(
            phase5,
            "invoke_requires_owner_grant",
            lambda: _expect(
                "OWNER",
                lambda: host.handle(
                    "phase5_invoke",
                    {
                        "composite_id": compose()["composite_id"],
                        "actor": agent_a["entity_id"],
                        "capability": "review",
                        "owner_grant": False,
                        "domain_allows": True,
                        "runtime_allows": True,
                    },
                ),
            ),
        )

        def revoke_review_grants() -> None:
            for grant_id, grant in list(host.phase5.capability_grants.items()):
                if grant.consumer == agent_a["entity_id"] and grant.capability == "review" and not grant.revoked:
                    host.phase5.revoke_capability(grant_id)

        def invoke_needs_live_grant() -> str:
            revoke_review_grants()
            composed = compose()
            return _expect(
                "GRANT",
                lambda: host.handle(
                    "phase5_invoke",
                    {
                        "composite_id": composed["composite_id"],
                        "actor": agent_a["entity_id"],
                        "capability": "review",
                        "owner_grant": True,
                        "domain_allows": True,
                        "runtime_allows": True,
                        "cost": 1,
                    },
                ),
            )

        _record(phase5, "invoke_requires_live_capability_grant", invoke_needs_live_grant)

        def invoke_then_revoke() -> str:
            revoke_review_grants()
            composed = compose()
            grant = grant_review()
            host.handle(
                "phase5_invoke",
                {
                    "composite_id": composed["composite_id"],
                    "actor": agent_a["entity_id"],
                    "capability": "review",
                    "owner_grant": True,
                    "domain_allows": True,
                    "runtime_allows": True,
                    "cost": 1,
                },
            )
            host.phase5.revoke_capability(grant["grant_id"])
            composed2 = compose()
            return _expect(
                "GRANT",
                lambda: host.handle(
                    "phase5_invoke",
                    {
                        "composite_id": composed2["composite_id"],
                        "actor": agent_a["entity_id"],
                        "capability": "review",
                        "owner_grant": True,
                        "domain_allows": True,
                        "runtime_allows": True,
                    },
                ),
            )

        _record(phase5, "revoked_capability_grant_blocks_invoke", invoke_then_revoke)
        _record(
            phase5,
            "aurum_compose_refused",
            lambda: _expect(
                "AURUM",
                lambda: compose(
                    members=[agent_a["entity_id"], marked["entity_id"]],
                    representative=agent_a["entity_id"],
                    member_delegations={agent_a["entity_id"]: ["review"], marked["entity_id"]: ["review"]},
                ),
            ),
        )
        _record(
            phase5,
            "separation_blocks_unfinished_task",
            lambda: _separation_task(host, compose()),
        )

        def succession_flow() -> str:
            case = host.handle(
                "phase5_succession_propose",
                {
                    "mode": "partial",
                    "sources": [agent_a["entity_id"]],
                    "targets": [agent_b["entity_id"]],
                    "items": ["mission", "tasks"],
                    "proposer": human["entity_id"],
                    "congress_id": cid,
                },
            )
            case_id = case["case_id"]
            host.handle("phase5_succession_advance", {"case_id": case_id, "step": "provenance", "rights_ok": True, "conflict": False})
            host.handle("phase5_succession_advance", {"case_id": case_id, "step": "approve", "actor": human["entity_id"]})
            host.handle("phase5_succession_advance", {"case_id": case_id, "step": "accept", "actor": agent_a["entity_id"]})
            host.handle("phase5_succession_advance", {"case_id": case_id, "step": "accept", "actor": agent_b["entity_id"]})
            host.handle("phase5_succession_advance", {"case_id": case_id, "step": "isolate", "payload": {"mission": "continue", "tasks": "t1"}})
            _expect("SEPARATION", lambda: host.handle("phase5_succession_advance", {"case_id": case_id, "step": "verify", "verifier": agent_a["entity_id"]}))
            host.handle("phase5_succession_advance", {"case_id": case_id, "step": "verify", "verifier": agent_c["entity_id"]})
            host.handle("phase5_succession_advance", {"case_id": case_id, "step": "switch"})
            done = host.handle("phase5_succession_advance", {"case_id": case_id, "step": "revoke_old"})
            if done.get("status") != "completed":
                raise AssertionError(done)
            rolled = host.handle("phase5_succession_advance", {"case_id": case_id, "step": "rollback"})
            if rolled.get("status") != "rolled_back":
                raise AssertionError(rolled)
            return "completed_and_rolled_back"

        _record(phase5, "successio_gated_handoff_and_rollback", succession_flow)
        _record(
            phase5,
            "successio_refuses_keys_and_balance",
            lambda: _expect(
                "FORBIDDEN_ITEM",
                lambda: host.handle(
                    "phase5_succession_propose",
                    {
                        "mode": "whole",
                        "sources": [agent_a["entity_id"]],
                        "targets": [agent_b["entity_id"]],
                        "items": ["private_key", "balance"],
                        "proposer": human["entity_id"],
                    },
                ),
            ),
        )
        _record(
            phase5,
            "successio_blocks_human_impersonation",
            lambda: _expect(
                "IMPERSONATION",
                lambda: host.handle(
                    "phase5_succession_propose",
                    {
                        "mode": "partial",
                        "sources": [human["entity_id"]],
                        "targets": [agent_a["entity_id"]],
                        "items": ["mission"],
                        "proposer": human["entity_id"],
                    },
                ),
            ),
        )

        def genesis_flow() -> str:
            case = host.handle(
                "phase5_genesis_propose",
                {
                    "kind": "agent",
                    "display": "BornAgent",
                    "relation": "delegated",
                    "parent_delegation": ["participate"],
                    "budget_reserved": 2,
                    "congress_id": cid,
                },
            )
            _expect("CONSTITUTION", lambda: host.handle("phase5_genesis_advance", {"case_id": case["case_id"], "step": "approve", "constitution_allows": False}))
            host.handle("phase5_genesis_advance", {"case_id": case["case_id"], "step": "approve", "constitution_allows": True})
            _expect("BUDGET", lambda: host.handle("phase5_genesis_advance", {"case_id": case["case_id"], "step": "reserve", "available": 1}))
            host.handle("phase5_genesis_advance", {"case_id": case["case_id"], "step": "reserve", "available": 2})
            registered = host.handle("phase5_genesis_advance", {"case_id": case["case_id"], "step": "register"})
            if registered.get("status") != "identity_registered":
                raise AssertionError(registered)
            _expect("SEPARATION", lambda: host.handle("phase5_genesis_advance", {"case_id": case["case_id"], "step": "certify", "verifier": human["entity_id"]}))
            certified = host.handle("phase5_genesis_advance", {"case_id": case["case_id"], "step": "certify", "verifier": agent_c["entity_id"]})
            if not certified.get("capability_certified"):
                raise AssertionError(certified)
            lineage = host.phase5.lineage[-1]
            for key in ("inherits_membership", "inherits_keys", "inherits_memory", "inherits_permissions", "inherits_balance", "inherits_credit"):
                if lineage.get(key):
                    raise AssertionError(f"genesis inherited {key}")
            return registered["entity_id"]

        _record(phase5, "genesis_non_inheritance_and_independent_certify", genesis_flow)
        _record(
            phase5,
            "genesis_refuses_aurum",
            lambda: _expect(
                "AURUM",
                lambda: host.handle(
                    "phase5_genesis_propose",
                    {
                        "kind": "agent",
                        "display": "MarkedBorn",
                        "budget_reserved": 1,
                        "isolation": "aurum_vita",
                        "congress_id": cid,
                    },
                ),
            ),
        )

        def certamen_flow() -> str:
            comp = host.handle(
                "phase5_certamen_publish",
                {"domain_id": "dom_a", "requirement": "need a verifier", "budget_reserved": 4, "congress_id": cid, "publisher": human["entity_id"]},
            )
            competition_id = comp["competition_id"]
            body = "proposal-one"
            _expect(
                "GATE",
                lambda: host.handle(
                    "phase5_certamen_submit",
                    {"competition_id": competition_id, "submitter": agent_a["entity_id"], "body": body, "domain_id": "dom_a"},
                ),
            )
            _expect(
                "EVIDENCE",
                lambda: host.handle(
                    "phase5_certamen_submit",
                    {
                        "competition_id": competition_id,
                        "submitter": agent_a["entity_id"],
                        "body": body,
                        "evidence_sha256": "deadbeef",
                        "domain_id": "dom_a",
                    },
                ),
            )
            prop = host.handle(
                "phase5_certamen_submit",
                {
                    "competition_id": competition_id,
                    "submitter": agent_a["entity_id"],
                    "body": body,
                    "evidence_sha256": _sha(body),
                    "domain_id": "dom_a",
                },
            )
            _expect(
                "DOMAIN",
                lambda: host.handle(
                    "phase5_certamen_submit",
                    {
                        "competition_id": competition_id,
                        "submitter": agent_b["entity_id"],
                        "body": "cross",
                        "evidence_sha256": _sha("cross"),
                        "domain_id": "dom_b",
                    },
                ),
            )
            _expect("GATE", lambda: host.handle("phase5_certamen_advance", {"competition_id": competition_id, "step": "score", "proposal_id": prop["proposal_id"], "score": 0.9}))
            _expect(
                "GATE",
                lambda: host.handle(
                    "phase5_certamen_advance",
                    {"competition_id": competition_id, "step": "gates", "safety_ok": True, "regression_ok": False},
                ),
            )
            host.handle("phase5_certamen_advance", {"competition_id": competition_id, "step": "gates", "safety_ok": True, "regression_ok": True})
            host.handle("phase5_certamen_advance", {"competition_id": competition_id, "step": "score", "proposal_id": prop["proposal_id"], "score": 0.9})
            _expect(
                "SEPARATION",
                lambda: host.handle(
                    "phase5_certamen_advance",
                    {"competition_id": competition_id, "step": "review", "reviewer": agent_a["entity_id"], "proposal_id": prop["proposal_id"], "note": "self review"},
                ),
            )
            host.handle(
                "phase5_certamen_advance",
                {"competition_id": competition_id, "step": "review", "reviewer": agent_c["entity_id"], "proposal_id": prop["proposal_id"], "note": "independent review"},
            )
            body2 = "proposal-two"
            prop2 = host.handle(
                "phase5_certamen_submit",
                {
                    "competition_id": competition_id,
                    "submitter": agent_b["entity_id"],
                    "body": body2,
                    "evidence_sha256": _sha(body2),
                    "domain_id": "dom_a",
                },
            )
            host.handle("phase5_certamen_advance", {"competition_id": competition_id, "step": "score", "proposal_id": prop2["proposal_id"], "score": 0.8})
            accepted = host.handle(
                "phase5_certamen_advance",
                {
                    "competition_id": competition_id,
                    "step": "accept",
                    "verifier": agent_c["entity_id"],
                    "proposal_ids": [prop["proposal_id"], prop2["proposal_id"]],
                    "fuse": False,
                },
            )
            if not accepted.get("coexistence"):
                raise AssertionError(accepted)
            _expect(
                "DOUBLE_SPEND",
                lambda: host.handle(
                    "phase5_certamen_advance",
                    {
                        "competition_id": competition_id,
                        "step": "accept",
                        "verifier": agent_c["entity_id"],
                        "proposal_ids": [prop["proposal_id"], prop2["proposal_id"]],
                        "fuse": False,
                    },
                ),
            )
            return "coexistence_accepted"

        _record(phase5, "certamen_evidence_domain_gates_review_coexistence", certamen_flow)

        def freeze_blocks() -> str:
            host.handle("freeze", {"congress_id": cid})
            try:
                return _expect("FROZEN", lambda: compose())
            finally:
                host.handle("thaw", {"congress_id": cid, "governance_approved": True})

        _record(phase5, "freeze_blocks_phase5", freeze_blocks)

        def plural() -> str:
            host.handle(
                "phase6_submit_perspective",
                {"subject": agent_a["entity_id"], "stance": "support", "evidence": "cost is covered", "dissent": False, "rights_ok": True, "congress_id": cid},
            )
            dissent = host.handle(
                "phase6_submit_perspective",
                {"subject": agent_b["entity_id"], "stance": "oppose", "evidence": "risk remains", "dissent": True, "rights_ok": True, "congress_id": cid},
            )
            if not dissent.get("dissent_retained") or dissent.get("consensus_forced"):
                raise AssertionError(dissent)
            _expect(
                "RIGHTS",
                lambda: host.handle(
                    "phase6_submit_perspective",
                    {"subject": agent_a["entity_id"], "stance": "support", "evidence": "note", "dissent": False, "rights_ok": False, "congress_id": cid},
                ),
            )
            _expect(
                "AURUM",
                lambda: host.handle(
                    "phase6_submit_perspective",
                    {"subject": marked["entity_id"], "stance": "support", "evidence": "note", "dissent": False, "rights_ok": True, "congress_id": cid},
                ),
            )
            return "dissent_retained"

        _record(phase6, "cognitio_pluralis_keeps_dissent", plural)

        def review_chain() -> str:
            decision = host.handle("phase6_record_decision", {"congress_id": cid, "body": "adopt plan A"})
            review = host.handle("phase6_open_review", {"decision_id": decision["decision_id"], "opener": human["entity_id"], "rights_ok": True})
            host.handle(
                "phase6_attach_evidence",
                {"review_id": review["review_id"], "subject": agent_b["entity_id"], "body": "plan A misses cost", "dissent": True, "rights_ok": True},
            )
            _expect(
                "GATE",
                lambda: host.handle(
                    "phase6_close_review",
                    {
                        "review_id": review["review_id"],
                        "outcome": "amended",
                        "amendment": "plan B",
                        "rights_ok": True,
                        "quorum_ok": False,
                        "audit_ok": True,
                    },
                ),
            )
            closed = host.handle(
                "phase6_close_review",
                {
                    "review_id": review["review_id"],
                    "outcome": "amended",
                    "amendment": "plan B",
                    "rights_ok": True,
                    "quorum_ok": True,
                    "audit_ok": True,
                },
            )
            if closed.get("original_body") != "adopt plan A" or not closed.get("chain_ok"):
                raise AssertionError(closed)
            verified = host.handle("phase6_verify_review", {"review_id": review["review_id"]})
            if not verified.get("ok"):
                raise AssertionError(verified)
            host.phase6.decisions[decision["decision_id"]].body = "tampered"
            _expect("HASH", lambda: host.phase6.verify_review_chain(review["review_id"]))
            host.phase6.decisions[decision["decision_id"]].body = "adopt plan A"
            host.phase6.reviews[review["review_id"]].link_sha256 = "00" * 32
            _expect("HASH", lambda: host.handle("phase6_verify_review", {"review_id": review["review_id"]}))
            host.phase6.reviews[review["review_id"]].link_sha256 = verified["link_sha256"]
            restored = host.handle("phase6_verify_review", {"review_id": review["review_id"]})
            if not restored.get("ok"):
                raise AssertionError(restored)
            _expect("IMMUTABLE", lambda: host.handle("phase6_record_decision", {"congress_id": cid, "body": "overwrite", "decision_id": decision["decision_id"]}))
            return "hash_chain_verified"

        _record(phase6, "decision_review_hash_chain_and_tamper", review_chain)

        def shared() -> str:
            artifact = host.handle(
                "phase6_create_artifact",
                {"owner": human["entity_id"], "congress_id": cid, "body": "shared analysis", "scope": ["read"], "rights_ok": True},
            )
            _expect(
                "RIGHTS",
                lambda: host.handle(
                    "phase6_grant_share",
                    {
                        "owner": human["entity_id"],
                        "recipient": agent_a["entity_id"],
                        "artifact_id": artifact["artifact_id"],
                        "scope": ["read"],
                        "owner_grant": False,
                    },
                ),
            )
            grant = host.handle(
                "phase6_grant_share",
                {
                    "owner": human["entity_id"],
                    "recipient": agent_a["entity_id"],
                    "artifact_id": artifact["artifact_id"],
                    "scope": ["read"],
                    "owner_grant": True,
                },
            )
            if grant.get("private_key_copied"):
                raise AssertionError("private key copied")
            read = host.handle("phase6_read_share", {"reader": agent_a["entity_id"], "grant_id": grant["grant_id"]})
            if read.get("body") != "shared analysis":
                raise AssertionError(read)
            _expect("RIGHTS", lambda: host.handle("phase6_read_share", {"reader": agent_b["entity_id"], "grant_id": grant["grant_id"]}))
            host.handle("phase6_revoke_share", {"owner": human["entity_id"], "grant_id": grant["grant_id"], "owner_grant": True})
            _expect("RIGHTS", lambda: host.handle("phase6_read_share", {"reader": agent_a["entity_id"], "grant_id": grant["grant_id"]}))
            _expect(
                "RIGHTS",
                lambda: host.handle(
                    "phase6_create_artifact",
                    {"owner": human["entity_id"], "congress_id": cid, "body": "private_key=abc", "scope": ["read"], "rights_ok": True},
                ),
            )
            return "revoked_read_denied"

        _record(phase6, "shared_cognition_grant_revoke_and_secret_refusal", shared)

        def phase6_freeze() -> str:
            host.handle("freeze", {"congress_id": cid})
            try:
                return _expect(
                    "FROZEN",
                    lambda: host.handle("phase6_record_decision", {"congress_id": cid, "body": "frozen decision"}),
                )
            finally:
                host.handle("thaw", {"congress_id": cid, "governance_approved": True})

        _record(phase6, "freeze_blocks_phase6", phase6_freeze)

        reloaded = NativeCongressHost(Path(tmp) / "host")
        _record(phase5, "phase5_persistence_reload", lambda: _assert_reload(reloaded.phase5.composites, "composite"))
        _record(phase6, "phase6_persistence_reload", lambda: _assert_reload(reloaded.phase6.decisions, "decision"))

    if include_mac:
        mac_host = NativeCongressHost(evidence_root)
        _record(mac, "local_vid", lambda: _mac_ok(mac_host.handle("vid_local_verify", {})))
        _record(mac, "local_bridge", lambda: _mac_ok(mac_host.handle("bridge_local_verify", {})))
        _record(mac, "local_multitrack", lambda: _mac_ok(mac_host.handle("media_live_verify", {})))

    report = {
        "ok": all(row["ok"] for row in phase5) and all(row["ok"] for row in phase6) and (all(row["ok"] for row in mac) if include_mac else True),
        "phase5": {"ok": all(row["ok"] for row in phase5), "gates": phase5},
        "phase6": {"ok": all(row["ok"] for row in phase6), "gates": phase6},
        "mac_runtime": {"ok": all(row["ok"] for row in mac) if mac else None, "gates": mac, "included": include_mac},
        "fingerprint": code_fingerprint(),
        "production_clearance": False,
        "checked_at": time.time(),
        "platform": "macos",
    }
    evidence_root.mkdir(parents=True, exist_ok=True)
    (evidence_root / "phase_acceptance.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    return report


def accepted_status(store: Path, phase: str) -> str:
    path = Path(store) / "phase_acceptance.json"
    if not path.is_file():
        return "candidate_local"
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return "candidate_local"
    section = report.get(phase) or {}
    if report.get("fingerprint") == code_fingerprint() and section.get("ok") is True:
        return "accepted_local"
    return "candidate_local"


def _assert_members(composed: dict[str, Any], agent_a: dict[str, Any], agent_b: dict[str, Any]) -> str:
    if set(composed["members"]) != {agent_a["entity_id"], agent_b["entity_id"]}:
        raise AssertionError(composed)
    return composed["composite_id"]


def _separation_task(host: Any, composed: dict[str, Any]) -> str:
    host.handle("phase5_composite_task", {"composite_id": composed["composite_id"], "task_id": "t1", "action": "add"})
    return _expect(
        "TASKS",
        lambda: host.handle("phase5_separate", {"composite_id": composed["composite_id"], "actor": composed["representative"], "settle_budget": True}),
    )


def _assert_reload(rows: dict[str, Any], label: str) -> str:
    if not rows:
        raise AssertionError(f"{label} missing after reload")
    return str(len(rows))


def _mac_ok(result: dict[str, Any]) -> str:
    if not result.get("ok"):
        raise AssertionError(result)
    return "ok"
