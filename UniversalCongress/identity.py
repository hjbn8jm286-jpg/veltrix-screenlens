"""Unified subject identity for PERSONA CONGRESS.

Honest auth classes:
- local-ed25519-attest: challenge/response with OpenSSL Ed25519 (host-bridge)
- NOT Native V-ID service (see Universalis/Prisma V-ID-BLOCK)
- test-not-vid style string IDs alone are REJECTED for privileged actions

UEM/UER/UEA/UEP/UECS: structural reuse of Persona vocabulary; runtime here is
host-bridge local attest, not a claim of full Native Persona stack.
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Optional


class SubjectKind(str, Enum):
    HUMAN = "human"
    AGENT = "agent"
    APPLICATION = "application"
    PLUGIN = "plugin"
    FILE = "file"
    PROJECT = "project"
    FEDERATION_DOMAIN = "federation_domain"
    CONGRESS = "congress"
    COMPOSITE = "composite"


class CapabilityStatus(str, Enum):
    IMPLEMENTED = "implemented"
    PARTIAL = "partial"
    NOT_IMPLEMENTED = "not_implemented"


KIND_STATUS: dict[SubjectKind, CapabilityStatus] = {
    SubjectKind.HUMAN: CapabilityStatus.PARTIAL,  # attest ok; no external IdP
    SubjectKind.AGENT: CapabilityStatus.PARTIAL,
    SubjectKind.APPLICATION: CapabilityStatus.PARTIAL,
    SubjectKind.PLUGIN: CapabilityStatus.PARTIAL,
    SubjectKind.FILE: CapabilityStatus.NOT_IMPLEMENTED,  # Phase 3 Spectrum
    SubjectKind.PROJECT: CapabilityStatus.PARTIAL,
    SubjectKind.FEDERATION_DOMAIN: CapabilityStatus.PARTIAL,
    SubjectKind.CONGRESS: CapabilityStatus.IMPLEMENTED,  # logical congress subject
    SubjectKind.COMPOSITE: CapabilityStatus.NOT_IMPLEMENTED,
}


AUTH_CLASS = "local-ed25519-attest"
AUTH_NOT = "NOT_NATIVE_VID"


def _run(cmd: list[str], data: bytes | None = None) -> bytes:
    proc = subprocess.run(cmd, input=data, capture_output=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode("utf-8", errors="replace") or "openssl failed")
    return proc.stdout


@dataclass
class Principal:
    entity_id: str
    kind: SubjectKind
    display: str
    public_pem: str
    # private material stays on disk under store; not exported in snapshots by default
    private_path: str
    auth_class: str = AUTH_CLASS
    native_vid: bool = False
    capability_status: CapabilityStatus = CapabilityStatus.PARTIAL
    generation: int = 1
    revoked: bool = False
    scopes: tuple[str, ...] = ("participate",)
    budget_units: int = 0
    context_id: str = field(default_factory=lambda: "ctx_" + secrets.token_hex(8))
    mailbox: str = field(default_factory=lambda: "mbox_" + secrets.token_hex(8))
    created_at: float = field(default_factory=time.time)
    # Explicit isolation classification. Empty means ordinary.
    # AURUM VITA isolation uses this marker; display-name substrings are only a secondary heuristic.
    isolation: str = ""

    def public_record(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "kind": self.kind.value,
            "display": self.display,
            "auth_class": self.auth_class,
            "native_vid": self.native_vid,
            "capability_status": self.capability_status.value,
            "generation": self.generation,
            "revoked": self.revoked,
            "scopes": list(self.scopes),
            "budget_units": self.budget_units,
            "context_id": self.context_id,
            "mailbox": self.mailbox,
            "isolation": self.isolation,
            "pubkey_sha256": hashlib.sha256(self.public_pem.encode()).hexdigest(),
        }


@dataclass
class SessionProof:
    entity_id: str
    challenge: str
    signature_b64: str
    generation: int
    issued_at: float
    expires_at: float
    nonce: str

    def valid(self, now: Optional[float] = None) -> bool:
        now = time.time() if now is None else now
        return now < self.expires_at


class IdentityRegistry:
    """Ed25519 local attestation registry — does not claim Native V-ID."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.principals: dict[str, Principal] = {}
        self._challenges: dict[str, dict[str, Any]] = {}
        self._used_nonces: set[str] = set()

    def register(
        self,
        kind: SubjectKind,
        display: str,
        scopes: tuple[str, ...] = ("participate",),
        budget_units: int = 0,
        isolation: str = "",
    ) -> Principal:
        status = KIND_STATUS[kind]
        if status == CapabilityStatus.NOT_IMPLEMENTED:
            raise ValueError(f"subject kind {kind.value} is NOT_IMPLEMENTED in Phase 2")
        isolation = (isolation or "").strip()
        if isolation not in {"", "aurum_vita"}:
            raise ValueError(f"unsupported isolation classification {isolation}")
        entity_id = "ent_" + secrets.token_hex(16)
        key_dir = self.root / entity_id
        key_dir.mkdir(parents=True, exist_ok=True)
        priv = key_dir / "ed25519.pem"
        pub = key_dir / "ed25519.pub.pem"
        _run(["openssl", "genpkey", "-algorithm", "Ed25519", "-out", str(priv)])
        os.chmod(priv, 0o600)
        _run(["openssl", "pkey", "-in", str(priv), "-pubout", "-out", str(pub)])
        principal = Principal(
            entity_id=entity_id,
            kind=kind,
            display=display,
            public_pem=pub.read_text(encoding="utf-8"),
            private_path=str(priv),
            capability_status=status,
            scopes=scopes,
            budget_units=budget_units,
            isolation=isolation,
        )
        self.principals[entity_id] = principal
        meta = principal.public_record()
        meta["private_path"] = str(priv)
        meta["public_pem"] = principal.public_pem
        (key_dir / "principal.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return principal

    def issue_challenge(self, entity_id: str) -> dict[str, Any]:
        p = self.principals.get(entity_id)
        if not p or p.revoked:
            raise PermissionError("unknown or revoked principal")
        challenge = secrets.token_hex(32)
        self._challenges[challenge] = {
            "entity_id": entity_id,
            "generation": p.generation,
            "expires": time.time() + 120,
        }
        return {
            "challenge": challenge,
            "entity_id": entity_id,
            "auth_class": AUTH_CLASS,
            "native_vid": False,
            "note": AUTH_NOT,
        }

    def prove(self, entity_id: str, challenge: str) -> SessionProof:
        meta = self._challenges.get(challenge)
        if not meta or meta["entity_id"] != entity_id:
            raise PermissionError("invalid challenge")
        if time.time() >= meta["expires"]:
            raise PermissionError("challenge expired")
        # single use
        del self._challenges[challenge]
        p = self.principals[entity_id]
        if p.revoked or p.generation != meta["generation"]:
            raise PermissionError("stale generation")
        msg = f"{entity_id}|{challenge}|{p.generation}".encode("utf-8")
        # openssl pkeyutl raw ed25519 sign
        with tempfile.NamedTemporaryFile(delete=False) as tf:
            tf.write(msg)
            tf.flush()
            msg_path = tf.name
        try:
            sig = _run(
                [
                    "openssl",
                    "pkeyutl",
                    "-sign",
                    "-inkey",
                    p.private_path,
                    "-rawin",
                    "-in",
                    msg_path,
                ]
            )
        finally:
            os.unlink(msg_path)
        import base64

        nonce = secrets.token_hex(16)
        proof = SessionProof(
            entity_id=entity_id,
            challenge=challenge,
            signature_b64=base64.b64encode(sig).decode("ascii"),
            generation=p.generation,
            issued_at=time.time(),
            expires_at=time.time() + 3600,
            nonce=nonce,
        )
        return proof

    def verify_proof(self, proof: SessionProof, need_scope: Optional[str] = None) -> Principal:
        if proof.nonce in self._used_nonces:
            # allow reuse of session proof within TTL for multiple actions,
            # but reject replay of one-time challenge nonces tracked separately.
            pass
        p = self.principals.get(proof.entity_id)
        if not p or p.revoked:
            raise PermissionError("revoked or missing")
        if p.generation != proof.generation:
            raise PermissionError("generation mismatch")
        if not proof.valid():
            raise PermissionError("proof expired")
        import base64

        msg = f"{proof.entity_id}|{proof.challenge}|{proof.generation}".encode("utf-8")
        sig = base64.b64decode(proof.signature_b64)
        pub_path = Path(p.private_path).with_name("ed25519.pub.pem")
        with tempfile.NamedTemporaryFile(delete=False) as mf:
            mf.write(msg)
            msg_path = mf.name
        with tempfile.NamedTemporaryFile(delete=False) as sf:
            sf.write(sig)
            sig_path = sf.name
        try:
            _run(
                [
                    "openssl",
                    "pkeyutl",
                    "-verify",
                    "-pubin",
                    "-inkey",
                    str(pub_path),
                    "-rawin",
                    "-in",
                    msg_path,
                    "-sigfile",
                    sig_path,
                ]
            )
        finally:
            os.unlink(msg_path)
            os.unlink(sig_path)
        if need_scope and need_scope not in p.scopes and "admin" not in p.scopes:
            raise PermissionError(f"missing scope {need_scope}")
        return p

    def revoke(self, entity_id: str) -> None:
        p = self.principals[entity_id]
        p.revoked = True
        p.generation += 1

    def classify_isolation(self, entity_id: str, isolation: str) -> Principal:
        isolation = (isolation or "").strip()
        if isolation not in {"", "aurum_vita"}:
            raise ValueError(f"unsupported isolation classification {isolation}")
        p = self.principals[entity_id]
        p.isolation = isolation
        meta_path = Path(p.private_path).with_name("principal.json")
        if meta_path.is_file():
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta["isolation"] = isolation
            meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return p

    def authenticate(self, entity_id: str) -> SessionProof:
        """Convenience: challenge + prove for same process (still real crypto)."""
        ch = self.issue_challenge(entity_id)["challenge"]
        return self.prove(entity_id, ch)


def refuse_string_as_vid(candidate: str) -> dict[str, Any]:
    return {
        "accepted": False,
        "reason": "string_id_is_not_vid_authentication",
        "candidate_sha256": hashlib.sha256(candidate.encode()).hexdigest(),
        "required": AUTH_CLASS,
        "native_vid": False,
    }
