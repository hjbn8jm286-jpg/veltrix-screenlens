"""Chapters 9, 10 & 18 — V-Federation RSFA Meeting Domains, Recursive Task Sub-Domains & AURUM Hard Isolation.

Directly wraps `veltrix_genesis.GenesisEngine` (RSFA) so V-Lens NEVER creates an incompatible
parallel domain organization system.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from . import ensure_federation_paths

ensure_federation_paths()
from veltrix_genesis.auth import Principal  # noqa: E402
from veltrix_genesis.engine import GenesisEngine  # noqa: E402
from veltrix_genesis.errors import Forbidden  # noqa: E402
from veltrix_genesis.store import Store  # noqa: E402

VISIBILITY_MODES = frozenset({"public", "restricted", "private"})
TASK_SUBDOMAIN_KINDS = frozenset({
    "architecture",
    "development",
    "testing",
    "security_audit",
    "plugin_dev",
    "research",
})
AURUM_FORBIDDEN_KEYWORDS = ("aurum", "aurum-iv", "aurum_iv", "private_correspondence")
MAX_TASK_RECURSION_DEPTH = 3


class DomainIsolationError(PermissionError):
    """Raised when a domain visibility, privacy, recursion, budget, or AURUM boundary is violated."""


class CongressusDomainManager:
    """RSFA-backed Federated Meeting Domain & Recursive Task Sub-Domain Manager."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.rsfa_store = Store(str(self.db_path.parent / (self.db_path.stem + "_rsfa.db")))
        self.engine = GenesisEngine(self.rsfa_store, rate_limit_per_min=600)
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
                CREATE TABLE IF NOT EXISTS congress_domains (
                    domain_id TEXT PRIMARY KEY,
                    parent_domain_id TEXT,
                    kind TEXT NOT NULL,
                    meeting_id TEXT NOT NULL DEFAULT '',
                    creator_id TEXT NOT NULL,
                    visibility TEXT NOT NULL,
                    lifecycle TEXT NOT NULL,
                    temporary INTEGER NOT NULL DEFAULT 0,
                    budget_limit INTEGER NOT NULL DEFAULT 0,
                    budget_allocated_children INTEGER NOT NULL DEFAULT 0,
                    recursion_depth INTEGER NOT NULL DEFAULT 0,
                    governance_json TEXT NOT NULL,
                    members_json TEXT NOT NULL,
                    passports_json TEXT NOT NULL,
                    data_permissions_json TEXT NOT NULL,
                    plugin_permissions_json TEXT NOT NULL,
                    bridge_policy_json TEXT NOT NULL,
                    treaty_id TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS domain_records (
                    record_id TEXT PRIMARY KEY,
                    domain_id TEXT NOT NULL,
                    author_id TEXT NOT NULL,
                    classification TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                """
            )

    @staticmethod
    def _assert_not_aurum(identifier: str, context: str = "") -> None:
        low = f"{identifier} {context}".lower()
        if any(tok in low for tok in AURUM_FORBIDDEN_KEYWORDS):
            raise DomainIsolationError(
                f"AURUM IV hard isolation: Congressus/V-Lens domains forbid market bots or shared federation access ({identifier})"
            )

    def create_public_federation_domain(
        self,
        *,
        operator_id: str,
        display_name: str,
        domain_label: str,
        budget_limit: int = 5000,
        governance_rules: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Create a long-lived public RSFA root federation domain."""
        self._assert_not_aurum(domain_label, display_name)
        principal = Principal(principal_id=operator_id, roles=frozenset({"federation.operator"}))
        rsfa_dom = self.engine.create_root(
            principal,
            display_name=display_name,
            domain_label=domain_label,
            sovereignty_level="sovereign",
            charter={
                "allow_create_children": True,
                "max_depth": 6,
                "max_children": 64,
                "resource_quota": {"max_domains_total": 128},
            },
        )
        return self._register_meta(
            rsfa_dom=rsfa_dom,
            parent_domain_id=None,
            kind="public_federation",
            meeting_id="",
            creator_id=operator_id,
            visibility="public",
            temporary=False,
            budget_limit=budget_limit,
            recursion_depth=0,
            governance_rules=governance_rules or {"quorum": "owner_or_chair", "allow_private_children": True},
            members=[operator_id],
        )

    def create_private_subdomain(
        self,
        *,
        parent_domain_id: str,
        creator_id: str,
        display_name: str,
        domain_label: str,
        allowed_members: list[str],
        budget_limit: int,
        treaty_id: str = "",
    ) -> dict[str, Any]:
        """Create a private research/work sub-domain under a public parent.

        HARD PRIVACY INVARIANT (Chapter 9): Parent domain owners/members CANNOT read
        private sub-domain content unless explicitly listed in `allowed_members`.
        """
        self._assert_not_aurum(domain_label, display_name)
        parent = self.get_domain(parent_domain_id)
        self._reserve_parent_budget(parent_domain_id, budget_limit)
        # Ensure creator has RSFA permission in parent (owner or delegated domain.create)
        principal = Principal(principal_id=parent["creator_id"], roles=frozenset({"federation.operator"}))
        if creator_id != parent["creator_id"]:
            self.engine.delegate(
                principal,
                parent_domain_id,
                grantee_id=creator_id,
                permissions=["domain.create", "domain.read"],
            )
            creator_principal = Principal(principal_id=creator_id, roles=frozenset())
        else:
            creator_principal = principal

        rsfa_dom = self.engine.create_domain(
            creator_principal,
            parent_domain_id=parent_domain_id,
            display_name=display_name,
            domain_label=domain_label,
            sovereignty_level="sovereign",
            domain_type="research",
            charter={
                "allow_create_children": True,
                "max_depth": 5,
                "max_children": 32,
                "privacy_isolation": "strict_private_child",
            },
        )
        members = sorted(set(allowed_members))
        if not members:
            raise ValueError("Private sub-domain must specify explicit allowed_members")
        return self._register_meta(
            rsfa_dom=rsfa_dom,
            parent_domain_id=parent_domain_id,
            kind="private_subdomain",
            meeting_id="",
            creator_id=creator_id,
            visibility="private",
            temporary=False,
            budget_limit=budget_limit,
            recursion_depth=parent["recursion_depth"] + 1,
            governance_rules={"parent_can_read": False, "strict_member_acl": True},
            members=members,
            treaty_id=treaty_id,
        )

    def create_meeting_domain(
        self,
        *,
        parent_domain_id: str,
        meeting_id: str,
        creator_id: str,
        display_name: str,
        visibility: str = "restricted",
        temporary: bool = True,
        budget_limit: int = 1000,
        members: list[str] | None = None,
        plugin_permissions: dict[str, list[str]] | None = None,
        bridge_policy: dict[str, Any] | None = None,
        treaty_id: str = "",
    ) -> dict[str, Any]:
        """Create a real RSFA-backed temporary or persistent V-Lens Meeting Domain (Chapter 9)."""
        if visibility not in VISIBILITY_MODES:
            raise ValueError(f"Unsupported visibility: {visibility}")
        self._assert_not_aurum(meeting_id, display_name)
        parent = self.get_domain(parent_domain_id)
        self._reserve_parent_budget(parent_domain_id, budget_limit)

        parent_owner = Principal(principal_id=parent["creator_id"], roles=frozenset({"federation.operator"}))
        if creator_id != parent["creator_id"]:
            self.engine.delegate(
                parent_owner,
                parent_domain_id,
                grantee_id=creator_id,
                permissions=["domain.create", "domain.read", "domain.archive"],
            )
        creator_p = Principal(principal_id=creator_id, roles=frozenset({"federation.operator"} if creator_id == parent["creator_id"] else set()))
        label = f"mtg-{meeting_id[-8:].lower()}"
        rsfa_dom = self.engine.create_domain(
            creator_p,
            parent_domain_id=parent_domain_id,
            display_name=display_name,
            domain_label=label,
            sovereignty_level="autonomous",
            domain_type="project",
            charter={
                "allow_create_children": True,
                "max_depth": 5,
                "max_children": 16,
            },
        )
        mems = sorted(set((members or []) + [creator_id]))
        return self._register_meta(
            rsfa_dom=rsfa_dom,
            parent_domain_id=parent_domain_id,
            kind="meeting_domain",
            meeting_id=meeting_id,
            creator_id=creator_id,
            visibility=visibility,
            temporary=temporary,
            budget_limit=budget_limit,
            recursion_depth=parent["recursion_depth"] + 1,
            governance_rules={
                "meeting_chair": creator_id,
                "require_resolution_for_subdomains": True,
                "temporary": temporary,
            },
            members=mems,
            plugin_permissions=plugin_permissions or {},
            bridge_policy=bridge_policy or {"default_gate": "closed", "require_domain_approval": True},
            treaty_id=treaty_id,
        )

    def create_task_subdomain(
        self,
        *,
        parent_domain_id: str,
        task_kind: str,
        display_name: str,
        creator_id: str,
        creator_capabilities: set[str] | list[str],
        budget_limit: int,
        members: list[str],
        tool_scope: list[str],
        visibility: str = "private",
        bridge_policy: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Chapter 10 — Create a real Recursive Task Sub-Domain gated by `domain.create`, budget & depth caps."""
        if task_kind not in TASK_SUBDOMAIN_KINDS:
            raise ValueError(f"Unsupported task_kind '{task_kind}'; allowed={sorted(TASK_SUBDOMAIN_KINDS)}")
        self._assert_not_aurum(display_name, task_kind)
        caps = set(creator_capabilities or [])
        if "domain.create" not in caps:
            raise DomainIsolationError(
                f"Actor '{creator_id}' lacks required 'domain.create' capability to spawn task sub-domain"
            )
        parent = self.get_domain(parent_domain_id)
        if parent["lifecycle"] != "active":
            raise DomainIsolationError(f"Parent domain {parent_domain_id} is {parent['lifecycle']}, not active")
        next_depth = parent["recursion_depth"] + 1
        if next_depth > MAX_TASK_RECURSION_DEPTH:
            raise DomainIsolationError(
                f"Task sub-domain recursion depth {next_depth} exceeds hard limit {MAX_TASK_RECURSION_DEPTH}"
            )
        # Enforce strict budget ceiling <= parent remaining budget (never exceed parent!)
        self._reserve_parent_budget(parent_domain_id, budget_limit)

        # Grant RSFA delegation to creator inside parent so GenesisEngine enforces real RSFA audit
        parent_owner = Principal(principal_id=parent["creator_id"], roles=frozenset({"federation.operator"}))
        if creator_id != parent["creator_id"]:
            self.engine.delegate(
                parent_owner,
                parent_domain_id,
                grantee_id=creator_id,
                permissions=["domain.create", "domain.read"],
            )
        creator_p = Principal(principal_id=creator_id, roles=frozenset({"federation.operator"} if creator_id == parent["creator_id"] else set()))
        label = f"task-{task_kind.replace('_', '-')}-{secrets.token_hex(3)}"
        rsfa_dom = self.engine.create_domain(
            creator_p,
            parent_domain_id=parent_domain_id,
            display_name=display_name,
            domain_label=label,
            sovereignty_level="managed",
            domain_type="project",
            charter={
                "allow_create_children": next_depth < MAX_TASK_RECURSION_DEPTH,
                "max_depth": MAX_TASK_RECURSION_DEPTH + 2,
                "max_children": 8,
            },
        )
        return self._register_meta(
            rsfa_dom=rsfa_dom,
            parent_domain_id=parent_domain_id,
            kind=f"task_subdomain:{task_kind}",
            meeting_id=parent["meeting_id"],
            creator_id=creator_id,
            visibility=visibility,
            temporary=True,
            budget_limit=budget_limit,
            recursion_depth=next_depth,
            governance_rules={"parent_can_read": visibility != "private", "task_kind": task_kind},
            members=sorted(set(members + [creator_id])),
            plugin_permissions={"allowed_tools": sorted(set(tool_scope))},
            bridge_policy=bridge_policy or {"default_gate": "restricted_exec"},
            treaty_id=parent["treaty_id"],
        )

    def _reserve_parent_budget(self, parent_domain_id: str, amount: int) -> None:
        if int(amount) <= 0:
            raise ValueError("Sub-domain budget must be > 0")
        with self.lock, self.db:
            row = self.db.execute(
                "SELECT budget_limit, budget_allocated_children FROM congress_domains WHERE domain_id=?",
                (parent_domain_id,),
            ).fetchone()
            if not row:
                raise KeyError(f"Unknown parent domain: {parent_domain_id}")
            remaining = int(row["budget_limit"]) - int(row["budget_allocated_children"])
            if int(amount) > remaining:
                raise DomainIsolationError(
                    f"Sub-domain budget {amount} exceeds parent remaining budget {remaining} (parent limit={row['budget_limit']})"
                )
            self.db.execute(
                "UPDATE congress_domains SET budget_allocated_children = budget_allocated_children + ?, updated_at=? WHERE domain_id=?",
                (int(amount), time.time(), parent_domain_id),
            )

    def _register_meta(
        self,
        *,
        rsfa_dom: dict[str, Any],
        parent_domain_id: str | None,
        kind: str,
        meeting_id: str,
        creator_id: str,
        visibility: str,
        temporary: bool,
        budget_limit: int,
        recursion_depth: int,
        governance_rules: dict[str, Any],
        members: list[str],
        plugin_permissions: dict[str, Any] | None = None,
        bridge_policy: dict[str, Any] | None = None,
        treaty_id: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        did = rsfa_dom["domain_id"]
        with self.lock, self.db:
            self.db.execute(
                """
                INSERT INTO congress_domains
                (domain_id, parent_domain_id, kind, meeting_id, creator_id, visibility, lifecycle,
                 temporary, budget_limit, budget_allocated_children, recursion_depth,
                 governance_json, members_json, passports_json, data_permissions_json,
                 plugin_permissions_json, bridge_policy_json, treaty_id, created_at, updated_at)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    did,
                    parent_domain_id,
                    kind,
                    meeting_id,
                    creator_id,
                    visibility,
                    rsfa_dom["lifecycle_status"],
                    1 if temporary else 0,
                    int(budget_limit),
                    0,
                    int(recursion_depth),
                    json.dumps(governance_rules, ensure_ascii=False),
                    json.dumps(sorted(set(members)), ensure_ascii=False),
                    json.dumps([]),
                    json.dumps({"visibility": visibility, "strict_private_child": visibility == "private"}),
                    json.dumps(plugin_permissions or {}, ensure_ascii=False),
                    json.dumps(bridge_policy or {}, ensure_ascii=False),
                    treaty_id,
                    now,
                    now,
                ),
            )
        out = self.get_domain(did)
        out["rsfa_full_domain_name"] = rsfa_dom["full_domain_name"]
        out["rsfa_sovereignty_level"] = rsfa_dom["sovereignty_level"]
        return out

    def bind_passport(self, domain_id: str, passport_id: str, agent_id: str) -> dict[str, Any]:
        dom = self.get_domain(domain_id)
        if dom["lifecycle"] != "active":
            raise DomainIsolationError(f"Cannot bind passport to non-active domain {domain_id}")
        self._assert_not_aurum(agent_id, domain_id)
        passports = list(dom["passports"])
        if passport_id not in passports:
            passports.append(passport_id)
        members = sorted(set(dom["members"] + [agent_id]))
        with self.lock, self.db:
            self.db.execute(
                "UPDATE congress_domains SET passports_json=?, members_json=?, updated_at=? WHERE domain_id=?",
                (json.dumps(passports), json.dumps(members), time.time(), domain_id),
            )
        return self.get_domain(domain_id)

    def write_domain_record(self, domain_id: str, author_id: str, payload: dict[str, Any], *, classification: str = "internal") -> dict[str, Any]:
        dom = self.get_domain(domain_id)
        if dom["lifecycle"] != "active":
            raise DomainIsolationError(f"Domain {domain_id} is {dom['lifecycle']} (read-only/archived)")
        if author_id not in dom["members"]:
            raise DomainIsolationError(f"Actor '{author_id}' is not an authorized member of domain {domain_id}")
        rid = f"drec-{secrets.token_hex(6)}"
        raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
        sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        with self.lock, self.db:
            self.db.execute(
                """
                INSERT INTO domain_records (record_id, domain_id, author_id, classification, payload_json, sha256, created_at)
                VALUES (?,?,?,?,?,?,?)
                """,
                (rid, domain_id, author_id, classification, raw, sha, time.time()),
            )
        return {"record_id": rid, "domain_id": domain_id, "author_id": author_id, "sha256": sha}

    def read_domain_records(self, domain_id: str, reader_id: str) -> list[dict[str, Any]]:
        """Enforce Chapter 9 hard privacy: parent domain principals CANNOT read private sub-domain records."""
        dom = self.get_domain(domain_id)
        if dom["visibility"] == "private":
            if reader_id not in dom["members"]:
                raise DomainIsolationError(
                    f"Private domain isolation denied: '{reader_id}' (including parent domain admins) cannot read private domain {domain_id}"
                )
        elif dom["visibility"] == "restricted":
            if reader_id not in dom["members"]:
                raise DomainIsolationError(f"Restricted domain access denied for '{reader_id}' on {domain_id}")
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM domain_records WHERE domain_id=? ORDER BY created_at ASC", (domain_id,)
            ).fetchall()
        return [
            {
                "record_id": r["record_id"],
                "domain_id": r["domain_id"],
                "author_id": r["author_id"],
                "classification": r["classification"],
                "payload": json.loads(r["payload_json"]),
                "sha256": r["sha256"],
            }
            for r in rows
        ]

    def archive_domain(self, domain_id: str, actor_id: str) -> dict[str, Any]:
        """Archive a temporary meeting domain or task sub-domain via real RSFA `engine.archive()`."""
        dom = self.get_domain(domain_id)
        if actor_id != dom["creator_id"]:
            raise DomainIsolationError(f"Only domain creator '{dom['creator_id']}' may archive {domain_id}")
        principal = Principal(principal_id=actor_id, roles=frozenset({"federation.operator"}))
        # Ensure child task subdomains are archived first if active
        for child in self.list_subdomains(domain_id):
            if child["lifecycle"] == "active":
                self.archive_domain(child["domain_id"], child["creator_id"])
        rsfa_archived = self.engine.archive(principal, domain_id)
        with self.lock, self.db:
            self.db.execute(
                "UPDATE congress_domains SET lifecycle=?, updated_at=? WHERE domain_id=?",
                (rsfa_archived["lifecycle_status"], time.time(), domain_id),
            )
        return self.get_domain(domain_id)

    def list_subdomains(self, parent_domain_id: str) -> list[dict[str, Any]]:
        with self.lock:
            rows = self.db.execute(
                "SELECT domain_id FROM congress_domains WHERE parent_domain_id=? ORDER BY created_at ASC",
                (parent_domain_id,),
            ).fetchall()
        return [self.get_domain(r["domain_id"]) for r in rows]

    def get_domain(self, domain_id: str) -> dict[str, Any]:
        with self.lock:
            row = self.db.execute("SELECT * FROM congress_domains WHERE domain_id=?", (domain_id,)).fetchone()
        if not row:
            raise KeyError(f"Unknown Congressus domain: {domain_id}")
        rsfa = self.engine.get_domain(domain_id)
        return {
            "domain_id": row["domain_id"],
            "parent_domain_id": row["parent_domain_id"],
            "rsfa_full_domain_name": rsfa["full_domain_name"],
            "rsfa_sovereignty_level": rsfa["sovereignty_level"],
            "rsfa_lifecycle_status": rsfa["lifecycle_status"],
            "kind": row["kind"],
            "meeting_id": row["meeting_id"],
            "creator_id": row["creator_id"],
            "visibility": row["visibility"],
            "lifecycle": row["lifecycle"],
            "temporary": bool(row["temporary"]),
            "budget_limit": int(row["budget_limit"]),
            "budget_allocated_children": int(row["budget_allocated_children"]),
            "budget_remaining": int(row["budget_limit"]) - int(row["budget_allocated_children"]),
            "recursion_depth": int(row["recursion_depth"]),
            "governance_rules": json.loads(row["governance_json"]),
            "members": json.loads(row["members_json"]),
            "passports": json.loads(row["passports_json"]),
            "data_permissions": json.loads(row["data_permissions_json"]),
            "plugin_permissions": json.loads(row["plugin_permissions_json"]),
            "bridge_policy": json.loads(row["bridge_policy_json"]),
            "treaty_id": row["treaty_id"],
            "task_subdomains": [
                r["domain_id"]
                for r in self.db.execute(
                    "SELECT domain_id FROM congress_domains WHERE parent_domain_id=?", (domain_id,)
                ).fetchall()
            ],
        }
