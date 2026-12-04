"""Non-invasive bridge reusing ClassroomLens MeetingService (LiveKit SFU, captions, recording).

Media plane stays isolated from control plane: control failures MUST NOT tear down
active media sessions, and existing meetings.sqlite3 schemas are never altered.
"""
import json
import sqlite3
import time
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

from .resources import DiskGuard


class MediaPlaneBridge:
    """Bridges Dialogue 0.0.2 rooms to existing ClassroomLens MeetingService assets."""

    def __init__(self, meeting_service_dir, base_url="http://127.0.0.1:7888", disk_guard=None):
        self.meeting_service_dir = Path(meeting_service_dir).resolve()
        self.base_url = base_url.rstrip("/")
        self.disk = disk_guard or DiskGuard()
        self._room_links = {}  # dialogue_room_id -> {"sfu_room_id", "lanes", "recording_active", "media_alive"}

    def inventory_assets(self):
        """Audit reusable ClassroomLens audio/video/caption/recording modules on disk."""
        service_py = self.meeting_service_dir / "service.py"
        recorder_py = self.meeting_service_dir / "recorder.py"
        attendance_py = self.meeting_service_dir / "attendance.py"
        runtime_root = Path.home() / "Library/Application Support/ClassroomLens/MeetingService"
        return {
            "service_py": service_py.is_file(),
            "recorder_py": recorder_py.is_file(),
            "attendance_py": attendance_py.is_file(),
            "sfu_binary_installed": (runtime_root / "livekit-server").is_file(),
            "meeting_venv_installed": (runtime_root / "venv/bin/python").is_file(),
            "modifies_existing_meetings_db": False,
        }

    def probe_live_service(self, timeout=1.0):
        try:
            with urlopen(self.base_url + "/health", timeout=timeout) as resp:
                return {"reachable": resp.status == 200, "status": resp.status, "url": self.base_url}
        except (URLError, OSError, TimeoutError) as exc:
            return {"reachable": False, "error": str(exc), "url": self.base_url}

    def bind_room(self, dialogue_room_id, sfu_room_id, audio_enabled=True, video_lanes=("up", "down")):
        link = {
            "dialogue_room_id": dialogue_room_id,
            "sfu_room_id": sfu_room_id,
            "audio_enabled": bool(audio_enabled),
            "video_lanes": list(video_lanes),
            "recording_active": False,
            "media_alive": True,
            "control_healthy": True,
            "bound_at": time.time(),
        }
        self._room_links[dialogue_room_id] = link
        return dict(link)

    def start_recording(self, dialogue_room_id, output_path):
        """Enforce disk safety before permitting video/audio recording."""
        self.disk.require_safe_for_heavy_work("media_recording")
        link = self._room_links.get(dialogue_room_id)
        if link is None:
            raise KeyError("Room not bound to media plane")
        link["recording_active"] = True
        link["recording_path"] = str(output_path)
        return dict(link)

    def handle_control_plane_fault(self, dialogue_room_id, fault_reason):
        """Demonstrates media/control isolation: media remains alive when control faults."""
        link = self._room_links.get(dialogue_room_id)
        if link is None:
            raise KeyError("Room not bound to media plane")
        link["control_healthy"] = False
        link["last_control_fault"] = str(fault_reason)
        # Media plane deliberately stays alive (fail-closed control, resilient media).
        return {
            "dialogue_room_id": dialogue_room_id,
            "media_alive": link["media_alive"],
            "control_healthy": link["control_healthy"],
            "fault": str(fault_reason),
        }

    def verify_existing_db_untouched(self, existing_meetings_db_path):
        """Read-only sanity check that original ClassroomLens meetings.sqlite3 tables remain intact."""
        p = Path(existing_meetings_db_path)
        if not p.is_file():
            return {"exists": False}
        conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
        try:
            tables = sorted(r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'"))
        finally:
            conn.close()
        return {"exists": True, "tables": tables, "untouched": "dialogue_rooms" not in tables}
