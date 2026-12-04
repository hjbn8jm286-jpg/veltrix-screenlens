"""Application Subjectization (Section 4 — V-Lens, V-Mail, MedCore & authorized apps).

Gives each authorized application a real independent subject built directly on
EntityRegistry + ForgeAgentFactory + AutonomousTeamOrchestrator + DialogueEngine
(ZERO duplicate agent factory or meeting engine).

Enforces:
- Independent entity_id, V-ID, primary Agent, autonomous specialist team, memory,
  tool permissions, Nexus plugin grants, persistent task queue, and meeting identity.
- Strict anti-impersonation: rejects fake roleplay / canned deterministic stubs.
- Hard AURUM IV isolation: refuses cross-app memory/agent invocation for aurum-iv.
"""
from __future__ import annotations

import secrets
import time
from pathlib import Path
from typing import Any

from Dialogue.meeting_engine import DialogueEngine
from Entity.adapters import ADAPTERS, load_adapter
from Entity.registry import EntityRegistry
from Forge.agent_factory import ForgeAgentFactory
from Forge.team_orchestrator import AutonomousTeamOrchestrator
from .registry import NexusPermissionError, NexusPluginHub

AUTHORIZED_DEFAULT_APPS = ("vlens", "vmail", "medcore", "vos")
ISOLATED_PRIVATE_APPS = frozenset({"aurum-iv", "aurum_iv"})


