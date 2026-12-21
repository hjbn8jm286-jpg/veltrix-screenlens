#!/bin/bash
# Shared by the host and the isolated self-test. Also works as a setup command.
set -eu
cd "$(dirname "${BASH_SOURCE[0]}")"
umask 077
runtime="$HOME/Library/Application Support/ClassroomLens/MeetingService"
mkdir -p "$runtime"
python="$runtime/venv/bin/python"
supported() {
    "$1" -c 'import sys; sys.exit(not ((3,9) <= sys.version_info[:2] <= (3,12)))' 2>/dev/null
}
if ! supported "$python"; then
    found=""
    for candidate in "${MEETING_PYTHON:-}" python3.12 python3.11 python3.10 python3.9 python3 /usr/bin/python3; do
        if [[ -n "$candidate" ]] && supported "$candidate"; then
            found="$candidate"
            break
        fi
    done
    if [[ -z "$found" ]]; then
        echo "需要 Python 3.9 至 3.12。可用 MEETING_PYTHON 指定解释器。" >&2
        exit 1
    fi
    if [[ -e "$runtime/venv" ]]; then
        # Preserve old environments if a system Python upgrade broke their interpreter.
        backup=$(mktemp -d "$runtime/previous.XXXXXXXX")
        mv "$runtime/venv" "$backup/"
    fi
    "$found" -m venv "$runtime/venv"
fi
if ! "$python" -c 'from importlib.metadata import version
import sys
from livekit import api, rtc
import av, numpy, PIL, aiohttp
for line in open("requirements.txt", encoding="utf-8"):
    pin, _, marker = line.partition(";")
    if not pin.strip() or pin.startswith("#"):
        continue
    if marker and (("<" in marker) != (sys.version_info[:2] < (3,10))):
        continue
    name, expected = pin.strip().split("==")
    if version(name) != expected:
        sys.exit(1)' 2>/dev/null; then
    "$python" -m pip --disable-pip-version-check install --only-binary=:all: -q -r requirements.txt
fi
server=${LIVEKIT_BINARY:-$(command -v livekit-server || true)}
if [[ -z "$server" ]]; then
    server="$runtime/livekit-server"
    if [[ ! -x "$server" ]]; then "$python" install_sfu.py "$server"; fi
fi
if [[ ! -x "$server" ]]; then
    echo "找不到 LiveKit Server，请检查 LIVEKIT_BINARY。" >&2
    exit 1
fi
export LIVEKIT_BINARY="$server"
