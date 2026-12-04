"""Generate private configuration for local processes or the deployment bundle."""
import argparse
import json
import os
import secrets
from pathlib import Path

p=argparse.ArgumentParser()
p.add_argument("folder",type=Path);p.add_argument("--domain");p.add_argument("--public-ip")
p.add_argument("--port",type=int,default=7888);p.add_argument("--signal-port",type=int,default=7880)
args=p.parse_args()
if bool(args.domain)!=bool(args.public_ip):p.error("Use --domain and --public-ip together")
if args.domain:
    import re,ipaddress
    if not re.fullmatch(r"[A-Za-z0-9.-]+",args.domain):p.error("Invalid DNS hostname")
    ipaddress.ip_address(args.public_ip)
os.umask(0o077)
folder=args.folder.resolve();folder.mkdir(parents=True,exist_ok=True)
cred=folder/"credentials.json"
if not cred.exists():
    with cred.open("x") as f:json.dump(dict(key=secrets.token_hex(8),secret=secrets.token_hex(32),host=secrets.token_urlsafe(32)),f)
c=json.loads(cred.read_text());public=bool(args.domain)
hook=f"http://127.0.0.1:{args.port}/hook"
conf=dict(port=args.signal_port,bind_addresses=["127.0.0.1"],rtc=dict(tcp_port=args.signal_port+1,udp_port=args.signal_port+2,use_external_ip=False,enable_loopback_candidate=not public,pli_throttle=dict(low_quality="250ms",mid_quality="400ms",high_quality="500ms")),
          limit=dict(num_tracks=1024,bytes_per_sec=100000000,subscription_limit_video=9,subscription_limit_audio=16),keys={c["key"]:c["secret"]},webhook=dict(api_key=c["key"],urls=[hook]),
          room=dict(auto_create=False,max_participants=66),logging=dict(level="warn"))
if public:
    conf["rtc"]["node_ip"]=args.public_ip
    conf["turn"]={"enabled":True,"udp_port":3478,"domain":args.domain}
(folder/"livekit.yaml").write_text(json.dumps(conf))
values=dict(LIVEKIT_API_KEY=c["key"],LIVEKIT_API_SECRET=c["secret"],MEETING_HOST_KEY=c["host"],
            LIVEKIT_URL="http://127.0.0.1:7880",MEETING_PUBLIC_WS="wss://"+args.domain if public else "ws://127.0.0.1:7888",
            MEETING_DATA=str(folder) if not public else "/var/lib/classroom",MEETING_BIND="127.0.0.1",
            MEETING_TRUST_PROXY="1" if public else "0",MEETING_DOMAIN=args.domain or "localhost")
(folder/".env").write_text("".join(k+"="+v+"\n" for k,v in values.items()))
(folder/"recordings").mkdir(exist_ok=True)
print("Configuration ready in",folder)
