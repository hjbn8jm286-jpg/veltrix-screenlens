# V-Lens Genesis 0.0.1

真实文字会议与任务执行的宿主适配实现。复用 `Platform.ControlStore` 身份/授权/事务及既有 Veltrix `collab.delegate/run_task` 的队列、会话续接、隔离工作树、审批和取消。没有新建模型代理或重写媒体引擎。

```sh
python3 -B -m Genesis.run start --run-dir .genesis-runs/my-meeting
python3 -B -m Genesis.run status --run-dir .genesis-runs/my-meeting
python3 -B -m Genesis.run resume --run-dir .genesis-runs/my-meeting
python3 -B -m Genesis.run stop --run-dir .genesis-runs/my-meeting
```

默认三个独立 DeepSeek Harness 原生会话，可用 `--agents` 选择现有协作适配器。每个主体有独立 ID、配置对象、工作区、原生会话及其记忆；配置引用现有适配器的模型选择，**本版不能按主体覆盖 DSH 的模型或凭据，实际模型名称未由驱动核验**。不要把三个会话称为三个不同供应商。

流程由实际模型输出驱动：A提出需求 → B实现 → C写独立测试并复核 → 若失败则B修复/C重验 → A确认。程序自动转送消息、限量复制代码并持久化会议事件，不要求人类手动转发。C若没有真实修改意见，不强行编造缺陷；没有经过修复分支的结果标记 `accepted_without_repair_path`，不会标Genesis强制验收通过。

“Genesis Verification Service”是独立进程的软件应用主体，经本机管道challenge握手入会，实际运行固定unittest命令并提交回执。它不是MedCore、桌面GUI或VOS原生运行证明。

## 权限与限额

- 新会议最多10个Agent轮次，串行运行；最多2轮修复，每次240秒，不自动重试/切换供应商。
- 复用hub现有审批；`awaiting_approval`持久化并停止调度。用户审批后resume同一任务，不重复创建。该程序不会调用审批函数或修改policy。
- 最多24个文本产物/512KiB；单文件64KiB；每轮验证45秒、日志256KiB；会议事件数量/总字节有硬限制。hub原始日志由既有运行时管理，驱动只保留有界副本。
- `stop`写停止标记、撤销本地发布并取消当前hub任务；本机验证进程检查停止标记。已完成任务不会重跑来伪装成功。
- 运行目录含会话token，权限0700/0600并被Git忽略。不要分享 `state.json` 或数据库。可分享脱敏 `report.json`、diff、测试回执及选定源码。
- 这是可信同用户本机执行环境，**不是隔离恶意代码的安全沙箱**。文件复制路径与类型检查不能限制Agent进程读取系统其他文件；既有hub也明确相同限制。只运行授权的开发任务。

## 平台边界

macOS是当前执行宿主；`vos_adapter/`只包含真实VOS SDK适配源与类型检查，不代表已在VOS启动。详见 [VOS接口与验证](../docs/genesis/VOS_INTEGRATION.md)。原ClassroomLens应用继续保留，未改Bundle ID/个人数据；本阶段以文字闭环优先，不把原会议UI重命名当成原生迁移。

## 显式恢复与审查

超时或无最终结果时先查实际 hub 任务和原始日志。确认失败后，可执行 `python3 -B -m Genesis.run recover --run-dir <目录> --reason '<已核验的原因>'` 续接原生会话；失败记录保留，新任务仍经过原有审批，不自动重跑不确定状态。

功能通过但没有真实修复分支时，可以运行 `audit-resources --run-dir <目录>`，让原独立审查者检查用户要求的有界缓存约束。只有发现真实失败、实现代码修改且复测通过，才计入修复验收。

分享证据使用 `python3 -B -m Genesis.export <私有运行目录> <新的公开证据目录>`；它拒绝覆盖已有证据，检查令牌并生成文件哈希清单。回执只说明实际观察到的执行，不证明恶意代码隔离或 VOS 原生运行。
