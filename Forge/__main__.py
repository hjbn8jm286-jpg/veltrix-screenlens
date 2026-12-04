"""CLI entrypoint for V-Lens Forge 0.0.4 mandatory end-to-end acceptance.

Usage:
  python3 -m Forge --run-dir .forge-runs/forge-004-acceptance
  python3 -m Forge --local                  # V-Lens native Ollama runtime only
  python3 -m Forge --mic                    # capture live microphone note
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Forge.meeting_bridge import DEFAULT_PLUGIN_DEMAND, DEFAULT_SOFTWARE_DEMAND, ForgeMeetingHost


def main():
    parser = argparse.ArgumentParser(description="V-Lens Forge 0.0.4 Autonomous Engineering Acceptance")
    parser.add_argument(
        "--run-dir",
        default=str(ROOT / ".forge-runs" / time.strftime("forge-004-%Y%m%d-%H%M%S")),
    )
    parser.add_argument("--local", action="store_true", help="Use V-Lens native Ollama runtime only")
    parser.add_argument("--tts", action="store_true", help="Enable macOS say TTS")
    parser.add_argument("--mic", action="store_true", help="Enable live macOS microphone ASR")
    parser.add_argument("--mic-seconds", type=float, default=5.0)
    parser.add_argument("--mic-locale", default="zh-CN")
    parser.add_argument("--vos-ipc-verified", action="store_true", help="Mark after live VOS QEMU Forge IPC PASS")
    parser.add_argument("--requirement", default=DEFAULT_SOFTWARE_DEMAND)
    parser.add_argument("--plugin-requirement", default=DEFAULT_PLUGIN_DEMAND)
    args = parser.parse_args()

    host = ForgeMeetingHost(
        Path(args.run_dir),
        remote=not args.local,
        enable_tts=args.tts,
        enable_mic=args.mic,
        mic_seconds=args.mic_seconds,
        mic_locale=args.mic_locale,
        vos_ipc_verified=args.vos_ipc_verified,
    )
    try:
        res = host.run_acceptance(
            requirement=args.requirement,
            plugin_requirement=args.plugin_requirement,
        )
    finally:
        host.close()
    print(json.dumps(res, ensure_ascii=False, indent=2))
    raise SystemExit(0 if res.get("forge_acceptance_passed") else 1)


if __name__ == "__main__":
    main()
