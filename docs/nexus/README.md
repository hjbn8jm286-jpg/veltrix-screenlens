# V-Lens Nexus 0.0.5 — System-Level Fusion & Function Subtraction Report

- **Release Version**: `0.0.5` (`vlens-nexus/0.0.5`, SDK `vlens-nexus-sdk/0.0.5`, Plugin Schema `vlens.nexus.plugin/0.0.5`)
- **Mandatory Acceptance Status**: **PASSED (13/13 gates)** — `nexus_acceptance_passed=true`, `nexus_release_ready=true`, `simulated_results=false`
- **Acceptance Artifact**: `ScreenLens/.nexus-runs/nexus-005-acceptance/nexus-report.json`
- **Acceptance Report SHA-256**: `a905fdb12d3ab417fabee8e79dc869d93aaa185c4ba6b2f70d7d05ab160661da`
- **Combined Regression Suites**: **151/151 PASS** (`ScreenLens`: Platform 17 + Genesis 39 + Dialogue 31 + Entity 10 + Forge 9 + Nexus 7 = 113; `Veltrix-Romantica-confluence`: 38/38)

---

## 1. Honest Execution-Layer Separation (Section 8)

VOS remains at the **host-bridge + QEMU** stage. Nexus 0.0.5 enforces a strict four-layer classification (`EXECUTION_LAYERS`) across all runtime code, audit events, and acceptance receipts:

| Layer | Verified in 0.0.5 | Actual Runtime / Evidence |
|---|---|---|
| `host_bridge` | **Yes** | Mac host controller, V-Lens Dialogue (`DialogueEngine`), `NexusPluginHub`, `ForgeNativeDevRuntime`, local Ollama `gpt-oss-20b:latest` (`127.0.0.1:11434`), Codex Network Center (`127.0.0.1:17941`). |
| `vm_execution` | **Yes** | Live `Ubuntu Desktop 26.04.1 LTS` ARM64 guest VM (`ubuntu-desktop`, `Linux 7.0.0-44-generic aarch64`, Python 3.14.4, `192.168.64.3`), reached via Codex Network Center (`127.0.0.1:17941`) hub task `83cc70b844864f30953e9cb78a4bdf1d`. |
| `vos_system_service` | **Yes (QEMU IPC only)** | VOS QEMU ARM64 Forge IPC verified in Forge 0.0.4 (`vos-ipc-qemu.log`). Not conflated with bare-metal. |
| `baremetal_native` | **NO (`verified: false`)** | Bare-metal ARM64 hardware execution is **NOT** claimed and remains a future milestone. |

---

## 2. Function Subtraction Executed (Section 2)

Full audit and rollback plan live in `docs/nexus/SUBTRACTION_AUDIT.md`. Concrete consolidations shipped in 0.0.5:

1. **Duplicate Native Dev Runtime Removed (`Entity/native_dev.py`)**:
   - Eliminated duplicated path-jailing, file-staging, and `unittest` subprocess runner.
   - `Entity.native_dev.NativeDevRuntime` is now a thin facade delegating directly to `Forge.native_dev.ForgeNativeDevRuntime` (verified by `Entity.test_entity` 10/10 and `Nexus.test_nexus.test_04_function_subtraction_delegation`).
2. **Duplicate Plugin Registry Consolidated (`Entity/plugins.py` → `Nexus/registry.py`)**:
   - `EntityPluginRuntime` accepts `nexus_hub: NexusPluginHub` and delegates registration, ACL authorization, and invocation (`delegated_via="nexus_plugin_hub"`) to the single unified Nexus Plugin Hub while preserving backward compatibility for Entity 0.0.3 standalone callers.
3. **Stale Hardcoded VOS Adapter Flags Removed (`Entity/adapters.py`)**:
   - Replaced stale hardcoded `vlens_service_linked=False` / `UNIMPLEMENTED_IN_VOS` strings with measured checks of VOS QEMU IPC and HPKE artifacts, while explicitly preserving `baremetal_arm64_verified=False`.
