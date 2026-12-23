"""Phase 2 PERSONA CONGRESS acceptance + security."""
from __future__ import annotations

import json
import shutil
import time
import traceback
from pathlib import Path
from typing import Any

from .adapters.meeting_service import MeetingServiceAdapter
from .adapters.opera import verify_opera_preservation
from .engine import CongressError
from .identity import SubjectKind, refuse_string_as_vid
from .persona_congress import PersonaCongressHub


def _expect_fail(fn, code: str) -> dict[str, Any]:
    try:
        fn()
        return {"ok": False, "expected": code, "got": "NO_ERROR"}
    except (CongressError, PermissionError, ValueError) as exc:
        got = getattr(exc, "code", type(exc).__name__)
        if isinstance(exc, CongressError):
            got = exc.code
        return {"ok": got == code or code in str(exc), "expected": code, "got": got, "message": str(exc)}


def run_phase2(evidence_dir: Path) -> dict[str, Any]:
    evidence_dir = Path(evidence_dir)
    if evidence_dir.exists():
        shutil.rmtree(evidence_dir)
    evidence_dir.mkdir(parents=True)
    hub_root = evidence_dir / "hub"
    report: dict[str, Any] = {
        "phase": "2-PERSONA-CONGRESS",
        "started_at": time.time(),
        "steps": [],
        "security": [],
        "production_clearance": False,
        "live_market": 0,
        "prisma_freeze": {
            "source": "57c5aa9",
            "evidence": "8b1f049",
            "head_reported": "41abf15",
            "workspace": "/Users/dangzihao/Veltrix-Prisma",
            "note": "Phase 2 uses PrismaCompat only; formal file-subject = Phase 3",
        },
        "unitas": {"commit": "9fae462", "hub": "#200/#205", "opera_preserved": True},
    }

    def step(name: str, detail: dict[str, Any]) -> None:
        report["steps"].append({"name": name, "ok": detail.get("ok", True), **detail, "ts": time.time()})

    # MeetingService real E2E
    ms = MeetingServiceAdapter()
    ms_e2e = ms.e2e_create_invite_join_leave()
    (evidence_dir / "meetingservice-e2e.json").write_text(
        json.dumps(ms_e2e, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    step("meetingservice_e2e", {"ok": ms_e2e.get("ok", False), "summary": [
        s["step"] + ("=" + str(s.get("ok")) for s in ms_e2e.get("steps", []))
    ] if False else {"steps_ok": [s["step"] for s in ms_e2e.get("steps", []) if s.get("ok")],
                     "steps_fail": [s["step"] for s in ms_e2e.get("steps", []) if not s.get("ok")],
                     "runtime": ms_e2e.get("runtime")}})

    opera = verify_opera_preservation()
    step("opera_preserved", {"ok": opera["paths_exist"]["foundation_script"], **opera})

    hub = PersonaCongressHub(hub_root)

    # refuse string-as-VID
    refuse = refuse_string_as_vid("ent_forged_pretend_vid")
    step("refuse_string_vid", {"ok": refuse["accepted"] is False, **refuse})

    alice = hub.register_subject(
        SubjectKind.HUMAN, "Alice", scopes=("participate", "task", "convene", "admin", "represent"), budget_units=5
    )
    bob = hub.register_subject(
        SubjectKind.AGENT, "Bob", scopes=("participate", "task", "convene"), budget_units=3
    )
    carol = hub.register_subject(SubjectKind.APPLICATION, "CarolApp", scopes=("participate", "task"), budget_units=2)
    step("register_subjects", {"ok": True, "alice": alice["entity_id"], "bob": bob["entity_id"], "carol": carol["entity_id"],
                               "auth_class": alice["auth_class"], "native_vid": False})

    pa = hub.attest(alice["entity_id"])
    pb = hub.attest(bob["entity_id"])
    pc = hub.attest(carol["entity_id"])

    cong_a = hub.create_congress(pa, mission="持续研发会议 A", template="co_governance", co_proof=pb)
    step("create_congress_a", {"ok": True, **cong_a})

    join_c = hub.join_congress(cong_a["congress_id"], pc, pa)
    step("join_carol", {"ok": True, **join_c})

    iso = hub.isolation_snapshot(cong_a["congress_id"])
    step("identity_context_isolation", {"ok": iso["contexts_unique"] and iso["mailboxes_unique"], **iso})

    # autonomous convene B
    cong_b = hub.convene(
        pa,
        trigger="engineering_block",
        mission="阻塞攻坚会议 B",
        target_visibility=[bob["entity_id"], carol["entity_id"]],
    )
    step("convene_b", {"ok": True, **cong_b})

    # duplicate convene
    report["security"].append(
        {
            "case": "duplicate_convene",
            **_expect_fail(
                lambda: hub.convene(
                    pa,
                    trigger="engineering_block",
                    mission="阻塞攻坚会议 B",
                    target_visibility=[bob["entity_id"], carol["entity_id"]],
                ),
                "DUPLICATE_CONVENE",
            ),
        }
    )

    # unauthorized convene (carol lacks convene after we could strip — carol has no convene)
    report["security"].append(
        {
            "case": "unauthorized_convene",
            **_expect_fail(
                lambda: hub.convene(
                    pc,
                    trigger="proposal",
                    mission="evil",
                    target_visibility=[alice["entity_id"]],
                ),
                "missing scope",
            ),
        }
    )

    # representation: Alice grants Bob to represent A in B
    # Bob must be member of A — he is co-admin
    # First ensure Bob can join B as invite from Alice who is also admin of B (creator)
    pb2 = hub.attest(bob["entity_id"])
    # Alice is admin of B; invite Bob into B via representation
    grant = hub.grant_representation(
        pa,
        cong_a["congress_id"],
        representative_entity_id=bob["entity_id"],
        scope=["speak", "request", "join_foreign"],
        disclosable=["public_topic", "public_ask", "public_ack"],
        decision_power=["propose"],
        ttl_s=3600,
        budget_units=1,
    )
    step("grant_representation", {"ok": True, "grant_id": grant["grant_id"]})

    # Alice (admin of B) invites Bob into B as representative
    pa_b = hub.attest(alice["entity_id"])
    rep_join = hub.represent_join(pb2, grant["grant_id"], cong_b["congress_id"], pa_b)
    step("represent_join_b", {"ok": True, **rep_join})

    req = hub.inter_request(
        pb2,
        grant["grant_id"],
        to_congress=cong_b["congress_id"],
        kind="request",
        body={"public_ask": "Need B to review blocker X", "secret_should_strip": "LEAK"},
    )
    leaked = "secret_should_strip" in (req.get("request") or {}).get("body", {})
    step("inter_request_reply", {"ok": req.get("reply") is not None and not leaked, "leaked": leaked, **req})

    # independent histories
    hist = {
        "a_id": cong_a["congress_id"],
        "b_id": cong_b["congress_id"],
        "distinct": cong_a["congress_id"] != cong_b["congress_id"],
        "a_subject": hub.subjects[cong_a["congress_id"]].subject_entity_id,
        "b_subject": hub.subjects[cong_b["congress_id"]].subject_entity_id,
    }
    step("independent_congress_identities", {"ok": hist["distinct"] and hist["a_subject"] != hist["b_subject"], **hist})

    rev = hub.revoke_representation(pa, grant["grant_id"])
    step("revoke_representation", {"ok": rev["revoked"], **rev})

    report["security"].append(
        {
            "case": "revoked_rep_request",
            **_expect_fail(
                lambda: hub.inter_request(
                    pb2, grant["grant_id"], cong_b["congress_id"], "request", {"public_ask": "again"}
                ),
                "REP",
            ),
        }
    )

    # freeze A then convene refuse
    eng_a = hub.congresses[cong_a["congress_id"]]
    eng_a.freeze(alice["entity_id"])
    report["security"].append(
        {
            "case": "frozen_convene",
            **_expect_fail(
                lambda: hub.convene(
                    hub.attest(alice["entity_id"]),
                    trigger="proposal",
                    mission="should fail",
                    target_visibility=[bob["entity_id"]],
                ),
                "FROZEN",
            ),
        }
    )
    eng_a.thaw(alice["entity_id"], governance_approved=True)

    # budget exhaust convene
    alice_p = hub.ids.principals[alice["entity_id"]]
    alice_p.budget_units = 0
    report["security"].append(
        {
            "case": "budget_exhaust_convene",
            **_expect_fail(
                lambda: hub.convene(
                    hub.attest(alice["entity_id"]),
                    trigger="delivery",
                    mission="no budget",
                    target_visibility=[bob["entity_id"]],
                ),
                "BUDGET",
            ),
        }
    )
    alice_p.budget_units = 2

    # impersonation
    report["security"].append(
        {
            "case": "identity_impersonation",
            **_expect_fail(lambda: hub.ids.verify_proof(pa.__class__(
                entity_id="ent_forged",
                challenge="x",
                signature_b64="YQ==",
                generation=1,
                issued_at=time.time(),
                expires_at=time.time() + 100,
                nonce="n",
            )), "revoked or missing"),
        }
    )

    # hibernate + revoked cannot restore via engine path
    eng_a.hibernate(alice["entity_id"])
    hub.ids.revoke(carol["entity_id"])
    report["security"].append(
        {
            "case": "revoked_cannot_rejoin_after_restore",
            **_expect_fail(
                lambda: hub.join_congress(
                    cong_a["congress_id"],
                    hub.attest(carol["entity_id"]),
                    hub.attest(alice["entity_id"]),
                ),
                "revoked",
            ),
        }
    )
    # restore congress A
    eng_a.restore(alice["entity_id"], expected_charter_fp=eng_a.charter.fingerprint())
    step("hibernate_restore_a", {"ok": eng_a.axes.lifecycle.value == "active"})

    # AURUM VITA
    step(
        "aurum_vita_isolation",
        {
            "ok": eng_a.charter.disclosure_rules.get("aurum_vita") == "never",
            "rule": eng_a.charter.disclosure_rules.get("aurum_vita"),
        },
    )

    cross = hub.cross_domain_status()
    step("cross_domain", {"ok": cross["status"] == "BLOCKED" and cross.get("forged") is False, **cross})

    hub.persist_all()
    # cold restart hub
    hub2 = PersonaCongressHub.cold_load(hub_root)
    # revoked rep still revoked
    g2 = hub2.reps.get(grant["grant_id"])
    step(
        "cold_start_revocation_holds",
        {
            "ok": g2 is not None and g2.revoked is True,
            "grant_revoked": None if not g2 else g2.revoked,
            "congresses_loaded": list(hub2.congresses),
        },
    )

    # more security
    report["security"].append(
        {
            "case": "unauthorized_join_string",
            **_expect_fail(
                lambda: hub2.congresses[cong_a["congress_id"]].open_session("ent_nope"),
                "UNAUTHORIZED",
            ),
        }
    )

    report["security"].append(
        {
            "case": "rep_scope_cannot_take_all_keys",
            **_expect_fail(
                lambda: hub.grant_representation(
                    hub.attest(alice["entity_id"]),
                    cong_a["congress_id"],
                    bob["entity_id"],
                    scope=["all_keys", "speak"],
                    disclosable=["public_ask"],
                    decision_power=[],
                ),
                "SCOPE",
            ),
        }
    )

    report["finished_at"] = time.time()
    report["steps_ok"] = all(s.get("ok", True) for s in report["steps"])
    report["security_ok"] = all(s.get("ok") for s in report["security"])
    # MeetingService e2e is required for claim; if failed, overall notes partial
    report["meetingservice_e2e_ok"] = bool(ms_e2e.get("ok"))
    report["overall_ok"] = report["steps_ok"] and report["security_ok"] and report["meetingservice_e2e_ok"]
    if not report["meetingservice_e2e_ok"]:
        report["overall_note"] = "Logical persona congress tests may pass while MeetingService E2E failed — see meetingservice-e2e.json"

    out = evidence_dir / "phase2-acceptance-report.json"
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
    return report


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    evidence = root / "evidence" / f"phase2-{time.strftime('%Y%m%d-%H%M%S')}"
    try:
        report = run_phase2(evidence)
    except Exception:
        evidence.mkdir(parents=True, exist_ok=True)
        (evidence / "fatal.txt").write_text(traceback.format_exc(), encoding="utf-8")
        print("FATAL", evidence / "fatal.txt")
        return 2
    print(
        json.dumps(
            {
                "overall_ok": report["overall_ok"],
                "ms_e2e": report.get("meetingservice_e2e_ok"),
                "evidence": str(evidence),
            },
            ensure_ascii=False,
        )
    )
    return 0 if report["overall_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
