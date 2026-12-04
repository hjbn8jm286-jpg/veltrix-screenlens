"""Forge 0.0.4 Plugin Forge (Section 5).

Allows authorized Agents to autonomously develop, test, security-check, version,
enable, execute in sandbox, and roll back plugins:
- Supported kinds: mcp_server, skill, api_adapter, cli_adapter, app_plugin, custom.
- Strict protocol schema (`vlens.forge.plugin/0.0.4`), semver versioning,
  dependency declarations (stdlib or registered shared deps), permission declarations.
- AST static security gate (blocks eval/exec/os.system/shell=True/secret paths/ctypes).
- Isolated subprocess sandbox test & execution (`python3 -B -I`, bounded timeout/output).
- Fail-closed: a plugin CANNOT be enabled until security check + sandbox test + permission
  check all pass with verifiable SHA-256 receipts. Supports rollback to prior verified versions.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from Dialogue.resources import DiskGuard, ResourceLimitError, RotatingAuditLog
from . import PLUGIN_SCHEMA, PROTOCOL_VERSION
from .storage import ContentAddressedStore, safe_resolve_under

FORGE_PLUGIN_KINDS = frozenset({
    "mcp_server", "skill", "api_adapter", "cli_adapter", "app_plugin", "custom",
})
ALLOWED_PLUGIN_PERMISSIONS = frozenset({
    "data.transform", "text.analyze", "code.lint", "json.format", "math.compute",
    "mcp.tool_provide", "skill.execute", "api.schema_validate", "cli.parse_output",
    "filesystem.read_sandbox", "tests.parse_report",
})
FORBIDDEN_AST_CALLS = frozenset({
    "eval", "exec", "compile", "__import__",
})
FORBIDDEN_IMPORTS = frozenset({
    "ctypes", "cffi", "socket", "http", "urllib", "ftplib", "smtplib", "telnetlib", "pty",
})
FORBIDDEN_ATTR_CALLS = frozenset({
    "system", "popen", "spawnl", "spawnv", "execv", "execve", "fork", "rmtree",
})
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[A-Za-z0-9.]+)?$")
PLUGIN_ID_RE = re.compile(r"^[a-z][a-z0-9._-]{2,63}$")


class PluginForgeError(RuntimeError):
    pass


class PluginSecurityError(PermissionError):
    pass


def static_security_scan(source_code: str, *, allow_subprocess: bool = False) -> dict:
    """AST-level static security check on plugin Python source code."""
    findings: list[dict] = []
    try:
        tree = ast.parse(source_code)
    except SyntaxError as exc:
        return {"passed": False, "findings": [{"rule": "syntax_error", "detail": str(exc)}]}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in FORBIDDEN_IMPORTS or (top == "subprocess" and not allow_subprocess):
                    findings.append({"rule": "forbidden_import", "name": alias.name, "line": node.lineno})
        elif isinstance(node, ast.ImportFrom):
            top = (node.module or "").split(".")[0]
            if top in FORBIDDEN_IMPORTS or (top == "subprocess" and not allow_subprocess):
                findings.append({"rule": "forbidden_import", "name": node.module, "line": node.lineno})
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_AST_CALLS:
                findings.append({"rule": "forbidden_call", "name": node.func.id, "line": node.lineno})
            elif isinstance(node.func, ast.Attribute):
                if node.func.attr in FORBIDDEN_ATTR_CALLS:
                    findings.append({"rule": "forbidden_attr_call", "name": node.func.attr, "line": node.lineno})
                for kw in node.keywords:
                    if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        findings.append({"rule": "shell_true_forbidden", "line": node.lineno})
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            low = node.value.lower()
            for secret_tok in ("/.ssh", "id_rsa", "id_ed25519", ".env", "credentials.json"):
                if secret_tok in low:
                    findings.append({"rule": "sensitive_path_literal", "token": secret_tok, "line": node.lineno})
    return {
        "passed": len(findings) == 0,
        "findings": findings,
        "source_sha256": hashlib.sha256(source_code.encode("utf-8")).hexdigest(),
    }


class PluginForge:
    """Full lifecycle Plugin Forge: author -> security scan -> sandbox test -> enable -> invoke -> rollback."""

    def __init__(
        self,
        db_path: Path,
        plugin_store_dir: Path,
        *,
        cas: ContentAddressedStore | None = None,
        disk_guard: DiskGuard | None = None,
        audit_path: Path | None = None,
    ):
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.store_dir = Path(plugin_store_dir).resolve()
        self.store_dir.mkdir(parents=True, exist_ok=True)
        self.cas = cas
        self.disk = disk_guard or DiskGuard(check_path="/System/Volumes/Data")
        self.audit = RotatingAuditLog(audit_path or (self.db_path.parent / "forge-plugins-audit.jsonl"))
        self._lock = threading.RLock()
        self.db = sqlite3.connect(
            str(self.db_path), timeout=10, isolation_level=None, check_same_thread=False
        )
        self.db.row_factory = sqlite3.Row
        self._init_schema()

    def close(self):
        with self._lock:
            self.db.close()

    @contextmanager
    def _tx(self):
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def _init_schema(self):
        schema = """
        CREATE TABLE IF NOT EXISTS forged_plugins(
          plugin_id TEXT NOT NULL,
          version TEXT NOT NULL,
          kind TEXT NOT NULL,
          author_agent_id TEXT NOT NULL,
          manifest_json TEXT NOT NULL,
          source_path TEXT NOT NULL,
          test_path TEXT NOT NULL,
          source_sha256 TEXT NOT NULL,
          security_report_json TEXT,
          test_report_json TEXT,
          state TEXT NOT NULL DEFAULT 'draft',
          created_at REAL NOT NULL,
          updated_at REAL NOT NULL,
          PRIMARY KEY(plugin_id, version)
        );
        CREATE TABLE IF NOT EXISTS active_plugins(
          plugin_id TEXT PRIMARY KEY,
          active_version TEXT NOT NULL,
          previous_version TEXT,
          updated_at REAL NOT NULL
        );
        """
        with self._tx():
            for stmt in schema.split(";"):
                if stmt.strip():
                    self.db.execute(stmt)

    def _validate_manifest(self, manifest: dict) -> dict:
        required = {
            "schemaVersion", "pluginID", "version", "kind",
            "permissions", "dependencies", "entrypoint",
        }
        if not isinstance(manifest, dict) or not required <= set(manifest.keys()):
            raise PluginForgeError(f"Plugin manifest missing fields: {sorted(required - set(manifest.keys()))}")
        if manifest["schemaVersion"] != PLUGIN_SCHEMA:
            raise PluginForgeError(f"schemaVersion must be {PLUGIN_SCHEMA}")
        pid = str(manifest["pluginID"])
        ver = str(manifest["version"])
        kind = str(manifest["kind"])
        if not PLUGIN_ID_RE.fullmatch(pid):
            raise PluginForgeError(f"Invalid pluginID: {pid}")
        if not SEMVER_RE.fullmatch(ver):
            raise PluginForgeError(f"Invalid semver version: {ver}")
        if kind not in FORGE_PLUGIN_KINDS:
            raise PluginForgeError(f"Unsupported plugin kind: {kind}")
        perms = set(manifest["permissions"])
        if not perms or not perms <= ALLOWED_PLUGIN_PERMISSIONS:
            raise PluginSecurityError(
                f"Disallowed plugin permissions: {sorted(perms - ALLOWED_PLUGIN_PERMISSIONS)}"
            )
        deps = list(manifest["dependencies"])
        # Allow stdlib-only or explicitly declared zero external packages in Forge sandbox.
        disallowed_deps = [d for d in deps if not str(d).startswith("stdlib:")]
        if disallowed_deps:
            raise PluginSecurityError(
                f"Unapproved third-party plugin dependencies blocked: {disallowed_deps}"
            )
        entry = str(manifest["entrypoint"])
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", entry):
            raise PluginForgeError(f"Invalid entrypoint function name: {entry}")
        return manifest

    def author_plugin(
        self,
        author_agent_id: str,
        author_permissions: list[str],
        manifest: dict,
        source_code: str,
        test_code: str,
    ) -> dict:
        """Stage a new agent-authored plugin version (starts in state='draft')."""
        if "plugin.forge" not in set(author_permissions) and "filesystem.write_authorized" not in set(author_permissions):
            raise PluginSecurityError(f"Agent {author_agent_id} lacks plugin.forge authorization")
        self._validate_manifest(manifest)
        pid = manifest["pluginID"]
        ver = manifest["version"]
        raw_src = source_code.encode("utf-8")
        raw_tst = test_code.encode("utf-8")
        if len(raw_src) > 65536 or len(raw_tst) > 65536:
            raise ResourceLimitError("Plugin source or test exceeds 64 KiB cap")
        self.disk.check_run_quota(self.store_dir, additional_bytes=len(raw_src) + len(raw_tst))

        rel_dir = Path(pid) / ver
        src_path = safe_resolve_under(self.store_dir, rel_dir / "plugin.py")
        tst_path = safe_resolve_under(self.store_dir, rel_dir / "test_plugin.py")
        man_path = safe_resolve_under(self.store_dir, rel_dir / "manifest.json")
        src_path.parent.mkdir(parents=True, exist_ok=True)
        src_path.write_bytes(raw_src)
        tst_path.write_bytes(raw_tst)
        man_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

        src_sha = hashlib.sha256(raw_src).hexdigest()
        if self.cas:
            self.cas.put_bytes(raw_src, media_type="text/x-python")
            self.cas.put_bytes(raw_tst, media_type="text/x-python")

        now = time.time()
        with self._tx():
            self.db.execute(
                "INSERT OR REPLACE INTO forged_plugins("
                "plugin_id,version,kind,author_agent_id,manifest_json,source_path,test_path,"
                "source_sha256,state,created_at,updated_at"
                ") VALUES(?,?,?,?,?,?,?,?,'draft',?,?)",
                (pid, ver, manifest["kind"], author_agent_id,
                 json.dumps(manifest, ensure_ascii=False, sort_keys=True),
                 str(src_path), str(tst_path), src_sha, now, now),
            )
        self.audit.append({
            "at": now, "protocol": PROTOCOL_VERSION, "event": "plugin.authored",
            "plugin_id": pid, "version": ver, "author_agent_id": author_agent_id,
            "source_sha256": src_sha,
        })
        return {
            "plugin_id": pid, "version": ver, "kind": manifest["kind"],
            "state": "draft", "source_sha256": src_sha, "source_path": str(src_path),
            "test_path": str(tst_path),
        }

    def verify_and_enable(self, plugin_id: str, version: str, *, verifier_agent_id: str | None = None) -> dict:
        """Run AST security scan + isolated sandbox unit tests; enable ONLY if both pass."""
        with self._lock:
            row = self.db.execute(
                "SELECT * FROM forged_plugins WHERE plugin_id=? AND version=?",
                (plugin_id, version),
            ).fetchone()
        if row is None:
            raise PluginForgeError(f"Plugin {plugin_id}@{version} not found")
        src_path = Path(row["source_path"]).resolve()
        tst_path = Path(row["test_path"]).resolve()
        src_path.relative_to(self.store_dir)
        tst_path.relative_to(self.store_dir)

        source_code = src_path.read_text(encoding="utf-8")
        test_code = tst_path.read_text(encoding="utf-8")

        sec_src = static_security_scan(source_code, allow_subprocess=False)
        sec_tst = static_security_scan(test_code, allow_subprocess=False)
        sec_report = {
            "passed": bool(sec_src["passed"] and sec_tst["passed"]),
            "source_scan": sec_src,
            "test_scan": sec_tst,
        }
        if not sec_report["passed"]:
            with self._tx():
                self.db.execute(
                    "UPDATE forged_plugins SET security_report_json=?, state='rejected', updated_at=? "
                    "WHERE plugin_id=? AND version=?",
                    (json.dumps(sec_report, ensure_ascii=False), time.time(), plugin_id, version),
                )
            raise PluginSecurityError(f"Plugin {plugin_id}@{version} failed static security scan: {sec_report}")

        # Run unit tests in an isolated subprocess sandbox (no site packages, minimal env, temp cwd).
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="vlens-plugin-test-") as tmpdir:
            tmp_p = Path(tmpdir)
            (tmp_p / "plugin.py").write_text(source_code, encoding="utf-8")
            (tmp_p / "test_plugin.py").write_text(test_code, encoding="utf-8")
            cmd = [sys.executable, "-B", "-I", "-m", "unittest", "discover", "-s", str(tmp_p), "-p", "test_plugin.py", "-v"]
            env = {"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", "HOME": str(tmp_p)}
            res = subprocess.run(cmd, cwd=tmp_p, capture_output=True, text=True, timeout=30, env=env)
        elapsed = round(time.monotonic() - started, 4)
        out = (res.stdout or "") + (res.stderr or "")
        test_report = {
            "passed": res.returncode == 0,
            "exit_code": res.returncode,
            "elapsed_seconds": elapsed,
            "output_sha256": hashlib.sha256(out.encode("utf-8", errors="replace")).hexdigest(),
            "output_tail": out[-8000:],
            "verifier_agent_id": verifier_agent_id,
            "sandboxed": True,
            "simulated": False,
        }

        now = time.time()
        with self._tx():
            if not test_report["passed"]:
                self.db.execute(
                    "UPDATE forged_plugins SET security_report_json=?, test_report_json=?, "
                    "state='failed_tests', updated_at=? WHERE plugin_id=? AND version=?",
                    (json.dumps(sec_report), json.dumps(test_report), now, plugin_id, version),
                )
                raise PluginForgeError(
                    f"Plugin {plugin_id}@{version} failed sandbox tests (exit={res.returncode}): {out[-1000:]}"
                )
            self.db.execute(
                "UPDATE forged_plugins SET security_report_json=?, test_report_json=?, "
                "state='enabled', updated_at=? WHERE plugin_id=? AND version=?",
                (json.dumps(sec_report), json.dumps(test_report), now, plugin_id, version),
            )
            cur = self.db.execute(
                "SELECT active_version FROM active_plugins WHERE plugin_id=?", (plugin_id,)
            ).fetchone()
            prev = cur["active_version"] if (cur and cur["active_version"] != version) else None
            self.db.execute(
                "INSERT OR REPLACE INTO active_plugins(plugin_id,active_version,previous_version,updated_at) "
                "VALUES(?,?,?,?)",
                (plugin_id, version, prev, now),
            )
        self.audit.append({
            "at": now, "protocol": PROTOCOL_VERSION, "event": "plugin.enabled",
            "plugin_id": plugin_id, "version": version, "verifier_agent_id": verifier_agent_id,
            "test_output_sha256": test_report["output_sha256"],
        })
        return {
            "plugin_id": plugin_id,
            "version": version,
            "state": "enabled",
            "security_report": sec_report,
            "test_report": test_report,
        }

    def execute_plugin_sandboxed(
        self,
        plugin_id: str,
        payload: dict,
        *,
        caller_agent_id: str,
        version: str | None = None,
        timeout: float = 15.0,
    ) -> dict:
        """Execute an enabled plugin in an isolated subprocess sandbox and return JSON result."""
        with self._lock:
            if version is None:
                act = self.db.execute(
                    "SELECT active_version FROM active_plugins WHERE plugin_id=?", (plugin_id,)
                ).fetchone()
                if act is None:
                    raise PluginSecurityError(f"Plugin '{plugin_id}' is not enabled")
                version = act["active_version"]
            row = self.db.execute(
                "SELECT * FROM forged_plugins WHERE plugin_id=? AND version=? AND state='enabled'",
                (plugin_id, version),
            ).fetchone()
        if row is None:
            raise PluginSecurityError(f"Plugin '{plugin_id}@{version}' is not enabled")
        manifest = json.loads(row["manifest_json"])
        entry = manifest["entrypoint"]
        src_path = Path(row["source_path"]).resolve()
        src_path.relative_to(self.store_dir)
        source_code = src_path.read_text(encoding="utf-8")

        runner = (
            "import importlib.util, json, sys\n"
            "spec = importlib.util.spec_from_file_location('plugin', 'plugin.py')\n"
            "mod = importlib.util.module_from_spec(spec)\n"
            "spec.loader.exec_module(mod)\n"
            "data = json.loads(sys.stdin.read())\n"
            f"fn = getattr(mod, {entry!r})\n"
            "res = fn(data)\n"
            "print(json.dumps({'ok': True, 'result': res}, ensure_ascii=False))\n"
        )
        started = time.monotonic()
        with tempfile.TemporaryDirectory(prefix="vlens-plugin-run-") as tmpdir:
            tmp_p = Path(tmpdir)
            (tmp_p / "plugin.py").write_text(source_code, encoding="utf-8")
            (tmp_p / "_runner.py").write_text(runner, encoding="utf-8")
            cmd = [sys.executable, "-B", "-I", str(tmp_p / "_runner.py")]
            env = {"PATH": "/usr/bin:/bin", "PYTHONDONTWRITEBYTECODE": "1", "HOME": str(tmp_p)}
            res = subprocess.run(
                cmd,
                input=json.dumps(payload or {}, ensure_ascii=False),
                cwd=tmp_p,
                capture_output=True,
                text=True,
                timeout=timeout,
                env=env,
            )
        elapsed = round(time.monotonic() - started, 4)
        if res.returncode != 0:
            raise PluginForgeError(
                f"Sandboxed plugin execution failed (exit={res.returncode}): {(res.stderr or res.stdout)[-1000:]}"
            )
        out_line = (res.stdout or "").strip().splitlines()[-1]
        if len(out_line.encode("utf-8")) > 65536:
            raise ResourceLimitError("Plugin sandbox output exceeded 64 KiB cap")
        parsed = json.loads(out_line)
        return {
            "plugin_id": plugin_id,
            "version": version,
            "kind": manifest["kind"],
            "caller_agent_id": caller_agent_id,
            "elapsed_seconds": elapsed,
            "result": parsed["result"],
            "output_sha256": hashlib.sha256(out_line.encode("utf-8")).hexdigest(),
            "sandboxed": True,
            "simulated": False,
        }

    def rollback_plugin(self, plugin_id: str, to_version: str | None = None) -> dict:
        """Roll back an active plugin to a previously verified & enabled version."""
        with self._tx():
            act = self.db.execute(
                "SELECT active_version, previous_version FROM active_plugins WHERE plugin_id=?",
                (plugin_id,),
            ).fetchone()
            if act is None:
                raise PluginForgeError(f"Plugin {plugin_id} has no active version")
            target_ver = to_version or act["previous_version"]
            if not target_ver:
                raise PluginForgeError(f"No prior version recorded to roll back {plugin_id}")
            row = self.db.execute(
                "SELECT state FROM forged_plugins WHERE plugin_id=? AND version=?",
                (plugin_id, target_ver),
            ).fetchone()
            if row is None or row["state"] != "enabled":
                raise PluginForgeError(f"Rollback target {plugin_id}@{target_ver} is not a verified version")
            now = time.time()
            self.db.execute(
                "UPDATE active_plugins SET active_version=?, previous_version=?, updated_at=? WHERE plugin_id=?",
                (target_ver, act["active_version"], now, plugin_id),
            )
        self.audit.append({
            "at": time.time(), "protocol": PROTOCOL_VERSION, "event": "plugin.rolled_back",
            "plugin_id": plugin_id, "from_version": act["active_version"], "to_version": target_ver,
        })
        return {
            "plugin_id": plugin_id,
            "rolled_back_from": act["active_version"],
            "active_version": target_ver,
        }

    def list_plugins(self) -> list[dict]:
        with self._lock:
            rows = self.db.execute(
                "SELECT p.plugin_id, p.version, p.kind, p.author_agent_id, p.source_sha256, p.state, "
                "a.active_version FROM forged_plugins p "
                "LEFT JOIN active_plugins a ON p.plugin_id=a.plugin_id "
                "ORDER BY p.plugin_id, p.created_at"
            ).fetchall()
        return [dict(r) for r in rows]
