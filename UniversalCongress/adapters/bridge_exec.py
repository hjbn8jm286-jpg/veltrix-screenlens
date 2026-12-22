"""Veltrix Bridge execution matrix — probe real nodes; never forge remote success."""
from __future__ import annotations

import json
import os
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

BRIDGE_APP = Path(
    os.environ.get(
        "VELTRIX_BRIDGE_APP",
        "/Users/dangzihao/Veltrix-Workspace/projects/Veltrix-Bridge-Build/Veltrix Bridge.app",
    )
)
BRIDGE_BIN = BRIDGE_APP / "Contents" / "MacOS" / "VeltrixBridge"
CODEX_CENTER = os.environ.get("VELTRIX_CODEX_CENTER", "http://127.0.0.1:17941")
VM_BRIDGE = Path.home() / "Veltrix-Workspace" / "runtime" / "vm_bridge.py"
REMOTE_NODE = "192.168.64.3"


def _codex_center_status() -> dict[str, Any]:
    try:
        req = urllib.request.Request(
            CODEX_CENTER.rstrip("/") + "/api/hub/status",
            headers={"X-Network-Center": "hub"},
            method="GET",
        )
        with urllib.request.urlopen(req, timeout=2) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            data = json.loads(body) if body.startswith("{") else {"raw": body[:200]}
            return {"ok": True, "status": resp.status, "task_sample": len(data.get("tasks") or [])}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def _vm_bridge_status() -> dict[str, Any]:
    if not VM_BRIDGE.is_file():
        return {"ok": False, "error": "vm_bridge.py missing"}
    try:
        proc = subprocess.run(
            ["python3", str(VM_BRIDGE), "status"],
            capture_output=True,
            text=True,
            timeout=8,
        )
        text = (proc.stdout or "") + (proc.stderr or "")
        online = "中心在线：是" in text or "ONLINE" in text
        # Parse "在线节点：1/8" if present
        nodes = None
        for line in text.splitlines():
            if "在线节点" in line:
                nodes = line.strip()
                break
        return {
            "ok": proc.returncode == 0,
            "center_online": online,
            "nodes_line": nodes,
            "tail": text[-800:],
            "cross_system_ready": False,  # Mac-only ≠ verified remote fleet
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def probe_bridge() -> dict[str, Any]:
    app_exists = BRIDGE_APP.is_dir()
    bin_exists = BRIDGE_BIN.is_file()
    running = False
    try:
        out = subprocess.check_output(["pgrep", "-lf", "VeltrixBridge"], text=True)
        running = any("VeltrixBridge" in line and "ViewBridge" not in line for line in out.splitlines())
    except subprocess.CalledProcessError:
        running = False

    codex = _codex_center_status()
    vm = _vm_bridge_status()
    remote_nodes = [
        {
            "host": REMOTE_NODE,
            "role": "federation_utm",
            "status": "BRIDGE_BLOCKED",
            "note": "no route / SSH historically; do not forge remote exec",
        }
    ]
    # Local Codex Center up + Mac-only workers still does NOT clear cross-system.
    cross_system = "BLOCKED"
    return {
        "app_exists": app_exists,
        "bin_exists": bin_exists,
        "bin_path": str(BRIDGE_BIN),
        "process_running": running,
        "codex_network_center": {"base": CODEX_CENTER, **codex},
        "vm_bridge": vm,
        "remote_nodes": remote_nodes,
        "cross_system_execution": cross_system,
        "note": "Local/Mac deterministic execution allowed but must not be labeled cross-system",
        "simulated_remote": False,
        "sources": {
            "vm_bridge": str(VM_BRIDGE),
            "bridge_status_doc": "/Users/dangzihao/Veltrix-Convergentia/docs/BRIDGE-STATUS.md",
        },
    }


def run_local_authorized(work_fn, *, label: str) -> dict[str, Any]:
    """Execute in local environment only."""
    result = work_fn()
    return {
        "ok": True,
        "environment": "local",
        "cross_system": False,
        "label": label,
        "result": result,
        "bridge_matrix": probe_bridge(),
    }
