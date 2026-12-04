"""V-LENS 0.0.6 — CONGRESSUS: Unified Federated Meeting, Agent Employment & Autonomous Boundary Engine.

Deeply fuses:
- V-Federation RSFA (`veltrix_genesis.GenesisEngine`)
- V-ID & V-Agent Passport (`veltrix_identity.agent_passport`)
- V-Treaty (`veltrix_treaty.mercatus_federation`)
- VTX MERCATUS Rust binary (`vtx-mercatus`, live_market=0)
- Veltrix Bridge SBA + Codex Network Center 6-VM Orchestrator (`127.0.0.1:17941`)
- Unified NexusPluginHub + Forge + ApplicationSubjectManager + Honest V-Audit
"""
from __future__ import annotations

import sys
from pathlib import Path

CONGRESSUS_VERSION = "0.0.6"
CONGRESSUS_CODENAME = "CONGRESSUS"

# Honest 7-layer execution maturity taxonomy (Chapter 19)
EXECUTION_LAYERS = (
    "host_bridge",
    "vm_execution",
    "external_execution",
    "native_component",
    "native_gui_partial",
    "native_live",
    "baremetal_native",
)

# Default read-only federation source roots (reuses existing V-Federation without duplicating code)
FEDERATION_CANDIDATE_ROOTS = (
    Path("/Users/dangzihao/Veltrix-Mercatus/veltrix-federation"),
    Path("/Users/dangzihao/Veltrix-Concordia/veltrix-federation"),
)

VTX_MERCATUS_BIN_CANDIDATES = (
    Path("/Users/dangzihao/Veltrix-Mercatus/Veltrix-Native/target/release/vtx-mercatus"),
    Path("/Users/dangzihao/Veltrix-Congressus/Veltrix-Native/target/release/vtx-mercatus"),
)


def ensure_federation_paths() -> Path:
    """Add verified read-only V-Federation Python packages to sys.path without duplicating repos."""
    for root in FEDERATION_CANDIDATE_ROOTS:
        if (root / "genesis" / "veltrix_genesis").is_dir():
            for sub in ("genesis", "identity", "treaty", "sovereign"):
                p = str(root / sub)
                if p not in sys.path:
                    sys.path.insert(0, p)
            return root
    raise FileNotFoundError("Could not locate veltrix-federation (RSFA/identity/treaty) packages")


def locate_vtx_mercatus_binary() -> Path:
    for cand in VTX_MERCATUS_BIN_CANDIDATES:
        if cand.is_file():
            return cand
    raise FileNotFoundError("Compiled Rust vtx-mercatus binary not found")
