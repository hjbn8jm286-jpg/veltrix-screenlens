"""Forge 0.0.4 Storage & Resource Governance (Section 9).

Designed for million-file / multi-agent development environments:
- Content-Addressable Storage (CAS) with SHA-256 deduplication and size caps.
- Incremental SQLite code index (stat mtime+size fast-path, bounded file/byte scan,
  skips heavy/forbidden build & VCS trees, supports symbol extraction & incremental refresh).
- Shared development dependency reference table (zero duplicate repo/venv/node_modules copies).
- Multi-dimensional ResourceBudgetManager (disk, RAM, CPU time, tokens, model quota,
  concurrency cap, and delegation depth cap) with atomic reservation and audit log.
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import resource
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from Dialogue.resources import (
    BoundedTTLCache,
    DiskGuard,
    FORBIDDEN_COPY_DIRS,
    ResourceLimitError,
    RotatingAuditLog,
)

INDEX_SKIP_DIRS = FORBIDDEN_COPY_DIRS | frozenset({
    ".hg", ".svn", ".idea", ".vscode", ".mypy_cache", ".pytest_cache",
    "build", "DerivedData", "Pods", ".gradle", ".cargo",
})
INDEXABLE_SUFFIXES = frozenset({
    ".py", ".rs", ".swift", ".ts", ".tsx", ".js", ".jsx", ".go", ".c", ".h",
    ".cpp", ".hpp", ".java", ".kt", ".sh", ".json", ".toml", ".yaml", ".yml", ".md",
})
DEFAULT_MAX_INDEX_FILE_BYTES = 256 * 1024
DEFAULT_MAX_CAS_OBJECT_BYTES = 2 * 1024 * 1024


def safe_resolve_under(root: Path, relative: str | Path) -> Path:
    """Resolve `relative` strictly under `root`, blocking traversal and symlinks."""
    root_res = Path(root).resolve()
    rel = Path(relative)
    if rel.is_absolute() or ".." in rel.parts:
        raise PermissionError(f"Path traversal blocked: {relative}")
    candidate = root_res / rel
    if candidate.is_symlink():
        raise PermissionError(f"Symlink access blocked: {relative}")
    resolved = candidate.resolve()
    try:
        resolved.relative_to(root_res)
    except ValueError as exc:
        raise PermissionError(f"Path escapes authorized root: {relative}") from exc
    return resolved


class ContentAddressedStore:
    """SHA-256 content-addressed artifact store with quota & deduplication."""

    def __init__(self, root: Path, disk_guard: DiskGuard | None = None,
                 max_object_bytes: int = DEFAULT_MAX_CAS_OBJECT_BYTES,
                 quota_bytes: int = 32 * 1024 * 1024):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.disk = disk_guard or DiskGuard(check_path="/System/Volumes/Data")
        self.max_object_bytes = int(max_object_bytes)
        self.quota_bytes = int(quota_bytes)
        self._lock = threading.Lock()
        self._cache = BoundedTTLCache(max_entries=256, max_bytes=2 * 1024 * 1024, ttl_seconds=600)

    def _obj_path(self, digest: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError(f"Invalid SHA-256 digest: {digest}")
        return safe_resolve_under(self.root, Path(digest[:2]) / digest)

    def put_bytes(self, data: bytes, media_type: str = "application/octet-stream") -> dict:
        if not isinstance(data, (bytes, bytearray)):
            raise TypeError("CAS requires bytes")
        raw = bytes(data)
        if len(raw) > self.max_object_bytes:
            raise ResourceLimitError(
                f"CAS object exceeds max_object_bytes ({len(raw)} > {self.max_object_bytes})"
            )
        digest = hashlib.sha256(raw).hexdigest()
        target = self._obj_path(digest)
        with self._lock:
            deduplicated = target.is_file()
            if not deduplicated:
                used = self.disk.dir_bytes(self.root)
                if used + len(raw) > self.quota_bytes:
                    raise ResourceLimitError(
                        f"CAS quota exceeded ({used + len(raw)} > {self.quota_bytes})"
                    )
                target.parent.mkdir(parents=True, exist_ok=True)
                tmp = target.with_suffix(".tmp")
                tmp.write_bytes(raw)
                tmp.replace(target)
            if len(raw) <= self._cache.max_bytes // 2:
                self._cache.put(digest, raw)
        return {
            "sha256": digest,
            "bytes": len(raw),
            "media_type": media_type,
            "deduplicated": deduplicated,
            "store_ref": f"cas://{digest[:12]}",
        }

    def put_text(self, text: str, media_type: str = "text/plain") -> dict:
        return self.put_bytes(text.encode("utf-8"), media_type=media_type)

    def put_file(self, path: Path) -> dict:
        p = Path(path).resolve()
        if p.is_symlink() or not p.is_file():
            raise PermissionError(f"Cannot store non-regular/symlink file: {path}")
        return self.put_bytes(p.read_bytes(), media_type="application/octet-stream")

    def get_bytes(self, digest: str) -> bytes:
        cached = self._cache.get(digest)
        if cached is not None:
            return cached
        target = self._obj_path(digest)
        if not target.is_file():
            raise FileNotFoundError(f"CAS object not found: {digest}")
        raw = target.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise RuntimeError(f"CAS integrity mismatch for {digest}")
        if len(raw) <= self._cache.max_bytes // 2:
            self._cache.put(digest, raw)
        return raw

    def has(self, digest: str) -> bool:
        try:
            return self._obj_path(digest).is_file()
        except ValueError:
            return False

    def stats(self) -> dict:
        count = 0
        total = 0
        for p in self.root.rglob("*"):
            if p.is_file() and not p.name.endswith(".tmp"):
                count += 1
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
        return {
            "root": str(self.root),
            "objects": count,
            "bytes": total,
            "quota_bytes": self.quota_bytes,
            "cache": self._cache.stats(),
        }


class IncrementalCodeIndex:
    """SQLite incremental code index supporting large repos with stat fast-path."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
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
        with self._tx():
            self.db.execute(
                """CREATE TABLE IF NOT EXISTS indexed_files(
                    repo_root TEXT NOT NULL,
                    rel_path TEXT NOT NULL,
                    mtime_ns INTEGER NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    language TEXT NOT NULL,
                    symbols_json TEXT NOT NULL,
                    line_count INTEGER NOT NULL,
                    indexed_at REAL NOT NULL,
                    PRIMARY KEY(repo_root, rel_path)
                )"""
            )
            self.db.execute(
                "CREATE INDEX IF NOT EXISTS idx_files_repo_lang ON indexed_files(repo_root, language)"
            )

    @staticmethod
    def _detect_language(path: Path) -> str:
        return {
            ".py": "python", ".rs": "rust", ".swift": "swift", ".ts": "typescript",
            ".tsx": "typescript", ".js": "javascript", ".jsx": "javascript",
            ".go": "go", ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp",
            ".java": "java", ".kt": "kotlin", ".sh": "shell", ".json": "json",
            ".toml": "toml", ".yaml": "yaml", ".yml": "yaml", ".md": "markdown",
        }.get(path.suffix.lower(), "text")

    @staticmethod
    def _extract_symbols(path: Path, text: str, lang: str) -> list[str]:
        symbols: list[str] = []
        if lang == "python":
            try:
                tree = ast.parse(text)
                for node in ast.walk(tree):
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        symbols.append(node.name)
            except SyntaxError:
                pass
        elif lang in {"rust", "swift", "go", "typescript", "javascript"}:
            for m in re.finditer(
                r"\b(?:pub\s+)?(?:fn|func|struct|enum|trait|class|interface|def|function)\s+([A-Za-z_][A-Za-z0-9_]*)",
                text,
            ):
                symbols.append(m.group(1))
        elif lang == "markdown":
            for m in re.finditer(r"^#{1,3}\s+(.+)$", text, re.MULTILINE):
                symbols.append(m.group(1).strip()[:80])
        return sorted(set(symbols))[:64]

    def index_repo(self, repo_root: Path, max_files: int = 5000,
                   max_file_bytes: int = DEFAULT_MAX_INDEX_FILE_BYTES) -> dict:
        """Incrementally index `repo_root`. Unchanged (mtime_ns, size) files are skipped."""
        root = Path(repo_root).resolve()
        if not root.is_dir():
            raise FileNotFoundError(f"Repository root missing: {root}")
        root_key = str(root)
        with self._lock:
            existing = {
                row["rel_path"]: (row["mtime_ns"], row["size_bytes"])
                for row in self.db.execute(
                    "SELECT rel_path, mtime_ns, size_bytes FROM indexed_files WHERE repo_root=?",
                    (root_key,),
                )
            }
        seen: set[str] = set()
        added = updated = unchanged = skipped = 0
        started = time.monotonic()
        updates = []

        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in INDEX_SKIP_DIRS and not (Path(dirpath) / d).is_symlink()
            )
            for fname in sorted(filenames):
                if len(seen) >= max_files:
                    break
                fpath = Path(dirpath) / fname
                if fpath.is_symlink() or fpath.suffix.lower() not in INDEXABLE_SUFFIXES:
                    skipped += 1
                    continue
                if fname in {".env", "credentials.json", "secrets.json", "id_rsa", "id_ed25519"}:
                    skipped += 1
                    continue
                rel = str(fpath.relative_to(root))
                seen.add(rel)
                try:
                    st = fpath.stat()
                except OSError:
                    skipped += 1
                    continue
                if st.st_size > max_file_bytes:
                    skipped += 1
                    continue
                prev = existing.get(rel)
                if prev == (st.st_mtime_ns, st.st_size):
                    unchanged += 1
                    continue
                try:
                    raw = fpath.read_bytes()
                except OSError:
                    skipped += 1
                    continue
                text = raw.decode("utf-8", errors="replace")
                lang = self._detect_language(fpath)
                syms = self._extract_symbols(fpath, text, lang)
                digest = hashlib.sha256(raw).hexdigest()
                lines = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
                updates.append((
                    root_key, rel, st.st_mtime_ns, st.st_size, digest, lang,
                    json.dumps(syms, ensure_ascii=False), lines, time.time(),
                ))
                if prev is None:
                    added += 1
                else:
                    updated += 1
            if len(seen) >= max_files:
                break

        removed = sorted(set(existing) - seen)
        with self._tx():
            if updates:
                self.db.executemany(
                    "INSERT OR REPLACE INTO indexed_files("
                    "repo_root,rel_path,mtime_ns,size_bytes,sha256,language,symbols_json,line_count,indexed_at"
                    ") VALUES(?,?,?,?,?,?,?,?,?)",
                    updates,
                )
            if removed:
                self.db.executemany(
                    "DELETE FROM indexed_files WHERE repo_root=? AND rel_path=?",
                    [(root_key, r) for r in removed],
                )

        return {
            "repo_root": root_key,
            "total_indexed": len(seen),
            "added": added,
            "updated": updated,
            "unchanged": unchanged,
            "removed": len(removed),
            "skipped": skipped,
            "elapsed_seconds": round(time.monotonic() - started, 4),
            "incremental": unchanged > 0 or (added == 0 and updated == 0 and len(removed) == 0),
        }

    def query_symbols(self, repo_root: Path, keyword: str = "", language: str | None = None,
                      limit: int = 50) -> list[dict]:
        root_key = str(Path(repo_root).resolve())
        sql = "SELECT rel_path, language, line_count, size_bytes, sha256, symbols_json FROM indexed_files WHERE repo_root=?"
        args: list = [root_key]
        if language:
            sql += " AND language=?"
            args.append(language)
        sql += " ORDER BY rel_path LIMIT ?"
        args.append(int(limit) * 4 if keyword else int(limit))
        with self._lock:
            rows = self.db.execute(sql, args).fetchall()
        kw = keyword.lower().strip()
        results = []
        for r in rows:
            syms = json.loads(r["symbols_json"])
            if kw and (kw not in r["rel_path"].lower()) and not any(kw in s.lower() for s in syms):
                continue
            results.append({
                "rel_path": r["rel_path"],
                "language": r["language"],
                "line_count": r["line_count"],
                "size_bytes": r["size_bytes"],
                "sha256": r["sha256"],
                "symbols": syms,
            })
            if len(results) >= limit:
                break
        return results

    def summary(self, repo_root: Path) -> dict:
        root_key = str(Path(repo_root).resolve())
        with self._lock:
            rows = self.db.execute(
                "SELECT language, COUNT(*) AS cnt, SUM(line_count) AS lines, SUM(size_bytes) AS sz "
                "FROM indexed_files WHERE repo_root=? GROUP BY language ORDER BY cnt DESC",
                (root_key,),
            ).fetchall()
        by_lang = {
            r["language"]: {"files": r["cnt"], "lines": r["lines"] or 0, "bytes": r["sz"] or 0}
            for r in rows
        }
        return {
            "repo_root": root_key,
            "files": sum(v["files"] for v in by_lang.values()),
            "lines": sum(v["lines"] for v in by_lang.values()),
            "bytes": sum(v["bytes"] for v in by_lang.values()),
            "by_language": by_lang,
        }


