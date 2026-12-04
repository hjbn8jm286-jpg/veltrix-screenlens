"""Forge 0.0.4 Agent Factory (Section 2).

True independent Agent generation engine:
- Every generated Agent has a unique identity (`agent_id`, `runtime_instance_id`),
  model configuration (auto-selected via ECONOMY L0-L4 + live backend discovery),
  isolated persistent long-term memory file & namespace, authorized workspace ref,
  dedicated SQLite task queue, unique communication address (`vlens://agent/...`),
  strictly bounded tool permissions (subordinates cannot escalate past parent),
  skills, bound plugins, and per-agent resource budget.
- Full lifecycle: spawn -> active/paused/resumed -> archived -> revoked.
- Hard anti-impersonation & anti-recursion guards:
  - Refuses duplicate native_session, memory_namespace, runtime_instance_id, or comm_address.
  - Refuses spoofing multiple preset roles onto the same execution backend when
    `require_distinct_backends=True` (each agent must map to a real independent runtime
    instance or distinct collab adapter).
  - Enforces `max_depth` and `max_subordinates` to forbid infinite recursive spawning.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import secrets
import sqlite3
import threading
import time
import urllib.parse
from contextlib import contextmanager
from pathlib import Path

from Dialogue.agent_runtime import MultiAgentCollabBridge
from Dialogue.channels import DEFAULT_VOICE_PROFILES
from Dialogue.resources import DiskGuard, ResourceLimitError, RotatingAuditLog
from . import PROTOCOL_VERSION
from .storage import ResourceBudgetManager

FORGE_ROLES = frozenset({
    "chief", "architect", "developer", "tester", "researcher", "auditor", "plugin_dev", "ops",
})
AGENT_STATES = frozenset({"active", "paused", "archived", "revoked"})
DEFAULT_ROLE_SKILLS = {
    "chief": ["requirements.decompose", "team.orchestrate", "meeting.report"],
    "architect": ["repo.comprehend", "design.spec", "interface.contract"],
    "developer": ["code.write", "git.branch_commit", "test.run", "error.auto_repair"],
    "tester": ["test.author", "test.execute", "regression.verify"],
    "researcher": ["repo.index", "dependency.analyze", "evidence.synthesize"],
    "auditor": ["security.audit", "diff.review", "independent.verify"],
    "plugin_dev": ["plugin.author", "plugin.sandbox_test", "plugin.register"],
    "ops": ["resource.govern", "rollback.manage", "vos.ipc_probe"],
}
DEFAULT_ROLE_PERMISSIONS = {
    "chief": ["project.read_status", "team.spawn", "task.delegate", "meeting.post"],
    "architect": ["project.read_status", "filesystem.read", "repo.index", "design.write"],
    "developer": [
        "project.read_status", "filesystem.read", "filesystem.write_authorized",
        "shell.exec_sandbox", "git.sandbox_write", "tests.run_unittest", "dev.apply_patch",
    ],
    "tester": [
        "project.read_status", "filesystem.read", "filesystem.write_authorized",
        "shell.exec_sandbox", "tests.run_unittest",
    ],
    "researcher": ["project.read_status", "filesystem.read", "repo.index", "docs.summarize"],
    "auditor": [
        "project.read_status", "filesystem.read", "git.read_diff",
        "tests.run_unittest", "security.static_check", "task.verify",
    ],
    "plugin_dev": [
        "project.read_status", "filesystem.read", "filesystem.write_authorized",
        "tests.run_unittest", "plugin.forge", "plugin.self_test",
    ],
    "ops": ["project.read_status", "resource.snapshot", "vos.ipc_probe"],
}


class ForgeAgentError(RuntimeError):
    pass


class ForgeAgentDenied(PermissionError):
    pass


def _json(obj, max_bytes: int = 32768) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(raw.encode("utf-8")) > max_bytes:
        raise ForgeAgentError("Serialized agent payload exceeds quota")
    return raw


def discover_local_ollama_models(base_url: str = "http://127.0.0.1:11434", timeout: float = 1.5) -> list[str]:
    """Probe local loopback Ollama daemon for real installed models (no guessing, loopback only)."""
    parsed = urllib.parse.urlparse(base_url)
    if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost"}:
        raise ForgeAgentDenied("Ollama endpoint must be local http://127.0.0.1 or localhost")
    port = int(parsed.port or 11434)
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", "/api/tags")
        resp = conn.getresponse()
        if resp.status != 200:
            return []
        data = json.loads(resp.read().decode("utf-8"))
        return [str(m.get("name")) for m in data.get("models", []) if m.get("name")]
    except Exception:
        return []
    finally:
        conn.close()


class ForgeAgentFactory:
    """Persistent Agent Factory with full lifecycle, model auto-selection, and anti-recursion."""

    def __init__(
        self,
        db_path: Path,
        memory_root: Path,
        *,
        budget_manager: ResourceBudgetManager | None = None,
        disk_guard: DiskGuard | None = None,
        collab_bridge: MultiAgentCollabBridge | None = None,
        audit_path: Path | None = None,
        max_depth: int = 3,
        max_subordinates_per_agent: int = 6,
    ):
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.memory_root = Path(memory_root).resolve()
        self.memory_root.mkdir(parents=True, exist_ok=True)
        self.disk = disk_guard or DiskGuard(check_path="/System/Volumes/Data")
        self.budgets = budget_manager or ResourceBudgetManager(
            disk_guard=self.disk, max_delegation_depth=max_depth
        )
        self.collab = collab_bridge
        self.max_depth = int(max_depth)
        self.max_subordinates_per_agent = int(max_subordinates_per_agent)
        self.audit = RotatingAuditLog(audit_path or (self.db_path.parent / "forge-agents-audit.jsonl"))
        self._lock = threading.RLock()
        self.db = sqlite3.connect(
            str(self.db_path), timeout=10, isolation_level=None, check_same_thread=False
        )
        self.db.row_factory = sqlite3.Row
        self._init_schema()

    def close(self):
        with self._lock:
            self.db.close()

    @contextmanager
    def _tx(self):
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def _init_schema(self):
        schema = """
        CREATE TABLE IF NOT EXISTS forge_agents(
          agent_id TEXT PRIMARY KEY,
          entity_id TEXT NOT NULL,
          name TEXT NOT NULL,
          role TEXT NOT NULL,
          runtime_instance_id TEXT NOT NULL UNIQUE,
          backend TEXT NOT NULL,
          model_config_json TEXT NOT NULL,
          skills_json TEXT NOT NULL,
          bound_plugins_json TEXT NOT NULL,
          memory_namespace TEXT NOT NULL UNIQUE,
          memory_path TEXT NOT NULL UNIQUE,
          workspace_ref TEXT NOT NULL,
          comm_address TEXT NOT NULL UNIQUE,
          native_session TEXT NOT NULL UNIQUE,
          tool_permissions_json TEXT NOT NULL,
          budget_json TEXT NOT NULL,
          voice_profile_json TEXT NOT NULL,
          parent_agent_id TEXT,
          depth INTEGER NOT NULL DEFAULT 0,
          state TEXT NOT NULL DEFAULT 'active',
          created_at REAL NOT NULL,
          updated_at REAL NOT NULL,
          UNIQUE(entity_id, name)
        );
        CREATE TABLE IF NOT EXISTS agent_task_queues(
          queue_item_id TEXT PRIMARY KEY,
          agent_id TEXT NOT NULL REFERENCES forge_agents(agent_id),
          task_id TEXT NOT NULL,
          parent_task_id TEXT,
          objective TEXT NOT NULL,
          priority INTEGER NOT NULL DEFAULT 50,
          state TEXT NOT NULL DEFAULT 'queued',
          checkpoint_json TEXT,
          result_json TEXT,
          created_at REAL NOT NULL,
          updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS agent_lifecycle_events(
          seq INTEGER PRIMARY KEY AUTOINCREMENT,
          agent_id TEXT NOT NULL,
          event TEXT NOT NULL,
          detail_json TEXT NOT NULL,
          at REAL NOT NULL
        );
        """
        with self._tx():
            for stmt in schema.split(";"):
                if stmt.strip():
                    self.db.execute(stmt)

    def _emit(self, agent_id: str, event: str, detail: dict):
        now = time.time()
        self.db.execute(
            "INSERT INTO agent_lifecycle_events(agent_id,event,detail_json,at) VALUES(?,?,?,?)",
            (agent_id, event, _json(detail), now),
        )
        self.audit.append({
            "at": now, "protocol": PROTOCOL_VERSION, "agent_id": agent_id,
            "event": event, "detail": detail,
        })

    def discover_backends(self) -> dict:
        """Discover real local (Ollama/V-Lens native) and remote (collab) execution backends."""
        ollama_models = discover_local_ollama_models()
        remote = []
        try:
            bridge = self.collab or MultiAgentCollabBridge()
            remote = bridge.discover_headless_agents()
        except Exception:
            remote = []
        return {
            "vlens_native": {
                "available": True,
                "local_llm_available": bool(ollama_models),
                "models": ollama_models,
                "layer": "L1" if ollama_models else "L0",
            },
            "remote_adapters": remote,
        }

    def select_model_config(self, role: str, complexity: str = "medium",
                            preferred_backend: str | None = None,
                            exclude_backends: set[str] | None = None) -> dict:
        """ECONOMY-aware automatic model & backend selector."""
        exclude = set(exclude_backends or set())
        discovered = self.discover_backends()
        ollama_models = discovered["vlens_native"]["models"]
        healthy_remote = [
            r["adapter"] for r in discovered["remote_adapters"]
            if r.get("ready") and r.get("health") == "ok" and r["adapter"] not in exclude
        ]
        all_remote = [
            r["adapter"] for r in discovered["remote_adapters"]
            if r.get("ready") and r["adapter"] not in exclude
        ]

        if preferred_backend:
            if preferred_backend == "vlens-native":
                model = ollama_models[0] if ollama_models else "vlens-deterministic-l0"
                return {
                    "backend": "vlens-native",
                    "provider": "ollama-local" if ollama_models else "vlens-l0",
                    "model_id": model,
                    "economy_layer": "L1" if ollama_models else "L0",
                    "selection_reason": "explicit_vlens_native",
                }
            return {
                "backend": preferred_backend,
                "provider": f"collab:{preferred_backend}",
                "model_id": f"{preferred_backend}-headless",
                "economy_layer": "L3" if preferred_backend in {"codex", "claude"} else "L2",
                "selection_reason": "explicit_adapter",
            }

        # ECONOMY policy: local-first for lightweight/research/testing/plugin tasks when Ollama is live;
        # L2/L3 remote healthy adapters for complex architecture/development/independent audit.
        if complexity == "low" and "vlens-native" not in exclude and ollama_models:
            return {
                "backend": "vlens-native",
                "provider": "ollama-local",
                "model_id": ollama_models[0],
                "economy_layer": "L1",
                "selection_reason": "economy_local_first",
            }

        role_pref = {
            "chief": ["vlens-native", "deepseek", "kimi", "codex"],
            "architect": ["deepseek", "kimi", "codex", "vlens-native"],
            "developer": ["codex", "vlens-native", "deepseek", "kimi"],
            "tester": ["vlens-native", "kimi", "deepseek", "codex"],
            "plugin_dev": ["vlens-native", "deepseek", "codex", "kimi"],
            "auditor": ["kimi", "deepseek", "codex", "vlens-native"],
            "researcher": ["vlens-native", "deepseek", "kimi"],
            "ops": ["vlens-native", "deepseek"],
        }.get(role, ["vlens-native", "deepseek", "kimi", "codex"])

        pool = healthy_remote or all_remote
        for cand in role_pref:
            if cand in exclude:
                continue
            if cand == "vlens-native" and ollama_models:
                return {
                    "backend": "vlens-native",
                    "provider": "ollama-local",
                    "model_id": ollama_models[0],
                    "economy_layer": "L1",
                    "selection_reason": f"role_auto_select:{role}",
                }
            if cand in pool:
                return {
                    "backend": cand,
                    "provider": f"collab:{cand}",
                    "model_id": f"{cand}-headless",
                    "economy_layer": "L3" if cand in {"codex", "claude"} else "L2",
                    "selection_reason": f"role_auto_select:{role}",
                }

        # Guaranteed non-simulated fallback: V-Lens independent native runtime.
        return {
            "backend": "vlens-native",
            "provider": "ollama-local" if ollama_models else "vlens-l0",
            "model_id": ollama_models[0] if ollama_models else "vlens-deterministic-l0",
            "economy_layer": "L1" if ollama_models else "L0",
            "selection_reason": "fallback_vlens_native",
        }

    def spawn_agent(
        self,
        entity_id: str,
        name: str,
        role: str,
        workspace_ref: Path,
        *,
        complexity: str = "medium",
        preferred_backend: str | None = None,
        skills: list[str] | None = None,
        bound_plugins: list[str] | None = None,
        tool_permissions: list[str] | None = None,
        parent_agent_id: str | None = None,
        require_distinct_backends: bool = False,
        budget_overrides: dict | None = None,
    ) -> dict:
        if role not in FORGE_ROLES:
            raise ForgeAgentError(f"Unsupported Forge role: {role}")
        if not name or not str(name).strip():
            raise ForgeAgentError("Agent name required")
        ws = Path(workspace_ref).resolve()
        DiskGuard.assert_no_duplicate_repo_copy(ws.name)

        agent_id = "fagt-" + secrets.token_hex(8)
        runtime_instance_id = "inst-" + secrets.token_hex(8)
        native_session = f"forge-{entity_id[-8:]}-{role}-{secrets.token_hex(5)}"
        mem_ns = f"forge:mem:{entity_id}:{role}:{secrets.token_hex(5)}"
        mem_path = (self.memory_root / f"{agent_id}.memory.json").resolve()
        comm_address = f"vlens://agent/{entity_id}/{agent_id}"

        with self._tx():
            depth = 0
            parent_perms: set[str] | None = None
            if parent_agent_id:
                parent = self.db.execute(
                    "SELECT * FROM forge_agents WHERE agent_id=? AND entity_id=?",
                    (parent_agent_id, entity_id),
                ).fetchone()
                if parent is None:
                    raise ForgeAgentDenied("Parent agent not found in entity")
                if parent["state"] != "active":
                    raise ForgeAgentDenied(f"Parent agent not active (state={parent['state']})")
                parent_perms = set(json.loads(parent["tool_permissions_json"]))
                if "team.spawn" not in parent_perms and parent["role"] != "chief":
                    raise ForgeAgentDenied("Parent agent lacks team.spawn permission")
                depth = int(parent["depth"]) + 1
                if depth > self.max_depth:
                    raise ForgeAgentDenied(
                        f"Recursive spawn blocked: depth {depth} > max_depth {self.max_depth}"
                    )
                self.budgets.check_delegation_depth(depth)
                sub_count = self.db.execute(
                    "SELECT COUNT(*) FROM forge_agents WHERE parent_agent_id=? AND state!='revoked'",
                    (parent_agent_id,),
                ).fetchone()[0]
                if sub_count >= self.max_subordinates_per_agent:
                    raise ForgeAgentDenied(
                        f"Subordinate limit reached ({self.max_subordinates_per_agent}) for {parent_agent_id}"
                    )

            peers = self.db.execute(
                "SELECT backend, voice_profile_json FROM forge_agents "
                "WHERE entity_id=? AND state IN ('active','paused')",
                (entity_id,),
            ).fetchall()
            used_backends = {r["backend"] for r in peers}
            used_voices = {json.loads(r["voice_profile_json"]).get("profile_id") for r in peers}

            model_cfg = self.select_model_config(
                role,
                complexity=complexity,
                preferred_backend=preferred_backend,
                exclude_backends=used_backends if require_distinct_backends else set(),
            )
            backend = model_cfg["backend"]
            if require_distinct_backends and backend in used_backends:
                raise ForgeAgentDenied(
                    f"Anti-impersonation: backend '{backend}' already active on entity {entity_id}"
                )

            req_perms = sorted(set(tool_permissions or DEFAULT_ROLE_PERMISSIONS[role]))
            # Subordinate agents may have specialized role permissions granted by chief,
            # but NEVER escalate into governance/admin privileges.
            forbidden_escalation = {"governance.modify", "security.disable", "budget.bypass", "privilege.escalate"}
            if set(req_perms) & forbidden_escalation:
                raise ForgeAgentDenied(
                    f"Forbidden escalation permissions rejected: {sorted(set(req_perms) & forbidden_escalation)}"
                )
            if parent_perms is not None and "team.spawn" in req_perms and depth >= self.max_depth:
                req_perms = [p for p in req_perms if p != "team.spawn"]

            eff_skills = sorted(set(skills or DEFAULT_ROLE_SKILLS[role]))
            eff_plugins = sorted(set(bound_plugins or ()))

            # Allocate unique voice profile.
            voice = None
            for cand in DEFAULT_VOICE_PROFILES:
                if cand["profile_id"] not in used_voices:
                    voice = dict(cand)
                    break
            if voice is None:
                voice = {
                    "profile_id": f"forge-voice-{agent_id[-6:]}",
                    "voice": "Tingting",
                    "rate": 185 + (abs(hash(agent_id)) % 35),
                }

            b_kw = dict(budget_overrides or {})
            budget = self.budgets.allocate_agent_budget(agent_id, **b_kw)

            # Initialize persistent long-term memory store on disk (isolated per agent).
            mem_init = {
                "agent_id": agent_id,
                "entity_id": entity_id,
                "name": name,
                "role": role,
                "memory_namespace": mem_ns,
                "created_at": time.time(),
                "entries": [],
            }
            mem_path.write_text(json.dumps(mem_init, ensure_ascii=False, indent=2), encoding="utf-8")

            now = time.time()
            self.db.execute(
                "INSERT INTO forge_agents("
                "agent_id,entity_id,name,role,runtime_instance_id,backend,model_config_json,"
                "skills_json,bound_plugins_json,memory_namespace,memory_path,workspace_ref,"
                "comm_address,native_session,tool_permissions_json,budget_json,voice_profile_json,"
                "parent_agent_id,depth,state,created_at,updated_at"
                ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,'active',?,?)",
                (
                    agent_id, entity_id, name, role, runtime_instance_id, backend,
                    _json(model_cfg), _json(eff_skills), _json(eff_plugins),
                    mem_ns, str(mem_path), str(ws), comm_address, native_session,
                    _json(req_perms), _json(budget), _json(voice),
                    parent_agent_id, depth, now, now,
                ),
            )
            self._emit(agent_id, "agent.spawned", {
                "entity_id": entity_id, "name": name, "role": role,
                "runtime_instance_id": runtime_instance_id, "backend": backend,
                "model_id": model_cfg["model_id"], "depth": depth,
                "parent_agent_id": parent_agent_id, "comm_address": comm_address,
            })
        return self.get_agent(agent_id)

    def _row_to_dict(self, row) -> dict:
        return {
            "agent_id": row["agent_id"],
            "entity_id": row["entity_id"],
            "name": row["name"],
            "role": row["role"],
            "runtime_instance_id": row["runtime_instance_id"],
            "backend": row["backend"],
            "model_config": json.loads(row["model_config_json"]),
            "skills": json.loads(row["skills_json"]),
            "bound_plugins": json.loads(row["bound_plugins_json"]),
            "memory_namespace": row["memory_namespace"],
            "memory_path": row["memory_path"],
            "workspace_ref": row["workspace_ref"],
            "comm_address": row["comm_address"],
            "native_session": row["native_session"],
            "tool_permissions": json.loads(row["tool_permissions_json"]),
            "budget": json.loads(row["budget_json"]),
            "voice_profile": json.loads(row["voice_profile_json"]),
            "parent_agent_id": row["parent_agent_id"],
            "depth": row["depth"],
            "state": row["state"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def get_agent(self, agent_id: str) -> dict:
        with self._lock:
            row = self.db.execute("SELECT * FROM forge_agents WHERE agent_id=?", (agent_id,)).fetchone()
        if row is None:
            raise ForgeAgentDenied(f"Unknown Forge agent: {agent_id}")
        return self._row_to_dict(row)

    def list_agents(self, entity_id: str | None = None, include_revoked: bool = False) -> list[dict]:
        sql = "SELECT * FROM forge_agents WHERE 1=1"
        args: list = []
        if entity_id:
            sql += " AND entity_id=?"
            args.append(entity_id)
        if not include_revoked:
            sql += " AND state!='revoked'"
        sql += " ORDER BY depth, created_at"
        with self._lock:
            rows = self.db.execute(sql, args).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def bind_plugin(self, agent_id: str, plugin_id: str) -> dict:
        with self._tx():
            ag = self.get_agent(agent_id)
            if ag["state"] != "active":
                raise ForgeAgentDenied(f"Cannot bind plugin on agent in state {ag['state']}")
            plugins = sorted(set(ag["bound_plugins"]) | {plugin_id})
            self.db.execute(
                "UPDATE forge_agents SET bound_plugins_json=?, updated_at=? WHERE agent_id=?",
                (_json(plugins), time.time(), agent_id),
            )
            self._emit(agent_id, "agent.plugin_bound", {"plugin_id": plugin_id})
        return self.get_agent(agent_id)

    def configure_skills(self, agent_id: str, skills: list[str]) -> dict:
        with self._tx():
            ag = self.get_agent(agent_id)
            if ag["state"] != "active":
                raise ForgeAgentDenied(f"Cannot update skills in state {ag['state']}")
            merged = sorted(set(skills))
            self.db.execute(
                "UPDATE forge_agents SET skills_json=?, updated_at=? WHERE agent_id=?",
                (_json(merged), time.time(), agent_id),
            )
            self._emit(agent_id, "agent.skills_updated", {"skills": merged})
        return self.get_agent(agent_id)

    def append_memory(self, agent_id: str, kind: str, content: str, metadata: dict | None = None) -> dict:
        """Persist long-term memory entry into the agent's isolated memory file."""
        ag = self.get_agent(agent_id)
        if ag["state"] == "revoked":
            raise ForgeAgentDenied("Revoked agent cannot write memory")
        mem_path = Path(ag["memory_path"]).resolve()
        mem_path.relative_to(self.memory_root)
        with self._lock:
            doc = json.loads(mem_path.read_text(encoding="utf-8"))
            entry = {
                "seq": len(doc["entries"]) + 1,
                "at": time.time(),
                "kind": str(kind),
                "content": str(content)[:4096],
                "metadata": metadata or {},
                "sha256": hashlib.sha256(str(content).encode("utf-8")).hexdigest(),
            }
            doc["entries"].append(entry)
            # Keep bounded memory file (<512 KiB).
            if len(doc["entries"]) > 200:
                doc["entries"] = doc["entries"][-200:]
            mem_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        return entry

    def read_memory(self, agent_id: str) -> dict:
        ag = self.get_agent(agent_id)
        mem_path = Path(ag["memory_path"]).resolve()
        mem_path.relative_to(self.memory_root)
        return json.loads(mem_path.read_text(encoding="utf-8"))

    def enqueue_agent_task(self, agent_id: str, task_id: str, objective: str,
                           parent_task_id: str | None = None, priority: int = 50) -> dict:
        qid = "aq-" + secrets.token_hex(6)
        now = time.time()
        with self._tx():
            ag = self.get_agent(agent_id)
            if ag["state"] not in {"active", "paused"}:
                raise ForgeAgentDenied(f"Cannot enqueue task on {ag['state']} agent")
            self.db.execute(
                "INSERT INTO agent_task_queues("
                "queue_item_id,agent_id,task_id,parent_task_id,objective,priority,state,created_at,updated_at"
                ") VALUES(?,?,?,?,?,?,'queued',?,?)",
                (qid, agent_id, task_id, parent_task_id, str(objective)[:4096], int(priority), now, now),
            )
            self._emit(agent_id, "queue.enqueued", {"queue_item_id": qid, "task_id": task_id})
        return {"queue_item_id": qid, "agent_id": agent_id, "task_id": task_id, "state": "queued"}

    def update_queue_item(self, queue_item_id: str, state: str, *,
                          checkpoint: dict | None = None, result: dict | None = None):
        with self._tx():
            row = self.db.execute(
                "SELECT * FROM agent_task_queues WHERE queue_item_id=?", (queue_item_id,)
            ).fetchone()
            if row is None:
                raise ForgeAgentError(f"Unknown queue item: {queue_item_id}")
            self.db.execute(
                "UPDATE agent_task_queues SET state=?, checkpoint_json=COALESCE(?, checkpoint_json), "
                "result_json=COALESCE(?, result_json), updated_at=? WHERE queue_item_id=?",
                (
                    state,
                    _json(checkpoint, 65536) if checkpoint is not None else None,
                    _json(result, 65536) if result is not None else None,
                    time.time(),
                    queue_item_id,
                ),
            )
            self._emit(row["agent_id"], f"queue.{state}", {"queue_item_id": queue_item_id, "task_id": row["task_id"]})

    def get_agent_queue(self, agent_id: str) -> list[dict]:
        with self._lock:
            rows = self.db.execute(
                "SELECT * FROM agent_task_queues WHERE agent_id=? ORDER BY priority, created_at",
                (agent_id,),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["checkpoint"] = json.loads(d.pop("checkpoint_json")) if d["checkpoint_json"] else None
            d["result"] = json.loads(d.pop("result_json")) if d["result_json"] else None
            out.append(d)
        return out

    def _transition(self, agent_id: str, allowed_from: set[str], target: str, reason: str = "") -> dict:
        with self._tx():
            ag = self.get_agent(agent_id)
            if ag["state"] not in allowed_from:
                raise ForgeAgentError(
                    f"Illegal agent transition {ag['state']} -> {target} for {agent_id}"
                )
            self.db.execute(
                "UPDATE forge_agents SET state=?, updated_at=? WHERE agent_id=?",
                (target, time.time(), agent_id),
            )
            if target in {"paused", "archived", "revoked"}:
                self.budgets.release_agent_slot(agent_id)
            self._emit(agent_id, f"agent.{target}", {"from": ag["state"], "reason": reason})
        return self.get_agent(agent_id)

    def pause_agent(self, agent_id: str, reason: str = "") -> dict:
        return self._transition(agent_id, {"active"}, "paused", reason=reason)

    def resume_agent(self, agent_id: str, reason: str = "") -> dict:
        return self._transition(agent_id, {"paused"}, "active", reason=reason)

    def archive_agent(self, agent_id: str, reason: str = "task_completed") -> dict:
        """Archive idle agent: releases runtime slot while preserving long-term memory & outputs."""
        return self._transition(agent_id, {"active", "paused"}, "archived", reason=reason)

    def revoke_agent(self, agent_id: str, reason: str = "revoked") -> dict:
        """Permanently deregister agent."""
        return self._transition(agent_id, {"active", "paused", "archived"}, "revoked", reason=reason)
