#!/bin/bash
set -eu
cd "$(dirname "$0")"
umask 077
echo "正在准备本机音视频自检。首次运行需要联网安装依赖。"
source ./prepare.command
testfile=../Checks/meeting_integration.py
if [[ ! -f "$testfile" ]]; then testfile=./meeting_integration.py; fi
report=$(mktemp "$runtime/check-XXXXXXXX")
trap 'echo "自检摘要已保存至 $report"' EXIT
export MEETING_BIND=127.0.0.1 MEETING_TRUST_PROXY=0
unset MEETING_LAN_ADDRESS MEETING_DOMAIN
"$python" -u - "$testfile" "$report" <<'PYTHON'
import os, signal, subprocess, sys
from pathlib import Path

# Store only the test's PASS lines. Broker logs may include room or peer IDs.
proc = subprocess.Popen([sys.executable, "-u", sys.argv[1]],
                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                        text=True, errors="replace", start_new_session=True)
try:
    output, _ = proc.communicate(timeout=160)
except (subprocess.TimeoutExpired, KeyboardInterrupt):
    os.killpg(proc.pid, signal.SIGTERM)
    proc.wait()
    Path(sys.argv[2]).write_text("INCOMPLETE\n")
    sys.exit("自检超时或被中断。")
lines = [line for line in output.splitlines() if line.startswith("PASS ")]
ok = proc.returncode == 0 and len(lines) == 6
lines.append("6/6 OK" if ok else "FAILED: %d/6" % len(lines))
summary = "\n".join(lines)
print(summary)
Path(sys.argv[2]).write_text(summary + "\n", encoding="utf-8")
if not ok:
    sys.exit("请检查 17880、17881、17882、17888 端口是否被占用，确认 LiveKit Server 可运行后重试。")
PYTHON