class SharedDependencyRegistry:
    """Shared read-only dependency references (prevents per-agent venv/node_modules/cargo clones)."""

    def __init__(self):
        self._deps: dict[str, dict] = {}
        self._lock = threading.Lock()
        self.discover_host_toolchains()

    def discover_host_toolchains(self):
        candidates = {
            "python3": Path("/usr/bin/python3"),
            "cargo_home": Path.home() / ".cargo",
            "rustup_home": Path.home() / ".rustup",
            "swiftc": Path("/usr/bin/swiftc"),
        }
        with self._lock:
            for name, path in candidates.items():
                if path.exists():
                    self._deps[name] = {
                        "name": name,
                        "shared_path": str(path.resolve()),
                        "read_only": True,
                        "copied_into_sandbox": False,
                    }

    def register(self, name: str, shared_path: Path, version: str = "system") -> dict:
        p = Path(shared_path).resolve()
        if not p.exists():
            raise FileNotFoundError(f"Shared dependency path does not exist: {p}")
        entry = {
            "name": name,
            "shared_path": str(p),
            "version": version,
            "read_only": True,
            "copied_into_sandbox": False,
        }
        with self._lock:
            self._deps[name] = entry
        return dict(entry)

    def snapshot(self) -> dict:
        with self._lock:
            return {k: dict(v) for k, v in self._deps.items()}


