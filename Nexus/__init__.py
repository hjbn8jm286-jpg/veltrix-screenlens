"""V-Lens Nexus 0.0.5 — System-Level Fusion & Function Subtraction.

Consolidates V-Lens (Genesis/Dialogue/Entity/Forge) with Prometheus (V-Agent/V-Task/V-Audit/V-Memory),
the unified Nexus Plugin Hub, Application Subjects (V-Lens/V-Mail/MedCore/VOS), and the existing
Veltrix Bridge 6-VM Orchestration Center (127.0.0.1:17941).

Honesty constraint (Section 8):
- Strictly separates `host_bridge`, `vm_execution`, `vos_system_service`, and `baremetal_native`.
- Never claims host-bridge or QEMU/VM execution as bare-metal VOS native migration.
- Never fabricates plugin, VM, or agent results.
"""

NEXUS_VERSION = "0.0.5"
PROTOCOL_VERSION = "vlens-nexus/0.0.5"
SDK_VERSION = "vlens-nexus-sdk/0.0.5"
PLUGIN_HUB_SCHEMA = "vlens.nexus.plugin/0.0.5"

# Strict four-layer reality classification (Section 8)
EXECUTION_LAYERS = frozenset({
    "host_bridge",
    "vm_execution",
    "vos_system_service",
    "baremetal_native",
})
