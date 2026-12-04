"""Application-specialized Agent generation engine.

Given a registered Entity, spawn a primary Agent and optional team roles
(dev/test/ops/research/management). Each Agent gets an isolated memory namespace
and, when required, a distinct collab adapter — never one model pretending to be many.
"""
import secrets
from pathlib import Path

from Dialogue.agent_runtime import MultiAgentCollabBridge, ProjectStatusReader
from Dialogue.channels import DEFAULT_VOICE_PROFILES
from .registry import EntityRegistry, TEAM_ROLES


class AgentFactory:
    def __init__(self, registry: EntityRegistry, collab_bridge=None):
        self.registry = registry
        self.collab = collab_bridge

    def discover_adapters(self):
        bridge = self.collab or MultiAgentCollabBridge()
        return bridge.discover_headless_agents()

    def understand_application(self, entity_id, max_files=8):
        """Build a bounded, evidence-backed application profile from the real workspace."""
        ent = self.registry.get_entity(entity_id)
        root = Path(ent["workspace_ref"])
        reader = ProjectStatusReader([root])
        summary = reader.git_summary(root)
        profile = {
            "entity_id": entity_id,
            "name": ent["name"],
            "kind": ent["kind"],
            "capability_profile": ent["capability_profile"],
            "git": summary,
            "excerpts": [],
        }
        candidates = []
        for name in ("README.md", "AGENTS.md", "Package.swift", "docs/dialogue/README.md",
                     "docs/genesis/README.md", "Entity/__init__.py", "Dialogue/__init__.py"):
            path = root / name
            if path.is_file():
                candidates.append(path)
        for path in candidates[:max_files]:
            try:
                profile["excerpts"].append(reader.read_excerpt(path, max_bytes=4096))
            except PermissionError:
                continue
        return profile

    def generate_app_agent(self, entity_id, adapter, model_id=None, team_role="general",
                           name=None, parent_agent_id=None, require_distinct_adapters=True,
                           tool_permissions=None):
        ent = self.registry.get_entity(entity_id)
        understanding = self.understand_application(entity_id)
        role = team_role if team_role in TEAM_ROLES else "general"
        agent_name = name or f"{ent['name']}-{role}"
        session = f"entity-{entity_id[-8:]}-{role}-{secrets.token_hex(4)}"
        mem_ns = f"mem:{entity_id}:{role}:{secrets.token_hex(4)}"
        perms = tool_permissions or [
            "project.read_status", "tests.run_unittest", "docs.summarize",
            "filesystem.read", "cli.run_unittest",
        ]
        if role == "dev":
            perms = sorted(set(perms + [
                "filesystem.write_authorized", "cli.run_unittest", "dev.apply_patch",
            ]))
        agent = self.registry.spawn_agent(
            entity_id, agent_name, role, adapter,
            model_id or f"model-{adapter}",
            session, mem_ns, perms,
            parent_agent_id=parent_agent_id,
            require_distinct_adapters=require_distinct_adapters,
        )
        # Prefer unused profile_ids so joint meetings never collide on voice.
        used = {
            a.get("voice_profile_id")
            for a in self.registry.list_agents(entity_id)
            if a.get("voice_profile_id")
        }
        # list_agents does not persist voice; allocate from agent_id entropy with collision walk.
        n = len(DEFAULT_VOICE_PROFILES)
        start = abs(hash(agent["agent_id"])) % n
        voice = DEFAULT_VOICE_PROFILES[start]
        for offset in range(n):
            candidate = DEFAULT_VOICE_PROFILES[(start + offset) % n]
            if candidate["profile_id"] not in used:
                voice = candidate
                break
        return {
            "agent": agent,
            "voice_profile": dict(voice),
            "application_understanding": {
                "git": understanding["git"],
                "excerpt_count": len(understanding["excerpts"]),
                "capabilities": ent["capability_profile"],
            },
            "note": "Understanding is derived from real workspace refs; not a simulated app.",
        }

    def establish_team(self, entity_id, adapters_by_role, require_distinct_adapters=True):
        """Create a multi-role team. adapters_by_role keys must be TEAM_ROLES."""
        if not adapters_by_role:
            raise ValueError("adapters_by_role required")
        unknown = set(adapters_by_role) - TEAM_ROLES
        if unknown:
            raise ValueError(f"Unknown roles: {sorted(unknown)}")
        if require_distinct_adapters and len(set(adapters_by_role.values())) < len(adapters_by_role):
            raise ValueError("Team adapters must be pairwise distinct when require_distinct_adapters=True")
        primary = None
        team = []
        for role, adapter in adapters_by_role.items():
            spawned = self.generate_app_agent(
                entity_id, adapter, team_role=role,
                parent_agent_id=None if primary is None else primary["agent"]["agent_id"],
                require_distinct_adapters=require_distinct_adapters,
            )
            if primary is None:
                primary = spawned
            team.append(spawned)
        return {"primary": primary, "team": team, "roles": list(adapters_by_role.keys())}
