"""Real independent multi-agent bridge, controlled project reader, and plugin gateway.

Implements Dialogue 0.0.2 sections 3 & 5:
- Bridges to existing Veltrix-Workspace/runtime/collab.py for genuine distinct agents
  (codex, deepseek, kimi, opencode, grok, etc.) without bypassing approval or spoofing output.
- Provides read-only project status inspection without duplicating repositories.
- Provides manifest-validated, capability-scoped plugin invocation.
"""
import hashlib
import importlib
import json
import subprocess
import sys
import time
from pathlib import Path

from .resources import DiskGuard, ResourceLimitError

SENSITIVE_BASENAMES = frozenset({
    ".env", "credentials.json", "id_rsa", "id_ed25519", "secrets.json", "state.json",
})


class ProjectStatusReader:
    """Read-only access to authorized project roots without copying repos or reading secrets."""

    def __init__(self, allowed_roots):
        self.allowed_roots = [Path(r).resolve() for r in allowed_roots]
        if not self.allowed_roots:
            raise ValueError("At least one authorized root required")

    def _resolve_authorized(self, path):
        p = Path(path)
        if p.is_symlink():
            raise PermissionError("Symlink read blocked")
        resolved = p.resolve()
        if not any(self._is_under(resolved, root) for root in self.allowed_roots):
            raise PermissionError(f"Path '{resolved}' is outside authorized project roots")
        if resolved.name in SENSITIVE_BASENAMES or resolved.suffix in {".pem", ".key", ".p12"}:
            raise PermissionError(f"Sensitive file '{resolved.name}' blocked")
        return resolved

    @staticmethod
    def _is_under(path, root):
        try:
            path.relative_to(root)
            return True
        except ValueError:
            return False

    def git_summary(self, repo_path):
        repo = self._resolve_authorized(repo_path)
        timed_out = False

        def run(args, timeout=5):
            nonlocal timed_out
            # Disable repo-configured command hooks (fsmonitor) so reading a repo never executes it.
            cmd = ["git", "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null"] + args
            try:
                res = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, timeout=timeout)
                return res.stdout.strip() if res.returncode == 0 else ""
            except subprocess.TimeoutExpired:
                timed_out = True
                return ""

        branch = run(["rev-parse", "--abbrev-ref", "HEAD"], timeout=4)
        head = run(["rev-parse", "--short", "HEAD"], timeout=4)
        # status -sb can block on iCloud dataless files in ~/Documents; keep bounded & honest.
        status_raw = run(["status", "-sb", "--no-renames"], timeout=2)
        status_lines = status_raw.splitlines()[:25] if status_raw else (
            ["<git status timed out: filesystem/dataless slow>"] if timed_out else []
        )
        return {
            "repo": str(repo),
            "branch": branch,
            "head": head,
            "status_short": status_lines,
            "status_timed_out": timed_out,
            "read_only": True,
        }

    def read_excerpt(self, file_path, max_bytes=16384):
        target = self._resolve_authorized(file_path)
        if not target.is_file():
            raise FileNotFoundError(str(target))
        raw = target.read_bytes()
        truncated = len(raw) > max_bytes
        snippet = raw[:max_bytes].decode("utf-8", errors="replace")
        return {
            "path": str(target),
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "truncated": truncated,
            "content": snippet,
        }


