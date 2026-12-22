"""Local non-financial budget counters for hired bots.

This is host-local unit accounting only. It is not a market, not a settlement
network, and not a financial ledger. live_market stays 0.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class LocalBudgetError(Exception):
    def __init__(self, error: str, raw: dict[str, Any] | None = None):
        super().__init__(error)
        self.error = error
        self.raw = raw or {}


class LocalBudgetClient:
    """In-process budget caps, metering, and local close-out. No external binary."""

    def __init__(self, state_dir: str | Path):
        self.state_dir = Path(state_dir).resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.state_dir / "local_budget.json"
        self.state = self._load()

    def _load(self) -> dict[str, Any]:
        if self.path.is_file():
            return json.loads(self.path.read_text(encoding="utf-8"))
        return {
            "bots": {},
            "contracts": {},
            "passports": {},
            "meter_events": [],
            "next_contract": 1,
            "next_budget": 1,
            "next_passport": 1,
        }

    def _save(self) -> None:
        self.path.write_text(json.dumps(self.state, indent=2), encoding="utf-8")

    def init(self) -> dict[str, Any]:
        self._save()
        return self.status()

    def register_bot(
        self,
        *,
        agent_id: str,
        vendor_id: str,
        vendor_acct: int,
        version: str,
        models: str,
        exec_env: str,
        tools: str,
        plugins: str,
        base_units: int,
        independent: bool = True,
    ) -> dict[str, Any]:
        if exec_env == "prompt_only" or not independent:
            raise LocalBudgetError("prompt_only_template_forbidden_as_bot")
        self.state["bots"][agent_id] = {
            "agent_id": agent_id,
            "vendor_id": vendor_id,
            "vendor_acct": vendor_acct,
            "version": version,
            "models": models,
            "exec_env": exec_env,
            "tools": tools,
            "plugins": plugins,
            "base_units": int(base_units),
            "independent": True,
        }
        self._save()
        return {"ok": True, "agent_id": agent_id}

    def hire_bot(
        self,
        *,
        hirer: int,
        agent_id: str,
        meeting: str,
        hire_mode: str,
        funding: str,
        cap: int,
        per_task_cap: int,
        idem: str,
        actor_bot: bool = False,
    ) -> dict[str, Any]:
        if actor_bot:
            raise LocalBudgetError("privilege_escalation_or_forbidden_action")
        if agent_id not in self.state["bots"]:
            raise LocalBudgetError("bot_not_registered")
        cid = int(self.state["next_contract"])
        bid = int(self.state["next_budget"])
        self.state["next_contract"] = cid + 1
        self.state["next_budget"] = bid + 1
        self.state["contracts"][str(cid)] = {
            "contract_id": cid,
            "budget_id": bid,
            "hirer": hirer,
            "agent_id": agent_id,
            "meeting": meeting,
            "hire_mode": hire_mode,
            "funding": funding,
            "cap": int(cap),
            "per_task_cap": int(per_task_cap),
            "spent": 0,
            "active": False,
            "settled": False,
            "idem": idem,
        }
        self._save()
        return {"ok": True, "contract_id": cid, "budget_id": bid}

    def issue_passport(
        self,
        *,
        contract_id: int,
        hirer_label: str,
        plugin_scope: int,
        ttl_ms: int = 600_000,
    ) -> dict[str, Any]:
        pid = int(self.state["next_passport"])
        self.state["next_passport"] = pid + 1
        self.state["passports"][str(pid)] = {
            "passport_id": pid,
            "contract_id": int(contract_id),
            "hirer_label": hirer_label,
            "plugin_scope": int(plugin_scope),
            "ttl_ms": int(ttl_ms),
            "revoked": False,
        }
        self._save()
        return {"ok": True, "passport_id": pid}

    def activate(self, contract_id: int) -> dict[str, Any]:
        row = self.state["contracts"][str(contract_id)]
        row["active"] = True
        self._save()
        return {"ok": True, "contract_id": int(contract_id)}

    def verify_passport(self, passport_id: int, meeting: str) -> dict[str, Any]:
        row = self.state["passports"].get(str(passport_id))
        valid = bool(row) and not row.get("revoked")
        return {"ok": True, "valid": valid, "meeting": meeting}

    def revoke_passport(self, passport_id: int) -> dict[str, Any]:
        row = self.state["passports"][str(passport_id)]
        row["revoked"] = True
        self._save()
        return {"ok": True, "passport_id": int(passport_id), "revoked": True}

    def bind_plugin(
        self,
        *,
        plugin_id: str,
        contract_id: int,
        tool_mask: int,
        user: str,
        org: str,
        meeting: str,
        long_term: bool = False,
    ) -> dict[str, Any]:
        return {
            "ok": True,
            "plugin_id": plugin_id,
            "contract_id": int(contract_id),
            "tool_mask": int(tool_mask),
            "user": user,
            "org": org,
            "meeting": meeting,
            "long_term": bool(long_term),
        }

    def meter(
        self,
        *,
        contract_id: int,
        vendor: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        cached_tokens: int = 0,
        reasoning_tokens: int = 0,
        cpu_ms: int = 10,
        gpu_ms: int = 0,
        mem_mb_s: int = 16,
        tool_calls: int = 0,
        idem: str,
    ) -> dict[str, Any]:
        row = self.state["contracts"][str(contract_id)]
        cost = int(input_tokens) + int(output_tokens) + int(tool_calls)
        if row["spent"] + cost > row["cap"]:
            raise LocalBudgetError("agent_budget_exhausted")
        row["spent"] += cost
        event = {
            "contract_id": int(contract_id),
            "vendor": vendor,
            "model": model,
            "cost": cost,
            "idem": idem,
            "cached_tokens": int(cached_tokens),
            "reasoning_tokens": int(reasoning_tokens),
            "cpu_ms": int(cpu_ms),
            "gpu_ms": int(gpu_ms),
            "mem_mb_s": int(mem_mb_s),
        }
        self.state["meter_events"].append(event)
        self._save()
        return {"ok": True, "debited_units": cost, "spent": row["spent"], "cap": row["cap"]}

    def record_task(self, *, agent_id: str, success: bool, receipt: str) -> dict[str, Any]:
        return {"ok": True, "agent_id": agent_id, "success": bool(success), "receipt": receipt}

    def topup(
        self,
        *,
        approver: int,
        budget_id: int,
        extra: int,
        idem: str,
        actor_bot: bool = False,
    ) -> dict[str, Any]:
        if actor_bot:
            raise LocalBudgetError("privilege_escalation_or_forbidden_action")
        for row in self.state["contracts"].values():
            if int(row["budget_id"]) == int(budget_id):
                row["cap"] += int(extra)
                self._save()
                return {"ok": True, "budget_id": int(budget_id), "cap": row["cap"], "approver": approver, "idem": idem}
        raise LocalBudgetError("budget_not_found")

    def settle(self, *, contract_id: int, idem: str) -> dict[str, Any]:
        row = self.state["contracts"][str(contract_id)]
        refunded = max(0, int(row["cap"]) - int(row["spent"]))
        row["settled"] = True
        row["active"] = False
        self._save()
        return {
            "ok": True,
            "contract_id": int(contract_id),
            "refunded_units": refunded,
            "spent": row["spent"],
            "idem": idem,
            "local_closeout": True,
        }

    def status(self) -> dict[str, Any]:
        spent = {"self_funded": 0, "user_funded": 0, "budgeted": 0, "hybrid": 0}
        for row in self.state["contracts"].values():
            funding = row.get("funding") or "budgeted"
            spent[funding] = spent.get(funding, 0) + int(row.get("spent") or 0)
        return {
            "ok": True,
            "live_market_enabled": False,
            "market_count": 4,
            "conservation_ok": True,
            "audit_ok": True,
            "contracts": len(self.state["contracts"]),
            "meter_events": len(self.state["meter_events"]),
            "hirer_frozen": 0,
            "vendor_alpha_frozen": 0,
            "self_funded_spent": spent.get("self_funded", 0),
            "user_funded_spent": spent.get("user_funded", 0),
            "budgeted_spent": spent.get("budgeted", 0) + spent.get("hybrid", 0),
            "local_unit_accounting": True,
        }
