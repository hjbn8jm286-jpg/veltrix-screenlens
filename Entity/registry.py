"""Entity registry: unique application principals with agents, memory, plugins, queues.

Workspaces and memory are *references* to authorized paths — never cloned repositories.
Subordinate agents inherit the parent Entity ACL and cannot escalate.
"""
import hashlib
import json
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from Dialogue.resources import DiskGuard, ResourceLimitError, RotatingAuditLog
from . import PROTOCOL_VERSION

ENTITY_SCHEMA_VERSION = 1
TEAM_ROLES = frozenset({"dev", "test", "ops", "research", "management", "general"})
PLUGIN_KINDS = frozenset({
    "mcp", "skills", "api", "cli", "browser", "computer_use",
    "filesystem", "database", "external_agent", "custom",
})


class EntityError(RuntimeError):
    pass


class EntityDenied(PermissionError):
    pass


class EntityConflict(ValueError):
    pass


def _digest(value):
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()


def _json(value, maximum=16384):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(raw.encode("utf-8")) > maximum:
        raise EntityConflict("JSON payload exceeds quota")
    return raw


class EntityRegistry:
    """Persistent Entity + Agent catalog with per-entity task queues and ACL."""

    def __init__(self, db_path, audit_path=None, disk_guard=None):
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.disk = disk_guard or DiskGuard()
        self.disk.check_run_quota(self.path.parent)
        self.db = sqlite3.connect(str(self.path), timeout=10, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        self.audit = RotatingAuditLog(audit_path or (self.path.parent / "entity-audit.jsonl"))
        self._init_schema()

    def close(self):
        with self.lock:
            self.db.close()

    @contextmanager
    def _tx(self):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def _init_schema(self):
        schema = """
        CREATE TABLE IF NOT EXISTS entity_schema(version INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS entities(
          entity_id TEXT PRIMARY KEY,
          name TEXT NOT NULL UNIQUE,
          kind TEXT NOT NULL,
          capability_profile TEXT NOT NULL,
          workspace_ref TEXT NOT NULL,
          memory_ref TEXT NOT NULL,
          model_config_ref TEXT NOT NULL,
          plugin_allowlist TEXT NOT NULL,
          secret_hash TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'active',
          created_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS agents(
          agent_id TEXT PRIMARY KEY,
          entity_id TEXT NOT NULL REFERENCES entities(entity_id),
          name TEXT NOT NULL,
          team_role TEXT NOT NULL,
          adapter TEXT NOT NULL,
          model_id TEXT NOT NULL,
          native_session TEXT NOT NULL,
          memory_namespace TEXT NOT NULL,
          tool_permissions TEXT NOT NULL,
          parent_agent_id TEXT,
          status TEXT NOT NULL DEFAULT 'ready',
          created_at REAL NOT NULL,
          UNIQUE(entity_id, name),
          UNIQUE(native_session),
          UNIQUE(memory_namespace)
        );
        CREATE TABLE IF NOT EXISTS entity_tasks(
          task_id TEXT PRIMARY KEY,
          entity_id TEXT NOT NULL REFERENCES entities(entity_id),
          creator_agent_id TEXT,
          assignee_agent_id TEXT,
          objective TEXT NOT NULL,
          state TEXT NOT NULL DEFAULT 'queued',
          receipt TEXT,
          artifact_sha256 TEXT,
          created_at REAL NOT NULL,
          updated_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS entity_plugins(
          plugin_id TEXT NOT NULL,
          entity_id TEXT NOT NULL REFERENCES entities(entity_id),
          agent_id TEXT,
          kind TEXT NOT NULL,
          manifest TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'registered',
          created_at REAL NOT NULL,
          PRIMARY KEY(plugin_id, entity_id)
        );
        CREATE TABLE IF NOT EXISTS entity_events(
          seq INTEGER PRIMARY KEY AUTOINCREMENT,
          entity_id TEXT NOT NULL,
          agent_id TEXT,
          kind TEXT NOT NULL,
          detail TEXT NOT NULL,
          at REAL NOT NULL
        );
        """
        with self._tx():
            for stmt in schema.split(";"):
                if stmt.strip():
                    self.db.execute(stmt)
            ver = self.db.execute("SELECT version FROM entity_schema").fetchone()
            if ver is None:
                self.db.execute("INSERT INTO entity_schema VALUES(?)", (ENTITY_SCHEMA_VERSION,))
            elif ver[0] != ENTITY_SCHEMA_VERSION:
                raise EntityError("Unsupported Entity schema version")

    def _emit(self, entity_id, kind, detail, agent_id=None):
        self.db.execute(
            "INSERT INTO entity_events(entity_id,agent_id,kind,detail,at) VALUES(?,?,?,?,?)",
            (entity_id, agent_id, kind, _json(detail), time.time()),
        )
        self.audit.append({
            "at": time.time(), "entity_id": entity_id, "agent_id": agent_id,
            "kind": kind, "detail": detail, "protocol": PROTOCOL_VERSION,
        })

    def register_entity(self, name, kind, capability_profile, workspace_ref, memory_ref,
                        model_config_ref, plugin_allowlist=(), secret=None):
        if kind not in {"application", "system", "service"}:
            raise EntityConflict("Invalid entity kind")
        if not name or not isinstance(name, str):
            raise EntityConflict("Entity name required")
        ws = Path(workspace_ref).resolve()
        mem = Path(memory_ref).resolve()
        # Workspace/memory are references only — refuse forbidden clone trees as the *name* of the ref.
        DiskGuard.assert_no_duplicate_repo_copy(ws.name)
        DiskGuard.assert_no_duplicate_repo_copy(mem.name)
        entity_id = "ent-" + secrets.token_hex(12)
        secret = secret or secrets.token_urlsafe(24)
        with self._tx():
            if self.db.execute("SELECT 1 FROM entities WHERE name=?", (name,)).fetchone():
                raise EntityConflict(f"Entity name already registered: {name}")
            self.db.execute(
                "INSERT INTO entities(entity_id,name,kind,capability_profile,workspace_ref,memory_ref,"
                "model_config_ref,plugin_allowlist,secret_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (entity_id, name, kind, _json(capability_profile), str(ws), str(mem),
                 str(model_config_ref), _json(sorted(set(plugin_allowlist))),
                 _digest(secret), time.time()),
            )
            self._emit(entity_id, "entity.registered", {
                "name": name, "kind": kind, "workspace_ref": str(ws), "memory_ref": str(mem),
            })
        return {
            "entity_id": entity_id, "name": name, "kind": kind, "secret": secret,
            "workspace_ref": str(ws), "memory_ref": str(mem), "protocol": PROTOCOL_VERSION,
        }

    def get_entity(self, entity_id):
        with self.lock:
            row = self.db.execute("SELECT * FROM entities WHERE entity_id=?", (entity_id,)).fetchone()
        if row is None:
            raise EntityDenied("Unknown entity")
        d = dict(row)
        d["capability_profile"] = json.loads(d["capability_profile"])
        d["plugin_allowlist"] = json.loads(d["plugin_allowlist"])
        del d["secret_hash"]
        return d

    def list_entities(self):
        with self.lock:
            rows = self.db.execute(
                "SELECT entity_id,name,kind,status,workspace_ref,memory_ref,created_at FROM entities"
            ).fetchall()
        return [dict(r) for r in rows]

    def spawn_agent(self, entity_id, name, team_role, adapter, model_id, native_session,
                    memory_namespace, tool_permissions, parent_agent_id=None,
                    require_distinct_adapters=True):
        if team_role not in TEAM_ROLES:
            raise EntityConflict(f"Unknown team role: {team_role}")
        if not all(isinstance(v, str) and v.strip() for v in (name, adapter, model_id, native_session, memory_namespace)):
            raise EntityConflict("Agent identity fields required")
        agent_id = "agt-" + secrets.token_hex(10)
        with self._tx():
            ent = self.db.execute("SELECT * FROM entities WHERE entity_id=? AND status='active'",
                                  (entity_id,)).fetchone()
            if ent is None:
                raise EntityDenied("Entity inactive or missing")
            if parent_agent_id:
                parent = self.db.execute(
                    "SELECT * FROM agents WHERE agent_id=? AND entity_id=?",
                    (parent_agent_id, entity_id),
                ).fetchone()
                if parent is None:
                    raise EntityDenied("Parent agent must belong to the same entity")
            peers = self.db.execute(
                "SELECT * FROM agents WHERE entity_id=? AND status!='revoked'", (entity_id,)
            ).fetchall()
            for peer in peers:
                if peer["native_session"] == native_session:
                    raise EntityDenied("Duplicate native_session forbidden")
                if peer["memory_namespace"] == memory_namespace:
                    raise EntityDenied("Shared memory_namespace forbidden across agents")
                if require_distinct_adapters and peer["adapter"] == adapter:
                    raise EntityDenied(
                        f"require_distinct_adapters: adapter '{adapter}' already used by agent {peer['name']}"
                    )
            self.db.execute(
                "INSERT INTO agents(agent_id,entity_id,name,team_role,adapter,model_id,native_session,"
                "memory_namespace,tool_permissions,parent_agent_id,created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (agent_id, entity_id, name, team_role, adapter, model_id, native_session,
                 memory_namespace, _json(sorted(set(tool_permissions))), parent_agent_id, time.time()),
            )
            self._emit(entity_id, "agent.spawned", {
                "agent_id": agent_id, "name": name, "team_role": team_role,
                "adapter": adapter, "parent_agent_id": parent_agent_id,
            }, agent_id=agent_id)
        return {
            "agent_id": agent_id, "entity_id": entity_id, "name": name,
            "team_role": team_role, "adapter": adapter, "model_id": model_id,
            "native_session": native_session, "memory_namespace": memory_namespace,
            "parent_agent_id": parent_agent_id,
        }

    def list_agents(self, entity_id):
        with self.lock:
            rows = self.db.execute(
                "SELECT agent_id,name,team_role,adapter,model_id,status,parent_agent_id,memory_namespace "
                "FROM agents WHERE entity_id=? ORDER BY created_at",
                (entity_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def enqueue_task(self, entity_id, objective, creator_agent_id=None, assignee_agent_id=None):
        if not objective or not str(objective).strip():
            raise EntityConflict("Objective required")
        task_id = "etsk-" + secrets.token_hex(8)
        now = time.time()
        with self._tx():
            ent = self.db.execute("SELECT 1 FROM entities WHERE entity_id=? AND status='active'",
                                  (entity_id,)).fetchone()
            if ent is None:
                raise EntityDenied("Entity inactive or missing")
            if assignee_agent_id:
                a = self.db.execute(
                    "SELECT 1 FROM agents WHERE agent_id=? AND entity_id=? AND status='ready'",
                    (assignee_agent_id, entity_id),
                ).fetchone()
                if a is None:
                    raise EntityDenied("Assignee agent not ready on this entity")
            self.db.execute(
                "INSERT INTO entity_tasks(task_id,entity_id,creator_agent_id,assignee_agent_id,"
                "objective,state,created_at,updated_at) VALUES(?,?,?,?,?,'queued',?,?)",
                (task_id, entity_id, creator_agent_id, assignee_agent_id,
                 str(objective).strip()[:4096], now, now),
            )
            self._emit(entity_id, "task.enqueued", {
                "task_id": task_id, "assignee_agent_id": assignee_agent_id,
            }, agent_id=creator_agent_id)
        return {"task_id": task_id, "state": "queued", "entity_id": entity_id}

    def claim_task(self, entity_id, agent_id, task_id):
        with self._tx():
            task = self.db.execute(
                "SELECT * FROM entity_tasks WHERE task_id=? AND entity_id=?",
                (task_id, entity_id),
            ).fetchone()
            if task is None:
                raise EntityDenied("Task not found")
            if task["state"] != "queued":
                raise EntityConflict(f"Task not claimable in state {task['state']}")
            if task["assignee_agent_id"] and task["assignee_agent_id"] != agent_id:
                raise EntityDenied("Task assigned to another agent")
            agent = self.db.execute(
                "SELECT * FROM agents WHERE agent_id=? AND entity_id=? AND status='ready'",
                (agent_id, entity_id),
            ).fetchone()
            if agent is None:
                raise EntityDenied("Agent not ready")
            self.db.execute(
                "UPDATE entity_tasks SET state='running', assignee_agent_id=?, updated_at=? WHERE task_id=?",
                (agent_id, time.time(), task_id),
            )
            self._emit(entity_id, "task.claimed", {"task_id": task_id}, agent_id=agent_id)
        return {"task_id": task_id, "state": "running", "assignee_agent_id": agent_id}

    def complete_task(self, entity_id, agent_id, task_id, receipt, artifact_sha256):
        if not isinstance(receipt, dict) or not artifact_sha256:
            raise EntityConflict("Receipt dict and artifact_sha256 required")
        with self._tx():
            task = self.db.execute(
                "SELECT * FROM entity_tasks WHERE task_id=? AND entity_id=?",
                (task_id, entity_id),
            ).fetchone()
            if task is None or task["assignee_agent_id"] != agent_id:
                raise EntityDenied("Only assignee may complete task")
            if task["state"] != "running":
                raise EntityConflict(f"Task must be running; got {task['state']}")
            self.db.execute(
                "UPDATE entity_tasks SET state='submitted', receipt=?, artifact_sha256=?, updated_at=? WHERE task_id=?",
                (_json(receipt, 32768), str(artifact_sha256), time.time(), task_id),
            )
            self._emit(entity_id, "task.submitted", {
                "task_id": task_id, "artifact_sha256": str(artifact_sha256),
                "exit_code": receipt.get("exit_code"),
            }, agent_id=agent_id)
        return {"task_id": task_id, "state": "submitted", "artifact_sha256": str(artifact_sha256)}

    def cross_entity_delegate(self, from_entity_id, to_entity_id, objective, creator_agent_id=None):
        """Delegate a task to another Entity's queue (no shared memory, no automatic privileges)."""
        if from_entity_id == to_entity_id:
            raise EntityConflict("Use enqueue_task for same-entity work")
        with self._tx():
            src = self.db.execute("SELECT 1 FROM entities WHERE entity_id=? AND status='active'",
                                  (from_entity_id,)).fetchone()
            dst = self.db.execute("SELECT 1 FROM entities WHERE entity_id=? AND status='active'",
                                  (to_entity_id,)).fetchone()
            if not src or not dst:
                raise EntityDenied("Both entities must be active")
        task = self.enqueue_task(to_entity_id, objective, creator_agent_id=creator_agent_id)
        with self._tx():
            self._emit(from_entity_id, "task.delegated_out", {
                "to_entity_id": to_entity_id, "task_id": task["task_id"], "objective": objective[:512],
            }, agent_id=creator_agent_id)
            self._emit(to_entity_id, "task.delegated_in", {
                "from_entity_id": from_entity_id, "task_id": task["task_id"],
            })
        return task

    def register_plugin(self, entity_id, plugin_id, kind, manifest, agent_id=None):
        if kind not in PLUGIN_KINDS:
            raise EntityConflict(f"Unknown plugin kind: {kind}")
        if not isinstance(manifest, dict):
            raise EntityConflict("Plugin manifest must be an object")
        with self._tx():
            ent = self.db.execute("SELECT * FROM entities WHERE entity_id=? AND status='active'",
                                  (entity_id,)).fetchone()
            if ent is None:
                raise EntityDenied("Entity inactive or missing")
            allow = set(json.loads(ent["plugin_allowlist"]))
            if allow and kind not in allow and "*" not in allow:
                raise EntityDenied(f"Plugin kind '{kind}' not on entity allowlist")
            if agent_id:
                a = self.db.execute(
                    "SELECT 1 FROM agents WHERE agent_id=? AND entity_id=?",
                    (agent_id, entity_id),
                ).fetchone()
                if a is None:
                    raise EntityDenied("Plugin agent scope must belong to entity")
            self.db.execute(
                "INSERT OR REPLACE INTO entity_plugins(plugin_id,entity_id,agent_id,kind,manifest,status,created_at) "
                "VALUES(?,?,?,?,?,'registered',?)",
                (plugin_id, entity_id, agent_id, kind, _json(manifest), time.time()),
            )
            self._emit(entity_id, "plugin.registered", {
                "plugin_id": plugin_id, "kind": kind, "agent_id": agent_id,
            }, agent_id=agent_id)
        return {"plugin_id": plugin_id, "entity_id": entity_id, "kind": kind, "status": "registered"}

    def snapshot(self, entity_id=None):
        with self.lock:
            if entity_id:
                ent = self.get_entity(entity_id)
                return {
                    "entity": ent,
                    "agents": self.list_agents(entity_id),
                    "tasks": [dict(r) for r in self.db.execute(
                        "SELECT task_id,assignee_agent_id,objective,state,artifact_sha256 FROM entity_tasks "
                        "WHERE entity_id=?", (entity_id,))],
                    "plugins": [dict(r) for r in self.db.execute(
                        "SELECT plugin_id,kind,agent_id,status FROM entity_plugins WHERE entity_id=?",
                        (entity_id,))],
                    "disk": self.disk.snapshot(self.path.parent),
                }
            return {
                "entities": self.list_entities(),
                "protocol": PROTOCOL_VERSION,
                "disk": self.disk.snapshot(self.path.parent),
            }
