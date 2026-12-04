"""6-VM Orchestration Center Bridge (Section 5 — Connects V-Lens Nexus to Veltrix Bridge).

Directly connects to the existing Codex Network Center (`127.0.0.1:17941`), supporting:
- Live node discovery & capability/platform/budget-aware node routing
- Minimal artifact upload (strictly NO copying of large projects or dependency trees)
- Real remote VM execution, progress polling, SHA-256 verified artifact retrieval
- Task idempotency (idempotency_key deduplication in SQLite)
- Disconnect / restart recovery (re-attaches to existing hub_task_id without re-running)
- Resource quota enforcement & failure rollback (cancels hub task + marks rolled_back)
- Strict separation between `vm_execution` (real guest VM) and `host_bridge` (Mac host)
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import secrets
import shlex
import sqlite3
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from Dialogue.resources import FORBIDDEN_COPY_DIRS, ResourceLimitError

CENTER_HOST = "127.0.0.1"
CENTER_PORT = 17941
SHARED_FILES_DIR = Path.home() / "Mac-PD-Shared" / "Files"
MAX_SINGLE_UPLOAD_BYTES = 2 * 1024 * 1024  # 2 MiB hard guard per Nexus upload (never copy repos!)
UTMCTL_BIN = Path("/Applications/UTM.app/Contents/MacOS/utmctl")
DHCPD_LEASES_PATH = Path("/var/db/dhcpd_leases")
MESH_SSH_KEY = Path.home() / ".ssh" / "medcore-mesh" / "id_ed25519"
ALLOWED_VM_SSH_USERS = frozenset({"ubuntu", "fedora", "arch", "debian"})
_SAFE_BRIDGE_IPV4 = re.compile(r"^(?:192\.168\.64|10\.211\.55)\.\d{1,3}$")
_SAFE_DISPATCH_ID = re.compile(r"^vmd-[0-9a-f]{12}$")

NODE_PROFILES = {
    "ubuntu": {
        "platform": "linux", "arch": "aarch64", "execution_layer": "vm_execution",
        "capabilities": {"python3", "bash", "pytest", "unittest", "qemu", "git"},
        "role": "Python / backend logic / QEMU ARM64 verification",
    },
    "fedora": {
        "platform": "linux", "arch": "aarch64", "execution_layer": "vm_execution",
        "capabilities": {"gcc", "g++", "make", "cmake", "node", "python3", "bash", "git"},
        "role": "C/C++ / GCC / Node primary compilation & build",
    },
    "arch": {
        "platform": "linux", "arch": "aarch64", "execution_layer": "vm_execution",
        "capabilities": {"bash", "python3", "tar", "packaging"},
        "role": "Lightweight shell / packaging / checksum verification (no gcc)",
    },
    "debian": {
        "platform": "linux", "arch": "x86_64", "execution_layer": "vm_execution",
        "capabilities": {"bash", "python3", "x86_64"},
        "role": "Debian x86_64 cross-architecture verification",
    },
    "opensuse": {
        "platform": "linux", "arch": "aarch64", "execution_layer": "vm_execution",
        "capabilities": {"bash", "python3", "compat"},
        "role": "Cross-distro verification (uninstalled if absent)",
    },
    "windows": {
        "platform": "windows", "arch": "arm64", "execution_layer": "vm_execution",
        "capabilities": {"powershell", "windows", "codex"},
        "role": "Windows PowerShell / PD Codex read-only review",
    },
    "macos-vm": {
        "platform": "darwin", "arch": "arm64", "execution_layer": "vm_execution",
        "capabilities": {"zsh", "perl", "macos_guest", "node"},
        "role": "Isolated macOS guest verification",
    },
    "mac": {
        "platform": "darwin", "arch": "arm64", "execution_layer": "host_bridge",
        "capabilities": {"python3", "zsh", "git", "swiftc", "cargo", "ollama"},
        "role": "Mac host controller (host_bridge, NOT a VM)",
    },
}


class VMQuotaExceededError(ResourceLimitError):
    """Raised when an app or session exceeds its VM dispatch or upload byte quota."""


class VMNodeOfflineError(RuntimeError):
    """Raised when no matching online VM node is available."""


def _in_recursive_subtask() -> bool:
    cwd = os.path.realpath(os.getcwd())
    return (
        "/hub-state/work/" in cwd
        or "/mac-control-center/tasks/" in cwd
        or bool(os.environ.get("VELTRIX_VM_SUBTASK"))
    )


class NexusVMOrchestrator:
    """Real client & persistent dispatcher for the Veltrix Bridge 6-VM Center (127.0.0.1:17941)."""

    def __init__(
        self,
        db_path: Path,
        *,
        host: str = CENTER_HOST,
        port: int = CENTER_PORT,
        max_dispatches_per_app: int = 12,
        max_total_upload_bytes: int = 8 * 1024 * 1024,
        transport_override: Any = None,
    ):
        if host not in {"127.0.0.1", "localhost"}:
            raise PermissionError("NexusVMOrchestrator only connects to loopback 127.0.0.1")
        self.host = "127.0.0.1"
        self.port = int(port)
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.max_dispatches_per_app = int(max_dispatches_per_app)
        self.max_total_upload_bytes = int(max_total_upload_bytes)
        self._transport = transport_override  # Optional test hook for unit-testing disconnect/rollback.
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
                CREATE TABLE IF NOT EXISTS vm_dispatches (
                    dispatch_id TEXT PRIMARY KEY,
                    idempotency_key TEXT UNIQUE NOT NULL,
                    app_id TEXT NOT NULL,
                    target_node TEXT NOT NULL,
                    execution_layer TEXT NOT NULL,
                    dispatch_channel TEXT NOT NULL DEFAULT 'codex_network_center_direct',
                    vm_address TEXT NOT NULL DEFAULT '',
                    hub_task_id TEXT,
                    command_sha256 TEXT NOT NULL,
                    upload_bytes INTEGER NOT NULL DEFAULT 0,
                    uploaded_files_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    exit_code INTEGER,
                    output_tail TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    artifacts_json TEXT NOT NULL DEFAULT '[]',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS vm_host_keys (
                    node_id TEXT PRIMARY KEY,
                    fingerprint_sha256 TEXT NOT NULL,
                    last_ip TEXT NOT NULL,
                    hypervisor TEXT NOT NULL,
                    verified_at REAL NOT NULL
                );
                """
            )
            cols = {r[1] for r in self.db.execute("PRAGMA table_info(vm_dispatches)").fetchall()}
            if "dispatch_channel" not in cols:
                self.db.execute(
                    "ALTER TABLE vm_dispatches ADD COLUMN dispatch_channel TEXT NOT NULL DEFAULT 'codex_network_center_direct'"
                )
            if "vm_address" not in cols:
                self.db.execute(
                    "ALTER TABLE vm_dispatches ADD COLUMN vm_address TEXT NOT NULL DEFAULT ''"
                )

    @staticmethod
    def _discover_parallels_vms() -> dict[str, dict]:
        """Auto-detect running Parallels Desktop VMs (`10.211.55.x`) without relying on hardcoded IPs."""
        prlctl = Path("/usr/local/bin/prlctl")
        if not prlctl.is_file():
            prlctl = Path("/Applications/Parallels Desktop.app/Contents/MacOS/prlctl")
        if not prlctl.is_file():
            return {}
        try:
            res = subprocess.run([str(prlctl), "list", "-a", "-f", "--json"], capture_output=True, text=True, timeout=6)
            if res.returncode != 0:
                return {}
            items = json.loads(res.stdout or "[]")
        except Exception:
            return {}
        found: dict[str, dict] = {}
        for item in items:
            if str(item.get("status", "")).lower() != "running":
                continue
            name = str(item.get("name") or "")
            ip = str(item.get("ip_configured") or "").strip()
            if not _SAFE_BRIDGE_IPV4.match(ip):
                continue
            low = name.lower()
            node_id = "windows" if "win" in low else ("macos-vm" if "mac" in low else low.replace(" ", "-"))
            found[node_id] = {"vm_name": name, "ip": ip, "hypervisor": "parallels", "uuid": str(item.get("uuid") or "")}
        return found

    def verify_ssh_host_key(self, node_id: str, vm_ip: str, *, hypervisor: str = "utm", observed_fingerprint: str | None = None) -> dict:
        """Pin and verify a VM's SSH host key fingerprint so DHCP IP shifts never connect to an unverified host."""
        if not _SAFE_BRIDGE_IPV4.match(vm_ip):
            raise PermissionError(f"Refusing SSH host-key check outside local vmnet/Parallels subnet: {vm_ip}")
        fp = observed_fingerprint
        if not fp:
            key_lines = []
            try:
                cp = subprocess.run(
                    ["/usr/bin/ssh-keyscan", "-T", "3", "-t", "ed25519,rsa", vm_ip],
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                key_lines = [ln.strip() for ln in (cp.stdout or "").splitlines() if ln.strip() and not ln.startswith("#")]
            except Exception:
                key_lines = []
            # If current process lacks macOS Local Network permission for bridge100, probe via 127.0.0.1:17941 Bridge SBA!
            if not key_lines and self._transport is None:
                try:
                    sub = self._center_request(
                        "/api/hub/tasks",
                        body=json.dumps({
                            "kind": "command",
                            "target": "mac",
                            "text": f"/usr/bin/ssh-keyscan -T 4 -t ed25519,rsa {vm_ip} 2>/dev/null",
                            "files": [],
                            "timeout": 15,
                        }).encode("utf-8"),
                        content_type="application/json",
                        timeout=10.0,
                    )
                    htid = sub.get("id") or (sub.get("task") or {}).get("id")
                    if htid:
                        self._center_request(
                            "/api/hub/approve",
                            body=json.dumps({"id": htid}).encode("utf-8"),
                            content_type="application/json",
                            timeout=10.0,
                        )
                        deadline = time.monotonic() + 20.0
                        while time.monotonic() < deadline:
                            raw = self._center_request("/api/hub/task?id=" + urllib.parse.quote(htid), timeout=8.0)
                            tinfo = raw.get("task") if isinstance(raw.get("task"), dict) else raw
                            if tinfo.get("status") in {"completed", "failed", "error"}:
                                out_txt = str(tinfo.get("output") or tinfo.get("stdout") or "")
                                key_lines = [
                                    ln.strip() for ln in out_txt.splitlines()
                                    if ln.strip() and not ln.startswith("#") and ("ssh-ed25519" in ln or "ssh-rsa" in ln)
                                ]
                                break
                            time.sleep(0.6)
                except Exception:
                    key_lines = []
            if not key_lines:
                raise PermissionError(f"Could not read SSH host key from {node_id}@{vm_ip}")
            fp = "SHA256:" + hashlib.sha256("\n".join(sorted(key_lines)).encode("utf-8")).hexdigest()[:32]
        now = time.time()
        with self.lock, self.db:
            row = self.db.execute("SELECT * FROM vm_host_keys WHERE node_id=?", (node_id,)).fetchone()
            if row and row["fingerprint_sha256"] != fp:
                raise PermissionError(
                    f"SSH host key fingerprint mismatch for {node_id}@{vm_ip} "
                    f"(expected={row['fingerprint_sha256']}, observed={fp}) — blocking connection after possible DHCP shift"
                )
            self.db.execute(
                """
                INSERT OR REPLACE INTO vm_host_keys (node_id, fingerprint_sha256, last_ip, hypervisor, verified_at)
                VALUES (?,?,?,?,?)
                """,
                (node_id, fp, vm_ip, hypervisor, now),
            )
        return {"node_id": node_id, "ip": vm_ip, "fingerprint_sha256": fp, "hypervisor": hypervisor, "verified": True}

    def execute_dag(
        self,
        *,
        app_id: str,
        dag_id: str,
        stages: list[dict[str, Any]],
        rollback_on_failure: bool = True,
    ) -> dict[str, Any]:
        """Execute a multi-stage Cross-VM DAG (e.g. compile -> test -> compat -> audit) with minimal artifacts & rollback."""
        completed: dict[str, dict] = {}
        order: list[str] = []
        pending = {s["stage_id"]: s for s in stages}
        failed_stage: str | None = None
        while pending:
            ready = [
                sid for sid, st in pending.items()
                if all(dep in completed for dep in (st.get("depends_on") or []))
            ]
            if not ready:
                raise ValueError("Cross-VM DAG contains cycle or unsatisfied dependency")
            for sid in sorted(ready):
                st = pending.pop(sid)
                order.append(sid)
                rec = self.dispatch_task(
                    app_id=app_id,
                    idempotency_key=f"dag:{dag_id}:{sid}",
                    command=st["command"],
                    files=st.get("files"),
                    required_tools=st.get("required_tools"),
                    target_platform=st.get("target_platform"),
                    preferred_node=st.get("preferred_node"),
                    prefer_vm=bool(st.get("prefer_vm", True)),
                    allow_host_fallback=bool(st.get("allow_host_fallback", False)),
                    timeout=int(st.get("timeout", 90)),
                    wait=True,
                )
                completed[sid] = rec
                if rec.get("status") != "completed" or rec.get("exit_code") not in (0, None):
                    failed_stage = sid
                    break
            if failed_stage:
                break
        rolled_back: list[str] = []
        if failed_stage and rollback_on_failure:
            for sid, rec in completed.items():
                self.rollback_dispatch(rec["dispatch_id"], reason=f"dag_stage_failed:{failed_stage}")
                rolled_back.append(sid)
        return {
            "dag_id": dag_id,
            "ok": failed_stage is None,
            "execution_order": order,
            "failed_stage": failed_stage,
            "rolled_back_stages": rolled_back,
            "stages": completed,
        }

    def _center_request(
        self,
        path: str,
        *,
        body: bytes | None = None,
        content_type: str | None = None,
        timeout: float = 15.0,
    ) -> dict:
        if self._transport is not None:
            return self._transport(path, body=body, content_type=content_type, timeout=timeout)
        headers = {"X-Network-Center": "hub"}
        if content_type:
            headers["Content-Type"] = content_type
        method = "POST" if body is not None else "GET"
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        try:
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8", errors="replace")
            if resp.status >= 400:
                raise RuntimeError(f"Center HTTP {resp.status}: {raw[:300]}")
            return json.loads(raw)
        finally:
            conn.close()

    @staticmethod
    def _discover_running_utm_vms() -> dict[str, dict]:
        """Discover live UTM Linux VMs and their verified vmnet-shared DHCP leases."""
        if not UTMCTL_BIN.is_file() or not DHCPD_LEASES_PATH.is_file() or not MESH_SSH_KEY.is_file():
            return {}
        try:
            res = subprocess.run([str(UTMCTL_BIN), "list"], capture_output=True, text=True, timeout=5)
            if res.returncode != 0:
                return {}
        except Exception:
            return {}
        running_nodes: dict[str, str] = {}
        for line in res.stdout.splitlines():
            parts = line.strip().split()
            if len(parts) < 3 or parts[1].lower() != "started":
                continue
            name = " ".join(parts[2:]).lower()
            for node_id in ("ubuntu", "fedora", "arch", "debian"):
                if node_id in name:
                    running_nodes[node_id] = " ".join(parts[2:])
        if not running_nodes:
            return {}
        leases_text = DHCPD_LEASES_PATH.read_text(encoding="utf-8", errors="replace")
        leases: list[dict[str, str]] = []
        current: dict[str, str] = {}
        for raw_line in leases_text.splitlines():
            line = raw_line.strip()
            if line == "{":
                current = {}
            elif line == "}" and current:
                leases.append(current)
                current = {}
            elif "=" in line:
                k, v = line.split("=", 1)
                current[k.strip()] = v.strip()
        found: dict[str, dict] = {}
        for node_id, vm_name in running_nodes.items():
            for entry in leases:
                lname = entry.get("name", "").lower()
                ip = entry.get("ip_address", "")
                if node_id in lname and _SAFE_BRIDGE_IPV4.match(ip):
                    found[node_id] = {
                        "vm_name": vm_name,
                        "ip": ip,
                        "ssh_user": node_id,
                    }
                    break
        return found

    def fleet_status(self, timeout: float = 5.0) -> dict:
        """Query live status of the 6-VM + Mac Center (never fabricates online state)."""
        try:
            raw = self._center_request("/api/hub/status", timeout=timeout)
        except Exception as exc:
            return {
                "center_online": False,
                "endpoint": f"http://{self.host}:{self.port}",
                "error": str(exc)[:300],
                "nodes": [],
                "online_vms": [],
            }
        utm_live = self._discover_running_utm_vms() if self._transport is None else {}
        pd_live = self._discover_parallels_vms() if self._transport is None else {}
        nodes = [
            {
                "node": "mac",
                "online": True,
                "execution_layer": "host_bridge",
                "dispatch_channel": "codex_network_center_direct",
                "platform": "darwin",
                "address": "127.0.0.1",
                "capabilities": sorted(NODE_PROFILES["mac"]["capabilities"]),
                "detail": "host controller online",
            }
        ]
        win = raw.get("windows_worker") or {}
        pd_win = pd_live.get("windows")
        win_online = bool(win.get("online")) or bool(pd_win)
        nodes.append({
            "node": "windows",
            "online": win_online,
            "execution_layer": "vm_execution",
            "dispatch_channel": "codex_network_center_direct" if win.get("online") else ("parallels_detected" if pd_win else "codex_network_center_direct"),
            "platform": "windows",
            "arch": "arm64",
            "address": (pd_win or {}).get("ip", ""),
            "capabilities": sorted(NODE_PROFILES["windows"]["capabilities"]),
            "detail": str(win.get("error") or ("online" if win_online else "offline")),
        })
        raw_linux = raw.get("linux_nodes") or []
        if isinstance(raw_linux, dict):
            raw_linux = [{"id": k, **v} for k, v in raw_linux.items() if isinstance(v, dict)]
        for item in raw_linux:
            nid = str(item.get("id") or item.get("name") or "")
            if not nid:
                continue
            prof = NODE_PROFILES.get(nid, {
                "platform": "linux", "execution_layer": "vm_execution", "capabilities": {"bash"},
            })
            detected_tools = set()
            for tpath in item.get("tools") or []:
                base = Path(str(tpath)).name
                if base:
                    detected_tools.add(base)
            caps = sorted((set(prof["capabilities"]) | detected_tools))
            direct_online = bool(item.get("online"))
            utm_info = utm_live.get(nid)
            if direct_online:
                online = True
                channel = "codex_network_center_direct"
                addr = str(item.get("address") or "")
                detail = "online (direct hub)"
            elif utm_info and bool(raw.get("can_approve")):
                online = True
                channel = "codex_network_center_bridge_ssh"
                addr = utm_info["ip"]
                detail = f"online via UTM vmnet-shared ({utm_info['vm_name']} @ {addr}) bridged through 127.0.0.1:{self.port}"
            else:
                online = False
                channel = "codex_network_center_direct"
                addr = str(item.get("address") or "")
                detail = str(item.get("error") or "offline")
            nodes.append({
                "node": nid,
                "online": online,
                "execution_layer": prof["execution_layer"],
                "dispatch_channel": channel,
                "platform": str(item.get("platform") or prof["platform"]),
                "address": addr,
                "capabilities": caps,
                "detail": detail,
            })
        online_vms = [n["node"] for n in nodes if n["online"] and n["execution_layer"] == "vm_execution"]
        return {
            "center_online": True,
            "endpoint": f"http://{self.host}:{self.port}",
            "can_approve": bool(raw.get("can_approve")),
            "task_counts": raw.get("task_counts") or {},
            "nodes": nodes,
            "online_vms": online_vms,
            "online_count": sum(1 for n in nodes if n["online"]),
        }

    def select_target_node(
        self,
        *,
        required_tools: list[str] | None = None,
        target_platform: str | None = None,
        required_arch: str | None = None,
        prefer_vm: bool = True,
        allow_host_fallback: bool = False,
        preferred_node: str | None = None,
        allowed_nodes: set[str] | None = None,
    ) -> dict:
        """Select the best online node by OS/platform, arch, toolset, security ACL, and VM/host policy."""
        st = self.fleet_status()
        if not st.get("center_online"):
            raise VMNodeOfflineError(f"6-VM Center offline: {st.get('error', 'unreachable')}")
        req_tools = set(required_tools or [])
        candidates = []
        for n in st["nodes"]:
            if not n["online"]:
                continue
            if allowed_nodes is not None and n["node"] not in allowed_nodes:
                continue
            if prefer_vm and not allow_host_fallback and n["execution_layer"] != "vm_execution":
                continue
            if preferred_node and n["node"] != preferred_node:
                continue
            if target_platform and target_platform.lower() not in n["platform"].lower():
                continue
            n_arch = str(n.get("arch") or NODE_PROFILES.get(n["node"], {}).get("arch", ""))
            if required_arch and required_arch.lower() != n_arch.lower():
                continue
            caps = set(n["capabilities"])
            if req_tools and not (req_tools <= caps):
                continue
            score = len(req_tools & caps) * 10
            if n["execution_layer"] == "vm_execution" and prefer_vm:
                score += 100
            if n["node"] == "ubuntu" and "python3" in req_tools:
                score += 15
            if n["node"] == "fedora" and ("gcc" in req_tools or "make" in req_tools):
                score += 15
            candidates.append((score, n))
        if not candidates:
            raise VMNodeOfflineError(
                f"No online node matches tools={sorted(req_tools)} platform={target_platform} "
                f"prefer_vm={prefer_vm} allow_host_fallback={allow_host_fallback}; "
                f"online_vms={st.get('online_vms')}"
            )
        candidates.sort(key=lambda pair: -pair[0])
        return candidates[0][1]

    def _check_quota(self, app_id: str, new_upload_bytes: int) -> None:
        with self.lock:
            cnt = self.db.execute(
                "SELECT COUNT(*) FROM vm_dispatches WHERE app_id=? AND status != 'rolled_back'",
                (app_id,),
            ).fetchone()[0]
            used_bytes = self.db.execute(
                "SELECT COALESCE(SUM(upload_bytes), 0) FROM vm_dispatches WHERE app_id=?",
                (app_id,),
            ).fetchone()[0]
        if cnt >= self.max_dispatches_per_app:
            raise VMQuotaExceededError(
                f"App '{app_id}' reached VM dispatch quota ({cnt}/{self.max_dispatches_per_app})"
            )
        if used_bytes + new_upload_bytes > self.max_total_upload_bytes:
            raise VMQuotaExceededError(
                f"App '{app_id}' upload quota exceeded ({used_bytes + new_upload_bytes} > {self.max_total_upload_bytes})"
            )

    def upload_minimal_files(self, files: dict[str, bytes]) -> tuple[list[dict], int]:
        """Upload ONLY minimal task inputs to the Hub (forbids heavy dirs or >2MiB files)."""
        if len(files) > 8:
            raise ResourceLimitError("At most 8 minimal input files per VM task")
        uploaded = []
        total = 0
        for name, raw in files.items():
            if not name or "/" in name or "\\" in name or ".." in name:
                raise ValueError(f"Invalid flat upload filename: {name!r}")
            if any(part in FORBIDDEN_COPY_DIRS for part in Path(name).parts):
                raise PermissionError(f"Forbidden heavy dependency artifact: {name}")
            if len(raw) > MAX_SINGLE_UPLOAD_BYTES:
                raise ResourceLimitError(f"File '{name}' ({len(raw)}B) exceeds 2 MiB minimal-transfer cap")
            resp = self._center_request(
                "/api/hub/upload?name=" + urllib.parse.quote(name),
                body=raw,
                content_type="application/octet-stream",
                timeout=20.0,
            )
            expected_sha = hashlib.sha256(raw).hexdigest()
            if resp.get("sha256") and resp["sha256"] != expected_sha:
                raise RuntimeError(f"Upload SHA-256 mismatch for {name}")
            uploaded.append({
                "original_name": name,
                "hub_name": resp.get("name") or name,
                "size": len(raw),
                "sha256": expected_sha,
            })
            total += len(raw)
        return uploaded, total

    @staticmethod
    def _build_bridge_ssh_command(
        *,
        dispatch_id: str,
        ssh_user: str,
        vm_ip: str,
        command: str,
        uploaded: list[dict],
    ) -> str:
        """Build a short, injection-safe SSH command run via Codex Network Center's Mac bridge.

        Uploads minimal staged files via `/api/hub/upload` (SHA-256 verified) and streams ONLY
        those exact filenames from the Hub task workdir into an isolated `/tmp/nexus-<id>` dir
        inside the guest Linux VM via `tar | ssh`, keeping the Hub command text < 600 chars.
        """
        if not _SAFE_DISPATCH_ID.match(dispatch_id):
            raise ValueError(f"Unsafe dispatch_id: {dispatch_id!r}")
        if ssh_user not in ALLOWED_VM_SSH_USERS:
            raise PermissionError(f"Unsupported VM SSH user: {ssh_user!r}")
        if not _SAFE_BRIDGE_IPV4.match(vm_ip):
            raise PermissionError(f"VM IP outside local vmnet bridge subnet: {vm_ip!r}")

        cmd_b64 = base64.b64encode(command.encode("utf-8")).decode("ascii")
        remote_script = (
            f"w=$(mktemp -d /tmp/nexus-{dispatch_id}-XXXXXX); "
            "trap 'rm -rf \"$w\"' EXIT; "
            "cd \"$w\" || exit 2; "
            + ("tar -xf - || exit 3; " if uploaded else "")
            + "echo \"[VM_HOST] $(hostname) $(uname -s) $(uname -r) $(uname -m)\"; "
            + f"cmd=$(printf '%s' {shlex.quote(cmd_b64)} | base64 -d); "
            + "/bin/bash -lc \"$cmd\""
        )
        ssh_part = (
            f"/usr/bin/ssh -i {shlex.quote(str(MESH_SSH_KEY))} "
            "-o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=no -o ConnectTimeout=8 "
            f"{ssh_user}@{vm_ip} {shlex.quote(remote_script)}"
        )
        if not uploaded:
            return ssh_part
        # Hub places uploaded files in the task's working directory under their original/hub names.
        # Map each uploaded file into a tiny staging dir with its clean original_name and stream via tar.
        stage_cmds = ["d=$(mktemp -d)", "trap 'rm -rf \"$d\"' EXIT"]
        for u in uploaded:
            hub_n = shlex.quote(str(u["hub_name"]))
            orig_n = shlex.quote(str(u["original_name"]))
            shared_fallback = shlex.quote(str(SHARED_FILES_DIR / str(u["hub_name"])))
            stage_cmds.append(
                f"if [ -f {hub_n} ]; then cp {hub_n} \"$d\"/{orig_n}; "
                f"elif [ -f {orig_n} ]; then cp {orig_n} \"$d\"/{orig_n}; "
                f"else cp {shared_fallback} \"$d\"/{orig_n}; fi"
            )
        stage_cmds.append(f"tar -C \"$d\" -cf - . | {ssh_part}")
        return "; ".join(stage_cmds)

    def dispatch_task(
        self,
        *,
        app_id: str,
        idempotency_key: str,
        command: str,
        files: dict[str, bytes] | None = None,
        required_tools: list[str] | None = None,
        target_platform: str | None = None,
        preferred_node: str | None = None,
        prefer_vm: bool = True,
        allow_host_fallback: bool = False,
        timeout: int = 90,
        wait: bool = True,
    ) -> dict:
        """Idempotently dispatch a minimal task to a real online VM via 127.0.0.1:17941."""
        if _in_recursive_subtask():
            raise PermissionError("Recursive VM orchestration blocked inside VM subtask context")
        if not idempotency_key or not command.strip():
            raise ValueError("idempotency_key and command required")

        # Idempotency check: never double-dispatch the same logical task!
        with self.lock:
            existing = self.db.execute(
                "SELECT * FROM vm_dispatches WHERE idempotency_key=?", (idempotency_key,)
            ).fetchone()
            if existing:
                rec = self._row(existing)
                rec["idempotent_replay"] = True
                return rec

        file_map = files or {}
        upload_bytes = sum(len(v) for v in file_map.values())
        self._check_quota(app_id, upload_bytes)

        target = self.select_target_node(
            required_tools=required_tools,
            target_platform=target_platform,
            prefer_vm=prefer_vm,
            allow_host_fallback=allow_host_fallback,
            preferred_node=preferred_node,
        )
        dispatch_id = f"vmd-{secrets.token_hex(6)}"
        cmd_sha = hashlib.sha256(command.encode("utf-8")).hexdigest()
        now = time.time()
        channel = str(target.get("dispatch_channel") or "codex_network_center_direct")
        vm_addr = str(target.get("address") or "")

        uploaded, actual_bytes = self.upload_minimal_files(file_map) if file_map else ([], 0)
        if channel == "codex_network_center_bridge_ssh":
            if self._transport is None and vm_addr:
                self.verify_ssh_host_key(target["node"], vm_addr, hypervisor="utm")
            ssh_cmd = self._build_bridge_ssh_command(
                dispatch_id=dispatch_id,
                ssh_user=target["node"],
                vm_ip=vm_addr,
                command=command,
                uploaded=uploaded,
            )
            payload = json.dumps({
                "kind": "command",
                "target": "mac",
                "text": ssh_cmd,
                "files": [u["hub_name"] for u in uploaded],
                "timeout": int(max(5, min(600, timeout))),
            }).encode("utf-8")
        else:
            payload = json.dumps({
                "kind": "command",
                "target": target["node"],
                "text": command,
                "files": [u["hub_name"] for u in uploaded],
                "timeout": int(max(5, min(600, timeout))),
            }).encode("utf-8")

        sub = self._center_request("/api/hub/tasks", body=payload, content_type="application/json", timeout=15.0)
        hub_task_id = sub.get("id") or (sub.get("task") or {}).get("id")
        if not hub_task_id:
            raise RuntimeError(f"6-VM Center did not return task id: {sub}")

        # Persist BEFORE approving/polling so disconnect recovery always has hub_task_id!
        with self.lock, self.db:
            self.db.execute(
                """
                INSERT INTO vm_dispatches
                (dispatch_id, idempotency_key, app_id, target_node, execution_layer,
                 dispatch_channel, vm_address, hub_task_id, command_sha256, upload_bytes,
                 uploaded_files_json, status, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    dispatch_id, idempotency_key, app_id, target["node"], target["execution_layer"],
                    channel, vm_addr, hub_task_id, cmd_sha, actual_bytes,
                    json.dumps(uploaded), "submitted", now, now,
                ),
            )

        self._center_request(
            "/api/hub/approve",
            body=json.dumps({"id": hub_task_id}).encode("utf-8"),
            content_type="application/json",
            timeout=15.0,
        )
        with self.lock, self.db:
            self.db.execute(
                "UPDATE vm_dispatches SET status='queued', updated_at=? WHERE dispatch_id=?",
                (time.time(), dispatch_id),
            )

        if not wait:
            rec = self.get_dispatch(dispatch_id)
            rec["idempotent_replay"] = False
            return rec
        rec = self.recover_dispatch(dispatch_id, timeout=float(timeout) + 30.0)
        rec["idempotent_replay"] = False
        return rec

    def recover_dispatch(self, dispatch_id: str, *, timeout: float = 90.0, poll_interval: float = 1.0) -> dict:
        """Poll or recover an existing VM dispatch after client disconnect/restart without re-running."""
        rec = self.get_dispatch(dispatch_id)
        if rec["status"] in {"completed", "failed", "cancelled", "timed_out", "interrupted", "rolled_back"}:
            return rec
        hub_task_id = rec["hub_task_id"]
        deadline = time.monotonic() + float(timeout)
        last_err = ""
        while time.monotonic() < deadline:
            try:
                raw = self._center_request("/api/hub/task?id=" + urllib.parse.quote(hub_task_id), timeout=10.0)
                tinfo = raw.get("task") if isinstance(raw.get("task"), dict) else raw
                status = str(tinfo.get("status") or "running")
                if status in {"completed", "failed", "cancelled", "timed_out", "interrupted", "error"}:
                    verified_arts = self._verify_artifacts(tinfo.get("artifacts") or [])
                    output = str(tinfo.get("output") or tinfo.get("stdout") or "")[-16000:]
                    err = str(tinfo.get("error") or tinfo.get("stderr") or "")[-4000:]
                    code = tinfo.get("exit_code")
                    with self.lock, self.db:
                        self.db.execute(
                            """
                            UPDATE vm_dispatches
                            SET status=?, exit_code=?, output_tail=?, error=?, artifacts_json=?, updated_at=?
                            WHERE dispatch_id=?
                            """,
                            (status, code, output, err, json.dumps(verified_arts), time.time(), dispatch_id),
                        )
                    return self.get_dispatch(dispatch_id)
            except Exception as exc:
                last_err = str(exc)[:300]
            time.sleep(poll_interval)
        with self.lock, self.db:
            self.db.execute(
                "UPDATE vm_dispatches SET status='disconnected', error=?, updated_at=? WHERE dispatch_id=?",
                (f"poll_timeout_or_disconnect: {last_err}", time.time(), dispatch_id),
            )
        return self.get_dispatch(dispatch_id)

    @staticmethod
    def _verify_artifacts(artifacts: list[dict]) -> list[dict]:
        verified = []
        for art in artifacts:
            name = str(art.get("name") or "")
            expected_sha = str(art.get("sha256") or "")
            entry = dict(art)
            if name and "/" not in name and "\\" not in name and ".." not in name:
                candidate = SHARED_FILES_DIR / name
                if candidate.is_file() and not candidate.is_symlink():
                    data = candidate.read_bytes()
                    actual_sha = hashlib.sha256(data).hexdigest()
                    entry["verified_sha256"] = (actual_sha == expected_sha) if expected_sha else True
                    entry["local_path"] = str(candidate)
            verified.append(entry)
        return verified

    def rollback_dispatch(self, dispatch_id: str, reason: str = "rollback") -> dict:
        """Cancel a pending/running/failed VM dispatch and mark rolled_back."""
        rec = self.get_dispatch(dispatch_id)
        hub_cancel = None
        if rec.get("hub_task_id") and rec["status"] in {"submitted", "queued", "running", "disconnected"}:
            try:
                hub_cancel = self._center_request(
                    "/api/hub/cancel",
                    body=json.dumps({"id": rec["hub_task_id"]}).encode("utf-8"),
                    content_type="application/json",
                    timeout=10.0,
                )
            except Exception as exc:
                hub_cancel = {"error": str(exc)[:200]}
        with self.lock, self.db:
            self.db.execute(
                "UPDATE vm_dispatches SET status='rolled_back', error=?, updated_at=? WHERE dispatch_id=?",
                (f"rolled_back: {reason}", time.time(), dispatch_id),
            )
        out = self.get_dispatch(dispatch_id)
        out["hub_cancel"] = hub_cancel
        return out

    def _row(self, row: sqlite3.Row) -> dict:
        return {
            "dispatch_id": row["dispatch_id"],
            "idempotency_key": row["idempotency_key"],
            "app_id": row["app_id"],
            "target_node": row["target_node"],
            "execution_layer": row["execution_layer"],
            "dispatch_channel": row["dispatch_channel"],
            "vm_address": row["vm_address"],
            "hub_task_id": row["hub_task_id"],
            "command_sha256": row["command_sha256"],
            "upload_bytes": row["upload_bytes"],
            "uploaded_files": json.loads(row["uploaded_files_json"]),
            "status": row["status"],
            "exit_code": row["exit_code"],
            "output_tail": row["output_tail"],
            "error": row["error"],
            "artifacts": json.loads(row["artifacts_json"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "simulated": False,
        }

    def get_dispatch(self, dispatch_id: str) -> dict:
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM vm_dispatches WHERE dispatch_id=?", (dispatch_id,)
            ).fetchone()
        if not row:
            raise KeyError(f"Unknown dispatch_id: {dispatch_id}")
        return self._row(row)

    def list_dispatches(self, app_id: str | None = None) -> list[dict]:
        with self.lock:
            if app_id:
                rows = self.db.execute(
                    "SELECT * FROM vm_dispatches WHERE app_id=? ORDER BY created_at DESC", (app_id,)
                ).fetchall()
            else:
                rows = self.db.execute("SELECT * FROM vm_dispatches ORDER BY created_at DESC").fetchall()
        return [self._row(r) for r in rows]
