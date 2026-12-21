"""Dialogue 0.0.2 tests. Synthetic participants here test LOGIC only - they are NEVER
counted as real-Agent acceptance (see docs/dialogue/ACCEPTANCE.md)."""
import hashlib
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from Platform.vlens_control import Conflict, Denied
from Dialogue.channels import BoundedSubtitleReviser, FiveChannelBus
from Dialogue.meeting_engine import DialogueEngine
from Dialogue.resources import (BoundedTTLCache, BudgetAndConcurrencyGuard, DiskGuard,
                                ResourceLimitError, RotatingAuditLog)
from Dialogue.scheduler import DelegationLoopError, MeetingScheduler
from Dialogue.agent_runtime import PluginGateway, ProjectStatusReader
from Dialogue.mic_asr import ensure_binary


def voice(n):
    return {"profile_id": "v-" + n, "voice": "Tingting", "rate": 190}


def hs(p):
    return DialogueEngine.compute_handshake(p["secret"], p["challenge_nonce"])


class EngineBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.engine = DialogueEngine(Path(self.tmp.name) / "d.sqlite3")
        self.addCleanup(self.engine.close)
        self.room = self.engine.create_room("t")
        self.admin = self.room["admin_token"]

    def agent(self, name, adapter, session=None, mem=None, vp=None, auth=True):
        p = self.engine.register_participant(
            self.admin, "agent", name, adapter, "model-" + adapter, session or "s-" + name,
            vp or voice(name), ["*"], mem or "mem:" + name)
        if auth:
            self.engine.authenticate(p["token"], hs(p))
        return p


class AntiImpersonationTests(EngineBase):
    def test_same_adapter_second_agent_refused(self):
        self.agent("a", "deepseek")
        with self.assertRaises(Denied):
            self.agent("b", "deepseek")

    def test_application_principals_also_require_distinct_adapters(self):
        a = self.engine.register_participant(
            self.admin, "application", "app-a", "codex", "m-codex", "sess-app-a",
            voice("app-a"), ["*"], "mem:app-a")
        self.engine.authenticate(a["token"], hs(a))
        with self.assertRaises(Denied):
            self.engine.register_participant(
                self.admin, "application", "app-b", "codex", "m2", "sess-app-b",
                voice("app-b"), ["*"], "mem:app-b")
        b = self.engine.register_participant(
            self.admin, "application", "app-b", "deepseek", "m-ds", "sess-app-b",
            voice("app-b"), ["*"], "mem:app-b")
        self.engine.authenticate(b["token"], hs(b))
        snap = self.engine.room_snapshot(self.admin)
        apps = [p for p in snap["participants"] if p["kind"] == "application"]
        self.assertEqual(len(apps), 2)

    def test_duplicate_session_memory_and_voice_refused(self):
        self.agent("a", "codex")
        with self.assertRaises(Denied):
            self.agent("b", "kimi", session="s-a")
        with self.assertRaises(Denied):
            self.agent("c", "kimi", mem="mem:a")
        with self.assertRaises(Denied):
            self.agent("d", "kimi", vp=voice("a"))

    def test_three_distinct_adapters_accepted(self):
        for n, a in (("a", "codex"), ("b", "deepseek"), ("c", "kimi")):
            self.agent(n, a)
        snap = self.engine.room_snapshot(self.admin)
        self.assertEqual(len([p for p in snap["participants"] if p["kind"] == "agent"]), 3)

    def test_unauthenticated_cannot_act_and_bad_handshake_fails(self):
        p = self.agent("a", "codex", auth=False)
        with self.assertRaises(Denied):
            self.engine.heartbeat(p["token"])
        with self.assertRaises(Denied):
            self.engine.authenticate(p["token"], "00" * 32)
        self.engine.authenticate(p["token"], hs(p))
        self.engine.heartbeat(p["token"])


