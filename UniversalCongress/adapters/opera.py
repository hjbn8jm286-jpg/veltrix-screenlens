"""Opera meeting handoff controller for V-Lens.

Matches Opera meet semantics: invite_id, topic, short-lived temp_auth,
bilateral relation state, vita_auto=0, and explicit minimal meeting grants.
OPERA keys and vaults are never copied into the meeting domain.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from pathlib import Path
from typing import Any, Optional

from ..engine import CongressError
from .meeting_service import MeetingServiceAdapter, load_local_host_credential

OPERA_REF = Path("/Users/dangzihao/Veltrix-Puritas/aurum-confluentia")
MEETING_GRANTS = ("files", "prisma", "recording", "transcription", "ai")
TEMP_AUTH_TTL_S = 300
OPERA_STATUS = {
    "capability": "AURUM OPERA meet join (V-Lens entity)",
    "status": "handoff-controller",
    "runtime": "protocol-level V-Lens handoff; AURUM tree is not modified",
    "formal_prisma": False,
    "persona_file_meet": "HANDOFF_WIRED",
    "entrypoints": [
        "opera_meet_handoff",
        "opera_meet_leave",
        "opera_meet_status",
    ],
    "constraint": "OPERA bilateral membership must not expand on V-Lens join (vita_auto=0)",
    "live_market": 0,
    "production_clearance": False,
}


def verify_opera_preservation() -> dict[str, Any]:
    script = OPERA_REF / "scripts/test_aurum_opera_foundation.py"
    doc = OPERA_REF / "docs/confluentia/VLENS-OPERA-INTEGRATION.md"
    return {
        **OPERA_STATUS,
        "paths_exist": {
            "aurum_confluentia": OPERA_REF.is_dir(),
            "foundation_script": script.is_file(),
            "vlens_opera_doc": doc.is_file(),
        },
        "rewritten": False,
        "note": "V-Lens implements the meeting handoff protocol. The AURUM OPERA tree is not modified.",
    }


def probe_vos_guest() -> dict[str, Any]:
    import subprocess

    running = False
    try:
        out = subprocess.check_output(["pgrep", "-lf", "qemu"], text=True)
        running = any("qemu" in line.lower() for line in out.splitlines())
    except (subprocess.CalledProcessError, FileNotFoundError):
        running = False
    return {
        "vos_qemu_guest": "running" if running else "absent",
        "live_vos_guest": running,
        "note": "VOS guest live status is reported only when a QEMU guest process is present",
    }


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def sign_envelope(secret: str, envelope: dict[str, Any]) -> str:
    raw = json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()


class OperaMeetHandoff:
    def __init__(self, root: Path, meeting: Optional[MeetingServiceAdapter] = None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "opera_handoff.json"
        self.meeting = meeting or MeetingServiceAdapter()
        self.sessions: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        if self.path.is_file():
            self.sessions = json.loads(self.path.read_text(encoding="utf-8"))

    def persist(self) -> None:
        safe = {}
        for key, row in self.sessions.items():
            safe[key] = {k: v for k, v in row.items() if k not in {"temp_auth", "session", "host_key"}}
        self.path.write_text(json.dumps(safe, indent=2), encoding="utf-8")

    def handoff(
        self,
        *,
        invite_id: str,
        topic: str,
        relation_state: str,
        vita_auto: int,
        grants: dict[str, bool],
        subject_id: str,
        isolation: str = "",
        display: str = "Opera guest",
    ) -> dict[str, Any]:
        self._enforce_relation(relation_state)
        if int(vita_auto) != 0:
            raise CongressError("E_PERM", "vita_auto must be 0; Opera meetings cannot auto-join VITA")
        if isolation == "aurum_vita":
            raise CongressError("AURUM", "isolation=aurum_vita subjects cannot enter an Opera meeting handoff")
        if not invite_id or not topic:
            raise CongressError("GATE", "invite_id and topic must be entered explicitly")
        chosen = {name: bool(grants.get(name)) for name in MEETING_GRANTS}
        if not any(chosen.values()):
            raise CongressError("GATE", "at least one explicit meeting grant must be chosen")
        temp_auth = secrets.token_urlsafe(24)
        envelope = {
            "invite_id": invite_id,
            "topic": topic,
            "relation_state": relation_state,
            "vita_auto": 0,
            "grants": chosen,
            "subject_id": subject_id,
            "temp_auth_sha256": _sha(temp_auth),
            "expires_at": int(time.time()) + TEMP_AUTH_TTL_S,
            "opera_keys_exposed": False,
        }
        cred = load_local_host_credential()
        meeting_result: dict[str, Any] = {"ok": False, "runtime": "blocked", "error": "MeetingService unavailable"}
        if cred.get("ok") and self.meeting.health().get("ok"):
            envelope["signature"] = sign_envelope(cred["host"], {k: v for k, v in envelope.items() if k != "signature"})
            posted = self.meeting.post_action(
                "opera_handoff",
                {"name": display, "envelope": envelope, "temp_auth": temp_auth},
                token=cred["host"],
                retries=2,
            )
            meeting_result = {
                "ok": bool(posted.get("ok")),
                "status": posted.get("status"),
                "error": posted.get("error"),
                "body": self.meeting.redact_member(posted.get("body") or {}) if isinstance(posted.get("body"), dict) else {},
            }
            if posted.get("ok") and isinstance(posted.get("body"), dict):
                envelope["room"] = posted["body"].get("room")
                envelope["member_id"] = posted["body"].get("id")
                self.sessions[invite_id] = {
                    **envelope,
                    "temp_auth": temp_auth,
                    "session": posted["body"].get("session"),
                    "status": "active",
                    "grants": chosen,
                }
                self.persist()
                return self._public(self.sessions[invite_id]) | {"meeting": meeting_result, "temp_auth_issued": True}
        self.sessions[invite_id] = {**envelope, "status": "meeting_unavailable", "grants": chosen}
        self.persist()
        raise CongressError("MEETING", meeting_result.get("error") or "MeetingService handoff failed")

    def leave(self, invite_id: str) -> dict[str, Any]:
        row = self.sessions.get(invite_id)
        if row is None:
            raise CongressError("NOT_FOUND", "opera handoff")
        self._revoke_row(row)
        cred = load_local_host_credential()
        if cred.get("ok") and row.get("member_id"):
            self.meeting.post_action(
                "opera_revoke",
                {"invite_id": invite_id, "member_id": row.get("member_id"), "room": row.get("room")},
                token=cred["host"],
                retries=1,
            )
        self.persist()
        return self._public(row)

    def use(self, invite_id: str, grant: str, temp_auth: str) -> dict[str, Any]:
        row = self._require_active(invite_id, temp_auth)
        if grant not in MEETING_GRANTS or not row.get("grants", {}).get(grant):
            raise CongressError("E_PERM", f"meeting grant {grant} was not issued")
        session = row.get("session")
        if session:
            checked = self.meeting.post_action(
                "opera_use",
                {"grant": grant, "temp_auth": temp_auth},
                token=session,
                retries=1,
            )
            if not checked.get("ok"):
                raise CongressError("REVOKED", checked.get("error") or "meeting grant rejected")
        return {"ok": True, "invite_id": invite_id, "grant": grant, "vita_auto": 0}

    def status(self) -> dict[str, Any]:
        health = self.meeting.health()
        return {
            "handoffs": [self._public(row) for row in self.sessions.values()],
            "vita_auto": 0,
            "opera_keys_exposed": False,
            "meeting_service": "ok" if health.get("ok") else "unavailable",
            "vos": probe_vos_guest(),
            "preservation": verify_opera_preservation(),
        }

    def _enforce_relation(self, relation_state: str) -> None:
        if relation_state == "Paused":
            raise CongressError("E_BUSY", "Opera relation is Paused")
        if relation_state != "Active":
            raise CongressError("E_PERM", "Opera relation must be Active")

    def _require_active(self, invite_id: str, temp_auth: str) -> dict[str, Any]:
        row = self.sessions.get(invite_id)
        if row is None:
            raise CongressError("NOT_FOUND", "opera handoff")
        if row.get("status") != "active" or row.get("revoked"):
            raise CongressError("REVOKED", "opera temp_auth or meeting grants revoked")
        if int(time.time()) >= int(row.get("expires_at") or 0):
            self._revoke_row(row)
            self.persist()
            raise CongressError("REVOKED", "opera temp_auth expired")
        if _sha(temp_auth) != row.get("temp_auth_sha256"):
            raise CongressError("E_PERM", "temp_auth mismatch")
        return row

    def _revoke_row(self, row: dict[str, Any]) -> None:
        row["status"] = "revoked"
        row["revoked"] = True
        row["temp_auth"] = ""
        row["session"] = ""
        row["grants"] = {name: False for name in MEETING_GRANTS}
        row["revoked_at"] = int(time.time())

    def _public(self, row: dict[str, Any]) -> dict[str, Any]:
        return {
            "invite_id": row.get("invite_id"),
            "topic": row.get("topic"),
            "relation_state": row.get("relation_state"),
            "vita_auto": 0,
            "grants": dict(row.get("grants") or {}),
            "room": row.get("room"),
            "member_id": row.get("member_id"),
            "status": row.get("status"),
            "expires_at": row.get("expires_at"),
            "temp_auth_sha256": row.get("temp_auth_sha256"),
            "opera_keys_exposed": False,
            "subject_id": row.get("subject_id"),
        }
