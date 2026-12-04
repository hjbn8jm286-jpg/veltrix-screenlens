"""V-Lens protocol adapter composed over the existing ControlStore.

Trusted-local API, not a public server. The existing collab runtime owns actual
execution, wake-up and approval. This ledger records messages and observations,
not cryptographic proof of model execution. Never place credentials in content.
"""
import hashlib
import json
import secrets
import time

from Platform.vlens_control import (APPLICATION_ID, ControlStore, Denied, Conflict,
                                    UnsupportedDatabase)

PROTOCOL = "vlens/0.0.1"
EXTENSION_VERSION = 1
MESSAGE_KINDS = frozenset({"proposal", "discussion", "task", "progress", "review", "decision", "status"})
TABLES = frozenset({"genesis_schema", "genesis_rooms", "genesis_participants", "genesis_events", "genesis_runtimes"})


class CapacityExceeded(Conflict):
    pass


def _text(value, name, maximum=1024):
    if not isinstance(value, str) or not value.strip() or len(value.encode()) > maximum:
        raise ValueError("Invalid " + name)
    return value


def _json(value, maximum=16384):
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (ValueError, TypeError) as exc:
        raise ValueError("Invalid JSON value") from exc
    if len(encoded.encode()) > maximum:
        raise CapacityExceeded("JSON byte limit exceeded")
    return encoded


def _config(value):
    if not isinstance(value, dict):
        raise ValueError("Config must be an object")
    def inspect(item):
        if isinstance(item, dict):
            for key, child in item.items():
                if not isinstance(key, str):
                    raise ValueError("Config keys must be strings")
                if key.lower().replace("-", "_") in {"token", "api_key", "apikey", "password", "secret", "private_key", "authorization"}:
                    raise ValueError("Use credential references, never credentials in config")
                inspect(child)
        elif isinstance(item, list):
            for child in item:
                inspect(child)
    inspect(value)
    return _json(value, 4096)