class FloorAndPresenceTests(EngineBase):
    def test_agent_cannot_interrupt_human_but_human_interrupts_agent(self):
        a = self.agent("a", "codex")
        self.engine.grant_floor(self.admin, a["id"])
        self.engine.interrupt_speaker(self.admin, "voice")  # admin is the human host
        self.assertEqual(self.engine.room_snapshot(self.admin)["current_speaker"], self.room["host_id"])
        with self.assertRaises(Denied):
            self.engine.interrupt_speaker(a["token"])

    def test_hand_queue_priority_and_designation(self):
        a, b = self.agent("a", "codex"), self.agent("b", "kimi")
        self.engine.raise_hand(a["token"], "x", priority=1)
        self.engine.raise_hand(b["token"], "y", priority=5)
        self.engine.grant_floor(self.admin)
        self.assertEqual(self.engine.room_snapshot(self.admin)["current_speaker"], b["id"])
        self.engine.designate_speaker(self.admin, a["id"])
        self.engine.grant_floor(self.admin)
        self.assertEqual(self.engine.room_snapshot(self.admin)["current_speaker"], a["id"])

    def test_disconnect_and_incremental_reconnect(self):
        a = self.agent("a", "codex")
        self.engine.publish_event(a["token"], "V-Text", "discussion", {"text": "1"}, "r1")
        time.sleep(0.05)
        self.assertEqual(self.engine.detect_disconnects(self.admin, timeout_seconds=0.01), [a["id"]])
        self.assertEqual(
            [p["presence"] for p in self.engine.room_snapshot(self.admin)["participants"] if p["id"] == a["id"]],
            ["disconnected"])
        self.engine.publish_event(self.admin, "V-Text", "discussion", {"text": "missed"}, "r2")
        res = self.engine.reconnect(a["token"], last_seen_seq=1)
        self.assertEqual(res["presence"], "online")
        self.assertTrue(any(e["body"].get("text") == "missed" for e in res["missed_events"]))

    def test_removed_participant_loses_access(self):
        a = self.agent("a", "codex")
        self.engine.remove_participant(self.admin, a["id"])
        with self.assertRaises(Denied):
            self.engine.heartbeat(a["token"])

    def test_breakout_isolation(self):
        a, b, c = self.agent("a", "codex"), self.agent("b", "kimi"), self.agent("c", "grok")
        brk = self.engine.create_breakout(self.admin, "pair", [a["id"], b["id"]])
        self.engine.publish_breakout(a["token"], brk["id"], "hi")
        with self.assertRaises(Denied):
            self.engine.publish_breakout(c["token"], brk["id"], "intrude")

    def test_idempotent_request_and_conflict(self):
        a = self.agent("a", "codex")
        e1 = self.engine.publish_event(a["token"], "V-Text", "discussion", {"text": "x"}, "same")
        e2 = self.engine.publish_event(a["token"], "V-Text", "discussion", {"text": "x"}, "same")
        self.assertEqual(e1["seq"], e2["seq"])
        with self.assertRaises(Conflict):
            self.engine.publish_event(a["token"], "V-Text", "discussion", {"text": "y"}, "same")


class TaskVerificationTests(EngineBase):
    def setUp(self):
        super().setUp()
        self.exe = self.agent("exe", "codex")
        self.rev = self.agent("rev", "kimi")

    def _submit(self, sha="ab" * 32):
        t = self.engine.delegate_task(self.admin, self.exe["id"], "do")
        self.engine.depart_for_task(self.exe["token"], t["task_id"])
        self.engine.return_with_result(self.exe["token"], t["task_id"], {"exit_code": 0}, sha)
        return t["task_id"], sha

    def test_self_verification_forbidden(self):
        tid, sha = self._submit()
        with self.assertRaises(Denied):
            self.engine.verify_submission(self.exe["token"], tid, sha, "accepted", {"exit_code": 0})

    def test_hash_mismatch_and_failed_exit_cannot_accept(self):
        tid, sha = self._submit()
        with self.assertRaises(Conflict):
            self.engine.verify_submission(self.rev["token"], tid, "00" * 32, "accepted", {"exit_code": 0})
        with self.assertRaises(Conflict):
            self.engine.verify_submission(self.rev["token"], tid, sha, "accepted", {"exit_code": 1})
        self.engine.verify_submission(self.rev["token"], tid, sha, "accepted", {"exit_code": 0})

    def test_only_assignee_departs_and_state_machine(self):
        t = self.engine.delegate_task(self.admin, self.exe["id"], "do")
        with self.assertRaises(Denied):
            self.engine.depart_for_task(self.rev["token"], t["task_id"])
        with self.assertRaises(Conflict):
            self.engine.return_with_result(self.exe["token"], t["task_id"], {"exit_code": 0}, "x")

    def test_restart_recovers_state(self):
        tid, _ = self._submit()
        path = Path(self.tmp.name) / "d.sqlite3"
        self.engine.close()
        again = DialogueEngine(path)
        self.addCleanup(again.close)
        snap = again.room_snapshot(self.admin)
        self.assertEqual([t["state"] for t in snap["tasks"]], ["submitted"])


