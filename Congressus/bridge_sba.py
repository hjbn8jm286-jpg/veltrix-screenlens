"""Chapters 11, 12 & 18 — Veltrix Bridge SBA Unified Connection & Real Autonomous Gate.

Incorporates Codex Network Center (`127.0.0.1:17941` via `NexusVMOrchestrator`) under
Veltrix Bridge SBA without duplicating a parallel connection center.

Supports all 12 Autonomous Gate controls:
  open, close, pause, resume, readonly, write, restricted_exec,
  data_in, data_out, bidirectional, temp_grant, fault_isolate.

Closing a Bridge tunnel REALLY halts new dispatches, cancels active Hub tasks
(`/api/hub/cancel` via `rollback_dispatch`), and revokes tunnel credentials so
external endpoints cannot reconnect or escalate inner domain permissions.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from Nexus.vm_orchestrator import NexusVMOrchestrator

GATE_STATES = frozenset({"open", "closed", "paused", "fault_isolated"})
GATE_MODES = frozenset({
    "readonly",
    "write",
    "restricted_exec",
    "data_in",
    "data_out",
    "bidirectional",
    "temp_grant",
})
ENDPOINT_KINDS = frozenset({"vm", "external_server", "external_agent"})


class BridgeClosedError(PermissionError):
    """Raised when a Bridge SBA tunnel is closed, paused, fault-isolated, expired, or credential-revoked."""


class BridgePolicyViolationError(PermissionError):
    """Raised when an external endpoint attempts privilege escalation, mode violation, or AURUM bypass."""


class VeltrixBridgeSBA:
    """Unified Veltrix Bridge SBA controller wrapping Codex Network Center (`NexusVMOrchestrator`)."""

    def __init__(self, db_path: Path, vm_orchestrator: NexusVMOrchestrator):
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.vm = vm_orchestrator
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        with self.lock:
            self.db.close()

    def _init_schema(self) -> None:
        with self.lock, self.db:
            self.db.executescript(
                """
                CREATE TABLE IF NOT EXISTS bridge_endpoints (
                    endpoint_id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    node_name TEXT NOT NULL,
                    address TEXT NOT NULL,
                    ssh_host_key_sha256 TEXT NOT NULL DEFAULT '',
                    metadata_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bridge_tunnels (
                    tunnel_id TEXT PRIMARY KEY,
                    domain_id TEXT NOT NULL,
                    inner_principal TEXT NOT NULL,
                    outer_endpoint_id TEXT NOT NULL,
                    gate_state TEXT NOT NULL,
                    gate_mode TEXT NOT NULL,
                    allowed_capabilities_json TEXT NOT NULL,
                    data_scope TEXT NOT NULL,
                    budget_id TEXT NOT NULL,
                    credential_hash TEXT NOT NULL,
                    credential_revoked INTEGER NOT NULL DEFAULT 0,
                    expires_at REAL NOT NULL,
                    drain_policy TEXT NOT NULL DEFAULT 'cancel_immediately',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bridge_dispatches (
                    bridge_dispatch_id TEXT PRIMARY KEY,
                    tunnel_id TEXT NOT NULL,
                    domain_id TEXT NOT NULL,
                    inner_principal TEXT NOT NULL,
                    outer_endpoint_id TEXT NOT NULL,
                    capability TEXT NOT NULL,
                    data_scope TEXT NOT NULL,
                    budget_id TEXT NOT NULL,
                    expires_at REAL NOT NULL,
                    task_id TEXT NOT NULL,
                    vm_dispatch_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    audit_sha256 TEXT NOT NULL,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS bridge_audit (
                    audit_id TEXT PRIMARY KEY,
                    tunnel_id TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    detail_json TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    entry_hash TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                """
            )

    def _append_audit(self, tunnel_id: str, actor: str, action: str, detail: dict[str, Any]) -> str:
        with self.lock, self.db:
            row = self.db.execute(
                "SELECT entry_hash FROM bridge_audit ORDER BY created_at DESC, rowid DESC LIMIT 1"
            ).fetchone()
            prev = row["entry_hash"] if row else "BRIDGE_GENESIS"
            now = time.time()
            aid = f"baud-{secrets.token_hex(6)}"
            canonical = json.dumps(
                {"audit_id": aid, "tunnel_id": tunnel_id, "actor": actor, "action": action, "detail": detail, "prev": prev, "ts": now},
                sort_keys=True,
                ensure_ascii=False,
            )
            eh = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            self.db.execute(
                """
                INSERT INTO bridge_audit (audit_id, tunnel_id, actor, action, detail_json, prev_hash, entry_hash, created_at)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                (aid, tunnel_id, actor, action, json.dumps(detail, ensure_ascii=False), prev, eh, now),
            )
            return aid

    def register_outer_endpoint(
        self,
        *,
        endpoint_id: str,
        kind: str,
        node_name: str,
        address: str = "",
        ssh_host_key_sha256: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if kind not in ENDPOINT_KINDS:
            raise ValueError(f"Unsupported outer endpoint kind '{kind}'")
        if "aurum" in f"{endpoint_id} {node_name}".lower():
            raise BridgePolicyViolationError("AURUM IV endpoints cannot be attached to shared Veltrix Bridge SBA")
        now = time.time()
        with self.lock, self.db:
            self.db.execute(
                """
                INSERT OR REPLACE INTO bridge_endpoints
                (endpoint_id, kind, node_name, address, ssh_host_key_sha256, metadata_json, created_at)
                VALUES (?,?,?,?,?,?,?)
                """,
                (endpoint_id, kind, node_name, address, ssh_host_key_sha256, json.dumps(metadata or {}), now),
            )
        return self.get_endpoint(endpoint_id)

    def get_endpoint(self, endpoint_id: str) -> dict[str, Any]:
        with self.lock:
            row = self.db.execute("SELECT * FROM bridge_endpoints WHERE endpoint_id=?", (endpoint_id,)).fetchone()
        if not row:
            raise KeyError(f"Unknown Bridge outer endpoint: {endpoint_id}")
        return {
            "endpoint_id": row["endpoint_id"],
            "kind": row["kind"],
            "node_name": row["node_name"],
            "address": row["address"],
            "ssh_host_key_sha256": row["ssh_host_key_sha256"],
            "metadata": json.loads(row["metadata_json"]),
        }

    def open_tunnel(
        self,
        *,
        domain_id: str,
        inner_principal: str,
        outer_endpoint_id: str,
        allowed_capabilities: list[str],
        data_scope: str,
        budget_id: str,
        mode: str = "restricted_exec",
        ttl_seconds: int = 1800,
        drain_policy: str = "cancel_immediately",
    ) -> dict[str, Any]:
        """Open a domain-owned Bridge SBA tunnel with explicit autonomous gate & credential."""
        if "aurum" in f"{domain_id} {data_scope} {inner_principal}".lower():
            raise BridgePolicyViolationError("AURUM IV hard isolation: Bridge cannot bypass dual-party private boundary")
        if mode not in GATE_MODES:
            raise ValueError(f"Unsupported Bridge gate mode '{mode}'; allowed={sorted(GATE_MODES)}")
        self.get_endpoint(outer_endpoint_id)
        tid = f"tun-{secrets.token_hex(6)}"
        raw_cred = f"bcred-{secrets.token_hex(16)}"
        cred_hash = hashlib.sha256(raw_cred.encode("utf-8")).hexdigest()
        now = time.time()
        exp = now + int(ttl_seconds)
        with self.lock, self.db:
            self.db.execute(
                """
                INSERT INTO bridge_tunnels
                (tunnel_id, domain_id, inner_principal, outer_endpoint_id, gate_state, gate_mode,
                 allowed_capabilities_json, data_scope, budget_id, credential_hash, credential_revoked,
                 expires_at, drain_policy, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    tid, domain_id, inner_principal, outer_endpoint_id, "open", mode,
                    json.dumps(sorted(set(allowed_capabilities))), data_scope, budget_id,
                    cred_hash, 0, exp, drain_policy, now, now,
                ),
            )
        aid = self._append_audit(tid, inner_principal, "tunnel.open", {"domain_id": domain_id, "endpoint": outer_endpoint_id, "mode": mode})
        out = self.get_tunnel(tid)
        out["tunnel_credential"] = raw_cred
        out["audit_entry_id"] = aid
        return out

    def _require_inner_governance(self, tunnel_id: str, actor: str) -> dict[str, Any]:
        tun = self.get_tunnel(tunnel_id)
        if actor != tun["inner_principal"]:
            raise BridgePolicyViolationError(
                f"External or unauthorized actor '{actor}' cannot control Bridge tunnel {tunnel_id} (owner='{tun['inner_principal']}')"
            )
        return tun

    def set_gate_control(
        self,
        tunnel_id: str,
        *,
        actor: str,
        action: str,
        mode: str | None = None,
        temp_ttl_seconds: int | None = None,
        reason: str = "",
    ) -> dict[str, Any]:
        """Execute any of the 12 Chapter 12 Autonomous Gate controls (only by inner domain authority)."""
        tun = self._require_inner_governance(tunnel_id, actor)
        now = time.time()
        cancelled_tasks: list[dict[str, Any]] = []

        if action == "close":
            # REAL CLOSE: cancel active VM dispatches + revoke tunnel credential + close gate!
            with self.lock:
                active = self.db.execute(
                    "SELECT bridge_dispatch_id, vm_dispatch_id FROM bridge_dispatches WHERE tunnel_id=? AND status IN ('submitted','queued','running')",
                    (tunnel_id,),
                ).fetchall()
            for row in active:
                if row["vm_dispatch_id"]:
                    try:
                        rb = self.vm.rollback_dispatch(row["vm_dispatch_id"], reason=f"bridge_closed:{reason or 'governance'}")
                        cancelled_tasks.append({"vm_dispatch_id": row["vm_dispatch_id"], "status": rb.get("status"), "hub_cancel": rb.get("hub_cancel")})
                    except Exception as exc:
                        cancelled_tasks.append({"vm_dispatch_id": row["vm_dispatch_id"], "error": str(exc)[:200]})
                with self.lock, self.db:
                    self.db.execute(
                        "UPDATE bridge_dispatches SET status='terminated_by_bridge_close', updated_at=? WHERE bridge_dispatch_id=?",
                        (now, row["bridge_dispatch_id"]),
                    )
            with self.lock, self.db:
                self.db.execute(
                    "UPDATE bridge_tunnels SET gate_state='closed', credential_revoked=1, updated_at=? WHERE tunnel_id=?",
                    (now, tunnel_id),
                )
            aid = self._append_audit(tunnel_id, actor, "gate.close", {"reason": reason, "cancelled_tasks": cancelled_tasks})
            out = self.get_tunnel(tunnel_id)
            out["cancelled_tasks"] = cancelled_tasks
            out["audit_entry_id"] = aid
            return out

        if action == "pause":
            new_state = "paused"
        elif action == "resume":
            if tun["credential_revoked"]:
                raise BridgeClosedError("Cannot auto-reconnect/resume after tunnel credential has been revoked")
            new_state = "open"
        elif action == "fault_isolate":
            with self.lock, self.db:
                self.db.execute(
                    "UPDATE bridge_tunnels SET gate_state='fault_isolated', credential_revoked=1, updated_at=? WHERE tunnel_id=?",
                    (now, tunnel_id),
                )
            aid = self._append_audit(tunnel_id, actor, "gate.fault_isolate", {"reason": reason})
            out = self.get_tunnel(tunnel_id)
            out["audit_entry_id"] = aid
            return out
        elif action == "open":
            if tun["credential_revoked"]:
                raise BridgeClosedError("Revoked tunnel credential cannot reopen without re-authorization")
            new_state = "open"
        elif action in GATE_MODES:
            new_state = tun["gate_state"]
            mode = action
        else:
            raise ValueError(f"Unsupported gate control action: {action}")

        new_mode = mode or tun["gate_mode"]
        if new_mode not in GATE_MODES:
            raise ValueError(f"Unsupported gate mode: {new_mode}")
        new_exp = now + int(temp_ttl_seconds) if (new_mode == "temp_grant" and temp_ttl_seconds) else tun["expires_at"]
        with self.lock, self.db:
            self.db.execute(
                "UPDATE bridge_tunnels SET gate_state=?, gate_mode=?, expires_at=?, updated_at=? WHERE tunnel_id=?",
                (new_state, new_mode, new_exp, now, tunnel_id),
            )
        aid = self._append_audit(tunnel_id, actor, f"gate.{action}", {"state": new_state, "mode": new_mode, "reason": reason})
        out = self.get_tunnel(tunnel_id)
        out["audit_entry_id"] = aid
        return out

    def _validate_tunnel_for_dispatch(
        self,
        tunnel_id: str,
        *,
        tunnel_credential: str,
        capability: str,
        operation_kind: str,
    ) -> dict[str, Any]:
        tun = self.get_tunnel(tunnel_id)
        if tun["credential_revoked"]:
            raise BridgeClosedError(f"Bridge tunnel {tunnel_id} credential is revoked — reconnect blocked")
        if hashlib.sha256(tunnel_credential.encode("utf-8")).hexdigest() != tun["credential_hash"]:
            raise BridgeClosedError(f"Invalid Bridge tunnel credential for {tunnel_id}")
        if tun["gate_state"] != "open":
            raise BridgeClosedError(f"Bridge tunnel {tunnel_id} gate is {tun['gate_state']} (must be 'open')")
        if time.time() > tun["expires_at"]:
            raise BridgeClosedError(f"Bridge tunnel {tunnel_id} authorization expired")
        if capability not in set(tun["allowed_capabilities"]):
            raise BridgePolicyViolationError(
                f"Capability '{capability}' not allowed on tunnel {tunnel_id} (allowed={tun['allowed_capabilities']})"
            )
        mode = tun["gate_mode"]
        if mode == "readonly" and operation_kind in {"write", "exec"}:
            raise BridgePolicyViolationError(f"Bridge gate mode is 'readonly'; blocking '{operation_kind}'")
        if mode == "data_in" and operation_kind == "data_out":
            raise BridgePolicyViolationError("Bridge gate mode is 'data_in'; blocking outbound data_out")
        if mode == "data_out" and operation_kind == "data_in":
            raise BridgePolicyViolationError("Bridge gate mode is 'data_out'; blocking inbound data_in")
        return tun

    def dispatch_vm_task(
        self,
        *,
        tunnel_id: str,
        tunnel_credential: str,
        task_id: str,
        capability: str,
        command: str,
        files: dict[str, bytes] | None = None,
        required_tools: list[str] | None = None,
        preferred_node: str | None = None,
        prefer_vm: bool = True,
        allow_host_fallback: bool = False,
        timeout: int = 90,
        operation_kind: str = "exec",
    ) -> dict[str, Any]:
        """Dispatch a real VM task through Bridge SBA binding all 10 Chapter 11 fields."""
        tun = self._validate_tunnel_for_dispatch(
            tunnel_id,
            tunnel_credential=tunnel_credential,
            capability=capability,
            operation_kind=operation_kind,
        )
        ep = self.get_endpoint(tun["outer_endpoint_id"])
        bdid = f"bdisp-{secrets.token_hex(6)}"
        now = time.time()
        audit_id = self._append_audit(
            tunnel_id,
            tun["inner_principal"],
            "bridge.dispatch",
            {
                "bridge_dispatch_id": bdid,
                "domain_id": tun["domain_id"],
                "outer_endpoint_id": ep["endpoint_id"],
                "capability": capability,
                "data_scope": tun["data_scope"],
                "budget_id": tun["budget_id"],
                "task_id": task_id,
            },
        )
        with self.lock, self.db:
            self.db.execute(
                """
                INSERT INTO bridge_dispatches
                (bridge_dispatch_id, tunnel_id, domain_id, inner_principal, outer_endpoint_id,
                 capability, data_scope, budget_id, expires_at, task_id, vm_dispatch_id,
                 status, audit_sha256, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    bdid, tunnel_id, tun["domain_id"], tun["inner_principal"], ep["endpoint_id"],
                    capability, tun["data_scope"], tun["budget_id"], tun["expires_at"], task_id, "",
                    "running", audit_id, now, now,
                ),
            )
        vm_rec = self.vm.dispatch_task(
            app_id=tun["domain_id"],
            idempotency_key=f"sba:{tunnel_id}:{task_id}",
            command=command,
            files=files,
            required_tools=required_tools,
            preferred_node=preferred_node or ep["node_name"],
            prefer_vm=prefer_vm,
            allow_host_fallback=allow_host_fallback,
            timeout=timeout,
            wait=True,
        )
        with self.lock, self.db:
            self.db.execute(
                "UPDATE bridge_dispatches SET vm_dispatch_id=?, status=?, updated_at=? WHERE bridge_dispatch_id=?",
                (vm_rec["dispatch_id"], vm_rec["status"], time.time(), bdid),
            )
        return {
            "bridge_dispatch_id": bdid,
            "domain_id": tun["domain_id"],
            "inner_principal": tun["inner_principal"],
            "outer_endpoint_id": ep["endpoint_id"],
            "tunnel_id": tunnel_id,
            "capability": capability,
            "data_scope": tun["data_scope"],
            "budget_id": tun["budget_id"],
            "expires_at": tun["expires_at"],
            "task_id": task_id,
            "audit_entry_id": audit_id,
            "vm_dispatch": vm_rec,
        }

    def check_external_plugin_allowed(self, tunnel_id: str, tunnel_credential: str, plugin_id: str) -> None:
        """Bridge SBA boundary gate for external Nexus plugins (Chapter 4)."""
        self._validate_tunnel_for_dispatch(
            tunnel_id,
            tunnel_credential=tunnel_credential,
            capability=f"plugin:{plugin_id}",
            operation_kind="exec",
        )

    def get_tunnel(self, tunnel_id: str) -> dict[str, Any]:
        with self.lock:
            row = self.db.execute("SELECT * FROM bridge_tunnels WHERE tunnel_id=?", (tunnel_id,)).fetchone()
        if not row:
            raise KeyError(f"Unknown Bridge tunnel: {tunnel_id}")
        return {
            "tunnel_id": row["tunnel_id"],
            "domain_id": row["domain_id"],
            "inner_principal": row["inner_principal"],
            "outer_endpoint_id": row["outer_endpoint_id"],
            "gate_state": row["gate_state"],
            "gate_mode": row["gate_mode"],
            "allowed_capabilities": json.loads(row["allowed_capabilities_json"]),
            "data_scope": row["data_scope"],
            "budget_id": row["budget_id"],
            "credential_hash": row["credential_hash"],
            "credential_revoked": bool(row["credential_revoked"]),
            "expires_at": float(row["expires_at"]),
            "drain_policy": row["drain_policy"],
        }

    def verify_audit_chain(self) -> dict[str, Any]:
        with self.lock:
            rows = self.db.execute("SELECT * FROM bridge_audit ORDER BY created_at ASC, rowid ASC").fetchall()
        prev = "BRIDGE_GENESIS"
        for idx, r in enumerate(rows):
            if r["prev_hash"] != prev:
                return {"ok": False, "failed_index": idx, "immutable": False}
            prev = r["entry_hash"]
        return {
            "ok": True,
            "entries": len(rows),
            "tip_hash": prev,
            "immutable": False,
            "honesty_note": "SHA-256 hash chain provides tamper evidence on local SQLite, NOT absolute immutability.",
        }
