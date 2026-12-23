"""Independent local media-track registry for audio, video, and screen.

LiveKit-style lifecycle events (publish, mute, unmute, stop, disconnect) sync
into this registry. A live remote SFU room is a separate verification and is
not claimed by the local sync path alone.
"""
from __future__ import annotations

import json
import secrets
import time
from pathlib import Path
from typing import Any, Optional

from .engine import CongressError

TRACK_KINDS = {"audio", "video", "screen"}
TRACK_STATES = {"published", "muted", "stopped"}
SYNC_EVENTS = {"publish", "mute", "unmute", "stop", "disconnect"}


class MediaTrackRegistry:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "tracks.json"
        self.tracks: dict[str, dict[str, Any]] = {}
        self.livekit_events = 0
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        self.tracks = dict(payload.get("tracks") or {})
        self.livekit_events = int(payload.get("livekit_events") or 0)

    def persist(self) -> None:
        self.path.write_text(
            json.dumps({"tracks": self.tracks, "livekit_events": self.livekit_events}, indent=2),
            encoding="utf-8",
        )

    def publish(
        self,
        *,
        meeting_id: str,
        owner: str,
        kind: str,
        label: str = "",
        track_key: str = "",
        source: str = "host",
    ) -> dict[str, Any]:
        if kind not in TRACK_KINDS:
            raise CongressError("TRACK", f"unsupported track kind {kind}")
        if track_key:
            existing = self._by_key(meeting_id, track_key)
            if existing and existing["state"] != "stopped":
                existing["state"] = "published"
                existing["updated_at"] = time.time()
                existing["label"] = label or existing["label"]
                self.persist()
                return dict(existing)
        track_id = "trk_" + secrets.token_hex(6)
        row = {
            "track_id": track_id,
            "track_key": track_key or track_id,
            "meeting_id": meeting_id,
            "owner": owner,
            "kind": kind,
            "label": label or kind,
            "state": "published",
            "source": source,
            "created_at": time.time(),
            "updated_at": time.time(),
        }
        self.tracks[track_id] = row
        self.persist()
        return dict(row)

    def set_state(self, track_id: str, state: str) -> dict[str, Any]:
        if state not in TRACK_STATES:
            raise CongressError("TRACK", f"unsupported track state {state}")
        row = self.tracks.get(track_id)
        if row is None:
            raise CongressError("NOT_FOUND", "track")
        if row["state"] == "stopped" and state != "stopped":
            raise CongressError("TRACK", "stopped tracks cannot be revived")
        row["state"] = state
        row["updated_at"] = time.time()
        self.persist()
        return dict(row)

    def sync_event(self, event: dict[str, Any]) -> dict[str, Any]:
        kind_event = str(event.get("event") or "")
        if kind_event not in SYNC_EVENTS:
            raise CongressError("TRACK", f"unsupported sync event {kind_event}")
        meeting_id = str(event.get("meeting_id") or "")
        if not meeting_id:
            raise CongressError("TRACK", "meeting_id required")
        self.livekit_events += 1
        if kind_event == "disconnect":
            stopped = []
            for row in self.tracks.values():
                if row["meeting_id"] == meeting_id and row["state"] != "stopped":
                    row["state"] = "stopped"
                    row["updated_at"] = time.time()
                    stopped.append(row["track_id"])
            self.persist()
            return {"event": "disconnect", "meeting_id": meeting_id, "stopped": stopped, "diagnostics": self.diagnostics(meeting_id)}
        owner = str(event.get("owner") or "local")
        kind = str(event.get("kind") or "")
        track_key = str(event.get("track_key") or "")
        if not track_key:
            raise CongressError("TRACK", "track_key required")
        if kind_event == "publish":
            row = self.publish(
                meeting_id=meeting_id,
                owner=owner,
                kind=kind,
                label=str(event.get("label") or ""),
                track_key=track_key,
                source="livekit",
            )
            return {"event": "publish", "track": row, "diagnostics": self.diagnostics(meeting_id)}
        row = self._by_key(meeting_id, track_key)
        if row is None:
            raise CongressError("NOT_FOUND", "track")
        state = {"mute": "muted", "unmute": "published", "stop": "stopped"}[kind_event]
        updated = self.set_state(row["track_id"], state)
        return {"event": kind_event, "track": updated, "diagnostics": self.diagnostics(meeting_id)}

    def diagnostics(self, meeting_id: Optional[str] = None) -> dict[str, Any]:
        rows = [dict(v) for v in self.tracks.values() if meeting_id is None or v["meeting_id"] == meeting_id]
        live = [r for r in rows if r["state"] in {"published", "muted"}]
        kinds = sorted({r["kind"] for r in live})
        bound = self.livekit_events > 0
        return {
            "tracks": rows,
            "live_count": len(live),
            "simultaneous_kinds": kinds,
            "independent_tracks": True,
            "livekit_session_bound": bound,
            "livekit_events": self.livekit_events,
            "media_multi_track": "PARTIAL",
            "remaining_gap": "Registry sync is wired; LOCAL_READY requires a live local multi-track room verification",
        }

    def _by_key(self, meeting_id: str, track_key: str) -> Optional[dict[str, Any]]:
        for row in self.tracks.values():
            if row["meeting_id"] == meeting_id and row.get("track_key") == track_key and row["state"] != "stopped":
                return row
        return None
