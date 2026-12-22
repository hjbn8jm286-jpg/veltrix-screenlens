"""Multi-axis congress state — not a single mutual-exclusion enum."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class CongressLifecycle(str, Enum):
    CREATED = "created"
    ACTIVE = "active"
    WAITING = "waiting"
    DORMANT = "dormant"  # 休眠
    HIBERNATED = "hibernated"  # 冬眠
    FROZEN = "frozen"  # security freeze axis also tracked separately
    ARCHIVED = "archived"
    TERMINATED = "terminated"


class ActivityState(str, Enum):
    """Realtime media / interaction activity (orthogonal to congress lifecycle)."""

    NONE = "none"
    LIVE = "live"
    PAUSED = "paused"
    CLOSED = "closed"


class FreezeState(str, Enum):
    THAWED = "thawed"
    FROZEN = "frozen"


class TaskState(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    BLOCKED = "blocked"
    CHECKPOINTED = "checkpointed"


class TopicState(str, Enum):
    OPEN = "open"
    FROZEN = "frozen"
    RESOLVED = "resolved"
    ARCHIVED = "archived"


@dataclass
class Topic:
    topic_id: str
    title: str
    state: TopicState = TopicState.OPEN
    resolution: str | None = None


@dataclass
class TaskRecord:
    task_id: str
    title: str
    state: TaskState = TaskState.PENDING
    deterministic: bool = True
    result: str | None = None
    evidence_ref: str | None = None
    settled: bool = False


@dataclass
class CongressAxes:
    """Four independent axes of congress control."""

    lifecycle: CongressLifecycle = CongressLifecycle.CREATED
    activity: ActivityState = ActivityState.NONE
    freeze: FreezeState = FreezeState.THAWED
    charter_version: int = 1
    topics: dict[str, Topic] = field(default_factory=dict)
    tasks: dict[str, TaskRecord] = field(default_factory=dict)
    meta: dict[str, Any] = field(default_factory=dict)

    def allow_new_work(self) -> tuple[bool, str]:
        if self.freeze == FreezeState.FROZEN:
            return False, "frozen"
        if self.lifecycle in {
            CongressLifecycle.TERMINATED,
            CongressLifecycle.ARCHIVED,
            CongressLifecycle.HIBERNATED,
        }:
            return False, f"lifecycle={self.lifecycle.value}"
        return True, "ok"
