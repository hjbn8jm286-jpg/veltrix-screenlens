"""Local signed passports on top of host Ed25519 keys.

This is local-ed25519-attest passport issuance, verification, and revocation.
It is not the Native V-ID service. native_vid stays false until that external
service exists and is verified.
"""
from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from pathlib import Path
from typing import Any, Optional

from .engine import CongressError
from .identity import IdentityRegistry, _run


class LocalPassportStore:
    def __init__(self, root: Path, ids: IdentityRegistry):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.ids = ids
        self.path = self.root / "passports.json"
        self.passports: dict[str, dict[str, Any]] = {}
        self._load()

    def _load(self) -> None:
        if self.path.is_file():
            self.passports = json.loads(self.path.read_text(encoding="utf-8"))

    def persist(self) -> None:
        self.path.write_text(json.dumps(self.passports, indent=2), encoding="utf-8")

    def issue(self, entity_id: str, *, audience: str, ttl_s: int = 3600) -> dict[str, Any]:
        principal = self.ids.principals.get(entity_id)
        if principal is None or principal.revoked:
            raise CongressError("REVOKED", "cannot issue passport for missing or revoked subject")
        passport_id = "psp_" + secrets.token_hex(8)
        body = {
            "passport_id": passport_id,
            "entity_id": entity_id,
            "audience": audience,
            "generation": principal.generation,
            "issued_at": time.time(),
            "expires_at": time.time() + int(ttl_s),
            "isolation": principal.isolation,
            "native_vid": False,
            "auth_class": "local-ed25519-attest",
        }
        raw = json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")
        body["signature_b64"] = self._sign(principal.private_path, raw)
        body["revoked"] = False
        self.passports[passport_id] = body
        self.persist()
        return dict(body)

    def verify(self, passport_id: str, *, audience: Optional[str] = None) -> dict[str, Any]:
        row = self.passports.get(passport_id)
        if row is None:
            raise CongressError("NOT_FOUND", "passport")
        if row.get("revoked"):
            raise CongressError("REVOKED", "passport revoked")
        principal = self.ids.principals.get(row["entity_id"])
        if principal is None or principal.revoked:
            raise CongressError("REVOKED", "subject revoked")
        if int(principal.generation) != int(row["generation"]):
            raise CongressError("REVOKED", "passport generation is stale")
        if time.time() >= float(row["expires_at"]):
            raise CongressError("EXPIRED", "passport expired")
        if audience is not None and row.get("audience") != audience:
            raise CongressError("AUDIENCE", "passport audience mismatch")
        signed = {k: v for k, v in row.items() if k not in {"signature_b64", "revoked"}}
        raw = json.dumps(signed, sort_keys=True, separators=(",", ":")).encode("utf-8")
        self._verify(principal.public_pem, raw, row["signature_b64"])
        return {"ok": True, "passport_id": passport_id, "entity_id": row["entity_id"], "native_vid": False}

    def revoke(self, passport_id: str) -> dict[str, Any]:
        row = self.passports.get(passport_id)
        if row is None:
            raise CongressError("NOT_FOUND", "passport")
        row["revoked"] = True
        self.persist()
        return {"passport_id": passport_id, "revoked": True, "native_vid": False}

    def snapshot(self) -> dict[str, Any]:
        return {
            "passports": {
                pid: {k: v for k, v in row.items() if k != "signature_b64"} | {"signature_present": bool(row.get("signature_b64"))}
                for pid, row in self.passports.items()
            },
            "native_vid": False,
            "auth_class": "local-ed25519-attest",
            "remaining_external_requirement": "Native V-ID authentication service is not present; local Ed25519 passports are not Native V-ID",
        }

    def _sign(self, private_path: str, raw: bytes) -> str:
        import os
        import tempfile

        with tempfile.NamedTemporaryFile(delete=False) as tf:
            tf.write(raw)
            tf.flush()
            msg_path = tf.name
        try:
            sig = _run(["openssl", "pkeyutl", "-sign", "-inkey", private_path, "-rawin", "-in", msg_path])
        finally:
            os.unlink(msg_path)
        return base64.b64encode(sig).decode("ascii")

    def _verify(self, public_pem: str, raw: bytes, signature_b64: str) -> None:
        import os
        import tempfile

        with tempfile.NamedTemporaryFile(delete=False) as pf:
            pf.write(public_pem.encode("utf-8"))
            pf.flush()
            pub_path = pf.name
        with tempfile.NamedTemporaryFile(delete=False) as mf:
            mf.write(raw)
            mf.flush()
            msg_path = mf.name
        with tempfile.NamedTemporaryFile(delete=False) as sf:
            sf.write(base64.b64decode(signature_b64))
            sf.flush()
            sig_path = sf.name
        try:
            _run(
                [
                    "openssl",
                    "pkeyutl",
                    "-verify",
                    "-pubin",
                    "-inkey",
                    pub_path,
                    "-rawin",
                    "-in",
                    msg_path,
                    "-sigfile",
                    sig_path,
                ]
            )
        except RuntimeError as exc:
            raise CongressError("SIGNATURE", "passport signature invalid") from exc
        finally:
            os.unlink(pub_path)
            os.unlink(msg_path)
            os.unlink(sig_path)
        hashlib.sha256(raw).hexdigest()
