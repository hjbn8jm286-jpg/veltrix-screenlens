"""Preserve unlocked AURUM OPERA meet join capability without modifying AURUM trees.

OPERA one-click / entity join lives on aurum-confluentia:
  `aurum opera meet invite` / `aurum opera meet join` (V-Lens entity HELLO/REGISTER).
This adapter only records the integration contract and verifies reference paths.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any


OPERA_REF = Path("/Users/dangzihao/Veltrix-Puritas/aurum-confluentia")
OPERA_STATUS = {
    "capability": "AURUM OPERA meet join (V-Lens entity)",
    "status": "partial-preserved",
    "runtime": "native-component / host-bridge hybrid on aurum-confluentia",
    "formal_prisma": False,
    "persona_file_meet": "NOT_INTEGRATED",
    "entrypoints": [
        "aurum opera meet invite <name>",
        "aurum opera meet join",
        "aurum opera meet leave",
    ],
    "evidence_script": str(OPERA_REF / "scripts/test_aurum_opera_foundation.py"),
    "doc": str(OPERA_REF / "docs/confluentia/VLENS-OPERA-INTEGRATION.md"),
    "constraint": "OPERA bilateral membership must not expand on V-Lens join (vita_auto=0)",
    "live_market": 0,
    "production_clearance": False,
}


def verify_opera_preservation() -> dict[str, Any]:
    script = OPERA_REF / "scripts/test_aurum_opera_foundation.py"
    doc = OPERA_REF / "docs/confluentia/VLENS-OPERA-INTEGRATION.md"
    return {
        **OPERA_STATUS,
        "paths_exist": {
            "aurum_confluentia": OPERA_REF.is_dir(),
            "foundation_script": script.is_file(),
            "vlens_opera_doc": doc.is_file(),
        },
        "rewritten": False,
        "note": "Universal Congress reuses OPERA join; does not reimplement or delete it.",
    }
