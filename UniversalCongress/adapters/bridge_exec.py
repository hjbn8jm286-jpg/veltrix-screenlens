"""Mac-local bridge probe. Reports the real local peer nodes; never forges a remote success."""
from __future__ import annotations

import json
import urllib.request
from pathlib import Path
from typing import Any

LOCAL_NODES = (
    ("node-a", "http://127.0.0.1:7792"),
    ("node-b", "http://127.0.0.1:7793"),
)


def _health(url: str) -> dict[str, Any]:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url.rstrip("/") + "/health", timeout=1.5) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            data = json.loads(body) if body.startswith("{") else {"raw": body[:200]}
            return {"ok": resp.status == 200, "url": url, "detail": data}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "url": url, "error": f"{type(exc).__name__}: {exc}"}


def probe_bridge(store: Path | None = None) -> dict[str, Any]:
    nodes = [{"node_id": node_id, **_health(url)} for node_id, url in LOCAL_NODES]
    nodes_up = all(row.get("ok") for row in nodes)
    evidence: dict[str, Any] = {"ok": False}
    if store is not None:
        path = Path(store) / "bridge_live.json"
        if path.is_file():
            try:
                evidence = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                evidence = {"ok": False, "error": "bridge evidence unreadable"}
    if evidence.get("ok") and nodes_up:
        local_status = "LOCAL_READY"
    elif nodes_up:
        local_status = "unverified"
    else:
        local_status = "not_started"
    return {
        "local_nodes": nodes,
        "local_status": local_status,
        "evidence_ok": bool(evidence.get("ok")),
        "remote_wan": "awaiting_user_config",
        "cross_system_execution": local_status,
        "note": "LOCAL_READY means the two local Mac bridge processes paired and synced. It is not a second-machine or WAN clearance.",
        "simulated_remote": False,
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
