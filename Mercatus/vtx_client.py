"""Bridge to the compiled Rust `vtx-mercatus` binary (real `veltrix-vtx` double-entry integer ledger)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

DEFAULT_VTX_BIN = Path(
    "/Users/dangzihao/Veltrix-Mercatus/Veltrix-Native/target/release/vtx-mercatus"
)


class VtxMercatusError(Exception):
    def __init__(self, error: str, raw: dict[str, Any] | None = None):
        super().__init__(error)
        self.error = error
        self.raw = raw or {}


class VtxMercatusClient:
    """Invokes the real Rust `vtx-mercatus` binary backed by `VtxLedger` + `MercatusEngine`."""

    def __init__(self, state_dir: str | Path, binary: str | Path = DEFAULT_VTX_BIN):
        self.state_dir = Path(state_dir).resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.binary = Path(binary).resolve()
        if not self.binary.exists():
            raise FileNotFoundError(f"vtx-mercatus binary not found at {self.binary}")

    def _run(self, *args: str) -> dict[str, Any]:
        cmd = [str(self.binary), "--state-dir", str(self.state_dir), *args]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=15)
        out = (proc.stdout or "").strip()
        try:
            data = json.loads(out) if out else {"ok": False, "error": proc.stderr.strip() or "empty_output"}
        except json.JSONDecodeError:
            data = {"ok": False, "error": f"non_json:{out[:200]}"}
        if proc.returncode != 0 or not data.get("ok"):
            raise VtxMercatusError(str(data.get("error", f"exit_{proc.returncode}")), data)
        return data

    def init(self) -> dict[str, Any]:
        return self._run("init")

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
        return self._run(
            "register-bot",
            "--agent-id", agent_id,
            "--vendor-id", vendor_id,
            "--vendor-acct", str(vendor_acct),
            "--version", version,
            "--models", models,
            "--exec-env", exec_env,
            "--tools", tools,
            "--plugins", plugins,
            "--base-units", str(base_units),
            "--independent", "true" if independent else "false",
        )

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
        return self._run(
            "hire-bot",
            "--hirer", str(hirer),
            "--actor-bot", "true" if actor_bot else "false",
            "--agent-id", agent_id,
            "--meeting", meeting,
            "--hire-mode", hire_mode,
            "--funding", funding,
            "--cap", str(cap),
            "--per-task-cap", str(per_task_cap),
            "--idem", idem,
        )

    def issue_passport(
        self,
        *,
        contract_id: int,
        hirer_label: str,
        plugin_scope: int,
        ttl_ms: int = 600_000,
    ) -> dict[str, Any]:
        return self._run(
            "issue-passport",
            "--contract-id", str(contract_id),
            "--hirer-label", hirer_label,
            "--plugin-scope", str(plugin_scope),
            "--ttl-ms", str(ttl_ms),
        )

    def activate(self, contract_id: int) -> dict[str, Any]:
        return self._run("activate", "--contract-id", str(contract_id))

    def verify_passport(self, passport_id: int, meeting: str) -> dict[str, Any]:
        return self._run("verify-passport", "--passport-id", str(passport_id), "--meeting", meeting)

    def revoke_passport(self, passport_id: int) -> dict[str, Any]:
        return self._run("revoke-passport", "--passport-id", str(passport_id))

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
        return self._run(
            "bind-plugin",
            "--plugin-id", plugin_id,
            "--contract-id", str(contract_id),
            "--tool-mask", str(tool_mask),
            "--user", user,
            "--org", org,
            "--meeting", meeting,
            "--long-term", "true" if long_term else "false",
        )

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
        return self._run(
            "meter",
            "--contract-id", str(contract_id),
            "--vendor", vendor,
            "--model", model,
            "--input-tokens", str(int(input_tokens)),
            "--output-tokens", str(int(output_tokens)),
            "--cached-tokens", str(int(cached_tokens)),
            "--reasoning-tokens", str(int(reasoning_tokens)),
            "--cpu-ms", str(int(cpu_ms)),
            "--gpu-ms", str(int(gpu_ms)),
            "--mem-mb-s", str(int(mem_mb_s)),
            "--tool-calls", str(int(tool_calls)),
            "--idem", idem,
        )

    def record_task(self, *, agent_id: str, success: bool, receipt: str) -> dict[str, Any]:
        return self._run(
            "record-task",
            "--agent-id", agent_id,
            "--success", "true" if success else "false",
            "--receipt", receipt,
        )

    def topup(
        self,
        *,
        approver: int,
        budget_id: int,
        extra: int,
        idem: str,
        actor_bot: bool = False,
    ) -> dict[str, Any]:
        return self._run(
            "topup",
            "--approver", str(approver),
            "--actor-bot", "true" if actor_bot else "false",
            "--budget-id", str(budget_id),
            "--extra", str(extra),
            "--idem", idem,
        )

    def settle(self, *, contract_id: int, idem: str) -> dict[str, Any]:
        return self._run("settle", "--contract-id", str(contract_id), "--idem", idem)

    def status(self) -> dict[str, Any]:
        return self._run("status")
