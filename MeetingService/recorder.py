"""Record only the administrator's downlink. Capture and encoding run outside the broker."""
import asyncio
import json
import math
import sys
from collections import deque
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageOps
from livekit import rtc


async def record(config):
    audio_only = config["audio"]
    target = Path(config["path"])
    work = target.with_suffix(".part" + target.suffix)
    room = rtc.Room()
    images, samples, tasks = {}, {}, {}
    ended = asyncio.Event()

    async def read(track):
        video = track.kind == rtc.TrackKind.KIND_VIDEO
        if video and audio_only:
            return
        stream = (rtc.VideoStream(track, capacity=1, format=rtc.VideoBufferType.RGBA)
                  if video else rtc.AudioStream(track, capacity=6, frame_size_ms=20))
        try:
            async for event in stream:
                frame = event.frame
                if video:
                    image = Image.frombytes("RGBA", (frame.width, frame.height), bytes(frame.data))
                    angle = int(event.rotation) * 90
                    images[track.sid] = image.rotate(-angle, expand=True) if angle else image
                else:
                    samples.setdefault(track.sid, deque(maxlen=6)).append(bytes(frame.data))
        finally:
            await stream.aclose()
            images.pop(track.sid, None)
            samples.pop(track.sid, None)

    @room.on("track_subscribed")
    def subscribed(track, *_):
        tasks[track.sid] = asyncio.create_task(read(track))

    @room.on("track_unsubscribed")
    def unsubscribed(track, *_):
        task = tasks.pop(track.sid, None)
        if task:
            task.cancel()

    @room.on("disconnected")
    def disconnected(*_):
        ended.set()

    await room.connect(config["url"], config["token"])
    loop = asyncio.get_running_loop()
    # Parent closing the pipe (including a broker crash) also stops and finalizes the file.
    def control():
        sys.stdin.readline()
        loop.remove_reader(sys.stdin)
        ended.set()
    loop.add_reader(sys.stdin, control)
    frame_count = 0
    start = loop.time()
    with av.open(str(work), "w") as container:
        audio = container.add_stream("libopus" if audio_only else "aac", rate=48000)
        audio.layout = "mono"
        if not audio_only:
            video = container.add_stream("libx264", rate=25)
            video.width, video.height, video.pix_fmt = 1280, 720, "yuv420p"
            video.options = {"preset": "veryfast", "tune": "zerolatency", "g": "25"}
        print("ready", flush=True)
        while not ended.is_set() or frame_count == 0:
            index = frame_count
            pcm = np.zeros(1920, dtype=np.int32)
            for queue in list(samples.values()):
                # Bound the live edge to three 40 ms ticks, independently of video.
                for half in range(2):
                    if queue:
                        block = np.frombuffer(queue.popleft(), dtype=np.int16)[:960]
                        pcm[half*960:half*960+len(block)] += block
            sound = av.AudioFrame.from_ndarray(np.clip(pcm,-32768,32767).astype(np.int16)[None,:],format="s16",layout="mono")
            sound.sample_rate, sound.pts, sound.time_base = 48000, index * 1920, Fraction(1,48000)
            for packet in audio.encode(sound):
                container.mux(packet)
            if not audio_only:
                frames = [images[key] for key in sorted(images)[:9]]
                columns = max(1,math.ceil(math.sqrt(len(frames))))
                rows = max(1,math.ceil(len(frames)/columns))
                width, height = 1280//columns,720//rows
                canvas = Image.new("RGB",(1280,720))
                for i, image in enumerate(frames):
                    tile = ImageOps.contain(image,(width,height), Image.Resampling.BILINEAR)
                    canvas.paste(tile,(i%columns*width+(width-tile.width)//2,i//columns*height+(height-tile.height)//2))
                picture = av.VideoFrame.from_image(canvas)
                picture.pts, picture.time_base = index,Fraction(1,25)
                for packet in video.encode(picture):
                    container.mux(packet)
            frame_count += 1
            await asyncio.sleep(max(0,start+frame_count/25-loop.time()))
        for encoder in ([audio] if audio_only else [audio,video]):
            for packet in encoder.encode(None):
                container.mux(packet)
    await room.disconnect()
    for task in tasks.values():
        task.cancel()
    await asyncio.gather(*tasks.values(),return_exceptions=True)
    work.replace(target)


if __name__ == "__main__":
    asyncio.run(record(json.loads(sys.stdin.readline())))
