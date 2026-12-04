"""CLI entrypoint for V-Lens Nexus 0.0.5."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import EXECUTION_LAYERS, NEXUS_VERSION, PLUGIN_HUB_SCHEMA as PLUGIN_SCHEMA, PROTOCOL_VERSION, SDK_VERSION
from .prometheus_loop import run_nexus_acceptance
from .vm_orchestrator import NexusVMOrchestrator


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="V-Lens Nexus 0.0.5 — Unified System Integration CLI")
    parser.add_argument("--version", action="store_true", help="Print Nexus version metadata")
    parser.add_argument("--fleet-status", action="store_true", help="Query live 6-VM Center + UTM fleet status")
    parser.add_argument("--run-dir", type=Path, help="Run mandatory cross-app E2E acceptance into this directory")
    parser.add_argument("--model", default="gpt-oss-20b:latest", help="Local Ollama model for V-Lens Native runner")
    args = parser.parse_args(argv)

    if args.version:
        print(json.dumps({
            "version": NEXUS_VERSION,
            "protocol": PROTOCOL_VERSION,
            "sdk": SDK_VERSION,
            "plugin_schema": PLUGIN_SCHEMA,
            "execution_layers": sorted(EXECUTION_LAYERS),
        }, indent=2))
        return 0

    if args.fleet_status:
        tmp_db = Path("/tmp/vlens-nexus-fleet-probe.db")
        orch = NexusVMOrchestrator(tmp_db)
        try:
            print(json.dumps(orch.fleet_status(), indent=2, ensure_ascii=False))
        finally:
            orch.close()
        return 0

    if args.run_dir:
        report = run_nexus_acceptance(args.run_dir, ollama_model=args.model)
        print(json.dumps({
            "nexus_acceptance_passed": report["nexus_acceptance_passed"],
            "nexus_release_ready": report["nexus_release_ready"],
            "simulated_results": report["simulated_results"],
            "elapsed_seconds": report["elapsed_seconds"],
            "gates": report["gates"],
            "report_path": report["report_path"],
            "report_sha256": report["report_sha256"],
            "execution_layer_honesty": report["execution_layer_honesty"],
        }, indent=2, ensure_ascii=False))
        return 0 if report["nexus_acceptance_passed"] else 2

    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
