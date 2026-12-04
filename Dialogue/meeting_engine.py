"""V-Lens Dialogue 0.0.2 meeting state machine composed over Platform.ControlStore.

Implements Dialogue 0.0.2 sections 3, 4, 5:
- Independent human / agent / application principals with HMAC challenge-response auth.
- Hard anti-impersonation guard: rejects simulating multiple agents via one model/session.
- Presence & heartbeat, disconnect detection, incremental reconnect replay, restart recovery.
- Floor control: raise hand, barge-in interrupt, ask question, designate speaker, invitations,
  breakout rooms, away-execution & return submission, independent verification (reviewer != executor).
"""
import hashlib
import hmac
import json
import secrets
import time

from Platform.vlens_control import ControlStore, Conflict, Denied, UnsupportedDatabase
from . import PROTOCOL_VERSION

DIALOGUE_SCHEMA_VERSION = 2
DIALOGUE_TABLES = frozenset({
    "dialogue_schema",
    "dialogue_rooms",
    "dialogue_participants",
    "dialogue_invitations",
    "dialogue_agenda",
    "dialogue_hands",
    "dialogue_questions",
    "dialogue_breakouts",
    "dialogue_tasks",
    "dialogue_events",
})
PRESENCE_STATES = frozenset({
    "registered", "online", "speaking", "hand_raised",
    "away_executing", "disconnected", "removed",
})


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _json(value, maximum=16384):
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(raw.encode("utf-8")) > maximum:
        raise Conflict("JSON payload exceeds quota")
    return raw


