"""Comprehensive Verification Suite for V-LENS 0.0.6 — CONGRESSUS (Chapters 4–21)."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from Congressus.bridge_sba import BridgeClosedError, BridgePolicyViolationError, VeltrixBridgeSBA
from Congressus.federation_domains import CongressusDomainManager, DomainIsolationError
from Congressus.orchestrator import run_congressus_joint_acceptance
from Congressus.passport_hub import (
    BudgetExhaustedError,
    CongressusPassportMarketHub,
    PassportCopyImpersonationError,
)
from Dialogue.resources import ResourceLimitError
from Nexus.registry import NexusPermissionError, NexusPluginHub
from Nexus.vm_orchestrator import NexusVMOrchestrator


def _make_mock_hub_transport():
    tasks = {}
    cancelled = []

    def transport(path: str, *, body=None, content_type=None, timeout=15.0):
        if path == "/api/hub/status":
            return {
                "can_approve": True,
                "windows_worker": {"online": False},
                "linux_nodes": [
                    {"id": "ubuntu", "online": True, "platform": "linux", "address": "192.168.64.3", "tools": ["/usr/bin/python3", "/usr/bin/git"]},
                    {"id": "fedora", "online": True, "platform": "linux", "address": "192.168.64.4", "tools": ["/usr/bin/gcc", "/usr/bin/make", "/usr/bin/python3"]},
                ],
            }
        if path.startswith("/api/hub/upload"):
            import hashlib
            return {"name": path.split("name=")[-1], "sha256": hashlib.sha256(body or b"").hexdigest()}
        if path == "/api/hub/tasks":
            req = json.loads((body or b"{}").decode("utf-8"))
            tid = f"ht-{len(tasks) + 1}"
            fail = "FORCE_FAIL" in req.get("text", "")
            tasks[tid] = {
                "id": tid,
                "status": "failed" if fail else "completed",
                "exit_code": 1 if fail else 0,
                "output": f"[MOCK_VM:{req.get('target')}] ran: {req.get('text', '')[:120]}",
                "artifacts": [],
            }
            return {"id": tid}
        if path == "/api/hub/approve":
            return {"ok": True}
        if path.startswith("/api/hub/task?id="):
            tid = path.split("id=")[-1]
            return {"task": tasks[tid]}
        if path == "/api/hub/cancel":
            req = json.loads((body or b"{}").decode("utf-8"))
            cancelled.append(req["id"])
            return {"ok": True, "cancelled": req["id"]}
        raise RuntimeError(f"Unhandled mock path: {path}")

    return transport, cancelled


class TestCongressusSuite(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="congressus_test_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ---- Chapter 4: 7-State NexusPluginHub Lifecycle, Bridge Boundary & Budget ----
    def test_01_nexus_plugin_hub_7_state_lifecycle_and_bridge_boundary(self):
        hub = NexusPluginHub(self.tmp / "nexus.db", self.tmp / "plugins")
        try:
            gate_open = {"open": True}

            def bridge_checker(plugin_id: str, kind: str, caller_app: str) -> None:
                if not gate_open["open"]:
                    raise NexusPermissionError(f"Bridge SBA closed for external plugin {plugin_id}")

            hub.set_bridge_policy_checker(bridge_checker)
            reg = hub.register_service_plugin(
                plugin_id="ext-mcp-search",
                version="1.0.0",
                kind="mcp_server",
                capabilities=["search.query"],
                permissions=["net.bridge"],
                provider_app_id="v-lens",
                author_agent_id="bot-1",
                handler=lambda cap, p: {"hits": [p.get("q")]},
                auto_install=False,
            )
            self.assertEqual(reg["lifecycle_state"], "REGISTERED")

            req = hub.request_install("ext-mcp-search", "1.0.0", "v-mail", "agent-1", "need search")
            self.assertEqual(req["lifecycle_state"], "APPROVAL_PENDING")

            app = hub.approve_install(req["request_id"], "human:alice", grant_capabilities=["search.query"])
            self.assertEqual(app["lifecycle_state"], "ACTIVE")

            hub.set_plugin_budget("ext-mcp-search", max_calls=2, budget_id="local:plug:1")
            r1 = hub.invoke(caller_app_id="v-mail", caller_agent_id="agent-1", plugin_id="ext-mcp-search", capability="search.query", payload={"q": "rsfa"})
            self.assertEqual(r1["result"]["hits"], ["rsfa"])

            # Closing Bridge blocks external plugin immediately
            gate_open["open"] = False
            with self.assertRaises(NexusPermissionError):
                hub.invoke(caller_app_id="v-mail", caller_agent_id="agent-1", plugin_id="ext-mcp-search", capability="search.query", payload={"q": "blocked"})
            gate_open["open"] = True

            # Suspend blocks invocation; resume restores
            hub.suspend_plugin("ext-mcp-search", actor="human:alice", reason="audit_pause")
            with self.assertRaises(NexusPermissionError):
                hub.invoke(caller_app_id="v-mail", caller_agent_id="agent-1", plugin_id="ext-mcp-search", capability="search.query", payload={"q": "paused"})
            hub.resume_plugin("ext-mcp-search", actor="human:alice")

            # 2nd call succeeds, 3rd hits per-plugin budget cap
            hub.invoke(caller_app_id="v-mail", caller_agent_id="agent-1", plugin_id="ext-mcp-search", capability="search.query", payload={"q": "second"})
            with self.assertRaises(ResourceLimitError):
                hub.invoke(caller_app_id="v-mail", caller_agent_id="agent-1", plugin_id="ext-mcp-search", capability="search.query", payload={"q": "third"})

            un = hub.uninstall("ext-mcp-search", actor="human:alice")
            self.assertEqual(un["lifecycle_state"], "UNINSTALLED")
            states = [h["to_state"] for h in hub.lifecycle_history("ext-mcp-search")]
            for required in ("REGISTERED", "APPROVAL_PENDING", "INSTALLED", "AUTHORIZED", "ACTIVE", "SUSPENDED", "UNINSTALLED"):
                self.assertIn(required, states)
        finally:
            hub.close()

    # ---- Chapters 9 & 10: RSFA Domains, Private Child Privacy, Budget Ceiling & Recursion Limit ----
    def test_02_rsfa_domains_privacy_budget_ceiling_and_recursion_limit(self):
        dm = CongressusDomainManager(self.tmp / "domains.db")
        try:
            pub = dm.create_public_federation_domain(
                operator_id="op:alice", display_name="Public Root", domain_label="public-root", budget_limit=1000
            )
            priv = dm.create_private_subdomain(
                parent_domain_id=pub["domain_id"], creator_id="op:alice",
                display_name="Secret Research", domain_label="secret-lab",
                allowed_members=["researcher:bob"], budget_limit=300,
            )
            dm.write_domain_record(priv["domain_id"], "researcher:bob", {"secret": 42})
            # Parent owner CANNOT read private child!
            with self.assertRaises(DomainIsolationError):
                dm.read_domain_records(priv["domain_id"], "op:alice")
            self.assertEqual(len(dm.read_domain_records(priv["domain_id"], "researcher:bob")), 1)

            # Task sub-domain requires domain.create capability
            mtg = dm.create_meeting_domain(
                parent_domain_id=pub["domain_id"], meeting_id="mtg-1", creator_id="op:alice",
                display_name="Mtg 1", budget_limit=400,
            )
            with self.assertRaises(DomainIsolationError):
                dm.create_task_subdomain(
                    parent_domain_id=mtg["domain_id"], task_kind="development", display_name="NoCap",
                    creator_id="bot:nocap", creator_capabilities=["code.develop"],
                    budget_limit=100, members=["bot:nocap"], tool_scope=["forge"],
                )
            # Budget cannot exceed parent remaining budget
            with self.assertRaises(DomainIsolationError):
                dm.create_task_subdomain(
                    parent_domain_id=mtg["domain_id"], task_kind="development", display_name="TooExpensive",
                    creator_id="bot:cap", creator_capabilities=["domain.create"],
                    budget_limit=500, members=["bot:cap"], tool_scope=["forge"],
                )
            # Max recursion depth guard (mtg depth=1 -> d2 -> d3 -> d4 blocked!)
            d2 = dm.create_task_subdomain(
                parent_domain_id=mtg["domain_id"], task_kind="architecture", display_name="L2",
                creator_id="bot:cap", creator_capabilities=["domain.create"],
                budget_limit=200, members=["bot:cap"], tool_scope=["spec"],
            )
            d3 = dm.create_task_subdomain(
                parent_domain_id=d2["domain_id"], task_kind="development", display_name="L3",
                creator_id="bot:cap", creator_capabilities=["domain.create"],
                budget_limit=100, members=["bot:cap"], tool_scope=["code"],
            )
            with self.assertRaises(DomainIsolationError):
                dm.create_task_subdomain(
                    parent_domain_id=d3["domain_id"], task_kind="testing", display_name="L4-TooDeep",
                    creator_id="bot:cap", creator_capabilities=["domain.create"],
                    budget_limit=50, members=["bot:cap"], tool_scope=["test"],
                )
        finally:
            dm.close()

    # ---- Chapters 11, 12 & 13: Bridge SBA 12 Gate Controls, SSH Host-Key Pinning & Cross-VM DAG ----
    def test_03_bridge_sba_12_controls_ssh_pinning_and_cross_vm_dag(self):
        transport, _ = _make_mock_hub_transport()
        vm = NexusVMOrchestrator(self.tmp / "vm.db", transport_override=transport)
        bridge = VeltrixBridgeSBA(self.tmp / "bridge.db", vm)
        try:
            # SSH host-key fingerprint pinning blocks DHCP IP hijack!
            v1 = vm.verify_ssh_host_key("ubuntu", "192.168.64.3", observed_fingerprint="SHA256:aaaa1111")
            self.assertTrue(v1["verified"])
            # Same host key after DHCP IP move is allowed
            v2 = vm.verify_ssh_host_key("ubuntu", "192.168.64.9", observed_fingerprint="SHA256:aaaa1111")
            self.assertEqual(v2["ip"], "192.168.64.9")
            # Different host key at IP is BLOCKED
            with self.assertRaises(PermissionError):
                vm.verify_ssh_host_key("ubuntu", "192.168.64.9", observed_fingerprint="SHA256:evil9999")

            # Cross-VM DAG: Fedora compile -> Ubuntu test
            dag_ok = vm.execute_dag(
                app_id="v-lens",
                dag_id="dag-build-test",
                stages=[
                    {"stage_id": "compile", "preferred_node": "fedora", "required_tools": ["gcc"], "command": "gcc --version"},
                    {"stage_id": "test", "depends_on": ["compile"], "preferred_node": "ubuntu", "required_tools": ["python3"], "command": "python3 -V"},
                ],
            )
            self.assertTrue(dag_ok["ok"])
            self.assertEqual(dag_ok["execution_order"], ["compile", "test"])

            # Cross-VM DAG failure rolls back earlier stage
            dag_fail = vm.execute_dag(
                app_id="v-lens",
                dag_id="dag-rollback",
                stages=[
                    {"stage_id": "compile", "preferred_node": "fedora", "command": "echo ok"},
                    {"stage_id": "test", "depends_on": ["compile"], "preferred_node": "ubuntu", "command": "FORCE_FAIL"},
                ],
            )
            self.assertFalse(dag_fail["ok"])
            self.assertEqual(dag_fail["failed_stage"], "test")
            self.assertIn("compile", dag_fail["rolled_back_stages"])

            # Bridge SBA Gate Modes (readonly, data_in, data_out, pause, resume, temp_grant, fault_isolate, close)
            bridge.register_outer_endpoint(endpoint_id="ep-u", kind="vm", node_name="ubuntu", address="192.168.64.3")
            tun = bridge.open_tunnel(
                domain_id="dom-1", inner_principal="chair:alice", outer_endpoint_id="ep-u",
                allowed_capabilities=["vm.exec"], data_scope="scope-a", budget_id="b-1", mode="readonly",
            )
            with self.assertRaises(BridgePolicyViolationError):
                bridge.dispatch_vm_task(
                    tunnel_id=tun["tunnel_id"], tunnel_credential=tun["tunnel_credential"],
                    task_id="t-ro", capability="vm.exec", command="echo hi", operation_kind="write",
                )
            bridge.set_gate_control(tun["tunnel_id"], actor="chair:alice", action="pause")
            with self.assertRaises(BridgeClosedError):
                bridge.dispatch_vm_task(
                    tunnel_id=tun["tunnel_id"], tunnel_credential=tun["tunnel_credential"],
                    task_id="t-paused", capability="vm.exec", command="echo hi", operation_kind="read",
                )
            bridge.set_gate_control(tun["tunnel_id"], actor="chair:alice", action="resume")
            bridge.set_gate_control(tun["tunnel_id"], actor="chair:alice", action="bidirectional")
            ok_d = bridge.dispatch_vm_task(
                tunnel_id=tun["tunnel_id"], tunnel_credential=tun["tunnel_credential"],
                task_id="t-ok", capability="vm.exec", command="echo hi",
            )
            self.assertEqual(ok_d["vm_dispatch"]["status"], "completed")
            # Close revokes creds and blocks reconnect
            bridge.set_gate_control(tun["tunnel_id"], actor="chair:alice", action="close")
            with self.assertRaises(BridgeClosedError):
                bridge.set_gate_control(tun["tunnel_id"], actor="chair:alice", action="open")
            self.assertTrue(bridge.verify_audit_chain()["ok"])
        finally:
            bridge.close()
            vm.close()

    # ---- Chapters 5, 6, 7, 8, 14, 15, 18, 20, 21: Full 18-Step Acceptance + AURUM Isolation ----
    def test_04_full_18_step_joint_acceptance_and_aurum_isolation(self):
        transport, _ = _make_mock_hub_transport()
        report = run_congressus_joint_acceptance(
            self.tmp / "acceptance",
            use_ollama=False,
            require_live_vm=False,
            vm_transport_override=transport,
        )
        self.assertTrue(report["ok"], json.dumps(report, indent=2, default=str))
        self.assertEqual(report["steps_passed"], 18)
        self.assertEqual(report["steps_total"], 18)
        self.assertEqual(report["live_market"], 0)
        self.assertFalse(report["simulated_results"])
        self.assertTrue(report["aurum_hard_isolation"]["ok"])
        self.assertEqual(report["aurum_hard_isolation"]["passed"], 6)
        self.assertTrue(report["v_audit"]["ok"])
        self.assertFalse(report["v_audit"]["immutable"])
        self.assertTrue(Path(report["report_path"]).is_file())


if __name__ == "__main__":
    unittest.main(verbosity=2)
