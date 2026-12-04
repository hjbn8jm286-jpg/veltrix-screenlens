# V-Lens Genesis 0.0.1 · VOS 原生集成接口

2026-12-04，只读审计现有 VOS 源码后，在 V-Lens 仓库新增适配源代码。没有修改 VOS 内核、原工作树、启动磁盘或现有服务；没有启动虚拟机。

## 核验对象与能力边界

- `Veltrix-Native` HEAD `835b6bd`：Foundation 0.0.5。
- `Veltrix-Native-net01` HEAD `f91449f`：Network Foundation 0.1.0；本适配器以该工作树的真实 SDK 签名做类型检查。
- `Veltrix-Native-vmail-awk` HEAD `00b34c8`：已集成 V-Mail 的工作树。
- 四个被审计 VOS/V-Mail 工作树根目录没有 `AGENTS.md`；本轮遵守主控的只读、低磁盘与不改内核约束。

以下路径相对 `Veltrix-Native-net01`：

| 能力 | 已有接口与实现 | V-Lens 接法 |
|---|---|---|
| 服务注册/发现 | `userspace/libveltrix/src/lib.rs`：`svc_register`、`svc_lookup`、`wait_for_service` | 注册 `veltrix.vlens`；不新增系统调用 |
| IPC | `ep_create`、`ipc_call/recv/reply`；`crates/abi/src/lib.rs::IpcMsg` | 固定48字节inline；应用私有tag；不占内核opcode |
| 调用者身份 | Nexus在接收时填写 `sender_pid/sender_tid` | 后续主体绑定使用内核元数据，不能相信正文自报PID；PID不是Federation身份 |
| 权限 | `cap_derive/cap_close`、`RIGHT_SVC_REGISTER/LOOKUP`、`RIGHT_PROC_MANAGE` | 按需授予，禁止Agent取得`RIGHT_ALL` |
| 生命周期 | `proc_spawn_shm/proc_wait/proc_kill`；`v_init`从`/bin/*`加载ELF | 复用用户态监督器，最多3次重启；需要实际进程管理cap才能强停 |
| SHM | `shm_create/map/unmap/info` | 后续大消息传输；当前适配器明确不接收SHM或转移cap |
| 持久化 | `vfs_create/read_shm/write_shm/sync` | 后续采用有界事件块；当前VFS单文件256KiB、32个FD，不能直接移植无界SQLite日志 |
| 审计 | `syslog`、`svc_log` | 只写元数据，有限频；不能把API密钥、模型上下文写入系统日志 |
| 网络 | `net_sock_*`、`net_tcp_*`、`net_udp_*` | 现有socket层可复用；12 sockets、每PID4、TCP队列4，需有界缓冲 |
| V-Mail | `vmail_register_box/auth_box/send_envelope/list/read_envelope/delete` | 复用本机密封投递，不重造邮件；不能将其等同于安全公网Agent传输 |

V-Mail的TLS/Federation/SMTP/HPKE-MLS预留模式仍返回 `E_NOSYS`；明文UDP/TCP实验仅允许 `VMSYNTH1` 合成帧。真实会议正文、Agent提示、任务或密钥不能借该测试通道发送。`svc_vfs` 的 `/data/vmail/*` ACL绑定V-Mail服务owner PID，V-Lens不得占用该私有路径。

## 已写的原生适配代码

目录：`Genesis/vos_adapter/`。

- `protocol.rs`：真正的 `no_std` 协议实现，版本0.0.1，5项宿主协议测试。
- `svc_vlens.rs`：真正使用 `libveltrix` 系统调用的EL0服务源代码；注册服务、接收IPC、响应状态，运行时没有Python依赖。
- `u_vlens_probe.rs`：VOS内的真实IPC探针源代码；目前仅编译检查，尚未在VOS运行。
- `check.py`：使用现有Rust目标检查协议和真实SDK签名，临时产物自动清理；不下载工具、不链接内核、不启动虚拟机。
- `protocol-Cargo.toml`：后续放入VOS用户态工作区的协议crate manifest。

当前只读服务没有Agent、模型、会议调度或代码执行能力，也不返回伪造Agent数量。它是VOS深度集成的第一块真实源代码，**不是已完成的VOS原生V-Lens产品**。

## IPC 0.0.1

`IpcMsg.tag = 0x564c454e53000001`，只属于`veltrix.vlens`端点；`IpcMsg.len = 48`。字节布局采用小端整数：

