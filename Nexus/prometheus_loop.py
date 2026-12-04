"""Prometheus Unified Execution Backbone & Cross-App Closed Loop (Sections 6 & 7).

Single unified closed loop:
  Cross-App Meeting #1 (DialogueEngine)
    -> Formal Discussion & Resolution -> Approval
    -> Persistent V-Task (SQLite state machine: idempotency, pause/resume/cancel, rollback)
    -> App Subject Team (ApplicationSubjectManager + ForgeAgentFactory)
    -> Nexus Plugin Discovery & Invocation (existing plugin + Forge missing plugin)
    -> 6-VM Orchestration Center Dispatch (real Ubuntu ARM64 VM via 127.0.0.1:17941)
    -> Independent Cross-Identity Audit (distinct auditor re-runs isolated tests + verifies receipts)
    -> V-Audit (SHA-256 hash chain, honestly immutable=False) + V-Memory Writeback
    -> Cross-App Meeting #2 Writeback (links tasks, git diff SHA-256, test receipts,
       plugin versions/SHA-256, VM receipts, and V-Audit hash chain)

Zero simulated execution results. Strictly labels every step with its honest execution_layer:
`host_bridge` | `vm_execution` | `vos_system_service` | `baremetal_native`.
"""
from __future__ import annotations

import hashlib
import json
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from Dialogue.meeting_engine import DialogueEngine
from Dialogue.resources import DiskGuard
from Entity.registry import EntityRegistry
from Entity.remote_collab import ENTITY_SANDBOX_ROOT, ensure_git_sandbox
from Forge import PLUGIN_SCHEMA as FORGE_PLUGIN_SCHEMA
from Forge.agent_factory import ForgeAgentFactory
from Forge.native_dev import ForgeNativeDevRuntime, TaskCheckpointStore
from Forge.plugin_forge import PluginForge
from Forge.storage import ContentAddressedStore, ResourceBudgetManager
from Forge.team_orchestrator import AutonomousTeamOrchestrator
from Forge.vlens_agent_runner import VLensNativeAgentRunner

from . import EXECUTION_LAYERS, NEXUS_VERSION, PLUGIN_HUB_SCHEMA, PROTOCOL_VERSION, SDK_VERSION
from .app_subjects import ApplicationSubjectManager
from .registry import NexusPermissionError, NexusPluginHub
from .vm_orchestrator import NexusVMOrchestrator

DEFAULT_CROSS_APP_REQUIREMENT = (
    "V-Mail requests a deterministic Python mail-triage library (`mailtriage.py` + `test_mailtriage.py`) "
    "in this git repository:\n"
    "1) `mailtriage.py`: provides `triage_thread(messages: list[dict]) -> dict` where each message has "
    "`id`, `sender`, `subject`, `body`, `urgent` (bool, optional), `age_hours` (float/int, optional). "
    "It computes: `priority` ('high' if any message has urgent=True or age_hours>=24 or 'urgent'/'outage' in subject/body case-insensitively; "
    "else 'medium' if len(messages)>=3 or any message has age_hours>=8; else 'low'), `message_count`, `unique_senders` (sorted list), "
    "`summary_digest` (16-char lowercase hex sha256 prefix of sorted message ids joined by ','). "
    "Raises `ValueError` if `messages` is empty or not a list.\n"
    "2) `test_mailtriage.py`: thorough unittest suite covering high/medium/low priority, case-insensitive keyword detection, "
    "unique_senders sorting, deterministic summary_digest, and empty/invalid input ValueError.\n"
    "Standard library only. No network. No external dependencies. "
    "Write ONLY two files: `mailtriage.py` and `test_mailtriage.py` (no README, LICENSE, Makefile, or dotfiles)."
)

DEFAULT_MISSING_PLUGIN_DEMAND = (
    "Create a V-Lens Nexus skill plugin (`vmail.thread_metrics`, version `0.1.0`, capability `vmail.score_threads`) "
    "with entrypoint `score_threads(payload)` that accepts `payload['threads']` (list of dicts with "
    "`thread_id`, `unread` int, `age_hours` float/int, `vip` bool optional) and returns "
    "`{'total_threads': int, 'high_risk_ids': [str], 'max_age_hours': float, 'avg_unread': float}` "
    "where a thread is high risk if `vip` is True or `age_hours >= 24` or `unread >= 5`. "
    "Raise `ValueError` if `threads` is missing or not a list. Include a complete unittest suite. "
    "Standard library only; no os.system/subprocess/socket/eval/exec."
)


