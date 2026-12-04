"""Forge 0.0.4 Autonomous Team Generation & Orchestration (Section 4).

Allows an application Chief Agent to analyze task complexity and autonomously spawn
specialist team members (architect, developer, tester, researcher, auditor, plugin_dev):
- Dynamic role allocation based on requirement complexity.
- Multi-level task delegation graph (DAG with dependencies, cycle & depth rejection).
- Bounded parallel execution (`ThreadPoolExecutor` gated by `ResourceBudgetManager`).
- Git branch isolation + merge conflict detection & resolution hooks.
- Independent verification (auditor/tester != developer) + automatic rework on rejection.
- Team lifecycle management: archives idle agents after completion (releasing active
  runtime slots while preserving long-term memory and CAS work artifacts).
"""
from __future__ import annotations

import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from Dialogue.resources import ResourceLimitError
from .agent_factory import ForgeAgentDenied, ForgeAgentFactory


class TeamOrchestrationError(RuntimeError):
    pass


class DelegationDAG:
    """Directed Acyclic Graph of multi-level engineering tasks with dependency tracking."""

    def __init__(self, max_depth: int = 3):
        self.max_depth = int(max_depth)
        self._nodes: dict[str, dict] = {}
        self._lock = threading.Lock()

    def add_task(
        self,
        title: str,
        role: str,
        objective: str,
        *,
        assignee_agent_id: str,
        delegator_agent_id: str,
        parent_task_id: str | None = None,
        depends_on: list[str] | None = None,
        depth: int = 1,
    ) -> dict:
        if depth > self.max_depth:
            raise ResourceLimitError(f"Task delegation depth {depth} exceeds max_depth={self.max_depth}")
        deps = list(depends_on or [])
        with self._lock:
            for dep in deps:
                if dep not in self._nodes:
                    raise TeamOrchestrationError(f"Unknown dependency task_id: {dep}")
            tid = "ftsk-" + secrets.token_hex(6)
            node = {
                "task_id": tid,
                "title": title,
                "role": role,
                "objective": objective,
                "assignee_agent_id": assignee_agent_id,
                "delegator_agent_id": delegator_agent_id,
                "parent_task_id": parent_task_id,
                "depends_on": deps,
                "depth": int(depth),
                "state": "queued",
                "attempts": 0,
                "result": None,
                "verification": None,
                "created_at": time.time(),
                "updated_at": time.time(),
            }
            self._nodes[tid] = node
            # Defensive cycle check.
            if self._has_cycle_locked():
                del self._nodes[tid]
                raise TeamOrchestrationError("Cycle detected in task delegation graph")
            return dict(node)

    def _has_cycle_locked(self) -> bool:
        visiting: set[str] = set()
        visited: set[str] = set()

        def dfs(nid: str) -> bool:
            if nid in visiting:
                return True
            if nid in visited:
                return False
            visiting.add(nid)
            for dep in self._nodes[nid]["depends_on"]:
                if dfs(dep):
                    return True
            visiting.remove(nid)
            visited.add(nid)
            return False

        return any(dfs(k) for k in self._nodes)

    def ready_tasks(self) -> list[dict]:
        with self._lock:
            ready = []
            for node in self._nodes.values():
                if node["state"] not in {"queued", "rework"}:
                    continue
                if all(self._nodes[d]["state"] in {"completed", "verified"} for d in node["depends_on"]):
                    ready.append(dict(node))
            return ready

    def mark(self, task_id: str, state: str, *, result: dict | None = None, verification: dict | None = None):
        with self._lock:
            node = self._nodes[task_id]
            node["state"] = state
            if state == "running":
                node["attempts"] += 1
            if result is not None:
                node["result"] = result
            if verification is not None:
                node["verification"] = verification
            node["updated_at"] = time.time()

    def snapshot(self) -> list[dict]:
        with self._lock:
            return [dict(v) for v in self._nodes.values()]


