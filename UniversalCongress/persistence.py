"""Congress persistence with Prisma compatibility adapter (not formal Prisma)."""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any


class PrismaCompatAdapter:
    """Explicitly marked compatibility adapter — NOT formal Prisma integration.

    Stores JSON documents under a congress store root. When a real Prisma
    container API is available and verified, callers should replace this
    adapter; do not claim Prisma delivery based on this class.
    """

    MARKER = "PRISMA_COMPAT_ADAPTER_NOT_FORMAL_INTEGRATION"

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / ".adapter").write_text(self.MARKER + "\n", encoding="utf-8")

    def put(self, key: str, payload: dict[str, Any]) -> dict[str, Any]:
        path = self.root / f"{key}.json"
        raw = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True, default=str)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(raw, encoding="utf-8")
        os.replace(tmp, path)
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        return {
            "ok": True,
            "key": key,
            "path": str(path),
            "sha256": digest,
            "adapter": self.MARKER,
            "prisma_formal": False,
        }

    def get(self, key: str) -> dict[str, Any] | None:
        path = self.root / f"{key}.json"
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))


class CongressStore:
    """Persist congress identity, charter, members, topics, tasks, evidence refs."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.adapter = PrismaCompatAdapter(self.root / "prisma_compat")
        self._lock = threading.RLock()
        self.audit_path = self.root / "audit.jsonl"

    def save_snapshot(self, congress_id: str, snapshot: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            snapshot = dict(snapshot)
            snapshot["saved_at"] = time.time()
            snapshot["production_clearance"] = False
            snapshot["live_market"] = 0
            result = self.adapter.put(congress_id, snapshot)
            self._audit("save_snapshot", congress_id, {"sha256": result["sha256"]})
            return result

    def load_snapshot(self, congress_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self.adapter.get(congress_id)

    def _audit(self, kind: str, congress_id: str, detail: dict[str, Any]) -> None:
        entry = {
            "ts": time.time(),
            "kind": kind,
            "congress_id": congress_id,
            "detail": detail,
        }
        with self.audit_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
