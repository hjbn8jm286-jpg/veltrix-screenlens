"""CLI entrypoint for V-LENS 0.0.6 — CONGRESSUS."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .orchestrator import run_congressus_joint_acceptance


def main() -> int:
    parser = argparse.ArgumentParser(description="V-Lens 0.0.6 CONGRESSUS Orchestrator")
    sub = parser.add_subparsers(dest="cmd", required=True)
    acc = sub.add_parser("acceptance", help="Run Chapter 21 18-step Mandatory Joint Acceptance")
    acc.add_argument("--run-dir", default=".congressus-runs/live-acceptance")
    acc.add_argument("--no-ollama", action="store_true")
    acc.add_argument("--allow-host-fallback", action="store_true")
    args = parser.parse_args()

    if args.cmd == "acceptance":
        rep = run_congressus_joint_acceptance(
            Path(args.run_dir),
            use_ollama=not args.no_ollama,
            require_live_vm=not args.allow_host_fallback,
        )
        print(json.dumps({
            "ok": rep["ok"],
            "steps_passed": rep["steps_passed"],
            "steps_total": rep["steps_total"],
            "aurum_ok": rep["aurum_hard_isolation"]["ok"],
            "live_market": rep["live_market"],
            "simulated_results": rep["simulated_results"],
            "elapsed_seconds": rep["elapsed_seconds"],
            "report_path": rep["report_path"],
            "report_sha256": rep["report_sha256"],
        }, indent=2, ensure_ascii=False))
        return 0 if rep["ok"] else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