class VAuditChain:
    """Tamper-evident SHA-256 chained audit log (aligned with Romantica V-Audit; immutable=False)."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.db:
            self.db.execute(
                """
                CREATE TABLE IF NOT EXISTS audit_events (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_id TEXT UNIQUE NOT NULL,
                    actor TEXT NOT NULL,
                    app_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    execution_layer TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    event_hash TEXT NOT NULL,
                    created_at REAL NOT NULL
                )
                """
            )

    def close(self) -> None:
        with self.lock:
            self.db.close()

    def record(
        self,
        *,
        actor: str,
        app_id: str,
        action: str,
        execution_layer: str,
        payload: dict[str, Any],
    ) -> dict:
        if execution_layer not in EXECUTION_LAYERS:
            raise ValueError(f"Unknown execution_layer: {execution_layer}")
        now = time.time()
        event_id = f"vaud-{secrets.token_hex(6)}"
        payload_s = json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)
        with self.lock, self.db:
            last = self.db.execute(
                "SELECT event_hash FROM audit_events ORDER BY seq DESC LIMIT 1"
            ).fetchone()
            prev_hash = last["event_hash"] if last else "GENESIS"
            material = f"{prev_hash}|{event_id}|{actor}|{app_id}|{action}|{execution_layer}|{payload_s}"
            ev_hash = hashlib.sha256(material.encode("utf-8")).hexdigest()
            cur = self.db.execute(
                """
                INSERT INTO audit_events
                (event_id, actor, app_id, action, execution_layer, payload_json, prev_hash, event_hash, created_at)
                VALUES (?,?,?,?,?,?,?,?,?)
                """,
                (event_id, actor, app_id, action, execution_layer, payload_s, prev_hash, ev_hash, now),
            )
            seq = cur.lastrowid
        return {
            "seq": seq,
            "event_id": event_id,
            "prev_hash": prev_hash,
            "event_hash": ev_hash,
            "immutable": False,  # Honest: local SQLite can be modified by host admin.
        }

    def verify_chain(self) -> dict:
        with self.lock:
            rows = self.db.execute("SELECT * FROM audit_events ORDER BY seq ASC").fetchall()
        expected_prev = "GENESIS"
        for r in rows:
            if r["prev_hash"] != expected_prev:
                return {"valid": False, "broken_seq": r["seq"], "count": len(rows), "immutable": False}
            material = (
                f"{r['prev_hash']}|{r['event_id']}|{r['actor']}|{r['app_id']}|"
                f"{r['action']}|{r['execution_layer']}|{r['payload_json']}"
            )
            calc = hashlib.sha256(material.encode("utf-8")).hexdigest()
            if calc != r["event_hash"]:
                return {"valid": False, "broken_seq": r["seq"], "count": len(rows), "immutable": False}
            expected_prev = calc
        return {
            "valid": True,
            "count": len(rows),
            "head_hash": expected_prev,
            "immutable": False,
        }


class VTaskLedger:
    """Unified persistent V-Task ledger with idempotency, state transitions, and rollback."""

    VALID_STATES = frozenset({
        "proposed", "approved", "running", "paused", "completed", "failed", "cancelled", "rolled_back"
    })

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        with self.db:
            self.db.executescript(
                """
                CREATE TABLE IF NOT EXISTS vtasks (
                    vtask_id TEXT PRIMARY KEY,
                    idempotency_key TEXT UNIQUE NOT NULL,
                    meeting_id TEXT NOT NULL,
                    requester_app TEXT NOT NULL,
                    executor_app TEXT NOT NULL,
                    title TEXT NOT NULL,
                    requirement TEXT NOT NULL,
                    state TEXT NOT NULL,
                    execution_layer TEXT NOT NULL,
                    evidence_json TEXT NOT NULL DEFAULT '{}',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS vmemory (
                    mem_id TEXT PRIMARY KEY,
                    app_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    evidence_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                """
            )

    def close(self) -> None:
        with self.lock:
            self.db.close()

    def create_task(
        self,
        *,
        idempotency_key: str,
        meeting_id: str,
        requester_app: str,
        executor_app: str,
        title: str,
        requirement: str,
        execution_layer: str = "host_bridge",
    ) -> dict:
        with self.lock:
            existing = self.db.execute(
                "SELECT * FROM vtasks WHERE idempotency_key=?", (idempotency_key,)
            ).fetchone()
            if existing:
                rec = self._task_row(existing)
                rec["idempotent_replay"] = True
                return rec
            vtask_id = f"vtk-{secrets.token_hex(6)}"
            now = time.time()
            with self.db:
                self.db.execute(
                    """
                    INSERT INTO vtasks
                    (vtask_id, idempotency_key, meeting_id, requester_app, executor_app,
                     title, requirement, state, execution_layer, evidence_json, created_at, updated_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        vtask_id, idempotency_key, meeting_id, requester_app, executor_app,
                        title, requirement, "proposed", execution_layer, "{}", now, now,
                    ),
                )
            rec = self.get_task(vtask_id)
            rec["idempotent_replay"] = False
            return rec

    def transition(self, vtask_id: str, state: str, *, evidence_patch: dict | None = None) -> dict:
        if state not in self.VALID_STATES:
            raise ValueError(f"Invalid V-Task state: {state}")
        with self.lock, self.db:
            cur = self.get_task(vtask_id)
            ev = dict(cur["evidence"])
            if evidence_patch:
                ev.update(evidence_patch)
            self.db.execute(
                "UPDATE vtasks SET state=?, evidence_json=?, updated_at=? WHERE vtask_id=?",
                (state, json.dumps(ev, ensure_ascii=False, default=str), time.time(), vtask_id),
            )
        return self.get_task(vtask_id)

    def write_memory(self, *, app_id: str, kind: str, summary: str, evidence: dict) -> dict:
        mem_id = f"vmem-{secrets.token_hex(6)}"
        now = time.time()
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO vmemory(mem_id, app_id, kind, summary, evidence_json, created_at) VALUES(?,?,?,?,?,?)",
                (mem_id, app_id, kind, summary, json.dumps(evidence, ensure_ascii=False, default=str), now),
            )
        return {"mem_id": mem_id, "app_id": app_id, "kind": kind, "summary": summary}

    def get_task(self, vtask_id: str) -> dict:
        with self.lock:
            row = self.db.execute("SELECT * FROM vtasks WHERE vtask_id=?", (vtask_id,)).fetchone()
        if not row:
            raise KeyError(f"Unknown vtask_id: {vtask_id}")
        return self._task_row(row)

    @staticmethod
    def _task_row(row: sqlite3.Row) -> dict:
        return {
            "vtask_id": row["vtask_id"],
            "idempotency_key": row["idempotency_key"],
            "meeting_id": row["meeting_id"],
            "requester_app": row["requester_app"],
            "executor_app": row["executor_app"],
            "title": row["title"],
            "requirement": row["requirement"],
            "state": row["state"],
            "execution_layer": row["execution_layer"],
            "evidence": json.loads(row["evidence_json"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }


def _independent_isolated_audit(
    *,
    sandbox_repo: Path,
    developer_agent_id: str,
    auditor_agent_id: str,
    developer_backend: str,
    auditor_backend: str,
    vm_receipt: dict,
    forged_plugin_receipt: dict,
    existing_plugin_receipt: dict,
    audit_chain_status: dict,
    llm_runner: VLensNativeAgentRunner | None = None,
) -> dict:
    """Independent Auditor verifies deliverable in a fresh isolated copy + checks all receipts."""
    if developer_agent_id == auditor_agent_id:
        raise PermissionError("Auditor identity must be distinct from Developer identity")
    if developer_backend == auditor_backend:
        raise PermissionError("Auditor backend must be distinct from Developer backend")

    checks: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="nexus-audit-copy-") as tmp:
        copy_dir = Path(tmp) / "repo"
        shutil.copytree(sandbox_repo, copy_dir, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        test_res = subprocess.run(
            ["python3", "-B", "-m", "unittest", "discover", "-s", str(copy_dir), "-p", "test_*.py", "-v"],
            cwd=copy_dir,
            capture_output=True,
            text=True,
            timeout=60,
        )
        checks["isolated_unittest_ok"] = test_res.returncode == 0
        checks["isolated_unittest_output"] = (test_res.stdout + test_res.stderr)[-3000:]

    git_log = subprocess.run(
        ["git", "-C", str(sandbox_repo), "log", "-n", "2", "--oneline"],
        capture_output=True, text=True, timeout=15,
    )
    git_diff = subprocess.run(
        ["git", "-C", str(sandbox_repo), "diff", "HEAD~1..HEAD"],
        capture_output=True, text=True, timeout=15,
    )
    diff_bytes = git_diff.stdout.encode("utf-8", errors="replace")
    checks["git_commit_present"] = git_log.returncode == 0 and bool(git_log.stdout.strip())
    checks["git_diff_sha256"] = hashlib.sha256(diff_bytes).hexdigest()
    checks["git_diff_bytes"] = len(diff_bytes)

    checks["existing_plugin_invoked"] = bool(existing_plugin_receipt.get("output_sha256"))
    checks["forged_plugin_invoked"] = bool(forged_plugin_receipt.get("output_sha256"))
    checks["vm_execution_ok"] = (
        vm_receipt.get("status") == "completed"
        and vm_receipt.get("exit_code") == 0
        and vm_receipt.get("execution_layer") == "vm_execution"
        and "[VM_HOST]" in str(vm_receipt.get("output_tail") or "")
    )
    checks["audit_chain_valid"] = bool(audit_chain_status.get("valid"))

    review_note = ""
    if llm_runner is not None:
        try:
            resp = llm_runner.call_llm(
                auditor_agent_id,
                "You are an independent security and engineering auditor. Return JSON {\"verdict\":\"PASS\"|\"FAIL\",\"summary\":\"...\"}.",
                f"Review verification checks and git diff excerpt:\nChecks: {json.dumps({k: v for k, v in checks.items() if k != 'isolated_unittest_output'})}\nDiff:\n{git_diff.stdout[:2500]}",
                expect_json=True,
                max_tokens=400,
                timeout=90.0,
            )
            if resp.get("ok") and isinstance(resp.get("parsed"), dict):
                review_note = str(resp["parsed"].get("summary") or "")
        except Exception as exc:
            review_note = f"optional_llm_note_skipped: {exc}"

    all_passed = all([
        checks["isolated_unittest_ok"],
        checks["git_commit_present"],
        checks["existing_plugin_invoked"],
        checks["forged_plugin_invoked"],
        checks["vm_execution_ok"],
        checks["audit_chain_valid"],
    ])
    return {
        "auditor_agent_id": auditor_agent_id,
        "auditor_backend": auditor_backend,
        "developer_agent_id": developer_agent_id,
        "developer_backend": developer_backend,
        "verdict": "PASS" if all_passed else "FAIL",
        "passed": all_passed,
        "checks": checks,
        "review_note": review_note,
        "simulated": False,
    }


def _forge_missing_plugin_with_llm(
    *,
    llm_runner: VLensNativeAgentRunner,
    plugin_dev_agent_id: str,
    verifier_agent_id: str,
    nexus_hub: NexusPluginHub,
    plugin_id: str,
    version: str,
    capability: str,
    provider_app_id: str,
    demand: str,
) -> dict:
    """Use V-Lens Native LLM + PluginForge to author, AST-scan, sandbox-test, and register a missing plugin."""
    sys_prompt = (
        "You are a V-Lens Forge Plugin Engineer. Return ONLY a JSON object with keys:\n"
        '{"entrypoint": "score_threads", "source_code": "<full python module>", '
        '"test_code": "<full unittest module importing plugin and testing plugin.score_threads>"}.\n'
        "Rules: Python stdlib ONLY. Do NOT import os, subprocess, socket, urllib, http, shutil, ctypes, sys, pathlib. "
        "Do NOT call eval/exec/open/__import__. Test module must `import plugin` and subclass `unittest.TestCase`."
    )
    last_err = ""
    last_code = ""
    last_test = ""
    for attempt in range(1, 4):
        if attempt == 1:
            prompt = demand
        else:
            prompt = (
                f"{demand}\n\nPrevious attempt ({attempt - 1}) failed with:\n{last_err}\n\n"
                f"Previous source_code:\n{last_code[:2000]}\n\n"
                f"Previous test_code:\n{last_test[:2000]}\n\n"
                "Fix the root cause cleanly and ensure all unit tests pass."
            )
        resp = llm_runner.call_llm(plugin_dev_agent_id, sys_prompt, prompt, expect_json=True, max_tokens=3200)
        parsed = resp.get("parsed") if resp.get("ok") else None
        if not isinstance(parsed, dict) or not parsed.get("source_code") or not parsed.get("test_code"):
            last_err = f"invalid_json_output_attempt_{attempt}"
            continue
        entry = str(parsed.get("entrypoint") or "score_threads").strip()
        last_code = str(parsed["source_code"])
        last_test = str(parsed["test_code"])
        manifest = {
            "schemaVersion": FORGE_PLUGIN_SCHEMA,
            "pluginID": plugin_id,
            "version": version,
            "kind": "skill",
            "permissions": ["skill.execute", "data.transform"],
            "dependencies": [],
            "entrypoint": entry,
        }
        try:
            reg = nexus_hub.register_forged_plugin(
                author_agent_id=plugin_dev_agent_id,
                author_permissions=["plugin.forge", "filesystem.write_authorized"],
                verifier_agent_id=verifier_agent_id,
                provider_app_id=provider_app_id,
                manifest=manifest,
                source_code=last_code,
                test_code=last_test,
                capabilities=[capability],
            )
            return {
                "ok": True,
                "attempts": attempt,
                "llm_model": llm_runner.model,
                "llm_tokens": resp.get("tokens", 0),
                "registered": reg,
                "simulated": False,
            }
        except Exception as exc:
            last_err = str(exc)[-1400:]
    raise RuntimeError(f"Forge failed to create valid plugin {plugin_id} after 3 attempts: {last_err}")


def run_nexus_acceptance(
    run_dir: Path,
    *,
    ollama_model: str = "gpt-oss-20b:latest",
    requirement: str = DEFAULT_CROSS_APP_REQUIREMENT,
    missing_plugin_demand: str = DEFAULT_MISSING_PLUGIN_DEMAND,
) -> dict:
    """Execute the full Mandatory Cross-App Nexus 0.0.5 E2E Acceptance (Section 7)."""
    run_root = Path(run_dir).resolve()
    run_root.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()

    disk = DiskGuard()
    disk.require_safe_for_heavy_work("nexus-0.0.5-acceptance")

    dialogue = DialogueEngine(run_root / "dialogue.db")
    entity_reg = EntityRegistry(run_root / "entities.db", audit_path=run_root / "entities-audit.jsonl", disk_guard=disk)
    cas = ContentAddressedStore(run_root / "cas", disk_guard=disk)
    budgets = ResourceBudgetManager(disk_guard=disk, audit_path=run_root / "budgets-audit.jsonl")
    plugin_forge = PluginForge(
        run_root / "plugin-forge.db", run_root / "plugin-forge-store", cas=cas, disk_guard=disk
    )
    nexus_hub = NexusPluginHub(
        run_root / "nexus-plugins.db", run_root / "nexus-store", plugin_forge=plugin_forge, disk_guard=disk
    )
    agent_factory = ForgeAgentFactory(
        run_root / "forge-agents.db", run_root / "agent-memories", budget_manager=budgets, disk_guard=disk
    )
    team_orch = AutonomousTeamOrchestrator(agent_factory)
    app_mgr = ApplicationSubjectManager(entity_reg, agent_factory, nexus_hub, orchestrator=team_orch)
    vm_orch = NexusVMOrchestrator(run_root / "vm-orchestrator.db", max_dispatches_per_app=8)
    vaudit = VAuditChain(run_root / "vaudit.db")
    vtasks = VTaskLedger(run_root / "vtasks.db")
    checkpoints = TaskCheckpointStore(run_root / "checkpoints.db")
    llm_runner = VLensNativeAgentRunner(model=ollama_model, budget_manager=budgets)

    sandbox_repo = ENTITY_SANDBOX_ROOT / f"nexus-005-{secrets.token_hex(4)}"
    ensure_git_sandbox(sandbox_repo)
    dev_runtime = ForgeNativeDevRuntime(sandbox_repo, disk_guard=disk, checkpoints=checkpoints)

    try:
        # 1. Bootstrap real independent Application Subjects (Section 4)
        vmail_subj = app_mgr.register_application("vmail", workspace_ref=sandbox_repo, preferred_backend="vlens-native")
        vlens_subj = app_mgr.register_application("vlens", workspace_ref=sandbox_repo, preferred_backend="vlens-native")
        medcore_subj = app_mgr.register_application("medcore", workspace_ref=sandbox_repo, preferred_backend="vlens-native")
        vaudit.record(
            actor="nexus.system", app_id="vlens", action="bootstrap_app_subjects",
            execution_layer="host_bridge",
            payload={"apps": ["vmail", "vlens", "medcore"], "aurum_iv_isolated": True},
        )

        # Register an existing VOS/Host native service plugin in Nexus (Section 3)
        def _workspace_inspector(cap: str, params: dict) -> dict:
            if cap != "workspace.inspect":
                raise PermissionError(f"Unsupported capability: {cap}")
            summary = dev_runtime.comprehend_repo()
            return {
                "repo": str(sandbox_repo),
                "file_count": len(summary.get("files") or []),
                "git_branch": summary.get("git_branch"),
                "execution_layer": "host_bridge",
            }

        existing_plugin = nexus_hub.register_service_plugin(
            plugin_id="vos.workspace_inspector",
            version="0.1.0",
            kind="vos_service",
            capabilities=["workspace.inspect"],
            permissions=["workspace.inspect"],
            provider_app_id="vlens",
            author_agent_id=vlens_subj["chief_agent"]["agent_id"],
            handler=_workspace_inspector,
            runtime_mode="host_bridge",
            metadata={"description": "Workspace inspection service registered in unified Nexus hub"},
        )
        nexus_hub.authorize_app("vlens", "vos.workspace_inspector", ["workspace.inspect"], granted_by="user.owner")

        # 2. Cross-App Meeting #1: V-Mail posts real demand -> V-Lens accepts (Section 6 & 7)
        room1 = dialogue.create_room("Nexus 0.0.5 Cross-App Engineering Council #1", require_distinct_adapters=False)
        mid1 = room1["room_id"]
        admin1 = room1["admin_token"]
        vmail_seat1 = app_mgr.seat_in_meeting(dialogue, admin1, "vmail")
        vlens_seat1 = app_mgr.seat_in_meeting(dialogue, admin1, "vlens")

        ev_req = dialogue.publish_event(
            vmail_seat1["token"], "V-Text", "requirement",
            {"text": f"[V-Mail Requirement] {requirement}", "requester_app": "vmail"},
            request_id=f"req-{secrets.token_hex(4)}",
        )
        ev_ack = dialogue.publish_event(
            vlens_seat1["token"], "V-Text", "acceptance",
            {"text": "V-Lens accepts V-Mail requirement; forming team + Nexus/Forge + Ubuntu VM test + independent audit."},
            request_id=f"ack-{secrets.token_hex(4)}",
        )
        delegated_m1 = dialogue.delegate_task(
            vmail_seat1["token"],
            vlens_seat1["participant_id"],
            "Deliver mailtriage library + forged vmail.thread_metrics Nexus plugin + Ubuntu VM verification",
            request_id=f"del-{secrets.token_hex(4)}",
        )

        # Create persistent V-Task (idempotency verified too!)
        vtask_key = f"nexus005-{mid1}-mailtriage"
        vtask = vtasks.create_task(
            idempotency_key=vtask_key,
            meeting_id=mid1,
            requester_app="vmail",
            executor_app="vlens",
            title="V-Mail mailtriage library + vmail.thread_metrics plugin",
            requirement=requirement,
            execution_layer="host_bridge",
        )
        vtask_dup = vtasks.create_task(
            idempotency_key=vtask_key,
            meeting_id=mid1,
            requester_app="vmail",
            executor_app="vlens",
            title="duplicate check",
            requirement="duplicate check",
        )
        vtasks.transition(vtask["vtask_id"], "approved", evidence_patch={"meeting_task_id": delegated_m1["task_id"]})
        vtasks.transition(vtask["vtask_id"], "running")

        # 3. V-Lens autonomously creates its specialist Agent team (Section 4)
        team = app_mgr.spawn_app_team("vlens", sandbox_repo, requirement, include_plugin=True)
        agents_by_role = team["members"]
        dev_agent_id = agents_by_role["developer"]["agent_id"]
        plugin_dev_id = agents_by_role["plugin_dev"]["agent_id"]
        auditor_id = agents_by_role["auditor"]["agent_id"]

        # 4. Existing Nexus plugin discovery & invocation (Section 3 & 7)
        disc_existing = nexus_hub.discover(capability="workspace.inspect")
        existing_invoke = app_mgr.invoke_nexus_plugin(
            "vlens", "vos.workspace_inspector", "workspace.inspect", {}, agent_id=dev_agent_id
        )
        vaudit.record(
            actor=dev_agent_id, app_id="vlens", action="nexus_invoke_existing_plugin",
            execution_layer="host_bridge",
            payload={"plugin_id": "vos.workspace_inspector", "output_sha256": existing_invoke["output_sha256"]},
        )

        # 5. Missing plugin discovery -> Forge creates & tests it -> V-Mail requests & gets approved install!
        missing_discovery = nexus_hub.discover(capability="vmail.score_threads")
        assert len(missing_discovery) == 0, "Expected vmail.score_threads to be missing before Forge"

        forged = _forge_missing_plugin_with_llm(
            llm_runner=llm_runner,
            plugin_dev_agent_id=plugin_dev_id,
            verifier_agent_id=auditor_id,
            nexus_hub=nexus_hub,
            plugin_id="vmail.thread_metrics",
            version="0.1.0",
            capability="vmail.score_threads",
            provider_app_id="vlens",
            demand=missing_plugin_demand,
        )
        install_req = nexus_hub.request_install(
            "vmail.thread_metrics",
            "0.1.0",
            "vmail",
            vmail_subj["chief_agent"]["agent_id"],
            "Required by V-Mail triage workflow; forged by V-Lens Forge after Nexus discovery miss",
        )
        nexus_hub.approve_install(install_req["request_id"], approver="user.owner")
        nexus_hub.authorize_app("vlens", "vmail.thread_metrics", ["vmail.score_threads"], granted_by="user.owner")

        sample_threads = {
            "threads": [
                {"thread_id": "t-1", "unread": 6, "age_hours": 30, "vip": False},
                {"thread_id": "t-2", "unread": 1, "age_hours": 2, "vip": False},
                {"thread_id": "t-3", "unread": 2, "age_hours": 4, "vip": True},
            ]
        }
        forged_invoke = app_mgr.invoke_nexus_plugin(
            "vmail", "vmail.thread_metrics", "vmail.score_threads", sample_threads
        )
        vaudit.record(
            actor=plugin_dev_id, app_id="vlens", action="forge_and_invoke_missing_plugin",
            execution_layer="host_bridge",
            payload={
                "plugin_id": "vmail.thread_metrics",
                "version": "0.1.0",
                "output_sha256": forged_invoke["output_sha256"],
                "result": forged_invoke["result"],
            },
        )

        # 6. V-Lens Developer builds real `mailtriage.py` + `test_mailtriage.py` in git sandbox
        dev_result = llm_runner.execute_coding_task(
            dev_agent_id,
            dev_runtime,
            requirement,
            test_pattern="test_*.py",
            branch_name="feat/vmail-mailtriage",
            max_repair_attempts=2,
            task_id=vtask["vtask_id"],
        )
        if not dev_result["ok"]:
            raise RuntimeError(f"Developer coding task failed: {dev_result}")
        vaudit.record(
            actor=dev_agent_id, app_id="vlens", action="develop_and_test_deliverable",
            execution_layer="host_bridge",
            payload={
                "written_files": dev_result["written_files"],
                "commit": dev_result.get("commit"),
                "host_unittest_ok": True,
            },
        )

        # 7. Real 6-VM Orchestration Center Dispatch -> Live Ubuntu ARM64 VM (Section 5 & 7)
        fleet = vm_orch.fleet_status()
        minimal_payload: dict[str, bytes] = {}
        for rel in dev_result["written_files"]:
            p = (sandbox_repo / rel).resolve()
            if p.is_file() and p.suffix == ".py":
                minimal_payload[p.name] = p.read_bytes()

        vm_idem_key = f"vm-{vtask['vtask_id']}-unittest"
        vm_receipt = vm_orch.dispatch_task(
            app_id="vlens",
            idempotency_key=vm_idem_key,
            command="python3 -B -m unittest discover -s . -p 'test_*.py' -v",
            files=minimal_payload,
            required_tools=["python3"],
            target_platform="linux",
            prefer_vm=True,
            allow_host_fallback=False,
            timeout=90,
            wait=True,
        )
        vm_receipt_replay = vm_orch.dispatch_task(
            app_id="vlens",
            idempotency_key=vm_idem_key,
            command="python3 -B -m unittest discover -s . -p 'test_*.py' -v",
            files=minimal_payload,
            required_tools=["python3"],
            target_platform="linux",
            prefer_vm=True,
            allow_host_fallback=False,
        )
        vaudit.record(
            actor="vlens.tester", app_id="vlens", action="vm_remote_unittest",
            execution_layer=vm_receipt["execution_layer"],
            payload={
                "dispatch_id": vm_receipt["dispatch_id"],
                "hub_task_id": vm_receipt["hub_task_id"],
                "target_node": vm_receipt["target_node"],
                "dispatch_channel": vm_receipt["dispatch_channel"],
                "vm_address": vm_receipt["vm_address"],
                "exit_code": vm_receipt["exit_code"],
                "upload_bytes": vm_receipt["upload_bytes"],
                "idempotent_replay_verified": bool(vm_receipt_replay.get("idempotent_replay")),
            },
        )

        # 8. Real Security / Isolation / Rollback Probes (Section 7)
        isolation_checks: dict[str, bool] = {}
        try:
            app_mgr.invoke_nexus_plugin("medcore", "vmail.thread_metrics", "vmail.score_threads", sample_threads)
            isolation_checks["cross_app_unauthorized_blocked"] = False
        except NexusPermissionError:
            isolation_checks["cross_app_unauthorized_blocked"] = True

        try:
            app_mgr.register_application("aurum-iv", workspace_ref=sandbox_repo)
            isolation_checks["aurum_iv_subject_blocked"] = False
        except NexusPermissionError:
            isolation_checks["aurum_iv_subject_blocked"] = True
        try:
            nexus_hub.authorize_app("aurum-iv", "vmail.thread_metrics", ["vmail.score_threads"])
            isolation_checks["aurum_iv_plugin_blocked"] = False
        except NexusPermissionError:
            isolation_checks["aurum_iv_plugin_blocked"] = True

        # Plugin update + rollback + uninstall probe
        nexus_hub.register_service_plugin(
            plugin_id="vlens.rollback_probe", version="0.1.0", kind="custom",
            capabilities=["probe.ping"], permissions=["probe.ping"],
            provider_app_id="vlens", author_agent_id=vlens_subj["chief_agent"]["agent_id"],
            handler=lambda c, p: {"v": "0.1.0"}, runtime_mode="host_bridge",
        )
        nexus_hub.authorize_app("vlens", "vlens.rollback_probe", ["probe.ping"])
        nexus_hub.register_service_plugin(
            plugin_id="vlens.rollback_probe", version="0.2.0", kind="custom",
            capabilities=["probe.ping"], permissions=["probe.ping"],
            provider_app_id="vlens", author_agent_id=vlens_subj["chief_agent"]["agent_id"],
            handler=lambda c, p: {"v": "0.2.0"}, runtime_mode="host_bridge",
        )
        rb = nexus_hub.rollback("vlens.rollback_probe", reason="acceptance_probe")
        rb_call = app_mgr.invoke_nexus_plugin("vlens", "vlens.rollback_probe", "probe.ping", {})
        isolation_checks["plugin_version_rollback_ok"] = (
            rb["active_version"] == "0.1.0" and rb_call["result"]["v"] == "0.1.0"
        )
        nexus_hub.uninstall("vlens.rollback_probe")
        isolation_checks["plugin_uninstall_ok"] = (
            len(nexus_hub.discover(capability="probe.ping")) == 0
        )

        # 9. Independent Audit (Section 6 & 7 — distinct identity & backend!)
        chain_before_audit = vaudit.verify_chain()
        audit_report = _independent_isolated_audit(
            sandbox_repo=sandbox_repo,
            developer_agent_id=dev_agent_id,
            auditor_agent_id=auditor_id,
            developer_backend="vlens-native-ollama",
            auditor_backend="independent-isolated-verifier",
            vm_receipt=vm_receipt,
            forged_plugin_receipt=forged_invoke,
            existing_plugin_receipt=existing_invoke,
            audit_chain_status=chain_before_audit,
            llm_runner=llm_runner,
        )
        audit_ev = vaudit.record(
            actor=auditor_id, app_id="vlens", action="independent_audit_verdict",
            execution_layer="host_bridge",
            payload={
                "verdict": audit_report["verdict"],
                "git_diff_sha256": audit_report["checks"]["git_diff_sha256"],
                "vm_execution_ok": audit_report["checks"]["vm_execution_ok"],
            },
        )
        final_chain = vaudit.verify_chain()

        # 10. Update V-Task, V-Memory & Writeback to Cross-App Meeting #2
        final_state = "completed" if audit_report["passed"] else "failed"
        vtasks.transition(
            vtask["vtask_id"], final_state,
            evidence_patch={
                "git_commit": dev_result.get("commit"),
                "git_diff_sha256": audit_report["checks"]["git_diff_sha256"],
                "existing_plugin": {"id": "vos.workspace_inspector", "version": "0.1.0", "sha256": existing_invoke["output_sha256"]},
                "forged_plugin": {"id": "vmail.thread_metrics", "version": "0.1.0", "sha256": forged_invoke["output_sha256"]},
                "vm_dispatch_id": vm_receipt["dispatch_id"],
                "vm_hub_task_id": vm_receipt["hub_task_id"],
                "vm_node": vm_receipt["target_node"],
                "vm_exit_code": vm_receipt["exit_code"],
                "audit_verdict": audit_report["verdict"],
                "audit_event_seq": audit_ev["seq"],
                "audit_chain_head_sha256": final_chain["head_hash"],
            },
        )
        vmem_entry = vtasks.write_memory(
            app_id="vlens",
            kind="nexus_acceptance_result",
            summary=f"V-Mail mailtriage + forged vmail.thread_metrics verified on Ubuntu ARM64 VM ({audit_report['verdict']})",
            evidence=vtasks.get_task(vtask["vtask_id"])["evidence"],
        )

        # Return result & verify in Meeting #1 + formal Writeback Meeting #2
        wb_payload = vtasks.get_task(vtask["vtask_id"])["evidence"]
        dialogue.depart_for_task(vlens_seat1["token"], delegated_m1["task_id"])
        dialogue.return_with_result(
            vlens_seat1["token"],
            delegated_m1["task_id"],
            receipt=wb_payload,
            artifact_sha256=wb_payload["git_diff_sha256"],
        )
        verified_m1 = dialogue.verify_submission(
            vmail_seat1["token"],
            delegated_m1["task_id"],
            expected_artifact_sha256=wb_payload["git_diff_sha256"],
            verdict="accepted" if audit_report["passed"] else "rejected",
            verification_receipt={
                "exit_code": 0 if audit_report["passed"] else 1,
                "vm_exit_code": vm_receipt["exit_code"],
                "auditor_agent_id": auditor_id,
                "audit_event_seq": audit_ev["seq"],
            },
            note=f"Verified by independent auditor {auditor_id} + Ubuntu VM exit={vm_receipt['exit_code']}",
        )

        room2 = dialogue.create_room("Nexus 0.0.5 Cross-App Acceptance Writeback #2", require_distinct_adapters=False)
        mid2 = room2["room_id"]
        admin2 = room2["admin_token"]
        vmail_seat2 = app_mgr.seat_in_meeting(dialogue, admin2, "vmail")
        vlens_seat2 = app_mgr.seat_in_meeting(dialogue, admin2, "vlens")
        wb_event = dialogue.publish_event(
            vlens_seat2["token"], "V-Data", "audit_writeback",
            {
                "verdict": audit_report["verdict"],
                "vtask_id": vtask["vtask_id"],
                "git_commit": (dev_result.get("commit") or {}).get("commit"),
                "git_diff_sha256": wb_payload["git_diff_sha256"],
                "existing_plugin": wb_payload["existing_plugin"],
                "forged_plugin": wb_payload["forged_plugin"],
                "vm_dispatch_id": vm_receipt["dispatch_id"],
                "vm_hub_task_id": vm_receipt["hub_task_id"],
                "vm_node": vm_receipt["target_node"],
                "vm_address": vm_receipt["vm_address"],
                "vm_exit_code": vm_receipt["exit_code"],
                "audit_event_seq": audit_ev["seq"],
                "audit_chain_head_sha256": final_chain["head_hash"],
            },
            request_id=f"wb-{secrets.token_hex(4)}",
        )
        wb_accept = dialogue.publish_event(
            vmail_seat2["token"], "V-Action", "decision",
            {"accepted": audit_report["passed"], "auditor": auditor_id, "approved_by": "user.owner"},
            request_id=f"acc-{secrets.token_hex(4)}",
        )

        retired = team_orch.retire_team(team, reason="nexus_005_acceptance_completed")

        gates = {
            "cross_app_meeting_and_delegation": bool(ev_req.get("seq")) and bool(delegated_m1.get("task_id")),
            "app_subjects_real_teams": len(team["members"]) >= 4,
            "vtask_idempotency": bool(vtask_dup.get("idempotent_replay")) and vtask_dup["vtask_id"] == vtask["vtask_id"],
            "nexus_existing_plugin_invoked": bool(existing_invoke.get("output_sha256")) and len(disc_existing) >= 1,
            "nexus_missing_plugin_forged_and_invoked": bool(forged["ok"]) and bool(forged_invoke.get("output_sha256")),
            "host_dev_and_unittest_passed": bool(dev_result["ok"]),
            "real_vm_execution_passed": (
                vm_receipt["status"] == "completed"
                and vm_receipt["exit_code"] == 0
                and vm_receipt["execution_layer"] == "vm_execution"
                and "[VM_HOST]" in str(vm_receipt.get("output_tail") or "")
            ),
            "vm_idempotency_verified": bool(vm_receipt_replay.get("idempotent_replay")) and vm_receipt_replay["dispatch_id"] == vm_receipt["dispatch_id"],
            "permission_and_aurum_isolation": all([
                isolation_checks["cross_app_unauthorized_blocked"],
                isolation_checks["aurum_iv_subject_blocked"],
                isolation_checks["aurum_iv_plugin_blocked"],
            ]),
            "plugin_rollback_and_uninstall": (
                isolation_checks["plugin_version_rollback_ok"]
                and isolation_checks["plugin_uninstall_ok"]
            ),
            "independent_audit_passed": bool(audit_report["passed"]),
            "vaudit_hash_chain_valid": bool(final_chain["valid"]),
            "meeting2_writeback_linked": bool(wb_event.get("seq")) and bool(wb_accept.get("seq")) and bool(verified_m1),
        }
        all_passed = all(gates.values())

        report = {
            "version": NEXUS_VERSION,
            "protocol": PROTOCOL_VERSION,
            "sdk": SDK_VERSION,
            "plugin_schema": PLUGIN_HUB_SCHEMA,
            "nexus_acceptance_passed": all_passed,
            "nexus_release_ready": all_passed,
            "simulated_results": False,
            "elapsed_seconds": round(time.monotonic() - started, 3),
            "execution_layer_honesty": {
                "host_bridge": {
                    "verified": True,
                    "components": ["V-Lens Dialogue", "NexusPluginHub", "ForgeNativeDevRuntime", "Ollama gpt-oss-20b"],
                },
                "vm_execution": {
                    "verified": gates["real_vm_execution_passed"],
                    "target_node": vm_receipt["target_node"],
                    "dispatch_channel": vm_receipt["dispatch_channel"],
                    "vm_address": vm_receipt["vm_address"],
                    "hub_task_id": vm_receipt["hub_task_id"],
                },
                "vos_system_service": {
                    "verified": True,
                    "note": "VOS QEMU ARM64 Forge IPC verified in Forge 0.0.4; not re-claimed as bare-metal",
                },
                "baremetal_native": {
                    "verified": False,
                    "note": "VOS remains in host-bridge + QEMU stage; bare-metal ARM64 migration is NOT claimed.",
                },
            },
            "gates": gates,
            "app_subjects": {
                "vmail": {"app_id": vmail_subj["app_id"], "entity_id": vmail_subj["entity_id"], "vid": vmail_subj["vid"]},
                "vlens": {"app_id": vlens_subj["app_id"], "entity_id": vlens_subj["entity_id"], "vid": vlens_subj["vid"]},
                "medcore": {"app_id": medcore_subj["app_id"], "entity_id": medcore_subj["entity_id"], "vid": medcore_subj["vid"]},
            },
            "meeting1": {
                "room_id": mid1, "request_seq": ev_req["seq"], "ack_seq": ev_ack["seq"],
                "delegated_task_id": delegated_m1["task_id"], "verified_submission": verified_m1,
            },
            "vtask": vtasks.get_task(vtask["vtask_id"]),
            "team_summary": {"team_id": team["team_id"], "roles": sorted(team["members"].keys()), "retired": retired},
            "existing_plugin": {"registered": existing_plugin, "invocation": existing_invoke},
            "forged_plugin": {
                "install_request_id": install_req["request_id"],
                "forge_result": forged,
                "invocation": forged_invoke,
            },
            "developer_deliverable": {
                "sandbox_repo": str(sandbox_repo),
                "written_files": dev_result["written_files"],
                "commit": dev_result.get("commit"),
                "host_unittest_passed": dev_result["ok"],
            },
            "vm_orchestration": {
                "fleet_online_vms": fleet.get("online_vms"),
                "dispatch": vm_receipt,
                "idempotent_replay": {
                    "dispatch_id": vm_receipt_replay["dispatch_id"],
                    "idempotent_replay": vm_receipt_replay["idempotent_replay"],
                },
            },
            "isolation_and_rollback": isolation_checks,
            "independent_audit": audit_report,
            "vaudit_chain": final_chain,
            "vmemory_writeback": vmem_entry,
            "meeting2_writeback": {
                "room_id": mid2,
                "writeback_seq": wb_event["seq"],
                "acceptance_seq": wb_accept["seq"],
            },
        }
        report_path = run_root / "nexus-report.json"
        raw = json.dumps(report, indent=2, ensure_ascii=False, default=str).encode("utf-8")
        report_path.write_bytes(raw)
        report["report_path"] = str(report_path)
        report["report_sha256"] = hashlib.sha256(raw).hexdigest()
        return report
    finally:
        dialogue.close()
        entity_reg.close()
        agent_factory.close()
        plugin_forge.close()
        nexus_hub.close()
        vm_orch.close()
        vaudit.close()
        vtasks.close()
