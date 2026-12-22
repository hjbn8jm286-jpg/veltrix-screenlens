"""ScreenLens meeting admission, audit and recording service. Media travels through the SFU."""
import asyncio
import hashlib
import hmac
import json
import logging
import os
import secrets
import sqlite3
import sys
import time
from collections import deque
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from aiohttp import ClientSession, WSServerHandshakeError, WSMsgType, web
from livekit import api

log = logging.getLogger("classroom.meeting")
def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()

def fail(status, message):
    raise {400:web.HTTPBadRequest, 401:web.HTTPUnauthorized, 403:web.HTTPForbidden,
           404:web.HTTPNotFound, 409:web.HTTPConflict, 429:web.HTTPTooManyRequests,
           503:web.HTTPServiceUnavailable}[status](text=message)

class Meetings:
    def __init__(self, folder, key, secret, owner, public, internal):
        self.key, self.secret, self.owner, self.public = key, secret, owner, public
        self.internal = internal
        self.lk = None
        self.db = sqlite3.connect(folder / "meetings.sqlite3")
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS rooms(id TEXT PRIMARY KEY, ended INTEGER DEFAULT 0, caption TEXT DEFAULT '', seq INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS members(id TEXT PRIMARY KEY,room TEXT,name TEXT,role TEXT,session TEXT UNIQUE,revoked INTEGER DEFAULT 0,record INTEGER DEFAULT 0,hand INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS invites(hash TEXT PRIMARY KEY,room TEXT,role TEXT,expires INTEGER);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,room TEXT,member TEXT,kind TEXT,at INTEGER,detail TEXT);
        CREATE TABLE IF NOT EXISTS visits(sid TEXT PRIMARY KEY,room TEXT,member TEXT,lane TEXT,joined INTEGER,left_at INTEGER);
        CREATE TABLE IF NOT EXISTS recordings(id TEXT PRIMARY KEY,room TEXT,owner TEXT,job TEXT,path TEXT,audio INTEGER);
        CREATE TABLE IF NOT EXISTS opera_sessions(member TEXT PRIMARY KEY,invite TEXT,room TEXT,temp_hash TEXT,grants TEXT,expires INTEGER,revoked INTEGER DEFAULT 0);
        """)
        if "audio_record" not in {col["name"] for col in self.db.execute("PRAGMA table_info(members)")}:
            self.db.execute("ALTER TABLE members ADD COLUMN audio_record INTEGER DEFAULT 0")
            self.db.execute("UPDATE members SET audio_record=record")
            self.db.commit()
        self.rates = {}
        self.locks = {}
        self.jobs = {}
        self.starting_jobs = 0
        self.subtitles = {}
        self.output = Path(os.environ.get("MEETING_OUTPUT", str(folder / "recordings")))
        self.output.mkdir(parents=True, exist_ok=True)

    def audit(self, room, member, kind, detail=""):
        self.db.execute("INSERT INTO events(room,member,kind,at,detail) VALUES(?,?,?,?,?)",
                        (room,member,kind,int(time.time()),detail))
        self.db.commit()

    def limit(self, key, maximum, window=60):
        now = time.monotonic()
        if len(self.rates) >= 8192:
            self.rates = {k:q for k,q in self.rates.items() if q and now-q[-1] < 60}
            if key not in self.rates and len(self.rates) >= 8192: fail(429,"Busy")
        q = self.rates.setdefault(key, deque())
        while q and q[0] <= now-window: q.popleft()
        if len(q) >= maximum:
            # Log the first rejection per window, without credential or client-address data.
            if len(q)==maximum:
                log.warning("Rate limit reached for %s",key[0])
                q.append(now)
            fail(429,"Too many requests")
        q.append(now)

    def member(self, request):
        token = request.headers.get("Authorization","").removeprefix("Bearer ")
        m = self.db.execute("SELECT m.* FROM members m JOIN rooms r ON r.id=m.room WHERE session=? AND revoked=0 AND ended=0",
                            (digest(token),)).fetchone()
        if not m: fail(401,"Session expired or removed")
        return m

    def new_member(self, room, name, role):
        token, uid = secrets.token_urlsafe(32), secrets.token_hex(12)
        self.db.execute("INSERT INTO members(id,room,name,role,session,record,audio_record) VALUES(?,?,?,?,?,?,?)",
                        (uid,room,name,role,digest(token),int(role=="admin"),int(role=="admin")))
        self.audit(room,uid,"admitted",role)
        return dict(session=token,id=uid,room=room,role=role)

    def media(self, m):
        def token(lane, publish, subscribe):
            grants = api.VideoGrants(room_join=True,room=m["room"]+"-"+lane,can_publish=publish,
                can_subscribe=subscribe,can_publish_data=False,can_publish_sources=["camera","microphone","screen_share"] if publish else [])
            return (api.AccessToken(self.key,self.secret).with_identity(m["id"]).with_name(m["name"])
                    .with_grants(grants).with_ttl(timedelta(minutes=2)).to_jwt())
        admin = m["role"]=="admin"
        result = dict(url=self.public,down=token("down",admin,not admin))
        if admin or m["role"]=="camera":result["up"]=token("up",not admin,admin)
        return result

    def limits_for(self, request, action):
        # Only a configured loopback/private reverse proxy may supply the client address.
        address = request.remote or ""
        if os.environ.get("MEETING_TRUST_PROXY")=="1":
            address=request.headers.get("X-Real-IP",address)
        self.limit(("ip",address,action), 12 if action in ("create","join") else 12000 if action=="state" else 600)

    async def request(self, req):
        action=req.match_info["action"]
        self.limits_for(req,action)
        try: data=await req.json()
        except (ValueError,UnicodeError): fail(400,"Invalid JSON")
        if not isinstance(data,dict):fail(400,"Invalid JSON")
        now=int(time.time())
        if action in ("opera_handoff","opera_revoke"):
            if not hmac.compare_digest(req.headers.get("Authorization","").encode(),("Bearer "+self.owner).encode()):fail(403,"Host credential required")
            return web.json_response(await self.opera_host_action(action,data))
        if action in ("create","join"):
            name=data.get("name","")
            if not isinstance(name,str) or not 1 <= len(name.strip()) <= 60:fail(400,"Display name required")
            if action=="create":
                if not hmac.compare_digest(req.headers.get("Authorization","").encode(),("Bearer "+self.owner).encode()):fail(403,"Host credential required")
                room=secrets.token_hex(12)
                for lane in ("up","down"):
                    await self.lk.room.create_room(api.CreateRoomRequest(name=room+"-"+lane,max_participants=66,empty_timeout=600,
                        min_playout_delay=40,max_playout_delay=180))
                self.db.execute("INSERT INTO rooms(id) VALUES(?)",(room,))
                return web.json_response(self.new_member(room,name.strip(),"admin"))
            code=data.get("code","")
            if not isinstance(code,str):fail(400,"Invitation required")
            invite=self.db.execute("SELECT i.* FROM invites i JOIN rooms r ON r.id=i.room WHERE hash=? AND expires>? AND ended=0",
                                   (digest(code.strip().upper()),now)).fetchone()
            if not invite:fail(403,"Invalid, used or expired invitation")
            if self.db.execute("SELECT count(*) FROM members WHERE room=? AND revoked=0",(invite["room"],)).fetchone()[0]>=64:fail(409,"Room is full")
            self.db.execute("DELETE FROM invites WHERE hash=?",(invite["hash"],))
            return web.json_response(self.new_member(invite["room"],name.strip(),invite["role"]))
        m=self.member(req)
        self.enforce_opera_session(m, action, data)
        room,uid,admin=m["room"],m["id"],m["role"]=="admin"
        self.limit(("user",uid,action),120 if action in ("state","caption") else 30)
        if action in ("invite","remove","permission","end","caption","audit") and not admin:
            if not (action=="caption" and self.opera_grant(uid,"transcription")):fail(403,"Administrator only")
        if action=="media":
            media=self.media(m)
            if req.secure and os.environ.get("MEETING_LAN_ADDRESS"):
                media["url"]=os.environ["MEETING_LAN_ADDRESS"].replace("https:","wss:",1)
            return web.json_response(media)
        if action=="invite":
            role=data.get("role","listener")
            if role not in ("listener","camera"):fail(400,"Invalid role")
            code=secrets.token_hex(8).upper()
            self.db.execute("INSERT INTO invites VALUES(?,?,?,?)",(digest(code),room,role,now+600))
            self.audit(room,uid,"invite",role)
            return web.json_response(dict(code=code,expires=now+600,address=os.environ.get("MEETING_LAN_ADDRESS",self.public.replace("ws","http",1))))
        if action=="state":
            members=[dict(row) for row in self.db.execute("SELECT id,name,role,record,audio_record,hand FROM members WHERE room=? AND revoked=0 ORDER BY rowid",(room,))]
            r=self.db.execute("SELECT caption,seq FROM rooms WHERE id=?",(room,)).fetchone()
            chat=[dict(row) for row in self.db.execute("SELECT e.id,e.detail AS text,m.name FROM events e JOIN members m ON m.id=e.member WHERE e.room=? AND kind='chat' ORDER BY e.id DESC LIMIT 40",(room,))]
            recordings=[dict(row) for row in self.db.execute("SELECT id,audio,(job!='') AS active FROM recordings WHERE room=? AND owner=? ORDER BY rowid DESC LIMIT 12",(room,uid))]
            active=self.db.execute("SELECT COUNT(*) FROM recordings WHERE room=? AND job!=''",(room,)).fetchone()[0]
            return web.json_response(dict(members=members,caption=r["caption"],seq=r["seq"],chat=chat[::-1],recordings=recordings,activeRecordings=active))
        if action=="caption":
            if not admin and not self.opera_grant(uid,"transcription"):fail(403,"Administrator only")
            value=data.get("text","")
            if not isinstance(value,str) or len(value)>4096:fail(400,"Caption too long")
            self.db.execute("UPDATE rooms SET caption=?,seq=seq+1 WHERE id=?",(value,room)); self.db.commit()
            value=dict(self.db.execute("SELECT seq,caption FROM rooms WHERE id=?",(room,)).fetchone())
            for (channel,_),(_,queue) in list(self.subtitles.items()):
                if channel==room:
                    if queue.full():queue.get_nowait()
                    queue.put_nowait(value)
        elif action=="hand":
            self.db.execute("UPDATE members SET hand=? WHERE id=?",(int(data.get("on") is True),uid));self.db.commit()
        elif action=="chat":
            value=data.get("text","")
            if not isinstance(value,str) or not 1<=len(value.strip())<=1000:fail(400,"Message must be 1–1000 characters")
            self.audit(room,uid,"chat",value.strip())
        elif action=="audit":
            rows=self.db.execute("""SELECT m.name,v.lane,v.joined,v.left_at,MAX(0,coalesce(v.left_at,?)-v.joined) AS seconds
                    FROM visits v JOIN members m ON m.id=v.member WHERE v.room=? ORDER BY v.joined DESC LIMIT 500""",(now,room))
            return web.json_response(dict(visits=[dict(r) for r in rows]))
        elif action in ("permission","remove","leave","end","record","stop"):
            async with self.locks.setdefault(room,asyncio.Lock()):
                m=self.member(req)
                return web.json_response(await self.manage(action,data,m))
        elif action=="opera_use":
            grant=data.get("grant","")
            if grant not in ("files","prisma","recording","transcription","ai"):fail(400,"Unknown meeting grant")
            if not self.opera_grant(uid,grant):fail(403,"Meeting grant revoked or not issued")
            return web.json_response(dict(ok=True,grant=grant,vita_auto=0))
        else:fail(404,"Unknown operation")
        return web.json_response({})

    async def stop_jobs(self,room,owner=None,audio=None):
        query="SELECT id FROM recordings WHERE room=? AND job!=''"
        values=[room]
        if owner is not None:
            query+=" AND owner=?"
            values.append(owner)
        if audio is not None:
            query+=" AND audio=?"
            values.append(int(audio))
        rows=self.db.execute(query,values).fetchall()
        for row in rows:
            active=self.jobs.get(row["id"])
            if active:
                process, finished=active
                if not process.stdin.is_closing():
                    process.stdin.close()
                await asyncio.wait_for(asyncio.shield(finished),20)

    async def start_job(self,room,owner,audio):
        import shutil
        if len(self.jobs)+self.starting_jobs>4 or shutil.disk_usage(self.output).free < 256*1024*1024:
            fail(503,"Recording capacity reached")
        rid=secrets.token_hex(12)
        path=self.output/(rid+(".ogg" if audio else ".mp4"))
        grants=api.VideoGrants(room_join=True,room=room+"-down",can_publish=False,can_subscribe=True,
                              can_publish_data=False,hidden=True,recorder=True)
        token=api.AccessToken(self.key,self.secret).with_identity("rec-"+rid).with_grants(grants).with_ttl(timedelta(minutes=2)).to_jwt()
        process=await asyncio.create_subprocess_exec(sys.executable,str(Path(__file__).with_name("recorder.py")),
                    stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE)
        config=dict(url=self.internal.replace("http","ws",1),token=token,path=str(path),audio=audio)
        process.stdin.write(json.dumps(config).encode()+b"\n")
        try:
            await process.stdin.drain()
            ready=await asyncio.wait_for(process.stdout.readline(),18)
            if ready.strip()!=b"ready":fail(503,"Recorder failed to start")
        except BaseException:
            if process.returncode is None:process.kill()
            await process.wait()
            raise
        self.db.execute("INSERT INTO recordings VALUES(?,?,?,?,?,?)",(rid,room,owner,rid,path.name,int(audio)))
        self.audit(room,owner,"record",rid)
        async def monitor():
            code=await process.wait()
            success=code==0 and path.is_file() and path.stat().st_size>0
            if success:self.db.execute("UPDATE recordings SET job='' WHERE id=?",(rid,))
            else:self.db.execute("DELETE FROM recordings WHERE id=?",(rid,))
            self.audit(room,owner,"record_saved" if success else "record_failed",rid)
            self.jobs.pop(rid,None)
        self.jobs[rid]=(process,asyncio.create_task(monitor()))
        return dict(id=rid)

    def opera_row(self, member):
        return self.db.execute("SELECT * FROM opera_sessions WHERE member=?",(member,)).fetchone()

    def opera_grant(self, member, grant):
        row=self.opera_row(member)
        if not row or row["revoked"] or int(row["expires"])<=int(time.time()):
            return False
        grants=json.loads(row["grants"] or "{}")
        return bool(grants.get(grant))

    def enforce_opera_session(self, member, action, data):
        row=self.opera_row(member["id"])
        if not row:
            return
        if row["revoked"] or int(row["expires"])<=int(time.time()):
            fail(401,"Opera temp_auth revoked or expired")
        if action=="record" and not self.opera_grant(member["id"],"recording"):
            fail(403,"Recording permission required")
        if action=="caption" and not self.opera_grant(member["id"],"transcription"):
            fail(403,"Transcription grant required")

    async def opera_host_action(self, action, data):
        if action=="opera_revoke":
            member=data.get("member_id","")
            row=self.db.execute("SELECT * FROM members WHERE id=?",(member,)).fetchone()
            if not row:fail(404,"Member unavailable")
            self.db.execute("UPDATE members SET revoked=1 WHERE id=?",(member,))
            self.db.execute("UPDATE opera_sessions SET revoked=1,grants=? WHERE member=?",(json.dumps({k:False for k in ("files","prisma","recording","transcription","ai")}),member))
            self.db.commit()
            await self.close_captions(row["room"],member)
            for lane in ("up","down"):await self.disconnect(row["room"],lane,member)
            await self.stop_jobs(row["room"],member)
            self.audit(row["room"],member,"opera_revoke",data.get("invite_id",""))
            return dict(ok=True,revoked=True,member_id=member)
        envelope=data.get("envelope") or {}
        if not isinstance(envelope,dict):fail(400,"Opera envelope required")
        signature=envelope.get("signature","")
        signed={k:v for k,v in envelope.items() if k!="signature"}
        raw=json.dumps(signed,sort_keys=True,separators=(",",":")).encode()
        expect=hmac.new(self.owner.encode(),raw,hashlib.sha256).hexdigest()
        if not hmac.compare_digest(str(signature),expect):fail(403,"Opera envelope signature rejected")
        if envelope.get("relation_state")=="Paused":fail(409,"E_BUSY")
        if envelope.get("relation_state")!="Active":fail(403,"E_PERM")
        if int(envelope.get("vita_auto",1))!=0:fail(403,"vita_auto must be 0")
        if envelope.get("opera_keys_exposed"):fail(403,"OPERA keys must not enter the meeting domain")
        temp_auth=data.get("temp_auth","")
        if digest(temp_auth)!=envelope.get("temp_auth_sha256"):fail(403,"temp_auth mismatch")
        if int(envelope.get("expires_at") or 0)<=int(time.time()):fail(403,"temp_auth expired")
        grants=envelope.get("grants") or {}
        if not isinstance(grants,dict):fail(400,"grants required")
        name=data.get("name","")
        if not isinstance(name,str) or not 1<=len(name.strip())<=60:fail(400,"Display name required")
        room=secrets.token_hex(12)
        for lane in ("up","down"):
            await self.lk.room.create_room(api.CreateRoomRequest(name=room+"-"+lane,max_participants=66,empty_timeout=600,
                min_playout_delay=40,max_playout_delay=180))
        self.db.execute("INSERT INTO rooms(id) VALUES(?)",(room,))
        member=self.new_member(room,name.strip(),"listener")
        self.db.execute("UPDATE members SET record=?,audio_record=? WHERE id=?",(int(bool(grants.get("recording"))),int(bool(grants.get("recording"))),member["id"]))
        self.db.execute("INSERT INTO opera_sessions VALUES(?,?,?,?,?,?,0)",
                        (member["id"],envelope.get("invite_id",""),room,envelope.get("temp_auth_sha256",""),json.dumps({k:bool(grants.get(k)) for k in ("files","prisma","recording","transcription","ai")}),int(envelope.get("expires_at"))))
        self.db.commit()
        self.audit(room,member["id"],"opera_handoff",envelope.get("invite_id",""))
        return dict(member,invite_id=envelope.get("invite_id"),topic=envelope.get("topic"),vita_auto=0,
                    grants={k:bool(grants.get(k)) for k in ("files","prisma","recording","transcription","ai")},
                    expires_at=envelope.get("expires_at"),opera_keys_exposed=False)

    async def manage(self,action,data,m):
        room,uid=m["room"],m["id"]
        if action in ("record","stop"):
            if action=="stop":await self.stop_jobs(room,uid);return {}
            if not m["audio_record" if data.get("audio") is True else "record"]:fail(403,"Recording permission required")
            if self.db.execute("SELECT 1 FROM recordings WHERE room=? AND owner=? AND job!=''",(room,uid)).fetchone():fail(409,"A recording is already active")
            self.starting_jobs+=1
            try:return await self.start_job(room,uid,data.get("audio") is True)
            finally:self.starting_jobs-=1
        if action=="end" or (action=="leave" and m["role"]=="admin"):
            self.db.execute("UPDATE rooms SET ended=1,caption='' WHERE id=?",(room,))
            self.db.commit()
            await self.close_captions(room)
            await self.stop_jobs(room)
            for lane in ("up","down"): await self.disconnect(room,lane,None)
            self.db.execute("UPDATE visits SET left_at=? WHERE room=? AND left_at IS NULL",(int(time.time()),room))
            self.audit(room,uid,"end");return {}
        target=uid if action=="leave" else data.get("target","")
        t=self.db.execute("SELECT * FROM members WHERE id=? AND room=? AND revoked=0 AND role!='admin'",(target,room)).fetchone()
        if not t:fail(404,"Member unavailable")
        if action=="permission":
            allow=data.get("on") is True
            scope=data.get("kind","both")
            if scope not in ("both","audio","video"):fail(400,"Invalid recording permission")
            if scope in ("both","video"):
                self.db.execute("UPDATE members SET record=? WHERE id=?",(int(allow),target))
            if scope in ("both","audio"):
                self.db.execute("UPDATE members SET audio_record=? WHERE id=?",(int(allow),target))
            self.db.commit()
            if not allow:await self.stop_jobs(room,target,None if scope=="both" else scope=="audio")
            self.audit(room,uid,"record_permission",target+":"+scope+":"+str(allow))
        else:
            self.db.execute("UPDATE members SET revoked=1 WHERE id=?",(target,))
            self.db.commit()
            await self.close_captions(room,target)
            for lane in ("up","down"):await self.disconnect(room,lane,target)
            await self.stop_jobs(room,target)
            self.db.execute("UPDATE visits SET left_at=? WHERE member=? AND left_at IS NULL",(int(time.time()),target))
            self.audit(room,uid,action,target)
        return {}

    async def disconnect(self,room,lane,member):
        try:
            if member:await self.lk.room.remove_participant(api.RoomParticipantIdentity(room=room+"-"+lane,identity=member))
            else:await self.lk.room.delete_room(api.DeleteRoomRequest(room=room+"-"+lane))
        except api.TwirpError as err:
            if err.code!="not_found":raise

    async def download(self,req):
        m=self.member(req)
        row=self.db.execute("SELECT path,audio FROM recordings WHERE id=? AND owner=? AND room=? AND job=''",(req.match_info["file"],m["id"],m["room"])).fetchone()
        if not row or not m["audio_record" if row["audio"] else "record"] or not (self.output/row["path"]).is_file():fail(404,"Recording unavailable")
        return web.FileResponse(self.output/row["path"])

    async def webhook(self,req):
        try:event=api.WebhookReceiver(api.TokenVerifier(self.key,self.secret)).receive(await req.text(),req.headers.get("Authorization",""))
        except Exception:fail(401,"Invalid webhook signature")
        lane=event.room.name.rsplit("-",1)
        if len(lane)==2 and lane[1] in ("up","down") and event.event in ("participant_joined","participant_left"):
            room,track=lane;p=event.participant
            member=self.db.execute("SELECT * FROM members WHERE room=? AND id=?",(room,p.identity)).fetchone()
            if member:
                if event.event=="participant_joined":
                    self.db.execute("INSERT OR IGNORE INTO visits VALUES(?,?,?,?,?,NULL)",(p.sid,room,p.identity,track,event.created_at))
                    if member["revoked"]:await self.disconnect(room,track,p.identity)
                else:
                    self.db.execute("INSERT OR IGNORE INTO visits VALUES(?,?,?,?,?,?)",(p.sid,room,p.identity,track,p.joined_at or event.created_at,event.created_at))
                    self.db.execute("UPDATE visits SET left_at=? WHERE sid=?",(event.created_at,p.sid))
                self.db.commit()
        
        return web.Response()

    def authorize_signal(self,req):
        uri=req.raw_path
        query=parse_qs(urlsplit(uri).query).get("access_token",[])
        header=req.headers.get("Authorization","").removeprefix("Bearer ")
        if len(query)>1 or (query and header and query[0]!=header):fail(401,"Conflicting media credentials")
        token=header or (query[0] if query else "")
        try:c=api.TokenVerifier(self.key,self.secret).verify(token)
        except Exception:fail(401,"Invalid media credential")
        if not c.video or not c.video.room:fail(403,"Missing room grant")
        room=c.video.room.rsplit("-",1)[0]
        if c.video.recorder:fail(403,"Internal recorder only")
        row=self.db.execute("SELECT 1 FROM members m JOIN rooms r ON m.room=r.id WHERE m.id=? AND m.room=? AND revoked=0 AND ended=0",(c.identity,room)).fetchone()
        if not row:fail(403,"Membership inactive")
        self.limit(("signal",c.identity),40)
        return web.Response()

    async def captions(self,req):
        m=self.member(req)
        key=(m["room"],m["id"])
        self.limit(("captions",m["id"]),30)
        socket=web.WebSocketResponse(heartbeat=20,max_msg_size=4096)
        await socket.prepare(req)
        if key in self.subtitles:await self.subtitles[key][0].close()
        queue=asyncio.Queue(maxsize=1)
        self.subtitles[key]=(socket,queue)
        queue.put_nowait(dict(self.db.execute("SELECT seq,caption FROM rooms WHERE id=?",(m["room"],)).fetchone()))
        async def send():
            while not socket.closed:await socket.send_json(await queue.get())
        writer=asyncio.create_task(send())
        try:
            async for _ in socket:
                break
        finally:
            writer.cancel()
            await asyncio.gather(writer,return_exceptions=True)
            if self.subtitles.get(key,(None,))[0] is socket:self.subtitles.pop(key)
            await socket.close()
        return socket

    async def close_captions(self,room,member=None):
        sockets=[ws for (r,m),(ws,_) in list(self.subtitles.items()) if r==room and (member is None or member==m)]
        await asyncio.gather(*(ws.close() for ws in sockets))

    async def signal(self,req):
        self.limits_for(req,"signal")
        self.authorize_signal(req)
        dest=self.internal.rstrip("/")+req.raw_path
        headers={"Authorization":req.headers.get("Authorization","")}
        if not req.headers.get("Upgrade","").lower()=="websocket":
            async with self.proxy.get(dest,headers=headers,allow_redirects=False) as r:
                return web.Response(status=r.status,body=await r.read())
        try:
            upstream=await self.proxy.ws_connect(dest,headers=headers,max_msg_size=1<<20)
        except WSServerHandshakeError as err:
            return web.Response(status=err.status)
        async with upstream:
            downstream=web.WebSocketResponse(max_msg_size=1<<20)
            await downstream.prepare(req)
            async def pipe(source,target):
                async for msg in source:
                    if msg.type==WSMsgType.BINARY:await target.send_bytes(msg.data)
                    elif msg.type==WSMsgType.TEXT:await target.send_str(msg.data)
                    else:break
            tasks=[asyncio.create_task(pipe(upstream,downstream)),asyncio.create_task(pipe(downstream,upstream))]
            try:await asyncio.wait(tasks,return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks:task.cancel()
                await asyncio.gather(*tasks,return_exceptions=True)
                await downstream.close()
            return downstream

    def app(self):
        @web.middleware
        async def errors(req,handler):
            try:return await handler(req)
            except web.HTTPException:raise
            except (api.TwirpError,asyncio.TimeoutError, OSError) as exc:
                log.warning("Media service unavailable: %s",type(exc).__name__)
                fail(503,"Media or recording worker unavailable")
        app=web.Application(client_max_size=65536,middlewares=[errors])
        async def health(_):return web.json_response({"service":"classroomlens","version":1})
        app.router.add_get("/health",health)
        app.router.add_get("/v1/captions",self.captions)
        app.router.add_post("/v1/{action}",self.request)
        app.router.add_get("/files/{file}",self.download)
        app.router.add_post("/hook",self.webhook)
        for path in ("/rtc","/rtc/v1","/rtc/validate","/rtc/v1/validate"):
            app.router.add_get(path,self.signal)
        async def start(_):
            self.lk=api.LiveKitAPI(self.internal,self.key,self.secret)
            self.proxy=ClientSession()
            for row in self.db.execute("SELECT id,path FROM recordings WHERE job!=''").fetchall():
                if (self.output/row["path"]).is_file():self.db.execute("UPDATE recordings SET job='' WHERE id=?",(row["id"],))
                else:self.db.execute("DELETE FROM recordings WHERE id=?",(row["id"],))
            self.db.commit()
        async def stop(_):
            for row in self.db.execute("SELECT DISTINCT room FROM recordings WHERE job!=''").fetchall():
                await self.stop_jobs(row["room"])
            await self.proxy.close()
            await self.lk.aclose()
            self.db.close()
        app.on_startup.append(start);app.on_cleanup.append(stop)
        return app

if __name__=="__main__":
    folder=Path(os.environ.get("MEETING_DATA","./data"));folder.mkdir(parents=True,exist_ok=True)
    os.umask(0o077)
    service=Meetings(folder,os.environ["LIVEKIT_API_KEY"],os.environ["LIVEKIT_API_SECRET"],os.environ["MEETING_HOST_KEY"],
                     os.environ["MEETING_PUBLIC_WS"],os.environ["LIVEKIT_URL"])
    async def serve():
        import signal
        import ssl
        runner=web.AppRunner(service.app(),access_log=None)
        await runner.setup()
        try:
            await web.TCPSite(runner,os.environ.get("MEETING_BIND","127.0.0.1"),int(os.environ.get("MEETING_PORT","7888"))).start()
            if os.environ.get("MEETING_LAN_ADDRESS"):
                ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
                ctx.load_cert_chain(folder/"server.crt",folder/"server.key")
                await web.TCPSite(runner,"0.0.0.0",7899,ssl_context=ctx).start()
            ended=asyncio.Event()
            for sig in (signal.SIGINT,signal.SIGTERM):asyncio.get_running_loop().add_signal_handler(sig,ended.set)
            await ended.wait()
        finally:await runner.cleanup()
    asyncio.run(serve())