class SchedulerTests(unittest.TestCase):
    def test_repetition_and_cooldown_blocked_human_exempt(self):
        now = [0.0]
        s = MeetingScheduler(cooldown_seconds=5, clock=lambda: now[0])
        self.assertTrue(s.check_message_allowed("a", "我们应该先实现字幕合并器并写测试")["allowed"])
        now[0] = 1
        self.assertEqual(s.check_message_allowed("a", "另一条")["reason"], "speaker_cooldown")
        now[0] = 10
        self.assertEqual(s.check_message_allowed("b", "我们应该先实现字幕合并器并写测试")["reason"], "repetitive_discussion")
        self.assertTrue(s.check_message_allowed("h", "我们应该先实现字幕合并器并写测试", is_human=True)["allowed"])

    def test_wakeup_routing_is_selective(self):
        s = MeetingScheduler()
        s.register_agent_profile("dev", ["code"], {"task.execute"}, "codex")
        s.register_agent_profile("qa", ["test"], {"task.review"}, "kimi")
        s.register_agent_profile("idle", ["music"], set(), "grok")
        out = s.route_wakeups({"participant_id": "h", "kind": "task.submitted", "body": {}})
        self.assertEqual([d["agent_id"] for d in out], ["qa"])
        out = s.route_wakeups({"participant_id": "h", "kind": "task.delegated", "body": {"assignee_id": "dev"}})
        self.assertEqual([d["agent_id"] for d in out], ["dev"])

    def test_delegation_cycle_depth_fanout(self):
        s = MeetingScheduler(max_delegation_depth=2, max_delegation_fanout=1)
        s.register_delegation("a", "b", "t1")
        with self.assertRaises(DelegationLoopError):
            s.register_delegation("b", "a", "t2")
        with self.assertRaises(DelegationLoopError):
            s.register_delegation("a", "a", "t3")
        s.register_delegation("b", "c", "t4", parent_task_id="t1")
        with self.assertRaises(DelegationLoopError):
            s.register_delegation("b", "d", "t5", parent_task_id="t1")
        with self.assertRaises(DelegationLoopError):
            s.register_delegation("c", "e", "t6", parent_task_id="t4")


