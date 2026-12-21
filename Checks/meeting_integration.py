"""Real WebRTC smoke test against isolated local SFU + broker processes and temporary state."""
import asyncio
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import aiohttp
import av
import numpy as np
from livekit import rtc

HERE = Path(__file__).resolve().parent
ROOT = HERE if HERE.name == "MeetingService" else HERE.parent / "MeetingService"
BASE="http://127.0.0.1:17888"


async def run(owner):
    rooms, sources, senders = [], [], []
    paused_video=set()
    pending=[]
    async with aiohttp.ClientSession() as client:
        async def call(action,session="",expected=200,**kw):
            async with client.post(BASE+"/v1/"+action,json=kw,headers={"Authorization":"Bearer "+session}) as r:
                assert r.status==expected,(action,r.status,(await r.text())[:200])
                if expected==200:return await r.json()
        async def connect(credentials,lane):
            room=rtc.Room()
            streams={}
            @room.on("track_subscribed")
            def subscribed(track,pub,peer):
                async def sample():
                    stream=rtc.VideoStream(track,capacity=1) if track.kind==rtc.TrackKind.KIND_VIDEO else rtc.AudioStream(track,capacity=3)
                    try:
                        async for event in stream:
                            streams[track.name]=streams.get(track.name,0)+1
                    finally:await stream.aclose()
                pending.append(asyncio.create_task(sample()))
            rooms.append(room)
            await asyncio.wait_for(room.connect(credentials["url"],credentials[lane]),15)
            return room,streams
        async def publish(room,prefix):
            video=rtc.VideoSource(320,180)
            audio=rtc.AudioSource(48000,1,queue_size_ms=40)
            sources.extend([video,audio])
            v=rtc.LocalVideoTrack.create_video_track(prefix+"-video",video)
            a=rtc.LocalAudioTrack.create_audio_track(prefix+"-audio",audio)
            await room.local_participant.publish_track(v,rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_CAMERA))
            await room.local_participant.publish_track(a,rtc.TrackPublishOptions(source=rtc.TrackSource.SOURCE_MICROPHONE))
            tone=(np.sin(2*np.pi*400*np.arange(960)/48000)*8000).astype(np.int16).tobytes()
            async def drive():
                index=0
                while True:
                    if index%2==0 and prefix not in paused_video:video.capture_frame(rtc.VideoFrame(320,180,rtc.VideoBufferType.RGBA,bytes([130,80,40,255])*(320*180)))
                    await audio.capture_frame(rtc.AudioFrame(tone,48000,1,960))
                    index+=1;await asyncio.sleep(.02)
            senders.append(asyncio.create_task(drive()))
        async def until(predicate):
            for _ in range(100):
                if predicate():return
                await asyncio.sleep(.1)
            raise AssertionError("Media delivery timed out")
        host=None
        try:
            await call("create","bad",403,name="denied")
            host=await call("create",owner,name="Local test host");h=host["session"]
            async def join(role):
                code=(await call("invite",h,role=role))["code"]
                seat=await call("join",name="Test "+role,code=code)
                await call("join",expected=403,name="Reuse",code=code)
                return seat
            cam=await join("camera");student=await join("listener");c=cam["session"];s=student["session"]
            await call("invite",s,403);await call("remove",c,403,target=host["id"]);await call("record",s,403)
            hm=await call("media",h);cm=await call("media",c);sm=await call("media",s)
            assert "up" not in sm
            hostIn,hi=await connect(hm,"up");hostOut,_=await connect(hm,"down")
            camera,_=await connect(cm,"up");camListen,cl=await connect(cm,"down");listener,ls=await connect(sm,"down")
            await publish(camera,"uplink");await publish(hostOut,"lesson")
            await until(lambda:all(d.get(pre+"-audio",0)>3 and d.get(pre+"-video",0)>2 for d,pre in [(hi,"uplink"),(cl,"lesson"),(ls,"lesson")]))
            assert "uplink-video" not in ls and "lesson-video" not in hi
            print("PASS separate RTC video/audio uplink and two classroom subscribers",flush=True)
            async with client.ws_connect(BASE.replace("http","ws")+"/v1/captions",headers={"Authorization":"Bearer "+s}) as subs:
                await subs.receive_json(timeout=3)
                paused_video.add("lesson")
                await asyncio.sleep(.3)
                before=ls.get("lesson-audio",0)
                await call("caption",h,text="audio first")
                pushed=await subs.receive_json(timeout=2)
                await until(lambda:ls.get("lesson-audio",0)>before+5)
                assert pushed["caption"]=="audio first"
                paused_video.clear()
            print("PASS uninterrupted audio and pushed subtitle during a video pause",flush=True)
            await call("caption",h,text="shared caption")
            await call("chat",s,text="question");await call("hand",s,on=True)
            state=await call("state",s);assert state["caption"]=="shared caption" and state["chat"][-1]["text"]=="question" and (await call("state",c))["seq"]==state["seq"]
            await listener.disconnect()
            listener,ls=await connect(await call("media",s),"down")
            await until(lambda:ls.get("lesson-video",0)>2 and ls.get("lesson-audio",0)>3)
            print("PASS invite reuse rejection, shared captions, chat, hand raise and reconnect",flush=True)
            await call("permission",h,target=student["id"],on=True,kind="audio")
            await call("record",s,403,audio=False)
            await call("permission",h,target=student["id"],on=True,kind="video")
            for audio in (False,True):
                rid=(await call("record",s,audio=audio))["id"]
                await asyncio.sleep(2.3)
                if audio:await call("permission",h,target=student["id"],on=False);await call("permission",h,target=student["id"],on=True)
                else:await call("stop",s)
                async with client.get(BASE+"/files/"+rid,headers={"Authorization":"Bearer "+s}) as res:
                    assert res.status==200,(res.status,await res.text() if res.status!=200 else "")
                    data=await res.read()
                with av.open(io.BytesIO(data)) as recording:
                    assert bool(recording.streams.video)!=audio
                    samples=[f.to_ndarray() for f in recording.decode(audio=0)]
                    assert samples and any(np.abs(x).max()>.002 for x in samples),"missing recorded sound"
                if not audio:
                    with av.open(io.BytesIO(data)) as recording:assert any(np.asarray(f.to_image()).mean()>10 for f in recording.decode(video=0)),"missing recorded picture"
            print("PASS decoded MP4 image and audio, audio-only recording and permission revocation",flush=True)
            await call("remove",h,target=student["id"]);await call("state",s,401)
            async with client.get(BASE+"/rtc/validate",headers={"Authorization":"Bearer "+sm["down"]}) as res:assert res.status==403,res.status
            visits=(await call("audit",h))["visits"]
            assert any(v["name"]=="Test listener" and v["seconds"]>=1 for v in visits),visits
            print("PASS removal blocks old media token, attendance duration and closed visits",flush=True)
            for attempt in range(20):
                async with client.post(BASE+"/v1/join",json=dict(code="bad",name="limits")) as response:
                    if response.status==429:break
                    assert response.status==403
            else:raise AssertionError("Admission was not rate limited")
            print("PASS admission rate limiting",flush=True)
        finally:
            for task in senders+pending:task.cancel()
            await asyncio.gather(*senders,*pending,return_exceptions=True)
            await asyncio.gather(*(r.disconnect() for r in rooms),return_exceptions=True)
            if host:await call("end",host["session"])


