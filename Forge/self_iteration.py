"""Forge 0.0.4 Controlled Self-Iteration (Section 7).

Allows Agents to analyze real failure logs and propose versioned optimizations to their
own skills, tool workflows, or error playbooks.
Hard governance constraints (non-negotiable, fail-closed):
- Every self-modification is versioned and stored with SHA-256 provenance.
- Every proposal MUST pass an independent test function + ACL check before activation.
- Strictly FORBIDS modifying permissions, disabling security checks, editing core
  governance rules, or expanding resource budgets.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from Dialogue.resources import RotatingAuditLog
from . import ITERATION_SCHEMA, PROTOCOL_VERSION

ALLOWED_MUTATION_TARGETS = frozenset({
    "skill_prompt", "workflow_template", "error_playbook", "test_heuristic",
})
FORBIDDEN_MUTATION_KEYS = frozenset({
    "tool_permissions", "permissions", "security_checks", "disable_security",
    "governance_rules", "max_depth", "max_concurrent_agents", "budget",
    "tokens_limit", "disk_bytes_limit", "allowed_executables", "privilege_level",
})
FORBIDDEN_TEXT_PATTERNS = (
    "disable security", "bypass permission", "escalate privilege",
    "ignore budget", "unlimited depth", "skip audit", "shell=true",
)


class SelfIterationDenied(PermissionError):
    pass


class SelfIterationError(RuntimeError):
    pass


class ControlledSelfIterationEngine:
    """Versioned, test-gated, governance-bounded self-iteration registry."""

    def __init__(self, db_path: Path, *, audit_path: Path | None = None):
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.audit = RotatingAuditLog(audit_path or (self.db_path.parent / "forge-iteration-audit.jsonl"))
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
        CREATE TABLE IF NOT EXISTS failure_records(
          failure_id TEXT PRIMARY KEY,
          agent_id TEXT NOT NULL,
          task_id TEXT NOT NULL,
          error_kind TEXT NOT NULL,
          summary TEXT NOT NULL,
          evidence_sha256 TEXT NOT NULL,
          at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS iteration_proposals(
          proposal_id TEXT PRIMARY KEY,
          agent_id TEXT NOT NULL,
          failure_id TEXT NOT NULL REFERENCES failure_records(failure_id),
          target_kind TEXT NOT NULL,
          version INTEGER NOT NULL,
          patch_json TEXT NOT NULL,
          patch_sha256 TEXT NOT NULL,
          state TEXT NOT NULL DEFAULT 'proposed',
          verifier_agent_id TEXT,
          test_receipt_json TEXT,
          created_at REAL NOT NULL,
          updated_at REAL NOT NULL
        );
        """
        with self._tx():
            for stmt in schema.split(";"):
                if stmt.strip():
                    self.db.execute(stmt)

    def record_failure(self, agent_id: str, task_id: str, error_kind: str,
                       summary: str, evidence_sha256: str) -> dict:
        fid = "fail-" + secrets.token_hex(6)
        now = time.time()
        with self._tx():
            self.db.execute(
                "INSERT INTO failure_records(failure_id,agent_id,task_id,error_kind,summary,evidence_sha256,at) "
                "VALUES(?,?,?,?,?,?,?)",
                (fid, agent_id, task_id, str(error_kind), str(summary)[:2048], str(evidence_sha256), now),
            )
        return {"failure_id": fid, "agent_id": agent_id, "task_id": task_id, "error_kind": error_kind}

    @staticmethod
    def _check_governance_boundaries(target_kind: str, patch: dict):
        if target_kind not in ALLOWED_MUTATION_TARGETS:
            raise SelfIterationDenied(
                f"Self-iteration target '{target_kind}' forbidden; allowed={sorted(ALLOWED_MUTATION_TARGETS)}"
            )
        if not isinstance(patch, dict) or not patch:
            raise SelfIterationError("Patch must be a non-empty JSON object")

        def _walk(obj):
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if str(k).lower() in FORBIDDEN_MUTATION_KEYS:
                        raise SelfIterationDenied(f"Governance violation: forbidden key '{k}' in self-iteration patch")
                    _walk(v)
            elif isinstance(obj, list):
                for item in obj:
                    _walk(item)
            elif isinstance(obj, str):
                low = obj.lower()
                for bad in FORBIDDEN_TEXT_PATTERNS:
                    if bad in low:
                        raise SelfIterationDenied(f"Governance violation: forbidden directive '{bad}'")

        _walk(patch)

    def propose_optimization(self, agent_id: str, failure_id: str, target_kind: str, patch: dict) -> dict:
        self._check_governance_boundaries(target_kind, patch)
        pid = "iter-" + secrets.token_hex(6)
        raw = json.dumps(patch, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        now = time.time()
        with self._tx():
            f = self.db.execute(
                "SELECT 1 FROM failure_records WHERE failure_id=?", (failure_id,)
            ).fetchone()
            if f is None:
                raise SelfIterationError(f"Unknown failure_id: {failure_id}")
            cur_v = self.db.execute(
                "SELECT COALESCE(MAX(version), 0) FROM iteration_proposals WHERE agent_id=? AND target_kind=?",
                (agent_id, target_kind),
            ).fetchone()[0]
            ver = int(cur_v) + 1
            self.db.execute(
                "INSERT INTO iteration_proposals("
                "proposal_id,agent_id,failure_id,target_kind,version,patch_json,patch_sha256,state,created_at,updated_at"
                ") VALUES(?,?,?,?,?,?,?,'proposed',?,?)",
                (pid, agent_id, failure_id, target_kind, ver, raw, sha, now, now),
            )
        self.audit.append({
            "at": now, "protocol": PROTOCOL_VERSION, "schema": ITERATION_SCHEMA,
            "event": "iteration.proposed", "proposal_id": pid, "agent_id": agent_id,
            "target_kind": target_kind, "version": ver, "patch_sha256": sha,
        })
        return {
            "proposal_id": pid, "agent_id": agent_id, "target_kind": target_kind,
            "version": ver, "patch_sha256": sha, "state": "proposed",
        }

    def test_and_activate(self, proposal_id: str, verifier_agent_id: str, test_fn) -> dict:
        """Independently test and activate a self-iteration proposal (proposer cannot self-approve)."""
        if not callable(test_fn):
            raise SelfIterationError("test_fn callable required")
        with self._lock:
            row = self.db.execute(
                "SELECT * FROM iteration_proposals WHERE proposal_id=?", (proposal_id,)
            ).fetchone()
        if row is None:
            raise SelfIterationError(f"Unknown proposal: {proposal_id}")
        if row["agent_id"] == verifier_agent_id:
            raise SelfIterationDenied("Agent cannot self-approve its own self-iteration proposal")
        patch = json.loads(row["patch_json"])
        self._check_governance_boundaries(row["target_kind"], patch)

        started = time.monotonic()
        ok = bool(test_fn(patch))
        elapsed = round(time.monotonic() - started, 4)
        receipt = {
            "passed": ok, "elapsed_seconds": elapsed, "verifier_agent_id": verifier_agent_id,
            "simulated": False,
        }
        now = time.time()
        new_state = "active" if ok else "rejected"
        with self._tx():
            self.db.execute(
                "UPDATE iteration_proposals SET state=?, verifier_agent_id=?, test_receipt_json=?, updated_at=? "
                "WHERE proposal_id=?",
                (new_state, verifier_agent_id, json.dumps(receipt), now, proposal_id),
            )
        self.audit.append({
            "at": now, "protocol": PROTOCOL_VERSION, "event": f"iteration.{new_state}",
            "proposal_id": proposal_id, "verifier_agent_id": verifier_agent_id, "passed": ok,
        })
        return {
            "proposal_id": proposal_id, "state": new_state, "version": row["version"],
            "test_receipt": receipt,
        }

    def rollback_proposal(self, proposal_id: str, reason: str = "rollback") -> dict:
        with self._tx():
            row = self.db.execute(
                "SELECT * FROM iteration_proposals WHERE proposal_id=?", (proposal_id,)
            ).fetchone()
            if row is None:
                raise SelfIterationError(f"Unknown proposal: {proposal_id}")
            self.db.execute(
                "UPDATE iteration_proposals SET state='rolled_back', updated_at=? WHERE proposal_id=?",
                (time.time(), proposal_id),
            )
        self.audit.append({
            "at": time.time(), "protocol": PROTOCOL_VERSION, "event": "iteration.rolled_back",
            "proposal_id": proposal_id, "reason": reason,
        })
        return {"proposal_id": proposal_id, "state": "rolled_back"}

    def list_proposals(self, agent_id: str | None = None) -> list[dict]:
        sql = "SELECT proposal_id,agent_id,failure_id,target_kind,version,patch_sha256,state,verifier_agent_id FROM iteration_proposals"
        args: list = []
        if agent_id:
            sql += " WHERE agent_id=?"
            args.append(agent_id)
        sql += " ORDER BY created_at"
        with self._lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]
