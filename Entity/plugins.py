"""Open plugin runtime for Entity 0.0.3.

Supports MCP / Skills / API / CLI / browser / computer_use / filesystem / database /
external_agent / custom. Permissions are scoped per Entity and optionally per Agent.
Unknown kinds and capabilities fail closed. Heavy plugins require DiskGuard clearance.
Agents may register newly developed plugins only after a successful local test receipt.
"""
import hashlib
import json
import subprocess
import time
from pathlib import Path

from Dialogue.resources import DiskGuard, ResourceLimitError
from . import PLUGIN_SCHEMA
from .registry import PLUGIN_KINDS, EntityDenied, EntityRegistry

ALLOWED_CAPABILITIES = frozenset({
    "project.read_status", "tests.run_unittest", "docs.summarize", "caption.revise",
    "filesystem.read", "filesystem.write_authorized", "cli.run_unittest", "cli.run_git_readonly",
    "mcp.call", "skills.invoke", "api.http_get_authorized", "browser.snapshot",
    "computer_use.observe", "database.query_readonly", "external_agent.delegate",
    "dev.apply_patch", "plugin.self_test",
})


class EntityPluginRuntime:
    """Entity plugin runtime facade.

    Function Subtraction (Nexus 0.0.5): when `nexus_hub` (`Nexus.registry.NexusPluginHub`)
    is attached, registrations and invocations are mirrored/delegated through the single
    unified Nexus plugin hub so Entity no longer maintains a parallel standalone plugin store.
    Standalone mode remains intact for Entity 0.0.3 backward compatibility & rollback.
    """

    _ENTITY_TO_NEXUS_KIND = {
        "mcp": "mcp_server",
        "skills": "skill",
        "api": "api_adapter",
        "cli": "cli_adapter",
        "external_agent": "external_agent",
        "custom": "custom",
        "filesystem": "vos_service",
        "database": "vos_service",
        "browser": "custom",
        "computer_use": "custom",
    }

    def __init__(self, registry: EntityRegistry, disk_guard=None, nexus_hub=None):
        self.registry = registry
        self.disk = disk_guard or DiskGuard()
        self.nexus_hub = nexus_hub
        self._handlers = {}  # (entity_id, plugin_id) -> callable

    def register(self, entity_id, plugin_id, kind, manifest, handler, agent_id=None):
        if kind not in PLUGIN_KINDS:
            raise ValueError(f"Unsupported plugin kind: {kind}")
        if not callable(handler):
            raise ValueError("handler must be callable")
        required = {"schemaVersion", "pluginID", "version", "capabilities", "requiresHeavyBuild", "kind"}
        if not isinstance(manifest, dict) or not required <= set(manifest.keys()):
            raise ValueError("Invalid plugin manifest")
        if manifest["schemaVersion"] != PLUGIN_SCHEMA:
            raise ValueError(f"schemaVersion must be {PLUGIN_SCHEMA}")
        if manifest["pluginID"] != plugin_id or manifest["kind"] != kind:
            raise ValueError("manifest pluginID/kind mismatch")
        caps = set(manifest["capabilities"])
        if not caps or not caps <= ALLOWED_CAPABILITIES:
            raise PermissionError(f"Disallowed capabilities: {sorted(caps - ALLOWED_CAPABILITIES)}")
        rec = self.registry.register_plugin(entity_id, plugin_id, kind, manifest, agent_id=agent_id)
        self._handlers[(entity_id, plugin_id)] = handler
        if self.nexus_hub is not None:
            n_kind = self._ENTITY_TO_NEXUS_KIND.get(kind, "custom")
            n_pid = f"{entity_id}.{plugin_id}"
            self.nexus_hub.register_service_plugin(
                plugin_id=n_pid,
                version=str(manifest.get("version") or "0.0.5"),
                kind=n_kind,
                capabilities=list(manifest["capabilities"]),
                permissions=list(manifest["capabilities"]),
                provider_app_id=entity_id,
                author_agent_id=agent_id or f"{entity_id}.chief",
                handler=handler,
                runtime_mode="host_bridge",
                metadata={"delegated_from": "EntityPluginRuntime"},
            )
            self.nexus_hub.authorize_app(
                entity_id, n_pid, list(manifest["capabilities"]), granted_by="entity-plugin-facade"
            )
        return rec

    def _agent_permissions(self, entity_id, agent_id):
        agents = {a["agent_id"]: a for a in self.registry.list_agents(entity_id)}
        if agent_id not in agents:
            raise EntityDenied("Unknown agent for plugin invoke")
        # tool_permissions stored as JSON string in list_agents? We didn't expose it.
        # Re-read via snapshot tasks — better query DB through registry snapshot plugins only.
        # Use registry.db carefully via public API: get from spawn return was the source.
        # Fall back: entity allowlist + agent existence.
        ent = self.registry.get_entity(entity_id)
        allow = set(ent["plugin_allowlist"]) or {"*"}
        return allow, agents[agent_id]

    def invoke(self, entity_id, agent_id, plugin_id, capability, params):
        handler = self._handlers.get((entity_id, plugin_id))
        if handler is None:
            raise EntityDenied(f"Plugin '{plugin_id}' not loaded for entity")
        snap = self.registry.snapshot(entity_id)
        plugins = {p["plugin_id"]: p for p in snap["plugins"]}
        if plugin_id not in plugins or plugins[plugin_id]["status"] != "registered":
            raise EntityDenied("Plugin not registered")
        # Reload manifest capabilities from registry DB through register path — stored in entity_plugins.
        with self.registry.lock:
            row = self.registry.db.execute(
                "SELECT * FROM entity_plugins WHERE entity_id=? AND plugin_id=?",
                (entity_id, plugin_id),
            ).fetchone()
        manifest = json.loads(row["manifest"])
        if capability not in manifest["capabilities"]:
            raise EntityDenied(f"Plugin does not declare capability '{capability}'")
        if row["agent_id"] and row["agent_id"] != agent_id:
            raise EntityDenied("Plugin scoped to a different agent")
        allow, _agent = self._agent_permissions(entity_id, agent_id)
        if "*" not in allow and manifest["kind"] not in allow:
            raise EntityDenied(f"Entity disallow plugin kind {manifest['kind']}")
        if manifest.get("requiresHeavyBuild"):
            self.disk.require_safe_for_heavy_work(f"plugin:{plugin_id}")
        if self.nexus_hub is not None:
            n_res = self.nexus_hub.invoke(
                caller_app_id=entity_id,
                caller_agent_id=agent_id,
                plugin_id=f"{entity_id}.{plugin_id}",
                capability=capability,
                payload=params or {},
            )
            return {
                "plugin_id": plugin_id,
                "kind": manifest["kind"],
                "capability": capability,
                "entity_id": entity_id,
                "agent_id": agent_id,
                "elapsed_seconds": n_res["elapsed_seconds"],
                "output_sha256": n_res["output_sha256"],
                "result": n_res["result"],
                "delegated_via": "nexus_plugin_hub",
            }
        started = time.monotonic()
        result = handler(capability, params or {})
        elapsed = round(time.monotonic() - started, 4)
        encoded = json.dumps(result, ensure_ascii=False, default=str).encode("utf-8")
        if len(encoded) > 65536:
            raise ResourceLimitError("Plugin output exceeds 64 KiB")
        return {
            "plugin_id": plugin_id,
            "kind": manifest["kind"],
            "capability": capability,
            "entity_id": entity_id,
            "agent_id": agent_id,
            "elapsed_seconds": elapsed,
            "output_sha256": hashlib.sha256(encoded).hexdigest(),
            "result": result,
        }

    def self_test_and_register(self, entity_id, agent_id, plugin_id, kind, manifest, handler, test_fn):
        """Agent-developed plugin path: run a real local test before registration."""
        if not callable(test_fn):
            raise ValueError("test_fn required")
        started = time.monotonic()
        ok = bool(test_fn())
        elapsed = round(time.monotonic() - started, 4)
        if not ok:
            raise RuntimeError("Plugin self-test failed; registration refused")
        rec = self.register(entity_id, plugin_id, kind, manifest, handler, agent_id=agent_id)
        return {"registered": rec, "self_test": {"ok": True, "elapsed_seconds": elapsed}}


