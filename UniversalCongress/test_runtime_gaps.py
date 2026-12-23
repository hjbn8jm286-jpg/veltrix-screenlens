"""Honest runtime-gap tests: local passports, media tracks, loopback bridge, Prisma diagnostics."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from UniversalCongress.adapters.cross_bridge import LoopbackBridge, PeerClient
from UniversalCongress.adapters.native_vid import NativeVIDClient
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
        synced = reg.sync_event({"event": "publish", "meeting_id": "room-1", "owner": self.human.entity_id, "kind": "audio", "track_key": "lk-audio"})
        self.assertEqual(synced["track"]["state"], "published")
        reg.sync_event({"event": "publish", "meeting_id": "room-1", "owner": self.human.entity_id, "kind": "video", "track_key": "lk-video"})
        reg.sync_event({"event": "publish", "meeting_id": "room-1", "owner": self.human.entity_id, "kind": "screen", "track_key": "lk-screen"})
        reg.sync_event({"event": "mute", "meeting_id": "room-1", "track_key": "lk-audio"})
        self.assertEqual(reg.diagnostics("room-1")["live_count"], 3)
        self.assertTrue(reg.diagnostics("room-1")["livekit_session_bound"])
        reg.sync_event({"event": "unmute", "meeting_id": "room-1", "track_key": "lk-audio"})
        reg.sync_event({"event": "stop", "meeting_id": "room-1", "track_key": "lk-video"})
        disconnected = reg.sync_event({"event": "disconnect", "meeting_id": "room-1"})
        self.assertEqual(reg.diagnostics("room-1")["live_count"], 0)
        self.assertGreaterEqual(len(disconnected["stopped"]), 2)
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
        self.assertIn(flags["bridge_cross_system"], {"not_started", "unverified"})
        self.assertEqual(flags["bridge_remote_wan"], "awaiting_user_config")
        self.assertFalse(flags["production_clearance"])
        human = host.handle("register_subject", {"kind": "human", "display": "Op", "isolation": ""})
        issued = host.handle("issue_passport", {"entity_id": human["entity_id"], "audience": "local"})
        verified = host.handle("verify_passport", {"passport_id": issued["passport_id"], "audience": "local"})
        self.assertTrue(verified["ok"])
        host.handle("media_track_publish", {"owner": human["entity_id"], "kind": "audio", "meeting_id": "local"})
        host.handle("media_track_publish", {"owner": human["entity_id"], "kind": "video", "meeting_id": "local"})
        snap = host.snapshot()
        self.assertEqual(snap["media_tracks"]["live_count"], 2)
        self.assertIn(snap["probes"]["bridge"]["cross_system_execution"], {"not_started", "unverified"})
        self.assertEqual(snap["probes"]["bridge"]["remote_wan"], "awaiting_user_config")
        self.assertIn(snap["probes"]["formal_prisma"]["status"], {"available", "BLOCKED"})
        denied = None
        try:
            host.handle("bridge_loopback_dispatch", {"source": human["entity_id"], "target": human["entity_id"], "payload": {}})
        except CongressError as exc:
            denied = exc.code
        self.assertEqual(denied, "RIGHTS")

    def test_native_vid_client_against_local_http_server(self) -> None:
        tokens: dict[str, str] = {}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args) -> None:  # noqa: A003
                return

            def _read(self) -> dict:
                length = int(self.headers.get("Content-Length") or 0)
                return json.loads(self.rfile.read(length).decode("utf-8") or "{}")

            def _write(self, payload: dict) -> None:
                data = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                self._write({"ok": True, "native_vid": True, "service": "test-native-vid"})

            def do_POST(self) -> None:  # noqa: N802
                body = self._read()
                if self.path == "/v1/challenge":
                    self._write({"challenge": "chal-1", "entity_id": body.get("entity_id")})
                elif self.path == "/v1/attest":
                    tokens["tok-1"] = body.get("entity_id") or ""
                    self._write({"ok": True, "token": "tok-1"})
                elif self.path == "/v1/verify":
                    self._write({"ok": body.get("token") in tokens})
                elif self.path == "/v1/revoke":
                    tokens.pop(body.get("token") or "", None)
                    self._write({"ok": True, "revoked": True})
                else:
                    self._write({"ok": False})

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        endpoint = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            client = NativeVIDClient(endpoint)
            probe = client.probe()
            self.assertTrue(probe["native_vid"])
            challenge = client.challenge(self.human.entity_id)
            attested = client.attest(self.human.entity_id, challenge["challenge"], "c2ln")
            self.assertTrue(client.verify(attested["token"])["ok"])
            client.revoke(attested["token"])
            self.assertFalse(client.verify(attested["token"])["ok"])
            previous = os.environ.get("NATIVE_VID_ENDPOINT")
            os.environ["NATIVE_VID_ENDPOINT"] = endpoint
            try:
                host = NativeCongressHost(self.root / "vid-host")
                self.assertTrue(host.flags()["native_vid"])
            finally:
                if previous is None:
                    os.environ.pop("NATIVE_VID_ENDPOINT", None)
                else:
                    os.environ["NATIVE_VID_ENDPOINT"] = previous
            absent = NativeVIDClient("")
            self.assertFalse(absent.probe()["native_vid"])
        finally:
            server.shutdown()
            server.server_close()

    def test_two_process_peer_transport(self) -> None:
        secret = "peer-secret-" + self.human.entity_id[-8:]
        proc = subprocess.Popen(
            [
                sys.executable,
                "-B",
                "-m",
                "UniversalCongress.adapters.cross_bridge",
                "serve",
                "--port",
                "0",
                "--secret",
                secret,
                "--peer-id",
                "peer-b",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=str(Path(__file__).resolve().parents[1]),
        )
        try:
            line = proc.stdout.readline().strip()
            self.assertTrue(line.startswith("PORT="), line)
            port = line.split("=", 1)[1]
            client = PeerClient(f"http://127.0.0.1:{port}", peer_id="peer-a", secret=secret)
            client.handshake()
            with self.assertRaises(CongressError) as ctx:
                client.dispatch(source="a", target="peer-b", action="echo", payload={"n": 1}, rights_ok=False)
            self.assertEqual(ctx.exception.code, "RIGHTS")
            with self.assertRaises(CongressError) as ctx:
                client.dispatch(
                    source="a",
                    target="peer-b",
                    action="echo",
                    payload={"n": 1},
                    rights_ok=True,
                    source_isolation="aurum_vita",
                )
            self.assertEqual(ctx.exception.code, "AURUM")
            receipt = client.dispatch(source="a", target="peer-b", action="echo", payload={"n": 1}, rights_ok=True)
            self.assertTrue(receipt["ok"])
            self.assertFalse(receipt["cross_system"])
            self.assertFalse(receipt["live_external_node"])
            host = NativeCongressHost(self.root / "bridge-host")
            self.assertIn(host.flags()["bridge_cross_system"], {"not_started", "unverified", "LOCAL_READY"})
            self.assertEqual(host.flags()["bridge_remote_wan"], "awaiting_user_config")
        finally:
            proc.terminate()
            proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
