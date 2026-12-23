"""Constitutio Congressus — minimal charter specification."""
from __future__ import annotations

import hashlib
import json
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Literal


GovernanceTemplate = Literal["single_admin", "co_governance"]


@dataclass
class Constitutio:
    congress_id: str
    mission: str
    template: GovernanceTemplate
    version: int = 1
    administrators: list[str] = field(default_factory=list)
    members: list[str] = field(default_factory=list)
    roles: dict[str, list[str]] = field(default_factory=dict)
    decision_rule: str = "admin_majority"
    autonomy_scope: list[str] = field(default_factory=lambda: ["topics", "tasks", "sessions"])
    resource_limits: dict[str, int] = field(default_factory=lambda: {"budget_units": 0, "max_members": 32})
    disclosure_rules: dict[str, str] = field(
        default_factory=lambda: {"default": "members_only", "aurum_vita": "never"}
    )
    amend_procedure: str = "admin_supermajority"
    dormancy_rules: dict[str, Any] = field(
        default_factory=lambda: {
            "idle_to_dormant_s": 3600,
            "wake_requires": ["valid_auth", "current_generation"],
        }
    )
    freeze_rules: dict[str, Any] = field(
        default_factory=lambda: {
            "freeze_requires": ["admin"],
            "thaw_requires": ["admin", "governance_vote"],
            "while_frozen": [
                "no_new_tasks",
                "no_new_spend",
                "no_privilege_expansion",
                "no_unapproved_amend",
                "no_ordinary_auto_wake",
            ],
            "retained": [
                "emergency_revoke",
                "security_halt",
                "protective_audit",
                "lawful_export",
                "controlled_obligation_handling",
            ],
        }
    )
    exit_archive_rules: dict[str, Any] = field(
        default_factory=lambda: {
            "member_exit_preserves_history": True,
            "session_close_preserves_congress": True,
            "archive_requires": ["admin"],
        }
    )
    # Extension hooks only — not implemented governance modes
    extension_hooks: dict[str, bool] = field(
        default_factory=lambda: {
            "delegated_governance": False,
            "inherited_governance": False,
            "constrained_autonomy": False,
        }
    )
    created_at: float = field(default_factory=time.time)
    # Charter must not self-expand external authority
    external_authority_expansion_forbidden: bool = True

    def fingerprint(self) -> str:
        payload = json.dumps(asdict(self), sort_keys=True, ensure_ascii=False, default=str)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def can_amend(self, actor: str, approved: bool) -> bool:
        if actor not in self.administrators:
            return False
        if self.template == "single_admin":
            return actor in self.administrators
        return approved

    def can_act(self, actor: str, action: str) -> bool:
        if actor in self.administrators:
            return True
        perms = self.roles.get(actor, [])
        if action in perms:
            return True
        if action == "participate" and actor in self.members:
            return True
        return False


def new_charter(
    congress_id: str,
    mission: str,
    template: GovernanceTemplate,
    admin_entity: str,
    co_admin: str | None = None,
) -> Constitutio:
    admins = [admin_entity]
    if template == "co_governance":
        if not co_admin:
            raise ValueError("co_governance requires co_admin")
        admins.append(co_admin)
    members = list(admins)
    roles = {admin_entity: ["admin", "participate", "task", "amend"]}
    if co_admin:
        roles[co_admin] = ["admin", "participate", "task", "amend"]
    return Constitutio(
        congress_id=congress_id,
        mission=mission,
        template=template,
        administrators=admins,
        members=members,
        roles=roles,
        decision_rule="single_admin" if template == "single_admin" else "co_admin_consensus",
    )
