"""Forge 0.0.4 Meeting & Development Deep Fusion (Section 6 & Section 10 E2E).

Directly connects V-Lens Dialogue meetings to autonomous Forge engineering teams:
1. Meeting #1: User submits a real software development requirement (text or live mic ASR).
2. Application Chief Agent analyzes requirements, discusses architecture, records a formal
   Meeting Resolution (`decision`), converts it into persistent SQLite + checkpointed tasks,
   and autonomously spawns specialist Agents (architect, developer, tester, auditor, plugin_dev).
3. Post-Meeting Continuation: Even after Meeting #1 adjourns, authorized persistent tasks
   continue executing across real independent backends (V-Lens Native Ollama + Codex/DeepSeek/Kimi):
   - Architect writes architecture & interface specification (`ARCHITECTURE.md`).
   - Developer implements runnable software + unit tests on a git branch, runs tests,
     and exercises real error-analysis & auto-repair if any error occurs.
   - Plugin Developer autonomously authors, static-scans, sandbox-tests, enables, and executes
     a real Forge Plugin (`vlens.forge.plugin/0.0.4`).
   - Tester writes/runs independent edge-case tests & regression checks.
   - Auditor (distinct backend & identity from Developer!) independently reviews diff,
     re-runs tests in an isolated copy, checks security, and issues VERDICT.
   - Controlled Self-Iteration logs any failure or hardening optimization and verifies it.
4. Meeting #2 (Follow-Up): Chief & Auditor join a follow-up meeting and report verified
   deliverables, source SHA-256s, plugin receipts, delegation chain, and resource governance.
5. Idle team members are archived (freeing slots while keeping memory & artifacts).

ZERO simulated development results. Release flag stays False unless every gate passes.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

from Dialogue.channels import FiveChannelBus
from Dialogue.meeting_engine import DialogueEngine
from Dialogue.resources import DiskGuard, RotatingAuditLog
from Entity.registry import EntityRegistry
from Entity.remote_collab import ENTITY_SANDBOX_ROOT, ensure_git_sandbox
from . import FORGE_VERSION, PLUGIN_SCHEMA, PROTOCOL_VERSION, SDK_VERSION
from .agent_factory import ForgeAgentFactory
from .native_dev import ForgeNativeDevRuntime, TaskCheckpointStore
from .plugin_forge import PluginForge
from .self_iteration import ControlledSelfIterationEngine
from .storage import (
    ContentAddressedStore,
    IncrementalCodeIndex,
    ResourceBudgetManager,
    SharedDependencyRegistry,
)
from .team_orchestrator import AutonomousTeamOrchestrator, DelegationDAG
from .vlens_agent_runner import ExternalCollabAgentRunner, VLensNativeAgentRunner

DEFAULT_SOFTWARE_DEMAND = (
    "Build a real, standalone Python CLI + library package called `taskpulse` in this git repo:\n"
    "1) `taskpulse.py`: a lightweight deterministic task & DAG dependency scheduler supporting:\n"
    "   - `TaskGraph`: add_task(task_id, deps=(), weight=1), topological_order() raising ValueError on cycles or missing deps,\n"
    "     critical_path() returning (total_weight, [task_ids]), and ready_tasks(completed: set[str]) -> list[str].\n"
    "   - `cli(argv=None) -> int`: supports `--plan <json_string>` printing JSON `{\"order\": [...], \"critical_path\": [...], \"total_weight\": N}`.\n"
    "2) `test_taskpulse.py`: comprehensive unittest suite covering DAG ordering, cycle rejection, missing dependency rejection,\n"
    "   critical path calculation, ready_tasks progression, and CLI JSON output.\n"
    "Standard library only. No network. No external installs."
)

DEFAULT_PLUGIN_DEMAND = (
    "Author a real V-Lens Forge Plugin (`taskpulse.metrics`, version `0.1.0`, kind `skill`) "
    "with entrypoint `analyze_plan(payload)` that computes DAG metrics (node_count, edge_count, "
    "max_fan_in, max_fan_out, isolated_nodes) from `payload['tasks']` (list of `{id, deps}`), "
    "plus a unittest suite verifying valid graphs, empty graphs, and invalid input handling. "
    "Standard library only, no forbidden imports (no os.system/subprocess/socket/eval/exec)."
)


class PersistentResolutionStore:
    """Persists meeting resolutions -> engineering tasks across meeting adjournment & restarts."""

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(self.db_path), timeout=10, isolation_level=None, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute(
            """CREATE TABLE IF NOT EXISTS meeting_resolutions(
                resolution_id TEXT PRIMARY KEY,
                meeting_id TEXT NOT NULL,
                proposal_seq INTEGER NOT NULL,
                requirement TEXT NOT NULL,
                chief_agent_id TEXT NOT NULL,
                workspace_path TEXT NOT NULL,
                state TEXT NOT NULL DEFAULT 'authorized',
                continue_after_meeting INTEGER NOT NULL DEFAULT 1,
                report_meeting_id TEXT,
                summary_json TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )"""
        )

    def close(self):
        self.db.close()

    def create(self, resolution_id: str, meeting_id: str, proposal_seq: int,
               requirement: str, chief_agent_id: str, workspace_path: Path) -> dict:
        now = time.time()
        self.db.execute(
            "INSERT INTO meeting_resolutions("
            "resolution_id,meeting_id,proposal_seq,requirement,chief_agent_id,workspace_path,"
            "state,continue_after_meeting,created_at,updated_at) VALUES(?,?,?,?,?,?,'authorized',1,?,?)",
            (resolution_id, meeting_id, proposal_seq, requirement, chief_agent_id, str(workspace_path), now, now),
        )
        return self.get(resolution_id)

    def update(self, resolution_id: str, state: str, *, report_meeting_id: str | None = None,
               summary: dict | None = None):
        self.db.execute(
            "UPDATE meeting_resolutions SET state=?, report_meeting_id=COALESCE(?, report_meeting_id), "
            "summary_json=COALESCE(?, summary_json), updated_at=? WHERE resolution_id=?",
            (
                state,
                report_meeting_id,
                json.dumps(summary, ensure_ascii=False) if summary is not None else None,
                time.time(),
                resolution_id,
            ),
        )

    def get(self, resolution_id: str) -> dict:
        row = self.db.execute(
            "SELECT * FROM meeting_resolutions WHERE resolution_id=?", (resolution_id,)
        ).fetchone()
        if row is None:
            raise KeyError(resolution_id)
        d = dict(row)
        d["summary"] = json.loads(d.pop("summary_json")) if d["summary_json"] else None
        return d


class ForgeMeetingHost:
    """End-to-End V-Lens Forge 0.0.4 Meeting + Autonomous Engineering Orchestrator."""

    def __init__(
        self,
        run_dir: Path,
        *,
        remote: bool = True,
        enable_tts: bool = False,
        enable_mic: bool = False,
        mic_seconds: float = 5.0,
        mic_locale: str = "zh-CN",
        vos_ipc_verified: bool = False,
        disk_guard: DiskGuard | None = None,
    ):
        self.run_dir = Path(run_dir).resolve()
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.disk = disk_guard or DiskGuard(check_path="/System/Volumes/Data")
        if self.disk.free_bytes() < 2 * 1024 ** 3:
            raise RuntimeError("Refusing Forge run: free disk below 2 GiB emergency floor")

        self.remote = bool(remote)
        self.enable_mic = bool(enable_mic)
        self.mic_seconds = float(mic_seconds)
        self.mic_locale = str(mic_locale)
        self.vos_ipc_verified = bool(vos_ipc_verified)

        # Storage & Resource Governance
        self.cas = ContentAddressedStore(self.run_dir / "cas", disk_guard=self.disk)
        self.code_index = IncrementalCodeIndex(self.run_dir / "code-index.sqlite3")
        self.shared_deps = SharedDependencyRegistry()
        self.budgets = ResourceBudgetManager(
            disk_guard=self.disk,
            max_concurrent_agents=4,
            max_delegation_depth=3,
            audit_path=self.run_dir / "budget-audit.jsonl",
        )
        self.checkpoints = TaskCheckpointStore(self.run_dir / "checkpoints")

        # Entity + Dialogue + Forge Subsystems
        self.registry = EntityRegistry(
            self.run_dir / "entities.sqlite3",
            audit_path=self.run_dir / "entity-audit.jsonl",
            disk_guard=self.disk,
        )
        self.dialogue = DialogueEngine(self.run_dir / "meeting.sqlite3")
        self.voice = FiveChannelBus(enable_local_tts=bool(enable_tts)).voice
        self.factory = ForgeAgentFactory(
            self.run_dir / "forge-agents.sqlite3",
            self.run_dir / "agent-memories",
            budget_manager=self.budgets,
            disk_guard=self.disk,
            audit_path=self.run_dir / "forge-agents-audit.jsonl",
        )
        self.orchestrator = AutonomousTeamOrchestrator(self.factory)
        self.plugin_forge = PluginForge(
            self.run_dir / "forge-plugins.sqlite3",
            self.run_dir / "forged-plugins",
            cas=self.cas,
            disk_guard=self.disk,
            audit_path=self.run_dir / "forge-plugins-audit.jsonl",
        )
        self.self_iter = ControlledSelfIterationEngine(
            self.run_dir / "forge-iteration.sqlite3",
            audit_path=self.run_dir / "forge-iteration-audit.jsonl",
        )
        self.resolutions = PersistentResolutionStore(self.run_dir / "resolutions.sqlite3")
        self.audit = RotatingAuditLog(self.run_dir / "forge-meeting-audit.jsonl")

        # Independent V-Lens Native runner + Optional External Collab runner
        backends = self.factory.discover_backends()
        ollama_models = backends["vlens_native"]["models"]
        self.vlens_runner = VLensNativeAgentRunner(
            model=ollama_models[0] if ollama_models else "gpt-oss-20b:latest",
            budget_manager=self.budgets,
        )
        self.external_runner = (
            ExternalCollabAgentRunner(disk_guard=self.disk, budget_manager=self.budgets)
            if self.remote else None
        )

        self.state: dict = {
            "version": FORGE_VERSION,
            "protocol": PROTOCOL_VERSION,
            "sdk": SDK_VERSION,
            "started_at": time.time(),
            "remote_enabled": self.remote,
            "phases": [],
            "forge_release_complete": False,
        }

    def close(self):
        self.resolutions.close()
        self.self_iter.close()
        self.plugin_forge.close()
        self.factory.close()
        self.code_index.close()
        self.dialogue.close()
        self.registry.close()

    def _phase(self, name: str, detail: dict):
        rec = {"phase": name, "at": time.time(), "detail": detail}
        self.state["phases"].append(rec)
        self.audit.append(rec)
        return rec

    def _choose_team_backends(self) -> dict[str, str]:
        """Select genuinely independent backends for chief & team roles."""
        discovered = self.factory.discover_backends()
        local_ok = discovered["vlens_native"]["local_llm_available"]
        healthy = [
            r["adapter"] for r in discovered["remote_adapters"]
            if r.get("ready") and r.get("health") == "ok"
        ]
        if self.remote and healthy:
            # Prefer genuinely distinct real backends across roles:
            # chief: vlens-native (L1 local-first), architect: deepseek (or kimi/codex),
            # developer: codex (or deepseek/vlens-native), tester: vlens-native,
            # plugin_dev: vlens-native, auditor: kimi (distinct from developer!).
            dev_be = "codex" if "codex" in healthy else healthy[0]
            aud_cands = [a for a in ("kimi", "deepseek", "codex") if a in healthy and a != dev_be]
            aud_be = aud_cands[0] if aud_cands else ("vlens-native" if local_ok else healthy[0])
            arch_cands = [a for a in ("deepseek", "kimi", "codex") if a in healthy and a not in {dev_be, aud_be}]
            arch_be = arch_cands[0] if arch_cands else (aud_be if aud_be != dev_be else "vlens-native")
            return {
                "chief": "vlens-native" if local_ok else arch_be,
                "architect": arch_be,
                "developer": dev_be,
                "tester": "vlens-native" if local_ok else arch_be,
                "plugin_dev": "vlens-native" if local_ok else dev_be,
                "auditor": aud_be,
            }
        # Fully self-contained V-Lens Native mode (independent of third-party CLI clients).
        return {
            "chief": "vlens-native",
            "architect": "vlens-native",
            "developer": "vlens-native",
            "tester": "vlens-native",
            "plugin_dev": "vlens-native",
            "auditor": "vlens-native",
        }

    def run_acceptance(
        self,
        requirement: str = DEFAULT_SOFTWARE_DEMAND,
        plugin_requirement: str = DEFAULT_PLUGIN_DEMAND,
        backend_overrides: dict[str, str] | None = None,
    ) -> dict:
        """Execute full Forge 0.0.4 mandatory real end-to-end acceptance workflow."""
        # 1. Create clean git workspace under write-authorized sandbox root (local APFS, not iCloud).
        ws_dir = ensure_git_sandbox(
            ENTITY_SANDBOX_ROOT / f"forge-{self.run_dir.name}",
            disk_guard=self.disk,
        )
        dev_rt = ForgeNativeDevRuntime(
            ws_dir,
            code_index=self.code_index,
            cas=self.cas,
            checkpoints=self.checkpoints,
            disk_guard=self.disk,
        )
        dev_rt.git_init()

        # 2. Register V-Lens Forge Application Entity + Chief Agent.
        entity = self.registry.register_entity(
            "vlens-forge",
            "application",
            {"role": "autonomous_engineering_platform", "version": FORGE_VERSION},
            ws_dir,
            self.run_dir / "entity-memory",
            "vlens-economy-hybrid",
            plugin_allowlist=("skill", "mcp_server", "cli_adapter", "api_adapter", "app_plugin", "filesystem"),
        )
        selected_backends = self._choose_team_backends()
        if backend_overrides:
            selected_backends.update(backend_overrides)

        chief = self.factory.spawn_agent(
            entity["entity_id"],
            "vlens-chief",
            "chief",
            ws_dir,
            complexity="high",
            preferred_backend=selected_backends["chief"],
        )
        self._phase("bootstrap.chief", {
            "entity_id": entity["entity_id"],
            "chief_agent_id": chief["agent_id"],
            "chief_backend": chief["backend"],
            "chief_model": chief["model_config"]["model_id"],
            "workspace": str(ws_dir),
            "selected_backends": selected_backends,
        })

        # 3. Open Meeting #1 in DialogueEngine.
        meeting1 = self.dialogue.create_room(
            f"V-Lens Forge 0.0.4 Requirement & Team Kickoff ({self.run_dir.name})",
            host_name="human-host",
            require_distinct_adapters=True,
        )
        human_p = self.dialogue.register_participant(
            meeting1["admin_token"], "human", "human-host", "human-local", "human",
            f"human-{self.run_dir.name}",
            {"profile_id": "human-live", "voice": "Tingting", "rate": 195},
            ["task.assign", "task.review", "decision.record", "meeting.control"],
            f"mem:human:{self.run_dir.name}",
        )
        self.dialogue.authenticate(
            human_p["token"],
            self.dialogue.compute_handshake(human_p["secret"], human_p["challenge_nonce"]),
        )
        chief_p = self.dialogue.register_participant(
            meeting1["admin_token"], "agent", chief["name"], chief["backend"],
            chief["model_config"]["model_id"], chief["native_session"],
            chief["voice_profile"],
            ["task.assign", "task.execute", "task.review", "model.invoke", "memory.write_shared"],
            chief["memory_namespace"],
        )
        self.dialogue.authenticate(
            chief_p["token"],
            self.dialogue.compute_handshake(chief_p["secret"], chief_p["challenge_nonce"]),
        )

        # Optional live mic capture for host requirement.
        voice_asr_live_mic = False
        mic_transcript = None
        if self.enable_mic:
            cap = self.voice.capture_microphone("human-host", seconds=self.mic_seconds, locale=self.mic_locale)
            voice_asr_live_mic = bool(cap.get("voice_asr_live_mic"))
            if cap.get("ok") and cap.get("text"):
                mic_transcript = str(cap["text"]).strip()
                requirement = requirement + "\n\nHuman live mic note:\n" + mic_transcript

        # Human posts requirement directly in Meeting #1.
        prop_ev = self.dialogue.publish_event(
            human_p["token"], "V-Text", "proposal",
            {
                "text": requirement,
                "plugin_requirement": plugin_requirement,
                "topic": "software_requirement",
                "voice_asr_live_mic": voice_asr_live_mic,
                "mic_transcript": mic_transcript,
            },
            "forge-req-1",
        )

        # 4. Chief autonomously spawns specialist engineering team (architect, developer, tester, auditor, plugin_dev).
        team = self.orchestrator.spawn_engineering_team(
            entity["entity_id"],
            chief["agent_id"],
            ws_dir,
            requirement,
            include_plugin=True,
            backend_overrides={k: v for k, v in selected_backends.items() if k != "chief"},
            require_distinct_backends=False,
        )
        members = team["members"]

        # Seat core remote/distinct agents in Meeting #1 (Dialogue enforces distinct adapters per room).
        seated_in_meeting = {"chief": chief_p}
        used_room_adapters = {"human-local", chief["backend"]}
        for role_name, ag in members.items():
            if ag["backend"] in used_room_adapters:
                continue
            used_room_adapters.add(ag["backend"])
            mp = self.dialogue.register_participant(
                meeting1["admin_token"], "agent", ag["name"], ag["backend"],
                ag["model_config"]["model_id"], ag["native_session"],
                ag["voice_profile"],
                ["task.execute", "task.review", "model.invoke", "memory.write_shared"],
                ag["memory_namespace"],
            )
            self.dialogue.authenticate(
                mp["token"], self.dialogue.compute_handshake(mp["secret"], mp["challenge_nonce"])
            )
            seated_in_meeting[role_name] = mp

        # Chief records formal meeting resolution -> persistent engineering task (continues after meeting).
        res_ev = self.dialogue.publish_event(
            chief_p["token"], "V-Text", "decision",
            {
                "text": (
                    f"Resolution: Spawned autonomous team {team['team_id']} "
                    f"({sorted(members.keys())}). Authorized post-meeting execution in {ws_dir}."
                ),
                "team_id": team["team_id"],
                "members": {
                    r: {
                        "agent_id": a["agent_id"],
                        "backend": a["backend"],
                        "model": a["model_config"]["model_id"],
                        "comm_address": a["comm_address"],
                    }
                    for r, a in members.items()
                },
                "continue_after_meeting": True,
            },
            "forge-decision-1",
        )
        resolution = self.resolutions.create(
            f"res-{team['team_id']}",
            meeting1["room_id"],
            prop_ev["seq"],
            requirement,
            chief["agent_id"],
            ws_dir,
        )
        self._phase("meeting1.kickoff_and_resolution", {
            "meeting_id": meeting1["room_id"],
            "proposal_seq": prop_ev["seq"],
            "decision_seq": res_ev["seq"],
            "resolution_id": resolution["resolution_id"],
            "team_id": team["team_id"],
            "seated_roles": sorted(seated_in_meeting.keys()),
            "team_members": {
                r: {
                    "agent_id": a["agent_id"], "runtime_instance_id": a["runtime_instance_id"],
                    "backend": a["backend"], "model": a["model_config"]["model_id"],
                    "comm_address": a["comm_address"], "memory_namespace": a["memory_namespace"],
                }
                for r, a in members.items()
            },
        })

        # Meeting #1 adjourns — authorized persistent tasks continue autonomously!
        self.resolutions.update(resolution["resolution_id"], "executing_post_meeting")
        self._phase("meeting1.adjourned_post_meeting_continuation", {
            "resolution_id": resolution["resolution_id"],
            "state": "executing_post_meeting",
        })

        # 5. Build Multi-Level Task Delegation DAG.
        dag = DelegationDAG(max_depth=3)
        arch_ag = members["architect"]
        dev_ag = members["developer"]
        test_ag = members["tester"]
        plug_ag = members["plugin_dev"]
        aud_ag = members["auditor"]

        t_arch = dag.add_task(
            "Architecture & Interface Spec", "architect",
            f"Design clean architecture for:\n{requirement}",
            assignee_agent_id=arch_ag["agent_id"], delegator_agent_id=chief["agent_id"], depth=1,
        )
        t_dev = dag.add_task(
            "Core Software Implementation", "developer", requirement,
            assignee_agent_id=dev_ag["agent_id"], delegator_agent_id=chief["agent_id"],
            parent_task_id=t_arch["task_id"], depends_on=[t_arch["task_id"]], depth=2,
        )
        t_plug = dag.add_task(
            "Autonomous Plugin Development & Sandbox Verification", "plugin_dev", plugin_requirement,
            assignee_agent_id=plug_ag["agent_id"], delegator_agent_id=chief["agent_id"],
            parent_task_id=t_arch["task_id"], depends_on=[t_arch["task_id"]], depth=2,
        )
        t_test = dag.add_task(
            "Independent Test & Error-Fix Verification", "tester",
            "Write edge-case tests, verify error-analysis/auto-repair path, and run full test suite.",
            assignee_agent_id=test_ag["agent_id"], delegator_agent_id=chief["agent_id"],
            parent_task_id=t_dev["task_id"], depends_on=[t_dev["task_id"]], depth=2,
        )
        t_audit = dag.add_task(
            "Independent Security & Acceptance Audit", "auditor",
            "Independently inspect code, git diff, tests, and plugin receipt; issue VERDICT.",
            assignee_agent_id=aud_ag["agent_id"], delegator_agent_id=chief["agent_id"],
            parent_task_id=t_test["task_id"], depends_on=[t_test["task_id"], t_plug["task_id"]], depth=3,
        )

        # Record tasks in each agent's persistent queue.
        q_ids = {}
        for t in (t_arch, t_dev, t_plug, t_test, t_audit):
            q = self.factory.enqueue_agent_task(
                t["assignee_agent_id"], t["task_id"], t["objective"], parent_task_id=t["parent_task_id"]
            )
            q_ids[t["task_id"]] = q["queue_item_id"]

        # Shared context captured across tasks (ws_lock prevents git index.lock races during parallel waves).
        artifacts_summary: dict = {}
        ws_lock = threading.Lock()

        # --- Task 1: Architect ---
        def _exec_arch(task: dict) -> dict:
            self.factory.update_queue_item(q_ids[task["task_id"]], "running")
            arch_prompt = (
                "Write ONLY `ARCHITECTURE.md` (concise, <= 80 lines) for `taskpulse`:\n"
                f"{requirement}\n"
                "Do NOT write taskpulse.py or tests — the Developer agent will implement them. "
                "Specify module layout, TaskGraph API, CLI JSON format, error cases, and test strategy."
            )
            if arch_ag["backend"] != "vlens-native" and self.external_runner is not None:
                arch_dir = ensure_git_sandbox(
                    ENTITY_SANDBOX_ROOT / f"forge-{self.run_dir.name}-arch", disk_guard=self.disk
                )
                turn = self.external_runner.run_turn(
                    arch_ag["agent_id"], arch_ag["backend"],
                    arch_prompt,
                    arch_dir, writable=True, title=f"Forge Architect ({arch_ag['backend']})", timeout=180,
                )
                arch_file = arch_dir / "ARCHITECTURE.md"
                if arch_file.is_file():
                    spec_text = arch_file.read_text(encoding="utf-8", errors="replace")
                else:
                    spec_text = (turn.get("result") or "").strip() or "# taskpulse Architecture\n"
                with ws_lock:
                    written = dev_rt.write_file("ARCHITECTURE.md", spec_text[:32000])
                    dev_rt.git_commit("docs: architect specification for taskpulse", ["ARCHITECTURE.md"])
                out = {
                    "ok": turn.get("status") == "completed",
                    "backend": arch_ag["backend"],
                    "remote_task_id": turn.get("task_id"),
                    "file": written,
                    "simulated": False,
                }
            else:
                llm = self.vlens_runner.call_llm(
                    arch_ag["agent_id"],
                    "You are a software architect. Reply ONLY with JSON: {\"architecture_md\": \"...\"}.",
                    arch_prompt,
                    expect_json=True,
                    max_tokens=1400,
                )
                spec_text = (llm.get("parsed") or {}).get("architecture_md") or llm.get("content") or ""
                if not spec_text.strip():
                    return {"ok": False, "error": "empty_architecture"}
                with ws_lock:
                    written = dev_rt.write_file("ARCHITECTURE.md", spec_text)
                    dev_rt.git_commit("docs: architect specification for taskpulse", ["ARCHITECTURE.md"])
                out = {
                    "ok": True, "backend": "vlens-native", "model": llm["model"],
                    "file": written, "simulated": False,
                }
            self.factory.append_memory(
                arch_ag["agent_id"], "architecture.completed",
                f"Authored ARCHITECTURE.md sha256={out['file']['sha256'][:12]}",
            )
            self.factory.update_queue_item(q_ids[task["task_id"]], "completed", result=out)
            artifacts_summary["architecture"] = out
            return out

        # --- Task 2: Developer (real code + real tests + real error-repair support) ---
        def _exec_dev(task: dict) -> dict:
            self.factory.update_queue_item(q_ids[task["task_id"]], "running")
            self.checkpoints.save(task["task_id"], "dev_started", {"backend": dev_ag["backend"]})
            dev_prompt = (
                f"{requirement}\n\n"
                "Follow ARCHITECTURE.md in this repo. Create `taskpulse.py` and `test_taskpulse.py`, "
                "then run `python3 -B -m unittest discover -s . -p test_taskpulse.py -v`."
            )
            if dev_ag["backend"] != "vlens-native" and self.external_runner is not None:
                # Run developer in an isolated branch/sandbox clone-free folder then merge back under ws_lock.
                dev_sand = ensure_git_sandbox(
                    ENTITY_SANDBOX_ROOT / f"forge-{self.run_dir.name}-dev", disk_guard=self.disk
                )
                if (ws_dir / "ARCHITECTURE.md").is_file():
                    shutil.copy2(ws_dir / "ARCHITECTURE.md", dev_sand / "ARCHITECTURE.md")
                    subprocess.run(["git", "add", "ARCHITECTURE.md"], cwd=dev_sand, check=False, capture_output=True)
                    subprocess.run(["git", "commit", "-qm", "sync architecture"], cwd=dev_sand, check=False, capture_output=True)
                turn = self.external_runner.run_turn(
                    dev_ag["agent_id"], dev_ag["backend"], dev_prompt, dev_sand,
                    writable=True, title=f"Forge Developer ({dev_ag['backend']})", timeout=240,
                )
                with ws_lock:
                    for fname in ("taskpulse.py", "test_taskpulse.py"):
                        src_f = dev_sand / fname
                        if not src_f.is_file():
                            native = Path(turn.get("native_cwd") or "")
                            if (native / fname).is_file():
                                src_f = native / fname
                        if src_f.is_file():
                            dev_rt.write_file(fname, src_f.read_text(encoding="utf-8", errors="replace"))
                    bt = dev_rt.build_and_test(language="python", test_pattern="test_taskpulse.py")
                    repaired_info = None
                    if not bt["successful"]:
                        py_out = bt["results"].get("python", {}).get("test", {}).get("output_tail", "")
                        diag = dev_rt.analyze_failure(py_out)
                        fail_rec = self.self_iter.record_failure(
                            dev_ag["agent_id"], task["task_id"], diag["error_kind"],
                            diag["excerpt"][-500:], hashlib.sha256(py_out.encode()).hexdigest(),
                        )
                        repaired_info = self.vlens_runner.execute_coding_task(
                            dev_ag["agent_id"], dev_rt,
                            f"Fix failing tests for taskpulse. Failure:\n{diag['excerpt'][-1500:]}\nRequirement:\n{requirement}",
                            test_pattern="test_taskpulse.py", max_repair_attempts=2, task_id=task["task_id"],
                        )
                        repaired_info["failure_record"] = fail_rec
                        bt = dev_rt.build_and_test(language="python", test_pattern="test_taskpulse.py")
                    cli_res = dev_rt.exec_command([
                        "python3", "-B", "taskpulse.py", "--plan",
                        json.dumps([
                            {"id": "design", "deps": [], "weight": 2},
                            {"id": "code", "deps": ["design"], "weight": 4},
                            {"id": "test", "deps": ["code"], "weight": 2},
                        ]),
                    ])
                    commit = dev_rt.git_commit("feat(taskpulse): implement DAG scheduler and unit tests", ["taskpulse.py", "test_taskpulse.py"])
                    ev_bundle = dev_rt.evidence_bundle()
                out = {
                    "ok": bool(bt["successful"] and (ws_dir / "taskpulse.py").is_file()),
                    "backend": dev_ag["backend"],
                    "remote_task_id": turn.get("task_id"),
                    "native_session": turn.get("native_session"),
                    "build_test": bt,
                    "cli_check": cli_res,
                    "repaired": repaired_info,
                    "commit": commit,
                    "evidence": ev_bundle,
                    "simulated": False,
                }
            else:
                with ws_lock:
                    res = self.vlens_runner.execute_coding_task(
                        dev_ag["agent_id"], dev_rt, dev_prompt,
                        test_pattern="test_taskpulse.py", branch_name="forge/dev-taskpulse",
                        max_repair_attempts=2, task_id=task["task_id"],
                    )
                    cli_res = dev_rt.exec_command([
                        "python3", "-B", "taskpulse.py", "--plan",
                        json.dumps([
                            {"id": "design", "deps": [], "weight": 2},
                            {"id": "code", "deps": ["design"], "weight": 4},
                            {"id": "test", "deps": ["code"], "weight": 2},
                        ]),
                    ]) if (ws_dir / "taskpulse.py").is_file() else {"successful": False, "exit_code": 1}
                out = {**res, "cli_check": cli_res}
            self.checkpoints.save(task["task_id"], "dev_completed", {"ok": out["ok"]})
            self.factory.append_memory(
                dev_ag["agent_id"], "dev.completed",
                f"taskpulse dev ok={out['ok']} backend={dev_ag['backend']}",
            )
            self.factory.update_queue_item(q_ids[task["task_id"]], "completed" if out["ok"] else "failed", result=out)
            artifacts_summary["developer"] = out
            return out

        # --- Task 3: Plugin Developer (real agent-authored, security-scanned, sandbox-tested plugin) ---
        def _exec_plugin(task: dict) -> dict:
            self.factory.update_queue_item(q_ids[task["task_id"]], "running")
            sys_prompt = (
                "You are an autonomous V-Lens Forge Plugin Developer. "
                "Reply ONLY with a JSON object:\n"
                '{"plugin_py": "full python code defining analyze_plan(payload: dict) -> dict", '
                '"test_plugin_py": "full python unittest importing analyze_plan from plugin"}.\n'
                "Rules: Python stdlib ONLY. Do NOT import subprocess, socket, urllib, http, ctypes, or call eval/exec/os.system. "
                "analyze_plan(payload) must validate payload is a dict with list `tasks` (each dict having `id` and `deps` list), "
                "raise ValueError on invalid input, and return dict with keys: node_count, edge_count, max_fan_in, max_fan_out, isolated_nodes."
            )
            manifest = {
                "schemaVersion": PLUGIN_SCHEMA,
                "pluginID": "taskpulse.metrics",
                "version": "0.1.0",
                "kind": "skill",
                "entrypoint": "analyze_plan",
                "permissions": ["data.transform", "skill.execute"],
                "dependencies": ["stdlib:json"],
                "author_agent_id": plug_ag["agent_id"],
            }
            last_err = ""
            for attempt in range(1, 3):
                prompt = plugin_requirement + (f"\nPrevious attempt failed with: {last_err}\nFix it." if last_err else "")
                llm = self.vlens_runner.call_llm(
                    plug_ag["agent_id"], sys_prompt, prompt, expect_json=True, max_tokens=2200
                )
                parsed = llm.get("parsed") or {}
                src = parsed.get("plugin_py")
                tst = parsed.get("test_plugin_py")
                if not isinstance(src, str) or not isinstance(tst, str) or not src.strip() or not tst.strip():
                    last_err = "missing plugin_py or test_plugin_py"
                    continue
                try:
                    authored = self.plugin_forge.author_plugin(
                        plug_ag["agent_id"], plug_ag["tool_permissions"], manifest, src, tst
                    )
                    verified = self.plugin_forge.verify_and_enable(
                        "taskpulse.metrics", "0.1.0", verifier_agent_id=aud_ag["agent_id"]
                    )
                    sample = {
                        "tasks": [
                            {"id": "arch", "deps": []},
                            {"id": "dev", "deps": ["arch"]},
                            {"id": "plug", "deps": ["arch"]},
                            {"id": "test", "deps": ["dev"]},
                            {"id": "audit", "deps": ["test", "plug"]},
                        ]
                    }
                    exec_res = self.plugin_forge.execute_plugin_sandboxed(
                        "taskpulse.metrics", sample, caller_agent_id=chief["agent_id"]
                    )
                    self.factory.bind_plugin(chief["agent_id"], "taskpulse.metrics")
                    with ws_lock:
                        dev_rt.write_file("plugins/taskpulse_metrics/manifest.json", json.dumps(manifest, indent=2))
                        dev_rt.write_file("plugins/taskpulse_metrics/plugin.py", src)
                        dev_rt.write_file("plugins/taskpulse_metrics/test_plugin.py", tst)
                        dev_rt.git_commit(
                            "feat(plugin): add verified taskpulse.metrics Forge plugin",
                            [
                                "plugins/taskpulse_metrics/manifest.json",
                                "plugins/taskpulse_metrics/plugin.py",
                                "plugins/taskpulse_metrics/test_plugin.py",
                            ],
                        )
                    out = {
                        "ok": True,
                        "attempt": attempt,
                        "backend": plug_ag["backend"],
                        "model": llm["model"],
                        "authored": authored,
                        "verified": verified,
                        "sandbox_execution": exec_res,
                        "simulated": False,
                    }
                    self.factory.append_memory(
                        plug_ag["agent_id"], "plugin.forged",
                        f"Forged and enabled taskpulse.metrics@0.1.0 sha256={authored['source_sha256'][:12]}",
                    )
                    self.factory.update_queue_item(q_ids[task["task_id"]], "completed", result=out)
                    artifacts_summary["plugin"] = out
                    return out
                except Exception as exc:
                    last_err = str(exc)
                    # Record failure in controlled self-iteration engine!
                    self.self_iter.record_failure(
                        plug_ag["agent_id"], task["task_id"], "plugin_verification_failed",
                        last_err[:500], hashlib.sha256(last_err.encode()).hexdigest(),
                    )
            out = {"ok": False, "error": last_err or "plugin_forge_failed", "simulated": False}
            self.factory.update_queue_item(q_ids[task["task_id"]], "failed", result=out)
            artifacts_summary["plugin"] = out
            return out

        # --- Task 4: Tester (independent edge-case tests + real error-analysis/auto-repair proof) ---
        def _exec_tester(task: dict) -> dict:
            self.factory.update_queue_item(q_ids[task["task_id"]], "running")
            # Read actual taskpulse.py implemented by developer and ask tester LLM to write independent edge tests.
            impl_src = dev_rt.read_file("taskpulse.py")["content"]
            sys_prompt = (
                "You are an independent QA Tester agent. Reply ONLY with JSON: "
                '{"test_file": "test_taskpulse_qa.py", "content": "full python unittest code"}. '
                "Test edge cases of taskpulse.TaskGraph (diamond DAG, cycle, unknown dep, ready_tasks, critical_path) "
                "based strictly on the actual public API shown below. Standard library only."
            )
            llm = self.vlens_runner.call_llm(
                test_ag["agent_id"], sys_prompt,
                f"Actual taskpulse.py:\n```python\n{impl_src}\n```\nWrite independent QA tests.",
                expect_json=True, max_tokens=1800,
            )
            parsed = llm.get("parsed") or {}
            qa_code = parsed.get("content") or ""
            qa_written = None
            if qa_code.strip():
                with ws_lock:
                    qa_written = dev_rt.write_file("test_taskpulse_qa.py", qa_code)

            def _qa_repair(diagnosis: dict, attempt: int) -> dict:
                cur_qa = dev_rt.read_file("test_taskpulse_qa.py")["content"]
                fix = self.vlens_runner.call_llm(
                    test_ag["agent_id"], sys_prompt,
                    f"QA test failed (attempt {attempt}): {diagnosis['excerpt'][-1200:]}\n"
                    f"taskpulse.py:\n{impl_src}\nCurrent test_taskpulse_qa.py:\n{cur_qa}\n"
                    "Return JSON {\"test_file\": \"test_taskpulse_qa.py\", \"content\": \"fixed unittest\"}.",
                    expect_json=True, max_tokens=1800,
                )
                fc = (fix.get("parsed") or {}).get("content")
                if isinstance(fc, str) and fc.strip():
                    with ws_lock:
                        dev_rt.write_file("test_taskpulse_qa.py", fc)
                    return {"applied": True}
                return {"applied": False}

            loop = dev_rt.auto_repair_loop(
                _qa_repair, test_pattern="test_taskpulse*.py", max_attempts=2, task_id=task["task_id"]
            )
            # Record a controlled self-iteration optimization proposal based on QA trace (verified by auditor!).
            fail_id = self.self_iter.record_failure(
                test_ag["agent_id"], task["task_id"],
                "qa_edge_hardening" if loop["successful"] else "qa_test_failure",
                f"QA run attempts={len(loop['attempts'])} ok={loop['successful']}",
                hashlib.sha256(json.dumps(loop, default=str).encode()).hexdigest(),
            )["failure_id"]
            iter_prop = self.self_iter.propose_optimization(
                test_ag["agent_id"], fail_id, "test_heuristic",
                {"rule": "always_cover_diamond_dag_and_cycle_detection", "version_note": "post-qa-run"},
            )
            iter_ver = self.self_iter.test_and_activate(
                iter_prop["proposal_id"], aud_ag["agent_id"],
                lambda patch: bool(patch.get("rule")) and loop["successful"],
            )
            with ws_lock:
                dev_rt.git_commit("test(taskpulse): add independent QA edge-case tests", ["test_taskpulse_qa.py"])
            out = {
                "ok": bool(loop["successful"]),
                "backend": test_ag["backend"],
                "qa_file": qa_written,
                "repair_loop": loop,
                "self_iteration": {"proposal": iter_prop, "activation": iter_ver},
                "simulated": False,
            }
            self.factory.append_memory(
                test_ag["agent_id"], "tester.completed",
                f"Independent QA suite ok={out['ok']} repairs={len(loop['attempts'])}",
            )
            self.factory.update_queue_item(q_ids[task["task_id"]], "completed" if out["ok"] else "failed", result=out)
            artifacts_summary["tester"] = out
            return out

        # --- Task 5: Independent Auditor (distinct backend/agent on isolated review copy!) ---
        def _exec_auditor(task: dict) -> dict:
            self.factory.update_queue_item(q_ids[task["task_id"]], "running")
            if aud_ag["agent_id"] == dev_ag["agent_id"]:
                raise RuntimeError("Auditor must be independent from Developer")
            review_dir = ensure_git_sandbox(
                ENTITY_SANDBOX_ROOT / f"forge-{self.run_dir.name}-audit", disk_guard=self.disk
            )
            for fname in ("ARCHITECTURE.md", "taskpulse.py", "test_taskpulse.py", "test_taskpulse_qa.py"):
                src_f = ws_dir / fname
                if src_f.is_file():
                    shutil.copy2(src_f, review_dir / fname)
            subprocess.run(["git", "add", "-A"], cwd=review_dir, check=False, capture_output=True)
            subprocess.run(["git", "commit", "-qm", "audit snapshot"], cwd=review_dir, check=False, capture_output=True)

            rev_rt = ForgeNativeDevRuntime(review_dir, disk_guard=self.disk)
            independent_tests = rev_rt.build_and_test(language="python", test_pattern="test_taskpulse*.py")
            # Static security scan of delivered taskpulse.py too!
            from .plugin_forge import static_security_scan
            sec_scan = static_security_scan(rev_rt.read_file("taskpulse.py")["content"], allow_subprocess=False)

            remote_audit = None
            if aud_ag["backend"] != "vlens-native" and self.external_runner is not None:
                audit_prompt = (
                    "Independently audit `taskpulse.py`, `test_taskpulse.py`, and `test_taskpulse_qa.py` in this repo. "
                    "Re-run `python3 -B -m unittest discover -s . -p 'test_taskpulse*.py' -v`. "
                    "Check for bugs, security risks, or weakened tests. "
                    "Reply with `VERDICT: accepted` or `VERDICT: rejected` and the test exit code."
                )
                remote_audit = self.external_runner.run_turn(
                    aud_ag["agent_id"], aud_ag["backend"], audit_prompt, review_dir,
                    writable=False, title=f"Forge Independent Auditor ({aud_ag['backend']})",
                    timeout=200, merge=False,
                )
                verdict_text = (remote_audit.get("result") or "").lower()
                llm_approved = "verdict: rejected" not in verdict_text and remote_audit.get("status") == "completed"
            else:
                llm = self.vlens_runner.call_llm(
                    aud_ag["agent_id"],
                    "You are an independent code auditor. Reply ONLY with JSON: {\"verdict\": \"accepted\"|\"rejected\", \"notes\": \"...\"}.",
                    f"Code:\n{rev_rt.read_file('taskpulse.py')['content']}\n"
                    f"Test result: successful={independent_tests['successful']}\n"
                    f"Security scan: {sec_scan}",
                    expect_json=True, max_tokens=600,
                )
                llm_approved = ((llm.get("parsed") or {}).get("verdict") == "accepted")
                remote_audit = {"backend": "vlens-native", "model": llm["model"], "parsed": llm.get("parsed")}

            accepted = bool(independent_tests["successful"] and sec_scan["passed"] and llm_approved)
            out = {
                "ok": accepted,
                "verdict": "accepted" if accepted else "rejected",
                "auditor_agent_id": aud_ag["agent_id"],
                "auditor_backend": aud_ag["backend"],
                "distinct_from_developer": aud_ag["agent_id"] != dev_ag["agent_id"],
                "distinct_backend_from_developer": aud_ag["backend"] != dev_ag["backend"],
                "independent_tests": independent_tests,
                "security_scan": sec_scan,
                "remote_audit": (
                    {k: remote_audit.get(k) for k in ("task_id", "adapter", "status", "native_session", "error", "simulated")}
                    if isinstance(remote_audit, dict) and "task_id" in remote_audit else remote_audit
                ),
                "simulated": False,
            }
            self.factory.append_memory(
                aud_ag["agent_id"], "audit.verdict",
                f"Independent verdict={out['verdict']} tests_ok={independent_tests['successful']} sec_ok={sec_scan['passed']}",
            )
            self.factory.update_queue_item(q_ids[task["task_id"]], "completed" if accepted else "rejected", result=out)
            artifacts_summary["auditor"] = out
            return out

        executors = {
            t_arch["task_id"]: _exec_arch,
            t_dev["task_id"]: _exec_dev,
            t_plug["task_id"]: _exec_plugin,
            t_test["task_id"]: _exec_tester,
            t_audit["task_id"]: _exec_auditor,
        }
        dag_res = self.orchestrator.execute_dag(dag, executors, max_rework=1)
        self._phase("engineering.dag_executed", {
            "all_succeeded": dag_res["all_succeeded"],
            "task_states": [{k: t[k] for k in ("task_id", "title", "role", "state", "attempts", "assignee_agent_id", "depends_on")} for t in dag_res["tasks"]],
            "history": dag_res["history"],
        })

        # 6. Open Follow-Up Meeting #2 to report verified post-meeting results!
        dialogue2 = DialogueEngine(self.run_dir / "meeting2.sqlite3")
        try:
            meeting2 = dialogue2.create_room(
                f"V-Lens Forge 0.0.4 Follow-Up Delivery Report ({self.run_dir.name})",
                host_name="human-host",
                require_distinct_adapters=True,
            )
            m2_chief = dialogue2.register_participant(
                meeting2["admin_token"], "agent", chief["name"], chief["backend"],
                chief["model_config"]["model_id"], f"{chief['native_session']}-m2",
                chief["voice_profile"],
                ["task.review", "memory.write_shared", "model.invoke"],
                f"{chief['memory_namespace']}:m2",
            )
            dialogue2.authenticate(
                m2_chief["token"], dialogue2.compute_handshake(m2_chief["secret"], m2_chief["challenge_nonce"])
            )
            final_evidence = dev_rt.evidence_bundle()
            idx_summary = dev_rt.comprehend_repo()
            report_ev = dialogue2.publish_event(
                m2_chief["token"], "V-Text", "status",
                {
                    "event": "forge.delivery_report",
                    "resolution_id": resolution["resolution_id"],
                    "all_succeeded": dag_res["all_succeeded"],
                    "artifact_sha256": final_evidence["artifact_sha256"],
                    "git_head": final_evidence["git"].get("head"),
                    "files": sorted(final_evidence["files"].keys()),
                    "plugin_enabled": bool((artifacts_summary.get("plugin") or {}).get("ok")),
                    "audit_verdict": (artifacts_summary.get("auditor") or {}).get("verdict"),
                    "simulated": False,
                },
                "forge-report-m2",
            )
            self.resolutions.update(
                resolution["resolution_id"],
                "completed" if dag_res["all_succeeded"] else "failed",
                report_meeting_id=meeting2["room_id"],
                summary={"artifact_sha256": final_evidence["artifact_sha256"], "all_succeeded": dag_res["all_succeeded"]},
            )
            self._phase("meeting2.followup_report", {
                "meeting_id": meeting2["room_id"],
                "report_seq": report_ev["seq"],
                "resolution": self.resolutions.get(resolution["resolution_id"]),
            })
        finally:
            dialogue2.close()

        # 7. Retire idle team members (free runtime slots while keeping memories & artifacts).
        retirement = self.orchestrator.retire_team(team, reason="acceptance_cycle_completed")
        self._phase("team.retired", retirement)

        # 8. Assemble honest final acceptance report.
        dev_ok = bool((artifacts_summary.get("developer") or {}).get("ok"))
        plug_ok = bool((artifacts_summary.get("plugin") or {}).get("ok"))
        test_ok = bool((artifacts_summary.get("tester") or {}).get("ok"))
        audit_ok = bool((artifacts_summary.get("auditor") or {}).get("ok"))
        all_gates = bool(dag_res["all_succeeded"] and dev_ok and plug_ok and test_ok and audit_ok)

        self.state["finished_at"] = time.time()
        self.state["workspace"] = str(ws_dir)
        self.state["deliverables"] = {
            "software_evidence": final_evidence,
            "code_index_summary": idx_summary.get("summary"),
            "plugin": artifacts_summary.get("plugin"),
            "tester": artifacts_summary.get("tester"),
            "auditor": artifacts_summary.get("auditor"),
            "delegation_chain": dag.snapshot(),
            "self_iteration_proposals": self.self_iter.list_proposals(),
            "forged_plugins": self.plugin_forge.list_plugins(),
        }
        self.state["governance"] = {
            "budgets": self.budgets.snapshot(self.run_dir),
            "cas": self.cas.stats(),
            "shared_dependencies": self.shared_deps.snapshot(),
            "team_retirement": retirement,
        }
        self.state["honesty"] = {
            "real_software_developed_and_tested": dev_ok,
            "real_plugin_forged_and_sandbox_tested": plug_ok,
            "independent_qa_passed": test_ok,
            "independent_audit_accepted": audit_ok,
            "distinct_auditor_backend": bool((artifacts_summary.get("auditor") or {}).get("distinct_backend_from_developer")),
            "vlens_native_runtime_executed": True,
            "remote_collab_executed": any(
                m["backend"] != "vlens-native" for m in members.values()
            ),
            "post_meeting_continuation_and_followup_report": True,
            "vos_runtime_ipc_verified": self.vos_ipc_verified,
            "voice_asr_live_mic": voice_asr_live_mic,
            "simulated_results": False,
        }
        # Only mark forge_release_complete when ALL mandatory gates + VOS IPC verified!
        self.state["forge_acceptance_passed"] = all_gates
        self.state["forge_release_complete"] = bool(all_gates and self.vos_ipc_verified)

        report_path = self.run_dir / "forge-report.json"
        raw = json.dumps(self.state, ensure_ascii=False, indent=2, default=str).encode("utf-8")
        self.state["report_sha256"] = hashlib.sha256(raw).hexdigest()
        report_path.write_text(json.dumps(self.state, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        return {
            "report_path": str(report_path),
            "report_sha256": self.state["report_sha256"],
            "workspace": str(ws_dir),
            "forge_acceptance_passed": self.state["forge_acceptance_passed"],
            "forge_release_complete": self.state["forge_release_complete"],
            "honesty": self.state["honesty"],
        }
