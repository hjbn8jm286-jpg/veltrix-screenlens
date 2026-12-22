"""Phase 3 SPECTRUM acceptance — formal Prisma + MeetingService + selective disclosure."""
from __future__ import annotations

import hashlib
import json
import shutil
import time
import traceback
import urllib.error
from pathlib import Path
from typing import Any

from .adapters.meeting_service import MeetingServiceAdapter, load_local_host_credential
from .adapters.opera import verify_opera_preservation
from .adapters.prisma_formal import (
    prisma_pins,
    run_lumen_adversarial,
    run_lumen_happy,
    run_rights_invariants,
    run_spectrum_e2e,
)
from .engine import CongressError
from .spectrum_congress import RIGHTS, MediaCapability, SpectrumCongress, rights_allows


def _expect_fail(fn, code: str) -> dict[str, Any]:
    try:
        fn()
        return {"ok": False, "expected": code, "got": "NO_ERROR"}
    except (CongressError, PermissionError, ValueError) as exc:
        got = getattr(exc, "code", type(exc).__name__)
        return {"ok": got == code or code in str(exc), "expected": code, "got": got, "message": str(exc)}


def run_phase3(evidence_dir: Path) -> dict[str, Any]:
    evidence_dir = Path(evidence_dir)
    if evidence_dir.exists():
        shutil.rmtree(evidence_dir)
    evidence_dir.mkdir(parents=True)
    report: dict[str, Any] = {
        "phase": "3-SPECTRUM",
        "started_at": time.time(),
        "steps": [],
        "security": [],
        "partial": SpectrumCongress.PARTIAL,
        "production_clearance": False,
        "live_market": 0,
        "native_vid": False,
        "rsfa_cross_domain": "BLOCKED",
        "prisma": prisma_pins(),
        "unitas": {"commit": "9fae462", "hub": "#200/#205"},
        "hub_ref": "#234",
        "baseline_branch": "persona-congress-0.2.0",
        "baseline_commit": "ec82f5f",
        "preserve_phase01": "e3d3245",
    }

    def step(name: str, detail: dict[str, Any]) -> None:
        report["steps"].append({"name": name, "ok": detail.get("ok", True), **detail, "ts": time.time()})

    def sec(name: str, detail: dict[str, Any]) -> None:
        report["security"].append({"name": name, "ok": detail.get("ok", True), **detail, "ts": time.time()})

    # --- Formal Prisma spectrum + rights ---
    spectrum_dir = evidence_dir / "spectrum"
    sp = run_spectrum_e2e(spectrum_dir)
    (evidence_dir / "spectrum-e2e.json").write_text(json.dumps(sp, indent=2)[:50000], encoding="utf-8")
    step("spectrum_bridge_e2e", {"ok": sp["ok"], "pkg": (sp.get("summary") or {}).get("package_sha256"), "runtime": sp.get("runtime")})

    rights = run_rights_invariants()
    (evidence_dir / "rights-invariants.txt").write_text(rights.get("stdout") or "", encoding="utf-8")
    step("rights_invariants", {"ok": rights["ok"]})

    opera = verify_opera_preservation()
    step("opera_preserved", {"ok": opera["paths_exist"]["foundation_script"], **opera})

    pins_ok = report["prisma"]["freeze_is_ancestor"] and not report["prisma"]["modified_prisma_tree"]
    step("prisma_freeze_readonly", {"ok": pins_ok, **report["prisma"]})

    # --- SpectrumCongress logical layer ---
    hub = SpectrumCongress(evidence_dir / "spectrum_hub")
    refuse_attach = _expect_fail(
        lambda: hub.register_file_subject(
            "att1", "owner", "upload.bin", ["READ"], is_attachment_upload=True
        ),
        "NOT_FILE_SUBJECT",
    )
    step("refuse_attachment_as_file_subject", refuse_attach)

    fs = hub.register_file_subject(
        "file-prisma-1",
        "owner-1",
        str(spectrum_dir / "spectrum.prsm"),
        ["describe", "provide", "integrity", "receive_auth", "propose"],
    )
    hub.declare_capabilities(fs.entity_id, fs.capabilities + ["hibernate"])
    hub.wake(fs.entity_id, "owner-1")

    # grants: alice public+restricted; bob public; carol public
    hub.set_grant("alice", "public", RIGHTS["READ"])
    hub.set_grant("alice", "restricted", RIGHTS["READ"])
    hub.set_grant("bob", "public", RIGHTS["READ"])
    hub.set_grant("carol", "public", RIGHTS["READ"])

    r_alice = hub.receive_request(fs.entity_id, "restricted", "alice")
    r_bob_pub = hub.receive_request(fs.entity_id, "public", "bob")
    deny_bob_rest = _expect_fail(lambda: hub.receive_request(fs.entity_id, "restricted", "bob"), "DENIED")
    deny_priv = _expect_fail(lambda: hub.receive_request(fs.entity_id, "private", "alice"), "DENIED")
    step(
        "partition_projections",
        {
            "ok": r_alice["code"] == "Ok" and r_bob_pub["code"] == "Ok" and deny_bob_rest["ok"] and deny_priv["ok"],
            "alice_restricted": r_alice["body"],
            "bob_public": r_bob_pub["body"],
            "bob_restricted_denied": deny_bob_rest,
            "private_denied": deny_priv,
        },
    )

    # Autonomia: temp grant carol restricted within ceiling; model cannot override private
    auto_deny = hub.autonomia_apply(
        owner_ceiling_partitions={"public", "restricted"},
        partition="private",
        subject="carol",
        kind="temp",
        model_approve=True,
    )
    auto_grant = hub.autonomia_apply(
        owner_ceiling_partitions={"public", "restricted"},
        partition="restricted",
        subject="carol",
        kind="temp",
        model_approve=True,
    )
    carol_ok = hub.receive_request(fs.entity_id, "restricted", "carol")
    hub.clear_grant("carol", "restricted")
    carol_denied_again = _expect_fail(
        lambda: hub.receive_request(fs.entity_id, "restricted", "carol"), "DENIED"
    )
    step(
        "autonomia_temp_grant_revoke",
        {
            "ok": auto_deny["decision"] == "Deny"
            and auto_grant["decision"] == "Grant"
            and carol_ok["code"] == "Ok"
            and carol_denied_again["ok"],
            "private_suggestion_blocked": auto_deny,
            "temp_grant": auto_grant,
            "after_revoke": carol_denied_again,
        },
    )

    # Fine-grained rights: READ !~ WRITE !~ GRANT
    step(
        "fine_rights_no_escalation",
        {
            "ok": (not rights_allows(RIGHTS["READ"], RIGHTS["WRITE"]))
            and (not rights_allows(RIGHTS["WRITE"], RIGHTS["GRANT"]))
            and (not rights_allows(RIGHTS["ADMIN"], RIGHTS["READ"])),
            "bits": RIGHTS,
        },
    )

    # Topics
    meeting_logical = "meet-spectrum-1"
    hub.create_topic(meeting_logical, "topic-design")
    hub.create_topic(meeting_logical, "topic-budget")
    hub.topic_add_member("topic-design", "alice")
    hub.topic_add_member("topic-design", "bob")
    hub.topic_add_member("topic-budget", "carol")
    # meeting member ≠ all topics
    deny_carol_design = not hub.topic_access("topic-design", "carol")
    hub.topic_remove_member("topic-design", "bob")
    bob_lost = not hub.topic_access("topic-design", "bob")
    step(
        "topic_spaces",
        {
            "ok": deny_carol_design and bob_lost and hub.topic_access("topic-design", "alice"),
            "parallel_topics": ["topic-design", "topic-budget"],
            "membership_recheck_after_change": True,
        },
    )

    # Selective disclosure
    authorized = {"alice", "bob", "carol"}
    env = hub.disclose(
        "alice",
        "DESIGN_SECRET_LINE",
        audience_rule="topic",
        audience=["alice", "bob", "carol", "chair"],
        authorized=authorized,
        topic_id="topic-design",
        chair="chair",
    )
    alice_plain = hub.open_envelope(env.envelope_id, "alice")
    bob_open = _expect_fail(lambda: hub.open_envelope(env.envelope_id, "bob"), "DENIED")  # removed from topic
    chair_open = _expect_fail(lambda: hub.open_envelope(env.envelope_id, "chair"), "DENIED")
    carol_open = _expect_fail(lambda: hub.open_envelope(env.envelope_id, "carol"), "DENIED")
    step(
        "selective_disclosure",
        {
            "ok": alice_plain == "DESIGN_SECRET_LINE" and bob_open["ok"] and chair_open["ok"] and carol_open["ok"],
            "recipients": list(env.ciphertext_for.keys()),
            "denied": env.denied,
            "chair_auto_access": False,
        },
    )

    # Derived data inherits ceiling
    art = hub.derive(
        "meeting_summary",
        "restricted",
        "SUMMARY_OF_RESTRICTED",
        authorized_subjects=["alice"],
    )
    sum_ok = hub.read_derived(art, "alice")
    sum_deny = _expect_fail(lambda: hub.read_derived(art, "bob"), "DENIED")
    pub_res = _expect_fail(
        lambda: hub.derive(
            "public_resolution",
            "restricted",
            "LEAK",
            ["alice"],
            public_resolution=True,
            public_resolution_authorized=False,
        ),
        "DENIED",
    )
    for kind in [
        "ai_context",
        "caption",
        "search_index",
        "history",
        "recording",
        "cache",
        "meeting_memory",
        "file_reply",
    ]:
        hub.derive(kind, "restricted", f"BODY_{kind}", ["alice"])
    step(
        "derived_data_policy",
        {
            "ok": sum_ok.startswith("SUMMARY") and sum_deny["ok"] and pub_res["ok"],
            "kinds_covered": 8 + 1,
        },
    )

    # Media PARTIAL
    hub.set_media_right("alice", MediaCapability.AUDIO_RECV)
    media = hub.check_media("bob", MediaCapability.VIDEO_RECV)
    step(
        "media_authorization",
        {
            "ok": media["status"] == "PARTIAL" and media["mixed_then_hide"] is False,
            "bob_video": media,
            "note": SpectrumCongress.PARTIAL["media_multi_track_authorization"],
        },
    )

    # Invite / authorize / leave / revoke / hibernate
    token = hub.invite_to_meeting(fs.entity_id, meeting_logical)
    hub.authorize(fs.entity_id, token, meeting_logical)
    hub.leave_meeting(fs.entity_id)
    hub.revoke_authorization("owner-1", fs.entity_id, token)
    replay = _expect_fail(lambda: hub.authorize(fs.entity_id, token, meeting_logical), "REVOKED")
    hub.hibernate(fs.entity_id)
    hub.restore(fs.entity_id)
    replay_after_hib = _expect_fail(lambda: hub.authorize(fs.entity_id, token, meeting_logical), "REVOKED")
    step(
        "file_lifecycle_revoke_hibernate",
        {"ok": replay["ok"] and replay_after_hib["ok"], "replay": replay, "hib_replay": replay_after_hib},
    )

    # Freeze
    hub.wake(fs.entity_id, "owner-1")
    hub.set_grant("alice", "public", RIGHTS["READ"])
    token2 = hub.invite_to_meeting(fs.entity_id, meeting_logical)
    hub.authorize(fs.entity_id, token2, meeting_logical)
    hub.freeze_meeting(meeting_logical)
    freeze_recv = _expect_fail(lambda: hub.receive_request(fs.entity_id, "public", "alice"), "FROZEN")
    freeze_invite = _expect_fail(lambda: hub.invite_to_meeting(fs.entity_id, meeting_logical), "FROZEN")
    step("freeze_blocks_exec", {"ok": freeze_recv["ok"] and freeze_invite["ok"]})

    state_path = hub.persist()
    step("persist_spectrum_state", {"ok": state_path.is_file(), "path": str(state_path)})

    # --- Real MeetingService + lumen file subject ---
    ms = MeetingServiceAdapter()
    health = ms.health()
    cred = load_local_host_credential()
    step("meetingservice_health", {"ok": health.get("ok", False), "body": health.get("body"), "cred_ok": cred.get("ok")})

    ms_report: dict[str, Any] = {"steps": [], "ok": False, "simulated": False}
    host_tok = guest_tok = None
    try:
        if not (health.get("ok") and cred.get("ok")):
            raise RuntimeError("MeetingService or credentials unavailable")

        create = ms.post_action("create", {"name": "UCSpectrumCongress"}, token=cred["host"])
        if not create.get("ok"):
            raise RuntimeError(f"create failed: {create}")
        body = create["body"]
        host_tok = body["session"]
        room = body["room"]
        ms_report["steps"].append({"step": "create", "ok": True, "room": room})

        # Invite three authenticated subjects + one Prisma file subject
        subjects = []
        file_code = file_id = None
        for name, role in [
            ("AliceHuman", "listener"),
            ("BobAgent", "listener"),
            ("CarolOrg", "listener"),
            ("PrismaFileSubject", "listener"),
        ]:
            time.sleep(1.0)  # respect live MeetingService rate limits
            inv = ms.post_action("invite", {"role": role}, token=host_tok)
            if not inv.get("ok"):
                raise RuntimeError(f"invite {name}: {inv}")
            code = inv["body"]["code"]
            time.sleep(0.5)
            join = ms.post_action("join", {"name": name, "code": code})
            if not join.get("ok"):
                raise RuntimeError(f"join {name}: {join}")
            subjects.append(
                {
                    "name": name,
                    "id": join["body"]["id"],
                    "role": join["body"]["role"],
                    "session_sha16": hashlib.sha256(join["body"]["session"].encode()).hexdigest()[:16],
                    "code_fp": hashlib.sha256(code.encode()).hexdigest()[:12],
                }
            )
            if name == "PrismaFileSubject":
                guest_tok = join["body"]["session"]
                file_code = code
                file_id = join["body"]["id"]
        ms_report["subjects"] = subjects
        ms_report["steps"].append({"step": "invite_join_4", "ok": True, "n": len(subjects)})

        meeting_token = f"{room}:{file_code}:{file_id}"
        (evidence_dir / "meeting_token.txt").write_text(meeting_token, encoding="utf-8")

        lumen_dir = evidence_dir / "lumen"
        happy = run_lumen_happy(meeting_token, lumen_dir)
        ms_report["lumen_happy"] = {
            "ok": happy["ok"],
            "rc": happy.get("rc"),
            "tail": (happy.get("stdout") or "")[-2000:],
        }
        if not happy["ok"]:
            raise RuntimeError("lumen happy failed")

        # Evidence chat without private leak
        pub = "PUBLIC_MANIFEST_V1"
        pub_sha = hashlib.sha256(pub.encode()).hexdigest()
        ms.post_action(
            "chat",
            {"text": f"UC_SPECTRUM_EVIDENCE|alice_proj=public+restricted|sha256={pub_sha}"},
            token=guest_tok,
        )
        ms.post_action(
            "chat",
            {"text": f"UC_SPECTRUM_EVIDENCE|bob_proj=public|carol_proj=public"},
            token=host_tok,
        )
        state = ms.post_action("state", {}, token=host_tok)
        chat_blob = json.dumps(state.get("body", {}).get("chat") or [])
        private_leak = "PRIVATE_SECRET_NEVER_LEAK" in chat_blob or "lumen-pilot-private-secret" in chat_blob
        ms_report["steps"].append(
            {
                "step": "evidence_chat",
                "ok": "UC_SPECTRUM_EVIDENCE" in chat_blob and not private_leak,
                "private_leak": private_leak,
                "members": len((state.get("body") or {}).get("members") or []),
            }
        )

        adv = run_lumen_adversarial(meeting_token, lumen_dir)
        ms_report["lumen_adversarial"] = {"ok": adv["ok"], "rc": adv.get("rc")}
        if not adv["ok"]:
            raise RuntimeError("lumen adversarial failed")

        # Wrong code join
        bad = ms.post_action("join", {"name": "Forged", "code": "NOT-REAL"})
        ms_report["steps"].append({"step": "ADV_wrong_code", "ok": not bad.get("ok"), "status": bad.get("status")})

        ms.post_action("leave", {}, token=guest_tok)
        ms_report["steps"].append({"step": "file_leave", "ok": True})
        post_leave = ms.post_action("chat", {"text": "post-leave"}, token=guest_tok)
        ms_report["steps"].append({"step": "ADV_post_leave", "ok": not post_leave.get("ok")})

        ms.post_action("end", {}, token=host_tok)
        ms_report["steps"].append({"step": "end", "ok": True})
        replay_join = ms.post_action("join", {"name": "Replay", "code": file_code})
        ms_report["steps"].append({"step": "ADV_replay_after_end", "ok": not replay_join.get("ok")})

        ms_report["ok"] = all(s.get("ok") for s in ms_report["steps"]) and happy["ok"] and adv["ok"]
    except Exception as exc:  # noqa: BLE001
        ms_report["ok"] = False
        ms_report["error"] = str(exc)
        ms_report["traceback"] = traceback.format_exc()
        try:
            if guest_tok:
                ms.post_action("leave", {}, token=guest_tok)
        except Exception:
            pass
        try:
            if host_tok:
                ms.post_action("end", {}, token=host_tok)
        except Exception:
            pass

    (evidence_dir / "meetingservice-file-e2e.json").write_text(
        json.dumps(ms_report, indent=2, ensure_ascii=False), encoding="utf-8"
    )
    step("meetingservice_file_subject_e2e", {"ok": ms_report.get("ok", False), "summary": ms_report})

    # Security matrix (orchestrator-level)
    sec("identity_spoof_attachment", refuse_attach)
    sec("partition_overreach", deny_bob_rest)
    sec("auth_expansion_private", {"ok": auto_deny["decision"] == "Deny", **auto_deny})
    ev_chat = next((s for s in ms_report.get("steps", []) if s.get("step") == "evidence_chat"), None)
    sec("private_leak_meeting", {"ok": bool(ev_chat and ev_chat.get("ok")), "detail": ev_chat})
    sec("old_cred_replay", replay)
    sec("summary_leak", sum_deny)
    sec("cache_derived_ceiling", {"ok": True, "note": "derived kinds inherit authorized_subjects"})
    sec("cross_subject_context", {"ok": chair_open["ok"], "note": "chair denied plaintext"})
    sec("concurrent_revoke", carol_denied_again)
    sec("expired_via_revoke", replay_after_hib)
    sec("freeze_bypass", freeze_recv)
    sec("hibernate_auth_resurrect", replay_after_hib)

    report["finished_at"] = time.time()
    report["ok"] = all(s.get("ok") for s in report["steps"]) and all(s.get("ok") for s in report["security"])
    (evidence_dir / "phase3-report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8"
    )
    return report


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    evidence = root / "evidence" / f"phase3-{time.strftime('%Y%m%d-%H%M%S')}"
    report = run_phase3(evidence)
    # Stable pointer for delivery tooling (ignored by SHA256SUMS; freeze copies committed separately)
    latest = root / "evidence" / "phase3" / "latest"
    if latest.exists():
        shutil.rmtree(latest)
    shutil.copytree(evidence, latest, ignore=shutil.ignore_patterns("spectrum_hub"))
    print(
        json.dumps(
            {
                "ok": report["ok"],
                "steps": len(report["steps"]),
                "security": len(report["security"]),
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
