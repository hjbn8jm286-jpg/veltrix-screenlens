"""VHub task authority consumer — host journal + optional Hub MCP task refs.

Does NOT invent a second authoritative task system.
task_authority=vhub · ledger_authority remains localbudget when resources involved.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any, Optional


class VHubTaskClient:
    PHASES = (
        "created",
        "assigned",
        "accepted",
        "rejected",
        "executing",
        "paused",
        "cancelled",
        "submitted",
        "accepted_result",
        "archived",
    )

    def __init__(self, journal_path: Path):
        self.journal_path = Path(journal_path)
        self.journal_path.parent.mkdir(parents=True, exist_ok=True)
        self.tasks: dict[str, dict[str, Any]] = {}

    def _append(self, event: str, task: dict[str, Any]) -> None:
        row = {"ts": time.time(), "event": event, "task_authority": "vhub", **task}
        with self.journal_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    def create(
        self,
        *,
        title: str,
        decision_id: str,
        contract_id: str,
        assignee: str,
        congress_id: str,
        hub_mcp_task_id: Optional[str] = None,
    ) -> dict[str, Any]:
        task_id = f"vhub-{hashlib.sha256(f'{decision_id}:{contract_id}:{time.time()}'.encode()).hexdigest()[:12]}"
        task = {
            "task_id": task_id,
            "phase": "created",
            "title": title,
            "decision_id": decision_id,
            "contract_id": contract_id,
            "assignee": assignee,
            "congress_id": congress_id,
            "hub_mcp_task_id": hub_mcp_task_id,
            "task_authority": "vhub",
        }
        self.tasks[task_id] = task
        self._append("create", task)
        return dict(task)

    def transition(self, task_id: str, phase: str, **extra: Any) -> dict[str, Any]:
        if phase not in self.PHASES:
            raise ValueError(f"unknown phase {phase}")
        task = self.tasks[task_id]
        # reject illegal jumps from archived/cancelled
        if task["phase"] in {"archived", "cancelled"} and phase not in {"archived"}:
            raise PermissionError(f"cannot transition from {task['phase']} to {phase}")
        task["phase"] = phase
        task.update(extra)
        self._append(phase, task)
        return dict(task)

    def status(self, task_id: str) -> dict[str, Any]:
        return dict(self.tasks[task_id])
