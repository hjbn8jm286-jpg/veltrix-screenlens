"""Phase 6 local candidate — COGNITIO PLURALIS, decision review, authorized shared cognition.

This is a host-local candidate. It does not claim production clearance,
Native V-ID, or a forced consensus over dissenting views.
production_clearance=false · live_market=0 · native_vid=false
"""
from __future__ import annotations

import hashlib
import json
import secrets
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Optional

from .engine import CongressError

PHASE6_STATUS = "candidate_local"
AURUM_ISOLATION = "aurum_vita"
REVIEW_OUTCOMES = {"upheld", "amended", "remanded", "revoked"}
FORBIDDEN_SHARE_KEYS = {"private_key", "credential", "credentials", "aurum_vita_key"}


def _id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


def _sha(payload: Any) -> str:
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@dataclass
class Perspective:
    perspective_id: str
    congress_id: str
    subject: str
    stance: str
    evidence: str
    dissent: bool
    target: str
    created_at: float = field(default_factory=time.time)


@dataclass
class DecisionRecord:
    decision_id: str
    congress_id: str
    body: str
    sha256: str
    created_at: float = field(default_factory=time.time)


@dataclass
class DecisionReview:
    review_id: str
    decision_id: str
    congress_id: str
    opener: str
    original_sha256: str
    status: str = "open"
    counter_evidence: list[dict[str, Any]] = field(default_factory=list)
    outcome: str = ""
    amendment: str = ""
    outcome_sha256: str = ""
    link_sha256: str = ""


@dataclass
class CognitionArtifact:
    artifact_id: str
    owner: str
    congress_id: str
    body: str
    scope: list[str]
    sha256: str


@dataclass
class ShareGrant:
    grant_id: str
    artifact_id: str
    owner: str
    recipient: str
    scope: list[str]
    revoked: bool = False
    created_at: float = field(default_factory=time.time)


