"""Independent local media-track registry for audio, video, and screen.

Tracks can be published together, muted, and stopped. This host registry is
not yet bound to the LiveKit meeting session, so media_multi_track stays PARTIAL.
"""
from __future__ import annotations

import secrets
import time
from pathlib import Path
from typing import Any, Optional

from .engine import CongressError

TRACK_KINDS = {"audio", "video", "screen"}
TRACK_STATES = {"published", "muted", "stopped"}


class MediaTrackRegistry:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.tracks: dict[str, dict[str, Any]] = {}

    def publish(self, *, meeting_id: str, owner: str, kind: str, label: str = "") -> dict[str, Any]:
        if kind not in TRACK_KINDS:
            raise CongressError("TRACK", f"unsupported track kind {kind}")
        track_id = "trk_" + secrets.token_hex(6)
        row = {
            "track_id": track_id,
            "meeting_id": meeting_id,
            "owner": owner,
            "kind": kind,
            "label": label or kind,
            "state": "published",
            "created_at": time.time(),
            "updated_at": time.time(),
        }
        self.tracks[track_id] = row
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
        return dict(row)

    def diagnostics(self, meeting_id: Optional[str] = None) -> dict[str, Any]:
        rows = [dict(v) for v in self.tracks.values() if meeting_id is None or v["meeting_id"] == meeting_id]
        live = [r for r in rows if r["state"] in {"published", "muted"}]
        kinds = sorted({r["kind"] for r in live})
        return {
            "tracks": rows,
            "live_count": len(live),
            "simultaneous_kinds": kinds,
            "independent_tracks": True,
            "livekit_session_bound": False,
            "media_multi_track": "PARTIAL",
            "remaining_gap": "LiveKit meeting tracks are not synchronized into this host registry",
        }
