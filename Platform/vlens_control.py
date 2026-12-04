"""Phase 0 local control primitives, not a real-Agent meeting implementation.

Only a trusted local adapter may bootstrap rooms and possess session tokens.
There is no network listener, model adapter, process executor or identity attestation.
Submitted receipts are claims: recording/reviewing them NEVER verifies execution.
Do not expose this library as a public API without an authenticated adapter.
SQLite events are append-only through this API, not tamper-proof against its owner.
Distinct member IDs do not prove distinct people, providers or running processes.
Sessions expire within one day; recovery/rotation and monetary quotas are future work.
"""
import hashlib
import json
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager


class Denied(PermissionError):
    pass


class Conflict(ValueError):
    pass


class BudgetExceeded(Conflict):
    pass


class UnsupportedDatabase(ValueError):
    pass


APPLICATION_ID = 0x564C454E  # VLEN; never claim an existing unmarked application database.
SCHEMA_VERSION = 1
SCHEMA_TABLES = frozenset({"rooms", "members", "tasks", "reviews", "reservations", "memories", "events"})
KINDS = frozenset({"human", "agent", "application"})
CAPABILITIES = frozenset({"task.assign", "task.execute", "task.review",
                          "model.invoke", "memory.read_shared", "memory.write_shared"})


def _text(value, name, maximum=4096):
    if not isinstance(value, str) or not value.strip() or len(value.encode()) > maximum:
        raise ValueError("Invalid " + name)
    return value


def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


