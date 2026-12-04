"""Entity 0.0.3 unit tests.

Synthetic adapters here exercise LOGIC only. Real multi-adapter collab acceptance
requires EntityMeetingHost.run() with ≥3 ready headless adapters — see docs/entity.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Dialogue.resources import DiskGuard, ResourceLimitError
from Entity.adapters import collect_joint_status, load_adapter
from Entity.agent_factory import AgentFactory
from Entity.native_dev import NativeDevRuntime
from Entity.plugins import EntityPluginRuntime, builtin_filesystem_plugin
from Entity.registry import EntityConflict, EntityDenied, EntityRegistry
from Entity.remote_collab import ENTITY_SANDBOX_ROOT, ensure_git_sandbox
from Entity.sdk import EntitySDKClient
from Entity import PROTOCOL_VERSION, SDK_VERSION, PLUGIN_SCHEMA


class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.ws = base / "ws"
        self.mem = base / "mem"
        self.ws.mkdir()
        self.mem.mkdir()
        (self.ws / "README.md").write_text("# demo\n", encoding="utf-8")
        self.reg = EntityRegistry(base / "e.sqlite3", audit_path=base / "a.jsonl",
                                  disk_guard=DiskGuard(check_path=str(base)))
        self.addCleanup(self.reg.close)

    def _entity(self, name="app.demo"):
        return self.reg.register_entity(
            name, "application", {"can_meet": True}, self.ws, self.mem,
            "config://demo", plugin_allowlist=["filesystem", "cli", "custom", "*"],
        )

    def test_unique_entity_and_agent_isolation(self):
        ent = self._entity()
        a1 = self.reg.spawn_agent(
            ent["entity_id"], "primary", "general", "codex", "m-codex",
            "sess-1", "mem:1", ["filesystem.read"], require_distinct_adapters=True,
        )
        with self.assertRaises(EntityDenied):
            self.reg.spawn_agent(
                ent["entity_id"], "dup", "dev", "codex", "m2",
                "sess-2", "mem:2", ["filesystem.read"],
            )
        a2 = self.reg.spawn_agent(
            ent["entity_id"], "dev", "dev", "deepseek", "m-ds",
            "sess-3", "mem:3", ["filesystem.read"], parent_agent_id=a1["agent_id"],
        )
        self.assertEqual(a2["parent_agent_id"], a1["agent_id"])
        with self.assertRaises(EntityConflict):
            self._entity()  # duplicate name

    def test_task_queue_claim_complete_and_cross_delegate(self):
        e1 = self._entity("app.a")
        e2 = self.reg.register_entity(
            "app.b", "application", {}, self.ws, self.mem, "config://b",
            plugin_allowlist=["*"],
        )
        agent = self.reg.spawn_agent(
            e2["entity_id"], "worker", "dev", "kimi", "mk",
            "s-k", "mem:k", ["cli.run_unittest"], require_distinct_adapters=False,
        )
        task = self.reg.cross_entity_delegate(
            e1["entity_id"], e2["entity_id"], "build sandbox hello",
        )
        claimed = self.reg.claim_task(e2["entity_id"], agent["agent_id"], task["task_id"])
        self.assertEqual(claimed["state"], "running")
        done = self.reg.complete_task(
            e2["entity_id"], agent["agent_id"], task["task_id"],
            {"exit_code": 0}, "a" * 64,
        )
        self.assertEqual(done["state"], "submitted")

    def test_plugin_allowlist_enforced(self):
        ent = self.reg.register_entity(
            "app.strict", "application", {}, self.ws, self.mem, "config://s",
            plugin_allowlist=["filesystem"],
        )
        with self.assertRaises(EntityDenied):
            self.reg.register_plugin(ent["entity_id"], "p1", "browser", {"x": 1})
        ok = self.reg.register_plugin(ent["entity_id"], "p1", "filesystem", {"x": 1})
        self.assertEqual(ok["status"], "registered")


class NativeDevAndPluginTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.ws = self.base / "ws"
        self.sand = self.base / "sand"
        self.ws.mkdir()
        self.sand.mkdir()
        (self.ws / "README.md").write_text("ws\n", encoding="utf-8")
        self.disk = DiskGuard(check_path=str(self.base))
        self.reg = EntityRegistry(self.base / "e.sqlite3", disk_guard=self.disk)
        self.addCleanup(self.reg.close)

    def test_real_sandbox_unittest_not_text_only(self):
        dev = NativeDevRuntime(self.ws, self.sand, disk_guard=self.disk)
        impl = "def add(a,b):\n    return a+b\n"
        test = (
            "import unittest\nfrom addmod import add\n"
            "class T(unittest.TestCase):\n"
            "    def test_add(self):\n"
            "        self.assertEqual(add(1,2), 3)\n"
            "if __name__=='__main__':\n    unittest.main()\n"
        )
        dev.stage_file("addmod.py", impl)
        # Wrong name first — expect failure (proves real runner).
        bad = NativeDevRuntime(self.ws, self.sand, disk_guard=self.disk)
        bad.stage_file("addmod.py", "def add(a,b):\n    return a-b\n")
        bad.stage_file("test_addmod.py", test)
        fail = bad.run_unittest(pattern="test_addmod.py")
        self.assertNotEqual(fail["exit_code"], 0)
        # Fix and verify.
        ok = dev.develop_and_verify("addmod.py", impl, test_pattern="test_addmod.py")
        # test file still present from earlier stage
        self.assertTrue(ok["successful"], ok["receipt"]["output_tail"][-500:])
        self.assertFalse(ok["receipt"].get("simulated", False))

    def test_plugin_self_test_then_invoke(self):
        mem = self.base / "mem"
        mem.mkdir(exist_ok=True)
        ent = self.reg.register_entity(
            "app.p", "application", {}, self.ws, mem,
            "config://p", plugin_allowlist=["*"],
        )
        agent = self.reg.spawn_agent(
            ent["entity_id"], "a", "dev", "codex", "m", "s1", "mem:1",
            ["filesystem.write_authorized", "cli.run_unittest"],
            require_distinct_adapters=False,
        )
        runtime = EntityPluginRuntime(self.reg, disk_guard=self.disk)
        manifest, handler = builtin_filesystem_plugin(self.sand)
        rec = runtime.self_test_and_register(
            ent["entity_id"], agent["agent_id"], manifest["pluginID"], "filesystem",
            manifest, handler, test_fn=lambda: True,
        )
        self.assertEqual(rec["registered"]["status"], "registered")
        out = runtime.invoke(
            ent["entity_id"], agent["agent_id"], "builtin.filesystem",
            "filesystem.write_authorized",
            {"relative_path": "note.txt", "content": "hello-entity"},
        )
        self.assertEqual(out["result"]["bytes"], len(b"hello-entity"))
        self.assertTrue((self.sand / "note.txt").is_file())


class AdapterAndFactoryTests(unittest.TestCase):
    def test_adapters_report_real_availability(self):
        status = collect_joint_status(DiskGuard(check_path="/System/Volumes/Data"))
        self.assertIn("vlens", status)
        self.assertIn("medcore", status)
        for name, report in status.items():
            self.assertIn("simulated", report)
            self.assertFalse(report["simulated"])
            if name == "vlens":
                self.assertTrue(report.get("available"))
                self.assertTrue(report.get("modules", {}).get("Entity"))

    def test_factory_understands_workspace(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        ws = ROOT  # real ScreenLens workspace ref — no clone
        mem = base / "mem"
        mem.mkdir()
        reg = EntityRegistry(base / "e.sqlite3", disk_guard=DiskGuard(check_path=str(base)))
        self.addCleanup(reg.close)
        ent = reg.register_entity(
            "app.vlens", "application", {"can_develop": True}, ws, mem,
            "config://vlens", plugin_allowlist=["*"],
        )
        factory = AgentFactory(reg)
        profile = factory.understand_application(ent["entity_id"])
        self.assertEqual(profile["name"], "app.vlens")
        self.assertGreaterEqual(len(profile["excerpts"]), 1)
        spawned = factory.generate_app_agent(
            ent["entity_id"], "deepseek", require_distinct_adapters=False,
        )
        self.assertEqual(spawned["agent"]["adapter"], "deepseek")
        self.assertIn("application_understanding", spawned)


class SDKClientTests(unittest.TestCase):
    def test_sdk_versions(self):
        self.assertEqual(PROTOCOL_VERSION, "vlens/0.0.3")
        self.assertEqual(SDK_VERSION, "vlens-entity-sdk/0.0.3")
        self.assertEqual(PLUGIN_SCHEMA, "vlens.plugin/0.0.3")


class DiskGuardRegression(unittest.TestCase):
    def test_forbidden_dependency_dirs_blocked(self):
        with self.assertRaises(ResourceLimitError):
            DiskGuard.assert_no_duplicate_repo_copy("sandbox/node_modules/pkg")


class RemoteSandboxTests(unittest.TestCase):
    def test_ensure_git_sandbox_under_write_root(self):
        name = f"unit-{os.getpid()}"
        path = ensure_git_sandbox(ENTITY_SANDBOX_ROOT / name)
        self.addCleanup(lambda: __import__("shutil").rmtree(path, ignore_errors=True))
        self.assertTrue((path / ".git").is_dir())
        self.assertTrue(str(path).startswith(str(ENTITY_SANDBOX_ROOT.resolve())))


if __name__ == "__main__":
    unittest.main()
