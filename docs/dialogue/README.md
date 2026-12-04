# V-Lens Dialogue 0.0.2 — 工程状态（如实记录）

日期：2026-12-04。分支 `codex/vlens-transition`。**Dialogue 0.0.2 尚未通过强制验收，不得标记完成。**

## 1. 对 Genesis 0.0.1 的复核（升级令第 1 条）

复跑结果：Platform + Genesis 共 56 项 Python 测试通过；VOS 协议 5 项主机测试通过、AArch64 元数据编译通过。

Genesis 0.0.1 遗留的核心缺陷，本阶段处理情况：

| 遗留缺陷（出处） | 状态 |
|---|---|
| 三个参与者 adapter 全是 deepseek，不是三个不同 Agent（`report.json`） | **引擎层已强制**：`require_distinct_adapters` 默认开启，同 adapter 第二个 Agent 注册被拒绝；真实三 adapter 会议**尚未运行** |
| 去重缓存只限条数、不限字节（Agent A 自述边界） | **已修复**：`BoundedTTLCache` 同时限条数/字节/TTL，键用 SHA-256；`BoundedSubtitleReviser` 有测试 |
| 时长不足以按 1ms 切分时实例报废 | 未改变，仍抛 `ValueError` 由调用方处理（待办） |
| 历史长输入审批遗漏 | Genesis 已记录并修复入口分类；本阶段不涉及 |
| VOS 只做了元数据编译 | 仍然如此，见第 5 节 |

## 2. 五通道（`Dialogue/channels.py`）

V-Voice / V-Text / V-Vision / V-Data / V-Action 各为独立对象，各自序号、历史、订阅队列与幂等表，互不阻塞（测试验证文字通道满载时语音通道序号不变）。慢订阅者丢弃最旧项，不阻塞发布者。

| 通道 | 已实现并有测试 | 未实现 / 未验证 |
|---|---|---|
| V-Voice | 独立音色档案、打断（终止进行中的 `say` 进程）、流式字幕修订 | **没有麦克风采集，没有语音识别接入**，没有双向实时音频；`say` 只是本机合成，不是实时传输 |
| V-Text | 结构化消息、提及、回复链、断点增量 | — |
| V-Vision | 授权源、仅最新帧（容量 1）、读者白名单、撤销 | **没有真实屏幕采集，没有视觉模型**；只传帧引用与摘要 |
| V-Data | 按内容哈希共享引用、禁止密钥文件/符号链接/越权路径/依赖目录 | — |
| V-Action | 委托、认领、离席、提交、独立验收事件 | 与真实执行器的接线见第 3 节 |

媒体面复用：已核实旧 ClassroomLens 会议服务的 Python 环境与 `livekit-server` 已安装，无需新装依赖。`Dialogue/media_bridge.py` 只提供资产盘点、健康探测、录制前磁盘检查、控制面故障不影响媒体的状态隔离；**尚未启动 SFU，尚未接入真实音视频**。

## 3. 会议引擎（`Dialogue/meeting_engine.py`）

在 `Platform.ControlStore` 之上实现，独立 SQLite 表，不改动旧 `meetings.sqlite3`。

已实现并有测试：三类主体、HMAC 挑战应答认证、心跳与断线检测（排除主持人自身）、增量重连、移除即失权、议程、举手队列（优先级+时间）、指定发言、打断（Agent 不能强行打断人类）、提问/回答、分组会议隔离、委托→离席→回传→独立验收（验收者不得是执行者、必须绑定同一产物哈希、退出码非 0 不得 accepted）、服务重启后恢复。

**反冒充**：Agent 注册时拒绝重复 `native_session`、共享 `memory_namespace`、重复音色、同 adapter（默认）。这只能阻止配置层面的冒充；**不能证明背后真有独立进程**，真实性仍取决于接入层使用真实 collab 适配器（`Dialogue/agent_runtime.py::MultiAgentCollabBridge`，该桥已写好但**本阶段未发起任何真实 Agent 调用**）。

## 4. 调度与资源

- `Dialogue/scheduler.py`：确定性（L0）语义路由，只唤醒相关 Agent；重复发言（Jaccard）与冷却拦截；发言冲突仲裁；委托图环检测、深度与扇出上限。
- `Dialogue/resources.py`：磁盘守卫（默认安全线 10 GiB，低于则拒绝重型构建/录制/重型插件）、运行目录配额、日志轮转、令牌预算（幂等预留、失败也计费、成本显示 unknown）、并发与速率上限。

**当前磁盘剩余约 2.2 GiB，低于安全线。** 本阶段没有执行任何大型构建或依赖安装；Swift 全量构建、`.build` 重建、虚拟机编排均被跳过。

## 5. VOS 集成（`Dialogue/vos_sdk/`）

- 协议 `vlens/0.0.2`：48 字节内联 IPC，应答不可重放为请求。
- `svc_vlens.rs`：服务端使用内核填写的 `sender_pid` 做调用者绑定，不信任正文。
- `sdk.rs`：客户端 SDK（连接、注册应用、轮询邀请、发布事件、汇报任务）。
- **明确标记为 UNIMPLEMENTED_IN_VOS 并返回 UNSUPPORTED**：原生语音、Federation/V-Mail 中继、管理员主体绑定。`STOP` 返回 DENIED。
- 验证：3 项主机协议测试通过；对现有 VOS SDK 的 AArch64 **元数据**编译通过。**未链接、未启动、未运行 IPC、未接入 `v_init`。** 因此"VOS 集成证明"目前不存在。
- Python 侧 SDK `Dialogue/sdk.py` 已有真实独立 OS 进程以 `application` 身份握手、执行任务、被另一主体验收的测试（主机进程，不是 VOS 进程）。

## 6. 强制验收对照（升级令第 8 条）

| 要求 | 状态 |
|---|---|
| ≥3 个真实独立 Agent + 1 名人类同会 | **未完成** |
| 人类语音提出需求 | **未完成**（无语音采集链路） |
| Agent 自主讨论分工、一人真实开发、一人独立测试 | **未完成**（Genesis 0.0.1 的文字闭环是同 adapter，不满足） |
| 实时字幕 | 逻辑层有测试，**未接入真实语音** |
| 语音打断 | 逻辑与 `say` 进程终止有测试，**未接入真实语音** |
| 任务委托 / 离席 / 回传 / 独立验收 | 引擎层有测试，**未用真实 Agent 验证** |
| 断线重连 / 会议恢复 | 引擎层有测试，**未用真实进程断线验证** |
| 执行证据回溯 | 回执含产物哈希与退出码，**无真实运行证据** |
| 运行录像 / 资源消耗报告 / VOS 集成证明 | **不存在** |
| Aikido 安全扫描 | **未完成**：需用户登录 Aikido |

## 7. 下一步（按依赖顺序）

1. 恢复磁盘到安全线以上（≥10 GiB），这是任何大型构建与录制的前提。
2. 选定三个真实不同 adapter（当前 collab 报告就绪：codex、deepseek、kimi、opencode、grok；claude 额度不足），在额度与审批允许下用 `MultiAgentCollabBridge` 跑真实三 Agent 会议。
3. 接入语音：麦克风采集 → 现有会议服务/LiveKit 或本机识别 → `ingest_asr_fragment`；这一步需要人类在场。
4. 在容量允许的 VOS 工作树里按 `docs/genesis/VOS_INTEGRATION.md` 的步骤链接并启动 `svc_vlens`，记录真实 IPC 日志。
5. 用户登录 Aikido 后补做安全扫描。
