"""Real application adapters for Entity 0.0.3 joint meetings.

Each adapter reports *measured* local status only. Missing systems are marked
unavailable — never replaced with simulated success.
"""
import json
from pathlib import Path

from Dialogue.agent_runtime import ProjectStatusReader
from Dialogue.resources import DiskGuard


DEFAULT_ROOTS = {
    "vlens": Path("/Users/dangzihao/Documents/ChatGPT/ScreenLens"),
    "vmail": Path("/Users/dangzihao/Documents/ChatGPT/Veltrix-Native-vmail-awk"),
    "medcore": Path("/Users/dangzihao/Documents/ChatGPT/MedCore"),
    "vos": Path("/Users/dangzihao/Documents/ChatGPT/Veltrix-Native-net01"),
}


class AppAdapter:
    name = "base"
    kind = "application"

    def __init__(self, root=None, disk_guard=None):
        self.root = Path(root or DEFAULT_ROOTS.get(self.name, ".")).resolve()
        self.disk = disk_guard or DiskGuard(check_path="/System/Volumes/Data")

    def available(self):
        return self.root.is_dir()

    def capability_profile(self):
        return {
            "app": self.name,
            "can_meet": True,
            "can_delegate": True,
            "can_develop": self.name in {"vlens", "medcore"},
            "can_review": True,
            "workspace_ref": str(self.root),
        }

    def status_report(self):
        if not self.available():
            return {
                "app": self.name,
                "available": False,
                "error": f"workspace missing: {self.root}",
                "simulated": False,
            }
        reader = ProjectStatusReader([self.root])
        try:
            git = reader.git_summary(self.root)
        except Exception as exc:  # noqa: BLE001 — surface real failure
            return {
                "app": self.name,
                "available": True,
                "git_error": str(exc),
                "simulated": False,
            }
        report = {
            "app": self.name,
            "available": True,
            "simulated": False,
            "git": git,
            "disk": self.disk.snapshot(),
            "capability_profile": self.capability_profile(),
        }
        return report


class VLensAdapter(AppAdapter):
    name = "vlens"

    def status_report(self):
        report = super().status_report()
        if not report.get("available"):
            return report
        report["modules"] = {
            "Platform": (self.root / "Platform").is_dir(),
            "Genesis": (self.root / "Genesis").is_dir(),
            "Dialogue": (self.root / "Dialogue").is_dir(),
            "Entity": (self.root / "Entity").is_dir(),
            "Forge": (self.root / "Forge").is_dir(),
            "Nexus": (self.root / "Nexus").is_dir(),
        }
        report["self_agent_required"] = True
        return report


class VMailAdapter(AppAdapter):
    name = "vmail"

    def status_report(self):
        report = super().status_report()
        if not report.get("available"):
            return report
        net01 = DEFAULT_ROOTS["vos"]
        hpke_evidence = sorted((net01 / "reports").glob("vmail-hpke-*.txt")) if (net01 / "reports").is_dir() else []
        report["transport_boundary"] = {
            "tls13_and_hpke_1to1_qemu_verified": bool(hpke_evidence),
            "group_mls_in_vos_el0": "UNAVAILABLE (E_NOSYS)",
            "baremetal_arm64_verified": False,
        }
        report["local_vmail_sources"] = {
            "svc_vmail.rs": (self.root / "userspace/apps/src/svc_vmail.rs").is_file(),
            "README": (self.root / "README.md").is_file(),
        }
        return report


class MedCoreAdapter(AppAdapter):
    name = "medcore"

    def status_report(self):
        report = super().status_report()
        if not report.get("available"):
            return report
        bridge = self.root / "Veltrix-Bridge"
        report["veltrix_bridge"] = {
            "present": bridge.is_dir(),
            "readme": (bridge / "README.md").is_file() if bridge.is_dir() else False,
        }
        return report


class VOSSystemAdapter(AppAdapter):
    name = "vos"
    kind = "system"

    def status_report(self):
        report = super().status_report()
        if not report.get("available"):
            return report
        svc = self.root / "userspace/apps/src"
        services = sorted(p.name for p in svc.glob("svc_*.rs")) if svc.is_dir() else []
        forge_ipc_log = DEFAULT_ROOTS["vlens"] / ".forge-runs/vos-forge-ipc/qemu-forge-ipc.log"
        ipc_verified = False
        if forge_ipc_log.is_file():
            try:
                ipc_verified = "[vlens-forge-probe] PASS" in forge_ipc_log.read_text(errors="replace")
            except OSError:
                ipc_verified = False
        report["services_present"] = services
        report["vlens_service_linked"] = "svc_vlens_entity.rs" in services
        report["vos_qemu_ipc_verified"] = ipc_verified
        report["baremetal_arm64_verified"] = False
        report["note"] = (
            "QEMU aarch64 HVF EL0 IPC verified (svc_vlens_entity); bare-metal ARM64 not tested."
            if ipc_verified
            else "VOS boot/IPC runtime acceptance not verified on disk."
        )
        return report


ADAPTERS = {
    "vlens": VLensAdapter,
    "vmail": VMailAdapter,
    "medcore": MedCoreAdapter,
    "vos": VOSSystemAdapter,
}


def load_adapter(name, root=None, disk_guard=None):
    cls = ADAPTERS.get(name)
    if cls is None:
        raise KeyError(f"Unknown adapter: {name}")
    return cls(root=root, disk_guard=disk_guard)


def collect_joint_status(disk_guard=None):
    out = {}
    for name in ADAPTERS:
        out[name] = load_adapter(name, disk_guard=disk_guard).status_report()
    return out
