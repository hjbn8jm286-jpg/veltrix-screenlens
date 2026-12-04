"""Entity joint meeting host — Dialogue room + Entity agents + real work evidence.

Does not forward messages for agents. Uses DialogueEngine for meeting control and
EntityRegistry for application identity. Development prefers real remote collab
adapters (codex/deepseek/kimi/…); host NativeDevRuntime is fallback only when
remote=False. Results are never simulated.
"""
import hashlib
import json
import shutil
import time
from pathlib import Path

from Dialogue.channels import FiveChannelBus
from Dialogue.meeting_engine import DialogueEngine
from Dialogue.resources import DiskGuard, RotatingAuditLog
from Dialogue.scheduler import MeetingScheduler
from .adapters import collect_joint_status, load_adapter
from .agent_factory import AgentFactory
from .native_dev import NativeDevRuntime
from .plugins import EntityPluginRuntime, builtin_filesystem_plugin
from .registry import EntityRegistry
from .remote_collab import ENTITY_SANDBOX_ROOT, RemoteCollabRuntime, ensure_git_sandbox
from . import PROTOCOL_VERSION, SDK_VERSION


PREFERRED_ADAPTERS = ("codex", "deepseek", "kimi", "opencode", "grok")

EXECUTOR_DEMAND = (
    "In this git repository root only, implement entity_hello.py with greet(name)->str "
    "returning 'hello <stripped name>', raising ValueError on empty/whitespace names. "
    "Also create test_entity_hello.py covering greet('V-Lens') and empty name. "
    "Run: python3 -B -m unittest discover -s . -p test_entity_hello.py -v. "
    "Standard library only. No network. No installs. Do not touch files outside this repo."
)

REVIEWER_DEMAND = (
    "Independently review entity_hello.py and test_entity_hello.py in this repo. "
    "Re-run: python3 -B -m unittest discover -s . -p test_entity_hello.py -v. "
    "Reply with VERDICT: accepted or VERDICT: rejected, plus exit code. Do not weaken tests."
)


