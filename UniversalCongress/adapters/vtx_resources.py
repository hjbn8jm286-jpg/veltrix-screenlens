"""VTX OECONOMIA / AERARIUM resource interface — versioned, isolated-state tests.

Does NOT create a shadow authoritative ledger.
Full continuous single-ledger soak / CONTINUITAS acceptance remains PARTIAL/BLOCKED
until the corresponding VTX candidate proves it.
live_market=0 · production_clearance=false
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Optional

DEFAULT_BIN = Path(os.environ.get("VTX_MERCATUS_BIN", "/tmp/vtx-oecon-target/release/vtx-mercatus"))
VTX_TIP_REPO = Path("/Users/dangzihao/Veltrix-VTX-Oeconomia/Veltrix-Native")


def vtx_tip() -> str:
    try:
        return subprocess.check_output(
            ["git", "-C", str(VTX_TIP_REPO), "rev-parse", "--short", "HEAD"], text=True
        ).strip()
    except Exception:
        return "unknown"


class VtxResourceClient:
    """Versioned host interface over vtx-mercatus with ephemeral state-dir."""

    INTERFACE_VERSION = "uc-prometheus-vtx-0.4.0"

    def __init__(self, bin_path: Optional[Path] = None):
        self.bin = Path(bin_path or DEFAULT_BIN)
        self.state_dir: Optional[Path] = None
        self._tmpdir: Optional[tempfile.TemporaryDirectory] = None
        self.last: dict[str, Any] = {}

    def available(self) -> bool:
        return self.bin.is_file()

    def open_isolated(self) -> Path:
        if not self.available():
            raise FileNotFoundError(f"vtx-mercatus missing: {self.bin}")
        self._tmpdir = tempfile.TemporaryDirectory(prefix="uc-vtx-")
        self.state_dir = Path(self._tmpdir.name)
        self._run("init")
        return self.state_dir

    def close(self) -> None:
        if self._tmpdir:
            self._tmpdir.cleanup()
            self._tmpdir = None
            self.state_dir = None

    def _run(self, *args: str) -> dict[str, Any]:
        assert self.state_dir is not None
        proc = subprocess.run(
            [str(self.bin), "--state-dir", str(self.state_dir), *args],
            capture_output=True,
            text=True,
            timeout=30,
        )
        data = json.loads((proc.stdout or "{}").strip() or "{}")
        if proc.returncode != 0 or data.get("ok") is False:
            raise RuntimeError(data.get("error", proc.stderr or f"exit_{proc.returncode}"))
        self.last = data
        return data

    def status(self) -> dict[str, Any]:
        return self._run("status")

    def reserve_and_settle_deterministic(self, *, meeting_label: str, cpu_ms: int = 50) -> dict[str, Any]:
        """Isolated hire→passport→activate→meter→settle path (not continuous ledger claim)."""
        self._run(
            "register-bot",
            "--agent-id",
            "uc-prometheus-worker",
            "--vendor-id",
            "local-vos",
            "--vendor-acct",
            "3",
            "--version",
            "0.4.0",
            "--models",
            "vos-deterministic",
            "--exec-env",
            "subprocess",
            "--tools",
            "cpu_meter",
            "--plugins",
            "vhub",
            "--base-units",
            "1",
            "--independent",
            "true",
        )
        hire = self._run(
            "hire-bot",
            "--hirer",
            "2",
            "--actor-bot",
            "false",
            "--agent-id",
            "uc-prometheus-worker",
            "--meeting",
            meeting_label[:32],
            "--hire-mode",
            "single_task",
            "--funding",
            "budgeted",
            "--cap",
            "200",
            "--per-task-cap",
            "200",
            "--idem",
            f"uc-hire-{meeting_label[:12]}",
        )
        cid = str(hire["contract_id"])
        self._run(
            "issue-passport",
            "--contract-id",
            cid,
            "--hirer-label",
            "uc-prometheus",
            "--plugin-scope",
            "0",
            "--ttl-ms",
            "600000",
        )
        self._run("activate", "--contract-id", cid)
        meter = self._run(
            "meter",
            "--contract-id",
            cid,
            "--vendor",
            "local-vos",
            "--model",
            "vos-deterministic",
            "--input-tokens",
            "0",
            "--output-tokens",
            "0",
            "--cached-tokens",
            "0",
            "--reasoning-tokens",
            "0",
            "--cpu-ms",
            str(cpu_ms),
            "--gpu-ms",
            "0",
            "--mem-mb-s",
            "4",
            "--tool-calls",
            "1",
            "--idem",
            f"uc-meter-{cid}",
        )
        # settle if subcommand exists — probe
        settle: dict[str, Any] = {"attempted": False}
        try:
            settle = self._run(
                "settle",
                "--contract-id",
                cid,
                "--idem",
                f"uc-settle-{cid}",
            )
            settle["attempted"] = True
        except RuntimeError as exc:
            settle = {"attempted": True, "ok": False, "error": str(exc), "note": "settle subcommand/path partial"}
        return {
            "ok": True,
            "interface_version": self.INTERFACE_VERSION,
            "vtx_tip": vtx_tip(),
            "isolated_state": True,
            "continuous_ledger_claimed": False,
            "live_market": 0,
            "contract_id": cid,
            "meter": meter,
            "settle": settle,
            "ledger_authority": "vtx",
            "shadow_ledger": False,
        }
