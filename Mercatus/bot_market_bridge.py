"""V-Lens Bot Market Bridge — Deep Fusion of V-Lens (`DialogueEngine` + `Entity`) with
local bot market (Rust double-entry ledger), V-ID Ed25519 Passports, V-Federation Treaties,
Plugin-Dedicated Bot Bindings, and Real Independent Subprocess Bot Workers.

Preserves ALL 3 V-Lens participant channels simultaneously:
1. Human Participant (`kind="human"`)
2. Market Agent (`kind="agent"`, hired from local-budget Bot Market, Passport-gated)
3. Plugin Entity (`kind="application"`, original Entity dynamic participant channel)
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Allow importing V-ID / V-Federation modules cleanly
FED_ROOT = Path("/Users/dangzihao/Veltrix-Mercatus/veltrix-federation")
for _sub in ("identity", "treaty", "genesis", "core"):
    _p = str(FED_ROOT / _sub)
    if _p not in sys.path:
        sys.path.insert(0, _p)

from Dialogue.meeting_engine import DialogueEngine  # noqa: E402
from Entity.plugins import EntityPluginRuntime  # noqa: E402
from Entity.registry import EntityRegistry  # noqa: E402
from veltrix_identity.agent_passport import (  # noqa: E402
    PassportError,
    VAgentPassport,
    VAgentPassportAuthority,
)
from veltrix_treaty.mercatus_federation import (  # noqa: E402
    BotFederationTreaty,
    FederatedBotBridge,
)

from .plugin_binding import MercatusPluginBinder, PluginBinding  # noqa: E402
from .local_budget import LocalBudgetClient, LocalBudgetError  # noqa: E402


@dataclass
class HiredBotSession:
    agent_id: str
    role: str
    vendor_id: str
    funding_mode: str
    hire_mode: str
    contract_id: int
    budget_id: int
    budget_passport_id: int
    vid_passport: VAgentPassport
    dialogue_participant_id: str
    dialogue_token: str
    dialogue_secret: str
    proc: subprocess.Popen
    pid: int
    workspace: Path
    plugin_binding: PluginBinding | None = None
    halted: bool = False
    revoked: bool = False
    metrics_log: list[dict[str, Any]] = field(default_factory=list)


class VLensMercatusOrchestrator:
    """In-meeting V-Lens Bot Market & 3-channel independent agent meeting controller."""

    def __init__(self, run_dir: str | Path, *, node_id: str = "vos-node-alpha"):
        self.run_dir = Path(run_dir).resolve()
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.node_id = node_id
        self.dialogue = DialogueEngine(self.run_dir / "vlens_meeting.sqlite3")
        self.entity_registry = EntityRegistry(
            self.run_dir / "entities.sqlite3", audit_path=self.run_dir / "entity_audit.jsonl"
        )
        self.entity_plugins = EntityPluginRuntime(self.entity_registry)
        self.budget = LocalBudgetClient(self.run_dir / "localbudget_state")
        self.budget.init()
        self.vid = VAgentPassportAuthority(node_id)
        self.binder = MercatusPluginBinder()
        self.catalog: dict[str, dict[str, Any]] = {}
        self.sessions: dict[str, HiredBotSession] = {}
        self.room: dict[str, Any] | None = None
        self.plugin_entity_participant: dict[str, Any] | None = None

    def register_catalog_bot(
        self,
        *,
        agent_id: str,
        vendor_id: str,
        vendor_acct: int,
        role: str,
        version: str,
        models: str,
        exec_env: str,
        tools: str,
        plugins: str,
        base_units: int,
        capabilities: list[str],
        independent: bool = True,
    ) -> dict[str, Any]:
        # Real Rust local-budget Bot Registry (hard-rejects prompt_only / non-independent bots!)
        res = self.budget.register_bot(
            agent_id=agent_id,
            vendor_id=vendor_id,
            vendor_acct=vendor_acct,
            version=version,
            models=models,
            exec_env=exec_env,
            tools=tools,
            plugins=plugins,
            base_units=base_units,
            independent=independent,
        )
        ident = self.vid.register_agent_identity(agent_id, vendor_id)
        entry = {
            "agent_id": agent_id,
            "did": ident.did,
            "vendor_id": vendor_id,
            "vendor_acct": vendor_acct,
            "role": role,
            "version": version,
            "models": models,
            "exec_env": exec_env,
            "tools": tools.split(","),
            "plugins": plugins.split(","),
            "base_units": base_units,
            "capabilities": capabilities,
        }
        self.catalog[agent_id] = entry
        return {"localbudget": res, "catalog": entry}

    def search_bot_market(self, *, capability: str | None = None, plugin: str | None = None) -> list[dict[str, Any]]:
        out = []
        for entry in self.catalog.values():
            if capability and capability not in entry["capabilities"]:
                continue
            if plugin and plugin not in entry["plugins"]:
                continue
            out.append(entry)
        return out

    def create_meeting(self, title: str, host_name: str = "Alice") -> dict[str, Any]:
        self.room = self.dialogue.create_room(title=title, host_name=host_name, require_distinct_adapters=True)
        return self.room

    def join_plugin_entity_channel(self, app_name: str = "V-Mail-PluginEntity") -> dict[str, Any]:
        """Preserve and verify the original V-Lens Plugin Entity dynamic participant channel (Chapter 7)."""
        assert self.room is not None
        ws = self.run_dir / "entity_ws" / app_name.lower()
        mem = self.run_dir / "entity_mem" / app_name.lower()
        ws.mkdir(parents=True, exist_ok=True)
        mem.mkdir(parents=True, exist_ok=True)
        ent = self.entity_registry.register_entity(
            name=app_name,
            kind="application",
            capability_profile={"capabilities": ["project.read_status"]},
            workspace_ref=ws,
            memory_ref=mem,
            model_config_ref="deterministic-plugin-entity",
            plugin_allowlist=("project.read_status",),
        )
        reg = self.dialogue.register_participant(
            self.room["admin_token"],
            kind="application",
            name=app_name,
            adapter=f"plugin-entity-{app_name.lower()}",
            model_id="deterministic-plugin-entity",
            native_session=f"entity-sess-{app_name.lower()}",
            voice_profile={"profile_id": "plugin-entity-voice"},
            tool_permissions=["project.read_status"],
            memory_namespace=f"mem:entity:{app_name.lower()}",
        )
        proof = DialogueEngine.compute_handshake(reg["secret"], reg["challenge_nonce"])
        self.dialogue.authenticate(reg["token"], proof)
        self.plugin_entity_participant = {"entity": ent, "dialogue": reg}
        return self.plugin_entity_participant

    def hire_authorize_and_invite_bot(
        self,
        *,
        agent_id: str,
        hirer_acct: int,
        hirer_label: str,
        org_id: str,
        hire_mode: str,
        funding_mode: str,
        budget_cap: int,
        per_task_cap: int,
        plugin_id: str,
        allowed_tools: list[str],
        plugin_scope_mask: int,
        model_tag: str = "gpt-oss-20b:latest",
        long_term_binding: bool = False,
    ) -> HiredBotSession:
        assert self.room is not None
        meta = self.catalog[agent_id]
        meeting_id = self.room["room_id"]
        budget_meeting_tag = meeting_id[:24]

        # 1. Hire in REAL Rust local-budget Ledger (freezes authorized budget cap)
        hire = self.budget.hire_bot(
            hirer=hirer_acct,
            agent_id=agent_id,
            meeting=budget_meeting_tag,
            hire_mode=hire_mode,
            funding=funding_mode,
            cap=budget_cap,
            per_task_cap=per_task_cap,
            idem=f"h-{agent_id[:10]}-{budget_meeting_tag[:10]}",
        )
        cid = int(hire["contract_id"])
        bid = int(hire["budget_id"])

        # 2. Issue local-budget native passport + V-ID Ed25519 V-Agent Passport
        budget_p = self.budget.issue_passport(
            contract_id=cid,
            hirer_label=hirer_label,
            plugin_scope=plugin_scope_mask,
            ttl_ms=3_600_000,
        )
        vid_p = self.vid.issue_passport(
            agent_id=agent_id,
            hirer_id=hirer_label,
            meeting_id=meeting_id,
            contract_id=cid,
            budget_account=f"local:budget:{bid}",
            funding_mode=funding_mode,
            capabilities=meta["capabilities"],
            permissions=[
                "meeting_join",
                "meeting_speak",
                "task_execute",
                "plugin_tools",
                "budget_debit",
                "cross_node_execute",
            ],
            plugin_scopes={plugin_id: allowed_tools},
            ttl_seconds=3600,
        )
        self.budget.activate(cid)

        # 3. Bind App/Plugin to Bot with least-privilege & isolated context (Chapter 8)
        self.budget.bind_plugin(
            plugin_id=plugin_id,
            contract_id=cid,
            tool_mask=plugin_scope_mask,
            user=hirer_label,
            org=org_id,
            meeting=budget_meeting_tag,
            long_term=long_term_binding,
        )
        pbinding = self.binder.bind_bot(
            plugin_id=plugin_id,
            agent_id=agent_id,
            contract_id=cid,
            allowed_tools=allowed_tools,
            user_id=hirer_label,
            org_id=org_id,
            meeting_id=meeting_id,
            long_term=long_term_binding,
        )

        # 4. Spawn REAL independent OS subprocess Bot worker (distinct PID + isolated workspace!)
        ws = self.run_dir / "bot_workspaces" / agent_id
        ws.mkdir(parents=True, exist_ok=True)
        screenlens_root = str(Path(__file__).resolve().parents[1])
        proc = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "Mercatus.bot_worker",
                "--agent-id",
                agent_id,
                "--role",
                meta["role"],
                "--model",
                model_tag,
                "--workspace",
                str(ws),
                "--funding",
                funding_mode,
            ],
            cwd=screenlens_root,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        assert proc.stdout is not None
        ready_line = proc.stdout.readline().strip()
        ready = json.loads(ready_line)
        worker_pid = int(ready["pid"])

        # 5. Admit authenticated Market Agent into V-Lens DialogueEngine with distinct adapter & session!
        reg = self.dialogue.register_participant(
            self.room["admin_token"],
            kind="agent",
            name=agent_id,
            adapter=f"mercatus-subproc-{agent_id}-pid-{worker_pid}",
            model_id=model_tag,
            native_session=f"pid:{worker_pid}:passport:{vid_p.passport_id}",
            voice_profile={"profile_id": f"voice-{agent_id}"},
            tool_permissions=sorted(allowed_tools),
            memory_namespace=f"mem:bot:{agent_id}:{pbinding.context_key}",
        )
        proof = DialogueEngine.compute_handshake(reg["secret"], reg["challenge_nonce"])
        self.dialogue.authenticate(reg["token"], proof)

        sess = HiredBotSession(
            agent_id=agent_id,
            role=meta["role"],
            vendor_id=meta["vendor_id"],
            funding_mode=funding_mode,
            hire_mode=hire_mode,
            contract_id=cid,
            budget_id=bid,
            budget_passport_id=int(budget_p["passport_id"]),
            vid_passport=vid_p,
            dialogue_participant_id=reg["id"],
            dialogue_token=reg["token"],
            dialogue_secret=reg["secret"],
            proc=proc,
            pid=worker_pid,
            workspace=ws,
            plugin_binding=pbinding,
        )
        self.sessions[agent_id] = sess
        return sess

    def _send_worker(self, sess: HiredBotSession, payload: dict[str, Any]) -> dict[str, Any]:
        assert sess.proc.stdin is not None and sess.proc.stdout is not None
        sess.proc.stdin.write(json.dumps(payload) + "\n")
        sess.proc.stdin.flush()
        line = sess.proc.stdout.readline().strip()
        return json.loads(line)

    def _enforce_passport(self, sess: HiredBotSession, required_perm: str) -> None:
        assert self.room is not None
        # Verify BOTH V-ID Ed25519 passport AND Rust local-budget native passport revocation status!
        self.vid.verify_passport(
            sess.vid_passport,
            expected_meeting_id=self.room["room_id"],
            required_permission=required_perm,
        )
        self.budget.verify_passport(sess.budget_passport_id, self.room["room_id"][:24])

    def bot_speak_with_real_inference(
        self,
        agent_id: str,
        prompt: str,
        *,
        rate_vendor: str = "local-ollama",
        rate_model: str = "gpt-oss-20b",
        idem: str,
    ) -> dict[str, Any]:
        sess = self.sessions[agent_id]
        self._enforce_passport(sess, "meeting_speak")
        if sess.halted:
            raise LocalBudgetError("agent_budget_exhausted_inference_stopped")

        # Execute REAL local Ollama inference inside the Bot's own OS subprocess
        resp = self._send_worker(sess, {"op": "infer", "prompt": prompt, "use_ollama": True})
        if not resp.get("ok"):
            raise RuntimeError(f"worker infer failed: {resp}")
        m = resp["metrics"]

        # Meter REAL token/CPU/memory consumption in Rust local-budget Ledger
        try:
            debit = self.budget.meter(
                contract_id=sess.contract_id,
                vendor=rate_vendor,
                model=rate_model,
                input_tokens=m["input_tokens"],
                output_tokens=m["output_tokens"],
                cached_tokens=m["cached_tokens"],
                reasoning_tokens=m["reasoning_tokens"],
                cpu_ms=m["cpu_ms"],
                mem_mb_s=m["mem_mb_s"],
                tool_calls=0,
                idem=idem,
            )
        except LocalBudgetError as exc:
            if "budget_exhausted" in exc.error:
                sess.halted = True
                cp = self._send_worker(sess, {"op": "halt_budget_exhausted"})
                raise LocalBudgetError(exc.error, {"checkpoint": cp}) from exc
            raise

        # Post real utterance into V-Lens DialogueEngine floor
        assert self.room is not None
        self.dialogue.raise_hand(sess.dialogue_token, reason=f"contrib:{agent_id}")
        self.dialogue.grant_floor(self.room["admin_token"], sess.dialogue_participant_id)
        self.dialogue.publish_event(
            sess.dialogue_token,
            "V-Text",
            "utterance",
            {"agent_id": agent_id, "pid": sess.pid, "text": resp["reply"]},
            request_id=f"utt-{idem}",
        )
        sess.metrics_log.append({"type": "infer", "metrics": m, "budget_debit": debit})
        return {"agent_id": agent_id, "pid": sess.pid, "reply": resp["reply"], "metrics": m, "budget_debit": debit}

    def bot_invoke_plugin_tool(self, agent_id: str, plugin_id: str, tool_name: str, args: dict[str, Any], *, idem: str) -> dict[str, Any]:
        sess = self.sessions[agent_id]
        self._enforce_passport(sess, "plugin_tools")
        assert sess.plugin_binding is not None
        out = self.binder.invoke_tool(
            binding_id=sess.plugin_binding.binding_id,
            agent_id=agent_id,
            plugin_id=plugin_id,
            tool_name=tool_name,
            args=args,
        )
        debit = self.budget.meter(
            contract_id=sess.contract_id,
            vendor="local-vos",
            model="vos-deterministic",
            input_tokens=0,
            output_tokens=0,
            cpu_ms=20,
            tool_calls=1,
            idem=idem,
        )
        return {"tool_output": out, "budget_debit": debit}

    def authorize_and_execute_task(
        self,
        *,
        agent_id: str,
        title: str,
        instruction: str,
        data: dict[str, Any],
        rate_vendor: str = "local-vos",
        rate_model: str = "vos-deterministic",
        idem: str,
    ) -> dict[str, Any]:
        assert self.room is not None
        sess = self.sessions[agent_id]
        self._enforce_passport(sess, "task_execute")
        if sess.halted:
            raise LocalBudgetError("agent_budget_exhausted_inference_stopped")

        # User-authorized task creation in V-Lens DialogueEngine
        task = self.dialogue.delegate_task(
            self.room["admin_token"],
            assignee_id=sess.dialogue_participant_id,
            objective=f"{title}: {instruction}",
            request_id=f"del-{idem}",
        )
        tid = task["task_id"]
        self.dialogue.depart_for_task(sess.dialogue_token, tid)
        wres = self._send_worker(
            sess, {"op": "run_task", "task_id": tid, "instruction": instruction, "data": data}
        )
        if not wres.get("ok"):
            raise RuntimeError(f"task worker failed: {wres}")

        try:
            debit = self.budget.meter(
                contract_id=sess.contract_id,
                vendor=rate_vendor,
                model=rate_model,
                input_tokens=int(data.get("meter_in_tokens", 50)),
                output_tokens=int(data.get("meter_out_tokens", 50)),
                cpu_ms=max(10, int(wres.get("cpu_ms", 10))),
                tool_calls=1,
                idem=idem,
            )
        except LocalBudgetError as exc:
            if "budget_exhausted" in exc.error:
                sess.halted = True
                cp = self._send_worker(sess, {"op": "halt_budget_exhausted"})
                raise LocalBudgetError(exc.error, {"checkpoint": cp}) from exc
            raise

        art = wres["artifact"]
        actual_sha = hashlib.sha256(Path(art["artifact_path"]).read_bytes()).hexdigest()
        verify_ok = actual_sha == art["artifact_sha256"]
        self.dialogue.return_with_result(
            sess.dialogue_token,
            tid,
            receipt={"summary": f"Completed {title} (PID {sess.pid})", "computed": art["computed"]},
            artifact_sha256=art["artifact_sha256"],
        )
        self.dialogue.verify_submission(
            self.room["admin_token"],
            tid,
            expected_artifact_sha256=actual_sha,
            verdict="accepted" if verify_ok else "rejected",
            verification_receipt={
                "exit_code": 0 if verify_ok else 1,
                "sha256": actual_sha,
                "verified_by": "host",
            },
            note="Independently verified SHA-256 artifact on disk",
        )
        rec = self.budget.record_task(agent_id=agent_id, success=True, receipt=art["artifact_sha256"])
        return {"task_id": tid, "pid": sess.pid, "artifact": art, "budget_debit": debit, "receipt": rec}

    def revoke_bot_passport(self, agent_id: str) -> dict[str, Any]:
        assert self.room is not None
        sess = self.sessions[agent_id]
        self.vid.revoke_passport(sess.vid_passport.passport_id, reason="host_revoked_in_meeting")
        self.budget.revoke_passport(sess.budget_passport_id)
        self.dialogue.remove_participant(self.room["admin_token"], sess.dialogue_participant_id)
        sess.revoked = True
        return {
            "agent_id": agent_id,
            "vid_passport_revoked": sess.vid_passport.passport_id,
            "budget_passport_revoked": sess.budget_passport_id,
            "base_identity_intact": self.vid.get_agent_identity(agent_id) is not None,
        }

    def end_meeting_and_settle(self) -> dict[str, Any]:
        assert self.room is not None
        meeting_id = self.room["room_id"]
        settlements: dict[str, Any] = {}
        for aid, sess in self.sessions.items():
            settlements[aid] = self.budget.settle(contract_id=sess.contract_id, idem=f"s-{aid[:10]}-{meeting_id[:10]}")
            try:
                self._send_worker(sess, {"op": "shutdown"})
                sess.proc.wait(timeout=5)
            except Exception:
                sess.proc.kill()
        revoked_passports = self.vid.revoke_meeting_passports(meeting_id)
        closed_bindings = self.binder.close_temporary_bindings(meeting_id)
        localbudget_status = self.budget.status()
        return {
            "meeting_id": meeting_id,
            "settlements": settlements,
            "revoked_passports": revoked_passports,
            "closed_temp_bindings": closed_bindings,
            "budget_final_status": localbudget_status,
        }

    def close(self) -> None:
        for sess in self.sessions.values():
            if sess.proc.poll() is None:
                sess.proc.kill()
                try:
                    sess.proc.wait(timeout=2)
                except Exception:
                    pass
            for stream in (sess.proc.stdin, sess.proc.stdout, sess.proc.stderr):
                if stream is not None:
                    try:
                        stream.close()
                    except Exception:
                        pass
        self.dialogue.close()
        self.entity_registry.close()
