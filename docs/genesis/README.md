# V-Lens Genesis 0.0.1 工程交付索引

这是原 ClassroomLens 仓库中的增量工程，不是重制界面，也不是 VOS 启动成功的声明。

- [现有工程审计与复用](../vlens/README.md)：原 Swift、媒体与恢复节点。
- [生态审计](ECOSYSTEM_AUDIT.md)：VOS/V-Mail/Federation/Bridge 的真实实现和缺口。
- [总体架构](ARCHITECTURE.md)：宿主协议、真实 Agent 调度、独立应用主体、V-Capture。
- [VOS 深度接口](VOS_INTEGRATION.md)：真实 SDK 适配与编译证据，尚未启动。
- [真实端到端验收](END_TO_END.md)：执行任务、修复、测试、历史失败和权限缺陷。
- [运行入口](../../Genesis/README.md)。

## 后续实施顺序

1. 将当前命令行会议接入原生 Swift 会议信息流；保留当前媒体引擎和原有课堂入口。增加每主体模型配置、配额界面、停止和审批状态；不把配置引用描述成独立模型覆盖已完成。
2. 接入 Federation 的真实 Identity 和经认证的 Pulse 传输，并保持执行入口走 hub 权限。验证跨进程身份、重连、事件重放和任务幂等。保留文本优先；语音/多媒体 Agent 发言后续接线。
3. 在 VOS 用户态链接和启动 svc_vlens/u_vlens_probe；验证真实 IPC、调用者授权、有界 SHM 与资源释放。此阶段才可验收 VOS 原生运行，禁止修改内核来绕过缺失接口。
4. 将 V-Capture 逐模块物理拆包，每一步运行原媒体回归；真实桌面应用注册接入，并提供可扩展插件生命周期、共享/独立记忆访问控制及组织级成本计量。

## 回滚

转型前 ClassroomLens：`classroomlens-pre-vlens-20261204`（fced4e46）；本轮前：`vlens-pre-genesis-20261204`（dd31da6）。Git 实际目录为 `/Users/dangzihao/V-Lens-Recovery/20261204/repository.git`，原元数据与恢复 bundle 同目录保留。

本轮没有替换已安装应用、修改媒体源码、VOS 内核或全局 hub 策略。回退新增功能时先停止运行中的 Genesis 任务，再在独立 checkout 检出上述恢复标签；核对差异后决定切换。不要使用硬重置覆盖其他人的未提交改动。私有 `.genesis-runs/` 含令牌，不进入交付包；已委派 hub 工作树按现有中心生命周期管理。
