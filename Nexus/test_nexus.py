"""Comprehensive unit & integration tests for V-Lens Nexus 0.0.5.

Covers:
- Unified Nexus Plugin Hub across all 7 plugin kinds + Forge AST/sandbox + update/rollback/uninstall
- Permission isolation (cross-app, AURUM IV hard boundary)
- Function Subtraction delegation (EntityPluginRuntime -> NexusPluginHub, Entity.native_dev -> ForgeNativeDevRuntime)
- Application Subjectization (vlens, vmail, medcore real subjects + specialist teams + AURUM IV block)
- 6-VM Orchestration Center: routing, minimal-upload guard, task idempotency, disconnect recovery,
  resource quota enforcement, failure rollback, and strict execution_layer classification
- Prometheus V-Audit SHA-256 tamper detection, V-Task idempotency, and independent auditor separation
"""
from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from Dialogue.meeting_engine import DialogueEngine
from Dialogue.resources import DiskGuard, ResourceLimitError
from Entity.native_dev import NativeDevRuntime
from Entity.plugins import EntityPluginRuntime
from Entity.registry import EntityRegistry
from Forge import PLUGIN_SCHEMA as FORGE_PLUGIN_SCHEMA
from Forge.agent_factory import ForgeAgentFactory
from Forge.native_dev import ForgeNativeDevRuntime
from Forge.plugin_forge import PluginForge
from Forge.storage import ContentAddressedStore, ResourceBudgetManager
from Forge.team_orchestrator import AutonomousTeamOrchestrator
from Nexus import EXECUTION_LAYERS, NEXUS_VERSION
from Nexus.app_subjects import ApplicationSubjectManager
from Nexus.prometheus_loop import VAuditChain, VTaskLedger, _independent_isolated_audit
from Nexus.registry import NEXUS_PLUGIN_KINDS, NexusPermissionError, NexusPluginHub
from Nexus.vm_orchestrator import (
    MAX_SINGLE_UPLOAD_BYTES,
    NexusVMOrchestrator,
    VMNodeOfflineError,
    VMQuotaExceededError,
)


