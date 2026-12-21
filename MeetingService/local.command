#!/bin/bash
set -eu
cd "$(dirname "$0")"
umask 077
runtime="$HOME/Library/Application Support/ClassroomLens/MeetingService"
root="$runtime"
port=7888
signal=7880
node=127.0.0.1
if [ "${1:-}" = "--lan" ]; then
    root="$runtime-LAN"
    port=7898
    signal=7890
    interface=$(route -n get default | awk '/interface:/{print $2;exit}')
    node=$(ipconfig getifaddr "$interface")
    name="$(scutil --get LocalHostName).local"
    export MEETING_LAN_ADDRESS="https://$name:7899"
fi
mkdir -p "$root" "$runtime"
chmod 700 "$root" "$runtime"
if curl --silent --fail --max-time 2 "http://127.0.0.1:$port/health" 2>/dev/null | grep -Eq '"service"[[:space:]]*:[[:space:]]*"classroomlens"'; then
    echo "会议服务已运行 http://127.0.0.1:$port"
    exit 0
fi
source ./prepare.command
"$python" configure.py "$root" --port "$port" --signal-port "$signal"
if [ -n "${MEETING_LAN_ADDRESS:-}" ]; then
    "$python" lan_certificate.py "$root" "$name" "$node"
    echo "同一网络的设备入会地址 $MEETING_LAN_ADDRESS"
    echo "手机需要信任此公开证书 $root/ClassroomLens-CA.crt"
fi
export LIVEKIT_URL="http://127.0.0.1:$signal" MEETING_PUBLIC_WS="ws://127.0.0.1:$port" MEETING_DATA="$root" MEETING_PORT="$port"
export LIVEKIT_API_KEY=$("$python" -c 'import json,sys;print(json.load(open(sys.argv[1]))["key"])' "$root/credentials.json")
export LIVEKIT_API_SECRET=$("$python" -c 'import json,sys;print(json.load(open(sys.argv[1]))["secret"])' "$root/credentials.json")
export MEETING_HOST_KEY=$("$python" -c 'import json,sys;print(json.load(open(sys.argv[1]))["host"])' "$root/credentials.json")
"$server" --config "$root/livekit.yaml" --node-ip "$node" &
sfupid=$!
trap 'kill "$sfupid" 2>/dev/null || true' EXIT
echo "Mac 主持地址 http://127.0.0.1:$port"
"$runtime/venv/bin/python" service.py
