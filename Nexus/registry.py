"""Unified Nexus Plugin Hub (Section 3 — Replaces duplicate Dialogue/Entity plugin centers).

Single source of truth for plugin registration, discovery, install request/approval,
per-app authorization, invocation, semver update, rollback, and uninstall.

Reuses Forge.plugin_forge.PluginForge for authoring, AST static security scanning,
isolated `python3 -B -I` sandbox testing/execution, and versioned rollback — never
duplicating a second sandbox or plugin center.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

from Dialogue.resources import DiskGuard, ResourceLimitError
from Forge.plugin_forge import PluginForge, PluginSecurityError, static_security_scan
from . import NEXUS_VERSION, PLUGIN_HUB_SCHEMA

NEXUS_PLUGIN_KINDS = frozenset({
    "mcp_server",
    "skill",
    "api_adapter",
    "cli_adapter",
    "external_agent",
    "custom",
    "vos_service",
})

# Security-critical capabilities that require explicit admin/human authorization.
RESTRICTED_CAPABILITIES = frozenset({
    "shell.exec",
    "filesystem.write_authorized",
    "vm.dispatch",
    "external_agent.delegate",
    "vos.ipc_write",
})

# Chapter 4 unified 7-state plugin lifecycle (CONGRESSUS 0.0.6).
PLUGIN_LIFECYCLE_STATES = (
    "REGISTERED",
    "APPROVAL_PENDING",
    "INSTALLED",
    "AUTHORIZED",
    "ACTIVE",
    "SUSPENDED",
    "UNINSTALLED",
)

EXTERNAL_BRIDGE_PLUGIN_KINDS = frozenset({"mcp_server", "api_adapter", "external_agent"})

# AURUM IV hard privacy boundary (consistent with Romantica C1 / SHARED.md).
FORBIDDEN_PRIVACY_DOMAINS = frozenset({"aurum.private_chat", "aurum.private_keys", "aurum.private_letters", "aurum.private_call"})


class NexusPermissionError(PermissionError):
    """Raised when an application or agent violates Nexus plugin ACLs."""


class NexusPluginHub:
    """Unified Nexus registry + 7-state lifecycle engine delegating forged code plugins to Forge.PluginForge."""

    def __init__(
        self,
        db_path: Path,
        plugin_root: Path,
        *,
        plugin_forge: PluginForge | None = None,
        disk_guard: DiskGuard | None = None,
        bridge_policy_checker: Callable[[str, str, str], None] | None = None,
        budget_meter: Callable[[str, str, int], None] | None = None,
    ):
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.root = Path(plugin_root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.disk = disk_guard or DiskGuard()
        self.forge = plugin_forge or PluginForge(
            self.root / "forged.db", self.root / "forged-store", disk_guard=self.disk
        )
        self._bridge_policy_checker = bridge_policy_checker
        self._budget_meter = budget_meter
        self._plugin_budgets: dict[str, dict[str, int]] = {}
        self.lock = threading.RLock()
        self._local_handlers: dict[tuple[str, str], Callable[[str, dict], Any]] = {}
        self.db = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self._init_schema()

    def set_bridge_policy_checker(self, checker: Callable[[str, str, str], None] | None) -> None:
        """Attach a Veltrix Bridge SBA boundary checker enforced on external plugin calls."""
        self._bridge_policy_checker = checker

    def set_plugin_budget(self, plugin_id: str, max_calls: int, *, budget_id: str = "") -> dict:
        """Bind a per-plugin execution budget cap (integrates with local-budget budgeting)."""
        with self.lock:
            self._plugin_budgets[plugin_id] = {"limit": int(max_calls), "used": 0, "budget_id": budget_id}
            return dict(self._plugin_budgets[plugin_id])

    def close(self) -> None:
        with self.lock:
            self.db.close()

    def _init_schema(self) -> None:
        with self.lock, self.db:
            self.db.executescript(
                """
                CREATE TABLE IF NOT EXISTS nexus_plugins (
                    plugin_id TEXT NOT NULL,
                    version TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    runtime_mode TEXT NOT NULL,
                    capabilities_json TEXT NOT NULL,
                    permissions_json TEXT NOT NULL,
                    dependencies_json TEXT NOT NULL,
                    provider_app_id TEXT NOT NULL,
                    author_agent_id TEXT NOT NULL,
                    source_sha256 TEXT NOT NULL,
                    manifest_json TEXT NOT NULL,
                    state TEXT NOT NULL,
                    installed INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (plugin_id, version)
                );
                CREATE TABLE IF NOT EXISTS nexus_active_versions (
                    plugin_id TEXT PRIMARY KEY,
                    active_version TEXT NOT NULL,
                    previous_version TEXT,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS nexus_install_requests (
                    request_id TEXT PRIMARY KEY,
                    plugin_id TEXT NOT NULL,
                    version TEXT NOT NULL,
                    requester_app_id TEXT NOT NULL,
                    requester_agent_id TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    state TEXT NOT NULL,
                    approver TEXT,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS nexus_app_grants (
                    app_id TEXT NOT NULL,
                    plugin_id TEXT NOT NULL,
                    allowed_capabilities_json TEXT NOT NULL,
                    granted_by TEXT NOT NULL,
                    granted_at REAL NOT NULL,
                    PRIMARY KEY (app_id, plugin_id)
                );
                CREATE TABLE IF NOT EXISTS nexus_invocations (
                    invoke_id TEXT PRIMARY KEY,
                    plugin_id TEXT NOT NULL,
                    version TEXT NOT NULL,
                    caller_app_id TEXT NOT NULL,
                    caller_agent_id TEXT NOT NULL,
                    capability TEXT NOT NULL,
                    ok INTEGER NOT NULL,
                    output_sha256 TEXT NOT NULL,
                    elapsed_seconds REAL NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS nexus_lifecycle_audit (
                    audit_id TEXT PRIMARY KEY,
                    plugin_id TEXT NOT NULL,
                    version TEXT NOT NULL,
                    from_state TEXT NOT NULL,
                    to_state TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                """
            )
            cols = {r[1] for r in self.db.execute("PRAGMA table_info(nexus_plugins)").fetchall()}
            if "lifecycle_state" not in cols:
                self.db.execute("ALTER TABLE nexus_plugins ADD COLUMN lifecycle_state TEXT NOT NULL DEFAULT 'REGISTERED'")

    def _record_lifecycle(
        self,
        plugin_id: str,
        version: str,
        to_state: str,
        *,
        actor: str = "nexus-governance",
        reason: str = "",
    ) -> None:
        if to_state not in PLUGIN_LIFECYCLE_STATES:
            raise ValueError(f"Invalid lifecycle state: {to_state}")
        now = time.time()
        row = self.db.execute(
            "SELECT lifecycle_state FROM nexus_plugins WHERE plugin_id=? AND version=?",
            (plugin_id, version),
        ).fetchone()
        prev = row["lifecycle_state"] if row else "NONE"
        self.db.execute(
            "UPDATE nexus_plugins SET lifecycle_state=?, updated_at=? WHERE plugin_id=? AND version=?",
            (to_state, now, plugin_id, version),
        )
        self.db.execute(
            """
            INSERT INTO nexus_lifecycle_audit
            (audit_id, plugin_id, version, from_state, to_state, actor, reason, created_at)
            VALUES (?,?,?,?,?,?,?,?)
            """,
            (f"nla-{secrets.token_hex(6)}", plugin_id, version, prev, to_state, actor, reason[:240], now),
        )

    @staticmethod
    def _validate_kind(kind: str) -> None:
        if kind not in NEXUS_PLUGIN_KINDS:
            raise ValueError(f"Unsupported Nexus plugin kind '{kind}'; allowed={sorted(NEXUS_PLUGIN_KINDS)}")

    @staticmethod
    def _check_privacy_boundary(capabilities: list[str], permissions: list[str]) -> None:
        bad = (set(capabilities) | set(permissions)) & FORBIDDEN_PRIVACY_DOMAINS
        if bad:
            raise NexusPermissionError(f"Plugin violates AURUM IV privacy boundary: {sorted(bad)}")

    def register_service_plugin(
        self,
        *,
        plugin_id: str,
        version: str,
        kind: str,
        capabilities: list[str],
        permissions: list[str],
        provider_app_id: str,
        author_agent_id: str,
        handler: Callable[[str, dict], Any],
        dependencies: list[str] | None = None,
        runtime_mode: str = "host_bridge",
        auto_install: bool = True,
        metadata: dict | None = None,
    ) -> dict:
        """Register an MCP/API/CLI/external_agent/vos_service/custom adapter into Nexus."""
        self._validate_kind(kind)
        if not callable(handler):
            raise ValueError("handler must be callable")
        if not plugin_id or not version:
            raise ValueError("plugin_id and version required")
        caps = sorted(set(capabilities or []))
        perms = sorted(set(permissions or []))
        if not caps:
            raise ValueError("Plugin must declare at least one capability")
        self._check_privacy_boundary(caps, perms)
        deps = sorted(set(dependencies or []))
        manifest = {
            "schemaVersion": PLUGIN_HUB_SCHEMA,
            "pluginID": plugin_id,
            "version": version,
            "kind": kind,
            "runtime_mode": runtime_mode,
            "capabilities": caps,
            "permissions": perms,
            "dependencies": deps,
            "provider_app_id": provider_app_id,
            "author_agent_id": author_agent_id,
            "metadata": metadata or {},
        }
        digest = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode("utf-8")).hexdigest()
        now = time.time()
        with self.lock, self.db:
            prev_row = self.db.execute(
                "SELECT active_version FROM nexus_active_versions WHERE plugin_id=?", (plugin_id,)
            ).fetchone()
            prev_ver = prev_row["active_version"] if prev_row else None
            self.db.execute(
                """
                INSERT OR REPLACE INTO nexus_plugins
                (plugin_id, version, kind, runtime_mode, capabilities_json, permissions_json,
                 dependencies_json, provider_app_id, author_agent_id, source_sha256, manifest_json,
                 state, installed, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    plugin_id, version, kind, runtime_mode,
                    json.dumps(caps), json.dumps(perms), json.dumps(deps),
                    provider_app_id, author_agent_id, digest, json.dumps(manifest, ensure_ascii=False),
                    "enabled" if auto_install else "registered",
                    1 if auto_install else 0, now, now,
                ),
            )
            if auto_install:
                self.db.execute(
                    """
                    INSERT OR REPLACE INTO nexus_active_versions
                    (plugin_id, active_version, previous_version, updated_at)
                    VALUES (?,?,?,?)
                    """,
                    (plugin_id, version, prev_ver if prev_ver != version else None, now),
                )
            self._local_handlers[(plugin_id, version)] = handler
            self._record_lifecycle(
                plugin_id,
                version,
                "ACTIVE" if auto_install else "REGISTERED",
                actor=author_agent_id,
                reason="register_service_plugin",
            )
        return {
            "plugin_id": plugin_id,
            "version": version,
            "kind": kind,
            "runtime_mode": runtime_mode,
            "capabilities": caps,
            "source_sha256": digest,
            "installed": bool(auto_install),
            "state": "enabled" if auto_install else "registered",
            "lifecycle_state": "ACTIVE" if auto_install else "REGISTERED",
        }

    def register_forged_plugin(
        self,
        *,
        author_agent_id: str,
        author_permissions: list[str],
        verifier_agent_id: str,
        provider_app_id: str,
        manifest: dict,
        source_code: str,
        test_code: str,
        capabilities: list[str] | None = None,
    ) -> dict:
        """Delegate code plugin authoring, AST security scan, and sandbox test to Forge.PluginForge,
        then publish the verified plugin into the unified Nexus registry."""
        kind = str(manifest.get("kind") or "skill")
        self._validate_kind(kind)
        caps = sorted(set(capabilities or [f"plugin.{manifest['pluginID']}", str(manifest.get("entrypoint") or "run")]))
        perms = sorted(set(manifest.get("permissions") or []))
        self._check_privacy_boundary(caps, perms)

        # Static scan + isolated `python3 -B -I` unittest via Forge.PluginForge (no duplicate engine).
        authored = self.forge.author_plugin(
            author_agent_id, author_permissions, manifest, source_code, test_code
        )
        verified = self.forge.verify_and_enable(
            manifest["pluginID"], manifest["version"], verifier_agent_id=verifier_agent_id
        )
        now = time.time()
        with self.lock, self.db:
            prev_row = self.db.execute(
                "SELECT active_version FROM nexus_active_versions WHERE plugin_id=?",
                (manifest["pluginID"],),
            ).fetchone()
            prev_ver = prev_row["active_version"] if prev_row else None
            self.db.execute(
                """
                INSERT OR REPLACE INTO nexus_plugins
                (plugin_id, version, kind, runtime_mode, capabilities_json, permissions_json,
                 dependencies_json, provider_app_id, author_agent_id, source_sha256, manifest_json,
                 state, installed, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    manifest["pluginID"], manifest["version"], kind, "forge_sandbox",
                    json.dumps(caps), json.dumps(perms),
                    json.dumps(sorted(set(manifest.get("dependencies") or []))),
                    provider_app_id, author_agent_id, authored["source_sha256"],
                    json.dumps(manifest, ensure_ascii=False),
                    "enabled", 1, now, now,
                ),
            )
            self.db.execute(
                """
                INSERT OR REPLACE INTO nexus_active_versions
                (plugin_id, active_version, previous_version, updated_at)
                VALUES (?,?,?,?)
                """,
                (manifest["pluginID"], manifest["version"], prev_ver if prev_ver != manifest["version"] else None, now),
            )
            self._record_lifecycle(
                manifest["pluginID"],
                manifest["version"],
                "INSTALLED",
                actor=verifier_agent_id,
                reason="register_forged_plugin_verified",
            )
        return {
            "plugin_id": manifest["pluginID"],
            "version": manifest["version"],
            "kind": kind,
            "runtime_mode": "forge_sandbox",
            "capabilities": caps,
            "authored": authored,
            "verified": verified,
            "state": "enabled",
            "lifecycle_state": "INSTALLED",
            "simulated": False,
        }

    def discover(
        self,
        *,
        kind: str | None = None,
        capability: str | None = None,
        query: str | None = None,
        installed_only: bool = False,
    ) -> list[dict]:
        """Discover plugins across all 7 Nexus kinds by kind, capability, or keyword."""
        with self.lock:
            rows = self.db.execute(
                """
                SELECT p.*, a.active_version, a.previous_version
                FROM nexus_plugins p
                LEFT JOIN nexus_active_versions a ON p.plugin_id = a.plugin_id
                ORDER BY p.plugin_id, p.updated_at DESC
                """
            ).fetchall()
        results = []
        q = (query or "").strip().lower()
        for r in rows:
            if r["state"] == "uninstalled":
                continue
            if installed_only and not r["installed"]:
                continue
            if kind and r["kind"] != kind:
                continue
            caps = json.loads(r["capabilities_json"])
            if capability and capability not in caps:
                continue
            if q and q not in r["plugin_id"].lower() and q not in " ".join(caps).lower() and q not in r["kind"].lower():
                continue
            results.append({
                "plugin_id": r["plugin_id"],
                "version": r["version"],
                "active_version": r["active_version"],
                "previous_version": r["previous_version"],
                "kind": r["kind"],
                "runtime_mode": r["runtime_mode"],
                "capabilities": caps,
                "permissions": json.loads(r["permissions_json"]),
                "dependencies": json.loads(r["dependencies_json"]),
                "provider_app_id": r["provider_app_id"],
                "author_agent_id": r["author_agent_id"],
                "source_sha256": r["source_sha256"],
                "state": r["state"],
                "lifecycle_state": r["lifecycle_state"] if "lifecycle_state" in r.keys() else ("ACTIVE" if r["installed"] else "REGISTERED"),
                "installed": bool(r["installed"]),
            })
        return results

    def request_install(
        self,
        plugin_id: str,
        version: str,
        requester_app_id: str,
        requester_agent_id: str,
        reason: str,
    ) -> dict:
        """Application Agent submits a formal install request for a discovered Nexus plugin."""
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM nexus_plugins WHERE plugin_id=? AND version=?",
                (plugin_id, version),
            ).fetchone()
            if not row:
                raise KeyError(f"Plugin {plugin_id}@{version} not found in Nexus")
        rid = f"nreq-{secrets.token_hex(6)}"
        now = time.time()
        with self.lock, self.db:
            self.db.execute(
                """
                INSERT INTO nexus_install_requests
                (request_id, plugin_id, version, requester_app_id, requester_agent_id,
                 reason, state, approver, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (rid, plugin_id, version, requester_app_id, requester_agent_id,
                 str(reason)[:300], "pending", None, now, now),
            )
            self._record_lifecycle(plugin_id, version, "APPROVAL_PENDING", actor=requester_agent_id, reason=reason)
        return {
            "request_id": rid,
            "plugin_id": plugin_id,
            "version": version,
            "requester_app_id": requester_app_id,
            "state": "pending",
            "lifecycle_state": "APPROVAL_PENDING",
        }

    def approve_install(self, request_id: str, approver: str, *, grant_capabilities: list[str] | None = None) -> dict:
        """Approve a pending install request, mark plugin installed/active, and grant app ACL."""
        with self.lock:
            req = self.db.execute(
                "SELECT * FROM nexus_install_requests WHERE request_id=?", (request_id,)
            ).fetchone()
            if not req:
                raise KeyError(f"Unknown install request: {request_id}")
            if req["state"] != "pending":
                raise ValueError(f"Install request {request_id} is {req['state']}, not pending")
            plug = self.db.execute(
                "SELECT * FROM nexus_plugins WHERE plugin_id=? AND version=?",
                (req["plugin_id"], req["version"]),
            ).fetchone()
            if not plug:
                raise KeyError("Target plugin disappeared")
        caps = grant_capabilities or json.loads(plug["capabilities_json"])
        now = time.time()
        with self.lock, self.db:
            prev_row = self.db.execute(
                "SELECT active_version FROM nexus_active_versions WHERE plugin_id=?",
                (req["plugin_id"],),
            ).fetchone()
            prev_ver = prev_row["active_version"] if prev_row else None
            self.db.execute(
                "UPDATE nexus_install_requests SET state='approved', approver=?, updated_at=? WHERE request_id=?",
                (approver, now, request_id),
            )
            self.db.execute(
                "UPDATE nexus_plugins SET installed=1, state='enabled', updated_at=? WHERE plugin_id=? AND version=?",
                (now, req["plugin_id"], req["version"]),
            )
            self.db.execute(
                "INSERT OR REPLACE INTO nexus_active_versions (plugin_id, active_version, previous_version, updated_at) VALUES (?,?,?,?)",
                (req["plugin_id"], req["version"], prev_ver if prev_ver != req["version"] else None, now),
            )
            self.db.execute(
                """
                INSERT OR REPLACE INTO nexus_app_grants
                (app_id, plugin_id, allowed_capabilities_json, granted_by, granted_at)
                VALUES (?,?,?,?,?)
                """,
                (req["requester_app_id"], req["plugin_id"], json.dumps(sorted(set(caps))), approver, now),
            )
            self._record_lifecycle(req["plugin_id"], req["version"], "INSTALLED", actor=approver, reason="approved_install")
            self._record_lifecycle(req["plugin_id"], req["version"], "AUTHORIZED", actor=approver, reason=f"granted:{req['requester_app_id']}")
            self._record_lifecycle(req["plugin_id"], req["version"], "ACTIVE", actor=approver, reason="activated_post_approval")
        return {
            "request_id": request_id,
            "plugin_id": req["plugin_id"],
            "version": req["version"],
            "app_id": req["requester_app_id"],
            "granted_capabilities": sorted(set(caps)),
            "approver": approver,
            "state": "approved",
            "lifecycle_state": "ACTIVE",
        }

    def authorize_app(
        self,
        app_id: str,
        plugin_id: str,
        allowed_capabilities: list[str],
        *,
        granted_by: str = "nexus-governance",
    ) -> dict:
        if app_id in {"aurum-iv", "aurum_iv"}:
            raise NexusPermissionError("AURUM IV is strictly isolated from shared Nexus plugin grants")
        with self.lock:
            row = self.db.execute(
                "SELECT active_version FROM nexus_active_versions WHERE plugin_id=?", (plugin_id,)
            ).fetchone()
            if not row:
                raise KeyError(f"Plugin '{plugin_id}' is not installed/active in Nexus")
            plug = self.db.execute(
                "SELECT capabilities_json FROM nexus_plugins WHERE plugin_id=? AND version=?",
                (plugin_id, row["active_version"]),
            ).fetchone()
        declared = set(json.loads(plug["capabilities_json"]))
        req_caps = set(allowed_capabilities or [])
        if not req_caps or not req_caps <= declared:
            raise ValueError(f"Requested capabilities {sorted(req_caps)} not declared by {plugin_id} ({sorted(declared)})")
        now = time.time()
        with self.lock, self.db:
            self.db.execute(
                """
                INSERT OR REPLACE INTO nexus_app_grants
                (app_id, plugin_id, allowed_capabilities_json, granted_by, granted_at)
                VALUES (?,?,?,?,?)
                """,
                (app_id, plugin_id, json.dumps(sorted(req_caps)), granted_by, now),
            )
            self._record_lifecycle(plugin_id, row["active_version"], "AUTHORIZED", actor=granted_by, reason=f"authorize:{app_id}")
            self._record_lifecycle(plugin_id, row["active_version"], "ACTIVE", actor=granted_by, reason="ready_for_invocation")
        return {"app_id": app_id, "plugin_id": plugin_id, "allowed_capabilities": sorted(req_caps), "granted_by": granted_by, "lifecycle_state": "ACTIVE"}

    def suspend_plugin(self, plugin_id: str, *, actor: str = "nexus-governance", reason: str = "suspended") -> dict:
        """Transition an active plugin to SUSPENDED, immediately blocking invocations."""
        now = time.time()
        with self.lock, self.db:
            act = self.db.execute("SELECT active_version FROM nexus_active_versions WHERE plugin_id=?", (plugin_id,)).fetchone()
            if not act:
                raise KeyError(f"Plugin '{plugin_id}' has no active version")
            ver = act["active_version"]
            self.db.execute(
                "UPDATE nexus_plugins SET state='suspended', updated_at=? WHERE plugin_id=? AND version=?",
                (now, plugin_id, ver),
            )
            self._record_lifecycle(plugin_id, ver, "SUSPENDED", actor=actor, reason=reason)
        return {"plugin_id": plugin_id, "version": ver, "state": "suspended", "lifecycle_state": "SUSPENDED"}

    def resume_plugin(self, plugin_id: str, *, actor: str = "nexus-governance", reason: str = "resumed") -> dict:
        """Resume a SUSPENDED plugin back to ACTIVE."""
        now = time.time()
        with self.lock, self.db:
            act = self.db.execute("SELECT active_version FROM nexus_active_versions WHERE plugin_id=?", (plugin_id,)).fetchone()
            if not act:
                raise KeyError(f"Plugin '{plugin_id}' has no active version")
            ver = act["active_version"]
            self.db.execute(
                "UPDATE nexus_plugins SET state='enabled', updated_at=? WHERE plugin_id=? AND version=?",
                (now, plugin_id, ver),
            )
            self._record_lifecycle(plugin_id, ver, "ACTIVE", actor=actor, reason=reason)
        return {"plugin_id": plugin_id, "version": ver, "state": "enabled", "lifecycle_state": "ACTIVE"}

    def lifecycle_history(self, plugin_id: str) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM nexus_lifecycle_audit WHERE plugin_id=? ORDER BY created_at ASC",
                (plugin_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def invoke(
        self,
        *,
        caller_app_id: str,
        caller_agent_id: str,
        plugin_id: str,
        capability: str,
        payload: dict | None = None,
    ) -> dict:
        """Invoke an installed, authorized Nexus plugin (enforcing 7-state lifecycle, Bridge SBA, and budget)."""
        if caller_app_id in {"aurum-iv", "aurum_iv"}:
            raise NexusPermissionError("AURUM IV hard isolation: Nexus plugins cannot execute for AURUM IV")
        with self.lock:
            act = self.db.execute(
                "SELECT active_version FROM nexus_active_versions WHERE plugin_id=?", (plugin_id,)
            ).fetchone()
            if not act:
                raise NexusPermissionError(f"Plugin '{plugin_id}' is not installed/enabled in Nexus")
            ver = act["active_version"]
            plug = self.db.execute(
                "SELECT * FROM nexus_plugins WHERE plugin_id=? AND version=?", (plugin_id, ver)
            ).fetchone()
            if not plug or plug["state"] != "enabled" or not plug["installed"]:
                raise NexusPermissionError(f"Plugin '{plugin_id}@{ver}' is disabled, suspended, or uninstalled")
            if "lifecycle_state" in plug.keys() and plug["lifecycle_state"] in {"SUSPENDED", "UNINSTALLED"}:
                raise NexusPermissionError(f"Plugin '{plugin_id}@{ver}' lifecycle_state={plug['lifecycle_state']} blocks invocation")
            grant = self.db.execute(
                "SELECT allowed_capabilities_json FROM nexus_app_grants WHERE app_id=? AND plugin_id=?",
                (caller_app_id, plugin_id),
            ).fetchone()
        if not grant:
            raise NexusPermissionError(f"App '{caller_app_id}' is not authorized to invoke plugin '{plugin_id}'")
        allowed_caps = set(json.loads(grant["allowed_capabilities_json"]))
        if capability not in allowed_caps:
            raise NexusPermissionError(
                f"App '{caller_app_id}' lacks capability '{capability}' on plugin '{plugin_id}' (allowed={sorted(allowed_caps)})"
            )
        # Bridge SBA boundary enforcement for external plugins (Chapter 4)
        if plug["kind"] in EXTERNAL_BRIDGE_PLUGIN_KINDS and self._bridge_policy_checker is not None:
            self._bridge_policy_checker(plugin_id, plug["kind"], caller_app_id)
        # Per-plugin resource budget guard (Chapter 4 & 14)
        with self.lock:
            pb = self._plugin_budgets.get(plugin_id)
            if pb is not None:
                if pb["used"] + 1 > pb["limit"]:
                    raise ResourceLimitError(f"Plugin '{plugin_id}' budget exhausted ({pb['used']}/{pb['limit']})")
                pb["used"] += 1
        if self._budget_meter is not None:
            self._budget_meter(plugin_id, caller_agent_id, 1)

        started = time.monotonic()
        if plug["runtime_mode"] == "forge_sandbox":
            res = self.forge.execute_plugin_sandboxed(
                plugin_id, payload or {}, caller_agent_id=caller_agent_id
            )
            result_data = res["result"]
            out_sha = res["output_sha256"]
            elapsed = res["elapsed_seconds"]
        else:
            handler = self._local_handlers.get((plugin_id, ver))
            if handler is None:
                raise RuntimeError(f"Service handler for '{plugin_id}@{ver}' is not loaded in this process")
            result_data = handler(capability, payload or {})
            encoded = json.dumps(result_data, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
            if len(encoded) > 65536:
                raise ResourceLimitError("Nexus plugin output exceeds 64 KiB")
            out_sha = hashlib.sha256(encoded).hexdigest()
            elapsed = round(time.monotonic() - started, 4)

        inv_id = f"ninv-{secrets.token_hex(6)}"
        with self.lock, self.db:
            self.db.execute(
                """
                INSERT INTO nexus_invocations
                (invoke_id, plugin_id, version, caller_app_id, caller_agent_id, capability,
                 ok, output_sha256, elapsed_seconds, created_at)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (inv_id, plugin_id, ver, caller_app_id, caller_agent_id, capability, 1, out_sha, elapsed, time.time()),
            )
        return {
            "invoke_id": inv_id,
            "plugin_id": plugin_id,
            "version": ver,
            "kind": plug["kind"],
            "runtime_mode": plug["runtime_mode"],
            "caller_app_id": caller_app_id,
            "caller_agent_id": caller_agent_id,
            "capability": capability,
            "result": result_data,
            "output_sha256": out_sha,
            "elapsed_seconds": elapsed,
            "simulated": False,
        }

    def rollback(self, plugin_id: str, reason: str = "rollback") -> dict:
        with self.lock:
            act = self.db.execute(
                "SELECT active_version, previous_version FROM nexus_active_versions WHERE plugin_id=?",
                (plugin_id,),
            ).fetchone()
            if not act or not act["previous_version"]:
                raise ValueError(f"No previous version to rollback for '{plugin_id}'")
            cur_v, prev_v = act["active_version"], act["previous_version"]
            plug = self.db.execute(
                "SELECT runtime_mode FROM nexus_plugins WHERE plugin_id=? AND version=?",
                (plugin_id, prev_v),
            ).fetchone()
        if plug and plug["runtime_mode"] == "forge_sandbox":
            self.forge.rollback_plugin(plugin_id, reason=reason)
        now = time.time()
        with self.lock, self.db:
            self.db.execute(
                "UPDATE nexus_active_versions SET active_version=?, previous_version=?, updated_at=? WHERE plugin_id=?",
                (prev_v, cur_v, now, plugin_id),
            )
            self.db.execute(
                "UPDATE nexus_plugins SET state='enabled', installed=1, updated_at=? WHERE plugin_id=? AND version=?",
                (now, plugin_id, prev_v),
            )
            self.db.execute(
                "UPDATE nexus_plugins SET state='rolled_back', updated_at=? WHERE plugin_id=? AND version=?",
                (now, plugin_id, cur_v),
            )
        return {"plugin_id": plugin_id, "active_version": prev_v, "rolled_back_from": cur_v, "reason": reason}

    def uninstall(self, plugin_id: str, *, actor: str = "nexus-governance") -> dict:
        now = time.time()
        with self.lock, self.db:
            rows = self.db.execute("SELECT version FROM nexus_plugins WHERE plugin_id=?", (plugin_id,)).fetchall()
            if not rows:
                raise KeyError(f"Unknown plugin '{plugin_id}'")
            self.db.execute(
                "UPDATE nexus_plugins SET state='uninstalled', installed=0, updated_at=? WHERE plugin_id=?",
                (now, plugin_id),
            )
            for r in rows:
                self._record_lifecycle(plugin_id, r["version"], "UNINSTALLED", actor=actor, reason="uninstall")
            self.db.execute("DELETE FROM nexus_active_versions WHERE plugin_id=?", (plugin_id,))
            self.db.execute("DELETE FROM nexus_app_grants WHERE plugin_id=?", (plugin_id,))
            for key in [k for k in self._local_handlers if k[0] == plugin_id]:
                self._local_handlers.pop(key, None)
        return {"plugin_id": plugin_id, "state": "uninstalled", "lifecycle_state": "UNINSTALLED", "actor": actor}

    def snapshot(self) -> dict:
        with self.lock:
            plugins = self.discover(installed_only=False)
            invocations = self.db.execute("SELECT COUNT(*) FROM nexus_invocations").fetchone()[0]
            grants = [
                {
                    "app_id": r["app_id"],
                    "plugin_id": r["plugin_id"],
                    "allowed_capabilities": json.loads(r["allowed_capabilities_json"]),
                    "granted_by": r["granted_by"],
                }
                for r in self.db.execute("SELECT * FROM nexus_app_grants ORDER BY app_id, plugin_id").fetchall()
            ]
        return {
            "nexus_version": NEXUS_VERSION,
            "plugin_schema": PLUGIN_HUB_SCHEMA,
            "plugins": plugins,
            "grants": grants,
            "invocation_count": invocations,
        }
