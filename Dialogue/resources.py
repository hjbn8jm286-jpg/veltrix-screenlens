"""Resource, disk-safety, log-rotation, bounded-cache, token-budget and concurrency guards.

Enforces Dialogue 0.0.2 section 7 hard limits:
- Blocks heavy builds / dependency installs while free disk space is below safe threshold.
- Enforces per-run disk quotas and rejects duplicating project repos or build trees.
- Provides size+count+TTL bounded caches (fixing Genesis 0.0.1 byte-unbounded cache gap).
- Provides rotating audit logs, token reservation/accounting, and concurrency caps.
"""
import hashlib
import json
import os
import shutil
import threading
import time
from collections import OrderedDict, deque
from pathlib import Path

DEFAULT_SAFE_DISK_BYTES = 10 * 1024 * 1024 * 1024  # 10 GiB safe floor
DEFAULT_RUN_QUOTA_BYTES = 16 * 1024 * 1024         # 16 MiB per meeting run dir
FORBIDDEN_COPY_DIRS = frozenset({
    ".git", ".build", "node_modules", "venv", ".venv", "target", "dist", "__pycache__",
})


class ResourceLimitError(RuntimeError):
    """Raised when disk safety, quota, budget, cache or concurrency limit is breached."""


class DiskGuard:
    """Checks free space before heavy operations and enforces per-directory quotas."""

    def __init__(self, check_path="/", min_free_bytes=DEFAULT_SAFE_DISK_BYTES,
                 run_quota_bytes=DEFAULT_RUN_QUOTA_BYTES, free_bytes_provider=None):
        if min_free_bytes < 0 or run_quota_bytes < 4096:
            raise ValueError("Invalid disk guard thresholds")
        self.check_path = Path(check_path)
        self.min_free_bytes = int(min_free_bytes)
        self.run_quota_bytes = int(run_quota_bytes)
        self._free_provider = free_bytes_provider

    def free_bytes(self):
        if self._free_provider is not None:
            return int(self._free_provider())
        return int(shutil.disk_usage(self.check_path).free)

    def is_safe_for_heavy_work(self):
        return self.free_bytes() >= self.min_free_bytes

    def require_safe_for_heavy_work(self, operation="heavy_build"):
        free = self.free_bytes()
        if free < self.min_free_bytes:
            raise ResourceLimitError(
                f"Blocked '{operation}': free disk {free / (1024**3):.2f} GiB is below "
                f"safe threshold {self.min_free_bytes / (1024**3):.2f} GiB"
            )
        return free

    def dir_bytes(self, folder):
        root = Path(folder)
        if not root.exists():
            return 0
        total = 0
        for p in root.rglob("*"):
            if p.is_symlink():
                continue
            if p.is_file():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
        return total

    def check_run_quota(self, folder, additional_bytes=0):
        used = self.dir_bytes(folder)
        if used + int(additional_bytes) > self.run_quota_bytes:
            raise ResourceLimitError(
                f"Run directory quota exceeded: {used + additional_bytes} > {self.run_quota_bytes} bytes"
            )
        return used

    @staticmethod
    def assert_no_duplicate_repo_copy(relative_path):
        parts = Path(relative_path).parts
        for part in parts:
            if part in FORBIDDEN_COPY_DIRS:
                raise ResourceLimitError(
                    f"Duplicate repo/dependency storage forbidden: '{relative_path}'"
                )

    def snapshot(self, run_dir=None):
        free = self.free_bytes()
        info = {
            "free_bytes": free,
            "free_gib": round(free / (1024 ** 3), 3),
            "safe_floor_bytes": self.min_free_bytes,
            "low_disk_mode": free < self.min_free_bytes,
            "heavy_build_allowed": free >= self.min_free_bytes,
            "run_quota_bytes": self.run_quota_bytes,
        }
        if run_dir is not None:
            info["run_dir_bytes"] = self.dir_bytes(run_dir)
        return info


