"""Live local multi-track verification against MeetingService and LiveKit."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from .adapters.meeting_service import MeetingServiceAdapter, load_local_host_credential
from .mac_services import start_meeting


async def _publish_and_receive(url: str, pub_token: str, sub_token: str) -> dict[str, Any]:
    from livekit import rtc

    received = {"video": 0, "audio": 0}

    sub = rtc.Room()

    @sub.on("track_subscribed")
    def _on_track(track, publication, participant):  # noqa: ANN001
        if track.kind == rtc.TrackKind.KIND_VIDEO:
            received["video"] += 1
        elif track.kind == rtc.TrackKind.KIND_AUDIO:
            received["audio"] += 1

    await asyncio.wait_for(sub.connect(url, sub_token), 15)
    pub = rtc.Room()
    await asyncio.wait_for(pub.connect(url, pub_token), 15)

    video_source = rtc.VideoSource(320, 180)
    video_track = rtc.LocalVideoTrack.create_video_track("camera", video_source)
    screen_source = rtc.VideoSource(320, 180)
    screen_track = rtc.LocalVideoTrack.create_video_track("screen", screen_source)
    audio_source = rtc.AudioSource(48000, 1)
    audio_track = rtc.LocalAudioTrack.create_audio_track("microphone", audio_source)
    frame = rtc.VideoFrame(320, 180, rtc.VideoBufferType.RGBA, bytes([32, 96, 160, 255]) * (320 * 180))
    video_source.capture_frame(frame)
    screen_source.capture_frame(frame)
    await pub.local_participant.publish_track(video_track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_CAMERA))
    await pub.local_participant.publish_track(screen_track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_SCREENSHARE))
    await pub.local_participant.publish_track(audio_track, rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))

    for _ in range(8):
        video_source.capture_frame(frame)
        screen_source.capture_frame(frame)
        await asyncio.sleep(0.05)
    audio = rtc.AudioFrame.create(48000, 1, 480)
    for _ in range(8):
        await audio_source.capture_frame(audio)
        await asyncio.sleep(0.02)
    await asyncio.sleep(1.0)
    pubs = list(pub.local_participant.track_publications.values())
    kinds = sorted({str(p.kind) for p in pubs})
    await pub.disconnect()
    await sub.disconnect()
    return {
        "published": len(pubs),
        "publication_kinds": kinds,
        "received_video_tracks": received["video"],
        "received_audio_tracks": received["audio"],
    }


def verify_live_multitrack(repo_root: Path, store: Path) -> dict[str, Any]:
    started = start_meeting(repo_root)
    if not started.get("ok"):
        return {"ok": False, "error": started.get("error") or "MeetingService unavailable"}
    meeting = MeetingServiceAdapter()
    cred = load_local_host_credential()
    if not cred.get("ok"):
        return {"ok": False, "error": "host credential unavailable"}
    created = meeting.post_action("create", {"name": "MacHost"}, token=cred["host"], retries=2)
    if not created.get("ok"):
        return {"ok": False, "error": created.get("error"), "step": "create"}
    admin = created["body"]
    invited = meeting.post_action("invite", {"role": "listener"}, token=admin["session"], retries=2)
    if not invited.get("ok"):
        return {"ok": False, "error": invited.get("error"), "step": "invite"}
    joined = meeting.post_action("join", {"name": "MacListener", "code": invited["body"]["code"]}, retries=2)
    if not joined.get("ok"):
        return {"ok": False, "error": joined.get("error"), "step": "join"}
    admin_media = meeting.post_action("media", {}, token=admin["session"], retries=2)
    listener_media = meeting.post_action("media", {}, token=joined["body"]["session"], retries=2)
    if not admin_media.get("ok") or not listener_media.get("ok"):
        return {"ok": False, "error": "media token failed"}
    url = admin_media["body"]["url"]
    # Admin publishes on the down lane in this MeetingService.
    result = asyncio.run(_publish_and_receive(url, admin_media["body"]["down"], listener_media["body"]["down"]))
    ok = result["published"] >= 3 and result["received_video_tracks"] >= 1 and result["received_audio_tracks"] >= 1
    evidence = {
        "ok": ok,
        "room": admin.get("room"),
        "mode": "local",
        "result": result,
        "remote_configured": False,
    }
    store.mkdir(parents=True, exist_ok=True)
    (store / "media_live.json").write_text(json.dumps(evidence, indent=2), encoding="utf-8")
    meeting.post_action("end", {}, token=admin["session"], retries=1)
    return evidence
