"""Start and probe local Mac services used by V-Lens."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

MEETING_RUNTIME = Path.home() / "Library/Application Support/ClassroomLens/MeetingService"


def _health(url: str) -> bool:
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=1.5) as resp:
            return resp.status == 200
    except Exception:
        return False


def meeting_status() -> dict[str, Any]:
    ok = _health("http://127.0.0.1:7888/health")
    return {"ok": ok, "url": "http://127.0.0.1:7888", "mode": "local"}


def start_meeting(repo_root: Path) -> dict[str, Any]:
    if meeting_status()["ok"]:
        return meeting_status() | {"started": False}
    cred_path = MEETING_RUNTIME / "credentials.json"
    server = MEETING_RUNTIME / "livekit-server"
    venv = MEETING_RUNTIME / "venv/bin/python"
    if not (cred_path.is_file() and server.is_file() and venv.is_file()):
        return {"ok": False, "error": "MeetingService runtime is not installed"}
    cred = json.loads(cred_path.read_text(encoding="utf-8"))
    env = os.environ.copy()
    env.update(
        {
            "LIVEKIT_URL": "http://127.0.0.1:7880",
            "MEETING_PUBLIC_WS": "ws://127.0.0.1:7888",
            "MEETING_DATA": str(MEETING_RUNTIME),
            "MEETING_PORT": "7888",
            "LIVEKIT_API_KEY": cred["key"],
            "LIVEKIT_API_SECRET": cred["secret"],
            "MEETING_HOST_KEY": cred["host"],
        }
    )
    subprocess.Popen([str(server), "--config", str(MEETING_RUNTIME / "livekit.yaml"), "--node-ip", "127.0.0.1"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.Popen([str(venv), str(repo_root / "MeetingService/service.py")], cwd=str(repo_root / "MeetingService"), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(40):
        if meeting_status()["ok"]:
            return meeting_status() | {"started": True}
        time.sleep(0.25)
    return {"ok": False, "error": "MeetingService did not become healthy"}


def start_vid(store: Path) -> dict[str, Any]:
    if _health("http://127.0.0.1:7791/health"):
        return {"ok": True, "endpoint": "http://127.0.0.1:7791", "started": False}
    subprocess.Popen([sys.executable, "-B", "-m", "UniversalCongress.vid_service", str(store / "vid")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(20):
        if _health("http://127.0.0.1:7791/health"):
            cfg = store / "native_vid.json"
            cfg.write_text(json.dumps({"endpoint": "http://127.0.0.1:7791", "local": True}), encoding="utf-8")
            return {"ok": True, "endpoint": "http://127.0.0.1:7791", "started": True}
        time.sleep(0.15)
    return {"ok": False, "error": "local V-ID service did not start"}


def start_bridge(store: Path, node_id: str, port: int) -> dict[str, Any]:
    url = f"http://127.0.0.1:{port}"
    if _health(url + "/health"):
        return {"ok": True, "url": url, "started": False}
    subprocess.Popen(
        [sys.executable, "-B", "-m", "UniversalCongress.bridge_node", str(store / f"bridge-{node_id}"), node_id, str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(20):
        if _health(url + "/health"):
            return {"ok": True, "url": url, "started": True}
        time.sleep(0.15)
    return {"ok": False, "error": "bridge node did not start"}


def status(store: Path) -> dict[str, Any]:
    media_evidence = store / "media_live.json"
    bridge_evidence = store / "bridge_live.json"
    vid_evidence = store / "vid_live.json"
    return {
        "meeting": meeting_status(),
        "vid": {"ok": _health("http://127.0.0.1:7791/health"), "endpoint": "http://127.0.0.1:7791"},
        "bridge": {"ok": _health("http://127.0.0.1:7792/health"), "url": "http://127.0.0.1:7792"},
        "media_live": json.loads(media_evidence.read_text()) if media_evidence.is_file() else {"ok": False},
        "bridge_live": json.loads(bridge_evidence.read_text()) if bridge_evidence.is_file() else {"ok": False},
        "vid_live": json.loads(vid_evidence.read_text()) if vid_evidence.is_file() else {"ok": False},
        "platform": "macos",
    }