4. **Romantica Pseudo-Implementations Exposed & Quarantined (`docs/nexus/SUBTRACTION_AUDIT.md`)**:
   - Audited `Veltrix-Romantica-confluence` and documented 3 pseudo-automation stubs (`apps/mind/service.py:176`, `apps/forge/service.py:61`, `apps/nexus/service.py:157`) so Nexus 0.0.5 builds strictly on real `ScreenLens` execution engines rather than canned stubs.

---

## 3. Unified Architecture Delivered (Sections 3–6)

| Module | Role | Key Guarantees |
|---|---|---|
| `Nexus/registry.py` | **Unified Nexus Plugin Hub (`NexusPluginHub`)** | Single registry for all 7 plugin kinds (`mcp_server`, `skill`, `api_adapter`, `cli_adapter`, `external_agent`, `custom`, `vos_service`); delegates code plugin AST static scan & `python3 -B -I` sandbox tests to `Forge.plugin_forge.PluginForge`; supports `discover`, `request_install`, `approve_install`, `authorize_app`, `invoke`, version upgrade + `rollback`, `uninstall`, and AURUM IV boundary block. |
| `Nexus/app_subjects.py` | **Application Subjectization (`ApplicationSubjectManager`)** | Gives `vlens`, `vmail`, `medcore`, `vos`, and authorized apps independent `entity_id`, `vid`, chief Agent, autonomous specialist teams (`AutonomousTeamOrchestrator`), isolated memory, tool permissions, and authenticated `DialogueEngine` meeting seats (distinct `voice_profile` per app; zero prompt-roleplay; hard AURUM IV isolation). |
| `Nexus/vm_orchestrator.py` | **6-VM Orchestration Center Bridge (`NexusVMOrchestrator`)** | Connects to loopback Codex Network Center (`127.0.0.1:17941`) + live UTM `vmnet-shared` DHCP discovery (`192.168.64.x`); smart platform/tool/budget routing; minimal file upload via `/api/hub/upload` (2 MiB/file cap, forbids `node_modules`/`.git`/repo copies); SQLite `idempotency_key` deduplication; `recover_dispatch()` disconnect recovery; per-app dispatch/byte quotas; `rollback_dispatch()` hub cancellation. |
| `Nexus/prometheus_loop.py` | **Unified Prometheus Closed Loop** | `VAuditChain` (tamper-evident SHA-256 hash chain, honestly `immutable=False`), persistent `VTaskLedger` + `VMemory`, independent cross-identity/cross-backend `_independent_isolated_audit()`, and end-to-end `run_nexus_acceptance()` writing linked receipts back to Meeting #1 & Meeting #2. |

---

## 4. Mandatory Cross-App E2E Acceptance Evidence (Section 7)

Executed via:
```bash
cd /Users/dangzihao/Documents/ChatGPT/ScreenLens
python3 -B -m Nexus --run-dir .nexus-runs/nexus-005-acceptance --model gpt-oss-20b:latest
```

