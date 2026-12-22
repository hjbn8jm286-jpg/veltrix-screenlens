# V-Lens 原生 macOS 工作台

本轮把现有 ClassroomLens SwiftUI 宿主推进为可启动的 **V-Lens.app**。界面是 SwiftUI / AppKit，没有 WebKit 或 Electron。

## 品牌与兼容

| 项 | 决定 |
|---|---|
| 应用包 | `dist/V-Lens.app`（同时保留 `dist/ClassroomLens.app` 副本，便于旧路径） |
| 显示名 | V-Lens |
| Bundle ID | **保持** `local.classroomlens.app` |
| 用户数据 | **保持** `~/Library/Application Support/ClassroomLens/` |
| 会议引擎数据 | `~/Library/Application Support/ClassroomLens/UniversalCongress/` |
| 可执行文件 | 包内改为 `V-Lens`；SwiftPM 产品名仍是 `ClassroomLens` |

未改 Bundle ID 和数据目录，是为了继续读取已有课堂笔记、会议凭据和场景预设。

## 集成方式

采用 **真实接入** 公开仓库 `veltrix-universal-congress` 的 Python 引擎，而不是在 Swift 里重写一套看起来像会议的假状态。

- 源：`prometheus-congress-0.4.0` @ `c85522c7bf33288d60f0e9880732712ca7fe9d59`
- 本仓库只保存只读拷贝：`UniversalCongress/` + `PIN.json`
- 原生宿主：`UniversalCongress/native_host.py`（JSON 行协议）
- Swift 客户端：`CongressEngineClient` 启动 `python3 -m UniversalCongress.native_host`

界面上的会议、主体、SPECTRUM 信封和 PROMETHEUS 交付记录都来自该进程的 snapshot。引擎未启动或尚未创建对象时，列表为空。

## 已接通的引擎能力

- 多轴生命周期：created/active/waiting/dormant/hibernated/archived 与独立 freeze、activity
- 宪章 Constitutio（single_admin；扩展治理钩子仍关闭）
- Persona 主体注册、本地 Ed25519 认证、入会、代表权授予/撤销
- SPECTRUM：文件主体记录、grant、按主体打开信封、未授权拒绝
- PROMETHEUS：决议 → 契约 → 本地确定性交付 → 独立哈希核验 → 回写
- Phase 5 本机候选：COMPOSITIO / SUCCESSIO / GENESIS / CERTAMEN，含权限并集拒绝、私钥不复制、冻结不可绕过、AURUM 隔离、竞争域隔离
- Phase 5 界面走真实门禁：COMPOSITIO 由用户选择声明能力、成员委托、owner_grant 与 settle_budget，并展示分离阻断；SUCCESSIO 由用户选择模式与授权条目，rights_ok 必须显式给出；GENESIS 的 constitution_allows 与可用预算必须显式给出；CERTAMEN 的 safety_ok / regression_ok 必须显式给出且可以失败。宿主在缺省这些字段时返回 GATE，不会默认放行。
- AURUM VITA 隔离只认主体分类 `isolation=aurum_vita`。注册时可选择该分类，主体页也可事后标记。未标记的普通显示名主体不会被硬拦截。

## 诚实边界

- `production_clearance=false`
- `live_market=0`
- `native_vid=false`，除非配置了可到达且自称为 Native V-ID 的 HTTP 端点。未配置时回退 `local-ed25519-attest`。本机护照可签发、验签和撤销，主体页显示护照 ID 与 valid/revoked。
- `media_multi_track=PARTIAL`：LiveKit 风格的 publish / mute / unmute / stop / disconnect 已同步进宿主轨道登记，并有 Swift 与 Python 测试。本机没有完成 live SFU 房间验证，因此不升为完整多轨验收。
- `bridge_cross_system=BLOCKED`：已有 loopback 与两进程 HTTP 对端传输、签名信封、权利检查和 AURUM 隔离。本地测试对端不记为跨系统放行。
- Phase 5 已作为本机候选启动：`phase5_started=true`，`phase5_status=candidate_local`
- Phase 6 已作为本机候选启动：`phase6_started=true`，`phase6_status=candidate_local`。多元认知保留异议，不强制共识；决策复审用哈希链回原始决议且不覆盖原文；授权共享认知要求显式 `owner_grant` 与范围，撤销后拒绝读取，并拒绝复制私钥。这不是生产放行。
- Opera 会议交接已接到本机 MeetingService：仅 `relation_state=Active` 且 `vita_auto=0` 可签发短时 `temp_auth` 和用户勾选的最小会议授权。`Paused` 返回 `E_BUSY`，`isolation=aurum_vita` 被拒绝。离开或撤销会立即作废 `temp_auth`、会议授权和对应会议会话。VOS QEMU guest 未运行时状态记为 `absent`。
- 媒体多轨 `PARTIAL`
- Bridge 跨系统 `BLOCKED`
- Formal Prisma / spectrum-bridge / lumen-congress 按发现路径探测；缺失则显示 BLOCKED 和 missing 列表，不伪造投影。测试覆盖合同校验和缺失诊断。
- 外部资源账本已从本仓库删除，界面不再显示该项
- PrismaCompat 仍只用于 Phase 0–1 快照，标记 `PRISMA_COMPAT_ADAPTER_NOT_FORMAL_INTEGRATION`
- `formal_veritas=false`
- 原 ClassroomLens / V-Capture 课堂工作区保留在侧栏 **V-Capture**

P1a 原生协作入口（三类身份接入既有媒体房间事件）仍未按 `04-roadmap.md` 验收，不因本工作台而宣称完成。

## 建议下一步

1. 在具备 Prisma / spectrum-bridge 的机器上接通 Formal Prisma 投影，替换“仅宿主 SPECTRUM 记录”。
2. 接通真实 V-ID 前继续拒绝把字符串当身份。
3. Phase 6 目前是本机候选 `candidate_local`，不是生产验收。
4. 再把 UNIVERSAL CONGRESS 会议与既有 LiveKit 媒体房间做显式关联。
5. Phase 5 目前是本机候选，不是生产放行，也不是 Native V-ID / Formal Prisma。界面已改为用户驱动的门禁流程，但仍不是生产验收。
6. 未标记 `isolation=aurum_vita` 的普通显示名主体不会被硬拦截。SPECTRUM 文件主体和合同 ID 若不是 Persona 主体，也不在该分类范围内。
