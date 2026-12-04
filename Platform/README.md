# V-Lens 协作控制基础 · Phase 0

这是本地可信适配器使用的 Python 3.9+ 标准库模块，没有网络监听、模型调用、终端执行、原生 UI 或应用身份握手。**它不是已完成的三 Agent 会议产品。**

运行逻辑测试：

```sh
python3 -m unittest Platform.test_vlens_control -v
```

测试在临时 SQLite 库使用合成身份检验权限和事务，绝不算真实 Agent/应用参会。

`ControlStore` 提供：创建独立房间；注册 human/agent/application 与单独 role/capabilities；令牌哈希和过期；撤销；任务分配、领取、证据提交、非作者复核；幂等请求；并发调用次数预算；私有/房间记忆；持久审计。

任务状态是 `assigned → running → submitted → reviewed / changes_requested`。`reviewed` 仅表示另一成员评阅了声明，**不表示实际执行验证通过**。所有查询及证据的 `execution_verified` 固定为 false，直至后续接入真实执行器、产物验证和可信回执。`changes_requested` 当前为终态，修订需新建任务。

边界：

- 本机调用者本身必须可信；token持有人代表主体，不防数据库所有者或恶意本机代码冒充。不能直接包成无认证公网API。
- 只隔离房间；组织身份、稳定跨会话主体、会话轮换、任务租约/取消及失联恢复待实现。
- 调用数预算不是token/金额账单；reserve仅预留，不实际调用模型、不自动退款。
- 审计当前记录成功状态变更，尚无拒绝事件持久记录、分页、保留/导出和防篡改证明。
- 记忆是访问隔离的键值存储，尚无来源引用、版本历史、向量检索、撤销共享与保留策略。
- 控制库必须独立，不使用原会议或MedCore数据库。不要把API密钥、真实会话token或个人笔记写入审计字段。

下一步应按 [真实验收合同](../docs/vlens/05-acceptance.md) 接上真实服务与原生会议入口，再逐项验收。既有媒体服务没有导入本模块，因此新增控制逻辑不会介入原画面/字幕线程。