class RotatingAuditLog:
    """Append-only bounded JSONL audit log with size-triggered rotation."""

    def __init__(self, path, max_bytes=262144, backup_count=3):
        if max_bytes < 1024 or not 1 <= backup_count <= 20:
            raise ValueError("Invalid rotation settings")
        self.path = Path(path)
        self.max_bytes = int(max_bytes)
        self.backup_count = int(backup_count)
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _rotate_locked(self):
        for idx in range(self.backup_count, 0, -1):
            src = self.path.with_name(f"{self.path.name}.{idx}") if idx > 1 else self.path
            dst = self.path.with_name(f"{self.path.name}.{idx + 1}")
            if idx == self.backup_count and dst.exists():
                dst.unlink()
            if src.exists():
                if idx == self.backup_count:
                    src.unlink()
                else:
                    src.replace(dst)

    def append(self, record):
        line = (json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        if len(line) > self.max_bytes:
            raise ResourceLimitError("Single log entry exceeds max_bytes")
        with self._lock:
            current = self.path.stat().st_size if self.path.exists() else 0
            if current + len(line) > self.max_bytes:
                self._rotate_locked()
            fd = os.open(self.path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "ab") as f:
                f.write(line)
        return len(line)

    def stats(self):
        files = []
        total = 0
        candidates = [self.path] + [
            self.path.with_name(f"{self.path.name}.{i}") for i in range(1, self.backup_count + 1)
        ]
        for p in candidates:
            if p.exists():
                sz = p.stat().st_size
                files.append({"name": p.name, "bytes": sz})
                total += sz
        return {"files": files, "total_bytes": total, "max_bytes": self.max_bytes, "backup_count": self.backup_count}


class BoundedTTLCache:
    """LRU cache bounded simultaneously by entry count, total byte size, and TTL.

    Closes the Genesis 0.0.1 gap where dedupe caches bounded count but not byte size.
    """

    def __init__(self, max_entries=512, max_bytes=262144, ttl_seconds=600.0, clock=time.monotonic):
        if max_entries < 1 or max_bytes < 64 or ttl_seconds <= 0:
            raise ValueError("Invalid cache bounds")
        self.max_entries = int(max_entries)
        self.max_bytes = int(max_bytes)
        self.ttl_seconds = float(ttl_seconds)
        self._clock = clock
        self._lock = threading.Lock()
        self._items = OrderedDict()  # key -> (value, byte_size, expires_at)
        self._total_bytes = 0
        self.hits = 0
        self.misses = 0
        self.evictions = 0

    @staticmethod
    def _estimate_bytes(key, value):
        raw_k = key.encode("utf-8") if isinstance(key, str) else repr(key).encode("utf-8")
        if isinstance(value, (bytes, bytearray)):
            raw_v = value
        elif isinstance(value, str):
            raw_v = value.encode("utf-8")
        else:
            raw_v = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
        return len(raw_k) + len(raw_v)

    def _purge_expired_locked(self, now):
        expired = [k for k, (_, _, exp) in self._items.items() if exp <= now]
        for k in expired:
            _, sz, _ = self._items.pop(k)
            self._total_bytes -= sz
            self.evictions += 1

    def put(self, key, value, ttl_seconds=None):
        sz = self._estimate_bytes(key, value)
        if sz > self.max_bytes:
            raise ResourceLimitError(f"Cache item ({sz} bytes) exceeds max_bytes ({self.max_bytes})")
        now = self._clock()
        ttl = self.ttl_seconds if ttl_seconds is None else float(ttl_seconds)
        if ttl <= 0:
            raise ValueError("ttl_seconds must be positive")
        with self._lock:
            self._purge_expired_locked(now)
            if key in self._items:
                _, old_sz, _ = self._items.pop(key)
                self._total_bytes -= old_sz
            while len(self._items) >= self.max_entries or self._total_bytes + sz > self.max_bytes:
                _, (_, old_sz, _) = self._items.popitem(last=False)
                self._total_bytes -= old_sz
                self.evictions += 1
            self._items[key] = (value, sz, now + ttl)
            self._total_bytes += sz

    def get(self, key, default=None):
        now = self._clock()
        with self._lock:
            self._purge_expired_locked(now)
            item = self._items.get(key)
            if item is None:
                self.misses += 1
                return default
            self._items.move_to_end(key)
            self.hits += 1
            return item[0]

    def clear(self):
        with self._lock:
            self._items.clear()
            self._total_bytes = 0

    def stats(self):
        now = self._clock()
        with self._lock:
            self._purge_expired_locked(now)
            return {
                "entries": len(self._items),
                "max_entries": self.max_entries,
                "total_bytes": self._total_bytes,
                "max_bytes": self.max_bytes,
                "hits": self.hits,
                "misses": self.misses,
                "evictions": self.evictions,
            }


class BudgetAndConcurrencyGuard:
    """Layered token budget, rate window, idempotent reservation and concurrency limiter."""

    def __init__(self, room_token_limit=200000, agent_token_limit=80000,
                 max_concurrent_agents=3, max_calls_per_minute=30, clock=time.monotonic):
        if room_token_limit < 1 or agent_token_limit < 1 or max_concurrent_agents < 1:
            raise ValueError("Invalid budget/concurrency limits")
        self.room_token_limit = int(room_token_limit)
        self.agent_token_limit = int(agent_token_limit)
        self.max_concurrent_agents = int(max_concurrent_agents)
        self.max_calls_per_minute = int(max_calls_per_minute)
        self._clock = clock
        self._lock = threading.Lock()
        self._room_tokens_used = 0
        self._room_tokens_reserved = 0
        self._agent_tokens = {}     # agent_id -> {"used": int, "reserved": int, "calls": int}
        self._reservations = {}     # request_key -> dict
        self._active = {}           # request_key -> agent_id
        self._call_times = deque()

    def reserve(self, agent_id, request_key, estimated_tokens):
        if not agent_id or not request_key:
            raise ValueError("agent_id and request_key required")
        est = int(estimated_tokens)
        if est < 1:
            raise ValueError("estimated_tokens must be >= 1")
        now = self._clock()
        with self._lock:
            existing = self._reservations.get(request_key)
            if existing is not None:
                if existing["agent_id"] != agent_id or existing["estimated_tokens"] != est:
                    raise ResourceLimitError("Idempotency key conflict on budget reservation")
                return dict(existing, replayed=True)
            while self._call_times and now - self._call_times[0] >= 60.0:
                self._call_times.popleft()
            if len(self._call_times) >= self.max_calls_per_minute:
                raise ResourceLimitError("Rate limit exceeded (calls per minute)")
            if len(self._active) >= self.max_concurrent_agents:
                raise ResourceLimitError(
                    f"Concurrency limit reached ({self.max_concurrent_agents} active agents)"
                )
            agent = self._agent_tokens.setdefault(agent_id, {"used": 0, "reserved": 0, "calls": 0})
            if self._room_tokens_used + self._room_tokens_reserved + est > self.room_token_limit:
                raise ResourceLimitError("Room token budget exceeded")
            if agent["used"] + agent["reserved"] + est > self.agent_token_limit:
                raise ResourceLimitError(f"Agent '{agent_id}' token budget exceeded")
            self._room_tokens_reserved += est
            agent["reserved"] += est
            agent["calls"] += 1
            self._call_times.append(now)
            rec = {
                "request_key": request_key,
                "agent_id": agent_id,
                "estimated_tokens": est,
                "actual_tokens": None,
                "status": "reserved",
                "reserved_at": now,
            }
            self._reservations[request_key] = rec
            self._active[request_key] = agent_id
            return dict(rec, replayed=False)

    def settle(self, request_key, actual_tokens, failed=False):
        actual = int(actual_tokens)
        if actual < 0:
            raise ValueError("actual_tokens must be >= 0")
        with self._lock:
            rec = self._reservations.get(request_key)
            if rec is None:
                raise KeyError("Unknown reservation")
            if rec["status"] != "reserved":
                return dict(rec)
            est = rec["estimated_tokens"]
            agent = self._agent_tokens[rec["agent_id"]]
            self._room_tokens_reserved -= est
            agent["reserved"] -= est
            # Failed calls still account for their actual consumed tokens (minimum 1 if >0).
            self._room_tokens_used += actual
            agent["used"] += actual
            rec["actual_tokens"] = actual
            rec["status"] = "failed" if failed else "settled"
            self._active.pop(request_key, None)
            return dict(rec)

    def snapshot(self):
        with self._lock:
            return {
                "room_token_limit": self.room_token_limit,
                "room_tokens_used": self._room_tokens_used,
                "room_tokens_reserved": self._room_tokens_reserved,
                "room_tokens_remaining": max(0, self.room_token_limit - self._room_tokens_used - self._room_tokens_reserved),
                "agent_token_limit": self.agent_token_limit,
                "max_concurrent_agents": self.max_concurrent_agents,
                "active_concurrent": len(self._active),
                "agents": {k: dict(v) for k, v in self._agent_tokens.items()},
                "monetary_cost": "unknown",
            }


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()
