#!/usr/bin/env bash
# Focused VOS Entity IPC acceptance: rebuild bootfs, boot QEMU, run u_vlens_entity_probe.
set -euo pipefail
SCREEN="$(cd "$(dirname "$0")/../.." && pwd)"
VOS="${VOS_ROOT:-/Users/dangzihao/Documents/ChatGPT/Veltrix-Native-net01}"
# shellcheck source=/dev/null
source "$VOS/scripts/env.sh"

REPORT_DIR="$SCREEN/.entity-runs/vos-ipc"
mkdir -p "$REPORT_DIR" "$VOS/target/disks" "$VOS/target/qemu-entity"

FREE_GIB=$(df -g /System/Volumes/Data | awk 'NR==2{print $4}')
FREE_INT=${FREE_GIB%%.*}
if [[ "${FREE_INT:-0}" -lt 10 ]]; then
  echo "Refusing VOS Entity IPC test: free ${FREE_GIB} GiB < 10 GiB safe floor" >&2
  exit 2
fi

echo "[entity-ipc] 1) build Entity bins + v_init"
(
  cd "$VOS/userspace"
  RUSTUP_AUTO_INSTALL=0 cargo build --release --target aarch64-unknown-none \
    -p veltrix-user-apps --bin svc_vlens_entity --bin u_vlens_entity_probe --bin v_init
)

echo "[entity-ipc] 2) pack bootfs.img"
python3 "$VOS/scripts/mkbootfs.py" "$VOS/target/disks/bootfs.img"

EFI_SRC="$VOS/esp/EFI/BOOT/BOOTAA64.EFI"
if [[ ! -f "$EFI_SRC" ]]; then
  echo "EFI missing at $EFI_SRC — NOT RUN full kernel rebuild" >&2
  exit 3
fi

export ENTITY_IPC_LOG="$REPORT_DIR/qemu-entity-ipc.log"
export ENTITY_IPC_VARS="$VOS/target/qemu-entity/vars.fd"
export ENTITY_IPC_DATA="$VOS/target/qemu-entity/data.img"
export ENTITY_IPC_BOOTFS="$VOS/target/disks/bootfs.img"
export ENTITY_IPC_ESP="$VOS/esp"
export ENTITY_IPC_QEMU="$VELTRIX_QEMU"
export ENTITY_IPC_EFI="$VELTRIX_EFI"
cp "$VELTRIX_EFI_VARS" "$ENTITY_IPC_VARS"
dd if=/dev/zero of="$ENTITY_IPC_DATA" bs=512 count=4096 status=none

python3 -u - <<'PY'
import os, pathlib, subprocess, sys, time

qemu = os.environ["ENTITY_IPC_QEMU"]
accel = []
help_txt = subprocess.run([qemu, "-accel", "help"], capture_output=True, text=True).stdout
if "hvf" in help_txt:
    accel = ["-accel", "hvf"]

cmd = [
    qemu, "-machine", "virt,gic-version=3", *accel, "-cpu", "host", "-m", "512M",
    "-nographic", "-serial", "stdio", "-monitor", "none",
    "-drive", f"if=pflash,format=raw,readonly=on,file={os.environ['ENTITY_IPC_EFI']}",
    "-drive", f"if=pflash,format=raw,file={os.environ['ENTITY_IPC_VARS']}",
    "-drive", f"format=raw,file=fat:rw:{os.environ['ENTITY_IPC_ESP']}",
    "-drive", f"if=none,id=bootblk,format=raw,readonly=on,file={os.environ['ENTITY_IPC_BOOTFS']}",
    "-device", "virtio-blk-device,drive=bootblk",
    "-drive", f"if=none,id=datablk,format=raw,file={os.environ['ENTITY_IPC_DATA']}",
    "-device", "virtio-blk-device,drive=datablk",
    "-device", "virtio-rng-device",
]
log_path = pathlib.Path(os.environ["ENTITY_IPC_LOG"])
p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.PIPE)
buf = bytearray()
deadline = time.time() + 120
shell_ready = False
probe_pass = False
sent = False
while time.time() < deadline:
    line = p.stdout.readline()
    if not line and p.poll() is not None:
        break
    if not line:
        time.sleep(0.05)
        continue
    buf.extend(line)
    text = line.decode("utf-8", "replace")
    sys.stdout.write(text)
    sys.stdout.flush()
    if (not sent) and ("Veltrix Shell ready" in text or "[v_shell]" in text and "ready" in text.lower()):
        shell_ready = True
        try:
            p.stdin.write(b"run /bin/u_vlens_entity_probe\n")
            p.stdin.flush()
            sent = True
        except BrokenPipeError:
            break
    if "[vlens-entity-probe] PASS" in text:
        probe_pass = True
        break
log_path.write_bytes(bytes(buf))
try:
    p.terminate()
    p.wait(timeout=5)
except Exception:
    p.kill()
print(f"shell_ready={shell_ready} probe_sent={sent} probe_pass={probe_pass} log={log_path}")
sys.exit(0 if probe_pass else 1)
PY