class PluginGateway:
    """Manifest-validated, capability-scoped plugin registry (fail-closed on unknown caps)."""

    ALLOWED_CAPABILITIES = frozenset({
        "project.read_status", "tests.run_unittest", "caption.revise", "docs.summarize",
    })

    def __init__(self, disk_guard=None):
        self.disk = disk_guard or DiskGuard()
        self._plugins = {}  # plugin_id -> {"manifest": dict, "handler": callable}

    def register_plugin(self, manifest, handler):
        required = {"schemaVersion", "pluginID", "version", "capabilities", "requiresHeavyBuild"}
        if not isinstance(manifest, dict) or not required <= set(manifest.keys()):
            raise ValueError("Invalid plugin manifest: missing required fields")
        if manifest["schemaVersion"] != "vlens.plugin/0.0.2":
            raise ValueError("Unsupported plugin schemaVersion")
        caps = set(manifest["capabilities"])
        if not caps or not caps <= self.ALLOWED_CAPABILITIES:
            raise PermissionError(f"Unknown or disallowed plugin capabilities: {sorted(caps - self.ALLOWED_CAPABILITIES)}")
        if not callable(handler):
            raise ValueError("Plugin handler must be callable")
        pid = str(manifest["pluginID"])
        self._plugins[pid] = {"manifest": dict(manifest), "handler": handler}
        return {"pluginID": pid, "capabilities": sorted(caps)}

    def invoke(self, caller_id, caller_permissions, plugin_id, capability, params):
        entry = self._plugins.get(plugin_id)
        if entry is None:
            raise PermissionError(f"Plugin '{plugin_id}' is not registered")
        manifest = entry["manifest"]
        if capability not in manifest["capabilities"]:
            raise PermissionError(f"Plugin '{plugin_id}' does not declare capability '{capability}'")
        if "*" not in caller_permissions and capability not in caller_permissions:
            raise PermissionError(f"Caller '{caller_id}' lacks capability '{capability}'")
        if manifest.get("requiresHeavyBuild"):
            self.disk.require_safe_for_heavy_work(f"plugin:{plugin_id}")
        started = time.monotonic()
        result = entry["handler"](capability, params)
        elapsed = round(time.monotonic() - started, 4)
        encoded = json.dumps(result, ensure_ascii=False, default=str).encode("utf-8")
        if len(encoded) > 65536:
            raise ResourceLimitError("Plugin output exceeded 64 KiB cap")
        return {
            "pluginID": plugin_id,
            "capability": capability,
            "caller_id": caller_id,
            "elapsed_seconds": elapsed,
            "output_sha256": hashlib.sha256(encoded).hexdigest(),
            "result": result,
        }


class MultiAgentCollabBridge:
    """Real multi-adapter bridge over ~/Veltrix-Workspace/runtime/collab.py.

    Discovers genuinely ready independent headless adapters and refuses to fake or
    bypass existing approval gates.
    """

    def __init__(self, runtime_dir=None):
        self.runtime_dir = Path(runtime_dir or (Path.home() / "Veltrix-Workspace/runtime")).resolve()
        if not (self.runtime_dir / "collab.py").is_file():
            raise RuntimeError("Veltrix collab.py runtime not found")
        if str(self.runtime_dir) not in sys.path:
            sys.path.insert(0, str(self.runtime_dir))
        self.collab = importlib.import_module("collab")

    def discover_headless_agents(self):
        overview = self.collab.agents_overview()
        return [
            {
                "adapter": row["agent"],
                "mode": row.get("mode"),
                "ready": bool(row.get("ready")),
                "health": row.get("health", "unknown"),
                "modes": list(row.get("modes", [])),
            }
            for row in overview
            if row.get("mode") == "headless" and row.get("ready")
        ]

    def verify_distinct_adapters(self, adapters):
        chosen = list(adapters)
        if len(chosen) < 3 or len(set(chosen)) < 3:
            raise ValueError(
                f"Dialogue 0.0.2 requires at least 3 distinct independent adapters; got {chosen}"
            )
        available = {row["adapter"] for row in self.discover_headless_agents()}
        missing = [a for a in chosen if a not in available]
        if missing:
            raise RuntimeError(f"Requested headless adapters unavailable: {missing}")
        return chosen

    def delegate_turn(self, caller, adapter, objective, project_dir, writable=False,
                      resume_session="", resume_cwd="", timeout=180):
        task, error = self.collab.delegate(
            caller,
            adapter,
            objective,
            title=f"V-Lens Dialogue 0.0.2 turn ({adapter})",
            mode="workspace-write" if writable else "read-only",
            project=str(project_dir),
            timeout=int(timeout),
            max_retries=0,
            no_fallback=True,
            spawn=False,
            keep_session=True,
            resume_session=resume_session,
            resume_cwd=resume_cwd if resume_session else "",
        )
        if error or not task:
            raise RuntimeError(error or "collab.delegate returned no task")
        if task.get("status") == "queued":
            task = self.collab.run_task(task["id"], wait_slot=30)
        return {
            "task_id": task.get("id"),
            "adapter": task.get("to"),
            "status": task.get("status"),
            "native_session": task.get("native_session", ""),
            "native_cwd": task.get("native_cwd", ""),
            "result": task.get("result", ""),
            "error": task.get("error", ""),
        }
