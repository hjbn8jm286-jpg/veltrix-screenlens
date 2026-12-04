# Genesis 0.0.1 生态复用审计

日期：2026-12-04。以下为源码检查及明确的接口边界，不把历史报告当成本轮端到端验收。未启动虚拟机、构建、复制大型仓库或读取凭据/个人数据库。

## Federation：复用实际代码，避免依赖占位目录

仓库 `/Users/dangzihao/Documents/ChatGPT/veltrix-federation`，本轮只读查询HEAD为 `3320691`。`agents/`、`bridge/`、`sdk/`、`gateway/`、`protocol/` 当前只有说明文件，标为reserved/not implemented，不能宣称已有完整Agent SDK。实际能力位于下表：

| 接口/资产 | 实际代码 | V-Lens适配与限制 |
|---|---|---|
| 身份注册、challenge/verify、会话、轮换/撤销、域成员 | `identity/veltrix_identity/engine.py` | 复用Ed25519身份；类型HUMAN/AGENT/DEVICE/ORGANIZATION/SERVICE。应用可适配为SERVICE并保留application subtype，不另造密码学。 |
| Agent能力元数据 | 同文件 `_normalize_agent_metadata` | 已要求capabilities/allowed_operations/allowed_resources/budget_limits；描述配置不是运行实例证明，代码仍将live_platform_federation设false。 |
| 版本化密文消息信封 | `pulse/veltrix_pulse/envelope.py`、`__init__.py` | `vf-pulse/0.1`；message/correlation/causation/sequence、direct/group/command/stream/event；最大1MiB，fast为64KiB。禁止plaintext/private_key进入控制面。 |
| 实时投递与确认 | `pulse/veltrix_pulse/api.py`、`engine.py`、`ws_hub.py` | `/v1/pulse/messages`、inbox、ack、sessions、subscriptions、presence、queues；WS `/v1/pulse/ws`。有去重/队列/持久化，不重复开发broker。 |
| 服务鉴权装配 | `core/veltrix_federation_core/server.py` 的 `_resolve_pulse_actor` | 正式server通过auth.authenticate绑定actor；不得直接暴露PulseAPI默认resolver，它仅解析Bearer/X-Veltrix-Actor字符串。 |
| 任务消息 | `pulse/veltrix_pulse/command.py` | 显式auto_execute=false/system_command_execution=false。接收到任务消息不等于获准执行。 |
| 跨域 | `pulse/veltrix_pulse/authorization.py` | 直接跨域publish拒绝，必须走Treaty；同域通过不能冒充跨域通过。 |

Federation架构文档仍标生产许可为false。本轮未重新运行Federation测试，V-Lens暂不修改它的身份、Vault或Treaty实现。

## 真实跨AI执行：复用现有collab运行时

实际入口 `~/Veltrix-Workspace/runtime/collab.py`：

- `delegate`、`claim_for_run`、`run_task`：任务状态、依赖、自动唤醒/执行、原子领取、并发/超时/重试/紧停。
- `prepare_workdir`：写入在隔离Git worktree，读取使用指定工程；不需要克隆整个仓库。
- `thread_send`：将hub taskID、native_session、native_cwd、轮次关联；codex/deepseek/opencode可续接原生会话，grok使用自己的会话ID，kimi按模式续接。应逐次核验返回状态和真实会话ID，不能自行造ID。
- `awaiting_approval`不是完成；pull模式仅排队也不是完成。不得改策略绕过审批或用合成回复代替。
- `thread_send`的摘要会截断，因此Genesis还需保存有上限的原始任务结果、diff、测试与执行回执。现成队列不等于完整会议记录。

推荐闭环为：V-Lens会议事件→版本化适配器→collab会话/隔离执行→真实任务结果→非作者Agent复测→会议决议。任务与产物由系统传递，不依赖用户手动转发。会议成员ID、hub目标、threadID、native session和工作区必须分别记录。

## Bridge与原生客户端

实际源码 `/Users/dangzihao/Documents/ChatGPT/MedCore/Veltrix-Bridge/`，运行时 `~/Veltrix-Workspace/runtime/center_bridge.py`。它复用Codex Network Center的编排器，而非另起虚拟机队列。已有计划hash/影响确认、串行调度、64MiB单文件限制、产物SHA256核验及压力检查。当前六节点在线状态须看主控本轮证据，旧报告中的SSH成功不是当前可用性。

SwiftUI入口 `SwiftUI/VeltrixBridge.swift`、`AIHub.swift` 可作为Mac原生服务控制参考；它们的Process/CLI调用不构成VOS原生IPC。VOS系统服务、V-Mail及内核能力由独立源码审计清单管理，不能把此Mac适配器改名后称VOS原生应用。

## 本轮协议代码的复用边界

`Genesis/protocol.py` 的 `RoomLedger` **组合现有** `Platform.vlens_control.ControlStore`：复用其room/member ID、随机会话令牌hash、过期/撤销、kind校验、权限、事务锁和SQLite归属/版本检查，未改原实现。

新增只包括 `genesis_` 前缀的版本化会议元数据、有限事件流、加入/退出状态与运行观测。`vlens/0.0.1`事件含同房间reply_to、单调sequence和幂等request_id。每房间默认512事件、2MiB计费字节，单body16KiB，最多32参与者；配额由建房时固定。外层运行器仍应限制房间/运行数量和磁盘使用。

会议role仅是host/member/reviewer元数据，不授予核心admin或工具能力。核心admin_token只由受信任主控持有。消息origin区分participant与host；主体即使在body自称adapter_observation也不能改变origin。`bind_runtime`只是主控观测记录，明确execution_verified=false。

create_room先调用已验证核心bootstrap，再附Genesis元数据；若第二阶段失败，留下不能经Genesis访问的core-only房间。这是本地开发阶段的已知两阶段边界，不能称完整跨表原子创建。停止标记禁止后续加入/发言；实际外部进程取消必须交给既有collab运行时，返回external_tasks_cancelled=false提醒调用方。

本模块没有网络监听、模型执行器、进程证明或密码学身份实现；注册的workspace/memory_ref只是受控引用，不代表已经生成独立空间或持久记忆。测试中的合成成员只用于权限逻辑测试，绝不作为三真实Agent验收。
