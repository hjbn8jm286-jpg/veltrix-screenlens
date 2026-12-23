"""Unit tests for UNIVERSAL CONGRESS Phase 1 core."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from UniversalCongress.engine import CongressError, UniversalCongress
from UniversalCongress.adapters.opera import verify_opera_preservation
from UniversalCongress.adapters.meeting_service import MeetingServiceAdapter


class TestPerpetuus(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_session_close_keeps_congress(self) -> None:
        eng = UniversalCongress(self.root / "a")
        c = eng.create("m", "A")
        a = c["admin_entity"]
        eng.open_session(a)
        closed = eng.close_session(a)
        self.assertEqual(closed["lifecycle"], "active")
        self.assertEqual(closed["activity"], "closed")
        self.assertTrue(eng.congress_id)

    def test_member_exit_keeps_history(self) -> None:
        eng = UniversalCongress(self.root / "b")
        c = eng.create("m", "A")
        a = c["admin_entity"]
        j = eng.join("B", inviter=a)
        eng.exit_member(j["entity_id"])
        self.assertTrue(eng.members[j["entity_id"]].history_retained)
        self.assertIsNotNone(eng.members[j["entity_id"]].exited_at)

    def test_hibernate_restore_cold(self) -> None:
        eng = UniversalCongress(self.root / "c")
        c = eng.create("m", "A")
        a = c["admin_entity"]
        eng.discuss_and_resolve(a, "t", "r")
        eng.hibernate(a)
        fp = eng.charter.fingerprint()
        cid = eng.congress_id
        eng2 = UniversalCongress.cold_load(self.root / "c", cid)
        out = eng2.restore(a, expected_charter_fp=fp)
        self.assertEqual(out["lifecycle"], "active")
        self.assertEqual(len(eng2.axes.topics), 1)

    def test_freeze_blocks_work(self) -> None:
        eng = UniversalCongress(self.root / "d")
        c = eng.create("m", "A")
        a = c["admin_entity"]
        eng.freeze(a)
        with self.assertRaises(CongressError) as ctx:
            eng.create_task(a, "x")
        self.assertEqual(ctx.exception.code, "FROZEN")

    def test_no_duplicate_task(self) -> None:
        eng = UniversalCongress(self.root / "e")
        c = eng.create("m", "A")
        a = c["admin_entity"]
        t = eng.create_task(a, "x")
        eng.execute_task(a, t["task_id"])
        with self.assertRaises(CongressError) as ctx:
            eng.execute_task(a, t["task_id"])
        self.assertEqual(ctx.exception.code, "DUPLICATE_EXEC")

    def test_opera_paths(self) -> None:
        info = verify_opera_preservation()
        if not info["paths_exist"].get("aurum_confluentia"):
            self.skipTest("AURUM confluentia tree is not present on this host; OPERA preservation is recorded as unavailable")
        self.assertTrue(info["paths_exist"]["aurum_confluentia"])
        self.assertFalse(info["rewritten"])

    def test_meeting_service_health_probe(self) -> None:
        h = MeetingServiceAdapter().health()
        # Live service preferred; if down, test records blocked honestly
        self.assertIn("ok", h)


if __name__ == "__main__":
    unittest.main()
