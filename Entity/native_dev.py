"""Native development runtime (Nexus 0.0.5 consolidated facade over ForgeNativeDevRuntime).

Function Subtraction (Section 2): Eliminates the duplicate path-jailing, file-staging,
and unittest subprocess runner previously duplicated between Entity/native_dev.py and
Forge/native_dev.py by delegating directly to ForgeNativeDevRuntime while preserving
100% public API compatibility for Entity 0.0.3 callers and tests.
"""
import hashlib
import json
from pathlib import Path

from Dialogue.agent_runtime import MultiAgentCollabBridge, ProjectStatusReader
from Dialogue.resources import DiskGuard, FORBIDDEN_COPY_DIRS, ResourceLimitError
from Forge.native_dev import ForgeNativeDevRuntime


class NativeDevRuntime:
    def __init__(self, workspace_ref, sandbox_dir, disk_guard=None, collab_bridge=None):
        self.workspace = Path(workspace_ref).resolve()
        self.sandbox = Path(sandbox_dir).resolve()
        self.sandbox.mkdir(parents=True, exist_ok=True)
        self.disk = disk_guard or DiskGuard()
        self.collab = collab_bridge
        self.reader = ProjectStatusReader([self.workspace])
        # Single unified native dev runtime (no duplicated file/test execution code).
        self._forge_rt = ForgeNativeDevRuntime(self.sandbox, disk_guard=self.disk)

    def read_code(self, relative_or_abs, max_bytes=16384):
        path = Path(relative_or_abs)
        if not path.is_absolute():
            path = self.workspace / path
        return self.reader.read_excerpt(path, max_bytes=max_bytes)

    def stage_file(self, relative, content):
        """Write into the Entity sandbox via ForgeNativeDevRuntime."""
        raw = content.encode("utf-8")
        if len(raw) > 65536:
            raise ResourceLimitError("Staged file exceeds 64 KiB")
        res = self._forge_rt.write_file(relative, content)
        return {
            "path": str((self.sandbox / res["relative"]).resolve()),
            "relative": res["relative"],
            "sha256": res["sha256"],
            "bytes": res["bytes"],
        }

    def apply_patch_to_sandbox(self, relative, old_snippet, new_snippet):
        src = self.read_code(relative)
        text = src["content"]
        if old_snippet not in text:
            raise ValueError("old_snippet not found in source excerpt/file")
        return self.stage_file(relative, text.replace(old_snippet, new_snippet, 1))

    def run_unittest(self, start_dir=".", pattern="test_*.py", use_sandbox=True):
        rt = self._forge_rt if use_sandbox else ForgeNativeDevRuntime(self.workspace, disk_guard=self.disk)
        cwd = rt.repo
        discover = (cwd / start_dir).resolve()
        discover.relative_to(cwd)
        cmd = ["python3", "-B", "-m", "unittest", "discover", "-s", str(discover), "-p", pattern, "-v"]
        receipt = rt.exec_command(cmd, timeout=90)
        receipt["isolation"] = "entity sandbox" if use_sandbox else "workspace read-exec"
        return receipt

    def develop_and_verify(self, relative, content, test_pattern="test_*.py"):
        staged = self.stage_file(relative, content)
        receipt = self.run_unittest(pattern=test_pattern, use_sandbox=True)
        artifact = {
            "staged": staged,
            "test_receipt": {k: v for k, v in receipt.items() if k != "output_tail"},
            "output_tail": receipt["output_tail"],
        }
        return {
            "artifact_sha256": hashlib.sha256(json.dumps(artifact, sort_keys=True).encode()).hexdigest(),
            "exit_code": receipt["exit_code"],
            "successful": receipt["successful"],
            "receipt": receipt,
            "staged": staged,
        }

    def delegate_real_agent(self, adapter, objective, writable=False, timeout=180):
        bridge = self.collab or MultiAgentCollabBridge()
        return bridge.delegate_turn("cursor", adapter, objective, self.sandbox, writable=writable, timeout=timeout)

    def resource_report(self):
        return {
            "workspace_ref": str(self.workspace),
            "sandbox": str(self.sandbox),
            "sandbox_bytes": self.disk.dir_bytes(self.sandbox),
            "disk": self.disk.snapshot(self.sandbox),
            "forbidden_copy_dirs": sorted(FORBIDDEN_COPY_DIRS),
        }