| 偏移 | 长度 | 内容 |
|---|---|---|
| 0 | 4 | ASCII `VLNS` |
| 4 | 3 | major/minor/patch = 0/0/1 |
| 7 | 1 | 请求0，响应1 |
| 8 | 8 | request ID，响应原样关联 |
| 16 | 4 | 应用私有opcode：HELLO1、CAPS2、STATUS3、STOP4 |
| 20 | 4 | 响应状态；请求必须0 |
| 24 | 24 | 响应数据；请求必须全0 |

HELLO/CAPS响应的前8字节是能力位：HELLO1、STATUS2、QUERY4。STATUS返回系统uptime毫秒与本服务累计有效请求数，其余保留0。未知opcode返回`E_NOSYS`，错误长度/版本/flags/多余数据返回`E_INVAL`；响应不能作为请求重放。只接收`ipc_call`，不执行无reply能力的单向消息；任何输入转移cap都会关闭并拒绝。

**STOP默认返回`E_PERM`。** 当前VOS启动ABI没有向服务传递可信管理员主体映射，不能让任意拥有lookup权限的程序停止服务。这个版本不宣告STOP能力；真实紧急强停继续由受授权监督器使用现成`proc_kill`。后续需先建立管理员主体→内核能力的可信绑定，再开放STOP，不可仅靠自报`sender_id`。

## 精确用户态集成步骤（本轮未执行）

在已核验、容量足够的VOS开发分支中审阅并应用以下改动；不改变内核crate：

1. 建立 `userspace/vlens-protocol/src/`，把 `protocol-Cargo.toml` 复制为 `userspace/vlens-protocol/Cargo.toml`，把 `protocol.rs` 复制为 `userspace/vlens-protocol/src/lib.rs`。
2. `userspace/Cargo.toml` 的 `[workspace].members` 添加 `"vlens-protocol"`。
3. 将 `svc_vlens.rs`、`u_vlens_probe.rs` 复制到 `userspace/apps/src/`。在 `userspace/apps/Cargo.toml` 的已有 `[dependencies]` 内追加：

   ```toml
   vlens-vos-protocol = { path = "../vlens-protocol" }
   ```

   同一文件尾部追加：

   ```toml
   [[bin]]
   name = "svc_vlens"
   path = "src/svc_vlens.rs"

   [[bin]]
   name = "u_vlens_probe"
   path = "src/u_vlens_probe.rs"
   ```

4. 在 `userspace/apps/src/v_init.rs` 当前启动索引0/1/2之后，先确认索引3仍空，再添加：

   ```rust
   st.svcs[3].set("svc_vlens", "/bin/svc_vlens",
       SPAWN_GRANT_SVC_REGISTER | SPAWN_GRANT_SVC_LOOKUP);
   st.start_service(3);
   ```

   现有`MAX_MANAGED=6`，无需扩大表、修改内核；不要覆盖其他并行任务新增的服务。确认Nexus16服务上限还有余量。
5. `scripts/mkbootfs.py` 的 `ext_bins` 添加 `"svc_vlens"` 与 `"u_vlens_probe"`；`/boot/config.txt` 的服务清单追加`svc_vlens`。实际启动由上述`v_init`决定，不能只改文字清单。
6. 容量恢复后，先在`userspace/`以现有构建设置编译这两个bin与修改后的`v_init`，再使用项目既有隔离磁盘构建/启动路径；不覆盖正在使用的磁盘或宿主启动分区。本轮不运行这些构建。
7. VOS shell运行 `services` 核对真实owner PID，再 `run /bin/u_vlens_probe`。必须记录探针实际退出0与`[vlens-probe] PASS...`；没有该实际日志即未验收。另需运行非法cap、重启、满服务表、授权监督器停止和错误消息压力测试。

## 可复现的轻量检查

```sh
PYTHONDONTWRITEBYTECODE=1 python3 Genesis/vos_adapter/check.py \
  --vos-root /Users/dangzihao/Documents/ChatGPT/Veltrix-Native-net01
```

本机已有`aarch64-unknown-none`，无需下载。该检查编译原有ABI/SDK的metadata和两份新源代码，不复制仓库；临时产物约1.3MB并自动清理。检查结果保存在同目录 `validation.txt`。

宿主协议测试和AArch64 metadata编译可以证明语法、目标平台类型及SDK签名兼容，**不能证明ELF链接、VOS真实加载、运行时IPC、安全隔离或原生Agent闭环**。这些项目保持未验收。
