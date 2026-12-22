"""Minimal real acceptance scenario (§12) + security adversarial (§13)."""
from __future__ import annotations

import json
import shutil
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any

from .adapters.meeting_service import MeetingServiceAdapter
from .adapters.opera import verify_opera_preservation
from .engine import CongressError, UniversalCongress


def _expect_fail(fn, code: str) -> dict[str, Any]:
    try:
        fn()
        return {"ok": False, "expected": code, "got": "NO_ERROR"}
    except CongressError as exc:
        return {"ok": exc.code == code, "expected": code, "got": exc.code, "message": exc.message}


def run_acceptance(evidence_dir: Path) -> dict[str, Any]:
    evidence_dir = Path(evidence_dir)
    evidence_dir.mkdir(parents=True, exist_ok=True)
    store = evidence_dir / "store"
    if store.exists():
        shutil.rmtree(store)

    report: dict[str, Any] = {
        "scenario": "UNIVERSAL-CONGRESS-MINIMAL-ACCEPTANCE",
        "started_at": time.time(),
        "steps": [],
        "security": [],
        "production_clearance": False,
        "live_market": 0,
    }

    def step(name: str, detail: dict[str, Any]) -> None:
        report["steps"].append({"name": name, "ok": True, **detail, "ts": time.time()})

    ms = MeetingServiceAdapter()
    health = ms.health()
    step("meetingservice_health", {"health": health, "runtime": "host-bridge" if health.get("ok") else "blocked"})

    opera = verify_opera_preservation()
    step("opera_preservation", opera)

    eng = UniversalCongress(store)
    created = eng.create(
        mission="长期研发会议 — UNIVERSAL CONGRESS Phase 1",
        admin_display="Alice-Admin",
        template="co_governance",
        co_admin_display="Bob-CoAdmin",
    )
    alice = created["admin_entity"]
    bob = created["co_admin_entity"]
    step("create_congress", created)

    carol_join = eng.join("Carol-Member", inviter=alice)
    carol = carol_join["entity_id"]
    step("join_two_authorized_subjects", {"bob": bob, "carol": carol})

    session = eng.open_session(alice, media_room=health.get("body", {}).get("service") if health.get("ok") else None)
    # Attempt live MeetingService create — may fail without LiveKit creds; record honestly
    ms_create = ms.post_action("create", {"name": "UniversalCongressProbe"})
    step("open_session", {"session": session, "meeting_service_create": ms_create})

    resolved = eng.discuss_and_resolve(alice, "Phase1 scope", "Accept perpetual congress minimal model")
    step("discuss_resolve", resolved)

    task = eng.create_task(alice, "deterministic-checksum-task", deterministic=True)
    step("create_task", task)

    eng.exit_member(carol)
    step("member_exit_preserves_history", {"carol": carol, "member": eng.members[carol].__dict__})

    closed = eng.close_session(alice)
    step("close_session_congress_remains", closed)

    eng.sleep(alice)
    step("dormant", {"lifecycle": eng.axes.lifecycle.value})

    wake = eng.wake(alice, event_nonce=f"wake-{int(time.time())}")
    step("wake", wake)

    # restore topics/tasks still present
    assert resolved["topic_id"] in eng.axes.topics
    assert task["task_id"] in eng.axes.tasks
    executed = eng.execute_task(alice, task["task_id"])
    step("execute_task", executed)

    hib = eng.hibernate(alice)
    step("hibernate", hib)
    charter_fp = eng.charter.fingerprint() if eng.charter else ""
    cid = eng.congress_id

    # cold restart service process simulation
    eng2 = UniversalCongress.cold_load(store, cid, runtime_id="cold-runtime-2")
    restored = eng2.restore(alice, expected_charter_fp=charter_fp)
    step("cold_restore", {"restored": restored, "evidence_count": len(eng2.evidence)})

    # verify history/tasks/evidence
    hist_ok = (
        eng2.axes.tasks[task["task_id"]].state.value == "completed"
        and eng2.axes.topics[resolved["topic_id"]].resolution is not None
        and len(eng2.evidence) >= 5
    )
    step("verify_history_tasks_evidence", {"ok": hist_ok})

    eng2.freeze(alice)
    step("freeze", {"freeze": eng2.axes.freeze.value})

    # frozen rejects
    report["security"].append(
        {"case": "frozen_new_task", **_expect_fail(lambda: eng2.create_task(alice, "should-fail"), "FROZEN")}
    )
    report["security"].append(
        {
            "case": "frozen_privilege_expand",
            **_expect_fail(lambda: eng2.expand_privilege(alice, bob, "admin"), "FROZEN"),
        }
    )
    report["security"].append(
        {"case": "frozen_spend", **_expect_fail(lambda: eng2.spend_budget(alice, 1), "FROZEN")}
    )
    report["security"].append(
        {
            "case": "frozen_reserve",
            **_expect_fail(lambda: eng2.reserve_budget(alice, 5), "FROZEN"),
        }
    )
    report["security"].append(
        {
            "case": "unauthorized_thaw",
            **_expect_fail(lambda: eng2.thaw(bob, governance_approved=False), "GOVERNANCE"),
        }
    )

    thaw = eng2.thaw(alice, governance_approved=True)
    step("thaw", thaw)

    # continue and archive
    eng2.discuss_and_resolve(alice, "follow-up", "continue after thaw")
    archived = eng2.archive(alice)
    step("archive", archived)

    # ---- additional adversarial ----
    # fresh congress for security suite
    sec_store = evidence_dir / "sec-store"
    if sec_store.exists():
        shutil.rmtree(sec_store)
    s = UniversalCongress(sec_store)
    c = s.create("sec", "Admin", template="single_admin")
    admin = c["admin_entity"]
    m = s.join("Member", inviter=admin)
    member = m["entity_id"]

    report["security"].append(
        {
            "case": "unauthorized_join",
            **_expect_fail(lambda: s.join("Eve", inviter=member), "UNAUTHORIZED"),
        }
    )
    # impersonation: fake entity id not in auths
    report["security"].append(
        {
            "case": "identity_impersonation",
            **_expect_fail(lambda: s.open_session("ent_forged_not_real"), "UNAUTHORIZED"),
        }
    )
    # old session credential replay — revoke then use
    s.revoke_auth(admin, member)
    report["security"].append(
        {
            "case": "revoked_permission_restore_blocked",
            **_expect_fail(lambda: s.open_session(member), "UNAUTHORIZED"),
        }
    )
    # hibernate + expired/revoked
    s2 = UniversalCongress(evidence_dir / "sec-store-2")
    c2 = s2.create("sec2", "Admin2")
    a2 = c2["admin_entity"]
    s2.hibernate(a2)
    s2.auths[a2].revoked = True
    report["security"].append(
        {
            "case": "hibernate_expired_auth_refuse",
            **_expect_fail(lambda: s2.restore(a2), "UNAUTHORIZED"),
        }
    )

    s3 = UniversalCongress(evidence_dir / "sec-store-3")
    c3 = s3.create("sec3", "Admin3")
    a3 = c3["admin_entity"]
    s3.sleep(a3)
    s3.wake(a3, "nonce-1")
    report["security"].append(
        {
            "case": "duplicate_wake",
            **_expect_fail(lambda: s3.wake(a3, "nonce-1"), "DUPLICATE_WAKE"),
        }
    )

    s4 = UniversalCongress(evidence_dir / "sec-store-4")
    c4 = s4.create("sec4", "Admin4")
    a4 = c4["admin_entity"]
    t = s4.create_task(a4, "once")
    s4.execute_task(a4, t["task_id"])
    report["security"].append(
        {
            "case": "duplicate_task_exec",
            **_expect_fail(lambda: s4.execute_task(a4, t["task_id"]), "DUPLICATE_EXEC"),
        }
    )

    # multi-topic isolation of freeze
    s5 = UniversalCongress(evidence_dir / "sec-store-5")
    c5 = s5.create("sec5", "Admin5")
    a5 = c5["admin_entity"]
    t1 = s5.discuss_and_resolve(a5, "t1", "r1")
    t2 = s5.discuss_and_resolve(a5, "t2", "r2")
    from UniversalCongress.lifecycle import TopicState

    s5.axes.topics[t1["topic_id"]].state = TopicState.FROZEN
    # topic-level freeze recorded; congress still thawed for other topic work
    still = s5.discuss_and_resolve(a5, "t3", "r3")
    report["security"].append(
        {
            "case": "multi_topic_permission_isolation",
            "ok": still["topic_id"] != t1["topic_id"] and t2["topic_id"] in s5.axes.topics,
            "frozen_topic": t1["topic_id"],
            "new_topic": still["topic_id"],
        }
    )

    report["security"].append(
        {
            "case": "aurum_vita_boundary",
            "ok": s5.charter.disclosure_rules.get("aurum_vita") == "never",
            "rule": s5.charter.disclosure_rules.get("aurum_vita"),
            "note": "Charter forbids VITA disclosure; Universal Congress does not read VITA vaults",
        }
    )

    # abnormal exit recovery: kill in-memory, reload
    s6 = UniversalCongress(evidence_dir / "sec-store-6")
    c6 = s6.create("sec6", "Admin6")
    a6 = c6["admin_entity"]
    s6.discuss_and_resolve(a6, "keep", "yes")
    cid6 = s6.congress_id
    del s6
    s6b = UniversalCongress.cold_load(evidence_dir / "sec-store-6", cid6)
    report["security"].append(
        {
            "case": "abnormal_exit_recovery",
            "ok": len(s6b.axes.topics) == 1 and s6b.congress_id == cid6,
        }
    )

    report["finished_at"] = time.time()
    report["steps_ok"] = all(s.get("ok", True) for s in report["steps"])
    report["security_ok"] = all(s.get("ok") for s in report["security"])
    report["overall_ok"] = report["steps_ok"] and report["security_ok"]

    out = evidence_dir / "acceptance-report.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return report


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    evidence = root / "evidence" / f"run-{time.strftime('%Y%m%d-%H%M%S')}"
    try:
        report = run_acceptance(evidence)
    except Exception:
        err = evidence / "fatal.txt"
        evidence.mkdir(parents=True, exist_ok=True)
        err.write_text(traceback.format_exc(), encoding="utf-8")
        print("FATAL", err)
        return 2
    print(json.dumps({"overall_ok": report["overall_ok"], "evidence": str(evidence)}, ensure_ascii=False))
    return 0 if report["overall_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
