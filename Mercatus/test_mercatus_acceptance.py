"""Chapter 16 Mandatory Acceptance Scenario — local bot market End-to-End Test.

Executes every single mandatory requirement end-to-end with ZERO mocks:
1. Real compiled Rust `local-budget` double-entry integer ledger (`live_market_enabled = false`).
2. Registers 3 distinct independent Bots AND hard-rejects a 4th prompt-only fake bot.
3. Hires the 3 Bots with Self-Funded, User-Funded, and Budgeted modes respectively.
4. Issues 3 independent Ed25519 V-Agent Passports via V-ID + local-budget native passports.
5. Admits ALL 3 Market Bots + 1 preserved Plugin Entity + 1 Human Host into the SAME V-Lens meeting.
6. Binds distinct applications/plugins & least-privilege tools to each Bot (and proves unauthorized
   tool access, wildcard permission, cross-hirer context leakage, bot-hiring-bot, and AURUM IV are blocked).
7. Proves 3 real independent OS subprocesses (3 distinct PIDs, isolated workspaces, real local
   Ollama inference (default `gpt-oss-20b:latest`, override via VLENS_TEST_OLLAMA_MODEL) with real token telemetry + real sandboxed plugin tools).
8. Forms meeting resolution -> user-authorized task creation -> Bots execute real tasks & return SHA-256 artifacts.
9. Real-time local-budget metering across distinct funding sources & distinct model-level rate cards.
10. Triggers budget exhaustion on Budgeted Bot -> verifies safe inference stop + saved checkpoint + no auto-top-up.
11. Revokes one Bot's meeting passport -> verifies immediate meeting access denial while base V-ID remains intact.
12. Tests cross-node V-Federation Treaty Bot collaboration + AURUM IV firewall.
13. Ends meeting -> atomic local-budget settlement & unspent budget refund + conservation & SHA-256 audit verification.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FED_ROOT = Path("/Users/dangzihao/Veltrix-Mercatus/veltrix-federation")
for _sub in ("identity", "treaty", "genesis", "core"):
    _p = str(FED_ROOT / _sub)
    if _p not in sys.path:
        sys.path.insert(0, _p)

from Mercatus.bot_market_bridge import VLensMercatusOrchestrator  # noqa: E402
from Mercatus.plugin_binding import PluginBindingError  # noqa: E402
from Mercatus.local_budget import LocalBudgetError  # noqa: E402
from veltrix_identity.agent_passport import PassportError, VAgentPassportAuthority  # noqa: E402
from veltrix_treaty.mercatus_federation import (  # noqa: E402
    BotFederationTreaty,
    FederatedBotBridge,
    FederationBotError,
)


class TestWorkerTelemetry(unittest.TestCase):
    def test_missing_counts_are_not_billable(self):
        from Mercatus.bot_worker import _call_local_ollama

        with patch("Mercatus.bot_worker.urllib.request.urlopen") as call:
            call.return_value.__enter__.return_value.read.return_value = b'{"response":"ok"}'
            with self.assertRaisesRegex(ValueError, "token counts"):
                _call_local_ollama("fixture", "question")


class TestLocalBudgetChapter16Acceptance(unittest.TestCase):
    def test_chapter16_full_mandatory_acceptance_scenario(self) -> None:
        with tempfile.TemporaryDirectory(prefix="local_budget_c16_") as tmp:
            orch = VLensMercatusOrchestrator(tmp, node_id="vos-node-alpha")
            try:
                # 0. Verify experimental economy boundary (live_market = 0) & 4 markets
                init_st = orch.budget.status()
                self.assertFalse(init_st["live_market_enabled"])
                self.assertEqual(init_st["market_count"], 4)
                self.assertTrue(init_st["conservation_ok"])

                # 1. Hard-reject prompt-only role template masquerading as independent Bot
                with self.assertRaises(LocalBudgetError) as prompt_err:
                    orch.register_catalog_bot(
                        agent_id="fake_prompt_role",
                        vendor_id="vendor_alpha",
                        vendor_acct=3,
                        role="fake",
                        version="0.1.0",
                        models="gpt-oss-20b",
                        exec_env="prompt_only",
                        tools="none",
                        plugins="none",
                        base_units=1,
                        capabilities=["reasoning"],
                        independent=True,
                    )
                self.assertEqual(prompt_err.exception.error, "prompt_only_template_forbidden_as_bot")

                # Register 3 genuine independent Bots with distinct capabilities
                orch.register_catalog_bot(
                    agent_id="bot_architect",
                    vendor_id="vendor_alpha",
                    vendor_acct=3,
                    role="Systems Architect",
                    version="1.2.0",
                    models="gpt-oss-20b",
                    exec_env="subprocess",
                    tools="ast_scan,schema_check",
                    plugins="code_lens",
                    base_units=10,
                    capabilities=["reasoning", "code_audit"],
                )
                orch.register_catalog_bot(
                    agent_id="bot_security",
                    vendor_id="vendor_beta",
                    vendor_acct=4,
                    role="Security Auditor",
                    version="1.1.0",
                    models="gpt-oss-20b",
                    exec_env="subprocess",
                    tools="policy_audit,hash_verify",
                    plugins="sec_lens",
                    base_units=12,
                    capabilities=["reasoning", "security_audit"],
                )
                orch.register_catalog_bot(
                    agent_id="bot_treasury",
                    vendor_id="vendor_gamma",
                    vendor_acct=5,
                    role="Resource Economist",
                    version="1.0.5",
                    models="gpt-oss-20b,reasoning-pro-v1",
                    exec_env="subprocess",
                    tools="cost_model,quota_plan",
                    plugins="ops_lens",
                    base_units=15,
                    capabilities=["reasoning", "budget_planning"],
                )

                # In-meeting Bot Market search & filter
                sec_hits = orch.search_bot_market(capability="security_audit")
                self.assertEqual([h["agent_id"] for h in sec_hits], ["bot_security"])

                # Register sandboxed plugin tools (and prove AURUM IV plugin registration is blocked)
                with self.assertRaises(PluginBindingError):
                    orch.binder.register_plugin_tool("aurum_iv_mail", "read_private", lambda a, c: {})

                orch.binder.register_plugin_tool(
                    "code_lens", "ast_scan", lambda a, c: (c.setdefault("scans", []).append(a["target"]), {"scanned": a["target"], "nodes": 42})[1]
                )
                orch.binder.register_plugin_tool("code_lens", "write_repo", lambda a, c: {"wrote": True})
                orch.binder.register_plugin_tool(
                    "sec_lens", "policy_audit", lambda a, c: (c.setdefault("audits", []).append("ok"), {"rules": len(a["rules"]), "violations": 0})[1]
                )
                orch.binder.register_plugin_tool(
                    "ops_lens", "cost_model", lambda a, c: {"sum_units": sum(a["units"]), "mode": "integer"}
                )

                # 2. Create V-Lens meeting (Channel 1: Human Host Alice)
                room = orch.create_meeting("local bot market Chapter 16 Mandatory Acceptance", host_name="Alice")

                # 3. Preserve original Plugin Entity channel (Channel 3: Plugin Entity)
                pe = orch.join_plugin_entity_channel("V-Mail-PluginEntity")
                self.assertTrue(pe["entity"]["entity_id"].startswith("ent-"))

                # 4. Hire 3 Bots with Self-Funded, User-Funded, and Budgeted modes + issue 3 Passports
                #    + bind distinct least-privilege plugins + admit into SAME V-Lens meeting (Channel 2)
                # The metering fixtures keep their fixed test tariffs regardless of local model.
                model_tag = os.environ.get("VLENS_TEST_OLLAMA_MODEL", "gpt-oss-20b:latest")
                s_self = orch.hire_authorize_and_invite_bot(
                    model_tag=model_tag,
                    agent_id="bot_architect",
                    hirer_acct=2,
                    hirer_label="alice",
                    org_id="veltrix_org",
                    hire_mode="single_meeting",
                    funding_mode="self_funded",
                    budget_cap=1000,
                    per_task_cap=500,
                    plugin_id="code_lens",
                    allowed_tools=["ast_scan"],  # Note: write_repo NOT granted!
                    plugin_scope_mask=0b0001,
                )
                s_user = orch.hire_authorize_and_invite_bot(
                    model_tag=model_tag,
                    agent_id="bot_security",
                    hirer_acct=2,
                    hirer_label="alice",
                    org_id="veltrix_org",
                    hire_mode="single_task",
                    funding_mode="user_funded",
                    budget_cap=1000,
                    per_task_cap=500,
                    plugin_id="sec_lens",
                    allowed_tools=["policy_audit"],
                    plugin_scope_mask=0b0010,
                )
                # Tight cap of 65 units so second high-tier call triggers real budget exhaustion!
                s_budget = orch.hire_authorize_and_invite_bot(
                    model_tag=model_tag,
                    agent_id="bot_treasury",
                    hirer_acct=2,
                    hirer_label="alice",
                    org_id="veltrix_org",
                    hire_mode="app_plugin",
                    funding_mode="budgeted",
                    budget_cap=65,
                    per_task_cap=65,
                    plugin_id="ops_lens",
                    allowed_tools=["cost_model"],
                    plugin_scope_mask=0b0100,
                )

                # Verify 3 truly independent OS subprocesses (3 distinct PIDs + 3 distinct workspaces)
                pids = {s_self.pid, s_user.pid, s_budget.pid}
                self.assertEqual(len(pids), 3, f"expected 3 distinct OS PIDs, got {pids}")
                self.assertEqual(len({s_self.workspace, s_user.workspace, s_budget.workspace}), 3)

                # Verify unauthorized plugin tool is denied (least-privilege)
                with self.assertRaises(PluginBindingError) as tool_deny:
                    orch.bot_invoke_plugin_tool("bot_architect", "code_lens", "write_repo", {}, idem="deny-w")
                self.assertEqual(tool_deny.exception.code, "tool_permission_denied")

                # Verify Bot cannot hire another Bot
                with self.assertRaises(LocalBudgetError) as bot_hire_deny:
                    orch.budget.hire_bot(
                        hirer=2,
                        agent_id="bot_security",
                        meeting=room["room_id"][:24],
                        hire_mode="single_task",
                        funding="budgeted",
                        cap=100,
                        per_task_cap=100,
                        idem="illegal-bot-hire",
                        actor_bot=True,
                    )
                self.assertEqual(bot_hire_deny.exception.error, "privilege_escalation_or_forbidden_action")

                # 5. Each Bot executes REAL local Ollama inference + authorized plugin tool!
                sp1 = orch.bot_speak_with_real_inference(
                    "bot_architect",
                    "Confirm your independent PID and propose 1 check for integer ledger conservation.",
                    idem="inf-arch-1",
                )
                sp2 = orch.bot_speak_with_real_inference(
                    "bot_security",
                    "Confirm your independent PID and state 1 rule for V-Agent Passport security.",
                    idem="inf-sec-1",
                )
                sp3 = orch.bot_speak_with_real_inference(
                    "bot_treasury",
                    "Confirm your independent PID and state 1 rule for stopping on budget exhaustion.",
                    idem="inf-tres-1",
                )
                for sp in (sp1, sp2, sp3):
                    self.assertTrue(sp["metrics"]["real_local_model"])
                    self.assertEqual(sp["metrics"]["model"], model_tag)
                    self.assertGreater(sp["metrics"]["input_tokens"], 0)
                    self.assertGreater(sp["metrics"]["output_tokens"], 0)
                    self.assertTrue(len(sp["reply"]) > 0)

                # Authorized plugin tool invocations succeed inside isolated contexts
                t1 = orch.bot_invoke_plugin_tool(
                    "bot_architect", "code_lens", "ast_scan", {"target": "local-budget-note"}, idem="tool-1"
                )
                t2 = orch.bot_invoke_plugin_tool(
                    "bot_security", "sec_lens", "policy_audit", {"rules": ["no_float", "no_aurum"]}, idem="tool-2"
                )
                t3 = orch.bot_invoke_plugin_tool(
                    "bot_treasury", "ops_lens", "cost_model", {"units": [12, 36, 5]}, idem="tool-3"
                )
                self.assertEqual(t1["tool_output"]["result"]["nodes"], 42)
                self.assertEqual(t2["tool_output"]["result"]["violations"], 0)
                self.assertEqual(t3["tool_output"]["result"]["sum_units"], 53)

                # Cross-hirer context isolation check: reusing bot_architect for Bob gets a completely empty context!
                bob_bind = orch.binder.bind_bot(
                    plugin_id="code_lens",
                    agent_id="bot_architect",
                    contract_id=s_self.contract_id,
                    allowed_tools=["ast_scan"],
                    user_id="bob_other_hirer",
                    org_id="other_org",
                    meeting_id="mtg-bob-99",
                    long_term=False,
                )
                self.assertNotEqual(bob_bind.context_key, s_self.plugin_binding.context_key)
                self.assertEqual(orch.binder.read_context_keys(bob_bind.binding_id), [])

                # 6. Meeting resolution -> User-authorized tasks executed by independent Bots returning SHA-256 artifacts
                task1 = orch.authorize_and_execute_task(
                    agent_id="bot_architect",
                    title="Verify Mercatus Crate Manifest Checksums",
                    instruction="Compute SHA-256 digests for core Mercatus artifacts.",
                    data={"task_kind": "audit_checksum", "items": [["mercatus", "v1"], ["passport", "v1"]]},
                    idem="task-arch-1",
                )
                self.assertEqual(task1["artifact"]["computed"]["verified_count"], 2)

                task2 = orch.authorize_and_execute_task(
                    agent_id="bot_security",
                    title="Audit Mercatus Security Rules",
                    instruction="Verify zero AURUM IV or secret leakage markers in active rules.",
                    data={"task_kind": "policy_check", "rules": ["live_market=0", "ed25519_passport"]},
                    idem="task-sec-1",
                )
                self.assertTrue(task2["artifact"]["computed"]["compliant"])

                # 7. Simulate budget exhaustion on Budgeted Bot (bot_treasury, cap=65) using higher-tier rate card
                #    First call consumes 55 units (1000 in + 1000 out + tool) -> leaves <= 10 units;
                #    Next inference exceeds remaining cap -> BudgetExhausted + safe stop + saved checkpoint!
                with self.assertRaises(LocalBudgetError) as exh:
                    orch.authorize_and_execute_task(
                        agent_id="bot_treasury",
                        title="Heavy Reasoning Forecast Exceeding Cap",
                        instruction="Attempt reasoning task exceeding remaining budget cap.",
                        data={
                            "task_kind": "budget_forecast",
                            "unit_costs": [10, 20, 30],
                            "meter_in_tokens": 2000,
                            "meter_out_tokens": 2000,
                        },
                        rate_vendor="auth-vendor-a",
                        rate_model="reasoning-pro-v1",
                        idem="task-tres-exceed",
                    )
                self.assertEqual(exh.exception.error, "agent_budget_exhausted_inference_stopped")
                self.assertTrue(s_budget.halted)
                cp_file = s_budget.workspace / "checkpoint.json"
                self.assertTrue(cp_file.exists())
                cp_data = json.loads(cp_file.read_text(encoding="utf-8"))
                self.assertEqual(cp_data["reason"], "budget_exhausted")

                # Verify halted Bot refuses any further inference requests and cannot self-top-up!
                with self.assertRaises(LocalBudgetError):
                    orch.bot_speak_with_real_inference("bot_treasury", "Should be blocked", idem="inf-blocked")
                with self.assertRaises(LocalBudgetError) as topup_deny:
                    orch.budget.topup(approver=2, budget_id=s_budget.budget_id, extra=500, idem="auto-top", actor_bot=True)
                self.assertEqual(topup_deny.exception.error, "privilege_escalation_or_forbidden_action")

                # 8. Revoke bot_security's meeting passport mid-meeting -> immediate denial while base V-ID stays intact!
                rev_info = orch.revoke_bot_passport("bot_security")
                self.assertTrue(rev_info["base_identity_intact"])
                with self.assertRaises(PassportError) as rev_block:
                    orch.bot_speak_with_real_inference("bot_security", "Should fail after revocation", idem="inf-revoked")
                self.assertEqual(rev_block.exception.code, "passport_revoked")

                # 9. Cross-node V-Federation Bot collaboration + AURUM IV firewall verification
                node_b_auth = VAgentPassportAuthority("vos-node-beta")
                bridge_b = FederatedBotBridge("vos-node-beta", node_b_auth)
                bridge_b.register_treaty(
                    BotFederationTreaty(
                        treaty_id="treaty-vlens-mercatus",
                        node_a="vos-node-alpha",
                        node_b="vos-node-beta",
                        node_a_issuer_pub_b64=orch.vid.issuer_pub_b64,
                        node_b_issuer_pub_b64=node_b_auth.issuer_pub_b64,
                        allowed_capabilities=("code_audit",),
                    )
                )
                fed_out = bridge_b.dispatch_cross_node_task(
                    passport=s_self.vid_passport,
                    target_namespace="vlens.cross_node.review",
                    required_capability="code_audit",
                    payload={"artifact_sha256": task1["artifact"]["artifact_sha256"]},
                    executor=lambda p: {"remote_verified": True, "sha256": p["artifact_sha256"]},
                )
                self.assertTrue(fed_out["ok"])
                with self.assertRaises(FederationBotError) as aurum_block:
                    bridge_b.dispatch_cross_node_task(
                        passport=s_self.vid_passport,
                        target_namespace="aurum_iv.private_comm",
                        required_capability="code_audit",
                        payload={"read": "secret"},
                        executor=lambda p: p,
                    )
                self.assertEqual(aurum_block.exception.code, "aurum_iv_isolation_blocked")

                # 10. Original Plugin Entity channel still active & able to speak in the same meeting!
                orch.dialogue.raise_hand(pe["dialogue"]["token"], reason="plugin_entity_summary")
                orch.dialogue.grant_floor(room["admin_token"], pe["dialogue"]["id"])
                orch.dialogue.publish_event(
                    pe["dialogue"]["token"],
                    "V-Text",
                    "utterance",
                    {"text": "Plugin Entity channel active and preserved."},
                    request_id="pe-summary-1",
                )

                # 11. End meeting -> settle all 3 contracts, refund unspent budgets, verify conservation & audit!
                end_report = orch.end_meeting_and_settle()
                final_budget = end_report["budget_final_status"]
                self.assertFalse(final_budget["live_market_enabled"])
                self.assertTrue(final_budget["conservation_ok"])
                self.assertTrue(final_budget["audit_ok"])
                self.assertEqual(final_budget["hirer_frozen"], 0)
                self.assertEqual(final_budget["vendor_alpha_frozen"], 0)
                # All 3 funding sources separately metered & non-zero!
                self.assertGreater(final_budget["self_funded_spent"], 0)
                self.assertGreater(final_budget["user_funded_spent"], 0)
                self.assertGreater(final_budget["budgeted_spent"], 0)
                # Base identities of all 3 Bots remain intact after meeting end!
                for aid in ("bot_architect", "bot_security", "bot_treasury"):
                    self.assertIsNotNone(orch.vid.get_agent_identity(aid))

                print(
                    "\n[CHAPTER 16 ACCEPTANCE PASS]",
                    json.dumps(
                        {
                            "pids": sorted(pids),
                            "self_funded_spent": final_budget["self_funded_spent"],
                            "user_funded_spent": final_budget["user_funded_spent"],
                            "budgeted_spent": final_budget["budgeted_spent"],
                            "meter_events": final_budget["meter_events"],
                            "refunds": {k: v["refunded_units"] for k, v in end_report["settlements"].items()},
                            "conservation_ok": final_budget["conservation_ok"],
                            "audit_ok": final_budget["audit_ok"],
                            "live_market_enabled": final_budget["live_market_enabled"],
                        }
                    ),
                )
            finally:
                orch.close()


if __name__ == "__main__":
    unittest.main()