class AutonomousTeamOrchestrator:
    """Chief-led autonomous engineering team spawner, parallel runner, verifier, and cleaner."""

    def __init__(self, factory: ForgeAgentFactory):
        self.factory = factory
        self.budgets = factory.budgets

    @staticmethod
    def assess_complexity(requirement: str, include_plugin: bool = True) -> dict:
        text = str(requirement or "").lower()
        roles = ["architect", "developer", "tester", "auditor"]
        if include_plugin or "plugin" in text or "插件" in text or "mcp" in text:
            roles.append("plugin_dev")
        if any(k in text for k in ("research", "benchmark", "调研", "分析", "跨平台")):
            roles.append("researcher")
        level = "high" if len(roles) >= 5 else "medium"
        return {"complexity": level, "recommended_roles": roles}

    def spawn_engineering_team(
        self,
        entity_id: str,
        chief_agent_id: str,
        workspace_ref: Path,
        requirement: str,
        *,
        include_plugin: bool = True,
        backend_overrides: dict[str, str] | None = None,
        require_distinct_backends: bool = False,
    ) -> dict:
        """Chief autonomously spawns specialist subordinates for the given requirement."""
        chief = self.factory.get_agent(chief_agent_id)
        if chief["role"] != "chief" and "team.spawn" not in chief["tool_permissions"]:
            raise ForgeAgentDenied("Only chief or team.spawn-authorized agent can spawn a team")

        plan = self.assess_complexity(requirement, include_plugin=include_plugin)
        overrides = dict(backend_overrides or {})
        members: dict[str, dict] = {}
        for role in plan["recommended_roles"]:
            member = self.factory.spawn_agent(
                entity_id=entity_id,
                name=f"{chief['name']}-{role}",
                role=role,
                workspace_ref=workspace_ref,
                complexity=plan["complexity"],
                preferred_backend=overrides.get(role),
                parent_agent_id=chief_agent_id,
                require_distinct_backends=require_distinct_backends,
            )
            members[role] = member
            self.factory.append_memory(
                chief_agent_id,
                "team.spawned_member",
                f"Spawned {role} ({member['agent_id']}) backend={member['backend']} model={member['model_config']['model_id']}",
                {"role": role, "member_agent_id": member["agent_id"]},
            )
        return {
            "chief": chief,
            "plan": plan,
            "members": members,
            "team_id": "team-" + secrets.token_hex(6),
        }

    def execute_dag(
        self,
        dag: DelegationDAG,
        executors: dict[str, callable],
        *,
        verifiers: dict[str, tuple[str, callable]] | None = None,
        max_rework: int = 1,
    ) -> dict:
        """Execute DAG waves in parallel (bounded by budget concurrency), verify, and rework on fail."""
        verifiers = dict(verifiers or {})
        max_workers = max(1, min(self.budgets.max_concurrent_agents, 4))
        history: list[dict] = []

        while True:
            ready = dag.ready_tasks()
            if not ready:
                break

            def _run_one(task: dict) -> tuple[str, dict, dict | None]:
                aid = task["assignee_agent_id"]
                self.budgets.acquire_agent_slot(aid)
                dag.mark(task["task_id"], "running")
                try:
                    fn = executors[task["task_id"]]
                    res = fn(task)
                    ver_out = None
                    if task["task_id"] in verifiers:
                        ver_agent_id, ver_fn = verifiers[task["task_id"]]
                        if ver_agent_id == aid:
                            raise ForgeAgentDenied("Independent verification violated: verifier == executor")
                        ver_out = ver_fn(task, res)
                    return task["task_id"], res, ver_out
                finally:
                    self.budgets.release_agent_slot(aid)

            with ThreadPoolExecutor(max_workers=max_workers) as pool:
                futs = {pool.submit(_run_one, t): t for t in ready}
                for fut in as_completed(futs):
                    task = futs[fut]
                    tid = task["task_id"]
                    try:
                        _, res, ver_out = fut.result()
                    except Exception as exc:
                        dag.mark(tid, "failed", result={"ok": False, "error": str(exc)})
                        history.append({"task_id": tid, "event": "failed", "error": str(exc)})
                        continue

                    ok = bool(res.get("ok", True))
                    if ver_out is not None:
                        v_ok = bool(ver_out.get("accepted"))
                        if ok and v_ok:
                            dag.mark(tid, "verified", result=res, verification=ver_out)
                            history.append({"task_id": tid, "event": "verified", "attempt": task["attempts"] + 1})
                        elif task["attempts"] + 1 <= max_rework:
                            dag.mark(tid, "rework", result=res, verification=ver_out)
                            history.append({"task_id": tid, "event": "rework_scheduled", "reason": ver_out.get("reason", "rejected")})
                        else:
                            dag.mark(tid, "rejected", result=res, verification=ver_out)
                            history.append({"task_id": tid, "event": "rejected"})
                    else:
                        if ok:
                            dag.mark(tid, "completed", result=res)
                            history.append({"task_id": tid, "event": "completed"})
                        elif task["attempts"] + 1 <= max_rework:
                            dag.mark(tid, "rework", result=res)
                            history.append({"task_id": tid, "event": "rework_scheduled", "reason": res.get("error", "exec_failed")})
                        else:
                            dag.mark(tid, "failed", result=res)
                            history.append({"task_id": tid, "event": "failed"})

        snap = dag.snapshot()
        all_ok = all(n["state"] in {"completed", "verified"} for n in snap)
        return {"all_succeeded": all_ok, "tasks": snap, "history": history}

    def retire_team(self, team: dict, reason: str = "mission_completed") -> dict:
        """Archive idle team subordinates to free active slots while preserving memory & work."""
        archived = []
        for role, member in (team.get("members") or {}).items():
            aid = member["agent_id"]
            cur = self.factory.get_agent(aid)
            if cur["state"] in {"active", "paused"}:
                self.factory.append_memory(
                    aid, "lifecycle.archive", f"Archived after {reason}; work artifacts preserved."
                )
                after = self.factory.archive_agent(aid, reason=reason)
                archived.append({"role": role, "agent_id": aid, "state": after["state"], "memory_path": after["memory_path"]})
        return {"team_id": team.get("team_id"), "archived": archived, "chief_state": self.factory.get_agent(team["chief"]["agent_id"])["state"]}
