"""In-repo cross-system bridge protocol with a local loopback peer.

Loopback success is not live cross-system clearance. bridge_cross_system stays
BLOCKED until a real external node is present and verified.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time
from typing import Any, Optional

from ..engine import CongressError

PROTOCOL = "vlens-cross-bridge-1"


def _digest(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


class LoopbackBridge:
    def __init__(self) -> None:
        self.peers: dict[str, dict[str, Any]] = {}
        self.receipts: list[dict[str, Any]] = []

    def register_peer(self, peer_id: str, *, isolation: str = "") -> dict[str, Any]:
        self.peers[peer_id] = {"peer_id": peer_id, "isolation": isolation, "online": True}
        return dict(self.peers[peer_id])

    def dispatch(
        self,
        *,
        source: str,
        target: str,
        action: str,
        payload: dict[str, Any],
        rights_ok: bool,
        source_isolation: str = "",
        target_isolation: str = "",
    ) -> dict[str, Any]:
        if not rights_ok:
            raise CongressError("RIGHTS", "bridge dispatch requires an explicit rights grant")
        if source_isolation == "aurum_vita" or target_isolation == "aurum_vita":
            raise CongressError("AURUM", "AURUM VITA subjects cannot cross the bridge")
        if target not in self.peers or not self.peers[target]["online"]:
            raise CongressError("PEER", "target peer is not registered")
        if self.peers[target].get("isolation") == "aurum_vita":
            raise CongressError("AURUM", "AURUM VITA peer refused")
        envelope = {
            "protocol": PROTOCOL,
            "dispatch_id": "dsp_" + secrets.token_hex(6),
            "source": source,
            "target": target,
            "action": action,
            "payload": payload,
            "ts": time.time(),
        }
        receipt = {
            "ok": True,
            "protocol": PROTOCOL,
            "dispatch_id": envelope["dispatch_id"],
            "target": target,
            "echo_sha256": _digest(envelope),
            "environment": "loopback",
            "cross_system": False,
            "live_external_node": False,
        }
        self.receipts.append(receipt)
        return receipt

    def status(self) -> dict[str, Any]:
        return {
            "protocol": PROTOCOL,
            "implementation": "loopback",
            "peers": list(self.peers.values()),
            "receipts": len(self.receipts),
            "cross_system_execution": "BLOCKED",
            "live_external_node": False,
            "note": "In-repo loopback protocol is implemented; live cross-system execution stays BLOCKED without a verified external node",
        }


def live_bridge_status(probe: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    probe = probe or {}
    return {
        "cross_system_execution": "BLOCKED",
        "live_external_node": False,
        "loopback_protocol": PROTOCOL,
        "probe": probe,
    }
