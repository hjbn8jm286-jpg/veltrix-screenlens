"""Live MeetingService adapter — realtime session plane only."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Optional


def load_local_host_credential() -> dict[str, Any]:
    """Load host credential from ClassroomLens Application Support. Never log secrets."""
    path = Path.home() / "Library/Application Support/ClassroomLens/MeetingService/credentials.json"
    if not path.is_file():
        return {"ok": False, "error": "credentials.json missing", "path": str(path)}
    data = json.loads(path.read_text(encoding="utf-8"))
    host = data.get("host")
    if not host:
        return {"ok": False, "error": "host field missing"}
    return {
        "ok": True,
        "path": str(path),
        "host": host,
        "key_present": bool(data.get("key")),
        "secret_present": bool(data.get("secret")),
        "host_fingerprint": __import__("hashlib").sha256(host.encode()).hexdigest()[:16],
    }


class MeetingServiceAdapter:
    """Talks to existing ClassroomLens MeetingService. Does not start a second production service."""

    def __init__(self, base: str = "http://127.0.0.1:7888"):
        self.base = base.rstrip("/")

    def health(self) -> dict[str, Any]:
        return self._get("/health")

    def _get(self, path: str) -> dict[str, Any]:
        req = urllib.request.Request(self.base + path, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=3) as resp:
                body = resp.read().decode("utf-8")
                return {
                    "ok": True,
                    "status": resp.status,
                    "body": json.loads(body) if body.startswith("{") else body,
                }
        except urllib.error.URLError as exc:
            return {"ok": False, "error": str(exc), "runtime": "blocked"}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def post_action(
        self,
        action: str,
        payload: dict[str, Any],
        token: Optional[str] = None,
        *,
        retries: int = 8,
    ) -> dict[str, Any]:
        data = json.dumps(payload).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        last: dict[str, Any] = {"ok": False, "error": "no_attempt"}
        for attempt in range(retries):
            req = urllib.request.Request(
                self.base + f"/v1/{action}", data=data, headers=headers, method="POST"
            )
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    body = resp.read().decode("utf-8")
                    try:
                        parsed = json.loads(body)
                    except json.JSONDecodeError:
                        parsed = body
                    return {
                        "ok": True,
                        "status": resp.status,
                        "body": parsed,
                        "runtime": "host-bridge",
                        "attempts": attempt + 1,
                    }
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")
                last = {
                    "ok": False,
                    "status": exc.code,
                    "error": detail,
                    "runtime": "host-bridge",
                    "note": "HTTP error from live MeetingService — not simulated success",
                    "attempts": attempt + 1,
                }
                # Live rate limit — exponential backoff; do not invent success.
                if exc.code == 429 and attempt + 1 < retries:
                    time.sleep(min(8.0, 1.2 * (2 ** attempt)))
                    continue
                return last
            except urllib.error.URLError as exc:
                return {"ok": False, "error": str(exc), "runtime": "blocked", "attempts": attempt + 1}
        return last

    def redact_member(self, body: dict[str, Any]) -> dict[str, Any]:
        """Remove session tokens from evidence."""
        if not isinstance(body, dict):
            return {"redacted": True}
        out = {k: v for k, v in body.items() if k not in {"session", "token"}}
        if "session" in body:
            out["session_sha16"] = __import__("hashlib").sha256(
                str(body["session"]).encode()
            ).hexdigest()[:16]
        return out

    def e2e_create_invite_join_leave(self) -> dict[str, Any]:
        """Real create→invite→join→state→leave→end against live 7888. Secrets redacted."""
        steps: list[dict[str, Any]] = []
        health = self.health()
        steps.append({"step": "health", **health})
        if not health.get("ok"):
            return {"ok": False, "steps": steps, "blocked": "MeetingService health failed"}

        cred = load_local_host_credential()
        steps.append(
            {
                "step": "load_host_credential",
                "ok": cred.get("ok"),
                "host_fingerprint": cred.get("host_fingerprint"),
                "path": cred.get("path"),
                "secret_logged": False,
            }
        )
        if not cred.get("ok"):
            return {"ok": False, "steps": steps, "blocked": "host credential unavailable"}

        created = self.post_action(
            "create", {"name": "UC-Phase2-Host"}, token=cred["host"]
        )
        steps.append(
            {
                "step": "create",
                "ok": created.get("ok"),
                "status": created.get("status"),
                "error": created.get("error"),
                "body": self.redact_member(created.get("body") or {}),
            }
        )
        if not created.get("ok"):
            return {
                "ok": False,
                "steps": steps,
                "note": "create failed — often LiveKit/room API; recorded honestly",
            }

        admin_body = created["body"]
        admin_token = admin_body.get("session") or admin_body.get("token")
        room = admin_body.get("room") or admin_body.get("id")

        invited = self.post_action("invite", {"role": "listener"}, token=admin_token)
        invite_body: dict[str, Any] = {}
        if invited.get("ok") and isinstance(invited.get("body"), dict):
            invite_body = {
                "expires": invited["body"].get("expires"),
                "address": invited["body"].get("address"),
                "code_sha16": __import__("hashlib")
                .sha256(str(invited["body"].get("code", "")).encode())
                .hexdigest()[:16],
            }
        steps.append(
            {
                "step": "invite",
                "ok": invited.get("ok"),
                "status": invited.get("status"),
                "error": invited.get("error"),
                "body": invite_body,
            }
        )
        if not invited.get("ok"):
            return {"ok": False, "steps": steps}

        code = invited["body"]["code"]
        joined = self.post_action("join", {"name": "UC-Phase2-Guest", "code": code})
        steps.append(
            {
                "step": "join",
                "ok": joined.get("ok"),
                "status": joined.get("status"),
                "error": joined.get("error"),
                "body": self.redact_member(joined.get("body") or {}),
            }
        )
        if not joined.get("ok"):
            return {"ok": False, "steps": steps}

        guest_token = joined["body"].get("session") or joined["body"].get("token")
        state = self.post_action("state", {}, token=admin_token)
        members = []
        if state.get("ok") and isinstance(state.get("body"), dict):
            members = [
                {"id": m.get("id"), "name": m.get("name"), "role": m.get("role")}
                for m in state["body"].get("members", [])
            ]
        steps.append({"step": "state", "ok": state.get("ok"), "members": members, "room": room})

        left = self.post_action("leave", {}, token=guest_token)
        steps.append(
            {
                "step": "leave",
                "ok": left.get("ok"),
                "status": left.get("status"),
                "error": left.get("error"),
            }
        )

        ended = self.post_action("end", {}, token=admin_token)
        steps.append(
            {
                "step": "end",
                "ok": ended.get("ok"),
                "status": ended.get("status"),
                "error": ended.get("error"),
            }
        )

        # reject path: join with used/invalid code
        reuse = self.post_action("join", {"name": "Replay", "code": code})
        steps.append(
            {
                "step": "replay_invite_rejected",
                "ok": not reuse.get("ok"),
                "status": reuse.get("status"),
                "error": reuse.get("error"),
            }
        )

        ok = all(
            s.get("ok")
            for s in steps
            if s["step"]
            in {"health", "load_host_credential", "create", "invite", "join", "state", "leave", "end", "replay_invite_rejected"}
        )
        return {"ok": ok, "steps": steps, "runtime": "host-bridge", "live_market": 0}
