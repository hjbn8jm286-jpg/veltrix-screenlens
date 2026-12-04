# 现有工程审计

审计日期：2026-12-04。范围为恢复基线中的全部 166 个版本化候选文件（约 4.26 MB）、原生入口及关键实现、依赖清单、现存测试。静态审计不等于完整安全认证或所有设备实测。个人数据库、密钥与录制文件不在源码审计输入中。

## 架构现状

| 层 | 已确认实现 | 证据 |
|---|---|---|
| Mac 原生客户端 | SwiftUI/AppKit，摄像头、处理、OCR、批注、工作区 | `Sources/ClassroomLens/App.swift`、`DualClassroomView.swift` |
| iOS/iPadOS | SwiftUI、AVFoundation、PencilKit；发射及接收；最低 iOS 17 | `Companion/`、Xcode project |
| Android | Java 相机/TLS、Kotlin LiveKit 会议；minSdk 26，target/compile 35 | `Android/app/build.gradle`、`MainActivity.java`、`MeetingActivity.kt` |
| Apple 附近链路 | Multipeer 发现，TLS 配对视频通道、H.264、发送背压 | `NearbyLink.swift`、`NearbyVideoChannel.swift`、`LiveVideoCodec.swift` |
| 远程媒体 | LiveKit 上/下行分房、独立音视频轨、adaptiveStream/dynacast | `MeetingSession.swift` |
| 会议服务 | Python/aiohttp、SQLite WAL、邀请码、角色、限流、出勤、录制与字幕 | `MeetingService/service.py`、`recorder.py` |
| 知识与笔记 | 本机 MedCoreCore 包、公私资源读取/变更观察、OCR、导入导出 | `MedCoreLibrary*.swift`、`ClassroomLearning.swift`、`NoteCodec.swift` |
| AI | Keychain 凭据、两套可选配置、文本讲解/校对、缓存与请求门禁 | `AIModelProfiles.swift`、`AIRequestGate.swift`、`Companion/MobileAI.swift` |

Mac Swift Package 最低 macOS 14，直接依赖相邻 `../MedCore` 和 LiveKit Swift 2.19.0。Android LiveKit 2.30.0。Python 包有版本固定；依赖版本存在不代表已完成漏洞审计。当前本机编译器为 Swift 6.4.2，历史构建结果不能替代当前重建。

## 可见能力与真实缺口

- 最新帧邮箱将待处理帧控制为一帧，`ReadyFrameWorker` 在发送许可到来时恢复；这是复用重点，不改成无界 FIFO。
- 默认四画面、最多九画面、来源同步和防环已经存在。九路 UI 存在不等于九路高负载 P95 延迟达标。
- `LectureRecorder` 有统一时间轴、独立音轨、工作区录制。独立音轨不等于一个麦克风能自动分离老师与用户。
- 字幕有接收端麦克风、发射端麦克风、录制转录等路径。远程 LiveKit 音轨独立；附近链路的 `CaptionAudio.pack` 把 PCM 附在视频包上，视频阻塞时不能保证字幕声音连续。这是转型前应明确的性能债务。
- OCR、图像批注和场景预设已有实现。场景预设不是 Agent 长期记忆；批注不是多人同步白板；历史清晰帧补全不是真实重建被遮挡的当前内容。
- `AIModelProfiles` 固定 original/paul 两槽；`AIRequestGate` 防抖、并发合并和十分钟缓存。没有独立 Agent 身份、会话调度、工具权限、成本台账或交叉验收。
- `ApplicationHub` 扫描/排序/启动已安装应用。打开应用不代表该应用以主体身份参会；没有握手、心跳、能力协议和执行回执。
- 服务端成员的 `role` 是 admin/camera/listener；未建 human/agent/application 类型，也没有跨组织隔离与执行授权。

## 风险与优先级

| 等级 | 发现 | 处理 |
|---|---|---|
| P0 | 原仓库无提交；文件提供器目录内 Git 操作发生 SIGBUS | 已建立外置 Git 存储、完整恢复 bundle；详见回滚文档 |
| P0 | 新增自主执行若复用参会权限，会把聊天变成命令授权 | 执行器独立授权；缺明确 grant 时拒绝 |
| P0 | 公私知识被纳入共享记忆可能越权 | 用户私库与组织共享记忆分离；授权导出才进入会议 |
| P1 | `App.swift` 聚合 Camera/处理/UI；移动端直接引用多份 Mac 文件 | 先包接口，逐步拆分；禁止一次性搬家重写 |
| P1 | `Shared/NearbyLink.swift` 与 Mac 同名文件内容相同 | 后续单源化并保留协议回归，不重新设计传输 |
| P1 | 部分编解码、MetalFX 同步等待 | 按阶段测耗时，避免 AI 工作压入媒体队列 |
| P1 | README 最新版仍写 0.23，构建脚本已为 1.0.2(42) | 新审计索引成为当前工程说明；保留旧文档作历史 |
| P1 | MedCore 是可变的相邻工作区依赖 | 发布前记录具体 MedCore 提交及工作树差异；本轮不修改它 |
| P1 | 生产扩容、TURN/TLS、组织强认证、插件签名尚无本轮证明 | 不宣称企业可生产使用，列入阶段门禁 |

## 本轮验证

`Checks/meeting_integration.py` 实际启动隔离的 LiveKit 及现有 broker，退出码 0，六组 PASS：上下行音视频、暂停视频时音频与字幕继续、邀请码与重连、MP4/独立录音与撤权、移除/出勤、入会限流。日志摘要在 `evidence/meeting-regression.txt`。

测试没有使用个人课堂、没有外地网络、没有真实摄像头，也没有 AI Agent。物理设备的单/双/九路延迟、长时间稳定性及完整 Swift 测试以本轮最终证据为准，未测项不得引用历史对话作为当前通过证明。

全量 Swift 测试尝试在独立 scratch 目录重新解析/下载依赖，需要约731 MB二进制包；本轮在下载阶段主动取消（退出130），尚未进入编译或测试，不计通过也不计功能测试失败。本轮未修改原生源码，采用已有Python会议集成实跑验证媒体服务，完整原生重建与设备验收保持未完成。
