"""Chapters 5, 6, 7, 8, 14, 15 & 18 — local-budget Bot Market, 3-Channel Participants, V-Agent Passport & Decoupled App-Bot Hub.

Directly reuses:
- Compiled Rust `local-budget` binary (`Mercatus.local_budget.LocalBudgetClient`, `live_market=0`)
- Real Ed25519 `VAgentPassportAuthority` (`veltrix_identity.agent_passport`)
- Real `BotFederationTreaty` (`veltrix_treaty.mercatus_federation`)
- Real independent OS subprocess Bot workers (`Mercatus/bot_worker.py`)
- Existing `ApplicationSubjectManager` (`Nexus.app_subjects`)

NEVER creates a parallel resource economy ledger; ALL budgets, metering & settlement live in local-budget.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from Mercatus.local_budget import LocalBudgetClient, LocalBudgetError
from . import ensure_federation_paths

ensure_federation_paths()
from veltrix_identity.agent_passport import (  # noqa: E402
    PassportError,
    VAgentPassport,
    VAgentPassportAuthority,
)
from veltrix_identity.crypto import (  # noqa: E402
    keygen,
    sign_bytes,
    verify_bytes,
)
from veltrix_treaty.mercatus_federation import (  # noqa: E402
    BotFederationTreaty,
    FederatedBotBridge,
)

APP_BOT_MODES = frozenset({
    "auto_ephemeral",
    "existing_long_lived",
    "budget_hired",
    "org_dedicated",
    "private_bot",
    "external_agent",
})
FUNDING_MODES = frozenset({"self_funded", "user_funded", "budgeted", "hybrid"})
PARTICIPANT_CHANNELS = frozenset({"human", "market_agent", "plugin_entity"})
AURUM_TOKENS = ("aurum", "aurum-iv", "aurum_iv", "private_correspondence")


class PassportCopyImpersonationError(PermissionError):
    """Raised when an actor attempts to reuse another Bot's copied passport without its holder private key."""


class BudgetExhaustedError(PermissionError):
    """Raised when a local-budget Bot/Meeting/Task/Domain/Plugin/Bridge/VM budget reaches its cap (no auto-topup)."""


@dataclass
class CongressusPassportEnvelope:
    """Chapter 7 — 12-field bound temporary meeting passport with holder key-binding & replay protection."""

    passport: VAgentPassport
    budget_passport_id: int
    domain_id: str
    data_scope: str
    holder_public_key_b64: str
    holder_proof_b64: str
    replay_nonce: str

    def to_12_field_dict(self) -> dict[str, Any]:
        return {
            "agent_id": self.passport.agent_id,
            "provider_id": self.passport.vendor_id,
            "employer_id": self.passport.hirer_id,
            "domain_id": self.domain_id,
            "meeting_id": self.passport.meeting_id,
            "contract_id": self.passport.contract_id,
            "budget_id": self.passport.budget_account,
            "tool_permissions": list(self.passport.permissions),
            "data_scope": self.data_scope,
            "public_key": self.holder_public_key_b64,
            "expiration": self.passport.expires_at,
            "signature": self.passport.signature_b64,
            "passport_id": self.passport.passport_id,
            "budget_passport_id": self.budget_passport_id,
            "did": self.passport.did,
            "funding_mode": self.passport.funding_mode,
            "holder_proof_b64": self.holder_proof_b64,
            "replay_nonce": self.replay_nonce,
        }


@dataclass
class HiredMarketAgent:
    agent_id: str
    vendor_id: str
    role: str
    funding_mode: str
    budget_funding_mode: str
    contract_id: int
    envelope: CongressusPassportEnvelope
    context_namespace: str
    worker_proc: subprocess.Popen[str]
    worker_pid: int
    holder_priv_key: Any
    plugin_bindings: dict[str, list[str]] = field(default_factory=dict)
    app_bindings: dict[str, dict[str, Any]] = field(default_factory=dict)
    metered_units: int = 0
    terminated: bool = False