class EntityMeetingHost:
    def __init__(self, run_dir, disk_guard=None, remote=True, enable_tts=True,
                 enable_mic=False, mic_seconds=6.0, mic_locale="zh-CN"):
        self.run_dir = Path(run_dir).resolve()
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.disk = disk_guard or DiskGuard(check_path="/System/Volumes/Data")
        self.disk.check_run_quota(self.run_dir)
        self.remote = bool(remote)
        self.enable_mic = bool(enable_mic)
        self.mic_seconds = float(mic_seconds)
        self.mic_locale = str(mic_locale or "zh-CN")
        self.registry = EntityRegistry(self.run_dir / "entities.sqlite3",
                                       audit_path=self.run_dir / "entity-audit.jsonl",
                                       disk_guard=self.disk)
        self.dialogue = DialogueEngine(self.run_dir / "meeting.sqlite3")
        self.scheduler = MeetingScheduler()
        self.plugins = EntityPluginRuntime(self.registry, disk_guard=self.disk)
        self.factory = AgentFactory(self.registry)
        self.remote_rt = RemoteCollabRuntime(disk_guard=self.disk) if self.remote else None
        self.voice = FiveChannelBus(enable_local_tts=bool(enable_tts)).voice
        self.audit = RotatingAuditLog(self.run_dir / "meeting-audit.jsonl")
        self.state = {
            "protocol": PROTOCOL_VERSION,
            "sdk": SDK_VERSION,
            "started_at": time.time(),
            "phases": [],
            "remote": self.remote,
            "enable_mic": self.enable_mic,
            # entity_release_complete stays False until full E2E acceptance.
            "entity_release_complete": False,
            "sandbox_joint_cycle_accepted": False,
        }

    def close(self):
        self.dialogue.close()
        self.registry.close()

    def _phase(self, name, detail):
        rec = {"phase": name, "at": time.time(), "detail": detail}
        self.state["phases"].append(rec)
        self.audit.append(rec)
        return rec

    def bootstrap_entities(self, adapter_map=None):
        """Register V-Lens / V-Mail / MedCore / VOS entities and spawn one agent each.

        adapter_map: {app_name: collab_adapter}. Defaults pick distinct ready adapters.
        """
        status = collect_joint_status(self.disk)
        self._phase("status_scan", {k: {
            "available": v.get("available"), "simulated": v.get("simulated"),
            "head": (v.get("git") or {}).get("head"),
        } for k, v in status.items()})

        ready = [a["adapter"] for a in self.factory.discover_adapters() if a.get("ready")]
        apps = ["vlens", "vmail", "medcore", "vos"]
        available_apps = [a for a in apps if load_adapter(a, disk_guard=self.disk).available()]
        if len(available_apps) < 3:
            raise RuntimeError(f"Need ≥3 available app workspaces; available={available_apps}")

        pool = [a for a in PREFERRED_ADAPTERS if a in ready] or list(ready)
        if len(pool) < 3:
            raise RuntimeError(
                f"Need ≥3 distinct ready headless adapters; ready={ready}"
            )
        chosen = dict(adapter_map or {})
        # Assign distinct adapters to the first 3 available apps; remaining may reuse explicitly.
        unused = [a for a in pool if a not in chosen.values()]
        for app in available_apps:
            if app in chosen:
                continue
            if unused:
                chosen[app] = unused.pop(0)
            else:
                chosen[app] = pool[len(chosen) % len(pool)]
        if len({chosen[a] for a in available_apps[:3]}) < 3:
            raise RuntimeError(f"First three apps must use distinct adapters; got {chosen}")

        from Dialogue.channels import DEFAULT_VOICE_PROFILES

        entities = {}
        used_voices = set()
        for idx, app in enumerate(available_apps):
            adapter = load_adapter(app, disk_guard=self.disk)
            mem = self.run_dir / "memory" / app
            # Remote collab needs write-authorized git sandboxes under Veltrix-Workspace.
            if self.remote:
                sand = ensure_git_sandbox(
                    ENTITY_SANDBOX_ROOT / self.run_dir.name / app, disk_guard=self.disk
                )
            else:
                sand = self.run_dir / "sandbox" / app
                sand.mkdir(parents=True, exist_ok=True)
            mem.mkdir(parents=True, exist_ok=True)
            ent = self.registry.register_entity(
                name=f"app.{app}",
                kind="application" if adapter.kind == "application" else adapter.kind,
                capability_profile=adapter.capability_profile(),
                workspace_ref=adapter.root,
                memory_ref=mem,
                model_config_ref=f"config://{app}/{chosen[app]}",
                plugin_allowlist=["filesystem", "cli", "mcp", "skills", "custom", "*"],
            )
            spawned = self.factory.generate_app_agent(
                ent["entity_id"], chosen[app], team_role="general",
                require_distinct_adapters=False,
            )
            # Guarantee pairwise-distinct voices across seated apps (Dialogue anti-impersonation).
            voice = dict(DEFAULT_VOICE_PROFILES[idx % len(DEFAULT_VOICE_PROFILES)])
            if voice["profile_id"] in used_voices:
                for cand in DEFAULT_VOICE_PROFILES:
                    if cand["profile_id"] not in used_voices:
                        voice = dict(cand)
                        break
            used_voices.add(voice["profile_id"])
            manifest, handler = builtin_filesystem_plugin(sand)
            self.plugins.register(ent["entity_id"], manifest["pluginID"], "filesystem",
                                  manifest, handler, agent_id=spawned["agent"]["agent_id"])
            entities[app] = {
                "entity": ent,
                "agent": spawned["agent"],
                "voice_profile": voice,
                "status": status[app],
                "sandbox": str(sand),
            }
        adapters_used = [e["agent"]["adapter"] for e in entities.values()]
        if len(set(adapters_used)) < 3:
            raise RuntimeError(f"Joint meeting requires ≥3 distinct adapters; seated={adapters_used}")
        self.state["entities"] = {
            k: {
                "entity_id": v["entity"]["entity_id"],
                "agent_id": v["agent"]["agent_id"],
                "adapter": v["agent"]["adapter"],
            } for k, v in entities.items()
        }
        self._phase("entities.ready", self.state["entities"])
        return entities

    def open_meeting(self, title="Entity 0.0.3 Joint Meeting"):
        room = self.dialogue.create_room(title, host_name="Human Host",
                                         require_distinct_adapters=True)
        self.state["room"] = {"room_id": room["room_id"], "host_id": room["host_id"]}
        self._phase("meeting.opened", self.state["room"])
        return room

    def run_joint_development_cycle(self, room, seated):
        """One app proposes; another executes (prefer remote collab); a third independently verifies."""
        apps = list(seated.keys())
        # Prefer Codex as executor when seated — confirmed real workspace-write capability.
        executor = next(
            (a for a in apps if seated[a]["info"]["agent"]["adapter"] == "codex"),
            apps[1] if len(apps) > 1 else apps[0],
        )
        remaining = [a for a in apps if a != executor]
        proposer = remaining[0]
        reviewer = remaining[1] if len(remaining) > 1 else remaining[0]
        prop = seated[proposer]
        exe = seated[executor]
        rev = seated[reviewer]
        demand = EXECUTOR_DEMAND

        # Host voice: TTS prompt, optional live mic ASR, then structured proposal.
        host_id = "human-host"
        self.voice.bind_voice(host_id, {"profile_id": "human-live", "voice": "Tingting", "rate": 195})
        self.voice.bind_voice(exe["participant"]["id"], exe["info"]["voice_profile"])
        self.voice.bind_voice(rev["participant"]["id"], rev["info"]["voice_profile"])
        spoken = self.voice.speak(
            host_id,
            "请用麦克风提出开发需求。默认任务是实现 entity hello 并附带单元测试。",
        )
        spoken_payload = (spoken or {}).get("payload") or {}
        mic_capture = None
        voice_asr_live_mic = False
        spoken_demand = None
        if self.enable_mic:
            mic_capture = self.voice.capture_microphone(
                host_id, seconds=self.mic_seconds, locale=self.mic_locale, seq=1,
            )
            voice_asr_live_mic = bool(mic_capture.get("voice_asr_live_mic"))
            if mic_capture.get("ok") and mic_capture.get("text"):
                spoken_demand = str(mic_capture["text"]).strip() or None
        if spoken_demand and voice_asr_live_mic:
            asr = (mic_capture or {}).get("event")
            # Keep executable demand deterministic for remote agents; attach spoken text as intent.
            demand = (
                EXECUTOR_DEMAND
                + "\n\nHuman microphone transcript (intent, do not invent APIs):\n"
                + spoken_demand
            )
        else:
            # No usable transcript: text inject for task body. Honesty flag still
            # records whether the live mic/SFSpeech path ran (possibly empty room).
            src = (
                "mic_empty_fallback" if voice_asr_live_mic else "text_inject_fallback"
            )
            asr = self.voice.ingest_asr_fragment(
                host_id, 1, demand[:240], 0, 2000, is_final=True, source=src,
            )
        self._phase("voice.host_demand", {
            "tts_pid": spoken_payload.get("tts_pid"),
            "asr_kind": (asr or {}).get("kind"),
            "enable_local_tts": self.voice.enable_local_tts,
            "say_available": bool(self.voice._say_bin),
            "mic_enabled": self.enable_mic,
            "voice_asr_live_mic": voice_asr_live_mic,
            "mic_ok": bool((mic_capture or {}).get("ok")),
            "mic_error": (mic_capture or {}).get("listen", {}).get("error")
            if isinstance(mic_capture, dict) else None,
            "mic_transcript": spoken_demand,
            "mic_seconds": self.mic_seconds if self.enable_mic else 0,
            "on_device": bool((mic_capture or {}).get("on_device")),
        })

        ask = self.dialogue.publish_event(
            prop["participant"]["token"], "V-Text", "proposal",
            {
                "text": demand,
                "topic": "development",
                "from_app": proposer,
                "voice_linked": True,
                "voice_asr_live_mic": voice_asr_live_mic,
                "mic_transcript": spoken_demand,
            },
            "proposal-entity-hello",
        )
        task = self.dialogue.delegate_task(
            prop["participant"]["token"], exe["participant"]["id"], demand,
            request_id="dlg-task-entity-hello",
        )
        self.dialogue.depart_for_task(exe["participant"]["token"], task["task_id"])

        sandbox = Path(exe["info"]["sandbox"])
        remote_turns = {}
        if self.remote and self.remote_rt is not None:
            exe_adapter = exe["info"]["agent"]["adapter"]
            rev_adapter = rev["info"]["agent"]["adapter"]
            exe_turn = self.remote_rt.run_turn(
                exe_adapter, demand, sandbox, writable=True,
                title=f"Entity executor ({executor}/{exe_adapter})", timeout=300,
            )
            remote_turns["executor"] = {
                k: exe_turn[k] for k in (
                    "task_id", "adapter", "status", "native_session", "files", "error", "simulated"
                )
            }
            if exe_turn["status"] != "completed":
                raise RuntimeError(f"Remote executor failed: {exe_turn}")
            arts = self.remote_rt.collect_artifacts(sandbox, ["entity_hello.py", "test_entity_hello.py"])
            host_verify = self.remote_rt.verify_unittest(sandbox, pattern="test_entity_hello.py")
            if not host_verify["successful"]:
                raise RuntimeError(f"Host retest after remote executor failed: {host_verify['output_tail'][-500:]}")
            result = {
                "exit_code": host_verify["exit_code"],
                "successful": True,
                "artifact_sha256": hashlib.sha256(
                    json.dumps(arts, sort_keys=True).encode()
                ).hexdigest(),
                "receipt": host_verify,
                "artifacts": arts,
                "remote_task_id": exe_turn["task_id"],
                "remote_adapter": exe_adapter,
            }
            # Independent remote reviewer on an isolated copy (distinct adapter).
            review_dir = ensure_git_sandbox(
                ENTITY_SANDBOX_ROOT / self.run_dir.name / f"review-{reviewer}",
                disk_guard=self.disk,
            )
            for name in ("entity_hello.py", "test_entity_hello.py"):
                shutil.copy2(sandbox / name, review_dir / name)
            try:
                import subprocess as _sp
                _sp.run(["git", "add", "entity_hello.py", "test_entity_hello.py"],
                        cwd=review_dir, check=False, capture_output=True)
                _sp.run(["git", "commit", "-qm", "review snapshot"], cwd=review_dir,
                        check=False, capture_output=True)
            except Exception:
                pass
            rev_turn = self.remote_rt.run_turn(
                rev_adapter, REVIEWER_DEMAND, review_dir, writable=False,
                title=f"Entity reviewer ({reviewer}/{rev_adapter})", timeout=240, merge=False,
            )
            remote_turns["reviewer"] = {
                k: rev_turn[k] for k in (
                    "task_id", "adapter", "status", "native_session", "files", "error", "simulated"
                )
            }
            verify = self.remote_rt.verify_unittest(review_dir, pattern="test_entity_hello.py")
            remote_collab_executed = True
        else:
            # Fallback: host-local NativeDevRuntime (honest flag remote=false).
            remote_collab_executed = False
            dev = NativeDevRuntime(exe["info"]["entity"]["workspace_ref"], sandbox, disk_guard=self.disk)
            impl = (
                "def greet(name):\n"
                "    text = '' if name is None else str(name).strip()\n"
                "    if not text:\n"
                "        raise ValueError('name required')\n"
                "    return 'hello ' + text\n"
            )
            test = (
                "import unittest\n"
                "from entity_hello import greet\n"
                "class T(unittest.TestCase):\n"
                "    def test_ok(self):\n"
                "        self.assertEqual(greet('V-Lens'), 'hello V-Lens')\n"
                "    def test_empty(self):\n"
                "        with self.assertRaises(ValueError):\n"
                "            greet('  ')\n"
                "if __name__ == '__main__':\n"
                "    unittest.main()\n"
            )
            dev.stage_file("entity_hello.py", impl)
            dev.stage_file("test_entity_hello.py", test)
            result = dev.develop_and_verify("entity_hello.py", impl, test_pattern="test_entity_hello.py")
            if not result["successful"]:
                raise RuntimeError(f"Executor tests failed: {result['receipt'].get('output_tail', '')[-500:]}")
            review_dir = self.run_dir / "review" / reviewer
            review_dir.mkdir(parents=True, exist_ok=True)
            for name in ("entity_hello.py", "test_entity_hello.py"):
                shutil.copy2(sandbox / name, review_dir / name)
            rev_dev = NativeDevRuntime(review_dir, review_dir, disk_guard=self.disk)
            verify = rev_dev.run_unittest(pattern="test_entity_hello.py", use_sandbox=True)

        submit = self.dialogue.return_with_result(
            exe["participant"]["token"], task["task_id"],
            {
                "exit_code": result["exit_code"],
                "argv": result["receipt"]["argv"],
                "cwd": result["receipt"]["cwd"],
                "output_sha256": result["receipt"]["output_sha256"],
                "executor_app": executor,
                "remote_collab": remote_collab_executed,
                "remote_task_id": result.get("remote_task_id"),
                "remote_adapter": result.get("remote_adapter"),
                "simulated": False,
            },
            result["artifact_sha256"],
        )

        verdict = "accepted" if verify["successful"] else "rejected"
        note = f"Independent retest by {reviewer}"
        if remote_collab_executed:
            note += f" (remote adapter {remote_turns['reviewer']['adapter']}, host unittest confirm)"
        verification = self.dialogue.verify_submission(
            rev["participant"]["token"], task["task_id"], result["artifact_sha256"],
            verdict, {"exit_code": verify["exit_code"], "output_sha256": verify["output_sha256"]},
            note=note,
        )

        cycle = {
            "proposer": proposer,
            "executor": executor,
            "reviewer": reviewer,
            "proposal_seq": ask["seq"],
            "task_id": task["task_id"],
            "submit_seq": submit["seq"],
            "verification_seq": verification["seq"],
            "verdict": verdict,
            "artifact_sha256": result["artifact_sha256"],
            "executor_exit_code": result["exit_code"],
            "reviewer_exit_code": verify["exit_code"],
            "remote_collab_executed": remote_collab_executed,
            "remote_turns": remote_turns,
            "simulated": False,
        }
        self.state["development_cycle"] = cycle
        self._phase("development.cycle", cycle)
        return cycle

    def save_report(self):
        report_path = self.run_dir / "report.json"
        self.state["finished_at"] = time.time()
        self.state["disk"] = self.disk.snapshot(self.run_dir)
        cycle_ok = bool(
            self.state.get("development_cycle", {}).get("verdict") == "accepted"
            and not self.state.get("development_cycle", {}).get("simulated", True)
        )
        self.state["sandbox_joint_cycle_accepted"] = cycle_ok
        cycle = self.state.get("development_cycle") or {}
        voice_phases = [p for p in self.state.get("phases", []) if p.get("phase") == "voice.host_demand"]
        remote_ok = bool(cycle.get("remote_collab_executed"))
        # Full release still needs VOS runtime IPC + mic ASR (caption ingest ≠ live mic).
        self.state["entity_release_complete"] = False
        mic_live = bool(voice_phases and voice_phases[-1].get("detail", {}).get("voice_asr_live_mic"))
        self.state["honesty"] = {
            "sandbox_unittest_executed": cycle_ok,
            "remote_collab_agents_executed_code": remote_ok,
            "vos_runtime_ipc": False,
            "voice_tts_local": bool(voice_phases and voice_phases[-1].get("detail", {}).get("say_available")),
            "voice_asr_live_mic": mic_live,
            "voice_caption_ingest": bool(voice_phases),
            "simulated_results": False,
        }
        raw = json.dumps(self.state, ensure_ascii=False, indent=2).encode("utf-8")
        report_path.write_bytes(raw)
        self.state["report_sha256"] = hashlib.sha256(raw).hexdigest()
        report_path.write_text(json.dumps(self.state, ensure_ascii=False, indent=2))
        return report_path

    def run(self, adapter_map=None):
        # Light Entity meeting (sandbox unittest only). Heavy builds remain DiskGuard-gated elsewhere.
        if self.disk.free_bytes() < 2 * 1024 ** 3:
            raise RuntimeError("Refusing Entity meeting: free disk below 2 GiB emergency floor")
        entities = self.bootstrap_entities(adapter_map=adapter_map)
        room = self.open_meeting()
        # Seat as application principals with distinct adapters.
        seated = {}
        for app, info in entities.items():
            agent = info["agent"]
            # Dialogue principals are only human/agent/application; system entities sit as application.
            p = self.dialogue.register_participant(
                room["admin_token"], "application", f"{app}-entity",
                agent["adapter"], agent["model_id"], agent["native_session"],
                info["voice_profile"],
                ["task.assign", "task.execute", "task.review", "model.invoke",
                 "memory.read_shared", "memory.write_shared"],
                agent["memory_namespace"],
            )
            self.dialogue.authenticate(
                p["token"], self.dialogue.compute_handshake(p["secret"], p["challenge_nonce"])
            )
            report = info["status"]
            self.dialogue.publish_event(
                p["token"], "V-Text", "status",
                {"event": "app.status", "app": app, "git_head": (report.get("git") or {}).get("head"),
                 "available": report.get("available"), "simulated": False},
                f"status-{app}",
            )
            seated[app] = {"participant": p, "info": info}
            self.scheduler.register_agent_profile(
                p["id"], [app, "development", "review"],
                {"task.execute", "task.review"}, agent["adapter"],
            )
        self.state["seated"] = {k: v["participant"]["id"] for k, v in seated.items()}
        self._phase("entities.seated", self.state["seated"])
        cycle = self.run_joint_development_cycle(room, seated)
        path = self.save_report()
        return {
            "report_path": str(path),
            "cycle": cycle,
            "sandbox_joint_cycle_accepted": self.state["sandbox_joint_cycle_accepted"],
            "entity_release_complete": self.state["entity_release_complete"],
            "honesty": self.state["honesty"],
        }
