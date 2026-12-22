"""Logical identity types for perpetual congress (Phase 1)."""
from __future__ import annotations

import secrets
import time
from dataclasses import dataclass, field
from typing import Optional


def _new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(16)}"


@dataclass(frozen=True)
class CongressId:
    value: str = field(default_factory=lambda: _new_id("cng"))


@dataclass(frozen=True)
class SessionId:
    value: str = field(default_factory=lambda: _new_id("ses"))


@dataclass(frozen=True)
class EntityId:
    value: str = field(default_factory=lambda: _new_id("ent"))


@dataclass(frozen=True)
class TopicId:
    value: str = field(default_factory=lambda: _new_id("tpc"))


@dataclass(frozen=True)
class DomainId:
    value: str = field(default_factory=lambda: _new_id("dom"))


@dataclass(frozen=True)
class TaskId:
    value: str = field(default_factory=lambda: _new_id("tsk"))


@dataclass(frozen=True)
class RuntimeId:
    value: str = field(default_factory=lambda: _new_id("rtn"))


@dataclass
class Authorization:
    """Current effective authorization generation — not a password."""

    auth_id: str = field(default_factory=lambda: _new_id("auth"))
    entity_id: str = ""
    congress_id: str = ""
    generation: int = 1
    scopes: tuple[str, ...] = ("participate",)
    expires_at: Optional[float] = None
    revoked: bool = False
    issued_at: float = field(default_factory=time.time)

    def valid(self, now: Optional[float] = None, need: Optional[str] = None) -> bool:
        now = time.time() if now is None else now
        if self.revoked:
            return False
        if self.expires_at is not None and now >= self.expires_at:
            return False
        if need and need not in self.scopes and "admin" not in self.scopes:
            return False
        return True