class RoomLedger:
    def __init__(self, path, protocol=PROTOCOL, max_events=512, max_bytes=2097152):
        if protocol != PROTOCOL:
            raise ValueError("Unsupported protocol")
        if type(max_events) is not int or not 1 <= max_events <= 10000:
            raise ValueError("Invalid event quota")
        if type(max_bytes) is not int or not 1024 <= max_bytes <= 16777216:
            raise ValueError("Invalid byte quota")
        self.max_events, self.max_bytes = max_events, max_bytes
        # Reuse all existing kind validation, session hashing/expiry, room IDs,
        # database ownership/version checks and atomic transaction locking.
        self.core = ControlStore(path)
        self.db = self.core.db
        schema = """
        CREATE TABLE genesis_schema(version INTEGER NOT NULL);
        CREATE TABLE genesis_rooms(id TEXT PRIMARY KEY REFERENCES rooms(id),title TEXT NOT NULL,
          protocol TEXT NOT NULL,stopped INTEGER NOT NULL DEFAULT 0,max_events INTEGER NOT NULL,max_bytes INTEGER NOT NULL);
        CREATE TABLE genesis_participants(id TEXT PRIMARY KEY REFERENCES members(id),
          role TEXT NOT NULL,config TEXT NOT NULL,workspace TEXT NOT NULL,memory_ref TEXT NOT NULL,joined INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE genesis_events(id TEXT PRIMARY KEY,room_id TEXT NOT NULL REFERENCES rooms(id),sequence INTEGER NOT NULL,
          participant_id TEXT NOT NULL REFERENCES members(id),kind TEXT NOT NULL,body TEXT NOT NULL,request_id TEXT NOT NULL,
          reply_to TEXT,at REAL NOT NULL,size INTEGER NOT NULL,origin TEXT NOT NULL,
          UNIQUE(room_id,sequence),UNIQUE(room_id,participant_id,origin,request_id));
        CREATE TABLE genesis_runtimes(room_id TEXT NOT NULL REFERENCES rooms(id),participant_id TEXT NOT NULL REFERENCES members(id),
          task_id TEXT NOT NULL,native_session TEXT NOT NULL,cwd TEXT NOT NULL,at REAL NOT NULL,
          PRIMARY KEY(participant_id,task_id));
        """
        try:
            with self.core._transaction():
                existing = {r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'genesis_%'")}
                if not existing:
                    for statement in schema.split(";"):
                        if statement.strip():
                            self.db.execute(statement)
                    self.db.execute("INSERT INTO genesis_schema VALUES(?)", (EXTENSION_VERSION,))
                elif existing != TABLES:
                    raise UnsupportedDatabase("Incomplete Genesis extension; no repair attempted")
                elif [r[0] for r in self.db.execute("SELECT version FROM genesis_schema")] != [EXTENSION_VERSION]:
                    raise UnsupportedDatabase("Unknown Genesis extension version")
        except BaseException:
            self.core.close()
            raise

    def close(self):
        self.core.close()

    def _admin(self, token):
        owner = self.core._member(token, admin=True)
        room = self.db.execute("SELECT * FROM genesis_rooms WHERE id=?", (owner["room"],)).fetchone()
        if room is None:
            raise Denied("Not a Genesis room")
        return room

    def _participant(self, token, allow_stopped=False):
        actor = self.core._member(token)
        p = self.db.execute("SELECT p.*,r.stopped,m.room AS room_id FROM genesis_participants p JOIN members m ON m.id=p.id JOIN genesis_rooms r ON r.id=m.room WHERE p.id=?", (actor["id"],)).fetchone()
        if p is None or (p["stopped"] and not allow_stopped):
            raise Denied("Session unavailable or room stopped")
        return p

    def create_room(self, title):
        _text(title, "title", 256)
        # Core bootstrap commits first; failed extension attachment leaves an
        # inaccessible core-only room, never a partially authorized Genesis room.
        owner = self.core.create_room(title, call_limit=0)
        with self.core._transaction():
            self.db.execute("INSERT INTO genesis_rooms(id,title,protocol,max_events,max_bytes) VALUES(?,?,?,?,?)",
                            (owner["room"], title, PROTOCOL, self.max_events, self.max_bytes))
        return {"id": owner["room"], "admin_token": owner["session"], "protocol": PROTOCOL}

    def register(self, admin_token, kind, name, config, workspace, memory_ref, role="member"):
        if role not in {"member", "host", "reviewer"}:
            raise ValueError("Unknown meeting role")
        _text(workspace, "workspace", 2048)
        _text(memory_ref, "memory reference", 2048)
        encoded = _config(config)
        with self.core._transaction():
            room = self._admin(admin_token)
            if room["stopped"]:
                raise Denied("Room stopped")
            if self.db.execute("SELECT count(*) FROM genesis_participants p JOIN members m ON m.id=p.id WHERE m.room=?", (room["id"],)).fetchone()[0] >= 32:
                raise CapacityExceeded("Participant limit reached")
            # Meeting roles never grant core administration or tool capabilities.
            member = self.core._new_member(room["id"], kind, "member", name, (), 86400)
            self.db.execute("INSERT INTO genesis_participants(id,role,config,workspace,memory_ref) VALUES(?,?,?,?,?)",
                            (member["id"], role, encoded, workspace, memory_ref))
            self.core._event(room["id"], member["id"], "genesis.registered", participant_kind=kind, meeting_role=role)
            return {"id": member["id"], "token": member["session"], "room_id": room["id"], "kind": kind, "role": role}

    @staticmethod
    def _decode(row):
        event = dict(row)
        event["body"] = json.loads(event["body"])
        return event

    def _emit(self, room_id, participant_id, kind, body, request_id, reply_to=None, origin="host"):
        if kind not in MESSAGE_KINDS:
            raise ValueError("Unknown message kind")
        _text(request_id, "request id", 128)
        encoded = _json(body)
        previous = self.db.execute("SELECT * FROM genesis_events WHERE room_id=? AND participant_id=? AND origin=? AND request_id=?",
                                   (room_id, participant_id, origin, request_id)).fetchone()
        if previous:
            if (previous["kind"], previous["body"], previous["reply_to"]) != (kind, encoded, reply_to):
                raise Conflict("Request ID reused with different payload")
            return self._decode(previous)
        if reply_to is not None and not self.db.execute("SELECT 1 FROM genesis_events WHERE id=? AND room_id=?", (reply_to, room_id)).fetchone():
            raise Denied("Reply target is not in this room")
        quota = self.db.execute("SELECT * FROM genesis_rooms WHERE id=?", (room_id,)).fetchone()
        stats = self.db.execute("SELECT count(*),coalesce(sum(size),0),coalesce(max(sequence),0) FROM genesis_events WHERE room_id=?", (room_id,)).fetchone()
        size = len(encoded.encode()) + len(request_id.encode()) + 256
        if stats[0] >= quota["max_events"] or stats[1] + size > quota["max_bytes"]:
            raise CapacityExceeded("Room event quota exceeded")
        ident = secrets.token_hex(16)
        self.db.execute("INSERT INTO genesis_events VALUES(?,?,?,?,?,?,?,?,?,?,?)", (ident, room_id, stats[2]+1, participant_id, kind, encoded, request_id, reply_to, time.time(), size, origin))
        return self._decode(self.db.execute("SELECT * FROM genesis_events WHERE id=?", (ident,)).fetchone())

    def join(self, token):
        with self.core._transaction():
            p = self._participant(token)
            if p["joined"]:
                return {"id": p["id"], "joined": True}
            self._emit(p["room_id"], p["id"], "status", {"joined": True}, "join-"+secrets.token_hex(8))
            self.db.execute("UPDATE genesis_participants SET joined=1 WHERE id=?", (p["id"],))
            return {"id": p["id"], "joined": True}

    def leave(self, token):
        with self.core._transaction():
            p = self._participant(token, allow_stopped=True)
            self.db.execute("UPDATE genesis_participants SET joined=0 WHERE id=?", (p["id"],))
            if p["joined"]:
                try:
                    self._emit(p["room_id"], p["id"], "status", {"joined": False}, "leave-"+secrets.token_hex(8))
                except CapacityExceeded:
                    pass
            return {"id": p["id"], "joined": False}

    def publish(self, token, kind, body, request_id, reply_to=None):
        with self.core._transaction():
            p = self._participant(token)
            if not p["joined"]:
                raise Denied("Join the room before publishing")
            return self._emit(p["room_id"], p["id"], kind, body, request_id, reply_to, origin="participant")

    def events(self, admin_token):
        with self.core._transaction():
            room = self._admin(admin_token)
            return [self._decode(r) for r in self.db.execute("SELECT * FROM genesis_events WHERE room_id=? ORDER BY sequence", (room["id"],))]

    def bind_runtime(self, admin_token, participant_id, task_id, native_session, cwd):
        for value, name, maximum in [(task_id, "task id", 128), (native_session, "native session", 256), (cwd, "cwd", 2048)]:
            _text(value, name, maximum)
        with self.core._transaction():
            room = self._admin(admin_token)
            p = self.db.execute("SELECT p.id FROM genesis_participants p JOIN members m ON m.id=p.id WHERE m.room=? AND p.id=?", (room["id"], participant_id)).fetchone()
            if p is None:
                raise Denied("Participant not in this room")
            previous = self.db.execute("SELECT * FROM genesis_runtimes WHERE participant_id=? AND task_id=?", (participant_id, task_id)).fetchone()
            if previous:
                if (previous["native_session"], previous["cwd"]) != (native_session, cwd):
                    raise Conflict("Runtime evidence changed")
            else:
                self._emit(room["id"], participant_id, "status", {"task_id": task_id, "native_session": native_session, "cwd": cwd, "adapter_observation": True, "execution_verified": False}, "runtime-"+hashlib.sha256(task_id.encode()).hexdigest())
                self.db.execute("INSERT INTO genesis_runtimes VALUES(?,?,?,?,?,?)", (room["id"], participant_id, task_id, native_session, cwd, time.time()))
            return {"task_id": task_id, "native_session": native_session, "cwd": cwd, "execution_verified": False}

    def stop(self, admin_token):
        with self.core._transaction():
            room = self._admin(admin_token)
            self.db.execute("UPDATE genesis_rooms SET stopped=1 WHERE id=?", (room["id"],))
            return {"id": room["id"], "stopped": True, "external_tasks_cancelled": False}

    def state(self, admin_token):
        with self.core._transaction():
            room = self._admin(admin_token)
            members = []
            for row in self.db.execute("SELECT p.id,m.kind,m.name,p.role,p.config,p.workspace,p.memory_ref,p.joined FROM genesis_participants p JOIN members m ON m.id=p.id WHERE m.room=? ORDER BY p.id", (room["id"],)):
                member = dict(row)
                member["config"] = json.loads(member["config"])
                members.append(member)
            return {"id": room["id"], "title": room["title"], "protocol": room["protocol"], "stopped": bool(room["stopped"]), "participants": members}