class Phase6Engine:
    def __init__(
        self,
        root: Path,
        *,
        principals: dict[str, Any],
        congress_freeze: Callable[[str], bool],
    ):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.principals = principals
        self.congress_freeze = congress_freeze
        self.perspectives: dict[str, Perspective] = {}
        self.decisions: dict[str, DecisionRecord] = {}
        self.reviews: dict[str, DecisionReview] = {}
        self.artifacts: dict[str, CognitionArtifact] = {}
        self.shares: dict[str, ShareGrant] = {}
        self.audit: list[dict[str, Any]] = []
        self._load()

    def record_decision(self, *, congress_id: str, body: str, decision_id: str = "") -> dict[str, Any]:
        self._require_thawed(congress_id)
        if not body.strip():
            raise CongressError("GATE", "decision body must be entered explicitly")
        did = decision_id or _id("dec")
        if did in self.decisions:
            raise CongressError("IMMUTABLE", "decision already recorded; reviews cannot overwrite it")
        record = DecisionRecord(decision_id=did, congress_id=congress_id, body=body, sha256=_sha({"decision_id": did, "body": body}))
        self.decisions[did] = record
        self._log("decision", decision_id=did, sha256=record.sha256)
        return asdict(record)

    def submit_perspective(
        self,
        *,
        congress_id: str,
        subject: str,
        stance: str,
        evidence: str,
        dissent: bool,
        target: str,
        rights_ok: bool,
    ) -> dict[str, Any]:
        self._require_thawed(congress_id)
        self._require_subject(subject)
        self._refuse_aurum(subject, "perspective refused")
        if not rights_ok:
            raise CongressError("RIGHTS", "perspective submission requires an explicit rights grant")
        if not stance.strip() or not evidence.strip():
            raise CongressError("GATE", "stance and evidence must be entered explicitly")
        row = Perspective(
            perspective_id=_id("psp"),
            congress_id=congress_id,
            subject=subject,
            stance=stance,
            evidence=evidence,
            dissent=bool(dissent),
            target=target,
        )
        self.perspectives[row.perspective_id] = row
        self._log("perspective", perspective_id=row.perspective_id, dissent=row.dissent)
        return asdict(row) | {"consensus_forced": False, "dissent_retained": True}

    def open_review(self, *, decision_id: str, opener: str, rights_ok: bool) -> dict[str, Any]:
        decision = self._decision(decision_id)
        self._require_thawed(decision.congress_id)
        self._require_subject(opener)
        self._refuse_aurum(opener, "review refused")
        if not rights_ok:
            raise CongressError("RIGHTS", "opening a review requires an explicit rights grant")
        review = DecisionReview(
            review_id=_id("rev"),
            decision_id=decision_id,
            congress_id=decision.congress_id,
            opener=opener,
            original_sha256=decision.sha256,
        )
        self.reviews[review.review_id] = review
        self._log("review_open", review_id=review.review_id, original_sha256=decision.sha256)
        return asdict(review)

    def attach_counter_evidence(self, *, review_id: str, subject: str, body: str, dissent: bool, rights_ok: bool) -> dict[str, Any]:
        review = self._review(review_id)
        self._require_thawed(review.congress_id)
        self._require_subject(subject)
        self._refuse_aurum(subject, "counter-evidence refused")
        if review.status != "open":
            raise CongressError("STATE", "review is closed")
        if not rights_ok:
            raise CongressError("RIGHTS", "counter-evidence requires an explicit rights grant")
        if not body.strip():
            raise CongressError("GATE", "counter-evidence must be entered explicitly")
        item = {"subject": subject, "body": body, "dissent": bool(dissent), "sha256": _sha({"body": body, "subject": subject})}
        review.counter_evidence.append(item)
        self._log("review_evidence", review_id=review_id)
        return asdict(review)

    def close_review(
        self,
        *,
        review_id: str,
        closer: str,
        outcome: str,
        rights_ok: bool,
        quorum_ok: bool,
        audit_ok: bool,
        amendment: str = "",
    ) -> dict[str, Any]:
        review = self._review(review_id)
        decision = self._decision(review.decision_id)
        self._require_thawed(review.congress_id)
        self._require_subject(closer)
        self._refuse_aurum(closer, "review close refused")
        if review.status != "open":
            raise CongressError("STATE", "review already closed")
        if outcome not in REVIEW_OUTCOMES:
            raise CongressError("GATE", "outcome must be upheld, amended, remanded, or revoked")
        if not (rights_ok and quorum_ok and audit_ok):
            raise CongressError("GATE", "rights_ok, quorum_ok, and audit_ok must all be explicit true")
        if decision.sha256 != review.original_sha256:
            raise CongressError("HASH", "original decision hash changed")
        if outcome == "amended" and not amendment.strip():
            raise CongressError("GATE", "amended outcome requires explicit amendment text")
        review.status = "closed"
        review.outcome = outcome
        review.amendment = amendment
        review.outcome_sha256 = _sha({"review_id": review_id, "outcome": outcome, "amendment": amendment, "original": decision.sha256})
        review.link_sha256 = _sha({"original_sha256": decision.sha256, "outcome_sha256": review.outcome_sha256})
        self._log("review_close", review_id=review_id, outcome=outcome, link_sha256=review.link_sha256)
        verified = self.verify_review_chain(review_id)
        return asdict(review) | {
            "original_unchanged": True,
            "original_sha256": decision.sha256,
            "original_body": decision.body,
            "chain_ok": verified["ok"],
        }

    def verify_review_chain(self, review_id: str) -> dict[str, Any]:
        review = self._review(review_id)
        decision = self._decision(review.decision_id)
        expected_decision = _sha({"decision_id": decision.decision_id, "body": decision.body})
        if decision.sha256 != expected_decision or review.original_sha256 != decision.sha256:
            raise CongressError("HASH", "decision hash chain broken")
        for item in review.counter_evidence:
            expected_item = _sha({"body": item.get("body"), "subject": item.get("subject")})
            if item.get("sha256") != expected_item:
                raise CongressError("HASH", "counter-evidence hash chain broken")
        if review.status != "closed":
            return {"ok": True, "review_id": review_id, "status": review.status, "original_sha256": decision.sha256}
        if not review.outcome_sha256 or not review.link_sha256:
            raise CongressError("HASH", "closed review is missing hash links")
        expected_outcome = _sha(
            {
                "review_id": review_id,
                "outcome": review.outcome,
                "amendment": review.amendment,
                "original": decision.sha256,
            }
        )
        if review.outcome_sha256 != expected_outcome:
            raise CongressError("HASH", "review outcome hash does not match the recorded outcome")
        expected_link = _sha({"original_sha256": decision.sha256, "outcome_sha256": review.outcome_sha256})
        if review.link_sha256 != expected_link:
            raise CongressError("HASH", "review link hash does not match the original decision")
        return {
            "ok": True,
            "review_id": review_id,
            "status": review.status,
            "original_sha256": decision.sha256,
            "outcome_sha256": review.outcome_sha256,
            "link_sha256": review.link_sha256,
            "original_unchanged": True,
        }

    def create_artifact(self, *, owner: str, congress_id: str, body: str, scope: list[str], rights_ok: bool) -> dict[str, Any]:
        self._require_thawed(congress_id)
        self._require_subject(owner)
        self._refuse_aurum(owner, "artifact refused")
        if not rights_ok:
            raise CongressError("RIGHTS", "artifact creation requires an explicit rights grant")
        self._refuse_secret_payload(body)
        if not body.strip() or not scope:
            raise CongressError("GATE", "artifact body and scope must be entered explicitly")
        artifact = CognitionArtifact(
            artifact_id=_id("cog"),
            owner=owner,
            congress_id=congress_id,
            body=body,
            scope=list(scope),
            sha256=_sha({"body": body, "owner": owner, "scope": scope}),
        )
        self.artifacts[artifact.artifact_id] = artifact
        self._log("artifact", artifact_id=artifact.artifact_id)
        return asdict(artifact)

    def grant_share(
        self,
        *,
        owner: str,
        recipient: str,
        artifact_id: str,
        scope: list[str],
        owner_grant: bool,
    ) -> dict[str, Any]:
        artifact = self._artifact(artifact_id)
        self._require_thawed(artifact.congress_id)
        self._require_subject(owner)
        self._require_subject(recipient)
        self._refuse_aurum(owner, "share refused")
        self._refuse_aurum(recipient, "share refused")
        if owner != artifact.owner:
            raise CongressError("RIGHTS", "only the artifact owner can grant a share")
        if not owner_grant:
            raise CongressError("RIGHTS", "share grant requires an explicit owner_grant")
        if not scope or not set(scope).issubset(set(artifact.scope)):
            raise CongressError("RIGHTS", "share scope must be a subset of the artifact scope")
        grant = ShareGrant(
            grant_id=_id("shr"),
            artifact_id=artifact_id,
            owner=owner,
            recipient=recipient,
            scope=list(scope),
        )
        self.shares[grant.grant_id] = grant
        self._log("share", grant_id=grant.grant_id)
        return asdict(grant) | {"private_key_copied": False}

    def read_share(self, *, reader: str, grant_id: str) -> dict[str, Any]:
        grant = self.shares.get(grant_id)
        if grant is None:
            raise CongressError("NOT_FOUND", "share grant")
        artifact = self._artifact(grant.artifact_id)
        self._require_thawed(artifact.congress_id)
        self._require_subject(reader)
        self._refuse_aurum(reader, "shared cognition refused")
        if grant.revoked:
            raise CongressError("RIGHTS", "share grant revoked")
        if reader != grant.recipient and reader != grant.owner:
            raise CongressError("RIGHTS", "reader is not authorized for this share")
        return {
            "grant_id": grant_id,
            "artifact_id": artifact.artifact_id,
            "body": artifact.body,
            "scope": list(grant.scope),
            "sha256": artifact.sha256,
            "private_key_copied": False,
        }

    def revoke_share(self, *, owner: str, grant_id: str, owner_grant: bool) -> dict[str, Any]:
        grant = self.shares.get(grant_id)
        if grant is None:
            raise CongressError("NOT_FOUND", "share grant")
        if owner != grant.owner:
            raise CongressError("RIGHTS", "only the owner can revoke a share")
        if not owner_grant:
            raise CongressError("RIGHTS", "revoke requires an explicit owner_grant")
        grant.revoked = True
        self._log("share_revoke", grant_id=grant_id)
        return asdict(grant)

    def snapshot(self) -> dict[str, Any]:
        return {
            "phase6_started": True,
            "phase6_status": PHASE6_STATUS,
            "perspectives": {k: asdict(v) for k, v in self.perspectives.items()},
            "decisions": {k: asdict(v) for k, v in self.decisions.items()},
            "reviews": {k: asdict(v) for k, v in self.reviews.items()},
            "artifacts": {k: asdict(v) for k, v in self.artifacts.items()},
            "shares": {k: asdict(v) for k, v in self.shares.items()},
            "audit_tail": self.audit[-40:],
            "consensus_forced": False,
            "production_clearance": False,
            "live_market": 0,
            "native_vid": False,
        }

    def persist(self) -> Path:
        path = self.root / "phase6_state.json"
        path.write_text(json.dumps(self.snapshot(), indent=2, ensure_ascii=False), encoding="utf-8")
        return path

    def _load(self) -> None:
        path = self.root / "phase6_state.json"
        if not path.is_file():
            return
        data = json.loads(path.read_text(encoding="utf-8"))

        def _fields(cls, raw: dict[str, Any]) -> dict[str, Any]:
            allowed = set(cls.__dataclass_fields__)
            return {k: v for k, v in raw.items() if k in allowed}

        for pid, raw in (data.get("perspectives") or {}).items():
            self.perspectives[pid] = Perspective(**_fields(Perspective, raw))
        for did, raw in (data.get("decisions") or {}).items():
            self.decisions[did] = DecisionRecord(**_fields(DecisionRecord, raw))
        for rid, raw in (data.get("reviews") or {}).items():
            self.reviews[rid] = DecisionReview(**_fields(DecisionReview, raw))
        for aid, raw in (data.get("artifacts") or {}).items():
            self.artifacts[aid] = CognitionArtifact(**_fields(CognitionArtifact, raw))
        for gid, raw in (data.get("shares") or {}).items():
            self.shares[gid] = ShareGrant(**_fields(ShareGrant, raw))
        self.audit = list(data.get("audit_tail") or [])

    def _principal(self, entity_id: str) -> Any:
        principal = self.principals.get(entity_id)
        if principal is None:
            raise CongressError("NOT_FOUND", f"unknown subject {entity_id}")
        if getattr(principal, "revoked", False):
            raise CongressError("REVOKED", f"subject revoked {entity_id}")
        return principal

    def _require_subject(self, entity_id: str) -> None:
        self._principal(entity_id)

    def _refuse_aurum(self, entity_id: str, message: str) -> None:
        principal = self.principals.get(entity_id)
        isolation = str(getattr(principal, "isolation", "") or "") if principal is not None else ""
        if isolation == AURUM_ISOLATION:
            raise CongressError("AURUM", f"AURUM VITA isolation: {message}")

    def _require_thawed(self, congress_id: Optional[str]) -> None:
        if congress_id and self.congress_freeze(congress_id):
            raise CongressError("FROZEN", "phase 6 ordinary work refused while congress frozen")

    def _refuse_secret_payload(self, body: str) -> None:
        lowered = body.lower()
        if any(key in lowered for key in FORBIDDEN_SHARE_KEYS):
            raise CongressError("RIGHTS", "private keys and credentials cannot be copied into shared cognition")

    def _decision(self, decision_id: str) -> DecisionRecord:
        if decision_id not in self.decisions:
            raise CongressError("NOT_FOUND", "decision")
        return self.decisions[decision_id]

    def _review(self, review_id: str) -> DecisionReview:
        if review_id not in self.reviews:
            raise CongressError("NOT_FOUND", "review")
        return self.reviews[review_id]

    def _artifact(self, artifact_id: str) -> CognitionArtifact:
        if artifact_id not in self.artifacts:
            raise CongressError("NOT_FOUND", "artifact")
        return self.artifacts[artifact_id]

    def _log(self, kind: str, **payload: Any) -> None:
        self.audit.append({"kind": kind, "ts": time.time(), **payload})
