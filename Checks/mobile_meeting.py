"""Exercise invited native Apple clients against an isolated, real classroom.

Pass a build-for-testing .xctestrun and one or more destination IDs. For physical
devices provide --lan with the hostname on the trusted local meeting certificate,
and --node-ip with the Mac's LAN address. Invitations are temporary test data.
"""

import argparse
import asyncio
import json
import os
from pathlib import Path
import plistlib
import ssl
import subprocess
import sys
import tempfile

import aiohttp
from aiohttp import web
from livekit import rtc
import numpy as np

SERVICE = Path(__file__).resolve().parents[1] / "MeetingService"
sys.path.insert(0, str(SERVICE))
from service import Meetings


async def exercise(args, credentials, local, endpoint):
    async with aiohttp.ClientSession() as http:

        async def call(action, token, **body):
            async with http.post(
                local + "/v1/" + action,
                json=body,
                headers={"Authorization": "Bearer " + token},
            ) as res:
                if res.status != 200:
                    raise RuntimeError(f"{action} returned {res.status}")
                return await res.json()

        host = (
            await call("create", credentials["host"], name="Mobile integration host")
        )["session"]
        media = await call("media", host)
        output, inputs = rtc.Room(), rtc.Room()
        reader_tasks, jobs = [], []
        counters = {}

        @inputs.on("track_subscribed")
        def subscribed(track, publication, participant):
            async def read():
                key = (participant.name, track.kind)
                stream = (
                    rtc.AudioStream(track, capacity=3)
                    if track.kind == rtc.TrackKind.KIND_AUDIO
                    else rtc.VideoStream(track, capacity=1)
                )
                try:
                    async for _ in stream:
                        counters[key] = counters.get(key, 0) + 1
                finally:
                    await stream.aclose()

            reader_tasks.append(asyncio.create_task(read()))

        drive = None
        try:
            await output.connect(media["url"], media["down"])
            await inputs.connect(media["url"], media["up"])
            video = rtc.VideoSource(320, 180)
            audio = rtc.AudioSource(48000, 1, queue_size_ms=40)
            await output.local_participant.publish_track(
                rtc.LocalVideoTrack.create_video_track("classroom", video),
                rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_CAMERA),
            )
            await output.local_participant.publish_track(
                rtc.LocalAudioTrack.create_audio_track("teacher", audio),
                rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE),
            )
            tone = (
                (np.sin(2 * np.pi * 400 * np.arange(960) / 48000) * 7000)
                .astype(np.int16)
                .tobytes()
            )
            images = [
                rtc.VideoFrame(
                    320,
                    180,
                    rtc.VideoBufferType.RGBA,
                    bytes([i, i, i, 255]) * (320 * 180),
                )
                for i in (24, 210)
            ]

            async def media_loop():
                tick = 0
                while True:
                    if tick % 2 == 0:
                        video.capture_frame(images[tick // 10 % 2])
                    await audio.capture_frame(rtc.AudioFrame(tone, 48000, 1, 960))
                    tick += 1
                    await asyncio.sleep(0.02)

            drive = asyncio.create_task(media_loop())
            await call("caption", host, text="Mobile captions")
            for index, device in enumerate(args.devices):
                # Camera permission belongs to one seat; observers receive no publish grant.
                role = "camera" if index == 0 else "listener"
                invite = (await call("invite", host, role=role))["code"]
                second = (await call("invite", host, role="listener"))["code"]
                plan = plistlib.loads(args.xctestrun.read_bytes())
                plan["ScreenLensNativeTests"]["EnvironmentVariables"].update(
                    SCREENLENS_MOBILE_TEST_URL=endpoint,
                    SCREENLENS_MOBILE_TEST_INVITE=invite,
                    SCREENLENS_MOBILE_TEST_REJOIN=second,
                )
                # __TESTROOT__ in Apple's plan refers to its containing directory.
                fd, path = tempfile.mkstemp(
                    prefix="MobileRoom-", suffix=".xctestrun", dir=args.xctestrun.parent
                )
                with os.fdopen(fd, "wb") as handle:
                    plistlib.dump(plan, handle)
                result = args.results / f"device-{index}.xcresult"
                log = (args.results / f"device-{index}.log").open("w")
                try:
                    proc = await asyncio.create_subprocess_exec(
                        "xcodebuild",
                        "test-without-building",
                        "-xctestrun",
                        path,
                        "-destination",
                        "id=" + device,
                        "-destination-timeout",
                        "20",
                        "-parallel-testing-enabled",
                        "NO",
                        "-only-testing:ScreenLensNativeTests/NativeReceiverTests/testInvitedMobileClassroom",
                        "-resultBundlePath",
                        str(result),
                        stdout=log,
                        stderr=subprocess.STDOUT,
                    )
                except BaseException:
                    Path(path).unlink(missing_ok=True)
                    raise
                finally:
                    log.close()
                jobs.append((proc, Path(path)))
            handled = set()
            deadline = asyncio.get_running_loop().time() + args.timeout
            while any(proc.returncode is None for proc, _ in jobs):
                if asyncio.get_running_loop().time() > deadline:
                    raise TimeoutError("Device test exceeded deadline")
                state = await call("state", host)
                for message in state["chat"]:
                    if message["id"] in handled:
                        continue
                    user = next(
                        (m for m in state["members"] if m["name"] == message["name"]),
                        None,
                    )
                    if not user:
                        continue
                    if message["text"] == "Mobile media verified" and user["hand"] == 1:
                        await call(
                            "permission", host, target=user["id"], on=True, kind="audio"
                        )
                    elif message["text"] == "Remove this test member":
                        await call("remove", host, target=user["id"])
                    handled.add(message["id"])
                await asyncio.sleep(0.3)
            for (name, kind), n in counters.items():
                print(
                    f"Mac received {n} decoded {'audio blocks' if kind==rtc.TrackKind.KIND_AUDIO else 'video frames'} from {name}"
                )
            for index, (proc, _) in enumerate(jobs):
                print(f"Device {index} xcodebuild exit {proc.returncode}")
            if any(proc.returncode for proc, _ in jobs):
                raise RuntimeError("See individual XCTest results")
            visits = (await call("audit", host))["visits"]
            assert sum(
                v["lane"] == "down"
                and v["name"] != "Mobile integration host"
                and v["left_at"] is not None
                for v in visits
            ) >= 2 * len(jobs), visits
            print(
                "Passed mobile admission, decoded media, shared caption, permissions, removal, fresh invitation and attendance."
            )
        finally:
            for proc, path in jobs:
                if proc.returncode is None:
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), 10)
                    except asyncio.TimeoutError:
                        proc.kill()
                        await proc.wait()
                path.unlink(missing_ok=True)
            for task in reader_tasks + ([drive] if drive else []):
                task.cancel()
            await asyncio.gather(
                *reader_tasks, *([drive] if drive else []), return_exceptions=True
            )
            await asyncio.gather(output.disconnect(), inputs.disconnect())
            await call("end", host)