class DialogueEngine:
    """Persistent multi-channel meeting state machine backed by SQLite + Platform.ControlStore."""

    def __init__(self, db_path, max_events=4096, max_bytes=8 * 1024 * 1024):
        self.core = ControlStore(db_path)
        self.db = self.core.db
        self.max_events = int(max_events)
        self.max_bytes = int(max_bytes)
        schema = """
        CREATE TABLE dialogue_schema(version INTEGER NOT NULL);
        CREATE TABLE dialogue_rooms(
          id TEXT PRIMARY KEY REFERENCES rooms(id),
          title TEXT NOT NULL,
          protocol TEXT NOT NULL,
          require_distinct_adapters INTEGER NOT NULL DEFAULT 1,
          current_speaker TEXT,
          designated_next TEXT,
          stopped INTEGER NOT NULL DEFAULT 0,
          max_events INTEGER NOT NULL,
          max_bytes INTEGER NOT NULL
        );
        CREATE TABLE dialogue_participants(
          id TEXT PRIMARY KEY REFERENCES members(id),
          room_id TEXT NOT NULL REFERENCES rooms(id),
          kind TEXT NOT NULL,
          name TEXT NOT NULL,
          adapter TEXT NOT NULL,
          model_id TEXT NOT NULL,
          native_session TEXT NOT NULL,
          voice_profile TEXT NOT NULL,
          tool_permissions TEXT NOT NULL,
          memory_namespace TEXT NOT NULL,
          secret_hash TEXT NOT NULL,
          challenge_nonce TEXT,
          authenticated INTEGER NOT NULL DEFAULT 0,
          presence TEXT NOT NULL DEFAULT 'registered',
          last_heartbeat REAL NOT NULL,
          last_seq INTEGER NOT NULL DEFAULT 0,
          current_task_id TEXT
        );
        CREATE TABLE dialogue_invitations(
          code_hash TEXT PRIMARY KEY,
          room_id TEXT NOT NULL REFERENCES rooms(id),
          kind TEXT NOT NULL,
          role TEXT NOT NULL,
          capabilities TEXT NOT NULL,
          expires_at REAL NOT NULL,
          used INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE dialogue_agenda(
          id TEXT PRIMARY KEY,
          room_id TEXT NOT NULL REFERENCES rooms(id),
          position INTEGER NOT NULL,
          title TEXT NOT NULL,
          topic TEXT NOT NULL,
          owner_id TEXT,
          status TEXT NOT NULL DEFAULT 'pending',
          created_at REAL NOT NULL
        );
        CREATE TABLE dialogue_hands(
          room_id TEXT NOT NULL REFERENCES rooms(id),
          participant_id TEXT NOT NULL REFERENCES members(id),
          priority INTEGER NOT NULL DEFAULT 0,
          reason TEXT NOT NULL,
          raised_at REAL NOT NULL,
          PRIMARY KEY(room_id, participant_id)
        );
        CREATE TABLE dialogue_questions(
          id TEXT PRIMARY KEY,
          room_id TEXT NOT NULL REFERENCES rooms(id),
          asker_id TEXT NOT NULL REFERENCES members(id),
          target_id TEXT,
          text TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'open',
          answer_event_id TEXT,
          created_at REAL NOT NULL
        );
        CREATE TABLE dialogue_breakouts(
          id TEXT PRIMARY KEY,
          room_id TEXT NOT NULL REFERENCES rooms(id),
          title TEXT NOT NULL,
          member_ids TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'open',
          summary TEXT NOT NULL DEFAULT '',
          created_at REAL NOT NULL
        );
        CREATE TABLE dialogue_tasks(
          id TEXT PRIMARY KEY,
          room_id TEXT NOT NULL REFERENCES rooms(id),
          creator_id TEXT NOT NULL REFERENCES members(id),
          assignee_id TEXT NOT NULL REFERENCES members(id),
          parent_task_id TEXT,
          objective TEXT NOT NULL,
          state TEXT NOT NULL DEFAULT 'delegated',
          receipt TEXT,
          artifact_sha256 TEXT,
          reviewer_id TEXT,
          verdict TEXT,
          review_note TEXT,
          updated_at REAL NOT NULL
        );
        CREATE TABLE dialogue_events(
          id TEXT PRIMARY KEY,
          room_id TEXT NOT NULL REFERENCES rooms(id),
          seq INTEGER NOT NULL,
          channel TEXT NOT NULL,
          participant_id TEXT NOT NULL,
          kind TEXT NOT NULL,
          body TEXT NOT NULL,
          request_id TEXT NOT NULL,
          reply_to TEXT,
          breakout_id TEXT,
          at REAL NOT NULL,
          size INTEGER NOT NULL,
          UNIQUE(room_id, seq),
          UNIQUE(room_id, participant_id, channel, request_id)
        );
        """
        try:
            with self.core._transaction():
                existing = {
                    r[0] for r in self.db.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'dialogue_%'"
                    )
                }
                if not existing:
                    for stmt in schema.split(";"):
                        if stmt.strip():
                            self.db.execute(stmt)
                    self.db.execute("INSERT INTO dialogue_schema VALUES(?)", (DIALOGUE_SCHEMA_VERSION,))
                elif existing != DIALOGUE_TABLES:
                    raise UnsupportedDatabase("Incomplete Dialogue 0.0.2 schema; refusing partial database")
                elif [r[0] for r in self.db.execute("SELECT version FROM dialogue_schema")] != [DIALOGUE_SCHEMA_VERSION]:
                    raise UnsupportedDatabase("Unsupported Dialogue schema version")
        except BaseException:
            self.core.close()
            raise

    def close(self):
        self.core.close()

    # ------------------------------------------------------------------
    # Room & identity management
    # ------------------------------------------------------------------
    def create_room(self, title, host_name="Human Host", require_distinct_adapters=True, call_limit=200):
        if not isinstance(title, str) or not title.strip():
            raise ValueError("Room title required")
        owner = self.core.create_room(host_name, call_limit=call_limit)
        host_secret = secrets.token_urlsafe(24)
        with self.core._transaction():
            self.db.execute(
                "INSERT INTO dialogue_rooms(id,title,protocol,require_distinct_adapters,max_events,max_bytes) "
                "VALUES(?,?,?,?,?,?)",
                (owner["room"], title.strip(), PROTOCOL_VERSION, int(bool(require_distinct_adapters)),
                 self.max_events, self.max_bytes),
            )
            self.db.execute(
                "INSERT INTO dialogue_participants(id,room_id,kind,name,adapter,model_id,native_session,"
                "voice_profile,tool_permissions,memory_namespace,secret_hash,authenticated,presence,last_heartbeat) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,1,'online',?)",
                (owner["id"], owner["room"], "human", host_name, "human-mic", "human",
                 "human-" + owner["id"][:8], _json({"profile_id": "human-live", "voice": "human"}),
                 _json(["*"]), f"mem:human:{owner['id']}", _digest(host_secret), time.time()),
            )
            self._emit(owner["room"], "V-Text", owner["id"], "status",
                       {"event": "room.created", "title": title.strip(), "protocol": PROTOCOL_VERSION},
                       "room-create")
        return {
            "room_id": owner["room"],
            "host_id": owner["id"],
            "admin_token": owner["session"],
            "host_secret": host_secret,
            "protocol": PROTOCOL_VERSION,
        }

    def _room_by_admin(self, admin_token):
        admin = self.core._member(admin_token, admin=True)
        room = self.db.execute("SELECT * FROM dialogue_rooms WHERE id=?", (admin["room"],)).fetchone()
        if room is None:
            raise Denied("Not a Dialogue room")
        return admin, room

    def _participant_by_token(self, token, allow_stopped=False, require_auth=True):
        m = self.core._member(token)
        row = self.db.execute(
            "SELECT p.*, r.stopped, r.require_distinct_adapters, r.current_speaker, r.designated_next "
            "FROM dialogue_participants p JOIN dialogue_rooms r ON r.id=p.room_id WHERE p.id=?",
            (m["id"],),
        ).fetchone()
        if row is None:
            raise Denied("Unknown Dialogue participant")
        if row["stopped"] and not allow_stopped:
            raise Denied("Meeting room is stopped")
        if row["presence"] == "removed":
            raise Denied("Participant was removed")
        if require_auth and not row["authenticated"]:
            raise Denied("Participant has not completed challenge-response authentication")
        return row

    def create_invitation(self, admin_token, kind, capabilities=(), ttl_seconds=600):
        if kind not in {"human", "agent", "application"}:
            raise ValueError("Invalid principal kind")
        if not 10 <= int(ttl_seconds) <= 86400:
            raise ValueError("Invalid invitation TTL")
        code = "VLENS-" + secrets.token_hex(6).upper()
        with self.core._transaction():
            admin, room = self._room_by_admin(admin_token)
            if room["stopped"]:
                raise Denied("Room stopped")
            expires = time.time() + int(ttl_seconds)
            self.db.execute(
                "INSERT INTO dialogue_invitations(code_hash,room_id,kind,role,capabilities,expires_at) "
                "VALUES(?,?,?,?,?,?)",
                (_digest(code), room["id"], kind, "member", _json(sorted(set(capabilities))), expires),
            )
            self._emit(room["id"], "V-Text", admin["id"], "status",
                       {"event": "invite.created", "kind": kind, "expires_at": expires},
                       "invite-" + secrets.token_hex(6))
        return {"code": code, "room_id": room["id"], "kind": kind, "expires_at": expires}

    def register_participant(self, admin_token, kind, name, adapter, model_id, native_session,
                             voice_profile, tool_permissions, memory_namespace,
                             capabilities=("task.assign", "task.execute", "task.review", "model.invoke",
                                           "memory.read_shared", "memory.write_shared"),
                             invite_code=None):
        """Register an independent participant with strict anti-impersonation enforcement."""
        if kind not in {"human", "agent", "application"}:
            raise ValueError("Invalid principal kind")
        if not all(isinstance(v, str) and v.strip() for v in (name, adapter, model_id, native_session, memory_namespace)):
            raise ValueError("Participant identity fields must be non-empty strings")
        if not isinstance(voice_profile, dict) or not voice_profile.get("profile_id"):
            raise ValueError("voice_profile must include a profile_id")
        if not isinstance(tool_permissions, (list, tuple, set)):
            raise ValueError("tool_permissions must be a collection")

        shared_secret = secrets.token_urlsafe(24)
        with self.core._transaction():
            admin, room = self._room_by_admin(admin_token)
            if room["stopped"]:
                raise Denied("Room stopped")

            if invite_code is not None:
                inv = self.db.execute(
                    "SELECT * FROM dialogue_invitations WHERE code_hash=? AND room_id=? AND used=0 AND expires_at>?",
                    (_digest(invite_code), room["id"], time.time()),
                ).fetchone()
                if inv is None or inv["kind"] != kind:
                    raise Denied("Invalid, expired, or mismatched invitation code")
                self.db.execute("UPDATE dialogue_invitations SET used=1 WHERE code_hash=?", (inv["code_hash"],))
                capabilities = tuple(json.loads(inv["capabilities"])) or capabilities

            # Hard anti-impersonation for Agent and application Entity principals.
            if kind in {"agent", "application"}:
                existing_peers = self.db.execute(
                    "SELECT * FROM dialogue_participants WHERE room_id=? AND kind=? AND presence!='removed'",
                    (room["id"], kind),
                ).fetchall()
                for other in existing_peers:
                    if other["native_session"] == native_session:
                        self.core._event(room["id"], admin["id"], "security.impersonation_blocked",
                                         reason="duplicate_native_session", name=name)
                        raise Denied(f"Refused: {kind} native_session duplicates an existing {kind}")
                    if other["memory_namespace"] == memory_namespace:
                        self.core._event(room["id"], admin["id"], "security.impersonation_blocked",
                                         reason="shared_memory_namespace", name=name)
                        raise Denied(f"Refused: each {kind} must have an isolated memory_namespace")
                    other_voice = json.loads(other["voice_profile"]).get("profile_id")
                    if other_voice == voice_profile.get("profile_id"):
                        raise Denied(f"Refused: each {kind} must have a distinct voice_profile")
                    if room["require_distinct_adapters"] and other["adapter"] == adapter:
                        self.core._event(room["id"], admin["id"], "security.impersonation_blocked",
                                         reason="single_adapter_impersonation", adapter=adapter, name=name)
                        raise Denied(
                            f"Refused: require_distinct_adapters=True forbids simulating multiple {kind}s "
                            f"with the same adapter '{adapter}'"
                        )

            member = self.core._new_member(room["id"], kind, "member", name, capabilities, 86400)
            nonce = secrets.token_hex(16)
            self.db.execute(
                "INSERT INTO dialogue_participants(id,room_id,kind,name,adapter,model_id,native_session,"
                "voice_profile,tool_permissions,memory_namespace,secret_hash,challenge_nonce,authenticated,"
                "presence,last_heartbeat) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,0,'registered',?)",
                (member["id"], room["id"], kind, name.strip(), adapter.strip(), model_id.strip(),
                 native_session.strip(), _json(voice_profile), _json(sorted(set(tool_permissions))),
                 memory_namespace.strip(), _digest(shared_secret), nonce, time.time()),
            )
            self._emit(room["id"], "V-Text", admin["id"], "status", {
                "event": "participant.registered",
                "participant_id": member["id"],
                "kind": kind,
                "name": name.strip(),
                "adapter": adapter.strip(),
                "model_id": model_id.strip(),
                "voice_profile": voice_profile,
            }, "reg-" + member["id"][:12])
        return {
            "id": member["id"],
            "room_id": room["id"],
            "token": member["session"],
            "secret": shared_secret,
            "challenge_nonce": nonce,
            "kind": kind,
            "adapter": adapter.strip(),
            "voice_profile": voice_profile,
        }

    def authenticate(self, token, challenge_response_hex):
        """Complete HMAC-SHA256 challenge-response handshake to become online."""
        with self.core._transaction():
            p = self._participant_by_token(token, require_auth=False)
            nonce = p["challenge_nonce"] or ""
            expected = hmac.new(p["secret_hash"].encode("utf-8"), nonce.encode("utf-8"), hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected, str(challenge_response_hex)):
                raise Denied("Challenge-response authentication failed")
            now = time.time()
            self.db.execute(
                "UPDATE dialogue_participants SET authenticated=1, presence='online', last_heartbeat=? WHERE id=?",
                (now, p["id"]),
            )
            self._emit(p["room_id"], "V-Text", p["id"], "status",
                       {"event": "participant.online", "kind": p["kind"], "adapter": p["adapter"]},
                       "auth-" + p["id"][:12])
            return {"id": p["id"], "presence": "online", "authenticated": True}

    @staticmethod
    def compute_handshake(secret, challenge_nonce):
        secret_hash = _digest(secret)
        return hmac.new(secret_hash.encode("utf-8"), challenge_nonce.encode("utf-8"), hashlib.sha256).hexdigest()

    def heartbeat(self, token):
        with self.core._transaction():
            p = self._participant_by_token(token)
            now = time.time()
            new_presence = "online" if p["presence"] == "disconnected" else p["presence"]
            self.db.execute(
                "UPDATE dialogue_participants SET last_heartbeat=?, presence=? WHERE id=?",
                (now, new_presence, p["id"]),
            )
            return {"id": p["id"], "presence": new_presence, "last_heartbeat": now}

    def detect_disconnects(self, admin_token, timeout_seconds=30.0):
        """Mark silent participants as disconnected without stopping the room."""
        cutoff = time.time() - float(timeout_seconds)
        disconnected = []
        with self.core._transaction():
            admin, room = self._room_by_admin(admin_token)
            rows = self.db.execute(
                "SELECT * FROM dialogue_participants WHERE room_id=? AND authenticated=1 AND id!=? "
                "AND presence IN ('online','speaking','hand_raised') AND last_heartbeat < ?",
                (room["id"], admin["id"], cutoff),
            ).fetchall()
            for r in rows:
                self.db.execute("UPDATE dialogue_participants SET presence='disconnected' WHERE id=?", (r["id"],))
                if room["current_speaker"] == r["id"]:
                    self.db.execute("UPDATE dialogue_rooms SET current_speaker=NULL WHERE id=?", (room["id"],))
                self._emit(room["id"], "V-Text", admin["id"], "status",
                           {"event": "participant.disconnected", "participant_id": r["id"]},
                           f"disc-{r['id'][:8]}-{int(time.time()*1000)}")
                disconnected.append(r["id"])
        return disconnected

    def reconnect(self, token, last_seen_seq=0):
        """Reconnect participant and return only incremental events after last_seen_seq."""
        with self.core._transaction():
            p = self._participant_by_token(token)
            now = time.time()
            self.db.execute(
                "UPDATE dialogue_participants SET presence='online', last_heartbeat=? WHERE id=?",
                (now, p["id"]),
            )
            missed = self._events_since(p["room_id"], int(last_seen_seq), limit=200)
            self._emit(p["room_id"], "V-Text", p["id"], "status",
                       {"event": "participant.reconnected", "since_seq": int(last_seen_seq), "replayed": len(missed)},
                       f"reconn-{p['id'][:8]}-{int(now*1000)}")
            return {"id": p["id"], "presence": "online", "missed_events": missed}

    def remove_participant(self, admin_token, participant_id):
        with self.core._transaction():
            admin, room = self._room_by_admin(admin_token)
            # Inline the core revoke semantics: ControlStore.revoke opens its own transaction,
            # which cannot nest inside this one. Same checks, same audit event, one atomic unit.
            target = self.db.execute("SELECT * FROM members WHERE room=? AND id=?",
                                     (room["id"], participant_id)).fetchone()
            if target is None or participant_id == admin["id"]:
                raise Denied("Unknown member or self-removal")
            self.db.execute("UPDATE members SET revoked=1 WHERE id=?", (participant_id,))
            self.core._event(room["id"], admin["id"], "member.revoked", member=participant_id)
            self.db.execute("UPDATE dialogue_participants SET presence='removed' WHERE id=?", (participant_id,))
            self.db.execute("DELETE FROM dialogue_hands WHERE room_id=? AND participant_id=?",
                            (room["id"], participant_id))
            if room["current_speaker"] == participant_id:
                self.db.execute("UPDATE dialogue_rooms SET current_speaker=NULL WHERE id=?", (room["id"],))
            self._emit(room["id"], "V-Text", admin["id"], "status",
                       {"event": "participant.removed", "participant_id": participant_id},
                       "rm-" + participant_id[:12])
        return {"removed": participant_id}

    # ------------------------------------------------------------------
    # Agenda, floor control, raise hand, interrupt, questions, breakouts
    # ------------------------------------------------------------------
    def add_agenda(self, admin_token, title, topic="general", owner_id=None):
        with self.core._transaction():
            admin, room = self._room_by_admin(admin_token)
            pos = self.db.execute("SELECT coalesce(max(position),0)+1 FROM dialogue_agenda WHERE room_id=?",
                                  (room["id"],)).fetchone()[0]
            aid = "ag-" + secrets.token_hex(6)
            self.db.execute(
                "INSERT INTO dialogue_agenda(id,room_id,position,title,topic,owner_id,status,created_at) "
                "VALUES(?,?,?,?,?,?,'pending',?)",
                (aid, room["id"], pos, title.strip(), topic.strip(), owner_id, time.time()),
            )
            self._emit(room["id"], "V-Text", admin["id"], "agenda",
                       {"action": "added", "agenda_id": aid, "title": title.strip(), "topic": topic.strip()},
                       "ag-add-" + aid)
            return {"id": aid, "position": pos, "title": title.strip(), "topic": topic.strip(), "status": "pending"}

    def set_agenda_status(self, admin_token, agenda_id, status):
        if status not in {"pending", "active", "completed", "deferred"}:
            raise ValueError("Invalid agenda status")
        with self.core._transaction():
            admin, room = self._room_by_admin(admin_token)
            cur = self.db.execute("SELECT * FROM dialogue_agenda WHERE id=? AND room_id=?",
                                  (agenda_id, room["id"])).fetchone()
            if cur is None:
                raise Denied("Agenda item not found in room")
            if status == "active":
                self.db.execute("UPDATE dialogue_agenda SET status='pending' WHERE room_id=? AND status='active'",
                                (room["id"],))
            self.db.execute("UPDATE dialogue_agenda SET status=? WHERE id=?", (status, agenda_id))
            self._emit(room["id"], "V-Text", admin["id"], "agenda",
                       {"action": "status", "agenda_id": agenda_id, "status": status},
                       f"ag-{agenda_id}-{status}-{int(time.time()*1000)}")
            return {"id": agenda_id, "status": status}

    def raise_hand(self, token, reason, priority=0):
        with self.core._transaction():
            p = self._participant_by_token(token)
            now = time.time()
            self.db.execute(
                "INSERT OR REPLACE INTO dialogue_hands(room_id,participant_id,priority,reason,raised_at) "
                "VALUES(?,?,?,?,?)",
                (p["room_id"], p["id"], int(priority), reason.strip()[:256], now),
            )
            if p["presence"] == "online":
                self.db.execute("UPDATE dialogue_participants SET presence='hand_raised' WHERE id=?", (p["id"],))
            ev = self._emit(p["room_id"], "V-Text", p["id"], "status",
                            {"event": "hand.raised", "reason": reason.strip()[:256], "priority": int(priority)},
                            f"hand-up-{p['id'][:8]}-{int(now*1000)}")
            return ev

    def lower_hand(self, token):
        with self.core._transaction():
            p = self._participant_by_token(token)
            self.db.execute("DELETE FROM dialogue_hands WHERE room_id=? AND participant_id=?",
                            (p["room_id"], p["id"]))
            if p["presence"] == "hand_raised":
                self.db.execute("UPDATE dialogue_participants SET presence='online' WHERE id=?", (p["id"],))
            return {"participant_id": p["id"], "hand_raised": False}

    def designate_speaker(self, admin_token, participant_id):
        with self.core._transaction():
            admin, room = self._room_by_admin(admin_token)
            target = self.db.execute(
                "SELECT * FROM dialogue_participants WHERE id=? AND room_id=? AND presence!='removed'",
                (participant_id, room["id"]),
            ).fetchone()
            if target is None:
                raise Denied("Target participant not in room")
            self.db.execute("UPDATE dialogue_rooms SET designated_next=? WHERE id=?",
                            (participant_id, room["id"]))
            ev = self._emit(room["id"], "V-Text", admin["id"], "status",
                            {"event": "speaker.designated", "target_id": participant_id},
                            f"desig-{participant_id[:8]}-{int(time.time()*1000)}")
            return ev

    def grant_floor(self, admin_token, participant_id=None):
        """Grant floor to designated speaker, specified participant, or highest-priority raised hand."""
        with self.core._transaction():
            admin, room = self._room_by_admin(admin_token)
            chosen = participant_id or room["designated_next"]
            if chosen is None:
                hand = self.db.execute(
                    "SELECT participant_id FROM dialogue_hands WHERE room_id=? "
                    "ORDER BY priority DESC, raised_at ASC LIMIT 1",
                    (room["id"],),
                ).fetchone()
                chosen = hand["participant_id"] if hand else None
            if chosen is None:
                return None
            prev = room["current_speaker"]
            if prev and prev != chosen:
                self.db.execute(
                    "UPDATE dialogue_participants SET presence='online' WHERE id=? AND presence='speaking'",
                    (prev,),
                )
            self.db.execute(
                "UPDATE dialogue_rooms SET current_speaker=?, designated_next=NULL WHERE id=?",
                (chosen, room["id"]),
            )
            self.db.execute("DELETE FROM dialogue_hands WHERE room_id=? AND participant_id=?", (room["id"], chosen))
            self.db.execute("UPDATE dialogue_participants SET presence='speaking' WHERE id=?", (chosen,))
            ev = self._emit(room["id"], "V-Voice", admin["id"], "status",
                            {"event": "floor.granted", "speaker_id": chosen, "previous_speaker": prev},
                            f"floor-{chosen[:8]}-{int(time.time()*1000)}")
            return ev

    def interrupt_speaker(self, token, reason="barge_in", message=""):
        """Preempt the active speaker (humans always preempt agents; agents preempt lower priority)."""
        with self.core._transaction():
            p = self._participant_by_token(token)
            prev = p["current_speaker"]
            if prev and prev != p["id"]:
                prev_row = self.db.execute("SELECT kind FROM dialogue_participants WHERE id=?", (prev,)).fetchone()
                if prev_row and prev_row["kind"] == "human" and p["kind"] != "human":
                    raise Denied("Agent cannot forcibly interrupt an active human speaker; raise hand instead")
                self.db.execute(
                    "UPDATE dialogue_participants SET presence='online' WHERE id=? AND presence='speaking'",
                    (prev,),
                )
            self.db.execute("UPDATE dialogue_rooms SET current_speaker=? WHERE id=?", (p["id"], p["room_id"]))
            self.db.execute("UPDATE dialogue_participants SET presence='speaking' WHERE id=?", (p["id"],))
            ev = self._emit(
                p["room_id"], "V-Voice", p["id"], "interrupt",
                {"interrupted_speaker": prev, "reason": reason, "message": message[:512]},
                f"intr-{p['id'][:8]}-{int(time.time()*1000)}",
            )
            return ev

    def ask_question(self, token, text, target_id=None, request_id=None):
        with self.core._transaction():
            p = self._participant_by_token(token)
            qid = "q-" + secrets.token_hex(6)
            self.db.execute(
                "INSERT INTO dialogue_questions(id,room_id,asker_id,target_id,text,status,created_at) "
                "VALUES(?,?,?,?,?,'open',?)",
                (qid, p["room_id"], p["id"], target_id, text.strip()[:1024], time.time()),
            )
            ev = self._emit(
                p["room_id"], "V-Text", p["id"], "question",
                {"question_id": qid, "target_id": target_id, "text": text.strip()[:1024]},
                request_id or ("ask-" + qid),
            )
            return {"question_id": qid, "event": ev}

    def answer_question(self, token, question_id, answer_text, request_id=None):
        with self.core._transaction():
            p = self._participant_by_token(token)
            q = self.db.execute(
                "SELECT * FROM dialogue_questions WHERE id=? AND room_id=?",
                (question_id, p["room_id"]),
            ).fetchone()
            if q is None:
                raise Denied("Question not found in room")
            ev = self._emit(
                p["room_id"], "V-Text", p["id"], "answer",
                {"question_id": question_id, "text": answer_text.strip()[:2048]},
                request_id or ("ans-" + question_id),
            )
            self.db.execute(
                "UPDATE dialogue_questions SET status='answered', answer_event_id=? WHERE id=?",
                (ev["id"], question_id),
            )
            return ev

    def create_breakout(self, admin_token, title, member_ids):
        with self.core._transaction():
            admin, room = self._room_by_admin(admin_token)
            valid = {
                r[0] for r in self.db.execute(
                    "SELECT id FROM dialogue_participants WHERE room_id=? AND presence!='removed'",
                    (room["id"],),
                )
            }
            members = sorted(set(member_ids))
            if not members or not set(members) <= valid:
                raise Denied("Breakout members must belong to the room")
            bid = "brk-" + secrets.token_hex(6)
            self.db.execute(
                "INSERT INTO dialogue_breakouts(id,room_id,title,member_ids,status,created_at) "
                "VALUES(?,?,?,?,'open',?)",
                (bid, room["id"], title.strip(), _json(members), time.time()),
            )
            self._emit(room["id"], "V-Text", admin["id"], "breakout",
                       {"action": "created", "breakout_id": bid, "title": title.strip(), "members": members},
                       "brk-create-" + bid)
            return {"id": bid, "title": title.strip(), "members": members, "status": "open"}

    def publish_breakout(self, token, breakout_id, text, request_id=None):
        with self.core._transaction():
            p = self._participant_by_token(token)
            b = self.db.execute(
                "SELECT * FROM dialogue_breakouts WHERE id=? AND room_id=? AND status='open'",
                (breakout_id, p["room_id"]),
            ).fetchone()
            if b is None or p["id"] not in json.loads(b["member_ids"]):
                raise Denied("Not a member of this open breakout room")
            return self._emit(
                p["room_id"], "V-Text", p["id"], "breakout",
                {"action": "message", "breakout_id": breakout_id, "text": text.strip()[:2048]},
                request_id or f"brk-msg-{secrets.token_hex(6)}",
                breakout_id=breakout_id,
            )

    def close_breakout(self, admin_token, breakout_id, summary):
        with self.core._transaction():
            admin, room = self._room_by_admin(admin_token)
            b = self.db.execute(
                "SELECT * FROM dialogue_breakouts WHERE id=? AND room_id=? AND status='open'",
                (breakout_id, room["id"]),
            ).fetchone()
            if b is None:
                raise Denied("Open breakout not found")
            self.db.execute("UPDATE dialogue_breakouts SET status='closed', summary=? WHERE id=?",
                            (summary.strip()[:2048], breakout_id))
            return self._emit(
                room["id"], "V-Text", admin["id"], "breakout",
                {"action": "closed", "breakout_id": breakout_id, "summary": summary.strip()[:2048]},
                "brk-close-" + breakout_id,
            )

    # ------------------------------------------------------------------
    # Away execution, return submission & independent verification
    # ------------------------------------------------------------------
    def delegate_task(self, token, assignee_id, objective, parent_task_id=None, request_id=None):
        with self.core._transaction():
            creator = self._participant_by_token(token)
            assignee = self.db.execute(
                "SELECT * FROM dialogue_participants WHERE id=? AND room_id=? AND presence!='removed'",
                (assignee_id, creator["room_id"]),
            ).fetchone()
            if assignee is None:
                raise Denied("Assignee not in room")
            tid = "tsk-" + secrets.token_hex(6)
            self.db.execute(
                "INSERT INTO dialogue_tasks(id,room_id,creator_id,assignee_id,parent_task_id,objective,state,updated_at) "
                "VALUES(?,?,?,?,?,?,'delegated',?)",
                (tid, creator["room_id"], creator["id"], assignee_id, parent_task_id, objective.strip()[:2048], time.time()),
            )
            self._emit(
                creator["room_id"], "V-Action", creator["id"], "task.delegated",
                {"task_id": tid, "assignee_id": assignee_id, "objective": objective.strip()[:2048],
                 "parent_task_id": parent_task_id},
                request_id or ("del-" + tid),
            )
            return {"task_id": tid, "assignee_id": assignee_id, "state": "delegated"}

    def depart_for_task(self, token, task_id):
        """Temporarily leave the main floor to execute a delegated task."""
        with self.core._transaction():
            p = self._participant_by_token(token)
            task = self.db.execute(
                "SELECT * FROM dialogue_tasks WHERE id=? AND room_id=?",
                (task_id, p["room_id"]),
            ).fetchone()
            if task is None or task["assignee_id"] != p["id"]:
                raise Denied("Only assigned participant may depart to execute this task")
            if task["state"] not in {"delegated", "rejected"}:
                raise Conflict(f"Cannot depart for task in state '{task['state']}'")
            self.db.execute(
                "UPDATE dialogue_tasks SET state='running', updated_at=? WHERE id=?",
                (time.time(), task_id),
            )
            self.db.execute(
                "UPDATE dialogue_participants SET presence='away_executing', current_task_id=? WHERE id=?",
                (task_id, p["id"]),
            )
            if p["current_speaker"] == p["id"]:
                self.db.execute("UPDATE dialogue_rooms SET current_speaker=NULL WHERE id=?", (p["room_id"],))
            return self._emit(
                p["room_id"], "V-Action", p["id"], "task.departed",
                {"task_id": task_id, "presence": "away_executing"},
                f"dep-{task_id}-{int(time.time()*1000)}",
            )

    def return_with_result(self, token, task_id, receipt, artifact_sha256):
        """Return from away execution and submit verifiable receipt + artifact SHA-256."""
        if not isinstance(receipt, dict) or not artifact_sha256:
            raise ValueError("Verifiable receipt dict and artifact_sha256 required")
        with self.core._transaction():
            p = self._participant_by_token(token)
            task = self.db.execute(
                "SELECT * FROM dialogue_tasks WHERE id=? AND room_id=?",
                (task_id, p["room_id"]),
            ).fetchone()
            if task is None or task["assignee_id"] != p["id"]:
                raise Denied("Only assigned participant may submit result")
            if task["state"] != "running":
                raise Conflict(f"Task must be running to submit; got '{task['state']}'")
            self.db.execute(
                "UPDATE dialogue_tasks SET state='submitted', receipt=?, artifact_sha256=?, updated_at=? WHERE id=?",
                (_json(receipt, 32768), str(artifact_sha256), time.time(), task_id),
            )
            self.db.execute(
                "UPDATE dialogue_participants SET presence='online', current_task_id=NULL, last_heartbeat=? WHERE id=?",
                (time.time(), p["id"]),
            )
            return self._emit(
                p["room_id"], "V-Action", p["id"], "task.submitted",
                {"task_id": task_id, "artifact_sha256": str(artifact_sha256),
                 "exit_code": receipt.get("exit_code")},
                f"sub-{task_id}-{int(time.time()*1000)}",
            )

    def verify_submission(self, reviewer_token, task_id, expected_artifact_sha256, verdict,
                          verification_receipt, note=""):
        """Independent cross-verification: reviewer MUST differ from executor and bind exact hash."""
        if verdict not in {"accepted", "rejected"}:
            raise ValueError("verdict must be 'accepted' or 'rejected'")
        with self.core._transaction():
            rev = self._participant_by_token(reviewer_token)
            task = self.db.execute(
                "SELECT * FROM dialogue_tasks WHERE id=? AND room_id=?",
                (task_id, rev["room_id"]),
            ).fetchone()
            if task is None:
                raise Denied("Task not found in room")
            if task["assignee_id"] == rev["id"]:
                raise Denied("Self-verification forbidden: reviewer must be a distinct principal")
            if task["state"] != "submitted":
                raise Conflict(f"Task must be submitted before review; got '{task['state']}'")
            if task["artifact_sha256"] != str(expected_artifact_sha256):
                raise Conflict("Artifact SHA-256 mismatch; refusing stale or altered verification")
            if verdict == "accepted" and verification_receipt.get("exit_code") != 0:
                raise Conflict("Cannot mark accepted when independent verification exit_code != 0")
            self.db.execute(
                "UPDATE dialogue_tasks SET state=?, reviewer_id=?, verdict=?, review_note=?, updated_at=? WHERE id=?",
                (verdict, rev["id"], verdict, note.strip()[:1024], time.time(), task_id),
            )
            return self._emit(
                rev["room_id"], "V-Action", rev["id"], "task.verified" if verdict == "accepted" else "task.rejected",
                {"task_id": task_id, "verdict": verdict, "artifact_sha256": task["artifact_sha256"],
                 "verification_exit_code": verification_receipt.get("exit_code"), "note": note.strip()[:512]},
                f"ver-{task_id}-{rev['id'][:8]}-{int(time.time()*1000)}",
            )

    # ------------------------------------------------------------------
    # Event log, incremental cursor, restart recovery & emergency stop
    # ------------------------------------------------------------------
    def _emit(self, room_id, channel, participant_id, kind, body, request_id, reply_to=None, breakout_id=None):
        encoded = _json(body)
        prev = self.db.execute(
            "SELECT * FROM dialogue_events WHERE room_id=? AND participant_id=? AND channel=? AND request_id=?",
            (room_id, participant_id, channel, request_id),
        ).fetchone()
        if prev is not None:
            if (prev["kind"], prev["body"]) != (kind, encoded):
                raise Conflict("request_id reused with different payload")
            out = dict(prev)
            out["body"] = json.loads(out["body"])
            return out
        quota = self.db.execute("SELECT max_events, max_bytes FROM dialogue_rooms WHERE id=?", (room_id,)).fetchone()
        cnt, total_sz, max_seq = self.db.execute(
            "SELECT count(*), coalesce(sum(size),0), coalesce(max(seq),0) FROM dialogue_events WHERE room_id=?",
            (room_id,),
        ).fetchone()
        sz = len(encoded.encode("utf-8")) + len(request_id.encode("utf-8")) + 128
        if cnt >= quota["max_events"] or total_sz + sz > quota["max_bytes"]:
            raise Conflict("Dialogue room event quota exceeded")
        ev_id = secrets.token_hex(12)
        self.db.execute(
            "INSERT INTO dialogue_events(id,room_id,seq,channel,participant_id,kind,body,request_id,reply_to,"
            "breakout_id,at,size) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (ev_id, room_id, max_seq + 1, channel, participant_id, kind, encoded, request_id,
             reply_to, breakout_id, time.time(), sz),
        )
        row = self.db.execute("SELECT * FROM dialogue_events WHERE id=?", (ev_id,)).fetchone()
        out = dict(row)
        out["body"] = json.loads(out["body"])
        return out

    def publish_event(self, token, channel, kind, body, request_id, reply_to=None):
        with self.core._transaction():
            p = self._participant_by_token(token)
            return self._emit(p["room_id"], channel, p["id"], kind, body, request_id, reply_to=reply_to)

    def _events_since(self, room_id, seq=0, limit=100, breakout_id=None):
        if breakout_id is None:
            rows = self.db.execute(
                "SELECT * FROM dialogue_events WHERE room_id=? AND seq>? AND breakout_id IS NULL "
                "ORDER BY seq ASC LIMIT ?",
                (room_id, int(seq), int(limit)),
            ).fetchall()
        else:
            rows = self.db.execute(
                "SELECT * FROM dialogue_events WHERE room_id=? AND seq>? AND breakout_id=? "
                "ORDER BY seq ASC LIMIT ?",
                (room_id, int(seq), breakout_id, int(limit)),
            ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["body"] = json.loads(d["body"])
            out.append(d)
        return out

    def pull_incremental_context(self, token, limit=50):
        """Return only events after this participant's saved cursor and advance the cursor."""
        with self.core._transaction():
            p = self._participant_by_token(token)
            events = self._events_since(p["room_id"], p["last_seq"], limit=limit)
            if events:
                new_seq = events[-1]["seq"]
                self.db.execute("UPDATE dialogue_participants SET last_seq=? WHERE id=?", (new_seq, p["id"]))
            else:
                new_seq = p["last_seq"]
            return {"participant_id": p["id"], "cursor": new_seq, "events": events}

    def stop_room(self, admin_token, reason="host_stop"):
        with self.core._transaction():
            admin, room = self._room_by_admin(admin_token)
            self.db.execute("UPDATE dialogue_rooms SET stopped=1, current_speaker=NULL WHERE id=?", (room["id"],))
            self._emit(room["id"], "V-Text", admin["id"], "status",
                       {"event": "room.stopped", "reason": reason},
                       f"stop-{int(time.time()*1000)}")
        return {"room_id": room["id"], "stopped": True}

    def room_snapshot(self, admin_token):
        """Full auditable room state — used both for monitoring and restart recovery checks."""
        with self.core._transaction():
            _, room = self._room_by_admin(admin_token)
            participants = [
                {k: r[k] for k in ("id", "kind", "name", "adapter", "model_id", "native_session",
                                   "presence", "authenticated", "last_seq", "current_task_id")}
                for r in self.db.execute("SELECT * FROM dialogue_participants WHERE room_id=?", (room["id"],))
            ]
            agenda = [dict(r) for r in self.db.execute(
                "SELECT * FROM dialogue_agenda WHERE room_id=? ORDER BY position ASC", (room["id"],)
            )]
            tasks = [dict(r) for r in self.db.execute(
                "SELECT id,creator_id,assignee_id,parent_task_id,objective,state,artifact_sha256,reviewer_id,verdict "
                "FROM dialogue_tasks WHERE room_id=?", (room["id"],)
            )]
            hands = [dict(r) for r in self.db.execute(
                "SELECT participant_id,priority,reason,raised_at FROM dialogue_hands WHERE room_id=? "
                "ORDER BY priority DESC, raised_at ASC", (room["id"],)
            )]
            event_count = self.db.execute(
                "SELECT count(*) FROM dialogue_events WHERE room_id=?", (room["id"],)
            ).fetchone()[0]
            return {
                "room_id": room["id"],
                "title": room["title"],
                "protocol": room["protocol"],
                "stopped": bool(room["stopped"]),
                "current_speaker": room["current_speaker"],
                "designated_next": room["designated_next"],
                "participants": participants,
                "agenda": agenda,
                "tasks": tasks,
                "hands": hands,
                "event_count": event_count,
            }
