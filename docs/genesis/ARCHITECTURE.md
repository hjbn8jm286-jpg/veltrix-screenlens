# V-Lens Genesis 0.0.1 架构与复用

正式产品为 V-Lens，属于 Veltrix/VOS。原ClassroomLens仓库原址继续开发，防止路径、媒体依赖与用户数据因改名损坏。原有捕获能力归入逻辑模块 V-Capture；原生Swift物理拆包暂未执行，禁止宣称已完成二进制模块拆分。

| 层 | 本次真实接线 | 复用资产 |
|---|---|---|
| 协议 | `Genesis/protocol.py`，vlens/0.0.1，三类主体、事件序号/回复/幂等/限额/持久化 | Phase0 `Platform/vlens_control.py`身份和数据库保护 |
| 主持与调度 | `Genesis/run.py`，A/B/C结果驱动状态机，自动交接产物，暂停/恢复 | 既有hub队列与权限，不另建执行队列 |
| 外部Agent | `Genesis/hub_adapter.py` | collab delegate/run_task/native_session/隔离worktree/estop |
| 应用主体 | `Genesis/verification_app.py`独立进程、真实测试及本机握手 | Python标准库unittest；不冒充MedCore |
| V-Capture | 原Swift/移动端媒体源保持原址 | 音视频、字幕、录制、OCR、九画面、共享、批注；详见上一轮复用表 |
| VOS原生 | `Genesis/vos_adapter`，真实no_std libveltrix接口 | svc_register、IPC、cap、uptime；未启动验收 |
| Federation | 本轮代码审计与接口映射；尚未接入运行链 | Identity和Pulse实际模块；不使用reserved占位目录 |

会议发言属于数据，不增加工具权限；任务数据只能经现有hub授权执行。V-Lens participantID 与native_session、hub taskID、代码hash、测试回执关联；本机PID只能证明观察到某个进程，不是跨域身份认证。

产品要求的“一套系统”由版本化适配层连接，而不是把VOS内核、Federation、hub代码复制进应用。VOS消息头为48B；JSON正文只在宿主协议内使用。未来映射到VOS需有界SHM与真实鉴权，不能把宿主SQLite或Python进程描述成VOS服务。

原媒体回归、资产清单、恢复点继续参照 [转型审计](../vlens/README.md)。本轮不重新构建731MB媒体依赖，不替换已安装旧版，保证现有课堂能力仍可运行。
