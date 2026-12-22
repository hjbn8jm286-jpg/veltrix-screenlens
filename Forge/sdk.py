"""V-Lens Forge Unified SDK (vlens-forge-sdk/0.0.4) — Section 8.

Allows any VOS or host application (V-Lens, V-Mail, MedCore, local-budget, third-party apps)
to invoke:
- Agent generation & team creation
- Native software development execution
- Plugin forging, verification & sandboxed invocation
- Task delegation
- Explicit capability boundary inspection (strictly separating `vos_native` vs
  `host_bridge` vs `unimplemented_in_vos` — never conflating them!).
"""
from __future__ import annotations

from pathlib import Path

from . import FORGE_VERSION, PROTOCOL_VERSION, SDK_VERSION
from .agent_factory import ForgeAgentFactory
from .native_dev import ForgeNativeDevRuntime
from .plugin_forge import PluginForge
from .team_orchestrator import AutonomousTeamOrchestrator

CAPABILITY_BOUNDARY_MATRIX = {
    "vos_native": {
        "ipc_service": "veltrix.vlens.entity (EL0 service started by v_init slot 4)",
        "kernel_sender_pid_auth": True,
        "entity_register_ipc": True,
        "agent_spawn_ipc": True,
        "team_spawn_ipc": True,
        "plugin_probe_and_register_ipc": True,
        "task_delegate_and_report_ipc": True,
        "budget_check_ipc": True,
        "event_post_ipc": True,
        "platform_note": "Verified on QEMU aarch64 HVF virtual hardware; physical ARM64 not tested.",
    },
    "host_bridge": {
        "agent_factory_sqlite": True,
        "vlens_native_local_llm_runner": True,
        "external_collab_adapters": ["codex", "deepseek", "kimi", "claude", "grok", "opencode"],
        "native_dev_git_shell_test": True,
        "plugin_forge_python_sandbox": True,
        "meeting_dialogue_engine": True,
        "macos_live_mic_asr_and_say_tts": True,
        "cas_and_incremental_code_index": True,
    },
    "unimplemented_in_vos": {
        "vos_native_audio_pipeline": "UNSUPPORTED (OP_VOICE_OPEN returns -1)",
        "vos_federation_live_relay": "UNSUPPORTED (OP_FED_RELAY returns -1)",
        "vos_kernel_admin_principal_bind": "UNSUPPORTED (OP_ADMIN_BIND returns -1)",
        "vos_el0_arbitrary_compiler_shell": "UNSUPPORTED (OP_NATIVE_DEV returns -1)",
    },
}


class ForgeSDKClient:
    """Unified application-facing Forge 0.0.4 SDK with explicit host vs VOS boundary."""

    def __init__(
        self,
        *,
        entity_id: str,
        factory: ForgeAgentFactory,
        plugin_forge: PluginForge,
        runtime_mode: str = "host-bridge",
        vos_ipc_verified: bool = False,
    ):
        if runtime_mode not in {"host-bridge", "vos-native"}:
            raise ValueError("runtime_mode must be 'host-bridge' or 'vos-native'")
        self.sdk_version = SDK_VERSION
        self.protocol_version = PROTOCOL_VERSION
        self.forge_version = FORGE_VERSION
        self.entity_id = entity_id
        self.factory = factory
        self.plugins = plugin_forge
        self.orchestrator = AutonomousTeamOrchestrator(factory)
        self.runtime_mode = runtime_mode
        self.vos_ipc_verified = bool(vos_ipc_verified)

    def capability_matrix(self) -> dict:
        """Return honest split between VOS-native, host-bridge, and unimplemented VOS capabilities."""
        return {
            "sdk_version": self.sdk_version,
            "protocol_version": self.protocol_version,
            "active_runtime_mode": self.runtime_mode,
            "vos_ipc_verified": self.vos_ipc_verified,
            "boundaries": CAPABILITY_BOUNDARY_MATRIX,
        }

    def spawn_agent(self, name: str, role: str, workspace_ref: Path, **kwargs) -> dict:
        return self.factory.spawn_agent(self.entity_id, name, role, workspace_ref, **kwargs)

    def spawn_team(self, chief_agent_id: str, workspace_ref: Path, requirement: str, **kwargs) -> dict:
        return self.orchestrator.spawn_engineering_team(
            self.entity_id, chief_agent_id, workspace_ref, requirement, **kwargs
        )

    def run_dev_task(self, repo_root: Path, relative: str, content: str,
                     test_pattern: str = "test_*.py") -> dict:
        rt = ForgeNativeDevRuntime(repo_root, disk_guard=self.factory.disk)
        rt.git_init()
        written = rt.write_file(relative, content)
        bt = rt.build_and_test(language="python", test_pattern=test_pattern)
        return {"written": written, "build_test": bt, "runtime_mode": self.runtime_mode, "simulated": False}

    def forge_and_enable_plugin(self, author_agent_id: str, verifier_agent_id: str,
                                manifest: dict, source_code: str, test_code: str) -> dict:
        author = self.factory.get_agent(author_agent_id)
        authored = self.plugins.author_plugin(
            author_agent_id, author["tool_permissions"], manifest, source_code, test_code
        )
        enabled = self.plugins.verify_and_enable(
            manifest["pluginID"], manifest["version"], verifier_agent_id=verifier_agent_id
        )
        return {"authored": authored, "enabled": enabled, "runtime_mode": self.runtime_mode}

    def invoke_plugin(self, caller_agent_id: str, plugin_id: str, payload: dict) -> dict:
        return self.plugins.execute_plugin_sandboxed(plugin_id, payload, caller_agent_id=caller_agent_id)

    def delegate_task(self, assignee_agent_id: str, task_id: str, objective: str,
                      parent_task_id: str | None = None) -> dict:
        return self.factory.enqueue_agent_task(
            assignee_agent_id, task_id, objective, parent_task_id=parent_task_id
        )
