"""Use the existing Veltrix executor; never alter its policy or approve on behalf of users."""
import importlib
import hashlib
import sys
from pathlib import Path


class HubAdapter:
    def __init__(self, runtime=None):
        self.runtime = Path(runtime or Path.home()/"Veltrix-Workspace/runtime").resolve()
        if not (self.runtime/"collab.py").is_file():
            raise RuntimeError("Existing Veltrix runtime unavailable")
        sys.path.insert(0, str(self.runtime))
        self.hub = importlib.import_module("collab")

    def validate_policy_text(self, full_text, writable):
        mode = "workspace-write" if writable else "read-only"
        # A path wrapper must not hide the complete input from existing approval
        # and credential rules. Force the original classifications onto the task;
        # delegate still applies its normal wrapper/project policy as well.
        if not isinstance(full_text, str) or len(full_text.encode()) > 65536:
            raise ValueError("Bounded full policy text required")
        if self.hub.mh.SECRET_RE.search(full_text):
            raise RuntimeError("Full meeting input matched credential policy; not delegated")
        return tuple(self.hub.classify_restricted("V-Lens Genesis agent turn", full_text, mode))

    def submit(self, agent, objective, project, writable, session="", cwd="", policy_text=None):
        mode = "workspace-write" if writable else "read-only"
        full_text = objective if policy_text is None else policy_text
        reasons = self.validate_policy_text(full_text, writable)
        task, error = self.hub.delegate(
            "codex", agent, objective, title="V-Lens Genesis agent turn",
            mode=mode, project=str(project), force_reasons=tuple(reasons),
            timeout=240, max_retries=0, no_fallback=True, spawn=False,
            keep_session=True, resume_session=session, resume_cwd=cwd if session else "")
        if error or not task:
            raise RuntimeError(error or "Hub returned no task")
        return task

    def current(self, task_id):
        return self.hub.get_task(task_id)

    def execute(self, task):
        if task["status"] == "queued":
            return self.hub.run_task(task["id"], wait_slot=30)
        return task

    def cancel(self, task_id):
        return self.hub.cancel(task_id, by="codex")

    def metadata(self, task):
        # Only selected, bounded fields leave the adapter. No process environment/config.
        return {k: task.get(k) for k in (
            "id", "to", "status", "created", "started", "finished", "child_pid",
            "native_session", "native_cwd", "attempts", "error_kind", "history", "worktree")}

    def trace(self, task):
        path=self.hub.RUNS/task["id"]/('attempt'+str(task.get("attempts",1))+'.out')
        if not path.is_file():
            raise RuntimeError("Missing actual executor trace")
        with path.open('rb') as stream:
            data=stream.read(262145)
        return {"text":self.hub.redact(data[:262144].decode('utf-8',errors='replace')),
                "truncated":len(data)>262144,"captured_sha256":hashlib.sha256(data[:262144]).hexdigest(),
                "source":"Veltrix executor child stdout/stderr", "bytes_on_disk":path.stat().st_size}
