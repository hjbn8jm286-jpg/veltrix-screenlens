"""macOS on-device microphone ASR bridge for Dialogue / Entity.

Compiles Dialogue/tools/mic_asr_listen.swift once (cached binary), captures live
mic audio via AVAudioEngine + SFSpeechRecognizer (requiresOnDeviceRecognition).
Never reports simulated success. Permission / empty speech failures are honest.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from Dialogue.resources import DiskGuard, ResourceLimitError

TOOLS_DIR = Path(__file__).resolve().parent / "tools"
SOURCE = TOOLS_DIR / "mic_asr_listen.swift"
INFO_PLIST = TOOLS_DIR / "MicASR-Info.plist"
DEFAULT_BIN_DIR = Path.home() / "Veltrix-Workspace" / "entity-sandboxes" / ".mic-asr-bin"


class MicASRError(RuntimeError):
    pass


def app_bundle_path(bin_dir: Path | None = None) -> Path:
    root = Path(bin_dir or DEFAULT_BIN_DIR)
    root.mkdir(parents=True, exist_ok=True)
    return root / "vlens-mic-asr.app"


def binary_path(bin_dir: Path | None = None) -> Path:
    return app_bundle_path(bin_dir) / "Contents" / "MacOS" / "vlens-mic-asr"


def ensure_binary(bin_dir: Path | None = None, disk_guard: DiskGuard | None = None) -> Path:
    """Build a minimal .app bundle (required for macOS Speech/Mic TCC)."""
    app = app_bundle_path(bin_dir)
    out = binary_path(bin_dir)
    disk = disk_guard or DiskGuard(check_path="/System/Volumes/Data")
    if not SOURCE.is_file():
        raise MicASRError(f"Missing Swift source: {SOURCE}")
    if not INFO_PLIST.is_file():
        raise MicASRError(f"Missing Info.plist: {INFO_PLIST}")
    if (out.is_file() and out.stat().st_mtime >= max(SOURCE.stat().st_mtime, INFO_PLIST.stat().st_mtime)
            and subprocess.run(["codesign", "--verify", str(app)],
                               capture_output=True, timeout=30).returncode == 0):
        return out

    # File Provider can add Finder metadata to the cache during compilation.
    # Sign locally first and never reuse an incomplete build after a failed signing.
    with tempfile.TemporaryDirectory(prefix="vlens-sign-") as stage:
        signed = _build_signed(Path(stage), disk)
        # Verify with strict metadata checks before the sync provider adds its
        # FinderInfo attribute. Verify the signature again at the destination.
        strict = subprocess.run(["codesign", "--verify", "--strict", str(signed)],
                                capture_output=True, text=True, timeout=30)
        if strict.returncode:
            raise MicASRError("signed bundle validation failed: " + strict.stderr[-2000:])
        shutil.copytree(signed, app, dirs_exist_ok=True, copy_function=shutil.copy)
        verify = subprocess.run(["codesign", "--verify", str(app)],
                                capture_output=True, text=True, timeout=30)
        if verify.returncode:
            raise MicASRError("signature verification failed: " + verify.stderr[-2000:])
    return out


def _build_signed(stage: Path, disk: DiskGuard) -> Path:
    app = app_bundle_path(stage)
    out = binary_path(stage)
    swiftc = shutil.which("swiftc")
    if not swiftc:
        raise MicASRError("swiftc unavailable")
    if disk.free_bytes() < 2 * 1024 ** 3:
        raise ResourceLimitError("Refusing mic ASR compile: free disk < 2 GiB")

    macos = app / "Contents" / "MacOS"
    macos.mkdir(parents=True, exist_ok=True)
    plist_dst = app / "Contents" / "Info.plist"
    shutil.copyfile(INFO_PLIST, plist_dst)

    entitlements = app.parent / "vlens-mic.entitlements"
    entitlements.write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        '<plist version="1.0"><dict>'
        '<key>com.apple.security.device.audio-input</key><true/>'
        '</dict></plist>\n',
        encoding="utf-8",
    )
    cmd = [
        swiftc, "-O", "-o", str(out), str(SOURCE),
        "-framework", "Speech",
        "-framework", "AVFoundation",
        "-framework", "Foundation",
        # Embed Info.plist into the Mach-O as well (TCC reads sealed usage strings).
        "-Xlinker", "-sectcreate",
        "-Xlinker", "__TEXT",
        "-Xlinker", "__info_plist",
        "-Xlinker", str(INFO_PLIST),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if res.returncode != 0 or not out.is_file():
        raise MicASRError(
            "swiftc failed: " + ((res.stdout + res.stderr)[-4000:] or "no output")
        )
    # Sign executable first, then the app bundle.
    sign_bin = subprocess.run(
        ["codesign", "--force", "--sign", "-",
         "--entitlements", str(entitlements), str(out)],
        capture_output=True, text=True, timeout=30,
    )
    if sign_bin.returncode != 0:
        raise MicASRError("codesign binary failed: " + (sign_bin.stderr or sign_bin.stdout)[-2000:])
    sign = subprocess.run(
        ["codesign", "--force", "--deep", "--sign", "-",
         "--entitlements", str(entitlements), str(app)],
        capture_output=True, text=True, timeout=30,
    )
    if sign.returncode != 0:
        raise MicASRError("codesign failed: " + (sign.stderr or sign.stdout)[-2000:])
    try:
        out.chmod(0o755)
    except OSError:
        pass
    return app


_EMPTY_SPEECH_ERRORS = frozenset({
    "no_speech_recognized",
    "No speech detected",
})


def _mic_path_live(result: dict) -> bool:
    """True when SFSpeech/mic session ran (incl. empty room); false on TCC/auth crashes."""
    if result.get("ok"):
        return True
    err = str(result.get("error") or "")
    if err in _EMPTY_SPEECH_ERRORS and result.get("on_device"):
        return True
    return False


def listen(
    seconds: float = 6.0,
    locale: str = "zh-CN",
    bin_dir: Path | None = None,
    disk_guard: DiskGuard | None = None,
    timeout: float | None = None,
) -> dict:
    """Capture microphone for `seconds` and return ASR JSON dict (simulated=false).

    Launches the .app via LaunchServices (`open -W -n -a`) so TCC reads the
    bundle Info.plist. Direct exec of Contents/MacOS/* aborts with missing
    NSSpeechRecognitionUsageDescription even when the key is sealed in Mach-O.
    """
    binary = ensure_binary(bin_dir=bin_dir, disk_guard=disk_guard)
    app = app_bundle_path(bin_dir)
    wait = timeout if timeout is not None else max(20.0, float(seconds) + 25.0)
    tmp = Path(tempfile.mkdtemp(prefix="vlens-mic-asr-"))
    out_path = tmp / "stdout.txt"
    err_path = tmp / "stderr.txt"
    out_path.write_text("", encoding="utf-8")
    err_path.write_text("", encoding="utf-8")
    started = time.monotonic()
    try:
        res = subprocess.run(
            [
                "open", "-W", "-n",
                "--stdout", str(out_path),
                "--stderr", str(err_path),
                "-a", str(app),
                "--args",
                "--seconds", str(float(seconds)),
                "--locale", str(locale),
            ],
            capture_output=True,
            text=True,
            timeout=wait,
        )
        stdout = out_path.read_text(encoding="utf-8", errors="replace")
        stderr = err_path.read_text(encoding="utf-8", errors="replace")
        # open itself may print nothing; merge its stderr for diagnostics.
        if res.stderr:
            stderr = (stderr + "\n" + res.stderr).strip()
    except subprocess.TimeoutExpired as exc:
        stdout = out_path.read_text(encoding="utf-8", errors="replace") if out_path.is_file() else ""
        stderr = err_path.read_text(encoding="utf-8", errors="replace") if err_path.is_file() else ""
        elapsed = round(time.monotonic() - started, 4)
        return {
            "ok": False,
            "error": "listen_timeout",
            "exit_code": -1,
            "stderr_tail": (stderr or str(exc))[-2000:],
            "stdout_tail": stdout[-2000:],
            "elapsed_seconds": elapsed,
            "simulated": False,
            "source": "microphone",
            "launch": "open-a",
            "binary": str(binary),
        }
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    elapsed = round(time.monotonic() - started, 4)
    line = (stdout or "").strip().splitlines()
    payload = None
    if line:
        try:
            payload = json.loads(line[-1])
        except json.JSONDecodeError:
            payload = None
    if not isinstance(payload, dict):
        return {
            "ok": False,
            "error": "invalid_cli_output",
            "exit_code": res.returncode,
            "stderr_tail": (stderr or "")[-2000:],
            "stdout_tail": (stdout or "")[-2000:],
            "elapsed_seconds": elapsed,
            "simulated": False,
            "source": "microphone",
            "launch": "open-a",
            "binary": str(binary),
        }
    payload.setdefault("simulated", False)
    payload.setdefault("source", "microphone")
    payload["exit_code"] = res.returncode
    payload["elapsed_seconds"] = elapsed
    payload["binary"] = str(binary)
    payload["launch"] = "open-a"
    return payload


def capture_into_voice(voice_channel, speaker_id: str, *, seconds: float = 6.0,
                       locale: str = "zh-CN", seq: int = 1) -> dict:
    """Listen on mic, then publish ASR fragments into VVoiceChannel."""
    result = listen(seconds=seconds, locale=locale)
    live = _mic_path_live(result)
    text = str(result.get("text") or "").strip()
    if not result.get("ok") or not text:
        return {
            "ok": False,
            "text": text,
            "listen": result,
            "event": None,
            "simulated": False,
            "voice_asr_live_mic": live,
            "on_device": bool(result.get("on_device", live)),
        }
    end_ms = int(float(result.get("seconds") or seconds) * 1000)
    # Stream partials then final.
    last_ev = None
    partials = list(result.get("partials") or [])
    for i, frag in enumerate(partials[:-1] or []):
        if frag and frag.strip():
            last_ev = voice_channel.ingest_asr_fragment(
                speaker_id, seq + i, frag.strip(), 0, end_ms, is_final=False,
                source="microphone",
            )
    last_ev = voice_channel.ingest_asr_fragment(
        speaker_id, seq + max(len(partials), 1), text, 0, end_ms, is_final=True,
        source="microphone",
    )
    if hasattr(voice_channel, "barge_in"):
        # Human speech interrupts any active TTS.
        voice_channel.barge_in(speaker_id, reason="microphone_asr", transcript=text)
    return {
        "ok": True,
        "text": text,
        "listen": result,
        "event": last_ev,
        "simulated": False,
        "voice_asr_live_mic": True,
        "on_device": bool(result.get("on_device", True)),
    }