class ResourceTests(unittest.TestCase):
    def test_disk_guard_blocks_heavy_work_when_low(self):
        g = DiskGuard(min_free_bytes=10 * 1024 ** 3, free_bytes_provider=lambda: 2 * 1024 ** 3)
        with self.assertRaises(ResourceLimitError):
            g.require_safe_for_heavy_work("swift build")
        self.assertTrue(g.snapshot()["low_disk_mode"])
        with self.assertRaises(ResourceLimitError):
            DiskGuard.assert_no_duplicate_repo_copy("repo/node_modules/x.js")

    def test_cache_bounded_by_entries_bytes_ttl(self):
        t = [0.0]
        c = BoundedTTLCache(max_entries=100, max_bytes=200, ttl_seconds=10, clock=lambda: t[0])
        for i in range(50):
            c.put("k%d" % i, "x" * 30)
        self.assertLessEqual(c.stats()["total_bytes"], 200)
        with self.assertRaises(ResourceLimitError):
            c.put("big", "x" * 500)
        t[0] = 11
        self.assertEqual(c.stats()["entries"], 0)

    def test_subtitle_reviser_cache_bytes_bounded_for_huge_text(self):
        r = BoundedSubtitleReviser(max_cache_bytes=4096, max_fragment_bytes=4096)
        for i in range(2000):
            r.feed(i, "s", "字" * 200 + str(i), i * 1000, i * 1000 + 500)
        self.assertLessEqual(r.cache_stats()["total_bytes"], 4096)

    def test_subtitle_revision_and_monotonic(self):
        r = BoundedSubtitleReviser()
        self.assertEqual(r.feed(1, "s", "我们", 0, 600), [])
        self.assertEqual(r.feed(1, "s", "我们开始", 0, 900), [])
        out = r.flush()
        self.assertEqual([c.text for c in out], ["我们开始"])
        self.assertEqual(r.feed(1, "s", "我们开始", 0, 900), [])

    def test_log_rotation_bounded(self):
        with tempfile.TemporaryDirectory() as d:
            log = RotatingAuditLog(Path(d) / "a.jsonl", max_bytes=1024, backup_count=2)
            for i in range(200):
                log.append({"i": i, "pad": "x" * 40})
            st = log.stats()
            self.assertLessEqual(st["total_bytes"], 1024 * 3)
            self.assertLessEqual(len(st["files"]), 3)

    def test_budget_idempotency_concurrency_and_limits(self):
        g = BudgetAndConcurrencyGuard(room_token_limit=1000, agent_token_limit=600, max_concurrent_agents=2)
        g.reserve("a", "k1", 500)
        self.assertTrue(g.reserve("a", "k1", 500)["replayed"])
        with self.assertRaises(ResourceLimitError):
            g.reserve("a", "k1", 400)
        with self.assertRaises(ResourceLimitError):
            g.reserve("a", "k2", 200)  # agent cap 600
        g.reserve("b", "k3", 400)
        with self.assertRaises(ResourceLimitError):
            g.reserve("c", "k4", 10)  # concurrency 2
        g.settle("k1", 450, failed=True)
        self.assertEqual(g.snapshot()["room_tokens_used"], 450)
        self.assertEqual(g.snapshot()["monetary_cost"], "unknown")


