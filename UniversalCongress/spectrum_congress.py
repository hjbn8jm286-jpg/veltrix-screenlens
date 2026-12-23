"""Phase 3 SPECTRUM — file subjects, selective disclosure, Autonomia overlays.

Formal Prisma SOVEREIGN is consumed via spectrum-bridge / lumen-congress path deps.
PrismaCompat remains ONLY for Phase 0–1 congress store snapshots (explicit marker).
native_vid=false · production_clearance=false · live_market=0
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Optional

from .engine import CongressError


RIGHTS = {
    "READ": 1,
    "APPEND": 2,
    "WRITE": 4,
    "GRANT": 8,
    "ADMIN": 16,
    "CREATE": 32,
    "DELETE": 64,
    "EXPORT": 256,  # policy-level; not auto from READ/WRITE
}


def rights_allows(held: int, need: int) -> bool:
    """Bitwise exact — ADMIN does not imply READ; WRITE does not imply GRANT."""
    return (held & need) == need


class MediaCapability(str, Enum):
    AUDIO_RECV = "audio_recv"
    VIDEO_RECV = "video_recv"
    SCREEN_SHARE = "screen_share"
    CAPTION = "caption"
    RECORD = "record"


@dataclass
class FileSubjectRecord:
    entity_id: str
    owner_entity_id: str
    container_ref: str
    capabilities: list[str]
    awake: bool = False
    enabled: bool = False
    meeting_id: Optional[str] = None
    state: str = "dormant"  # dormant|awake|in_meeting|hibernating
    auth_generation: int = 1
    revoked_creds: list[str] = field(default_factory=list)
    is_attachment_upload: bool = False  # MUST stay False for congress subjects


@dataclass
class TopicSpace:
    topic_id: str
    meeting_id: str
    members: set[str] = field(default_factory=set)
    generation: int = 1


@dataclass
class DisclosureEnvelope:
    envelope_id: str
    speaker: str
    audience_rule: str  # all_authorized|subjects|org|topic|auth_rules
    audience: list[str]
    plaintext: str
    topic_id: Optional[str] = None
    ciphertext_for: dict[str, str] = field(default_factory=dict)  # subject -> sealed blob marker
    denied: list[str] = field(default_factory=list)


@dataclass
class DerivedArtifact:
    kind: str
    source_partition: str
    disclosure_ceiling: list[str]
    body: str
    authorized_subjects: list[str]


class SpectrumCongress:
    """Deterministic SPECTRUM / Autonomia / selective-disclosure orchestrator."""

    PARTIAL = {
        "named_prsm_partitions_beyond_three": "PARTIAL — PRSM v1 = public|private|restricted; overlays via grants+Autonomia",
        "media_multi_track_authorization": "PARTIAL — no independent A/V/screen crypto tracks in this host path",
        "native_vid": "false until real Native V-ID",
        "rsfa_cross_domain": "BLOCKED until real cross-domain acceptance",
    }

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.files: dict[str, FileSubjectRecord] = {}
        self.topics: dict[str, TopicSpace] = {}
        self.envelopes: list[DisclosureEnvelope] = []
        self.derived: list[DerivedArtifact] = []
        self.grants: dict[str, dict[str, int]] = {}  # subject -> partition -> rights
        self.revoked_tokens: set[str] = set()
        self.frozen_meetings: set[str] = set()
        self.media_rights: dict[str, set[str]] = {}
        self.model_suggestions: list[dict[str, Any]] = []
        self.audit: list[dict[str, Any]] = []

    def _log(self, event: str, **kw: Any) -> None:
        self.audit.append({"event": event, "ts": time.time(), **kw})

    # --- File subject lifecycle ---
    def register_file_subject(
        self,
        entity_id: str,
        owner_entity_id: str,
        container_ref: str,
        capabilities: list[str],
        *,
        is_attachment_upload: bool = False,
    ) -> FileSubjectRecord:
        if is_attachment_upload:
            raise CongressError("NOT_FILE_SUBJECT", "ordinary attachment upload cannot register as file subject")
        if entity_id in self.files:
            raise CongressError("CONFLICT", "file subject already registered")
        rec = FileSubjectRecord(
            entity_id=entity_id,
            owner_entity_id=owner_entity_id,
            container_ref=container_ref,
            capabilities=list(capabilities),
            is_attachment_upload=False,
        )
        self.files[entity_id] = rec
        self._log("file_register", entity_id=entity_id, caps=capabilities)
        return rec

    def declare_capabilities(self, entity_id: str, caps: list[str]) -> None:
        rec = self._file(entity_id)
        rec.capabilities = list(caps)
        self._log("cap_declare", entity_id=entity_id, caps=caps)

    def invite_to_meeting(self, entity_id: str, meeting_id: str) -> str:
        if meeting_id in self.frozen_meetings:
            raise CongressError("FROZEN", "meeting frozen — invite refused")
        rec = self._file(entity_id)
        token = f"inv-{meeting_id}-{entity_id}-{secrets.token_hex(4)}"
        rec.meeting_id = meeting_id
        self._log("invite", entity_id=entity_id, meeting_id=meeting_id, token_fp=self._fp(token))
        return token

    def authorize(self, entity_id: str, token: str, expected_meeting: str) -> bool:
        if token in self.revoked_tokens:
            raise CongressError("REVOKED", "credential revoked — replay refused")
        rec = self._file(entity_id)
        if rec.meeting_id != expected_meeting:
            raise CongressError("DENIED", "meeting mismatch")
        if not token.startswith(f"inv-{expected_meeting}-{entity_id}-"):
            raise CongressError("DENIED", "bad invite token")
        self._log("authorize", entity_id=entity_id, ok=True)
        return True

    def wake(self, entity_id: str, actor: str) -> None:
        rec = self._file(entity_id)
        if actor != rec.owner_entity_id and actor != entity_id:
            raise CongressError("DENIED", "wake requires owner or self")
        rec.awake = True
        rec.enabled = True
        rec.state = "awake"
        self._log("wake", entity_id=entity_id)

    def receive_request(self, entity_id: str, partition: str, requester: str) -> dict[str, Any]:
        rec = self._file(entity_id)
        if not rec.enabled or not rec.awake:
            raise CongressError("DISABLED", "file subject dormant")
        if rec.meeting_id and rec.meeting_id in self.frozen_meetings:
            raise CongressError("FROZEN", "frozen meeting — receive refused")
        rights = self.grants.get(requester, {}).get(partition, 0)
        if not rights_allows(rights, RIGHTS["READ"]):
            self._log("receive_deny", entity_id=entity_id, partition=partition, requester=requester)
            raise CongressError("DENIED", f"no READ on {partition}")
        body = f"STRUCTURED_REPLY|{partition}|from={entity_id}|to={requester}"
        self._log("receive_ok", entity_id=entity_id, partition=partition, requester=requester)
        return {"code": "Ok", "body": body, "partition": partition}

    def leave_meeting(self, entity_id: str) -> None:
        rec = self._file(entity_id)
        mid = rec.meeting_id
        rec.meeting_id = None
        rec.state = "awake"
        self._log("leave", entity_id=entity_id, meeting_id=mid)

    def revoke_authorization(self, actor: str, entity_id: str, token: str) -> None:
        rec = self._file(entity_id)
        if actor not in {rec.owner_entity_id, entity_id}:
            raise CongressError("DENIED", "revoke actor not owner/file")
        self.revoked_tokens.add(token)
        rec.revoked_creds.append(self._fp(token))
        rec.auth_generation += 1
        self._log("revoke_auth", entity_id=entity_id, token_fp=self._fp(token), gen=rec.auth_generation)

    def hibernate(self, entity_id: str) -> dict[str, Any]:
        rec = self._file(entity_id)
        rec.awake = False
        rec.enabled = False
        rec.state = "hibernating"
        snap = asdict(rec)
        path = self.root / f"{entity_id}.hibernate.json"
        path.write_text(json.dumps(snap, indent=2), encoding="utf-8")
        self._log("hibernate", entity_id=entity_id)
        return snap

    def restore(self, entity_id: str) -> FileSubjectRecord:
        path = self.root / f"{entity_id}.hibernate.json"
        if not path.is_file():
            raise CongressError("NOT_FOUND", "no hibernate snapshot")
        data = json.loads(path.read_text(encoding="utf-8"))
        # Old revoked creds must still refuse
        rec = FileSubjectRecord(**{**data, "revoked_creds": list(data.get("revoked_creds") or [])})
        rec.awake = False
        rec.enabled = False
        rec.state = "dormant"
        self.files[entity_id] = rec
        self._log("restore", entity_id=entity_id, auth_generation=rec.auth_generation)
        return rec

    # --- Grants / Autonomia ceiling ---
    def set_grant(self, subject: str, partition: str, rights: int, *, via: str = "owner") -> None:
        self.grants.setdefault(subject, {})[partition] = rights
        self._log("grant_set", subject=subject, partition=partition, rights=rights, via=via)

    def clear_grant(self, subject: str, partition: str) -> None:
        if subject in self.grants:
            self.grants[subject].pop(partition, None)
        self._log("grant_clear", subject=subject, partition=partition)

    def autonomia_apply(
        self,
        *,
        owner_ceiling_partitions: set[str],
        partition: str,
        subject: str,
        kind: str,
        model_approve: bool,
        rights: int = RIGHTS["READ"],
    ) -> dict[str, Any]:
        """Model may suggest; deterministic engine decides. Ceiling cannot be exceeded."""
        suggestion = {"approve": model_approve, "partition": partition, "subject": subject, "kind": kind}
        self.model_suggestions.append(suggestion)
        if partition not in owner_ceiling_partitions:
            decision = "Deny"
            reason = "partition-outside-ceiling"
        elif model_approve is False and kind == "advisory_required":
            decision = "Deny"
            reason = "model-advisory-reject"
        else:
            # suggestion cannot enlarge ceiling; only engine applies within ceiling
            self.set_grant(subject, partition, rights, via=f"autonomia:{kind}")
            decision = "Grant"
            reason = "within-ceiling"
        out = {"decision": decision, "reason": reason, "suggestion": suggestion, "applied_by": "rules_engine"}
        self._log("autonomia", **out)
        return out

    # --- Topics ---
    def create_topic(self, meeting_id: str, topic_id: str) -> TopicSpace:
        if meeting_id in self.frozen_meetings:
            raise CongressError("FROZEN", "cannot create topic on frozen meeting")
        t = TopicSpace(topic_id=topic_id, meeting_id=meeting_id)
        self.topics[topic_id] = t
        self._log("topic_create", topic_id=topic_id, meeting_id=meeting_id)
        return t

    def topic_add_member(self, topic_id: str, subject: str) -> None:
        t = self.topics[topic_id]
        t.members.add(subject)
        t.generation += 1
        self._log("topic_add", topic_id=topic_id, subject=subject, gen=t.generation)

    def topic_remove_member(self, topic_id: str, subject: str) -> None:
        t = self.topics[topic_id]
        t.members.discard(subject)
        t.generation += 1
        self._log("topic_remove", topic_id=topic_id, subject=subject, gen=t.generation)

    def topic_access(self, topic_id: str, subject: str) -> bool:
        t = self.topics[topic_id]
        ok = subject in t.members
        if not ok:
            self._log("topic_deny", topic_id=topic_id, subject=subject)
        return ok

    # --- Selective disclosure (text / structured) ---
    def disclose(
        self,
        speaker: str,
        plaintext: str,
        *,
        audience_rule: str,
        audience: list[str],
        authorized: set[str],
        topic_id: Optional[str] = None,
        chair: Optional[str] = None,
    ) -> DisclosureEnvelope:
        """Unauthorized subjects do not receive plaintext or decrypt keys."""
        if topic_id:
            topic_members = self.topics[topic_id].members
            authorized = authorized & topic_members
        recipients: list[str] = []
        if audience_rule == "all_authorized":
            recipients = sorted(authorized)
        elif audience_rule in {"subjects", "org", "auth_rules"}:
            recipients = [s for s in audience if s in authorized]
        elif audience_rule == "topic":
            if not topic_id:
                raise CongressError("BAD_REQUEST", "topic rule needs topic_id")
            recipients = [s for s in self.topics[topic_id].members if s in authorized]
        else:
            raise CongressError("BAD_REQUEST", f"unknown audience_rule={audience_rule}")

        # Chair does NOT auto-receive
        denied = [s for s in audience if s not in recipients]
        if chair and chair not in recipients and chair in audience:
            if chair not in denied:
                denied.append(chair)

        env = DisclosureEnvelope(
            envelope_id=f"env-{secrets.token_hex(4)}",
            speaker=speaker,
            audience_rule=audience_rule,
            audience=list(audience),
            plaintext=plaintext,
            topic_id=topic_id,
        )
        for r in recipients:
            # sealed marker — not the raw key material for denied parties
            key_material = hashlib.sha256(f"{env.envelope_id}:{r}:{plaintext}".encode()).hexdigest()[:32]
            env.ciphertext_for[r] = f"SEALED|{key_material}|{plaintext}"
        env.denied = denied
        self.envelopes.append(env)
        self._log(
            "disclose",
            envelope_id=env.envelope_id,
            recipients=recipients,
            denied=denied,
            chair_auto=False,
        )
        return env

    def open_envelope(self, envelope_id: str, subject: str) -> str:
        env = next(e for e in self.envelopes if e.envelope_id == envelope_id)
        blob = env.ciphertext_for.get(subject)
        if not blob:
            raise CongressError("DENIED", "no decrypt key for subject")
        return blob.split("|", 2)[-1]

    # --- Derived data policy ---
    def derive(
        self,
        kind: str,
        source_partition: str,
        body: str,
        authorized_subjects: list[str],
        *,
        public_resolution: bool = False,
        public_resolution_authorized: bool = False,
    ) -> DerivedArtifact:
        if public_resolution and not public_resolution_authorized:
            raise CongressError("DENIED", "public resolution needs independent disclosure auth")
        art = DerivedArtifact(
            kind=kind,
            source_partition=source_partition,
            disclosure_ceiling=list(authorized_subjects),
            body=body,
            authorized_subjects=list(authorized_subjects),
        )
        self.derived.append(art)
        self._log("derive", kind=kind, source=source_partition, n=len(authorized_subjects))
        return art

    def read_derived(self, art: DerivedArtifact, subject: str) -> str:
        if subject not in art.authorized_subjects:
            raise CongressError("DENIED", f"derived {art.kind} inherits disclosure ceiling")
        return art.body

    # --- Media (PARTIAL) ---
    def set_media_right(self, subject: str, cap: MediaCapability) -> None:
        self.media_rights.setdefault(subject, set()).add(cap.value)
        self._log("media_right", subject=subject, cap=cap.value, status="PARTIAL_HOST")

    def check_media(self, subject: str, cap: MediaCapability) -> dict[str, Any]:
        held = cap.value in self.media_rights.get(subject, set())
        return {
            "allowed": held,
            "capability": cap.value,
            "status": "PARTIAL",
            "note": self.PARTIAL["media_multi_track_authorization"],
            "mixed_then_hide": False,
        }

    # --- Freeze ---
    def freeze_meeting(self, meeting_id: str) -> None:
        self.frozen_meetings.add(meeting_id)
        self._log("freeze", meeting_id=meeting_id)

    def _file(self, entity_id: str) -> FileSubjectRecord:
        if entity_id not in self.files:
            raise CongressError("NOT_FOUND", "unknown file subject")
        return self.files[entity_id]

    @staticmethod
    def _fp(token: str) -> str:
        return hashlib.sha256(token.encode()).hexdigest()[:16]

    def persist(self) -> Path:
        path = self.root / "spectrum_state.json"
        payload = {
            "files": {k: asdict(v) for k, v in self.files.items()},
            "topics": {
                k: {"topic_id": v.topic_id, "meeting_id": v.meeting_id, "members": sorted(v.members), "generation": v.generation}
                for k, v in self.topics.items()
            },
            "grants": self.grants,
            "revoked_tokens": sorted(self.revoked_tokens),
            "frozen_meetings": sorted(self.frozen_meetings),
            "audit_tail": self.audit[-50:],
            "partial": self.PARTIAL,
            "production_clearance": False,
            "live_market": 0,
            "native_vid": False,
        }
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return path
