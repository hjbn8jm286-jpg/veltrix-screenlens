"""Local Mac bridge node with Ed25519 pairing and HTTP event sync."""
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
from urllib import request

DEFAULT_PORT = 7792


def _run(args: list[str]) -> bytes:
    return subprocess.check_output(args)


def ensure_keys(root: Path) -> dict[str, str]:
    root.mkdir(parents=True, exist_ok=True)
    priv = root / "bridge.ed25519.pem"
    pub = root / "bridge.ed25519.pub.pem"
    if not priv.is_file():
        _run(["openssl", "genpkey", "-algorithm", "Ed25519", "-out", str(priv)])
        os.chmod(priv, 0o600)
        _run(["openssl", "pkey", "-in", str(priv), "-pubout", "-out", str(pub)])
    return {"private_path": str(priv), "public_pem": pub.read_text(encoding="utf-8")}


def sign(private_path: str, raw: bytes) -> str:
    with tempfile.NamedTemporaryFile(delete=False) as mf:
        mf.write(raw)
        msg = mf.name
    try:
        sig = _run(["openssl", "pkeyutl", "-sign", "-inkey", private_path, "-rawin", "-in", msg])
    finally:
        os.unlink(msg)
    return base64.b64encode(sig).decode()


def verify(public_pem: str, raw: bytes, signature_b64: str) -> bool:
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


class BridgeRuntime:
    def __init__(self, root: Path, node_id: str):
        self.root = Path(root)
        self.node_id = node_id
        self.keys = ensure_keys(self.root)
        self.peers: dict[str, dict[str, Any]] = {}
        self.events: list[dict[str, Any]] = []
        self.challenges: dict[str, str] = {}

    def health(self) -> dict[str, Any]:
        return {
            "ok": True,
            "node_id": self.node_id,
            "public_pem": self.keys["public_pem"],
            "peers": len(self.peers),
            "platform": "macos",
        }

    def begin_pair(self, peer_id: str, peer_url: str, peer_public_pem: str) -> dict[str, Any]:
        challenge = secrets.token_hex(16)
        self.challenges[peer_id] = challenge
        self.peers[peer_id] = {"peer_id": peer_id, "url": peer_url, "public_pem": peer_public_pem, "paired": False}
        return {"challenge": challenge, "node_id": self.node_id, "public_pem": self.keys["public_pem"]}

    def finish_pair(self, peer_id: str, signature_b64: str) -> dict[str, Any]:
        peer = self.peers.get(peer_id)
        challenge = self.challenges.get(peer_id)
        if not peer or not challenge:
            return {"ok": False, "error": "unknown pair"}
        raw = f"{peer_id}|{challenge}|{self.node_id}".encode()
        if not verify(peer["public_pem"], raw, signature_b64):
            return {"ok": False, "error": "pair signature rejected"}
        peer["paired"] = True
        peer["paired_at"] = time.time()
        return {"ok": True, "peer_id": peer_id, "paired": True}

    def accept_event(self, event: dict[str, Any]) -> dict[str, Any]:
        peer = self.peers.get(str(event.get("source") or ""))
        if not peer or not peer.get("paired"):
            return {"ok": False, "error": "peer not paired"}
        raw = json.dumps({k: v for k, v in event.items() if k != "signature"}, sort_keys=True, separators=(",", ":")).encode()
        if not verify(peer["public_pem"], raw, str(event.get("signature") or "")):
            return {"ok": False, "error": "event signature rejected"}
        self.events.append(event)
        return {"ok": True, "stored": len(self.events)}


def pair_with(local: BridgeRuntime, peer_url: str) -> dict[str, Any]:
    health = json.loads(request.urlopen(peer_url.rstrip("/") + "/health", timeout=2).read().decode())
    peer_id = health["node_id"]
    begun = _post(peer_url, "/v1/pair/begin", {"peer_id": local.node_id, "peer_url": "", "peer_public_pem": local.keys["public_pem"]})
    raw = f"{local.node_id}|{begun['challenge']}|{peer_id}".encode()
    finished = _post(peer_url, "/v1/pair/finish", {"peer_id": local.node_id, "signature_b64": sign(local.keys["private_path"], raw)})
    local.peers[peer_id] = {"peer_id": peer_id, "url": peer_url, "public_pem": health["public_pem"], "paired": bool(finished.get("ok"))}
    return finished


def send_event(local: BridgeRuntime, peer_url: str, kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    event = {"source": local.node_id, "kind": kind, "payload": payload, "ts": time.time()}
    raw = json.dumps(event, sort_keys=True, separators=(",", ":")).encode()
    event["signature"] = sign(local.keys["private_path"], raw)
    return _post(peer_url, "/v1/events", event)


def _post(base: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
    data = json.dumps(body).encode()
    req = request.Request(base.rstrip("/") + path, data=data, method="POST", headers={"Content-Type": "application/json"})
    with request.urlopen(req, timeout=3) as resp:
        return json.loads(resp.read().decode())


def serve(root: Path, node_id: str, host: str = "127.0.0.1", port: int = DEFAULT_PORT) -> None:
    runtime = BridgeRuntime(root, node_id)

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
            elif self.path == "/v1/events":
                self._write({"ok": True, "events": runtime.events[-50:]})
            else:
                self._write({"ok": False}, 404)

        def do_POST(self) -> None:  # noqa: N802
            body = self._read()
            if self.path == "/v1/pair/begin":
                self._write(runtime.begin_pair(str(body.get("peer_id")), str(body.get("peer_url") or ""), str(body.get("peer_public_pem") or "")))
            elif self.path == "/v1/pair/finish":
                result = runtime.finish_pair(str(body.get("peer_id")), str(body.get("signature_b64") or ""))
                self._write(result, 200 if result.get("ok") else 403)
            elif self.path == "/v1/events":
                result = runtime.accept_event(body)
                self._write(result, 200 if result.get("ok") else 403)
            else:
                self._write({"ok": False}, 404)

    print(f"PORT={port}", flush=True)
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    import sys

    serve(Path(sys.argv[1]), sys.argv[2] if len(sys.argv) > 2 else "node-a", port=int(sys.argv[3]) if len(sys.argv) > 3 else DEFAULT_PORT)