async def main():
    with tempfile.TemporaryDirectory() as tmp:
        directory=Path(tmp)
        subprocess.run([sys.executable,str(ROOT/"configure.py"),tmp],check=True,stdout=subprocess.DEVNULL)
        credentials=json.loads((directory/"credentials.json").read_text())
        conf=json.loads((directory/"livekit.yaml").read_text());conf["port"]=17880
        conf["rtc"].update(tcp_port=17881,udp_port=17882)
        conf["webhook"]["urls"]=[BASE+"/hook"]
        (directory/"test.yaml").write_text(json.dumps(conf))
        env=dict(os.environ,LIVEKIT_API_KEY=credentials["key"],LIVEKIT_API_SECRET=credentials["secret"],MEETING_HOST_KEY=credentials["host"],
                 LIVEKIT_URL="http://127.0.0.1:17880",MEETING_PUBLIC_WS="ws://127.0.0.1:17888",MEETING_PORT="17888",MEETING_DATA=tmp)
        binary=os.environ.get("LIVEKIT_BINARY",str(Path.home()/"Library/Application Support/ClassroomLens/MeetingService/livekit-server"))
        with subprocess.Popen([binary,"--config",str(directory/"test.yaml"),"--node-ip","127.0.0.1"],stdout=subprocess.DEVNULL) as sfu, subprocess.Popen([sys.executable,str(ROOT/"service.py")],env=env,stdout=subprocess.DEVNULL) as broker:
            try:
                await asyncio.sleep(1.5);assert sfu.poll() is None and broker.poll() is None
                if "--swift" in sys.argv:
                    # XCTest reads the fixture's protected file. Credentials never enter build logs.
                    swift_env=dict(os.environ,SCREENLENS_TEST_MEETING_URL=BASE,
                                   SCREENLENS_TEST_MEETING_CREDENTIALS=str(directory/"credentials.json"))
                    swift_env.setdefault("DEVELOPER_DIR","/Applications/Xcode.app/Contents/Developer")
                    scratch=Path(tempfile.gettempdir())/"screenlens-native-build"
                    command=await asyncio.create_subprocess_exec("swift","test","--scratch-path",str(scratch),"-c","release",
                                                                 cwd=ROOT.parent,env=swift_env)
                    if await command.wait():raise RuntimeError("Native tests failed")
                await asyncio.wait_for(run(credentials["host"]),110)
            finally:broker.terminate();sfu.terminate()

if __name__=="__main__":asyncio.run(main())
