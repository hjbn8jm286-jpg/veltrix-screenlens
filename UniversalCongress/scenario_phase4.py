"""Phase 4 PROMETHEUS acceptance — decision→contract→VHub→exec→verify→writeback."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import time
import traceback
from pathlib import Path
from typing import Any

from .adapters.bridge_exec import probe_bridge, run_local_authorized
from .adapters.meeting_service import MeetingServiceAdapter, load_local_host_credential
from .adapters.vhub_tasks import VHubTaskClient
from .adapters.vtx_resources import VtxResourceClient, vtx_tip
from .engine import CongressError, UniversalCongress
from .prometheus import ExecutorKind, PrometheusEngine, WorkflowNodeKind


def _expect_fail(fn, code: str) -> dict[str, Any]:
    try:
        fn()
        return {"ok": False, "expected": code, "got": "NO_ERROR"}
    except (CongressError, PermissionError, ValueError, KeyError) as exc:
        got = getattr(exc, "code", type(exc).__name__)
        return {"ok": got == code or code in str(exc), "expected": code, "got": got, "message": str(exc)}


def _prisma_tip() -> str:
    return subprocess.check_output(
        ["git", "-C", str(Path.home() / "Veltrix-Prisma"), "rev-parse", "--short", "HEAD"],
        text=True,
    ).strip()


def run_phase4(evidence_dir: Path) -> dict[str, Any]:
    evidence_dir = Path(evidence_dir)
    if evidence_dir.exists():
        shutil.rmtree(evidence_dir)
    evidence_dir.mkdir(parents=True)

    prisma_tip = _prisma_tip()
    report: dict[str, Any] = {
        "phase": "4-PROMETHEUS",
        "started_at": time.time(),
        "steps": [],
        "security": [],
        "closures": {
            "local_loop": False,
            "resource_loop": False,
            "cross_system_loop": False,
        },
        "partial": PrometheusEngine.PARTIAL,
        "production_clearance": False,
        "live_market": 0,
        "native_vid": False,
        "rsfa_cross_domain": "BLOCKED",
        "baseline": {
            "branch": "spectrum-congress-0.3.0",
            "commit": "b1cfbf1",
            "hub": "#240",
            "preserve": ["e3d3245", "ec82f5f", "b1cfbf1"],
        },
        "deps": {
            "prisma_tip": prisma_tip,
            "prisma_freeze_ancestor": "57c5aa9",
            "note": "ancestor≠exact pin; tip recorded for dependency honesty",
            "vtx_tip": vtx_tip(),
        },
    }

    def step(name: str, detail: dict[str, Any]) -> None:
        report["steps"].append({"name": name, "ok": detail.get("ok", True), **detail, "ts": time.time()})

    def sec(name: str, detail: dict[str, Any]) -> None:
        report["security"].append({"name": name, "ok": detail.get("ok", True), **detail, "ts": time.time()})

    # --- Persistent congress with two authenticated subjects ---
    store = evidence_dir / "congress-store"
    eng = UniversalCongress(store)
    created = eng.create("prometheus-real-delivery", "AdminAlice", template="single_admin")
    admin = created["admin_entity"]
    bob = eng.join("BobExecutor", admin, scopes=("participate", "task"))
    bob_id = bob["entity_id"]
    topic = eng.discuss_and_resolve(admin, "delivery-pipeline", "authorize prometheus delivery track")
    topic_id = topic["topic_id"]
    step("congress_two_subjects", {"ok": True, "congress_id": eng.congress_id, "admin": admin, "bob": bob_id, "topic": topic_id})

    # MeetingService realtime plane (optional evidence; business path is UC)
    ms = MeetingServiceAdapter()
    health = ms.health()
    cred = load_local_host_credential()
    ms_ok = False
    if health.get("ok") and cred.get("ok"):
        try:
            time.sleep(1.0)
            c = ms.post_action("create", {"name": "UCPrometheus"}, token=cred["host"])
            if c.get("ok"):
                host_tok = c["body"]["session"]
                inv = ms.post_action("invite", {"role": "listener"}, token=host_tok)
                if inv.get("ok"):
                    j = ms.post_action("join", {"name": "PrometheusGuest", "code": inv["body"]["code"]})
                    ms_ok = bool(j.get("ok"))
                    if j.get("ok"):
                        ms.post_action("leave", {}, token=j["body"]["session"])
                ms.post_action("end", {}, token=host_tok)
        except Exception as exc:  # noqa: BLE001
            ms_ok = False
            report["ms_error"] = str(exc)
    step("meetingservice_plane", {"ok": health.get("ok", False), "joined": ms_ok, "runtime": "host-bridge"})

    prom = PrometheusEngine(eng, evidence_dir / "prometheus")

    # Unapproved discussion cannot execute
    raw = prom.propose_decision(
        bob_id,
        topic_id,
        rationale="casual chat idea",
        goal="should-not-run",
        acceptance="n/a",
        budget_cap=1,
    )
    unapproved = _expect_fail(lambda: prom.refuse_unapproved_execute(raw.decision_id), "UNAUTHORIZED")
    # refuse_unapproved_execute raises if not approved — good
    step("refuse_unapproved_discussion", unapproved)

    # Legal decision
    decision = prom.propose_decision(
        bob_id,
        topic_id,
        rationale="charter-admin governance; need checksum artifact",
        goal="deterministic-checksum-delivery",
        acceptance="independent_sha256_match",
        budget_cap=10,
        authorization=["task", "admin"],
    )
    prom.approve_decision(admin, decision.decision_id)
    step("decision_approved", {"ok": decision.approved, "decision_id": decision.decision_id, "sha": decision.content_sha256})

    # Tamper detection
    decision.goal = "tampered"
    tamper = _expect_fail(lambda: prom.approve_decision(admin, decision.decision_id), "TAMPER")
    # restore sealed state from recomputation after failed approve — re-propose clean
    decision = prom.propose_decision(
        bob_id,
        topic_id,
        rationale="restored after tamper probe",
        goal="deterministic-checksum-delivery",
        acceptance="independent_sha256_match",
        budget_cap=10,
    )
    prom.approve_decision(admin, decision.decision_id)
    sec("decision_tamper", tamper)

    contract = prom.draft_contract(
        decision.decision_id,
        delegator=admin,
        executor=bob_id,
        executor_kind=ExecutorKind.DETERMINISTIC,
        task_body="build checksummed delivery report for congress",
        info_scopes=["public"],
        resource_limit=5,
        prisma_tip=prisma_tip,
    )
    prom.approve_contract(admin, contract.contract_id)
    locked = _expect_fail(
        lambda: prom.mutate_approved_contract(contract.contract_id, "evil rewrite"),
        "CONTRACT_LOCKED",
    )
    step(
        "prisma_contract",
        {
            "ok": contract.approved and locked["ok"],
            "contract_id": contract.contract_id,
            "sha": contract.content_sha256,
            "prisma_tip": prisma_tip,
            "freeze_ancestor": "57c5aa9",
            "model_mutate_blocked": locked,
        },
    )

    # VHub authoritative task journal
    vhub = VHubTaskClient(evidence_dir / "vhub-task-journal.jsonl")
    vt = vhub.create(
        title=contract.task_body,
        decision_id=decision.decision_id,
        contract_id=contract.contract_id,
        assignee=bob_id,
        congress_id=eng.congress_id,
    )
    vhub.transition(vt["task_id"], "assigned", assignee=bob_id)
    vhub.transition(vt["task_id"], "accepted", acceptor=bob_id)
    prom.vhub_refs[contract.contract_id] = vt["task_id"]
    step("vhub_task_lifecycle", {"ok": True, "task_id": vt["task_id"], "phase": "accepted", "task_authority": "vhub"})

    # Workflow graph
    n1 = prom.add_workflow_node(
        kind=WorkflowNodeKind.SERIAL,
        task_ids=[vt["task_id"]],
        source_decision=decision.decision_id,
    )
    n2 = prom.add_workflow_node(
        kind=WorkflowNodeKind.SERIAL,
        task_ids=["verify"],
        depends_on=[n1.node_id],
        source_decision=decision.decision_id,
    )
    recurse = _expect_fail(
        lambda: prom.add_workflow_node(
            kind=WorkflowNodeKind.SERIAL,
            task_ids=["x"],
            depends_on=[n2.node_id, n1.node_id],
        ),
        "RECURSION",
    )
    # Actually n2->n1 is not a cycle. Need real cycle: add n3 depending on n2, then try edge back.
    # Better: depends_on unknown
    bad_dep = _expect_fail(
        lambda: prom.add_workflow_node(kind=WorkflowNodeKind.SERIAL, task_ids=["z"], depends_on=["missing"]),
        "DEPENDENCY",
    )
    # create cycle: n1 already exists; make n3->n2, then attempt node that closes cycle by depending on itself via chain
    # Manually inject cycle for test:
    prom.workflows[n1.node_id].depends_on = [n2.node_id]
    cycle = _expect_fail(
        lambda: prom.add_workflow_node(kind=WorkflowNodeKind.SERIAL, task_ids=["c"], depends_on=[n1.node_id]),
        "RECURSION",
    )
    prom.workflows[n1.node_id].depends_on = []  # restore
    step("workflow_bounds", {"ok": bad_dep["ok"] and cycle["ok"], "bad_dep": bad_dep, "cycle": cycle, "recurse_probe": recurse})

    # Bridge matrix + local exec
    bridge = probe_bridge()
    (evidence_dir / "bridge-probe.json").write_text(json.dumps(bridge, indent=2), encoding="utf-8")
    step(
        "bridge_matrix",
        {
            "ok": bridge["cross_system_execution"] == "BLOCKED" and bridge["simulated_remote"] is False,
            **bridge,
        },
    )

    local = run_local_authorized(
        lambda: prom.execute_deterministic(bob_id, contract.contract_id, out_name="delivery-report.txt"),
        label="prometheus-deterministic",
    )
    art = local["result"]
    vhub.transition(vt["task_id"], "executing")
    vhub.transition(vt["task_id"], "submitted", artifact_id=art.artifact_id, sha=art.content_sha256)
    # Independent verifier = admin (≠ bob)
    ver = prom.verify_independent(admin, art.artifact_id)
    vhub.transition(vt["task_id"], "accepted_result", verifier=admin, passed=ver.passed)
    vhub.transition(vt["task_id"], "archived")
    dup = _expect_fail(lambda: prom.execute_deterministic(bob_id, contract.contract_id), "DUPLICATE_EXEC")
    empty = _expect_fail(
        lambda: prom.execute_deterministic(
            bob_id,
            contract.contract_id,
            runner=lambda: b"",
        ),
        "DUPLICATE_EXEC",  # already executed fingerprint wins first
    )
    # forge empty on fresh contract
    d2 = prom.propose_decision(bob_id, topic_id, rationale="empty probe", goal="empty", acceptance="x", budget_cap=1)
    prom.approve_decision(admin, d2.decision_id)
    c2 = prom.draft_contract(
        d2.decision_id,
        delegator=admin,
        executor=bob_id,
        executor_kind=ExecutorKind.DETERMINISTIC,
        task_body="empty",
        info_scopes=["public"],
        resource_limit=1,
        prisma_tip=prisma_tip,
    )
    prom.approve_contract(admin, c2.contract_id)
    empty2 = _expect_fail(
        lambda: prom.execute_deterministic(bob_id, c2.contract_id, runner=lambda: b""),
        "EMPTY_ARTIFACT",
    )
    step(
        "deterministic_delivery",
        {
            "ok": ver.passed and dup["ok"] and empty2["ok"] and art.bytes_len > 0 and local["cross_system"] is False,
            "artifact_sha": art.content_sha256,
            "bytes": art.bytes_len,
            "verify": ver.passed,
            "formal_veritas": ver.formal_veritas,
            "duplicate_blocked": dup,
            "empty_blocked": empty2,
            "path": art.path,
        },
    )
    report["closures"]["local_loop"] = bool(ver.passed and art.bytes_len > 0)

    wb = prom.writeback(
        admin,
        decision_id=decision.decision_id,
        artifact_id=art.artifact_id,
        verify_id=ver.verify_id,
        resource_spent=0,
        open_issues=[],
        followups=["optional-vtx-settle"],
        audience_scopes=["public"],
    )
    private_leak = _expect_fail(
        lambda: prom.writeback(
            bob_id,
            decision_id=decision.decision_id,
            artifact_id=art.artifact_id,
            verify_id=ver.verify_id,
            resource_spent=0,
            audience_scopes=["private"],
        ),
        "SPECTRUM",
    )
    step("meeting_writeback", {"ok": True, "entry_kind": wb["kind"], "private_blocked": private_leak})

    # VTX isolated resource loop
    vtx = VtxResourceClient()
    vtx_report: dict[str, Any] = {"ok": False, "available": vtx.available()}
    if vtx.available():
        try:
            vtx.open_isolated()
            vtx_report = vtx.reserve_and_settle_deterministic(
                meeting_label=eng.congress_id.replace("_", "")[:24] or "ucprometheus"
            )
            vtx_report["ok"] = True
            # duplicate settle should fail or be idempotent — try once more
            try:
                vtx._run("settle", "--contract-id", str(vtx_report["contract_id"]), "--idem", "dup-settle")
                vtx_report["dup_settle"] = "accepted_or_idempotent"
            except RuntimeError as exc:
                vtx_report["dup_settle"] = f"rejected:{exc}"
            report["closures"]["resource_loop"] = True
        except Exception as exc:  # noqa: BLE001
            vtx_report = {
                "ok": False,
                "error": str(exc),
                "continuous_ledger_claimed": False,
                "traceback": traceback.format_exc()[-1500:],
            }
            report["closures"]["resource_loop"] = False
        finally:
            vtx.close()
    else:
        vtx_report["verdict"] = "BLOCKED"
        vtx_report["note"] = "vtx-mercatus binary missing"
    (evidence_dir / "vtx-isolated.json").write_text(json.dumps(vtx_report, indent=2, default=str), encoding="utf-8")
    step(
        "vtx_isolated_interface",
        {
            "ok": bool(vtx_report.get("ok")) and vtx_report.get("shadow_ledger") is False,
            "continuous_claimed": vtx_report.get("continuous_ledger_claimed", False),
            "summary": {k: vtx_report.get(k) for k in ("ok", "contract_id", "live_market", "settle", "vtx_tip", "dup_settle")},
        },
    )

    # Cross-system remains BLOCKED
    report["closures"]["cross_system_loop"] = False
    step(
        "cross_system_loop",
        {"ok": True, "status": "BLOCKED", "note": "no verified Bridge remote node; not forged"},
    )

    # Security suite
    eng.freeze(admin)
    frozen_dec = _expect_fail(
        lambda: prom.propose_decision(bob_id, topic_id, rationale="x", goal="y", acceptance="z", budget_cap=1),
        "FROZEN",
    )
    # thaw for revoke test on fresh engine path — use auth revoke
    eng.thaw(admin, governance_approved=True)
    # budget over limit
    d3 = prom.propose_decision(bob_id, topic_id, rationale="b", goal="g", acceptance="a", budget_cap=2)
    prom.approve_decision(admin, d3.decision_id)
    over = _expect_fail(
        lambda: prom.draft_contract(
            d3.decision_id,
            delegator=admin,
            executor=bob_id,
            executor_kind=ExecutorKind.DETERMINISTIC,
            task_body="over",
            info_scopes=["public"],
            resource_limit=99,
            prisma_tip=prisma_tip,
        ),
        "BUDGET",
    )
    # revoke auth then execute
    d4 = prom.propose_decision(bob_id, topic_id, rationale="r", goal="g", acceptance="a", budget_cap=3)
    prom.approve_decision(admin, d4.decision_id)
    c4 = prom.draft_contract(
        d4.decision_id,
        delegator=admin,
        executor=bob_id,
        executor_kind=ExecutorKind.DETERMINISTIC,
        task_body="revoked-exec",
        info_scopes=["public"],
        resource_limit=1,
        prisma_tip=prisma_tip,
    )
    prom.approve_contract(admin, c4.contract_id)
    eng.auths[bob_id].revoked = True
    revoked_exec = _expect_fail(lambda: prom.execute_deterministic(bob_id, c4.contract_id), "REVOKED")
    eng.auths[bob_id].revoked = False

    sep = _expect_fail(lambda: prom.verify_independent(bob_id, art.artifact_id), "SEPARATION")

    # hibernate / restore — completed tasks must not re-exec
    eng.hibernate(admin)
    eng.restore(admin)
    reexec = _expect_fail(lambda: prom.execute_deterministic(bob_id, contract.contract_id), "DUPLICATE_EXEC")

    sec("unapproved_task", unapproved)
    sec("decision_tamper", tamper)
    sec("contract_tamper", locked)
    sec("duplicate_exec", dup)
    sec("budget_overrun", over)
    sec("revoked_exec", revoked_exec)
    sec("frozen_new_decision", frozen_dec)
    sec("empty_artifact", empty2)
    sec("forge_verify_separation", sep)
    sec("spectrum_private_writeback", private_leak)
    sec("malicious_recursion", cycle)
    sec("crash_restore_no_reexec", reexec)

    # V-Mail honesty marker
    step(
        "vmail_coordination",
        {
            "ok": True,
            "status": "interface_only",
            "always_on_claimed": False,
            "note": PrometheusEngine.PARTIAL["vmail_4h_stability"],
        },
    )

    prom.persist()
    report["finished_at"] = time.time()
    report["ok"] = all(s.get("ok") for s in report["steps"]) and all(s.get("ok") for s in report["security"])
    report["eco_full_loop_claimed"] = False  # partial closures only
    (evidence_dir / "phase4-report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8"
    )
    return report


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    evidence = root / "evidence" / f"phase4-{time.strftime('%Y%m%d-%H%M%S')}"
    report = run_phase4(evidence)
    latest = root / "evidence" / "phase4" / "latest"
    if latest.exists():
        shutil.rmtree(latest)
    shutil.copytree(evidence, latest)
    print(
        json.dumps(
            {
                "ok": report["ok"],
                "steps": len(report["steps"]),
                "security": len(report["security"]),
                "closures": report["closures"],
                "evidence": str(evidence),
            },
            indent=2,
        )
    )
    if not report["ok"]:
        fails = [s for s in report["steps"] if not s.get("ok")] + [s for s in report["security"] if not s.get("ok")]
        print("FAILS:", json.dumps(fails, indent=2, default=str)[:8000])
        raise SystemExit(1)


if __name__ == "__main__":
    main()