async def main(args):
    args.results.mkdir(parents=True, exist_ok=False)
    base = args.port
    local = f"http://127.0.0.1:{base}"
    endpoint = f"https://{args.lan}:{base+4}" if args.lan else local
    os.environ.setdefault("DEVELOPER_DIR", "/Applications/Xcode.app/Contents/Developer")
    if args.lan:
        os.environ["MEETING_LAN_ADDRESS"] = endpoint
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        subprocess.run(
            [
                sys.executable,
                str(SERVICE / "configure.py"),
                tmp,
                "--port",
                str(base),
                "--signal-port",
                str(base + 1),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        credentials = json.loads((directory / "credentials.json").read_text())
        binary = Path(
            os.environ.get(
                "LIVEKIT_BINARY",
                str(
                    Path.home()
                    / "Library/Application Support/ClassroomLens/MeetingService/livekit-server"
                ),
            )
        )
        with (args.results / "media.log").open("w") as log:
            sfu = await asyncio.create_subprocess_exec(
                str(binary),
                "--config",
                str(directory / "livekit.yaml"),
                "--node-ip",
                args.node_ip,
                stdout=log,
                stderr=log,
            )
        runner = None
        try:
            service = Meetings(
                directory,
                credentials["key"],
                credentials["secret"],
                credentials["host"],
                local.replace("http", "ws"),
                f"http://127.0.0.1:{base+1}",
            )
            runner = web.AppRunner(service.app(), access_log=None)
            await runner.setup()
            await web.TCPSite(runner, "127.0.0.1", base).start()
            if args.lan:
                ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ctx.load_cert_chain(
                    args.certs / "server.crt", args.certs / "server.key"
                )
                await web.TCPSite(
                    runner, args.node_ip, base + 4, ssl_context=ctx
                ).start()
            for _ in range(60):
                try:
                    _, w = await asyncio.open_connection("127.0.0.1", base + 1)
                    w.close()
                    await w.wait_closed()
                    break
                except OSError:
                    await asyncio.sleep(0.1)
            assert sfu.returncode is None, "SFU startup failed"
            await exercise(args, credentials, local, endpoint)
        finally:
            if runner:
                await runner.cleanup()
            if sfu.returncode is None:
                sfu.terminate()
            await sfu.wait()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("xctestrun", type=Path)
    p.add_argument("results", type=Path)
    p.add_argument("devices", nargs="+")
    p.add_argument("--port", type=int, default=18140)
    p.add_argument("--timeout", type=int, default=180)
    p.add_argument("--lan")
    p.add_argument("--node-ip", default="127.0.0.1")
    p.add_argument(
        "--certs",
        type=Path,
        default=Path.home()
        / "Library/Application Support/ClassroomLens/MeetingService-LAN",
    )
    asyncio.run(main(p.parse_args()))
