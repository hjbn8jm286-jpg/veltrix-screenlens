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
BRIDGE = UC_ROOT / "tools" / "spectrum-bridge" / "target" / "release" / "spectrum-bridge"
PRISMA_ROOT = Path(os.environ.get("PRISMA_ROOT", str(Path.home() / "Veltrix-Prisma")))
LUMEN = PRISMA_ROOT / "target" / "release" / "lumen-congress"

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