- **Cross-App Meeting #1**: `room_id=a97b721019a7dfe2265b29d4b5513b2a`, delegated task `tsk-ee2d23a346b9` (`vmail` → `vlens`).
- **Persistent V-Task**: `vtk-47e1cbed2bb6` (idempotency replay verified).
- **Autonomous Specialist Team**: `team-039334bfc507` (`architect`, `developer`, `tester`, `auditor`, `plugin_dev`), archived cleanly upon completion.
- **Existing Nexus Plugin Invoked**: `vos.workspace_inspector@0.1.0` (`ninv-10f8a869be86`, SHA-256 `19317a3cce4c9fbb29de562a04f6ae739cb8de22355cbebcc96233f35c906d54`).
- **Missing Plugin Forged & Invoked**: `vmail.thread_metrics@0.1.0` (`vmail.score_threads`) authored by `plugin_dev` via `gpt-oss-20b:latest` (1 attempt, 1,841 tokens), passed AST scan (0 findings) + isolated sandbox tests (5/5 OK), approved via `nreq-db2ed08059a8`, invoked by `vmail` (`ninv-90d055b3edd5`, output SHA-256 `1bba7bd03c3196ad88536331aaeab8d80ebcc79466aa41971236b3f3f6eb6311`).
- **Real Software Deliverable**: `mailtriage.py` (123 lines) + `test_mailtriage.py` (79 lines), committed `f2ac953` on branch `feat/vmail-mailtriage` (`git_diff_sha256: f7301873d932237c3640853a401b8d1428e2d0b8b4211ed36e2a0dfbde3ab139`).
- **Real Live Ubuntu ARM64 VM Verification**:
  - Dispatch `vmd-de4ca2a15550`, Hub Task `83cc70b844864f30953e9cb78a4bdf1d`
  - Node: `ubuntu` (`ubuntu-desktop Linux 7.0.0-44-generic aarch64`, `192.168.64.3`), `execution_layer="vm_execution"`, `dispatch_channel="codex_network_center_bridge_ssh"`
  - Minimal upload: **6,742 bytes** (2 files, SHA-256 verified, zero repo copying)
  - Guest result: **11/11 tests OK (`exit_code=0`)** + idempotent replay verified (`idempotent_replay=true`).
- **Resilience & Isolation Verified** (in E2E + `Nexus/test_nexus.py`):
  - Cross-app unauthorized invoke (`medcore` → `vmail.thread_metrics`) blocked (`NexusPermissionError`).
  - AURUM IV subject registration & plugin authorization hard-blocked.
  - Disconnect recovery (`recover_dispatch()` re-attaches without double-dispatching), task idempotency, per-app VM quota (`VMQuotaExceededError`), VM `rollback_dispatch()`, and plugin `rollback()` (`0.2.0` → `0.1.0`) + `uninstall()` all verified.
- **Independent Audit & Meeting Writeback**:
  - Auditor `fagt-3b1837e9e2750a82` (distinct identity & backend from developer `fagt-2444a9e68320ba93`) re-ran 11/11 tests in an isolated clean copy and verified all receipts → `VERDICT: PASS`.
  - `V-Audit` chain: 6 events, `valid=true`, `head_hash=cab67b5d070603c4989b9efa4aa49bd7be633d91e72e509cffb49eeababb3b59`, `immutable=false`.
  - `V-Memory` entry: `vmem-740f3ad30519`; Meeting #1 verified (`seq=11`); Cross-App Meeting #2 (`f06d90b8189e1fd8360917de6c652dc6`) writeback (`seq=6`) & acceptance (`seq=7`).

---

## 5. Next-Phase Plan (Post-Nexus 0.0.5)

1. **Migrate Romantica Pseudo-Stubs**: Wire `Veltrix-Romantica-confluence` `apps/forge/service.py` and `apps/nexus/service.py` to delegate directly to `ScreenLens/Forge` and `ScreenLens/Nexus` (retiring canned stubs completely).
2. **Codex Network Center Subnet Auto-Sync**: Teach Codex Network Center's `linux-ssh.conf` resolver to automatically detect UTM `192.168.64.x` leases alongside Parallels `10.211.55.x` so `ubuntu`/`fedora`/`arch` appear directly online in `/api/hub/status` without needing the `mac` SSH bridge hop.
3. **Multi-VM Build + Test Pipeline**: Pair `fedora` (GCC/C/Node builds) with `ubuntu` (Python/QEMU ARM64 tests) in a single Prometheus DAG for VOS C/ASM kernel changes.
4. **VOS Bare-Metal Path (Next Major Milestone)**: Install `VBAR_EL1` exception vector table in VOS ARM64 kernel to capture `ESR_EL1`/`FAR_EL1` for MMU fault diagnosis, keeping `baremetal_native` honestly `false` until real hardware/QEMU MMU boots cleanly.