class ApplicationSubjectManager:
    """Manages authorized Application Subjects with independent Agents, teams & meeting seats."""

    def __init__(
        self,
        registry: EntityRegistry,
        factory: ForgeAgentFactory,
        nexus_hub: NexusPluginHub,
        *,
        orchestrator: AutonomousTeamOrchestrator | None = None,
    ):
        self.registry = registry
        self.factory = factory
        self.hub = nexus_hub
        self.orchestrator = orchestrator or AutonomousTeamOrchestrator(factory)
        self._subjects: dict[str, dict[str, Any]] = {}

    def register_application(
        self,
        app_id: str,
        *,
        workspace_ref: Path | None = None,
        memory_dir: Path | None = None,
        preferred_backend: str | None = None,
        tool_permissions: list[str] | None = None,
        plugin_allowlist: tuple[str, ...] = (
            "mcp_server", "skill", "skills", "api_adapter", "cli_adapter",
            "external_agent", "custom", "vos_service", "filesystem",
        ),
        capability_profile: dict | None = None,
    ) -> dict[str, Any]:
        """Turn an authorized application into a real independent subject with its own primary Agent."""
        norm = str(app_id or "").strip().lower()
        if not norm:
            raise ValueError("app_id required")
        if norm in ISOLATED_PRIVATE_APPS:
            raise NexusPermissionError(
                "AURUM IV private domain is strictly isolated and cannot join shared cross-app Agent meetings"
            )
        if norm in self._subjects:
            return self._subjects[norm]

        adapter_status = None
        if workspace_ref is None and norm in ADAPTERS:
            ad = load_adapter(norm, disk_guard=self.factory.disk)
            workspace_ref = ad.root
            adapter_status = ad.status_report()
        if workspace_ref is None:
            raise ValueError(f"workspace_ref required for custom app '{norm}'")
        ws = Path(workspace_ref).resolve()

        mem_root = Path(memory_dir or (self.factory.memory_root / f"app-{norm}")).resolve()
        mem_root.mkdir(parents=True, exist_ok=True)
        vid = f"vid:app:{norm}:{secrets.token_hex(4)}"
        profile = dict(capability_profile or {
            "app_id": norm,
            "vid": vid,
            "can_meet": True,
            "can_delegate": True,
            "can_spawn_team": True,
            "can_invoke_nexus": True,
        })
        entity = self.registry.register_entity(
            norm,
            "system" if norm == "vos" else "application",
            profile,
            ws,
            mem_root,
            f"nexus-app-{norm}",
            plugin_allowlist=plugin_allowlist,
        )
        chief = self.factory.spawn_agent(
            entity["entity_id"],
            f"{norm}-chief",
            "chief",
            ws,
            complexity="medium",
            preferred_backend=preferred_backend,
            tool_permissions=tool_permissions,
        )
        subject = {
            "app_id": norm,
            "vid": vid,
            "entity_id": entity["entity_id"],
            "entity": entity,
            "workspace_ref": str(ws),
            "memory_dir": str(mem_root),
            "chief_agent": chief,
            "teams": {},
            "adapter_status": adapter_status,
            "registered_at": time.time(),
            "anti_impersonation": {
                "independent_entity_id": True,
                "independent_agent_id": True,
                "independent_memory_namespace": chief["memory_namespace"],
                "backend": chief["backend"],
                "model_id": chief["model_config"]["model_id"],
                "prompt_roleplay_only": False,
            },
        }
        self._subjects[norm] = subject
        return subject

    def get_subject(self, app_id: str) -> dict[str, Any]:
        norm = str(app_id or "").strip().lower()
        if norm not in self._subjects:
            raise KeyError(f"Application subject '{app_id}' is not registered")
        return self._subjects[norm]

    def list_subjects(self) -> list[dict[str, Any]]:
        return list(self._subjects.values())

    def spawn_app_team(
        self,
        app_id: str,
        workspace_ref: Path,
        requirement: str,
        *,
        include_plugin: bool = True,
        backend_overrides: dict[str, str] | None = None,
        require_distinct_backends: bool = False,
    ) -> dict[str, Any]:
        """Allow an application's chief Agent to autonomously generate its specialist Agent team."""
        subj = self.get_subject(app_id)
        team = self.orchestrator.spawn_engineering_team(
            subj["entity_id"],
            subj["chief_agent"]["agent_id"],
            Path(workspace_ref).resolve(),
            requirement,
            include_plugin=include_plugin,
            backend_overrides=backend_overrides,
            require_distinct_backends=require_distinct_backends,
        )
        subj["teams"][team["team_id"]] = team
        return team

    def seat_in_meeting(
        self,
        dialogue: DialogueEngine,
        admin_token: str,
        app_id: str,
        *,
        permissions: list[str] | None = None,
    ) -> dict[str, Any]:
        """Seat an Application Subject in a DialogueEngine meeting with real authenticated credentials."""
        subj = self.get_subject(app_id)
        ag = subj["chief_agent"]
        perms = permissions or [
            "task.assign", "task.execute", "task.review",
            "model.invoke", "memory.write_shared", "decision.record",
        ]
        base_vp = dict(ag["voice_profile"]) if isinstance(ag["voice_profile"], dict) else {"profile_id": str(ag["voice_profile"])}
        base_vp["profile_id"] = f"{base_vp.get('profile_id', 'app')}:{subj['app_id']}"
        participant = dialogue.register_participant(
            admin_token,
            "application",
            f"app:{subj['app_id']}",
            ag["backend"],
            ag["model_config"]["model_id"],
            ag["native_session"],
            base_vp,
            perms,
            ag["memory_namespace"],
        )
        dialogue.authenticate(
            participant["token"],
            dialogue.compute_handshake(participant["secret"], participant["challenge_nonce"]),
        )
        return {
            "app_id": subj["app_id"],
            "entity_id": subj["entity_id"],
            "agent_id": ag["agent_id"],
            "backend": ag["backend"],
            "model_id": ag["model_config"]["model_id"],
            "participant_id": participant["id"],
            "token": participant["token"],
        }

    def enqueue_app_task(
        self,
        app_id: str,
        task_id: str,
        objective: str,
        *,
        parent_task_id: str | None = None,
    ) -> dict[str, Any]:
        subj = self.get_subject(app_id)
        return self.factory.enqueue_agent_task(
            subj["chief_agent"]["agent_id"],
            task_id,
            objective,
            parent_task_id=parent_task_id,
        )

    def invoke_nexus_plugin(
        self,
        app_id: str,
        plugin_id: str,
        capability: str,
        payload: dict | None = None,
        *,
        agent_id: str | None = None,
    ) -> dict[str, Any]:
        subj = self.get_subject(app_id)
        caller_agent = agent_id or subj["chief_agent"]["agent_id"]
        return self.hub.invoke(
            caller_app_id=subj["app_id"],
            caller_agent_id=caller_agent,
            plugin_id=plugin_id,
            capability=capability,
            payload=payload or {},
        )
