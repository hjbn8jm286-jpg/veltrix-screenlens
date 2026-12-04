"""Chapter 8: Application & Plugin-Dedicated Bot Binding with Least-Privilege & Context Isolation.

- Allows each V-Lens application/plugin to bind one or more authorized Market Bots
  (Long-Term or Temporary).
- Never grants all plugin permissions by default (rejects `*` / `all`).
- Isolates `(user_id, org_id, meeting_id, plugin_id)` data contexts strictly when the same Bot
  is reused across sessions so no previous hirer's private data leaks.
- Hard-blocks AURUM IV private communication scopes.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable


class PluginBindingError(PermissionError):
    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code


@dataclass
class PluginBinding:
    binding_id: str
    plugin_id: str
    agent_id: str
    contract_id: int
    allowed_tools: frozenset[str]
    context_key: str
    user_id: str
    org_id: str
    meeting_id: str
    long_term: bool
    active: bool = True
    created_at: float = field(default_factory=time.time)


class MercatusPluginBinder:
    """Manages plugin tool registration, Bot bindings, least-privilege invocation, and context stores."""

    def __init__(self) -> None:
        self._plugin_tools: dict[tuple[str, str], Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]] = {}
        self._bindings: dict[str, PluginBinding] = {}
        # Strictly partitioned by context_key = sha256(user|org|meeting|plugin)
        self._isolated_contexts: dict[str, dict[str, Any]] = {}

    @staticmethod
    def compute_context_key(*, user_id: str, org_id: str, meeting_id: str, plugin_id: str) -> str:
        raw = f"ctx|{user_id}|{org_id}|{meeting_id}|{plugin_id}".encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:24]

    def register_plugin_tool(
        self,
        plugin_id: str,
        tool_name: str,
        handler: Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]],
    ) -> None:
        if "aurum" in plugin_id.lower() or "aurum" in tool_name.lower():
            raise PluginBindingError("aurum_forbidden", "AURUM IV plugins cannot be exposed to market bots")
        self._plugin_tools[(plugin_id, tool_name)] = handler

    def bind_bot(
        self,
        *,
        plugin_id: str,
        agent_id: str,
        contract_id: int,
        allowed_tools: list[str] | tuple[str, ...],
        user_id: str,
        org_id: str,
        meeting_id: str,
        long_term: bool = False,
    ) -> PluginBinding:
        if "aurum" in plugin_id.lower():
            raise PluginBindingError("aurum_forbidden", "cannot bind market bot to AURUM IV")
        tools = frozenset(allowed_tools)
        if not tools or "*" in tools or "all" in {t.lower() for t in tools}:
            raise PluginBindingError(
                "wildcard_permission_forbidden",
                "must grant explicit least-privilege plugin tools, never wildcard/all",
            )
        for t in tools:
            if (plugin_id, t) not in self._plugin_tools:
                raise PluginBindingError("unknown_plugin_tool", f"tool `{plugin_id}.{t}` is not registered")

        ctx_key = self.compute_context_key(
            user_id=user_id, org_id=org_id, meeting_id=meeting_id, plugin_id=plugin_id
        )
        bid = f"pbind-{len(self._bindings) + 1}"
        binding = PluginBinding(
            binding_id=bid,
            plugin_id=plugin_id,
            agent_id=agent_id,
            contract_id=contract_id,
            allowed_tools=tools,
            context_key=ctx_key,
            user_id=user_id,
            org_id=org_id,
            meeting_id=meeting_id,
            long_term=long_term,
        )
        self._bindings[bid] = binding
        self._isolated_contexts.setdefault(ctx_key, {})
        return binding

    def invoke_tool(
        self,
        *,
        binding_id: str,
        agent_id: str,
        plugin_id: str,
        tool_name: str,
        args: dict[str, Any],
    ) -> dict[str, Any]:
        binding = self._bindings.get(binding_id)
        if binding is None or not binding.active:
            raise PluginBindingError("binding_inactive", f"plugin binding `{binding_id}` is inactive")
        if binding.agent_id != agent_id or binding.plugin_id != plugin_id:
            raise PluginBindingError("binding_scope_mismatch", "agent/plugin mismatch for binding")
        if tool_name not in binding.allowed_tools:
            raise PluginBindingError(
                "tool_permission_denied",
                f"agent `{agent_id}` is NOT authorized for `{plugin_id}.{tool_name}`",
            )
        handler = self._plugin_tools[(plugin_id, tool_name)]
        ctx_store = self._isolated_contexts[binding.context_key]
        out = handler(args, ctx_store)
        digest = hashlib.sha256(
            json.dumps(out, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        return {"ok": True, "plugin_id": plugin_id, "tool": tool_name, "context_key": binding.context_key, "result": out, "sha256": digest}

    def close_temporary_bindings(self, meeting_id: str) -> int:
        closed = 0
        for b in self._bindings.values():
            if b.meeting_id == meeting_id and not b.long_term and b.active:
                b.active = False
                closed += 1
        return closed

    def read_context_keys(self, binding_id: str) -> list[str]:
        b = self._bindings[binding_id]
        return sorted(self._isolated_contexts.get(b.context_key, {}).keys())