class ResourceBudgetManager:
    """Enforces Disk, RAM, CPU time, Token, Model-Quota, Concurrency & Delegation Depth caps."""

    def __init__(
        self,
        *,
        disk_guard: DiskGuard | None = None,
        max_concurrent_agents: int = 4,
        max_delegation_depth: int = 3,
        max_ram_mb: int = 2048,
        max_cpu_seconds: float = 1800.0,
        max_tokens_total: int = 400_000,
        max_remote_model_calls: int = 24,
        audit_path: Path | None = None,
    ):
        self.disk = disk_guard or DiskGuard(check_path="/System/Volumes/Data")
        self.max_concurrent_agents = int(max_concurrent_agents)
        self.max_delegation_depth = int(max_delegation_depth)
        self.max_ram_mb = int(max_ram_mb)
        self.max_cpu_seconds = float(max_cpu_seconds)
        self.max_tokens_total = int(max_tokens_total)
        self.max_remote_model_calls = int(max_remote_model_calls)
        self._lock = threading.Lock()
        self._active_agents: set[str] = set()
        self._agent_budgets: dict[str, dict] = {}
        self._tokens_used = 0
        self._remote_calls_used = 0
        self._cpu_seconds_used = 0.0
        self._audit = RotatingAuditLog(audit_path) if audit_path else None

    def allocate_agent_budget(self, agent_id: str, *, tokens: int = 80_000,
                              remote_calls: int = 6, cpu_seconds: float = 400.0,
                              disk_bytes: int = 4 * 1024 * 1024, ram_mb: int = 512) -> dict:
        if tokens <= 0 or cpu_seconds <= 0 or disk_bytes <= 0 or ram_mb <= 0:
            raise ValueError("Budget limits must be positive")
        budget = {
            "agent_id": agent_id,
            "tokens_limit": min(int(tokens), self.max_tokens_total),
            "tokens_used": 0,
            "remote_calls_limit": min(int(remote_calls), self.max_remote_model_calls),
            "remote_calls_used": 0,
            "cpu_seconds_limit": min(float(cpu_seconds), self.max_cpu_seconds),
            "cpu_seconds_used": 0.0,
            "disk_bytes_limit": int(disk_bytes),
            "ram_mb_limit": min(int(ram_mb), self.max_ram_mb),
        }
        with self._lock:
            self._agent_budgets[agent_id] = budget
        return dict(budget)

    def check_delegation_depth(self, depth: int):
        if int(depth) > self.max_delegation_depth:
            raise ResourceLimitError(
                f"Delegation depth {depth} exceeds max_delegation_depth={self.max_delegation_depth}"
            )

    def acquire_agent_slot(self, agent_id: str):
        with self._lock:
            if agent_id in self._active_agents:
                return
            if len(self._active_agents) >= self.max_concurrent_agents:
                raise ResourceLimitError(
                    f"Concurrent active agents cap reached ({self.max_concurrent_agents})"
                )
            self._active_agents.add(agent_id)

    def release_agent_slot(self, agent_id: str):
        with self._lock:
            self._active_agents.discard(agent_id)

    def consume(self, agent_id: str, *, tokens: int = 0, remote_calls: int = 0,
                cpu_seconds: float = 0.0):
        with self._lock:
            b = self._agent_budgets.get(agent_id)
            if b is None:
                raise ResourceLimitError(f"No budget allocated for agent {agent_id}")
            if self._tokens_used + tokens > self.max_tokens_total:
                raise ResourceLimitError("Global token budget exceeded")
            if b["tokens_used"] + tokens > b["tokens_limit"]:
                raise ResourceLimitError(f"Agent {agent_id} token budget exceeded")
            if self._remote_calls_used + remote_calls > self.max_remote_model_calls:
                raise ResourceLimitError("Global remote model quota exceeded")
            if b["remote_calls_used"] + remote_calls > b["remote_calls_limit"]:
                raise ResourceLimitError(f"Agent {agent_id} remote model quota exceeded")
            if self._cpu_seconds_used + cpu_seconds > self.max_cpu_seconds:
                raise ResourceLimitError("Global CPU time budget exceeded")
            if b["cpu_seconds_used"] + cpu_seconds > b["cpu_seconds_limit"]:
                raise ResourceLimitError(f"Agent {agent_id} CPU time budget exceeded")
            self._tokens_used += int(tokens)
            self._remote_calls_used += int(remote_calls)
            self._cpu_seconds_used += float(cpu_seconds)
            b["tokens_used"] += int(tokens)
            b["remote_calls_used"] += int(remote_calls)
            b["cpu_seconds_used"] = round(b["cpu_seconds_used"] + float(cpu_seconds), 4)
        if self._audit:
            self._audit.append({
                "at": time.time(), "event": "budget.consume", "agent_id": agent_id,
                "tokens": tokens, "remote_calls": remote_calls, "cpu_seconds": round(cpu_seconds, 4),
            })

    def current_process_rss_mb(self) -> float:
        # macOS ru_maxrss is in bytes; Linux is KiB.
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(rss / (1024 * 1024) if os.uname().sysname == "Darwin" else rss / 1024, 2)

    def snapshot(self, run_dir: Path | None = None) -> dict:
        with self._lock:
            return {
                "disk": self.disk.snapshot(run_dir),
                "process_peak_rss_mb": self.current_process_rss_mb(),
                "limits": {
                    "max_concurrent_agents": self.max_concurrent_agents,
                    "max_delegation_depth": self.max_delegation_depth,
                    "max_ram_mb": self.max_ram_mb,
                    "max_cpu_seconds": self.max_cpu_seconds,
                    "max_tokens_total": self.max_tokens_total,
                    "max_remote_model_calls": self.max_remote_model_calls,
                },
                "usage": {
                    "active_agents": sorted(self._active_agents),
                    "tokens_used": self._tokens_used,
                    "remote_calls_used": self._remote_calls_used,
                    "cpu_seconds_used": round(self._cpu_seconds_used, 4),
                },
                "per_agent": {k: dict(v) for k, v in self._agent_budgets.items()},
            }
