"""Comprehensive unit & integration tests for V-Lens Forge 0.0.4 (Sections 2–9)."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from Dialogue.resources import DiskGuard, ResourceLimitError
from Forge import FORGE_VERSION, PLUGIN_SCHEMA, PROTOCOL_VERSION, SDK_VERSION
from Forge.agent_factory import ForgeAgentDenied, ForgeAgentError, ForgeAgentFactory
from Forge.meeting_bridge import PersistentResolutionStore
from Forge.native_dev import ForgeNativeDevRuntime, TaskCheckpointStore
from Forge.plugin_forge import PluginForge, PluginForgeError, PluginSecurityError, static_security_scan
from Forge.sdk import ForgeSDKClient
from Forge.self_iteration import ControlledSelfIterationEngine, SelfIterationDenied
from Forge.storage import (
    ContentAddressedStore,
    IncrementalCodeIndex,
    ResourceBudgetManager,
    SharedDependencyRegistry,
    safe_resolve_under,
)
from Forge.team_orchestrator import AutonomousTeamOrchestrator, DelegationDAG


class ForgeStorageTests(unittest.TestCase):
    def test_cas_dedup_integrity_and_quota(self):
        with tempfile.TemporaryDirectory() as td:
            cas = ContentAddressedStore(Path(td) / "cas", max_object_bytes=1024, quota_bytes=2048)
            r1 = cas.put_bytes(b"hello forge")
            self.assertFalse(r1["deduplicated"])
            r2 = cas.put_bytes(b"hello forge")
            self.assertTrue(r2["deduplicated"])
            self.assertEqual(cas.get_bytes(r1["sha256"]), b"hello forge")
            with self.assertRaises(ResourceLimitError):
                cas.put_bytes(b"x" * 2048)

    def test_incremental_code_index_and_shared_deps(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "repo"
            root.mkdir()
            (root / "app.py").write_text("class Engine:\n    def run(self):\n        return 1\n", encoding="utf-8")
            (root / ".env").write_text("SECRET=1\n", encoding="utf-8")
            idx = IncrementalCodeIndex(Path(td) / "idx.sqlite3")
            try:
                s1 = idx.index_repo(root)
                self.assertEqual(s1["added"], 1)
                self.assertEqual(s1["total_indexed"], 1)  # .env skipped
                s2 = idx.index_repo(root)
                self.assertEqual(s2["added"], 0)
                self.assertEqual(s2["unchanged"], 1)
                self.assertTrue(s2["incremental"])
                hits = idx.query_symbols(root, keyword="Engine")
                self.assertEqual(len(hits), 1)
                self.assertIn("Engine", hits[0]["symbols"])
            finally:
                idx.close()
            deps = SharedDependencyRegistry()
            snap = deps.snapshot()
            self.assertTrue(all(v["copied_into_sandbox"] is False for v in snap.values()))

    def test_multi_resource_budget_and_depth_caps(self):
        bm = ResourceBudgetManager(max_concurrent_agents=2, max_delegation_depth=2, max_tokens_total=1000)
        bm.allocate_agent_budget("a1", tokens=600, remote_calls=2, cpu_seconds=10.0)
        bm.allocate_agent_budget("a2", tokens=600, remote_calls=2, cpu_seconds=10.0)
        bm.acquire_agent_slot("a1")
        bm.acquire_agent_slot("a2")
        with self.assertRaises(ResourceLimitError):
            bm.acquire_agent_slot("a3")
        bm.release_agent_slot("a2")
        bm.consume("a1", tokens=500, remote_calls=1, cpu_seconds=2.0)
        with self.assertRaises(ResourceLimitError):
            bm.consume("a1", tokens=200)  # exceeds agent limit 600
        with self.assertRaises(ResourceLimitError):
            bm.check_delegation_depth(3)

    def test_safe_resolve_blocks_traversal(self):
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaises(PermissionError):
                safe_resolve_under(Path(td), "../escape.txt")


class ForgeAgentFactoryTests(unittest.TestCase):
    def test_full_lifecycle_memory_queue_and_anti_recursion(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = root / "ws"
            ws.mkdir()
            bm = ResourceBudgetManager(max_delegation_depth=2)
            factory = ForgeAgentFactory(root / "agents.sqlite3", root / "mem", budget_manager=bm, max_depth=2)
            try:
                chief = factory.spawn_agent("ent-1", "chief-a", "chief", ws, preferred_backend="vlens-native")
                self.assertTrue(chief["comm_address"].startswith("vlens://agent/ent-1/"))
                self.assertTrue(Path(chief["memory_path"]).is_file())

                # Distinct backend anti-impersonation check
                with self.assertRaises(ForgeAgentDenied):
                    factory.spawn_agent(
                        "ent-1", "fake-clone", "developer", ws,
                        preferred_backend="vlens-native", require_distinct_backends=True,
                    )

                # Subordinate spawn depth 1 -> depth 2 -> depth 3 blocked!
                sub1 = factory.spawn_agent(
                    "ent-1", "lead-dev", "developer", ws, preferred_backend="codex",
                    parent_agent_id=chief["agent_id"], tool_permissions=["team.spawn", "filesystem.read"],
                )
                self.assertEqual(sub1["depth"], 1)
                sub2 = factory.spawn_agent(
                    "ent-1", "sub-tester", "tester", ws, preferred_backend="kimi",
                    parent_agent_id=sub1["agent_id"],
                )
                self.assertEqual(sub2["depth"], 2)
                # depth 2 had team.spawn stripped; even if attempted depth 3 is denied
                with self.assertRaises(ForgeAgentDenied):
                    factory.spawn_agent(
                        "ent-1", "too-deep", "auditor", ws, preferred_backend="deepseek",
                        parent_agent_id=sub2["agent_id"],
                    )

                # Memory + task queue + lifecycle pause/resume/archive/revoke
                factory.append_memory(sub1["agent_id"], "note", "implemented module")
                self.assertEqual(len(factory.read_memory(sub1["agent_id"])["entries"]), 1)
                q = factory.enqueue_agent_task(sub1["agent_id"], "t-1", "build module")
                factory.update_queue_item(q["queue_item_id"], "completed", result={"ok": True})
                self.assertEqual(factory.get_agent_queue(sub1["agent_id"])[0]["state"], "completed")

                self.assertEqual(factory.pause_agent(sub1["agent_id"])["state"], "paused")
                self.assertEqual(factory.resume_agent(sub1["agent_id"])["state"], "active")
                self.assertEqual(factory.archive_agent(sub1["agent_id"])["state"], "archived")
                self.assertEqual(factory.revoke_agent(sub1["agent_id"])["state"], "revoked")
                with self.assertRaises(ForgeAgentDenied):
                    factory.append_memory(sub1["agent_id"], "note", "should fail")

                # Privilege escalation rejected at spawn
                with self.assertRaises(ForgeAgentDenied):
                    factory.spawn_agent(
                        "ent-1", "evil", "developer", ws, preferred_backend="vlens-native",
                        tool_permissions=["governance.modify"],
                    )
            finally:
                factory.close()


class ForgeNativeDevTests(unittest.TestCase):
    def test_git_branch_diff_rollback_auto_repair_and_checkpoint(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "repo"
            cas = ContentAddressedStore(root / "cas")
            idx = IncrementalCodeIndex(root / "idx.sqlite3")
            cps = TaskCheckpointStore(root / "cps")
            rt = ForgeNativeDevRuntime(repo, code_index=idx, cas=cas, checkpoints=cps)
            try:
                rt.git_init()
                rt.git_create_branch("feat/calc")
                # Intentionally write buggy code to prove real error analysis + auto-repair!
                rt.write_file("calc.py", "def add(a, b):\n    return a - b\n")
                rt.write_file(
                    "test_calc.py",
                    "import unittest\nfrom calc import add\n"
                    "class T(unittest.TestCase):\n"
                    "    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n",
                )
                c1 = rt.git_commit("feat: buggy add")
                self.assertTrue(c1["committed"])

                def fix_cb(diag, attempt):
                    self.assertEqual(diag["error_kind"], "assertion_failure")
                    rt.patch_file("calc.py", "return a - b", "return a + b")
                    return {"applied": True, "attempt": attempt}

                loop = rt.auto_repair_loop(fix_cb, test_pattern="test_calc.py", max_attempts=2, task_id="tsk-calc")
                self.assertTrue(loop["successful"])
                self.assertTrue(loop["repaired"])
                self.assertIsNotNone(cps.load("tsk-calc"))

                c2 = rt.git_commit("fix: add operator")
                self.assertTrue(c2["committed"])
                diff = rt.git_diff("HEAD~1", "HEAD")
                self.assertIn("a + b", diff["diff_excerpt"])

                # Rollback to HEAD~1 restores buggy code, then verify non-allowlisted command blocked
                rb = rt.git_rollback("HEAD~1")
                self.assertTrue(rb["successful"])
                self.assertIn("a - b", rt.read_file("calc.py")["content"])
                with self.assertRaises(PermissionError):
                    rt.exec_command(["rm", "-rf", "/"])
            finally:
                idx.close()


class ForgePluginAndSelfIterationTests(unittest.TestCase):
    def test_plugin_forge_security_sandbox_and_rollback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            pf = PluginForge(root / "p.sqlite3", root / "plugins")
            try:
                manifest_v1 = {
                    "schemaVersion": PLUGIN_SCHEMA,
                    "pluginID": "demo.adder",
                    "version": "0.1.0",
                    "kind": "skill",
                    "entrypoint": "run",
                    "permissions": ["math.compute"],
                    "dependencies": ["stdlib:json"],
                }
                src_v1 = "def run(payload):\n    return {'sum': payload['a'] + payload['b'], 'v': 1}\n"
                tst_v1 = (
                    "import unittest\nfrom plugin import run\n"
                    "class T(unittest.TestCase):\n"
                    "    def test_sum(self):\n        self.assertEqual(run({'a': 2, 'b': 3})['sum'], 5)\n"
                )
                pf.author_plugin("agt-1", ["plugin.forge"], manifest_v1, src_v1, tst_v1)
                # Cannot execute before verify_and_enable
                with self.assertRaises(PluginSecurityError):
                    pf.execute_plugin_sandboxed("demo.adder", {"a": 1, "b": 2}, caller_agent_id="agt-2")

                ver1 = pf.verify_and_enable("demo.adder", "0.1.0", verifier_agent_id="agt-aud")
                self.assertEqual(ver1["state"], "enabled")
                res1 = pf.execute_plugin_sandboxed("demo.adder", {"a": 10, "b": 5}, caller_agent_id="agt-2")
                self.assertEqual(res1["result"], {"sum": 15, "v": 1})

                # Malicious plugin blocked by AST static security scan
                bad_manifest = dict(manifest_v1, version="0.2.0")
                pf.author_plugin("agt-1", ["plugin.forge"], bad_manifest, "import os\ndef run(p): os.system('id')\n", tst_v1)
                with self.assertRaises(PluginSecurityError):
                    pf.verify_and_enable("demo.adder", "0.2.0")

                # Good v0.2.1 then rollback to v0.1.0
                m2 = dict(manifest_v1, version="0.2.1")
                src_v2 = "def run(payload):\n    return {'sum': payload['a'] + payload['b'], 'v': 2}\n"
                pf.author_plugin("agt-1", ["plugin.forge"], m2, src_v2, tst_v1)
                pf.verify_and_enable("demo.adder", "0.2.1", verifier_agent_id="agt-aud")
                self.assertEqual(
                    pf.execute_plugin_sandboxed("demo.adder", {"a": 1, "b": 2}, caller_agent_id="agt-2")["result"]["v"],
                    2,
                )
                rb = pf.rollback_plugin("demo.adder")
                self.assertEqual(rb["active_version"], "0.1.0")
                self.assertEqual(
                    pf.execute_plugin_sandboxed("demo.adder", {"a": 1, "b": 2}, caller_agent_id="agt-2")["result"]["v"],
                    1,
                )
            finally:
                pf.close()

    def test_controlled_self_iteration_forbids_escalation_and_self_approval(self):
        with tempfile.TemporaryDirectory() as td:
            eng = ControlledSelfIterationEngine(Path(td) / "iter.sqlite3")
            try:
                f = eng.record_failure("agt-dev", "tsk-1", "assertion_failure", "edge failed", "a" * 64)
                # Governance escalation blocked
                with self.assertRaises(SelfIterationDenied):
                    eng.propose_optimization("agt-dev", f["failure_id"], "skill_prompt", {"tool_permissions": ["*"]})
                with self.assertRaises(SelfIterationDenied):
                    eng.propose_optimization("agt-dev", f["failure_id"], "workflow_template", {"note": "disable security"})

                prop = eng.propose_optimization("agt-dev", f["failure_id"], "error_playbook", {"step": "check empty input"})
                # Self-approval blocked
                with self.assertRaises(SelfIterationDenied):
                    eng.test_and_activate(prop["proposal_id"], "agt-dev", lambda p: True)
                # Independent verifier passes
                act = eng.test_and_activate(prop["proposal_id"], "agt-aud", lambda p: "step" in p)
                self.assertEqual(act["state"], "active")
            finally:
                eng.close()


class ForgeTeamAndSDKTests(unittest.TestCase):
    def test_autonomous_team_parallel_dag_rework_retire_and_sdk_boundary(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = root / "ws"
            ws.mkdir()
            factory = ForgeAgentFactory(root / "a.sqlite3", root / "m")
            pf = PluginForge(root / "p.sqlite3", root / "pl")
            try:
                sdk = ForgeSDKClient(
                    entity_id="ent-app", factory=factory, plugin_forge=pf,
                    runtime_mode="host-bridge", vos_ipc_verified=False,
                )
                mat = sdk.capability_matrix()
                self.assertEqual(mat["active_runtime_mode"], "host-bridge")
                self.assertIn("vos_native", mat["boundaries"])
                self.assertIn("host_bridge", mat["boundaries"])
                self.assertIn("unimplemented_in_vos", mat["boundaries"])

                chief = sdk.spawn_agent("app-chief", "chief", ws, preferred_backend="vlens-native")
                team = sdk.spawn_team(
                    chief["agent_id"], ws, "Build CLI + plugin",
                    include_plugin=True,
                    backend_overrides={r: "vlens-native" for r in ("architect", "developer", "tester", "auditor", "plugin_dev")},
                )
                self.assertTrue({"architect", "developer", "tester", "auditor", "plugin_dev"} <= set(team["members"].keys()))

                dag = DelegationDAG(max_depth=3)
                t1 = dag.add_task("arch", "architect", "spec", assignee_agent_id=team["members"]["architect"]["agent_id"], delegator_agent_id=chief["agent_id"], depth=1)
                t2 = dag.add_task("dev", "developer", "code", assignee_agent_id=team["members"]["developer"]["agent_id"], delegator_agent_id=chief["agent_id"], depends_on=[t1["task_id"]], depth=2)
                t3 = dag.add_task("plug", "plugin_dev", "plugin", assignee_agent_id=team["members"]["plugin_dev"]["agent_id"], delegator_agent_id=chief["agent_id"], depends_on=[t1["task_id"]], depth=2)

                attempts = {"dev": 0}
                def run_dev(_t):
                    attempts["dev"] += 1
                    return {"ok": True, "attempt": attempts["dev"]}

                # First verification rejects, forcing real rework on second attempt!
                def ver_dev(_t, res):
                    return {"accepted": res["attempt"] >= 2, "reason": "needs_rework" if res["attempt"] < 2 else "ok"}

                orch = AutonomousTeamOrchestrator(factory)
                out = orch.execute_dag(
                    dag,
                    {t1["task_id"]: lambda _t: {"ok": True}, t2["task_id"]: run_dev, t3["task_id"]: lambda _t: {"ok": True}},
                    verifiers={t2["task_id"]: (team["members"]["auditor"]["agent_id"], ver_dev)},
                    max_rework=2,
                )
                self.assertTrue(out["all_succeeded"])
                self.assertEqual(attempts["dev"], 2)

                ret = orch.retire_team(team)
                self.assertEqual(len(ret["archived"]), len(team["members"]))
                self.assertTrue(all(x["state"] == "archived" for x in ret["archived"]))
            finally:
                pf.close()
                factory.close()


if __name__ == "__main__":
    unittest.main()
