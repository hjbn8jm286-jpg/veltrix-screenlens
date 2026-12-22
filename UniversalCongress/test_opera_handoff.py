"""Opera meeting handoff tests against protocol invariants and live MeetingService."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

from UniversalCongress.adapters.meeting_service import MeetingServiceAdapter, load_local_host_credential
from UniversalCongress.adapters.opera import OperaMeetHandoff, probe_vos_guest
from UniversalCongress.engine import CongressError
from UniversalCongress.native_host import NativeCongressHost


ROOT = Path(__file__).resolve().parents[1]
MEETING = MeetingServiceAdapter()


def _meeting_up() -> bool:
    return bool(MEETING.health().get("ok"))


def _ensure_meeting() -> None:
    if _meeting_up():
        return
    runtime = Path.home() / "Library/Application Support/ClassroomLens/MeetingService"
    cred_path = runtime / "credentials.json"
    server = runtime / "livekit-server"
    venv = runtime / "venv/bin/python"
    if not (cred_path.is_file() and server.is_file() and venv.is_file()):
        raise unittest.SkipTest("MeetingService runtime is not installed on this host")
    cred = json.loads(cred_path.read_text(encoding="utf-8"))
    env = os.environ.copy()
    env.update(
        {
            "LIVEKIT_URL": "http://127.0.0.1:7880",
            "MEETING_PUBLIC_WS": "ws://127.0.0.1:7888",
            "MEETING_DATA": str(runtime),
            "MEETING_PORT": "7888",
            "LIVEKIT_API_KEY": cred["key"],
            "LIVEKIT_API_SECRET": cred["secret"],
            "MEETING_HOST_KEY": cred["host"],
        }
    )
    subprocess.Popen(
        [str(server), "--config", str(runtime / "livekit.yaml"), "--node-ip", "127.0.0.1"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    subprocess.Popen(
        [str(venv), str(ROOT / "MeetingService/service.py")],
        cwd=str(ROOT / "MeetingService"),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(40):
        if _meeting_up():
            return
        time.sleep(0.25)
    raise unittest.SkipTest("MeetingService did not become healthy")


class TestOperaHandoff(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _ensure_meeting()

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.opera = OperaMeetHandoff(Path(self.tmp.name))

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _handoff(self, **kw):
        args = dict(
            invite_id="inv_" + os.urandom(3).hex(),
            topic="opera topic",
            relation_state="Active",
            vita_auto=0,
            grants={"files": True, "prisma": False, "recording": False, "transcription": True, "ai": False},
            subject_id="ent_local",
            isolation="",
            display="Opera guest",
        )
        args.update(kw)
        return self.opera.handoff(**args)

    def test_active_handoff_creates_scoped_meeting_and_enforces_grants(self) -> None:
        out = self._handoff()
        self.assertEqual(out["vita_auto"], 0)
        self.assertFalse(out["opera_keys_exposed"])
        self.assertTrue(out["room"])
        self.assertTrue(out["grants"]["files"])
        self.assertFalse(out["grants"]["recording"])
        row = self.opera.sessions[out["invite_id"]]
        used = self.opera.use(out["invite_id"], "files", row["temp_auth"])
        self.assertTrue(used["ok"])
        with self.assertRaises(CongressError) as ctx:
            self.opera.use(out["invite_id"], "recording", row["temp_auth"])
        self.assertEqual(ctx.exception.code, "E_PERM")
        state = MEETING.post_action("state", {}, token=row["session"], retries=1)
        self.assertTrue(state.get("ok"), state)
        denied = MEETING.post_action("record", {"audio": False}, token=row["session"], retries=1)
        self.assertFalse(denied.get("ok"))
        self.assertEqual(denied.get("status"), 403)

    def test_paused_inactive_vita_and_aurum_rejected(self) -> None:
        with self.assertRaises(CongressError) as ctx:
            self._handoff(relation_state="Paused")
        self.assertEqual(ctx.exception.code, "E_BUSY")
        with self.assertRaises(CongressError) as ctx:
            self._handoff(relation_state="Inactive")
        self.assertEqual(ctx.exception.code, "E_PERM")
        with self.assertRaises(CongressError) as ctx:
            self._handoff(vita_auto=1)
        self.assertEqual(ctx.exception.code, "E_PERM")
        with self.assertRaises(CongressError) as ctx:
            self._handoff(isolation="aurum_vita")
        self.assertEqual(ctx.exception.code, "AURUM")

    def test_leave_revokes_temp_auth_grants_and_meeting_session(self) -> None:
        out = self._handoff(invite_id="inv_leave")
        row = dict(self.opera.sessions["inv_leave"])
        left = self.opera.leave("inv_leave")
        self.assertEqual(left["status"], "revoked")
        self.assertFalse(any(left["grants"].values()))
        with self.assertRaises(CongressError) as ctx:
            self.opera.use("inv_leave", "files", row["temp_auth"])
        self.assertEqual(ctx.exception.code, "REVOKED")
        state = MEETING.post_action("state", {}, token=row["session"], retries=1)
        self.assertFalse(state.get("ok"))
        self.assertIn(state.get("status"), {401, 403})

    def test_host_status_and_vos_probe_are_honest(self) -> None:
        host = NativeCongressHost(Path(self.tmp.name) / "host")
        status = host.handle("opera_meet_status", {})
        self.assertEqual(status["vita_auto"], 0)
        self.assertFalse(status["opera_keys_exposed"])
        vos = probe_vos_guest()
        self.assertIn(vos["vos_qemu_guest"], {"running", "absent"})
        if not vos["live_vos_guest"]:
            self.assertEqual(status["vos"]["vos_qemu_guest"], "absent")
        flags = host.flags()
        self.assertFalse(flags["production_clearance"])
        self.assertEqual(flags["phase6_status"], "candidate_local")
        cred = load_local_host_credential()
        self.assertTrue(cred.get("ok"))
        self.assertNotIn(cred.get("host"), json.dumps(status))


if __name__ == "__main__":
    unittest.main()