class ChannelsAndGatewayTests(unittest.TestCase):
    def test_five_channels_independent_and_backpressure(self):
        bus = FiveChannelBus()
        q = bus.text.subscribe("s", max_queue=2)
        for i in range(10):
            bus.text.send("a", "discussion", "m%d" % i)
        self.assertEqual(bus.voice.stats()["seq"], 0)
        self.assertEqual(q.qsize(), 2)
        self.assertEqual(q.get_nowait()["payload"]["text"], "m8")

    def test_barge_in_and_vision_acl(self):
        bus = FiveChannelBus()
        bus.voice.speak("a", "hello world")
        ev = bus.voice.barge_in("h", transcript="stop")
        self.assertEqual(ev["payload"]["interrupted_speaker"], "a")
        bus.vision.authorize_source("h", "scr", "window", "w", ["a"])
        bus.vision.publish_frame_ref("h", "scr", 10, 10, "f" * 64)
        self.assertIsNotNone(bus.vision.read_latest_frame("a", "scr"))
        with self.assertRaises(PermissionError):
            bus.vision.read_latest_frame("b", "scr")
        with self.assertRaises(PermissionError):
            bus.vision.publish_frame_ref("a", "scr", 1, 1, "x")

    def test_mic_asr_binary_compiles_and_asr_source_marked(self):
        with tempfile.TemporaryDirectory() as cache:
            path = ensure_binary(Path(cache))
            self.assertTrue(path.is_file())
            # An interrupted signing step must not leave a reusable executable.
            path.write_bytes(b"broken")
            self.assertGreater(ensure_binary(Path(cache)).stat().st_size, 6)
        bus = FiveChannelBus()
        ev = bus.voice.ingest_asr_fragment(
            "h", 1, "hello from inject", 0, 500, is_final=True, source="text_inject",
        )
        self.assertEqual(ev["payload"]["source"], "text_inject")
        self.assertFalse(ev["payload"]["simulated"])

    def test_vdata_blocks_secrets_symlink_outside_root(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "root"
            root.mkdir()
            (root / "ok.py").write_text("print(1)")
            (root / ".env").write_text("K=1")
            (root / "link.py").symlink_to(root / "ok.py")
            outside = Path(d) / "out.py"
            outside.write_text("x")
            bus = FiveChannelBus(allowed_data_roots=[root])
            ref = bus.data.share_file_ref("a", root / "ok.py")
            self.assertTrue(ref["payload"]["shared_reference_only"])
            for bad in (root / ".env", root / "link.py", outside):
                with self.assertRaises(PermissionError):
                    bus.data.share_file_ref("a", bad)

    def test_plugin_gateway_fail_closed(self):
        gw = PluginGateway(DiskGuard(min_free_bytes=10 * 1024 ** 3, free_bytes_provider=lambda: 1))
        with self.assertRaises(PermissionError):
            gw.register_plugin({"schemaVersion": "vlens.plugin/0.0.2", "pluginID": "x", "version": "1",
                                "capabilities": ["shell.exec"], "requiresHeavyBuild": False}, lambda c, p: 1)
        gw.register_plugin({"schemaVersion": "vlens.plugin/0.0.2", "pluginID": "heavy", "version": "1",
                            "capabilities": ["tests.run_unittest"], "requiresHeavyBuild": True}, lambda c, p: {"ok": 1})
        with self.assertRaises(PermissionError):
            gw.invoke("a", ["project.read_status"], "heavy", "tests.run_unittest", {})
        with self.assertRaises(ResourceLimitError):
            gw.invoke("a", ["*"], "heavy", "tests.run_unittest", {})

    def test_project_reader_blocks_outside_and_secrets(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "a.txt").write_text("hi")
            (root / "credentials.json").write_text("{}")
            r = ProjectStatusReader([root])
            self.assertEqual(r.read_excerpt(root / "a.txt")["content"], "hi")
            with self.assertRaises(PermissionError):
                r.read_excerpt(root / "credentials.json")
            with self.assertRaises(PermissionError):
                r.read_excerpt("/etc/hosts")


class RealApplicationProcessTests(EngineBase):
    """A genuinely separate OS process joins as an *application* principal via the SDK.

    This proves the application-principal path only. It is NOT three-Agent acceptance."""

    def test_independent_process_handshake_task_and_cross_review(self):
        from Dialogue.sdk import launch_independent_app_process
        repo = Path(__file__).resolve().parents[1]
        app = self.engine.register_participant(
            self.admin, "application", "repo-inspector", "vlens.repo-inspector", "none",
            "app-session-1", voice("app"), ["project.read_status"], "mem:app")
        reviewer = self.agent("rev", "kimi")
        task = self.engine.delegate_task(self.admin, app["id"], "inspect repo status")
        out = launch_independent_app_process("Dialogue.sample_app_client", {
            "db_path": str(Path(self.tmp.name) / "d.sqlite3"), "token": app["token"],
            "secret": app["secret"], "challenge_nonce": app["challenge_nonce"],
            "repo_path": str(repo), "task_id": task["task_id"]}, cwd=repo)
        self.assertTrue(out["ok"])
        self.assertNotEqual(out["pid"], os.getpid())
        self.assertEqual(out["participant_id"], app["id"])
        self.engine.verify_submission(reviewer["token"], task["task_id"], out["artifact_sha256"],
                                      "accepted", {"exit_code": 0}, "re-ran independently")
        snap = self.engine.room_snapshot(self.admin)
        self.assertEqual([t["state"] for t in snap["tasks"]], ["accepted"])
        self.assertEqual({p["kind"] for p in snap["participants"]}, {"human", "agent", "application"})


if __name__ == "__main__":
    unittest.main()
