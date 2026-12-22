"""Honest runtime-gap tests: local passports, media tracks, loopback bridge, Prisma diagnostics."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from UniversalCongress.adapters.cross_bridge import LoopbackBridge
from UniversalCongress.adapters.prisma_formal import diagnose_formal_prisma, validate_bridge_contract
from UniversalCongress.engine import CongressError
from UniversalCongress.identity import IdentityRegistry, SubjectKind
from UniversalCongress.local_passport import LocalPassportStore
from UniversalCongress.media_tracks import MediaTrackRegistry
from UniversalCongress.native_host import NativeCongressHost


class TestRuntimeGaps(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.ids = IdentityRegistry(self.root / "id")
        self.human = self.ids.register(SubjectKind.HUMAN, "Human")
        self.agent = self.ids.register(SubjectKind.AGENT, "Agent")
        self.marked = self.ids.register(SubjectKind.AGENT, "ordinary-marked", isolation="aurum_vita")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_local_passport_issue_verify_revoke(self) -> None:
        store = LocalPassportStore(self.root / "psp", self.ids)
        issued = store.issue(self.human.entity_id, audience="local")
        self.assertFalse(issued["native_vid"])
        ok = store.verify(issued["passport_id"], audience="local")
        self.assertTrue(ok["ok"])
        store.revoke(issued["passport_id"])
        with self.assertRaises(CongressError) as ctx:
            store.verify(issued["passport_id"])
        self.assertEqual(ctx.exception.code, "REVOKED")
        self.ids.revoke(self.agent.entity_id)
        with self.assertRaises(CongressError) as ctx:
            store.issue(self.agent.entity_id, audience="local")
        self.assertEqual(ctx.exception.code, "REVOKED")

    def test_media_tracks_simultaneous_mute_stop(self) -> None:
        reg = MediaTrackRegistry(self.root / "media")
        audio = reg.publish(meeting_id="m1", owner=self.human.entity_id, kind="audio")
        video = reg.publish(meeting_id="m1", owner=self.human.entity_id, kind="video")
        screen = reg.publish(meeting_id="m1", owner=self.human.entity_id, kind="screen")
        diag = reg.diagnostics("m1")
        self.assertEqual(diag["live_count"], 3)
        self.assertEqual(diag["simultaneous_kinds"], ["audio", "screen", "video"])
        self.assertEqual(diag["media_multi_track"], "PARTIAL")
        self.assertFalse(diag["livekit_session_bound"])
        reg.set_state(audio["track_id"], "muted")
        reg.set_state(video["track_id"], "stopped")
        with self.assertRaises(CongressError) as ctx:
            reg.set_state(video["track_id"], "published")
        self.assertEqual(ctx.exception.code, "TRACK")
        self.assertEqual(reg.diagnostics("m1")["live_count"], 2)
        self.assertEqual(screen["state"], "published")

    def test_loopback_bridge_rights_and_aurum(self) -> None:
        bridge = LoopbackBridge()
        bridge.register_peer("peer-b")
        with self.assertRaises(CongressError) as ctx:
            bridge.dispatch(source="a", target="peer-b", action="echo", payload={"n": 1}, rights_ok=False)
        self.assertEqual(ctx.exception.code, "RIGHTS")
        with self.assertRaises(CongressError) as ctx:
            bridge.dispatch(
                source="a",
                target="peer-b",
                action="echo",
                payload={"n": 1},
                rights_ok=True,
                source_isolation="aurum_vita",
            )
        self.assertEqual(ctx.exception.code, "AURUM")
        receipt = bridge.dispatch(source="a", target="peer-b", action="echo", payload={"n": 1}, rights_ok=True)
        self.assertTrue(receipt["ok"])
        self.assertFalse(receipt["cross_system"])
        self.assertEqual(bridge.status()["cross_system_execution"], "BLOCKED")

    def test_prisma_contract_and_absent_diagnostics(self) -> None:
        bad = validate_bridge_contract("not a bridge")
        self.assertFalse(bad["ok"])
        good = validate_bridge_contract(
            "SPECTRUM_BRIDGE|runtime=HOST_PRISMA_SOVEREIGN|native_vos=0|production_clearance=false|live_market=0|native_vid=false\n"
            "RESULT|PASS|rights\n"
        )
        self.assertTrue(good["ok"])
        diag = diagnose_formal_prisma()
        self.assertIn(diag["status"], {"available", "BLOCKED"})
        if diag["missing"]:
            self.assertEqual(diag["status"], "BLOCKED")

    def test_host_flags_stay_honest(self) -> None:
        host = NativeCongressHost(self.root / "host")
        flags = host.flags()
        self.assertFalse(flags["native_vid"])
        self.assertEqual(flags["media_multi_track"], "PARTIAL")
        self.assertEqual(flags["bridge_cross_system"], "BLOCKED")
        self.assertFalse(flags["production_clearance"])
        human = host.handle("register_subject", {"kind": "human", "display": "Op", "isolation": ""})
        issued = host.handle("issue_passport", {"entity_id": human["entity_id"], "audience": "local"})
        verified = host.handle("verify_passport", {"passport_id": issued["passport_id"], "audience": "local"})
        self.assertTrue(verified["ok"])
        host.handle("media_track_publish", {"owner": human["entity_id"], "kind": "audio", "meeting_id": "local"})
        host.handle("media_track_publish", {"owner": human["entity_id"], "kind": "video", "meeting_id": "local"})
        snap = host.snapshot()
        self.assertEqual(snap["media_tracks"]["live_count"], 2)
        self.assertEqual(snap["probes"]["bridge"]["cross_system_execution"], "BLOCKED")
        self.assertIn(snap["probes"]["formal_prisma"]["status"], {"available", "BLOCKED"})
        denied = None
        try:
            host.handle("bridge_loopback_dispatch", {"source": human["entity_id"], "target": human["entity_id"], "payload": {}})
        except CongressError as exc:
            denied = exc.code
        self.assertEqual(denied, "RIGHTS")


if __name__ == "__main__":
    unittest.main()
