"""Run Entity 0.0.3 joint meeting host.

  python3 -m Entity --run-dir .entity-runs/<stamp>
  python3 -m Entity --mic                 # live microphone ASR for host demand
  python3 -m Entity --local               # host NativeDevRuntime only
"""
import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from Entity.meeting_host import EntityMeetingHost


def main():
    parser = argparse.ArgumentParser(description="V-Lens Entity 0.0.3 joint meeting")
    parser.add_argument(
        "--run-dir",
        default=str(ROOT / ".entity-runs" / time.strftime("%Y%m%d-%H%M%S")),
    )
    parser.add_argument(
        "--adapter-map",
        default="",
        help="Optional JSON object mapping app→adapter",
    )
    parser.add_argument(
        "--local", action="store_true",
        help="Disable remote collab; use host NativeDevRuntime only",
    )
    parser.add_argument(
        "--no-tts", action="store_true",
        help="Disable macOS say TTS",
    )
    parser.add_argument(
        "--mic", action="store_true",
        help="Capture live microphone ASR for the host development demand",
    )
    parser.add_argument("--mic-seconds", type=float, default=6.0)
    parser.add_argument("--mic-locale", default="zh-CN")
    args = parser.parse_args()
    adapter_map = json.loads(args.adapter_map) if args.adapter_map.strip() else None
    host = EntityMeetingHost(
        args.run_dir,
        remote=not args.local,
        enable_tts=not args.no_tts,
        enable_mic=args.mic,
        mic_seconds=args.mic_seconds,
        mic_locale=args.mic_locale,
    )
    try:
        result = host.run(adapter_map=adapter_map)
    finally:
        host.close()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    raise SystemExit(0 if result.get("sandbox_joint_cycle_accepted") else 1)


if __name__ == "__main__":
    main()
