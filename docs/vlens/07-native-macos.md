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
- V-Lens 现在只面向原生 macOS 应用。产品路径不再探测或依赖 VOS / QEMU guest。
- `native_vid` 仅在本机 V-ID 服务完成 challenge / attest / verify 且服务仍可达时为 true。密钥优先写入 macOS Keychain；Keychain 失败时如实记录 storage。
- `media_multi_track=LOCAL_READY` 仅在本机 MeetingService / LiveKit 房间完成真实 audio、video、screen 多轨收发后成立。远程 LiveKit 需用户配置，未配置时保持 `not_configured`。
- `bridge_cross_system=LOCAL_READY` 仅在本机两个桥接进程完成 Ed25519 配对和签名事件同步后成立。这不是跨机器放行。
- Phase 5 本机验收：`phase5_started=true`。只有 `phase_acceptance.json` 记录全部 Phase 5 门禁通过，且指纹对应当前 `phase5.py` / `phase6.py` / 宿主代码时，`phase5_status=accepted_local`。否则保持 `candidate_local`。
- Phase 6 本机验收：同样规则得到 `phase6_status=accepted_local`。多元认知保留异议，不强制共识；决策复审用哈希链回原始决议且不覆盖原文，关闭后可再次核验，篡改决议正文或链接哈希会被拒绝；授权共享认知要求显式 `owner_grant` 与范围，撤销后拒绝读取，并拒绝复制私钥。这不是生产放行。
- `production_clearance` 仍为 false。它不由 Phase 5/6 本机验收单独打开。当前仍要求 `live_market=0` 之外的生产条件：Formal Prisma 正式接入、`formal_veritas`、以及用户配置的远程端点。本机验收不会改写这些标志。
- Opera 会议交接已接到本机 MeetingService：仅 `relation_state=Active` 且 `vita_auto=0` 可签发短时 `temp_auth` 和用户勾选的最小会议授权。`Paused` 返回 `E_BUSY`，`isolation=aurum_vita` 被拒绝。离开或撤销会立即作废 `temp_auth`、会议授权和对应会议会话。
- 媒体多轨 `PARTIAL`
- Bridge 探测读取本机 `127.0.0.1:7792` 与 `7793`。节点未启动时为 `not_started`，节点已起但本库尚未核验时为 `unverified`，双进程配对和签名事件同步完成后为 `LOCAL_READY`。远程 WAN 节点保持 `awaiting_user_config`，不把本机桥接写成跨机器放行。
- Formal Prisma / spectrum-bridge / lumen-congress 按发现路径探测；缺失则显示 BLOCKED 和 missing 列表，不伪造投影。测试覆盖合同校验和缺失诊断。
- 外部资源账本已从本仓库删除，界面不再显示该项
- PrismaCompat 仍只用于 Phase 0–1 快照，标记 `PRISMA_COMPAT_ADAPTER_NOT_FORMAL_INTEGRATION`
- `formal_veritas=false`
- 原 ClassroomLens / V-Capture 课堂工作区保留在侧栏 **V-Capture**

P1a 原生协作入口（三类身份接入既有媒体房间事件）仍未按 `04-roadmap.md` 验收，不因本工作台而宣称完成。

## 建议下一步

1. 在具备 Prisma / spectrum-bridge 的机器上接通 Formal Prisma 投影，替换“仅宿主 SPECTRUM 记录”。
2. 接通真实 V-ID 前继续拒绝把字符串当身份。
3. Phase 6 本机验收通过后状态为 `accepted_local`，仍不是生产放行。
4. 再把 UNIVERSAL CONGRESS 会议与既有 LiveKit 媒体房间做显式关联。
5. Phase 5 本机验收通过后状态为 `accepted_local`。它仍不是生产放行，也不是 Formal Prisma。界面继续走用户驱动的门禁，调用能力前需要一条未撤销、未过期的显式能力授予。
6. 未标记 `isolation=aurum_vita` 的普通显示名主体不会被硬拦截。SPECTRUM 文件主体和合同 ID 若不是 Persona 主体，也不在该分类范围内。
