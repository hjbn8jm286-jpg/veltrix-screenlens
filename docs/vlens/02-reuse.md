# 技术复用与模块化清单

原则：先在现有实现外增加边界，验证调用不变，再迁移物理目录。模块名是目标边界，不表示本轮已搬迁。

| 目标能力 | 现有资产 | 迁移规则 |
|---|---|---|
| MediaCore | Camera、LiveVideoCodec、LatestFrameWorker、DisplayGeometry | 保留设备协商/方向/时间戳；输出只读帧与元数据 |
| NearbyTransport | NearbyLink、NearbyVideoChannel、AndroidReceiver | 保留发现、配对及背压；同源只编码/采集一次 |
| MeetingMedia | MeetingSession、MeetingService、LiveKit | 继续使用既有 up/down 和独立音轨；新增 Agent 控制不经媒体队列 |
| CaptureArchive | MediaRecorder、LectureRecorder、recorder.py | 保留录制格式与 timeline；录屏许可独立于工具许可 |
| CaptionStream | LiveCaptions、CaptionAudio、MobileSpeech | 共享一份带序号字幕，保留来源/语言/修订标记；直连音频独立化另立任务 |
| VisualKnowledge | LiveTextImage、Camera OCR、批注/PencilOverlay、SceneMemory | 保留原图、变换与来源；历史补全和 OCR 不是权威事实 |
| Workspace | ScreenWall、WorkspaceDivider、FloatingClassroomNotes、NativeCommands | 保留九画面、来源同步、键鼠和系统快捷键 |
| NoteDocuments | NoteCodec、OfficeDocumentCodec、StructuredNoteImport、分享/AirDrop | 保留格式兼容；不自动将用户文件交给模型 |
| ClassroomPlugin | ClassroomLearning、MedCoreLibrary、MedCoreLibraryUpdates、MobileMedCore | 将教学提示词/题库/错题联动作为可关闭插件；存量笔记继续可读 |
| ProviderTransport | AIModelProfiles、AIRequestGate、AIKeyStore/MobileAIKey | 复用安全输入与请求门禁；扩展 profiles 数组需带旧两槽迁移 |
| ApplicationDiscovery | ApplicationHub、移动端应用 URL 入口 | 保留启动入口；新建受控注册/握手适配器，不把“打开成功”当任务完成 |
| MeetingGovernance | Meetings.member/invite/remove/audit/limit | 保留兼容 API；新增组织/主体身份/任务策略独立版本化 |

## 兼容性合同

1. 默认启动仍能使用原课堂能力。品牌暂定不改变 Bundle ID、Keychain service/account、URL scheme、Bonjour service、存储路径。
2. 当前 `SLV1`/附近传输与 `/v1/` 会议客户端保持兼容；新控制 API 使用独立命名空间/版本，不让旧客户端误解消息。
3. 读帧的 OCR/Agent/屏幕共享只能订阅帧引用或限频副本，不拖住采集，也不能无限持有高分辨率帧。
4. 课堂插件停用后，已保存笔记、录制、批注和 MedCore 资源仍由原应用访问；停用不删除数据。
5. 私人 MedCore 数据不自动复制到企业组织。共享必须有明确资源范围和撤销方式。
6. 第一次拆模块以前固定相关测试；每次迁移同时检查 Mac Package 与 Companion PBX 文件引用，避免 Mac 可编译但移动端缺文件。

## 不重复造轮子的边界

媒体复用现有 LiveKit/VideoToolbox；本机执行可适配已有 Veltrix 受控任务与审批通道；模型接入复用可验证的服务适配器。每个外部系统的可用性与授权都必须实测。Veltrix 的现成记忆/任务接口可作为可选适配器，但 V-Lens 协议不能依赖用户这台 Mac 的固定路径，不能把共享记忆全文自动送到会议。
