"""Cross-system bridge protocol: loopback plus a two-process HTTP peer transport.

Local test peers are never labeled live external cross-system clearance.
bridge_cross_system stays BLOCKED unless a verified external peer is configured
and connected.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Optional
from urllib.parse import urlparse

from ..engine import CongressError

PROTOCOL = "vlens-cross-bridge-1"


def _canonical(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _digest(payload: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical(payload)).hexdigest()


def sign_envelope(secret: str, envelope: dict[str, Any]) -> str:
    return hmac.new(secret.encode("utf-8"), _canonical(envelope), hashlib.sha256).hexdigest()


def verify_envelope(secret: str, envelope: dict[str, Any], signature: str) -> bool:
    expected = sign_envelope(secret, envelope)
    return hmac.compare_digest(expected, signature or "")


class LoopbackBridge:
    def __init__(self) -> None:
        self.peers: dict[str, dict[str, Any]] = {}
        self.receipts: list[dict[str, Any]] = []

    def register_peer(self, peer_id: str, *, isolation: str = "") -> dict[str, Any]:
        self.peers[peer_id] = {"peer_id": peer_id, "isolation": isolation, "online": True}
        return dict(self.peers[peer_id])

    def dispatch(
        self,
        *,
        source: str,
        target: str,
        action: str,
        payload: dict[str, Any],
        rights_ok: bool,
        source_isolation: str = "",
        target_isolation: str = "",
    ) -> dict[str, Any]:
        _enforce_dispatch(rights_ok, source_isolation, target_isolation)
        if target not in self.peers or not self.peers[target]["online"]:
            raise CongressError("PEER", "target peer is not registered")
        if self.peers[target].get("isolation") == "aurum_vita":
            raise CongressError("AURUM", "AURUM VITA peer refused")
        envelope = _envelope(source, target, action, payload)
        receipt = {
            "ok": True,
            "protocol": PROTOCOL,
            "dispatch_id": envelope["dispatch_id"],
            "target": target,
            "echo_sha256": _digest(envelope),
            "environment": "loopback",
            "cross_system": False,
            "live_external_node": False,
        }
        self.receipts.append(receipt)
        return receipt

    def status(self) -> dict[str, Any]:
        return {
            "protocol": PROTOCOL,
            "implementation": "loopback",
            "peers": list(self.peers.values()),
            "receipts": len(self.receipts),
            "cross_system_execution": "BLOCKED",
            "live_external_node": False,
            "note": "In-repo loopback protocol is implemented; live cross-system execution stays BLOCKED without a verified external node",
        }


def _enforce_dispatch(rights_ok: bool, source_isolation: str, target_isolation: str) -> None:
    if not rights_ok:
        raise CongressError("RIGHTS", "bridge dispatch requires an explicit rights grant")
    if source_isolation == "aurum_vita" or target_isolation == "aurum_vita":
        raise CongressError("AURUM", "AURUM VITA subjects cannot cross the bridge")


def _envelope(source: str, target: str, action: str, payload: dict[str, Any]) -> dict[str, Any]:
    return {
        "protocol": PROTOCOL,
        "dispatch_id": "dsp_" + secrets.token_hex(6),
        "source": source,
        "target": target,
        "action": action,
        "payload": payload,
        "ts": time.time(),
    }


class PeerRuntime:
    def __init__(self, *, peer_id: str, secret: str, isolation: str = ""):
        self.peer_id = peer_id
        self.secret = secret
        self.isolation = isolation
        self.sessions: dict[str, dict[str, Any]] = {}
        self.receipts: list[dict[str, Any]] = []

    def handshake(self, body: dict[str, Any]) -> dict[str, Any]:
        remote_isolation = str(body.get("isolation") or "")
        if self.isolation == "aurum_vita" or remote_isolation == "aurum_vita":
            raise CongressError("AURUM", "AURUM VITA subjects cannot cross the bridge")
        session_id = "ses_" + secrets.token_hex(8)
        challenge = secrets.token_hex(16)
        self.sessions[session_id] = {
            "peer_id": body.get("peer_id"),
            "isolation": remote_isolation,
            "challenge": challenge,
            "ready": False,
        }
        return {"ok": True, "protocol": PROTOCOL, "session_id": session_id, "challenge": challenge, "peer_id": self.peer_id}

    def confirm(self, body: dict[str, Any]) -> dict[str, Any]:
        session = self.sessions.get(str(body.get("session_id") or ""))
        if session is None:
            raise CongressError("PEER", "unknown session")
        proof = str(body.get("proof") or "")
        expected = hmac.new(self.secret.encode("utf-8"), session["challenge"].encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, proof):
            raise CongressError("PEER", "handshake proof rejected")
        session["ready"] = True
        return {"ok": True, "session_id": body["session_id"], "peer_id": self.peer_id}

    def dispatch(self, body: dict[str, Any]) -> dict[str, Any]:
        session = self.sessions.get(str(body.get("session_id") or ""))
        if session is None or not session.get("ready"):
            raise CongressError("PEER", "handshake required")
        envelope = dict(body.get("envelope") or {})
        if not verify_envelope(self.secret, envelope, str(body.get("signature") or "")):
            raise CongressError("PEER", "envelope signature rejected")
        _enforce_dispatch(
            bool(envelope.get("rights_ok")),
            str(envelope.get("source_isolation") or ""),
            str(envelope.get("target_isolation") or self.isolation),
        )
        receipt = {
            "ok": True,
            "protocol": PROTOCOL,
            "dispatch_id": envelope.get("dispatch_id"),
            "echo_sha256": _digest(envelope),
            "environment": "peer-transport",
            "cross_system": False,
            "live_external_node": False,
            "peer_id": self.peer_id,
        }
        self.receipts.append(receipt)
        return receipt


def serve_peer(host: str, port: int, runtime: PeerRuntime) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A003
            return

        def _read(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            return json.loads(raw.decode("utf-8") or "{}")

        def _write(self, code: int, payload: dict[str, Any]) -> None:
            data = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/health":
                self._write(200, {"ok": True, "protocol": PROTOCOL, "peer_id": runtime.peer_id, "live_external_node": False})
                return
            self._write(404, {"ok": False, "error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            try:
                body = self._read()
                if self.path == "/v1/handshake":
                    self._write(200, runtime.handshake(body))
                elif self.path == "/v1/confirm":
                    self._write(200, runtime.confirm(body))
                elif self.path == "/v1/dispatch":
                    self._write(200, runtime.dispatch(body))
                else:
                    self._write(404, {"ok": False, "error": "not found"})
            except CongressError as exc:
                self._write(403, {"ok": False, "error": {"code": exc.code, "message": exc.message}})
            except Exception as exc:  # noqa: BLE001
                self._write(400, {"ok": False, "error": {"code": type(exc).__name__, "message": str(exc)}})

    server = ThreadingHTTPServer((host, port), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


class PeerClient:
    def __init__(self, base: str, *, peer_id: str, secret: str, isolation: str = "", timeout: float = 2.0):
        self.base = base.rstrip("/")
        self.peer_id = peer_id
        self.secret = secret
        self.isolation = isolation
        self.timeout = timeout
        self.session_id = ""

    def handshake(self) -> dict[str, Any]:
        hello = self._post("/v1/handshake", {"peer_id": self.peer_id, "isolation": self.isolation, "nonce": secrets.token_hex(8)})
        proof = hmac.new(self.secret.encode("utf-8"), str(hello["challenge"]).encode("utf-8"), hashlib.sha256).hexdigest()
        confirmed = self._post("/v1/confirm", {"session_id": hello["session_id"], "proof": proof})
        self.session_id = str(confirmed["session_id"])
        return confirmed

    def dispatch(
        self,
        *,
        source: str,
        target: str,
        action: str,
        payload: dict[str, Any],
        rights_ok: bool,
        source_isolation: str = "",
        target_isolation: str = "",
    ) -> dict[str, Any]:
        if not self.session_id:
            self.handshake()
        envelope = _envelope(source, target, action, payload)
        envelope["rights_ok"] = rights_ok
        envelope["source_isolation"] = source_isolation
        envelope["target_isolation"] = target_isolation
        return self._post(
            "/v1/dispatch",
            {"session_id": self.session_id, "envelope": envelope, "signature": sign_envelope(self.secret, envelope)},
        )

    def health(self) -> dict[str, Any]:
        req = urllib.request.Request(self.base + "/health", method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method="POST", headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            payload = json.loads(exc.read().decode("utf-8") or "{}")
            err = payload.get("error") or {}
            raise CongressError(str(err.get("code") or "PEER"), str(err.get("message") or payload)) from exc
        if payload.get("ok") is False:
            err = payload.get("error") or {}
            raise CongressError(str(err.get("code") or "PEER"), str(err.get("message") or payload))
        return payload


def probe_peer_transport() -> dict[str, Any]:
    url = (os.environ.get("BRIDGE_PEER_URL") or "").strip()
    external = (os.environ.get("BRIDGE_PEER_EXTERNAL") or "").strip() == "1"
    if not url:
        return {
            "configured": False,
            "connected": False,
            "external": False,
            "cross_system_execution": "BLOCKED",
            "note": "No verified external peer is configured",
        }
    parsed = urlparse(url)
    local_test = parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    try:
        health = PeerClient(url, peer_id="probe", secret=os.environ.get("BRIDGE_PEER_SECRET") or "probe").health()
        connected = bool(health.get("ok"))
    except Exception as exc:  # noqa: BLE001
        return {
            "configured": True,
            "connected": False,
            "external": False,
            "url": url,
            "error": f"{type(exc).__name__}: {exc}",
            "cross_system_execution": "BLOCKED",
        }
    live = bool(connected and external and not local_test)
    return {
        "configured": True,
        "connected": connected,
        "external": live,
        "local_test_peer": local_test,
        "url": url,
        "health": health,
        "cross_system_execution": "OK" if live else "BLOCKED",
        "note": "Local test peers are not live external cross-system clearance",
    }


def live_bridge_status(probe: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    peer = probe_peer_transport()
    return {
        "cross_system_execution": peer["cross_system_execution"],
        "live_external_node": bool(peer.get("external")),
        "loopback_protocol": PROTOCOL,
        "peer_transport": peer,
        "probe": probe or {},
    }


def main(argv: Optional[list[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] != "serve":
        print("usage: python3 -m UniversalCongress.adapters.cross_bridge serve --port 0 --secret SECRET --peer-id ID")
        return 2
    port = 0
    secret = os.environ.get("BRIDGE_PEER_SECRET") or ""
    peer_id = "peer-local"
    isolation = ""
    host = "127.0.0.1"
    idx = 1
    while idx < len(args):
        if args[idx] == "--port":
            port = int(args[idx + 1]); idx += 2
        elif args[idx] == "--secret":
            secret = args[idx + 1]; idx += 2
        elif args[idx] == "--peer-id":
            peer_id = args[idx + 1]; idx += 2
        elif args[idx] == "--isolation":
            isolation = args[idx + 1]; idx += 2
        elif args[idx] == "--host":
            host = args[idx + 1]; idx += 2
        else:
            idx += 1
    if not secret:
        print("secret required", file=sys.stderr)
        return 2
    runtime = PeerRuntime(peer_id=peer_id, secret=secret, isolation=isolation)
    server = serve_peer(host, port, runtime)
    print(f"PORT={server.server_address[1]}", flush=True)
    try:
        while True:
            time.sleep(0.2)
    except KeyboardInterrupt:
        server.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