class ControlStore:
    def __init__(self, path):
        self.db = sqlite3.connect(str(path), timeout=10, isolation_level=None,
                                  check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        schema = """
        CREATE TABLE IF NOT EXISTS rooms (
          id TEXT PRIMARY KEY, call_limit INTEGER NOT NULL, calls INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS members (
          id TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id), kind TEXT NOT NULL,
          role TEXT NOT NULL, name TEXT NOT NULL, capabilities TEXT NOT NULL,
          session_hash TEXT UNIQUE NOT NULL, expires REAL NOT NULL, revoked INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS tasks (
          id TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id), creator TEXT NOT NULL,
          request_key TEXT NOT NULL, assignee TEXT NOT NULL, objective TEXT NOT NULL,
          state TEXT NOT NULL DEFAULT 'assigned', receipt TEXT,
          UNIQUE(room,creator,request_key));
        CREATE TABLE IF NOT EXISTS reviews (
          task TEXT PRIMARY KEY REFERENCES tasks(id), reviewer TEXT NOT NULL,
          verdict TEXT NOT NULL, note TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS reservations (
          room TEXT NOT NULL REFERENCES rooms(id), member TEXT NOT NULL, request_key TEXT NOT NULL,
          provider TEXT NOT NULL, PRIMARY KEY(room,member,request_key));
        CREATE TABLE IF NOT EXISTS memories (
          room TEXT NOT NULL REFERENCES rooms(id), scope TEXT NOT NULL, owner TEXT NOT NULL,
          name TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY(room,scope,owner,name));
        CREATE TABLE IF NOT EXISTS events (
          seq INTEGER PRIMARY KEY AUTOINCREMENT, room TEXT NOT NULL,
          actor TEXT NOT NULL, kind TEXT NOT NULL, at REAL NOT NULL, detail TEXT NOT NULL);
        """
        try:
            # Inspect under a write-intent lock so competing first openers cannot
            # both initialize. No persistent pragma or DDL precedes this check.
            with self._transaction():
                app_id = self.db.execute("PRAGMA application_id").fetchone()[0]
                version = self.db.execute("PRAGMA user_version").fetchone()[0]
                objects = self.db.execute("SELECT name,type FROM sqlite_master").fetchall()
                if app_id == 0 and version == 0 and not objects:
                    # executescript() implicitly commits; execute each statement
                    # instead so schema and ownership marker are atomic together.
                    for statement in schema.split(";"):
                        if statement.strip():
                            self.db.execute(statement)
                    self.db.execute("PRAGMA application_id=" + str(APPLICATION_ID))
                    self.db.execute("PRAGMA user_version=" + str(SCHEMA_VERSION))
                elif app_id != APPLICATION_ID or version != SCHEMA_VERSION:
                    raise UnsupportedDatabase("Not a supported V-Lens database; no changes made")
                elif not SCHEMA_TABLES <= {row["name"] for row in objects if row["type"] == "table"}:
                    raise UnsupportedDatabase("Incomplete V-Lens schema; no repair attempted")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA journal_mode=WAL")
        except BaseException:
            self.db.close()
            raise

    def close(self):
        with self.lock:
            self.db.close()

    @contextmanager
    def _transaction(self):
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield
                self.db.execute("COMMIT")
            except BaseException:
                self.db.execute("ROLLBACK")
                raise

    def _event(self, room, actor, kind, **detail):
        self.db.execute("INSERT INTO events(room,actor,kind,at,detail) VALUES(?,?,?,?,?)",
                        (room, actor, kind, time.time(), json.dumps(detail, sort_keys=True)))

    def _member(self, token, capability=None, admin=False):
        if not isinstance(token, str) or len(token) > 256:
            raise Denied("Invalid session")
        member = self.db.execute("SELECT * FROM members WHERE session_hash=? AND revoked=0 AND expires>?",
                                 (_digest(token), time.time())).fetchone()
        if member is None:
            raise Denied("Invalid session")
        if admin and member["role"] != "admin":
            raise Denied("Administrator required")
        if capability and capability not in json.loads(member["capabilities"]):
            raise Denied("Capability required: " + capability)
        return member

    def _new_member(self, room, kind, role, name, capabilities, ttl):
        if kind not in KINDS or role not in {"admin", "member"}:
            raise ValueError("Invalid kind or role")
        _text(name, "name", 160)
        caps = set(capabilities)
        if not caps <= CAPABILITIES:
            raise ValueError("Unknown capability")
        if not isinstance(ttl, int) or isinstance(ttl, bool) or not 1 <= ttl <= 86400:
            raise ValueError("Session TTL must be 1..86400 seconds")
        ident, token = secrets.token_hex(16), secrets.token_urlsafe(32)
        self.db.execute("INSERT INTO members(id,room,kind,role,name,capabilities,session_hash,expires) VALUES(?,?,?,?,?,?,?,?)",
                        (ident, room, kind, role, name, json.dumps(sorted(caps)), _digest(token), time.time()+ttl))
        return {"id": ident, "room": room, "session": token, "kind": kind, "role": role}

    def create_room(self, name, call_limit=10):
        """Trusted-local bootstrap, intentionally not an unauthenticated HTTP endpoint."""
        if type(call_limit) is not int or not 0 <= call_limit <= 10000:
            raise ValueError("Invalid call limit")
        with self._transaction():
            room = secrets.token_hex(16)
            self.db.execute("INSERT INTO rooms(id,call_limit) VALUES(?,?)", (room, call_limit))
            owner = self._new_member(room, "human", "admin", name, CAPABILITIES, 86400)
            self._event(room, owner["id"], "room.created", call_limit=call_limit)
            return owner

    def register(self, session, kind, name, capabilities=(), role="member", ttl=3600):
        capabilities = tuple(capabilities)
        with self._transaction():
            admin = self._member(session, admin=True)
            member = self._new_member(admin["room"], kind, role, name, capabilities, ttl)
            self._event(admin["room"], admin["id"], "member.registered", member=member["id"],
                        participant_kind=kind, role=role, capabilities=sorted(set(capabilities)))
            return member

    def revoke(self, session, member_id):
        with self._transaction():
            admin = self._member(session, admin=True)
            target = self.db.execute("SELECT * FROM members WHERE room=? AND id=?", (admin["room"], member_id)).fetchone()
            if target is None or member_id == admin["id"]:
                raise Denied("Unknown member or self-revocation")
            self.db.execute("UPDATE members SET revoked=1 WHERE id=?", (member_id,))
            self._event(admin["room"], admin["id"], "member.revoked", member=member_id)

    def assign(self, session, request_key, assignee, objective):
        _text(request_key, "request key", 128)
        _text(objective, "objective")
        with self._transaction():
            actor = self._member(session, "task.assign")
            target = self.db.execute("SELECT * FROM members WHERE room=? AND id=? AND revoked=0 AND expires>?",
                                     (actor["room"], assignee, time.time())).fetchone()
            if target is None or "task.execute" not in json.loads(target["capabilities"]):
                raise Denied("Assignee must have task.execute in this room")
            existing = self.db.execute("SELECT * FROM tasks WHERE room=? AND creator=? AND request_key=?",
                                       (actor["room"], actor["id"], request_key)).fetchone()
            if existing:
                if existing["assignee"] != assignee or existing["objective"] != objective:
                    raise Conflict("Idempotency key reused for a different task")
                return existing["id"]
            ident = secrets.token_hex(16)
            self.db.execute("INSERT INTO tasks(id,room,creator,request_key,assignee,objective) VALUES(?,?,?,?,?,?)",
                            (ident, actor["room"], actor["id"], request_key, assignee, objective))
            self._event(actor["room"], actor["id"], "task.assigned", task=ident, assignee=assignee)
            return ident

    def _task(self, actor, task):
        row = self.db.execute("SELECT * FROM tasks WHERE room=? AND id=?", (actor["room"], task)).fetchone()
        if row is None:
            raise Denied("Task unavailable")
        return row

    def claim(self, session, task):
        with self._transaction():
            actor = self._member(session, "task.execute")
            row = self._task(actor, task)
            if row["assignee"] != actor["id"]:
                raise Denied("Only the assignee can claim")
            if row["state"] == "running":
                return
            if row["state"] != "assigned":
                raise Conflict("Task cannot be claimed")
            self.db.execute("UPDATE tasks SET state='running' WHERE id=?", (task,))
            self._event(actor["room"], actor["id"], "task.claimed", task=task)

    def submit(self, session, task, artifact_sha256, receipt_id):
        """Store claimed evidence; no execution success or artifact verification is inferred."""
        if not isinstance(artifact_sha256, str) or len(artifact_sha256) != 64 or any(c not in "0123456789abcdef" for c in artifact_sha256):
            raise ValueError("Expected lowercase SHA-256")
        _text(receipt_id, "receipt id", 256)
        evidence = json.dumps({"artifact_sha256": artifact_sha256, "receipt_id": receipt_id,
                               "execution_verified": False}, sort_keys=True)
        with self._transaction():
            actor = self._member(session, "task.execute")
            row = self._task(actor, task)
            if row["assignee"] != actor["id"]:
                raise Denied("Only the assignee can submit")
            if row["state"] == "submitted" and row["receipt"] == evidence:
                return
            if row["state"] != "running":
                raise Conflict("Task must be running")
            self.db.execute("UPDATE tasks SET state='submitted',receipt=? WHERE id=?", (evidence, task))
            self._event(actor["room"], actor["id"], "task.evidence_submitted", task=task,
                        artifact_sha256=artifact_sha256, execution_verified=False)

    def review(self, session, task, verdict, note):
        if verdict not in {"approve_claim", "request_changes"}:
            raise ValueError("Invalid verdict")
        _text(note, "review note")
        with self._transaction():
            actor = self._member(session, "task.review")
            row = self._task(actor, task)
            if actor["id"] == row["assignee"]:
                raise Denied("Independent reviewer required")
            previous = self.db.execute("SELECT * FROM reviews WHERE task=?", (task,)).fetchone()
            if previous and previous["reviewer"] == actor["id"] and previous["verdict"] == verdict and previous["note"] == note:
                return
            if row["state"] != "submitted":
                raise Conflict("Task must have submitted evidence")
            self.db.execute("INSERT INTO reviews VALUES(?,?,?,?)", (task, actor["id"], verdict, note))
            self.db.execute("UPDATE tasks SET state=? WHERE id=?", ("reviewed" if verdict == "approve_claim" else "changes_requested", task))
            self._event(actor["room"], actor["id"], "task.reviewed", task=task, verdict=verdict,
                        execution_verified=False)

    def task(self, session, task):
        with self._transaction():
            actor = self._member(session)
            result = dict(self._task(actor, task))
            result["receipt"] = json.loads(result["receipt"]) if result["receipt"] else None
            result["execution_verified"] = False
            return result

    def reserve_call(self, session, request_key, provider):
        """Conservative call-count budget, not a monetary or token-usage ledger.

        Reserving does not invoke a provider. Reservations are not refunded implicitly.
        True means newly reserved; False means already reserved with identical inputs.
        """
        _text(request_key, "request key", 128)
        _text(provider, "provider", 128)
        with self._transaction():
            actor = self._member(session, "model.invoke")
            args = (actor["room"], actor["id"], request_key)
            previous = self.db.execute("SELECT provider FROM reservations WHERE room=? AND member=? AND request_key=?", args).fetchone()
            if previous:
                if previous["provider"] != provider:
                    raise Conflict("Reservation key reused")
                return False
            changed = self.db.execute("UPDATE rooms SET calls=calls+1 WHERE id=? AND calls<call_limit", (actor["room"],))
            if changed.rowcount != 1:
                raise BudgetExceeded("Room call budget exhausted")
            self.db.execute("INSERT INTO reservations VALUES(?,?,?,?)", args+(provider,))
            self._event(actor["room"], actor["id"], "budget.reserved", request_key=request_key, provider=provider)
            return True

    def memory(self, session, name, scope="private", value=None):
        _text(name, "memory name", 128)
        if scope not in {"private", "room"}:
            raise ValueError("Invalid memory scope")
        if value is not None:
            _text(value, "memory value", 16384)
        with self._transaction():
            capability = ("memory.write_shared" if value is not None else "memory.read_shared") if scope == "room" else None
            actor = self._member(session, capability)
            owner = actor["id"] if scope == "private" else ""
            args = (actor["room"], scope, owner, name)
            if value is not None:
                self.db.execute("INSERT INTO memories VALUES(?,?,?,?,?) ON CONFLICT(room,scope,owner,name) DO UPDATE SET value=excluded.value", args+(value,))
                self._event(actor["room"], actor["id"], "memory.written", scope=scope, name=name)
            row = self.db.execute("SELECT value FROM memories WHERE room=? AND scope=? AND owner=? AND name=?", args).fetchone()
            return row["value"] if row else None

    def audit(self, session):
        with self._transaction():
            actor = self._member(session, admin=True)
            return [dict(row) for row in self.db.execute("SELECT * FROM events WHERE room=? ORDER BY seq", (actor["room"],))]