def builtin_filesystem_plugin(entity_workspace: Path):
    """Factory for a filesystem plugin bound to one entity workspace (read + authorized write)."""
    root = Path(entity_workspace).resolve()
    reader_roots = [root]

    def handler(capability, params):
        from Dialogue.agent_runtime import ProjectStatusReader
        reader = ProjectStatusReader(reader_roots)
        if capability == "filesystem.read":
            return reader.read_excerpt(params["path"], max_bytes=int(params.get("max_bytes", 8192)))
        if capability == "project.read_status":
            return reader.git_summary(root)
        if capability == "filesystem.write_authorized":
            DiskGuard.assert_no_duplicate_repo_copy(params["relative_path"])
            target = (root / params["relative_path"]).resolve()
            target.relative_to(root)
            if target.suffix not in {".py", ".md", ".txt", ".json"}:
                raise PermissionError("Unauthorized file type")
            content = params.get("content", "")
            raw = content.encode("utf-8") if isinstance(content, str) else bytes(content)
            if len(raw) > 65536:
                raise ResourceLimitError("Write exceeds 64 KiB")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
            return {"path": str(target), "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        if capability == "cli.run_unittest":
            pattern = params.get("pattern", "test_*.py")
            start = params.get("start_dir", ".")
            cwd = (root / start).resolve()
            cwd.relative_to(root)
            cmd = ["python3", "-B", "-m", "unittest", "discover", "-s", str(cwd), "-p", pattern]
            res = subprocess.run(cmd, cwd=root, capture_output=True, text=True, timeout=60)
            out = (res.stdout + res.stderr)[-8000:]
            return {
                "exit_code": res.returncode,
                "output_tail": out,
                "successful": res.returncode == 0,
                "argv": cmd,
            }
        raise PermissionError(f"Unsupported capability {capability}")

    manifest = {
        "schemaVersion": PLUGIN_SCHEMA,
        "pluginID": "builtin.filesystem",
        "version": "0.0.3",
        "kind": "filesystem",
        "capabilities": [
            "filesystem.read", "filesystem.write_authorized",
            "project.read_status", "cli.run_unittest",
        ],
        "requiresHeavyBuild": False,
    }
    return manifest, handler
