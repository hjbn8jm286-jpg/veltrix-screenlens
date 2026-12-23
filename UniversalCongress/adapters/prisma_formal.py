"""Formal Prisma SOVEREIGN consumer — path-dep bridge + lumen-congress.

Does NOT vendor Prisma Core. Does NOT modify frozen Prisma worktree.
PrismaCompat remains marked separately for Phase 0–1 store only.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

UC_ROOT = Path(__file__).resolve().parents[2]


def discover_prisma_root() -> Path:
    env = os.environ.get("PRISMA_ROOT")
    candidates = []
    if env:
        candidates.append(Path(env))
    candidates.extend(
        [
            Path.home() / "Veltrix-Prisma",
            UC_ROOT.parent / "veltrix-prisma",
            Path("/agent/repos/veltrix-prisma"),
        ]
    )
    for path in candidates:
        if path.is_dir():
            return path
    return Path(env) if env else Path.home() / "Veltrix-Prisma"


def discover_bridge() -> Path:
    env = os.environ.get("SPECTRUM_BRIDGE")
    candidates = []
    if env:
        candidates.append(Path(env))
    candidates.extend(
        [
            UC_ROOT / "tools" / "spectrum-bridge" / "target" / "release" / "spectrum-bridge",
            Path("/agent/repos/veltrix-universal-congress/tools/spectrum-bridge/target/release/spectrum-bridge"),
        ]
    )
    for path in candidates:
        if path.is_file():
            return path
    return Path(env) if env else candidates[1]


PRISMA_ROOT = discover_prisma_root()
BRIDGE = discover_bridge()
LUMEN = PRISMA_ROOT / "target" / "release" / "lumen-congress"


def diagnose_formal_prisma() -> dict[str, Any]:
    root = discover_prisma_root()
    bridge = discover_bridge()
    lumen = root / "target" / "release" / "lumen-congress"
    missing = []
    if not root.is_dir():
        missing.append("prisma_root")
    if not bridge.is_file():
        missing.append("spectrum-bridge")
    if not lumen.is_file():
        missing.append("lumen-congress")
    return {
        "status": "available" if not missing else "BLOCKED",
        "prisma_root": str(root),
        "prisma_root_exists": root.is_dir(),
        "spectrum_bridge": str(bridge),
        "spectrum_bridge_exists": bridge.is_file(),
        "lumen_congress": str(lumen),
        "lumen_congress_exists": lumen.is_file(),
        "missing": missing,
        "note": "Formal Prisma SOVEREIGN is consumed only when the Prisma tree and spectrum-bridge binary exist. Absence is recorded, not simulated.",
    }


def validate_bridge_contract(stdout: str) -> dict[str, Any]:
    lines = [line.strip() for line in stdout.splitlines() if line.strip()]
    header_ok = any(line.startswith("SPECTRUM_BRIDGE|runtime=HOST_PRISMA_SOVEREIGN") for line in lines)
    result_ok = any(line.startswith("RESULT|PASS|") for line in lines)
    native_false = any("native_vid=false" in line for line in lines)
    return {
        "ok": header_ok and result_ok and native_false,
        "header_ok": header_ok,
        "result_ok": result_ok,
        "native_vid_false": native_false,
    }

FORMAL_MARKER = "FORMAL_PRISMA_SOVEREIGN_CONSUMER"
COMPAT_MARKER = "PRISMA_COMPAT_ADAPTER_NOT_FORMAL_INTEGRATION"


def prisma_pins() -> dict[str, Any]:
    tip = subprocess.check_output(
        ["git", "-C", str(PRISMA_ROOT), "rev-parse", "--short", "HEAD"], text=True
    ).strip()
    ancestor = (
        subprocess.call(
            ["git", "-C", str(PRISMA_ROOT), "merge-base", "--is-ancestor", "57c5aa9", "HEAD"]
        )
        == 0
    )
    return {
        "workspace": str(PRISMA_ROOT),
        "freeze_source": "57c5aa9",
        "evidence": "8b1f049",
        "head_reported": "41abf15",
        "tip_now": tip,
        "freeze_is_ancestor": ancestor,
        "hub": "#199",
        "formal_marker": FORMAL_MARKER,
        "compat_retained_marker": COMPAT_MARKER,
        "modified_prisma_tree": False,
    }


def ensure_bridge() -> Path:
    if not BRIDGE.is_file():
        env = os.environ.copy()
        env.setdefault("CARGO_NET_OFFLINE", "true")
        subprocess.check_call(
            ["cargo", "build", "--release", "--offline"],
            cwd=str(BRIDGE.parent.parent),
            env=env,
        )
    return BRIDGE


def run_spectrum_e2e(out_dir: Path) -> dict[str, Any]:
    ensure_bridge()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [str(BRIDGE), "spectrum-e2e", str(out_dir)],
        capture_output=True,
        text=True,
        check=False,
    )
    (out_dir / "spectrum-bridge.stdout.txt").write_text(proc.stdout, encoding="utf-8")
    (out_dir / "spectrum-bridge.stderr.txt").write_text(proc.stderr, encoding="utf-8")
    summary_path = out_dir / "spectrum-summary.json"
    summary = json.loads(summary_path.read_text(encoding="utf-8")) if summary_path.is_file() else {}
    return {
        "ok": proc.returncode == 0 and "RESULT|PASS|" in proc.stdout,
        "rc": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
        "summary": summary,
        "runtime": "HOST_PRISMA_SOVEREIGN",
        "formal": True,
    }


def run_rights_invariants() -> dict[str, Any]:
    ensure_bridge()
    proc = subprocess.run(
        [str(BRIDGE), "rights-invariants"],
        capture_output=True,
        text=True,
        check=False,
    )
    return {
        "ok": proc.returncode == 0 and "RESULT|PASS|" in proc.stdout,
        "rc": proc.returncode,
        "stdout": proc.stdout,
    }


def run_lumen_happy(meeting_token: str, out_dir: Path) -> dict[str, Any]:
    if not LUMEN.is_file():
        return {"ok": False, "error": "lumen-congress binary missing", "path": str(LUMEN)}
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [str(LUMEN), "happy", meeting_token, str(out_dir)],
        capture_output=True,
        text=True,
        check=False,
    )
    (out_dir / "lumen-happy.stdout.txt").write_text(proc.stdout, encoding="utf-8")
    (out_dir / "lumen-happy.stderr.txt").write_text(proc.stderr, encoding="utf-8")
    return {
        "ok": proc.returncode == 0 and "RESULT|PASS|" in proc.stdout,
        "rc": proc.returncode,
        "stdout": proc.stdout,
        "stderr": proc.stderr,
        "runtime": "HOST_PERSONA+LUMEN_SOVEREIGN",
        "simulated": False,
    }


def run_lumen_adversarial(meeting_token: str, out_dir: Path) -> dict[str, Any]:
    if not LUMEN.is_file():
        return {"ok": False, "error": "lumen-congress binary missing"}
    out_dir = Path(out_dir)
    proc = subprocess.run(
        [str(LUMEN), "adversarial", meeting_token],
        capture_output=True,
        text=True,
        check=False,
    )
    (out_dir / "lumen-adv.stdout.txt").write_text(proc.stdout, encoding="utf-8")
    (out_dir / "lumen-adv.stderr.txt").write_text(proc.stderr, encoding="utf-8")
    return {
        "ok": proc.returncode == 0 and "RESULT|PASS|" in proc.stdout,
        "rc": proc.returncode,
        "stdout": proc.stdout,
        "simulated": False,
    }
