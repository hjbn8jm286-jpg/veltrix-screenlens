# V-Lens Nexus 0.0.5 — 系统级审计与功能减法清单

日期：2026-12-04  
审计范围：`ScreenLens`（Platform / Genesis / Dialogue / Entity / Forge）、`Veltrix-Romantica-confluence`（Prometheus R3 + Four Pillars）、`Veltrix-Bridge` / `Codex Network Center`（6-VM 编排中心）、`Veltrix-Native-net01`（VOS IPC）

---

## 1. 工程基线复核（实测，非复述历史报告）

| 系统/模块 | 实际核验结果 | 真实性边界 |
|---|---|---|
| `ScreenLens` Genesis 0.0.1 | `Platform` 17/17 + `Genesis` 39/39 PASS；`docs/genesis/evidence/real-meeting/report.json` 含 76 项产物测试与 3 个独立 DSH 会话 | host-bridge，真实多会话 |
| `ScreenLens` Dialogue 0.0.2 & Entity 0.0.3 | `Dialogue` 31/31 + `Entity` 10/10 PASS；macOS 端上实麦 ASR 已验证（`.entity-runs/entity-003-mic-20261204-092100/report.json`） | host-bridge |
| `ScreenLens` Forge 0.0.4 | `Forge` 9/9 PASS；端到端报告 `.forge-runs/forge-004-acceptance/forge-report.json` 全门禁通过（`simulated_results=false`） | host-bridge + VOS QEMU IPC |
| `Veltrix-Romantica-confluence` Prometheus R3 | 全量实跑 **38/38 PASS**（含 R3 24/24、C1 隐私隔离、四柱融合） | **发现多处伪自动化实现（见下表）** |
| `Veltrix-Bridge` / `Codex Network Center` | `http://127.0.0.1:17941` 在线（`can_approve=True`，459 条历史任务）；UTM 5 台 Linux 客体就绪 | 真实本机控制面 + 真实 UTM Linux VM |
| `Veltrix-Native-net01` VOS IPC | `veltrix.vlens.entity` opcodes 1–19 在 QEMU aarch64 HVF 实测通过（`qemu-forge-ipc.log`） | **仅 QEMU 虚拟硬件，非物理 ARM64 裸机** |

---

## 2. 功能减法与去重清单（依赖、迁移与回滚明确）

| 类别 | 识别出的重复/伪实现 | 具体位置 | 减法动作与迁移方案 | 依赖影响与回滚方式 |
|---|---|---|---|---|
| **重复 Native Dev 运行时**（2 → 1） | `Entity/native_dev.py` 重复实现路径校验、文件写入、unittest 子进程执行，是 `Forge/native_dev.py` 的裁剪子集 | `ScreenLens/Entity/native_dev.py` | **实质精简**：改为 `ForgeNativeDevRuntime` 的薄门面，删除重复路径校验与子进程测试实现，复用 `Forge/native_dev.py` 统一执行与证据采集 | 保留 `NativeDevRuntime` 全部公有签名；`Entity.test_entity` 10/10 回归守护；回滚仅需还原 `Entity/native_dev.py` |
| **重复插件注册中心**（3 → 1） | `Dialogue/agent_runtime.py`（`PluginGateway`）、`Entity/plugins.py`（`EntityPluginRuntime`）、`Forge/plugin_forge.py`（`PluginForge`）三套独立注册/校验逻辑 | `ScreenLens/Entity/plugins.py`、`Forge/plugin_forge.py` | **统一归口 Nexus**：`Nexus/registry.py`（`NexusPluginHub`）作为唯一插件注册/发现/授权/安装/调用/升级/卸载中心，直接复用 `Forge/plugin_forge.py` 沙箱与静态扫描；`Entity/plugins.py` 精简为面向旧接口的受控门面并同步受 Nexus ACL 管辖 | 保留 `EntityPluginRuntime` 兼容调用点；`Entity.test_entity` + `Forge.test_forge` 守护；回滚还原 `Entity/plugins.py` |
| **过时静态适配声明**（伪状态） | `Entity/adapters.py` 硬编码 `vlens_service_linked=False`、`federation_tls=UNIMPLEMENTED_IN_VOS`，未读取磁盘实测证据 | `ScreenLens/Entity/adapters.py` | **去除硬编码静态状态**：改为读取真实 VOS QEMU IPC 证据日志与模块存在性，诚实区分 `vos_qemu_ipc_verified` 与 `baremetal_native=false` | 保留 `ADAPTERS` / `collect_joint_status` 接口；回滚还原 `Entity/adapters.py` |
| **重复 Agent 运行框架**（3 → 1） | `Veltrix-Romantica/apps/mind/service.py:176` 的 `deterministic_worker` 仅输出写死模板文案，`collab_native` 仅写审计不真正派发 | `Veltrix-Romantica-confluence/apps/mind/service.py` | **标记为历史 Preview 存根，由 Nexus 接管**：Nexus 应用主体化直接复用 `ForgeAgentFactory` + `VLensNativeAgentRunner`（本地 Ollama）+ `ExternalCollabAgentRunner`（Codex/DeepSeek/Kimi），零伪角色扮演 | 不破坏 `Veltrix-Romantica-confluence` 既有 38/38 测试；原文件完整保留便于回滚 |
| **伪 Forge 生成器** | `Veltrix-Romantica/apps/forge/service.py:61` 无论输入需求，均写入写死的 `greet()` / `add()` 模板代码 | `Veltrix-Romantica-confluence/apps/forge/service.py` | **主链路替换**：Prometheus 闭环统一调用 `ScreenLens/Forge` 真实代码生成、AST 扫描、沙箱测试与自修复，不再使用写死模板 | 保留 Romantica Preview UI 只读历史兼容，不影响 38/38 测试 |
| **伪 Nexus 节点调度** | `Veltrix-Romantica/apps/nexus/service.py:157` `schedule()` 仅写 SQLite 行并立刻标 `completed`，未真正执行任何宿主机或虚拟机任务 | `Veltrix-Romantica-confluence/apps/nexus/service.py` | **替换为真实 6-VM 编排**：`Nexus/vm_orchestrator.py` 直连 `http://127.0.0.1:17941`（`Codex Network Center`），上传最小任务包并真实在在线 VM 执行、回传 SHA-256 校验产物 | 保留 Romantica 38/38 回归；回滚仅需移除 `ScreenLens/Nexus/` |
| **重复通信/调度层** | 避免新建第 5 套消息总线或任务调度器 | 跨模块治理约束 | **零重复建设**：通信直接复用 `Dialogue/meeting_engine.py` + `Dialogue/channels.py`；DAG 委托复用 `Forge/team_orchestrator.py` + `TaskCheckpointStore`；审计哈希链采用与 `V-Audit` 完全同构的 SHA-256 链（诚实 `immutable=false`） | 无破坏性删除，低风险可独立回滚 |
