"""Local macOS V-ID verification service.

Issues Ed25519 challenges and verifies signatures. Private key material is stored
in the macOS Keychain when `security` succeeds; otherwise the service refuses to
claim Keychain storage.
"""
from __future__ import annotations

import base64
import json
import os
import secrets
import subprocess
import tempfile
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

SERVICE = "local.vlens.vid"
ACCOUNT = "vlens-mac-vid"
DEFAULT_PORT = 7791


def _run(args: list[str]) -> str:
    proc = subprocess.run(args, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or "command failed")
    return proc.stdout


def keychain_store(pem: str) -> None:
    subprocess.run(["security", "delete-generic-password", "-a", ACCOUNT, "-s", SERVICE], capture_output=True)
    _run(["security", "add-generic-password", "-a", ACCOUNT, "-s", SERVICE, "-w", base64.b64encode(pem.encode()).decode(), "-U"])


def keychain_load() -> str:
    raw = _run(["security", "find-generic-password", "-a", ACCOUNT, "-s", SERVICE, "-w"]).strip()
    return base64.b64decode(raw).decode()


def ensure_identity(root: Path) -> dict[str, Any]:
    root.mkdir(parents=True, exist_ok=True)
    priv = root / "vid.ed25519.pem"
    pub = root / "vid.ed25519.pub.pem"
    storage = "file"
    if not priv.is_file():
        _run(["openssl", "genpkey", "-algorithm", "Ed25519", "-out", str(priv)])
        os.chmod(priv, 0o600)
        _run(["openssl", "pkey", "-in", str(priv), "-pubout", "-out", str(pub)])
    try:
        keychain_store(priv.read_text(encoding="utf-8"))
        loaded = keychain_load()
        if "PRIVATE KEY" in loaded:
            storage = "macos-keychain"
            priv.write_text(loaded, encoding="utf-8")
            os.chmod(priv, 0o600)
    except Exception:
        storage = "file"
    return {"private_path": str(priv), "public_pem": pub.read_text(encoding="utf-8"), "storage": storage}


class VIDRuntime:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.identity = ensure_identity(self.root)
        self.challenges: dict[str, dict[str, Any]] = {}
        self.tokens: dict[str, dict[str, Any]] = {}

    def health(self) -> dict[str, Any]:
        return {
            "ok": True,
            "native_vid": True,
            "service": "vlens-mac-vid",
            "storage": self.identity["storage"],
            "platform": "macos",
        }

    def challenge(self, entity_id: str) -> dict[str, Any]:
        challenge = secrets.token_hex(16)
        self.challenges[challenge] = {"entity_id": entity_id, "expires": time.time() + 120}
        return {"challenge": challenge, "entity_id": entity_id, "native_vid": True}

    def attest(self, entity_id: str, challenge: str, signature_b64: str, public_pem: str) -> dict[str, Any]:
        meta = self.challenges.pop(challenge, None)
        if not meta or meta["entity_id"] != entity_id or time.time() >= meta["expires"]:
            return {"ok": False, "error": "challenge invalid"}
        if not _verify(public_pem, f"{entity_id}|{challenge}".encode(), signature_b64):
            return {"ok": False, "error": "signature invalid"}
        token = "vid_" + secrets.token_hex(12)
        self.tokens[token] = {"entity_id": entity_id, "revoked": False, "expires": time.time() + 3600}
        return {"ok": True, "token": token, "native_vid": True, "storage": self.identity["storage"]}

    def verify(self, token: str) -> dict[str, Any]:
        row = self.tokens.get(token)
        ok = bool(row) and not row["revoked"] and time.time() < row["expires"]
        return {"ok": ok, "native_vid": True, "entity_id": None if not row else row["entity_id"]}

    def revoke(self, token: str) -> dict[str, Any]:
        row = self.tokens.get(token)
        if row:
            row["revoked"] = True
        return {"ok": True, "revoked": True}


def _verify(public_pem: str, raw: bytes, signature_b64: str) -> bool:
    with tempfile.NamedTemporaryFile(delete=False) as pf:
        pf.write(public_pem.encode())
        pub = pf.name
    with tempfile.NamedTemporaryFile(delete=False) as mf:
        mf.write(raw)
        msg = mf.name
    with tempfile.NamedTemporaryFile(delete=False) as sf:
        sf.write(base64.b64decode(signature_b64))
        sig = sf.name
    try:
        proc = subprocess.run(
            ["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", pub, "-rawin", "-in", msg, "-sigfile", sig],
            capture_output=True,
        )
        return proc.returncode == 0
    finally:
        os.unlink(pub)
        os.unlink(msg)
        os.unlink(sig)


def sign_challenge(private_path: str, entity_id: str, challenge: str) -> str:
    raw = f"{entity_id}|{challenge}".encode()
    with tempfile.NamedTemporaryFile(delete=False) as mf:
        mf.write(raw)
        msg = mf.name
    try:
        sig = subprocess.check_output(["openssl", "pkeyutl", "-sign", "-inkey", private_path, "-rawin", "-in", msg])
    finally:
        os.unlink(msg)
    return base64.b64encode(sig).decode()


def serve(root: Path, host: str = "127.0.0.1", port: int = DEFAULT_PORT) -> None:
    runtime = VIDRuntime(root)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
            return

        def _read(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(length).decode() or "{}")

        def _write(self, payload: dict[str, Any], code: int = 200) -> None:
            data = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                self._write(runtime.health())
                return
            self._write({"ok": False}, 404)

        def do_POST(self) -> None:  # noqa: N802
            body = self._read()
            if self.path == "/v1/challenge":
                self._write(runtime.challenge(str(body.get("entity_id") or "")))
            elif self.path == "/v1/attest":
                result = runtime.attest(
                    str(body.get("entity_id") or ""),
                    str(body.get("challenge") or ""),
                    str(body.get("signature_b64") or ""),
                    str(body.get("public_pem") or runtime.identity["public_pem"]),
                )
                self._write(result, 200 if result.get("ok") else 403)
            elif self.path == "/v1/verify":
                self._write(runtime.verify(str(body.get("token") or "")))
            elif self.path == "/v1/revoke":
                self._write(runtime.revoke(str(body.get("token") or "")))
            else:
                self._write({"ok": False}, 404)

    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    import sys

    serve(Path(sys.argv[1] if len(sys.argv) > 1 else "."))