class _MockSixVMTransport:
    """Deterministic loopback mock for Codex Network Center (127.0.0.1:17941) unit tests."""

    def __init__(self, *, fail_first_poll: bool = False):
        self.fail_first_poll = fail_first_poll
        self.poll_calls = 0
        self.submit_calls = 0
        self.cancelled_ids: list[str] = []
        self.tasks: dict[str, dict] = {}

    def __call__(self, path: str, *, body: bytes | None = None, content_type: str | None = None, timeout: float = 15.0) -> dict:
        if path == "/api/hub/status":
            return {
                "can_approve": True,
                "windows_worker": {"online": False, "error": "stopped"},
                "linux_nodes": [
                    {"id": "ubuntu", "online": True, "platform": "linux", "address": "192.168.64.3", "tools": ["/usr/bin/python3", "/usr/bin/pytest"]},
                    {"id": "fedora", "online": True, "platform": "linux", "address": "192.168.64.4", "tools": ["/usr/bin/gcc", "/usr/bin/make"]},
                    {"id": "arch", "online": False, "platform": "linux", "error": "stopped"},
                ],
                "task_counts": {"total": len(self.tasks)},
            }
        if path.startswith("/api/hub/upload?"):
            raw = body or b""
            return {"name": "uploaded.py", "sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}
        if path == "/api/hub/tasks":
            self.submit_calls += 1
            data = json.loads((body or b"{}").decode("utf-8"))
            tid = f"hub-task-{self.submit_calls}"
            self.tasks[tid] = {"id": tid, "status": "pending", "target": data["target"], "exit_code": None, "output": ""}
            return {"id": tid, "status": "pending"}
        if path == "/api/hub/approve":
            data = json.loads((body or b"{}").decode("utf-8"))
            tid = data["id"]
            self.tasks[tid]["status"] = "queued"
            return {"ok": True, "id": tid}
        if path == "/api/hub/cancel":
            data = json.loads((body or b"{}").decode("utf-8"))
            tid = data["id"]
            self.cancelled_ids.append(tid)
            self.tasks[tid]["status"] = "cancelled"
            return {"ok": True, "id": tid, "status": "cancelled"}
        if path.startswith("/api/hub/task?id="):
            tid = path.split("id=", 1)[1]
            self.poll_calls += 1
            if self.fail_first_poll and self.poll_calls == 1:
                raise TimeoutError("simulated transient disconnect")
            t = self.tasks[tid]
            if t["status"] in {"queued", "running"}:
                t["status"] = "completed"
                t["exit_code"] = 0
                t["output"] = "[VM_HOST] ubuntu-desktop Linux 7.0.0 aarch64\nOK"
            return {"task": dict(t)}
        raise RuntimeError(f"Unhandled mock path: {path}")


class TestNexus005(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="nexus-test-")
        self.root = Path(self.tmp.name)
        self.disk = DiskGuard()
        self.dialogue = DialogueEngine(self.root / "dialogue.db")
        self.entities = EntityRegistry(self.root / "entities.db", audit_path=self.root / "ent-audit.jsonl", disk_guard=self.disk)
        self.cas = ContentAddressedStore(self.root / "cas", disk_guard=self.disk)
        self.budgets = ResourceBudgetManager(disk_guard=self.disk)
        self.pforge = PluginForge(self.root / "pforge.db", self.root / "pforge-store", cas=self.cas, disk_guard=self.disk)
        self.hub = NexusPluginHub(self.root / "nexus.db", self.root / "nexus-store", plugin_forge=self.pforge, disk_guard=self.disk)
        self.factory = ForgeAgentFactory(self.root / "agents.db", self.root / "memories", budget_manager=self.budgets, disk_guard=self.disk)
        self.teams = AutonomousTeamOrchestrator(self.factory)
        self.apps = ApplicationSubjectManager(self.entities, self.factory, self.hub, orchestrator=self.teams)

    def tearDown(self) -> None:
        self.hub.close()
        self.pforge.close()
        self.factory.close()
        self.entities.close()
        self.dialogue.close()
        self.tmp.cleanup()

    def test_01_all_seven_plugin_kinds_lifecycle_and_rollback(self) -> None:
        self.assertEqual(NEXUS_VERSION, "0.0.5")
        self.assertEqual(len(NEXUS_PLUGIN_KINDS), 7)
        for kind in sorted(NEXUS_PLUGIN_KINDS):
            pid = f"test.{kind}"
            self.hub.register_service_plugin(
                plugin_id=pid, version="0.1.0", kind=kind,
                capabilities=[f"cap.{kind}"], permissions=[f"cap.{kind}"],
                provider_app_id="vlens", author_agent_id="vlens.chief",
                runtime_mode="host_bridge",
                handler=lambda cap, params, k=kind: {"kind": k, "v": "0.1.0"},
            )
            self.hub.authorize_app("vlens", pid, [f"cap.{kind}"])
            res = self.hub.invoke(
                caller_app_id="vlens", caller_agent_id="vlens.chief",
                plugin_id=pid, capability=f"cap.{kind}", payload={},
            )
            self.assertEqual(res["result"]["kind"], kind)

        # Update to 0.2.0 and rollback to 0.1.0
        self.hub.register_service_plugin(
            plugin_id="test.custom", version="0.2.0", kind="custom",
            capabilities=["cap.custom"], permissions=["cap.custom"],
            provider_app_id="vlens", author_agent_id="vlens.chief",
            runtime_mode="host_bridge",
            handler=lambda cap, params: {"kind": "custom", "v": "0.2.0"},
        )
        r2 = self.hub.invoke(caller_app_id="vlens", caller_agent_id="vlens.chief", plugin_id="test.custom", capability="cap.custom")
        self.assertEqual(r2["result"]["v"], "0.2.0")
        rb = self.hub.rollback("test.custom", reason="rollback_test")
        self.assertEqual(rb["active_version"], "0.1.0")
        r1 = self.hub.invoke(caller_app_id="vlens", caller_agent_id="vlens.chief", plugin_id="test.custom", capability="cap.custom")
        self.assertEqual(r1["result"]["v"], "0.1.0")
        self.hub.uninstall("test.custom")
        self.assertEqual(self.hub.discover(capability="cap.custom"), [])

    def test_02_forged_plugin_ast_guard_and_sandbox_invoke(self) -> None:
        bad_manifest = {
            "schemaVersion": FORGE_PLUGIN_SCHEMA,
            "pluginID": "bad.exec",
            "version": "0.1.0",
            "kind": "skill",
            "permissions": ["skill.execute"],
            "dependencies": [],
            "entrypoint": "run",
        }
        with self.assertRaises(Exception):
            self.hub.register_forged_plugin(
                author_agent_id="vlens.plugin_dev",
                author_permissions=["plugin.forge"],
                verifier_agent_id="vlens.auditor",
                provider_app_id="vlens",
                manifest=bad_manifest,
                source_code="import subprocess\ndef run(p): return subprocess.check_output(['id']).decode()\n",
                test_code="import unittest, plugin_mod\nclass T(unittest.TestCase):\n def test_x(self): self.assertTrue(True)\n",
                capabilities=["bad.run"],
            )

        good_manifest = {
            "schemaVersion": FORGE_PLUGIN_SCHEMA,
            "pluginID": "vmail.counter",
            "version": "0.1.0",
            "kind": "skill",
            "permissions": ["skill.execute", "data.transform"],
            "dependencies": [],
            "entrypoint": "count_items",
        }
        self.hub.register_forged_plugin(
            author_agent_id="vlens.plugin_dev",
            author_permissions=["plugin.forge"],
            verifier_agent_id="vlens.auditor",
            provider_app_id="vlens",
            manifest=good_manifest,
            source_code="def count_items(payload):\n    items = payload.get('items') or []\n    return {'count': len(items)}\n",
            test_code=(
                "import unittest, plugin\n"
                "class T(unittest.TestCase):\n"
                "    def test_count(self):\n"
                "        self.assertEqual(plugin.count_items({'items': [1, 2, 3]})['count'], 3)\n"
            ),
            capabilities=["vmail.count"],
        )
        req = self.hub.request_install("vmail.counter", "0.1.0", "vmail", "vmail.chief", "missing counter plugin")
        self.hub.approve_install(req["request_id"], approver="user.owner")
        out = self.hub.invoke(
            caller_app_id="vmail", caller_agent_id="vmail.chief",
            plugin_id="vmail.counter", capability="vmail.count", payload={"items": ["a", "b"]},
        )
        self.assertEqual(out["result"]["count"], 2)

    def test_03_permission_isolation_and_aurum_iv_boundary(self) -> None:
        self.hub.register_service_plugin(
            plugin_id="vmail.private_reader", version="0.1.0", kind="api_adapter",
            capabilities=["vmail.read"], permissions=["vmail.read"],
            provider_app_id="vmail", author_agent_id="vmail.chief",
            runtime_mode="host_bridge", handler=lambda c, p: {"secret": "ok"},
        )
        self.hub.authorize_app("vmail", "vmail.private_reader", ["vmail.read"])
        with self.assertRaises(NexusPermissionError):
            self.hub.invoke(caller_app_id="medcore", caller_agent_id="medcore.chief", plugin_id="vmail.private_reader", capability="vmail.read")
        with self.assertRaises(NexusPermissionError):
            self.hub.authorize_app("aurum-iv", "vmail.private_reader", ["vmail.read"])
        with self.assertRaises(NexusPermissionError):
            self.hub.authorize_app("aurum_iv", "vmail.private_reader", ["vmail.read"])
        with self.assertRaises(NexusPermissionError):
            self.apps.register_application("aurum-iv", workspace_ref=self.root)

    def test_04_function_subtraction_delegation(self) -> None:
        ndr = NativeDevRuntime(self.root, self.root / "sbx", disk_guard=self.disk)
        self.assertIsInstance(ndr._forge_rt, ForgeNativeDevRuntime)

        subj = self.apps.register_application("vlens", workspace_ref=self.root, preferred_backend="vlens-native")
        ent_id = subj["entity_id"]
        chief = self.entities.spawn_agent(
            ent_id, "vlens-entity-mgr", "management", "vlens-native", "gpt-oss-20b:latest",
            "sess-vlens-mgr", str(self.root / "mem"), ["docs.summarize"],
        )
        rt = EntityPluginRuntime(self.entities, disk_guard=self.disk, nexus_hub=self.hub)
        manifest = {
            "schemaVersion": "vlens.plugin/0.0.3",
            "pluginID": "docs.helper",
            "version": "0.1.0",
            "kind": "skills",
            "capabilities": ["docs.summarize"],
            "requiresHeavyBuild": False,
        }
        rt.register(ent_id, "docs.helper", "skills", manifest, lambda c, p: {"summary": "ok"})
        res = rt.invoke(ent_id, chief["agent_id"], "docs.helper", "docs.summarize", {})
        self.assertEqual(res.get("delegated_via"), "nexus_plugin_hub")
        self.assertEqual(res["result"]["summary"], "ok")

    def test_05_app_subjects_and_specialist_teams(self) -> None:
        vmail = self.apps.register_application("vmail", workspace_ref=self.root, preferred_backend="vlens-native")
        vlens = self.apps.register_application("vlens", workspace_ref=self.root, preferred_backend="vlens-native")
        medcore = self.apps.register_application("medcore", workspace_ref=self.root, preferred_backend="vlens-native")
        self.assertEqual(vmail["app_id"], "vmail")
        self.assertEqual(vlens["app_id"], "vlens")
        self.assertEqual(medcore["app_id"], "medcore")

        team = self.apps.spawn_app_team("vlens", self.root, "Build mailtriage package", include_plugin=True)
        self.assertGreaterEqual(len(team["members"]), 4)
        self.assertNotEqual(team["members"]["developer"]["agent_id"], team["members"]["auditor"]["agent_id"])

    def test_06_vm_routing_idempotency_disconnect_recovery_quota_rollback(self) -> None:
        transport = _MockSixVMTransport(fail_first_poll=True)
        vm = NexusVMOrchestrator(
            self.root / "vm.db",
            max_dispatches_per_app=2,
            transport_override=transport,
        )
        try:
            n_py = vm.select_target_node(required_tools=["python3"], target_platform="linux", prefer_vm=True)
            self.assertEqual(n_py["node"], "ubuntu")
            self.assertEqual(n_py["execution_layer"], "vm_execution")
            n_cc = vm.select_target_node(required_tools=["gcc"], target_platform="linux", prefer_vm=True)
            self.assertEqual(n_cc["node"], "fedora")

            with self.assertRaises(VMNodeOfflineError):
                vm.select_target_node(target_platform="windows", prefer_vm=True, allow_host_fallback=False)

            with self.assertRaises(ResourceLimitError):
                vm.upload_minimal_files({"huge.bin": b"x" * (MAX_SINGLE_UPLOAD_BYTES + 1)})
            with self.assertRaises(ValueError):
                vm.upload_minimal_files({"../escape.py": b"print(1)"})

            d1 = vm.dispatch_task(
                app_id="vlens", idempotency_key="idem-1",
                command="python3 -m unittest", files={"t.py": b"print(1)"},
                required_tools=["python3"], target_platform="linux",
                prefer_vm=True, wait=False,
            )
            self.assertEqual(transport.submit_calls, 1)
            rec_disc = vm.recover_dispatch(d1["dispatch_id"], timeout=0.05, poll_interval=0.06)
            self.assertEqual(rec_disc["status"], "disconnected")
            rec_ok = vm.recover_dispatch(d1["dispatch_id"], timeout=2.0, poll_interval=0.05)
            self.assertEqual(rec_ok["status"], "completed")
            self.assertEqual(rec_ok["exit_code"], 0)
            self.assertEqual(transport.submit_calls, 1)

            d1_dup = vm.dispatch_task(
                app_id="vlens", idempotency_key="idem-1",
                command="python3 -m unittest", required_tools=["python3"],
            )
            self.assertTrue(d1_dup["idempotent_replay"])
            self.assertEqual(d1_dup["dispatch_id"], d1["dispatch_id"])
            self.assertEqual(transport.submit_calls, 1)

            d2 = vm.dispatch_task(
                app_id="vlens", idempotency_key="idem-2",
                command="python3 -c 'print(2)'", required_tools=["python3"],
                wait=False,
            )
            with self.assertRaises(VMQuotaExceededError):
                vm.dispatch_task(
                    app_id="vlens", idempotency_key="idem-3",
                    command="python3 -c 'print(3)'", required_tools=["python3"],
                    wait=False,
                )
            rb = vm.rollback_dispatch(d2["dispatch_id"], reason="test_failure_rollback")
            self.assertEqual(rb["status"], "rolled_back")
            self.assertIn(d2["hub_task_id"], transport.cancelled_ids)
        finally:
            vm.close()

    def test_07_vaudit_tamper_detection_vtask_and_auditor_separation(self) -> None:
        vaudit = VAuditChain(self.root / "vaudit.db")
        vtasks = VTaskLedger(self.root / "vtasks.db")
        try:
            self.assertEqual(EXECUTION_LAYERS, frozenset({"host_bridge", "vm_execution", "vos_system_service", "baremetal_native"}))
            e1 = vaudit.record(actor="a", app_id="vlens", action="step1", execution_layer="host_bridge", payload={"x": 1})
            e2 = vaudit.record(actor="b", app_id="vlens", action="step2", execution_layer="vm_execution", payload={"x": 2})
            self.assertFalse(e1["immutable"])
            self.assertEqual(e2["prev_hash"], e1["event_hash"])
            self.assertTrue(vaudit.verify_chain()["valid"])

            with vaudit.db:
                vaudit.db.execute("UPDATE audit_events SET payload_json='{\"x\":999}' WHERE seq=1")
            self.assertFalse(vaudit.verify_chain()["valid"])

            t1 = vtasks.create_task(
                idempotency_key="vt-1", meeting_id="m1",
                requester_app="vmail", executor_app="vlens",
                title="T", requirement="R",
            )
            t2 = vtasks.create_task(
                idempotency_key="vt-1", meeting_id="m1",
                requester_app="vmail", executor_app="vlens",
                title="T", requirement="R",
            )
            self.assertTrue(t2["idempotent_replay"])
            self.assertEqual(t1["vtask_id"], t2["vtask_id"])

            with self.assertRaises(PermissionError):
                _independent_isolated_audit(
                    sandbox_repo=self.root,
                    developer_agent_id="same.agent",
                    auditor_agent_id="same.agent",
                    developer_backend="b1",
                    auditor_backend="b2",
                    vm_receipt={},
                    forged_plugin_receipt={},
                    existing_plugin_receipt={},
                    audit_chain_status={"valid": True},
                )
        finally:
            vaudit.close()
            vtasks.close()


if __name__ == "__main__":
    unittest.main()