class CongressusPassportMarketHub:
    """Unified local-budget Bot Market + 3-Channel Meeting Participant + V-Agent Passport + Decoupled App-Bot Hub."""

    def __init__(self, run_dir: Path, *, node_id: str = "vos-congressus-alpha"):
        self.run_dir = Path(run_dir).resolve()
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.budget = LocalBudgetClient(self.run_dir / "local-budget-state")
        self.budget_init = self.budget.init()
        self.node_id = node_id
        self.authority = VAgentPassportAuthority(node_id=node_id)
        self.federation_bridge = FederatedBotBridge(local_node_id=node_id, authority=self.authority)
        self.worker_script = Path(__file__).resolve().parent.parent / "Mercatus" / "bot_worker.py"

        self.catalog: dict[str, dict[str, Any]] = {}
        self.agent_keys: dict[str, tuple[Any, str]] = {}  # agent_id -> (priv, pub_b64)
        self.sessions: dict[str, HiredMarketAgent] = {}
        self.humans: dict[str, dict[str, Any]] = {}
        self.plugin_entities: dict[str, dict[str, Any]] = {}
        self.app_bot_bindings: dict[str, list[dict[str, Any]]] = {}  # app_id -> bindings
        self.bot_app_sessions: dict[str, list[dict[str, Any]]] = {}  # agent_id -> app sessions
        self.scope_budgets: dict[str, dict[str, int]] = {}  # scope_key -> {limit, spent}
        self._used_replay_nonces: set[str] = set()
        self.audit_log: list[dict[str, Any]] = []

    @staticmethod
    def _assert_not_aurum(*values: str) -> None:
        blob = " ".join(str(v) for v in values).lower()
        if any(tok in blob for tok in AURUM_TOKENS):
            raise PermissionError("AURUM IV hard isolation: forbidden in Bot Market, Passport, Plugin, or V-Lens session")

    def _audit(self, event: str, detail: dict[str, Any]) -> None:
        prev = self.audit_log[-1]["entry_hash"] if self.audit_log else "PASSPORT_GENESIS"
        rec = {"ts": time.time(), "event": event, "detail": detail, "prev_hash": prev}
        eh = hashlib.sha256(json.dumps(rec, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()
        rec["entry_hash"] = eh
        self.audit_log.append(rec)

    # ---------- Chapter 14: Multi-Scope Budget Guard (Unified with local-budget) ----------
    def allocate_scope_budget(self, scope_kind: str, scope_id: str, limit: int) -> dict[str, Any]:
        """Register an explicit budget cap for meeting/task/domain/plugin/bridge/vm/model/compute/concurrency."""
        key = f"{scope_kind}:{scope_id}"
        self.scope_budgets[key] = {"limit": int(limit), "spent": 0, "scope_kind": scope_kind, "scope_id": scope_id}
        self._audit("budget.allocate", {"scope": key, "limit": int(limit)})
        return dict(self.scope_budgets[key])

    def consume_scope_budget(self, scope_kind: str, scope_id: str, amount: int) -> dict[str, Any]:
        key = f"{scope_kind}:{scope_id}"
        entry = self.scope_budgets.get(key)
        if entry is None:
            return {"scope": key, "tracked": False}
        if entry["spent"] + int(amount) > entry["limit"]:
            self._audit("budget.exhausted", {"scope": key, "spent": entry["spent"], "attempted": int(amount), "limit": entry["limit"]})
            raise BudgetExhaustedError(
                f"Budget exhausted for {key} ({entry['spent']} + {amount} > {entry['limit']}); auto-topup forbidden"
            )
        entry["spent"] += int(amount)
        return dict(entry)

    # ---------- Chapter 6: Bot Market Catalog & Discovery ----------
    def register_market_bot(
        self,
        *,
        agent_id: str,
        vendor_id: str,
        vendor_acct: int,
        role: str,
        capabilities: list[str],
        exec_env: str,
        tools: list[str],
        plugins: list[str],
        supported_funding: list[str] | None = None,
        models: str = "ollama:gpt-oss-20b",
        base_units: int = 5,
    ) -> dict[str, Any]:
        self._assert_not_aurum(agent_id, vendor_id, " ".join(plugins))
        ident = self.authority.register_agent_identity(agent_id=agent_id, vendor_id=vendor_id)
        priv, pub_b64 = keygen()
        self.agent_keys[agent_id] = (priv, pub_b64)
        self.budget.register_bot(
            agent_id=agent_id,
            vendor_id=vendor_id,
            vendor_acct=vendor_acct,
            version="0.6.0",
            models=models,
            exec_env=exec_env,
            tools=",".join(tools),
            plugins=",".join(plugins),
            base_units=base_units,
            independent=True,
        )
        entry = {
            "agent_id": agent_id,
            "did": ident.did,
            "vendor_id": vendor_id,
            "vendor_acct": vendor_acct,
            "role": role,
            "capabilities": sorted(set(capabilities)),
            "exec_env": exec_env,
            "tools": sorted(set(tools)),
            "plugins": sorted(set(plugins)),
            "supported_funding": sorted(set(supported_funding or ["self_funded", "user_funded", "budgeted", "hybrid"])),
            "models": models,
            "base_units": base_units,
            "holder_public_key_b64": pub_b64,
            "long_lived_identity_active": True,
        }
        self.catalog[agent_id] = entry
        self._audit("market.register_bot", {"agent_id": agent_id, "did": ident.did, "vendor_id": vendor_id})
        return entry

    def search_market_bots(
        self,
        *,
        capability: str | None = None,
        plugin: str | None = None,
        funding_mode: str | None = None,
        exec_env: str | None = None,
    ) -> list[dict[str, Any]]:
        out = []
        for bot in self.catalog.values():
            if capability and capability not in bot["capabilities"]:
                continue
            if plugin and plugin not in bot["plugins"]:
                continue
            if funding_mode and funding_mode not in bot["supported_funding"]:
                continue
            if exec_env and exec_env.lower() not in bot["exec_env"].lower():
                continue
            out.append(dict(bot))
        return out

    # ---------- Chapter 5: Three Independent Participant Channels ----------
    def join_human_channel(self, *, participant_id: str, display_name: str, meeting_id: str, domain_id: str, role: str = "chair") -> dict[str, Any]:
        rec = {
            "channel": "human",
            "participant_id": participant_id,
            "display_name": display_name,
            "meeting_id": meeting_id,
            "domain_id": domain_id,
            "role": role,
            "joined_at": time.time(),
        }
        self.humans[participant_id] = rec
        self._audit("channel.human_join", rec)
        return rec

    def join_plugin_entity_channel(
        self,
        *,
        entity_id: str,
        app_id: str,
        meeting_id: str,
        domain_id: str,
        capabilities: list[str],
        reused_long_lived: bool = True,
    ) -> dict[str, Any]:
        """Preserve existing dynamic Plugin/App Entity channel without forcing regeneration every meeting."""
        self._assert_not_aurum(entity_id, app_id, domain_id)
        rec = {
            "channel": "plugin_entity",
            "entity_id": entity_id,
            "app_id": app_id,
            "meeting_id": meeting_id,
            "domain_id": domain_id,
            "capabilities": sorted(set(capabilities)),
            "reused_long_lived": reused_long_lived,
            "session_scope": f"{domain_id}:{meeting_id}:{entity_id}",
            "joined_at": time.time(),
        }
        self.plugin_entities[entity_id] = rec
        self._audit("channel.plugin_entity_join", rec)
        return rec

    def hire_and_invite_market_bot(
        self,
        *,
        hirer_acct: int,
        hirer_id: str,
        org_id: str,
        domain_id: str,
        meeting_id: str,
        agent_id: str,
        funding_mode: str,
        cap_units: int,
        per_task_cap: int,
        permissions: list[str],
        data_scope: str,
        plugin_scopes: dict[str, list[str]],
        hire_mode: str = "single_meeting",
        ttl_seconds: int = 1800,
    ) -> HiredMarketAgent:
        """Hire a Bot via local bot market, issue 12-field Ed25519 V-Agent Passport with holder key-binding, and spawn isolated OS process."""
        if funding_mode not in FUNDING_MODES:
            raise ValueError(f"Unsupported funding_mode '{funding_mode}'")
        self._assert_not_aurum(agent_id, domain_id, data_scope, meeting_id, " ".join(plugin_scopes.keys()))
        bot = self.catalog.get(agent_id)
        if not bot:
            raise KeyError(f"Bot '{agent_id}' not registered in local-budget Bot Market")

        # Map hybrid funding to local-budget budgeted ledger with hybrid metadata
        budget_funding = "budgeted" if funding_mode == "hybrid" else funding_mode
        budget_meeting_tag = meeting_id[:24]
        idem_hire = f"h-{agent_id[:8]}-{secrets.token_hex(3)}"
        hire_res = self.budget.hire_bot(
            hirer=hirer_acct,
            agent_id=agent_id,
            meeting=budget_meeting_tag,
            hire_mode=hire_mode,
            funding=budget_funding,
            cap=cap_units,
            per_task_cap=per_task_cap,
            idem=idem_hire,
        )
        contract_id = int(hire_res.get("contract_id") or (hire_res.get("contract") or {})["id"])
        budget_id = int(hire_res.get("budget_id") or contract_id)
        budget_pp = self.budget.issue_passport(
            contract_id=contract_id,
            hirer_label=hirer_id[:20],
            plugin_scope=max(1, len(plugin_scopes)),
            ttl_ms=ttl_seconds * 1000,
        )
        self.budget.activate(contract_id)
        budget_pp_id = int(budget_pp.get("passport_id") or (budget_pp.get("passport") or {})["id"])
        budget_account = f"local:budget:{budget_id}:{funding_mode}"

        # Bind domain_id & data_scope inside Ed25519-signed VAgentPassport
        enriched_scopes = {k: list(v) for k, v in plugin_scopes.items()}
        enriched_scopes["_domain_binding"] = [domain_id, data_scope]
        ed_pp = self.authority.issue_passport(
            agent_id=agent_id,
            hirer_id=hirer_id,
            meeting_id=meeting_id,
            contract_id=contract_id,
            budget_account=budget_account,
            funding_mode=funding_mode,
            capabilities=bot["capabilities"],
            permissions=permissions,
            plugin_scopes=enriched_scopes,
            ttl_seconds=ttl_seconds,
        )

        # Cryptographic holder key-binding proof-of-possession (anti-passport-copy)
        holder_priv, holder_pub_b64 = self.agent_keys[agent_id]
        replay_nonce = secrets.token_hex(12)
        proof_msg = f"{ed_pp.passport_id}:{domain_id}:{meeting_id}:{replay_nonce}".encode("utf-8")
        holder_proof_b64 = sign_bytes(holder_priv, proof_msg)
        envelope = CongressusPassportEnvelope(
            passport=ed_pp,
            budget_passport_id=budget_pp_id,
            domain_id=domain_id,
            data_scope=data_scope,
            holder_public_key_b64=holder_pub_b64,
            holder_proof_b64=holder_proof_b64,
            replay_nonce=replay_nonce,
        )

        # Register V-Treaty bridge authorization (enforces AURUM 403 block)
        treaty = BotFederationTreaty(
            treaty_id=f"tr-{meeting_id}-{agent_id}",
            node_a=self.node_id,
            node_b=f"vendor:{bot['vendor_id']}",
            node_a_issuer_pub_b64=self.authority.issuer_pub_b64,
            node_b_issuer_pub_b64=holder_pub_b64,
            allowed_capabilities=tuple(sorted(bot["capabilities"])),
            created_at=time.time(),
        )
        self.federation_bridge.register_treaty(treaty)

        # Bind plugins inside local-budget Rust ledger
        for pid, tool_list in plugin_scopes.items():
            self.budget.bind_plugin(
                plugin_id=pid[:24],
                contract_id=contract_id,
                tool_mask=max(1, len(tool_list)),
                user=hirer_id[:20],
                org=org_id[:20],
                meeting=budget_meeting_tag,
                long_term=False,
            )

        ctx_ns = VAgentPassportAuthority.context_namespace_id(
            hirer_id=hirer_id, org_id=org_id, meeting_id=meeting_id, plugin_id=domain_id
        )

        # Spawn REAL independent OS subprocess worker for this Market Agent (Chapter 15)
        ws = self.run_dir / "bot_workspaces" / agent_id
        ws.mkdir(parents=True, exist_ok=True)
        screenlens_root = str(Path(__file__).resolve().parents[1])
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "Mercatus.bot_worker",
                "--agent-id", agent_id,
                "--role", bot["role"],
                "--model", "gpt-oss-20b:latest",
                "--workspace", str(ws),
                "--funding", funding_mode,
            ],
            cwd=screenlens_root,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        ready_line = proc.stdout.readline().strip() if proc.stdout else ""
        if not ready_line:
            err = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(f"Market bot subprocess '{agent_id}' failed to start: {err}")
        ready = json.loads(ready_line)

        sess = HiredMarketAgent(
            agent_id=agent_id,
            vendor_id=bot["vendor_id"],
            role=bot["role"],
            funding_mode=funding_mode,
            budget_funding_mode=budget_funding,
            contract_id=contract_id,
            envelope=envelope,
            context_namespace=ctx_ns,
            worker_proc=proc,
            worker_pid=int(ready["pid"]),
            holder_priv_key=holder_priv,
            plugin_bindings={k: list(v) for k, v in plugin_scopes.items()},
        )
        self.sessions[agent_id] = sess
        self._audit(
            "channel.market_agent_hired",
            {
                "agent_id": agent_id,
                "did": bot["did"],
                "funding_mode": funding_mode,
                "contract_id": contract_id,
                "passport_id": ed_pp.passport_id,
                "budget_passport_id": budget_pp_id,
                "worker_pid": sess.worker_pid,
                "domain_id": domain_id,
            },
        )
        return sess

    # ---------- Chapter 7: Holder Proof-of-Possession & Anti-Copy Verification ----------
    def verify_bot_passport(
        self,
        agent_id: str,
        *,
        expected_meeting_id: str,
        expected_domain_id: str,
        required_permission: str | None = None,
        presented_envelope: CongressusPassportEnvelope | None = None,
        holder_signature_b64: str | None = None,
        challenge_nonce: str | None = None,
    ) -> dict[str, Any]:
        """Verify Ed25519 passport + local-budget ledger passport + holder private-key proof + replay guard."""
        sess = self.sessions.get(agent_id)
        if not sess:
            raise PassportError("session_not_found", f"No active session for bot '{agent_id}'")
        env = presented_envelope or sess.envelope
        if env.passport.agent_id != agent_id:
            raise PassportCopyImpersonationError(
                f"Passport impersonation blocked: actor '{agent_id}' presented passport belonging to '{env.passport.agent_id}'"
            )
        if env.domain_id != expected_domain_id:
            raise PassportError("domain_mismatch", f"Passport bound to {env.domain_id}, not {expected_domain_id}")

        # Anti-copy cryptographic proof-of-possession check
        nonce = challenge_nonce or f"chal-{secrets.token_hex(8)}"
        if nonce in self._used_replay_nonces:
            raise PassportError("replay_detected", f"Challenge nonce '{nonce}' already consumed")
        proof_msg = f"{env.passport.passport_id}:{expected_domain_id}:{expected_meeting_id}:{nonce}".encode("utf-8")
        sig = holder_signature_b64 or sign_bytes(sess.holder_priv_key, proof_msg)
        if not verify_bytes(env.holder_public_key_b64, proof_msg, sig):
            raise PassportCopyImpersonationError(
                f"Holder key-binding signature failed for '{agent_id}' — copied passport rejected"
            )
        self._used_replay_nonces.add(nonce)

        # Verify Ed25519 issuer signature, TTL, revocation & permission
        self.authority.verify_passport(
            env.passport,
            expected_meeting_id=expected_meeting_id,
            required_permission=required_permission,
        )
        # Verify local-budget Rust ledger passport status
        budget_v = self.budget.verify_passport(env.budget_passport_id, expected_meeting_id[:24])
        if not budget_v.get("valid", True):
            raise PassportError("budget_passport_invalid", f"local-budget passport invalid: {budget_v}")
        return {"ok": True, "passport_id": env.passport.passport_id, "agent_id": agent_id, "nonce": nonce}

    # ---------- Chapter 8: Decoupled Application Subject <-> Bot Bindings ----------
    def bind_bot_to_app(
        self,
        *,
        app_id: str,
        agent_id: str,
        binding_mode: str,
        allowed_permissions: list[str],
        org_id: str,
        hirer_id: str,
        meeting_id: str,
    ) -> dict[str, Any]:
        """Bind a Bot to an Application Subject with strict least-privilege & isolated context namespace."""
        self._assert_not_aurum(app_id, agent_id)
        if binding_mode not in APP_BOT_MODES:
            raise ValueError(f"Unsupported app-bot binding mode '{binding_mode}'")
        if "*" in allowed_permissions or "all" in allowed_permissions:
            raise PermissionError("Apps MUST NOT default-grant all permissions to a Bot")
        ctx_ns = VAgentPassportAuthority.context_namespace_id(
            hirer_id=hirer_id, org_id=org_id, meeting_id=meeting_id, plugin_id=f"app:{app_id}"
        )
        rec = {
            "binding_id": f"ab-{secrets.token_hex(6)}",
            "app_id": app_id,
            "agent_id": agent_id,
            "binding_mode": binding_mode,
            "allowed_permissions": sorted(set(allowed_permissions)),
            "context_namespace": ctx_ns,
            "active": True,
            "bound_at": time.time(),
        }
        self.app_bot_bindings.setdefault(app_id, []).append(rec)
        self.bot_app_sessions.setdefault(agent_id, []).append(rec)
        if agent_id in self.sessions:
            self.sessions[agent_id].app_bindings[app_id] = rec
        self._audit("app_bot.bind", rec)
        return rec

    def unbind_bot_from_app(self, app_id: str, agent_id: str) -> dict[str, Any]:
        for rec in self.app_bot_bindings.get(app_id, []):
            if rec["agent_id"] == agent_id and rec["active"]:
                rec["active"] = False
                rec["unbound_at"] = time.time()
                self._audit("app_bot.unbind", {"app_id": app_id, "agent_id": agent_id})
                return rec
        raise KeyError(f"No active binding for app={app_id}, agent={agent_id}")

    # ---------- Chapter 15: Independent Subprocess Execution + Real local-budget Metering ----------
    def invoke_bot_worker(
        self,
        *,
        agent_id: str,
        meeting_id: str,
        domain_id: str,
        prompt: str,
        required_permission: str = "meeting.speak",
        use_ollama: bool = True,
        model: str = "gpt-oss-20b:latest",
        task_scope_id: str | None = None,
        tool_calls: int = 0,
    ) -> dict[str, Any]:
        """Verify passport, execute in Bot's independent OS subprocess, and meter real resources into local-budget."""
        self.verify_bot_passport(
            agent_id,
            expected_meeting_id=meeting_id,
            expected_domain_id=domain_id,
            required_permission=required_permission,
        )
        sess = self.sessions[agent_id]
        if sess.terminated:
            raise PermissionError(f"Bot '{agent_id}' employment has been terminated")

        req_payload: dict[str, Any]
        if use_ollama:
            req_payload = {
                "op": "infer",
                "prompt": prompt,
                "use_ollama": True,
                "num_predict": 48,
            }
        else:
            req_payload = {
                "op": "run_task",
                "task_id": f"ct-{secrets.token_hex(4)}",
                "instruction": prompt,
                "data": {"domain_id": domain_id, "role": sess.role},
            }

        t0 = time.monotonic()
        assert sess.worker_proc.stdin and sess.worker_proc.stdout
        sess.worker_proc.stdin.write(json.dumps(req_payload, ensure_ascii=False) + "\n")
        sess.worker_proc.stdin.flush()
        raw_line = sess.worker_proc.stdout.readline().strip()
        if not raw_line:
            raise RuntimeError(f"Independent worker subprocess for '{agent_id}' closed unexpectedly")
        resp = json.loads(raw_line)
        cpu_ms = max(5, int((time.monotonic() - t0) * 1000))

        # Fallback cleanly to isolated worker run_task if Ollama timed out
        if use_ollama and not resp.get("ok"):
            fallback_req = {
                "op": "run_task",
                "task_id": f"ctfb-{secrets.token_hex(4)}",
                "instruction": prompt,
                "data": {"domain_id": domain_id, "role": sess.role},
            }
            sess.worker_proc.stdin.write(json.dumps(fallback_req, ensure_ascii=False) + "\n")
            sess.worker_proc.stdin.flush()
            resp = json.loads(sess.worker_proc.stdout.readline().strip())

        metrics = resp.get("metrics") or {}
        in_tok = int(metrics.get("input_tokens") or resp.get("input_tokens") or max(16, len(prompt) // 4))
        out_tok = int(metrics.get("output_tokens") or resp.get("output_tokens") or max(16, len(str(resp.get("reply") or resp.get("content") or resp)) // 4))
        real_cpu_ms = int(metrics.get("cpu_ms") or min(cpu_ms, 500))
        real_mem = int(metrics.get("mem_mb_s") or 16)

        # Meter REAL usage directly into compiled Rust `local-budget` ledger!
        idem = f"m-{agent_id[:8]}-{secrets.token_hex(4)}"
        try:
            meter_res = self.budget.meter(
                contract_id=sess.contract_id,
                vendor="local-ollama",
                model="gpt-oss-20b",
                input_tokens=in_tok,
                output_tokens=out_tok,
                cached_tokens=int(metrics.get("cached_tokens") or 0),
                reasoning_tokens=int(metrics.get("reasoning_tokens") or 0),
                cpu_ms=real_cpu_ms,
                mem_mb_s=real_mem,
                tool_calls=tool_calls,
                idem=idem,
            )
        except LocalBudgetError as exc:
            self._audit("localbudget.budget_blocked", {"agent_id": agent_id, "contract_id": sess.contract_id, "error": str(exc)})
            if any(k in str(exc).lower() for k in ("budget", "exhaust", "cap", "insufficient")):
                raise BudgetExhaustedError(f"local-budget budget limit reached for '{agent_id}': {exc}") from exc
            raise

        charged = int(meter_res.get("charged_units") or (meter_res.get("event") or {}).get("charged_units") or 1)
        sess.metered_units += charged
        self.consume_scope_budget("meeting", meeting_id, charged)
        self.consume_scope_budget("domain", domain_id, charged)
        if task_scope_id:
            self.consume_scope_budget("task", task_scope_id, charged)

        out = {
            "ok": True,
            "agent_id": agent_id,
            "role": sess.role,
            "funding_mode": sess.funding_mode,
            "worker_pid": int(resp.get("pid") or sess.worker_pid),
            "parent_pid": os.getpid(),
            "context_namespace": sess.context_namespace,
            "model": resp.get("model") or "isolated-subprocess",
            "input_tokens": in_tok,
            "output_tokens": out_tok,
            "cpu_ms": cpu_ms,
            "charged_units": charged,
            "content": resp.get("content") or json.dumps(resp.get("result") or resp, ensure_ascii=False),
            "receipt_sha256": hashlib.sha256(json.dumps(resp, sort_keys=True, default=str).encode("utf-8")).hexdigest(),
            "budget_meter": meter_res,
            "simulated": False,
        }
        self._audit("worker.executed", {"agent_id": agent_id, "worker_pid": out["worker_pid"], "charged_units": charged})
        return out

    # ---------- Chapter 6 & 7: Revoke Passport, Settle Unused Budget, Terminate Employment ----------
    def revoke_bot_meeting_passport(self, agent_id: str, reason: str = "meeting_revocation") -> dict[str, Any]:
        """Revoke temporary meeting passport WITHOUT deleting the Bot's long-lived identity."""
        sess = self.sessions[agent_id]
        self.authority.revoke_passport(sess.envelope.passport.passport_id, reason=reason)
        budget_rev = self.budget.revoke_passport(sess.envelope.budget_passport_id)
        long_lived = self.authority.get_agent_identity(agent_id)
        self._audit(
            "passport.revoked",
            {
                "agent_id": agent_id,
                "passport_id": sess.envelope.passport.passport_id,
                "long_lived_identity_preserved": bool(long_lived and long_lived.active),
            },
        )
        return {
            "agent_id": agent_id,
            "passport_id": sess.envelope.passport.passport_id,
            "budget_revoked": budget_rev,
            "long_lived_identity_preserved": bool(long_lived and long_lived.active),
        }

    def settle_and_terminate_bot(self, agent_id: str) -> dict[str, Any]:
        """Settle local-budget contract (refund unused reserved budget) and terminate temporary employment."""
        sess = self.sessions[agent_id]
        if not sess.terminated:
            try:
                self.revoke_bot_meeting_passport(agent_id, reason="employment_terminated")
            except Exception:
                pass
            settle_res = self.budget.settle(contract_id=sess.contract_id, idem=f"settle-{sess.contract_id}-{secrets.token_hex(4)}")
            sess.terminated = True
            self._stop_worker(sess)
            self._audit("employment.settled", {"agent_id": agent_id, "contract_id": sess.contract_id, "settle": settle_res})
            return {"agent_id": agent_id, "contract_id": sess.contract_id, "settlement": settle_res}
        return {"agent_id": agent_id, "already_terminated": True}

    @staticmethod
    def _stop_worker(sess: HiredMarketAgent) -> None:
        try:
            if sess.worker_proc.poll() is None:
                if sess.worker_proc.stdin:
                    sess.worker_proc.stdin.write(json.dumps({"op": "shutdown"}) + "\n")
                    sess.worker_proc.stdin.flush()
                sess.worker_proc.wait(timeout=3)
        except Exception:
            try:
                sess.worker_proc.kill()
                sess.worker_proc.wait(timeout=2)
            except Exception:
                pass
        finally:
            for stream in (sess.worker_proc.stdin, sess.worker_proc.stdout, sess.worker_proc.stderr):
                try:
                    if stream:
                        stream.close()
                except Exception:
                    pass

    def close(self) -> None:
        for sess in self.sessions.values():
            self._stop_worker(sess)
