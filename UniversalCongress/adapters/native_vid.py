"""Configurable remote Native V-ID HTTP/JSON client.

native_vid is true only when a configured endpoint is reachable and its health
response identifies itself as a Native V-ID service. Otherwise the host falls
back to local-ed25519-attest and keeps native_vid=false.
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional

from ..engine import CongressError

PROTOCOL = "vlens-native-vid-1"


def configured_endpoint(store_root: Optional[Path] = None) -> str:
    env = (os.environ.get("NATIVE_VID_ENDPOINT") or "").strip()
    if env:
        return env.rstrip("/")
    if store_root is not None:
        cfg = Path(store_root) / "native_vid.json"
        if cfg.is_file():
            try:
                data = json.loads(cfg.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                data = {}
            endpoint = str(data.get("endpoint") or "").strip().rstrip("/")
            if endpoint:
                return endpoint
        if (Path(store_root) / "vid_live.json").is_file():
            return "http://127.0.0.1:7791"
    return ""


class NativeVIDClient:
    def __init__(self, endpoint: str = "", timeout: float = 0.6):
        self.endpoint = endpoint.rstrip("/")
        self.timeout = timeout

    def probe(self) -> dict[str, Any]:
        if not self.endpoint:
            return {
                "native_vid": False,
                "configured": False,
                "reachable": False,
                "auth_class": "local-ed25519-attest",
                "remaining": "Native V-ID authentication service is not present",
            }
        try:
            health = self._request("GET", "/health")
        except Exception as exc:  # noqa: BLE001
            return {
                "native_vid": False,
                "configured": True,
                "reachable": False,
                "endpoint": self.endpoint,
                "auth_class": "local-ed25519-attest",
                "remaining": f"Native V-ID endpoint unreachable: {type(exc).__name__}",
            }
        claimed = bool(health.get("ok")) and bool(health.get("native_vid"))
        return {
            "native_vid": claimed,
            "configured": True,
            "reachable": True,
            "endpoint": self.endpoint,
            "health": health,
            "auth_class": "native-vid" if claimed else "local-ed25519-attest",
            "remaining": "" if claimed else "Configured endpoint did not identify itself as Native V-ID",
        }

    def challenge(self, entity_id: str) -> dict[str, Any]:
        self._require_live()
        return self._request("POST", "/v1/challenge", {"entity_id": entity_id})

    def attest(self, entity_id: str, challenge: str, signature_b64: str) -> dict[str, Any]:
        self._require_live()
        return self._request(
            "POST",
            "/v1/attest",
            {"entity_id": entity_id, "challenge": challenge, "signature_b64": signature_b64},
        )

    def verify(self, token: str) -> dict[str, Any]:
        self._require_live()
        return self._request("POST", "/v1/verify", {"token": token})

    def revoke(self, token: str) -> dict[str, Any]:
        self._require_live()
        return self._request("POST", "/v1/revoke", {"token": token})

    def _require_live(self) -> None:
        status = self.probe()
        if not status.get("native_vid"):
            raise CongressError("NATIVE_VID", status.get("remaining") or "Native V-ID unavailable")

    def _request(self, method: str, path: str, body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        data = None if body is None else json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            self.endpoint + path,
            data=data,
            method=method,
            headers={"Content-Type": "application/json", "Accept": "application/json"},
        )
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            raise CongressError("NATIVE_VID", f"HTTP {exc.code}: {raw[:200]}") from exc
        payload = json.loads(raw) if raw else {}
        if not isinstance(payload, dict):
            raise CongressError("NATIVE_VID", "Native V-ID response was not a JSON object")
        return payload
