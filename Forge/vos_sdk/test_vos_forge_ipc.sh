#!/usr/bin/env bash
# Focused VOS Entity 0.0.3 + Forge 0.0.4 IPC acceptance on QEMU aarch64.
set -euo pipefail
SCREEN="$(cd "$(dirname "$0")/../.." && pwd)"
VOS="${VOS_ROOT:-/Users/dangzihao/Documents/ChatGPT/Veltrix-Native-net01}"
# shellcheck source=/dev/null
source "$VOS/scripts/env.sh"

REPORT_DIR="$SCREEN/.forge-runs/vos-forge-ipc"
mkdir -p "$REPORT_DIR" "$VOS/target/disks" "$VOS/target/qemu-forge"

FREE_GIB=$(df -g /System/Volumes/Data | awk 'NR==2{print $4}')
FREE_INT=${FREE_GIB%%.*}
if [[ "${FREE_INT:-0}" -lt 8 ]]; then
  echo "Refusing VOS Forge IPC test: free ${FREE_GIB} GiB < 8 GiB floor" >&2
  exit 2
fi

echo "[forge-ipc] 1) host protocol unit tests"
(
  cd "$VOS/userspace"
  RUSTUP_AUTO_INSTALL=0 cargo test -p vlens-vos-entity-protocol --target aarch64-apple-darwin
)

echo "[forge-ipc] 2) build svc_vlens_entity + u_vlens_entity_probe (no_std aarch64)"
(
  cd "$VOS/userspace"
  RUSTUP_AUTO_INSTALL=0 cargo build --release --target aarch64-unknown-none \
    -p veltrix-user-apps --bin svc_vlens_entity --bin u_vlens_entity_probe
)

echo "[forge-ipc] 3) pack bootfs.img"
python3 "$VOS/scripts/mkbootfs.py" "$VOS/target/disks/bootfs.img"

EFI_SRC="$VOS/esp/EFI/BOOT/BOOTAA64.EFI"
if [[ ! -f "$EFI_SRC" ]]; then
  echo "EFI missing at $EFI_SRC" >&2
  exit 3
fi

export FORGE_IPC_LOG="$REPORT_DIR/qemu-forge-ipc.log"
export FORGE_IPC_VARS="$VOS/target/qemu-forge/vars.fd"
export FORGE_IPC_DATA="$VOS/target/qemu-forge/data.img"
export FORGE_IPC_BOOTFS="$VOS/target/disks/bootfs.img"
export FORGE_IPC_ESP="$VOS/esp"
export FORGE_IPC_QEMU="$VELTRIX_QEMU"
export FORGE_IPC_EFI="$VELTRIX_EFI"
cp "$VELTRIX_EFI_VARS" "$FORGE_IPC_VARS"
dd if=/dev/zero of="$FORGE_IPC_DATA" bs=512 count=4096 status=none

python3 -u - <<'PY'
import os, pathlib, subprocess, sys, time

qemu = os.environ["FORGE_IPC_QEMU"]
accel = []
help_txt = subprocess.run([qemu, "-accel", "help"], capture_output=True, text=True).stdout
if "hvf" in help_txt:
    accel = ["-accel", "hvf"]

cmd = [
    qemu, "-machine", "virt,gic-version=3", *accel, "-cpu", "host", "-m", "512M",
    "-nographic", "-serial", "stdio", "-monitor", "none",
    "-drive", f"if=pflash,format=raw,readonly=on,file={os.environ['FORGE_IPC_EFI']}",
    "-drive", f"if=pflash,format=raw,file={os.environ['FORGE_IPC_VARS']}",
    "-drive", f"format=raw,file=fat:rw:{os.environ['FORGE_IPC_ESP']}",
    "-drive", f"if=none,id=bootblk,format=raw,readonly=on,file={os.environ['FORGE_IPC_BOOTFS']}",
    "-device", "virtio-blk-device,drive=bootblk",
    "-drive", f"if=none,id=datablk,format=raw,file={os.environ['FORGE_IPC_DATA']}",
    "-device", "virtio-blk-device,drive=datablk",
    "-device", "virtio-rng-device",
]
log_path = pathlib.Path(os.environ["FORGE_IPC_LOG"])
p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.PIPE)
buf = bytearray()
deadline = time.time() + 120
entity_pass = False
forge_pass = False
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
    if (not sent) and ("Veltrix Shell ready" in text or ("[v_shell]" in text and "ready" in text.lower())):
        try:
            p.stdin.write(b"run /bin/u_vlens_entity_probe\n")
            p.stdin.flush()
            sent = True
        except BrokenPipeError:
            break
    if "[vlens-entity-probe] PASS" in text:
        entity_pass = True
    if "[vlens-forge-probe] PASS" in text:
        forge_pass = True
        break
log_path.write_bytes(bytes(buf))
try:
    p.terminate()
    p.wait(timeout=5)
except Exception:
    p.kill()
print(f"entity_pass={entity_pass} forge_pass={forge_pass} log={log_path}")
sys.exit(0 if (entity_pass and forge_pass) else 1)
PY
rm -rf "$VOS/target/qemu-forge"
