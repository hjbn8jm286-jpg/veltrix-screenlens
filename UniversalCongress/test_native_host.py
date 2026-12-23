"""Native host protocol tests against the real UNIVERSAL CONGRESS engine."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class NativeHostProcess:
    def __init__(self, store: Path):
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["VLENS_CONGRESS_ROOT"] = str(store)
        self.proc = subprocess.Popen(
            [sys.executable, "-B", "-m", "UniversalCongress.native_host", str(store)],
            cwd=str(ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        ready = self._read()
        if not ready.get("ok") or ready.get("event") != "ready":
            raise RuntimeError(f"host failed to start: {ready} stderr={self.proc.stderr.read() if self.proc.stderr else ''}")
        self.ready = ready
        self._n = 0

    def _read(self) -> dict:
        assert self.proc.stdout is not None
        line = self.proc.stdout.readline()
        if not line:
            err = self.proc.stderr.read() if self.proc.stderr else ""
            raise RuntimeError(f"host closed stdout: {err}")
        return json.loads(line)

    def call(self, op: str, **args):
        self._n += 1
        req = {"id": str(self._n), "op": op, "args": args}
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(req) + "\n")
        self.proc.stdin.flush()
        reply = self._read()
        return reply

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        self.proc.terminate()
        try:
            self.proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            self.proc.kill()


class TestNativeHost(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Path(self.tmp.name)
        self.host = NativeHostProcess(self.store)

    def tearDown(self) -> None:
        self.host.close()
        self.tmp.cleanup()

    def test_ready_flags_are_honest(self) -> None:
        flags = self.host.ready["flags"]
        self.assertFalse(flags["production_clearance"])
        self.assertEqual(flags["live_market"], 0)
        self.assertFalse(flags["native_vid"])
        self.assertTrue(flags["phase5_started"])
        self.assertEqual(flags["phase5_status"], "candidate_local")
        self.assertIn(flags["bridge_cross_system"], {"not_started", "unverified"})
        self.assertNotEqual(flags["bridge_cross_system"], "LOCAL_READY")
        self.assertEqual(self.host.ready["protocol"], "vlens-uc-host-1")

    def test_empty_snapshot_is_empty(self) -> None:
        snap = self.host.call("snapshot")
        self.assertTrue(snap["ok"])
        self.assertTrue(snap["result"]["empty"])
        self.assertEqual(snap["result"]["congresses"], [])
        self.assertEqual(snap["result"]["principals"], [])

    def test_lifecycle_freeze_and_string_vid_refusal(self) -> None:
        human = self.host.call("register_subject", kind="human", display="主持人")
        self.assertTrue(human["ok"], human)
        created = self.host.call("create_congress", mission="本地宪章会议")
        self.assertTrue(created["ok"], created)
        cid = created["result"]["congress_id"]
        frozen = self.host.call("freeze", congress_id=cid)
        self.assertTrue(frozen["ok"], frozen)
        blocked = self.host.call("create_task", congress_id=cid, title="should-fail")
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["error"]["code"], "FROZEN")
        thawed = self.host.call("thaw", congress_id=cid, governance_approved=True)
        self.assertTrue(thawed["ok"], thawed)
        slept = self.host.call("sleep", congress_id=cid)
        self.assertTrue(slept["ok"], slept)
        woke = self.host.call("wake", congress_id=cid)
        self.assertTrue(woke["ok"], woke)
        hib = self.host.call("hibernate", congress_id=cid)
        self.assertTrue(hib["ok"], hib)
        restored = self.host.call("restore", congress_id=cid)
        self.assertTrue(restored["ok"], restored)
        refused = self.host.call("refuse_string_vid", candidate="vid:fake")
        self.assertTrue(refused["ok"])
        self.assertFalse(refused["result"]["accepted"])
        snap = self.host.call("snapshot")["result"]
        self.assertEqual(snap["congresses"][0]["lifecycle"], "active")
        self.assertFalse(snap["flags"]["native_vid"])

    def test_spectrum_per_subject_view_and_prometheus_local_loop(self) -> None:
        admin = self.host.call("register_subject", kind="human", display="Admin")["result"]
        agent = self.host.call("register_subject", kind="agent", display="Verifier")["result"]
        created = self.host.call("create_congress", mission="交付闭环")
        cid = created["result"]["congress_id"]
        joined = self.host.call("join_congress", congress_id=cid, entity_id=agent["entity_id"])
        self.assertTrue(joined["ok"], joined)

        self.host.call(
            "spectrum_register_file",
            entity_id="file_notes",
            owner_entity_id=admin["entity_id"],
            container_ref="prisma://local/notes",
        )
        self.host.call("spectrum_wake_file", entity_id="file_notes", actor=admin["entity_id"])
        self.host.call("spectrum_set_grant", subject=admin["entity_id"], partition="private", rights="READ")
        disclosed = self.host.call(
            "spectrum_disclose",
            speaker=admin["entity_id"],
            plaintext="仅管理员可见",
            audience_rule="subjects",
            audience=[admin["entity_id"], agent["entity_id"]],
            authorized=[admin["entity_id"]],
        )
        self.assertTrue(disclosed["ok"], disclosed)
        env_id = disclosed["result"]["envelope_id"]
        opened = self.host.call("spectrum_open", envelope_id=env_id, subject=admin["entity_id"])
        self.assertEqual(opened["result"]["plaintext"], "仅管理员可见")
        denied = self.host.call("spectrum_open", envelope_id=env_id, subject=agent["entity_id"])
        self.assertFalse(denied["ok"])

        proposed = self.host.call("prometheus_propose", congress_id=cid, goal="写出本地交付物", budget_cap=0)
        self.assertTrue(proposed["ok"], proposed)
        did = proposed["result"]["decision_id"]
        approved = self.host.call("prometheus_approve", congress_id=cid, decision_id=did)
        self.assertTrue(approved["ok"], approved)
        drafted = self.host.call(
            "prometheus_draft_contract",
            congress_id=cid,
            decision_id=did,
            executor=admin["entity_id"],
            task_body="deterministic-local",
            resource_limit=0,
        )
        self.assertTrue(drafted["ok"], drafted)
        contract_id = drafted["result"]["contract_id"]
        self.assertTrue(self.host.call("prometheus_approve_contract", congress_id=cid, contract_id=contract_id)["ok"])
        executed = self.host.call("prometheus_execute", congress_id=cid, contract_id=contract_id, actor=admin["entity_id"])
        self.assertTrue(executed["ok"], executed)
        self.assertFalse(executed["result"]["cross_system"])
        verified = self.host.call(
            "prometheus_verify",
            congress_id=cid,
            verifier=agent["entity_id"],
            artifact_id=executed["result"]["artifact_id"],
        )
        self.assertTrue(verified["ok"], verified)
        self.assertTrue(verified["result"]["passed"])
        self.assertFalse(verified["result"]["formal_veritas"])
        written = self.host.call(
            "prometheus_writeback",
            congress_id=cid,
            decision_id=did,
            artifact_id=executed["result"]["artifact_id"],
            verify_id=verified["result"]["verify_id"],
        )
        self.assertTrue(written["ok"], written)
        snap = self.host.call("snapshot")["result"]
        self.assertIn(snap["probes"]["bridge"]["cross_system_execution"], {"not_started", "unverified"})
        self.assertIn(snap["probes"]["formal_prisma"]["status"], {"available", "BLOCKED"})

    def test_phase5_host_compose_and_empty_phase5_store(self) -> None:
        snap = self.host.call("snapshot")["result"]
        self.assertEqual(snap["phase5"]["composites"], {})
        self.assertEqual(snap["phase5"]["phase5_status"], "candidate_local")
        admin = self.host.call("register_subject", kind="human", display="Admin")["result"]
        agent = self.host.call("register_subject", kind="agent", display="Peer")["result"]
        created = self.host.call("create_congress", mission="phase5 host")
        self.assertTrue(created["ok"], created)
        composed = self.host.call(
            "phase5_compose",
            members=[admin["entity_id"], agent["entity_id"]],
            kind="task",
            mission="joint",
            representative=admin["entity_id"],
            declared_capabilities=["review"],
            member_delegations={admin["entity_id"]: ["review"]},
            budget_reserved=2,
        )
        self.assertTrue(composed["ok"], composed)
        granted = self.host.call(
            "phase5_grant_capability",
            provider=agent["entity_id"],
            consumer=admin["entity_id"],
            capability="review",
        )
        self.assertTrue(granted["ok"], granted)
        invoked = self.host.call(
            "phase5_invoke",
            composite_id=composed["result"]["composite_id"],
            actor=admin["entity_id"],
            capability="review",
            owner_grant=True,
            domain_allows=True,
            runtime_allows=True,
            cost=1,
        )
        self.assertTrue(invoked["ok"], invoked)
        frozen = self.host.call("freeze", congress_id=created["result"]["congress_id"])
        self.assertTrue(frozen["ok"], frozen)
        blocked = self.host.call(
            "phase5_compose",
            members=[admin["entity_id"], agent["entity_id"]],
            mission="should-fail",
            declared_capabilities=["review"],
            member_delegations={admin["entity_id"]: ["review"]},
            budget_reserved=1,
            congress_id=created["result"]["congress_id"],
        )
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["error"]["code"], "FROZEN")

    def test_host_does_not_default_phase5_gates(self) -> None:
        admin = self.host.call("register_subject", kind="human", display="Admin")["result"]
        agent = self.host.call("register_subject", kind="agent", display="Peer")["result"]
        created = self.host.call("create_congress", mission="gated host")
        self.assertTrue(created["ok"], created)

        omitted_compose = self.host.call(
            "phase5_compose",
            members=[admin["entity_id"], agent["entity_id"]],
            mission="no defaults",
            representative=admin["entity_id"],
        )
        self.assertFalse(omitted_compose["ok"], omitted_compose)
        self.assertEqual(omitted_compose["error"]["code"], "GATE")

        composed = self.host.call(
            "phase5_compose",
            members=[admin["entity_id"], agent["entity_id"]],
            kind="task",
            mission="gated",
            representative=admin["entity_id"],
            declared_capabilities=["review"],
            member_delegations={admin["entity_id"]: ["review"]},
            budget_reserved=2,
        )
        self.assertTrue(composed["ok"], composed)
        cid = composed["result"]["composite_id"]

        omitted_owner = self.host.call("phase5_invoke", composite_id=cid, capability="review", cost=1)
        self.assertFalse(omitted_owner["ok"], omitted_owner)
        self.assertEqual(omitted_owner["error"]["code"], "GATE")

        denied_owner = self.host.call(
            "phase5_invoke",
            composite_id=cid,
            capability="review",
            owner_grant=False,
            domain_allows=True,
            runtime_allows=True,
            cost=1,
        )
        self.assertFalse(denied_owner["ok"], denied_owner)
        self.assertEqual(denied_owner["error"]["code"], "OWNER")

        omitted_settle = self.host.call("phase5_separate", composite_id=cid)
        self.assertFalse(omitted_settle["ok"], omitted_settle)
        self.assertEqual(omitted_settle["error"]["code"], "GATE")

        unsettled = self.host.call("phase5_separate", composite_id=cid, settle_budget=False)
        self.assertFalse(unsettled["ok"], unsettled)
        self.assertEqual(unsettled["error"]["code"], "SETTLE")

        proposed = self.host.call(
            "phase5_succession_propose",
            mode="partial",
            sources=[agent["entity_id"]],
            targets=[admin["entity_id"]],
            items=["mission"],
        )
        # human target from agent source is allowed; admin is human so reverse would impersonate
        if not proposed["ok"]:
            proposed = self.host.call(
                "phase5_succession_propose",
                mode="partial",
                sources=[admin["entity_id"]],
                targets=[agent["entity_id"]],
                items=["mission"],
            )
        self.assertTrue(proposed["ok"], proposed)
        omitted_rights = self.host.call(
            "phase5_succession_advance",
            case_id=proposed["result"]["case_id"],
            step="provenance",
        )
        self.assertFalse(omitted_rights["ok"], omitted_rights)
        self.assertEqual(omitted_rights["error"]["code"], "GATE")
        failed_rights = self.host.call(
            "phase5_succession_advance",
            case_id=proposed["result"]["case_id"],
            step="provenance",
            rights_ok=False,
            conflict=False,
        )
        self.assertFalse(failed_rights["ok"], failed_rights)
        self.assertEqual(failed_rights["error"]["code"], "RIGHTS")

        genesis = self.host.call(
            "phase5_genesis_propose",
            kind="agent",
            display="Child",
            relation="delegated",
            budget_reserved=1,
        )
        self.assertTrue(genesis["ok"], genesis)
        omitted_constitution = self.host.call(
            "phase5_genesis_advance",
            case_id=genesis["result"]["case_id"],
            step="approve",
        )
        self.assertFalse(omitted_constitution["ok"], omitted_constitution)
        self.assertEqual(omitted_constitution["error"]["code"], "GATE")
        refused_constitution = self.host.call(
            "phase5_genesis_advance",
            case_id=genesis["result"]["case_id"],
            step="approve",
            constitution_allows=False,
        )
        self.assertFalse(refused_constitution["ok"], refused_constitution)
        self.assertEqual(refused_constitution["error"]["code"], "CONSTITUTION")

        omitted_domain = self.host.call("phase5_certamen_publish", requirement="need", budget_reserved=2)
        self.assertFalse(omitted_domain["ok"], omitted_domain)
        self.assertEqual(omitted_domain["error"]["code"], "GATE")
        published = self.host.call(
            "phase5_certamen_publish",
            requirement="need",
            domain_id="dom_user",
            budget_reserved=2,
        )
        self.assertTrue(published["ok"], published)
        omitted_gates = self.host.call(
            "phase5_certamen_advance",
            competition_id=published["result"]["competition_id"],
            step="gates",
        )
        self.assertFalse(omitted_gates["ok"], omitted_gates)
        self.assertEqual(omitted_gates["error"]["code"], "GATE")
        failed_gates = self.host.call(
            "phase5_certamen_advance",
            competition_id=published["result"]["competition_id"],
            step="gates",
            safety_ok=False,
            regression_ok=True,
        )
        self.assertFalse(failed_gates["ok"], failed_gates)
        self.assertEqual(failed_gates["error"]["code"], "GATE")

        unmarked = self.host.call(
            "register_subject",
            kind="agent",
            display="ordinary-unmarked",
            isolation="",
        )
        self.assertTrue(unmarked["ok"], unmarked)
        allowed = self.host.call(
            "phase5_compose",
            members=[admin["entity_id"], unmarked["result"]["entity_id"]],
            mission="uncovered ordinary",
            representative=admin["entity_id"],
            declared_capabilities=["review"],
            member_delegations={admin["entity_id"]: ["review"]},
            budget_reserved=1,
        )
        self.assertTrue(allowed["ok"], allowed)
        marked = self.host.call(
            "register_subject",
            kind="agent",
            display="ordinary-peer",
            isolation="aurum_vita",
        )
        self.assertTrue(marked["ok"], marked)
        blocked_aurum = self.host.call(
            "phase5_compose",
            members=[admin["entity_id"], marked["result"]["entity_id"]],
            mission="isolated",
            representative=admin["entity_id"],
            declared_capabilities=["review"],
            member_delegations={admin["entity_id"]: ["review"]},
            budget_reserved=1,
        )
        self.assertFalse(blocked_aurum["ok"], blocked_aurum)
        self.assertEqual(blocked_aurum["error"]["code"], "AURUM")

    def test_ui_source_does_not_hardcode_phase5_approvals(self) -> None:
        source = (ROOT / "Sources/ClassroomLens/VLensPhase5Views.swift").read_text(encoding="utf-8")
        forbidden = [
            '"owner_grant": true',
            '"settle_budget": true',
            '"rights_ok": true',
            '"constitution_allows": true',
            '"safety_ok": true',
            '"regression_ok": true',
            '"domain_id": "dom_local"',
            'member_delegations": Dictionary(uniqueKeysWithValues: ids.map { ($0, ["review"]) })',
        ]
        for needle in forbidden:
            self.assertNotIn(needle, source, needle)


if __name__ == "__main__":
    unittest.main()
