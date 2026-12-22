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
        self.assertEqual(flags["bridge_cross_system"], "BLOCKED")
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
        self.assertEqual(snap["probes"]["bridge"]["cross_system_execution"], "BLOCKED")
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
        invoked = self.host.call(
            "phase5_invoke",
            composite_id=composed["result"]["composite_id"],
            actor=admin["entity_id"],
            capability="review",
            owner_grant=True,
            cost=1,
        )
        self.assertTrue(invoked["ok"], invoked)
        frozen = self.host.call("freeze", congress_id=created["result"]["congress_id"])
        self.assertTrue(frozen["ok"], frozen)
        blocked = self.host.call(
            "phase5_compose",
            members=[admin["entity_id"], agent["entity_id"]],
            mission="should-fail",
            congress_id=created["result"]["congress_id"],
        )
        self.assertFalse(blocked["ok"])
        self.assertEqual(blocked["error"]["code"], "FROZEN")


if __name__ == "__main__":
    unittest.main()
