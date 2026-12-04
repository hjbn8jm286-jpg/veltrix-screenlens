# 恢复点与回滚方案

## 已建立的恢复资产

- 源码提交：`fced4e46d22efe6f7807493e6e0a23dcb964597e`。
- 标签：`classroomlens-pre-vlens-20261204`。
- 原源码快照：`/Users/dangzihao/V-Lens-Recovery/20261204/source/`，166个文件。
- 完整 Git bundle：`/Users/dangzihao/V-Lens-Recovery/20261204/classroomlens-pre-vlens.bundle`，`git bundle verify`通过。
- 逐文件 SHA-256：`evidence/baseline-manifest.json`。创建快照后与原项目逐文件比对，差异0。
- 恢复演练：从独立bundle克隆到 `.../20261204/restore-check/`，166/166文件hash匹配，结果为 `evidence/restore-check.json`。
- 原未提交仓库元数据保留在：`/Users/dangzihao/V-Lens-Recovery/20261204/original-git-metadata/`。

原目录内Git出现系统读取超时/SIGBUS，故将新仓库元数据放到 `.../20261204/repository.git`，项目 `.git` 是标准 gitdir 指针，`core.worktree` 指回原项目。没有删除旧元数据。正常在原项目使用Git即可；搬迁项目时需同时迁移gitdir，或从bundle重新克隆。独立bundle不依赖这个绝对路径。

恢复点包括源码/图标/本地化/项目配置/测试/部署模板；不包括密钥、个人数据库、已录媒体、SDK、构建缓存和已安装应用。源代码恢复不能代替用户数据备份。

## 无破坏源码恢复

先检查当前工作树并保存新改动，在**不存在的新目录**克隆恢复副本，核验后再决定替换，避免`reset --hard`覆盖工作：

```sh
git clone /Users/dangzihao/V-Lens-Recovery/20261204/classroomlens-pre-vlens.bundle /tmp/classroomlens-restore-review
git -C /tmp/classroomlens-restore-review switch --detach classroomlens-pre-vlens-20261204
git -C /tmp/classroomlens-restore-review status --short
```

恢复后按manifest逐文件核对SHA-256；构建仍需相邻MedCore依赖。MedCore当前HEAD查询为`5126c4f`，但其索引读取超时，**本轮未成功证明其工作树干净或建立MedCore完整快照**，不能将上述bundle声称为整个跨仓库产品可离线复现包。发布前须补MedCore依赖快照与依赖缓存/锁定核验。

## 功能与数据库回退

1. 本轮新控制基础独立于现有客户端，未改会议数据库、协议、Bundle ID与安装版；因此停用/不启动它不影响原课堂功能。
2. 后续每个阶段用独立特性开关接入；停止新任务入队、取消运行任务并等待真实结束、保留审计后再关闭控制服务。不要仅关闭UI而放任执行器继续。
3. 控制数据库与原 `meetings.sqlite3` 分离；新增schema需版本及前置备份。SQLite运行中不能仅复制主文件而遗漏WAL，采用SQLite backup API或正常停服务后完整备份。
4. 用户记忆/任务不可为了降版直接删除。若旧版不认识新schema，保留新数据并启动旧版兼容库，不执行隐式降级写入。
5. 安装升级前保存上一版已签名应用和版本hash；原生真机升级要保留旧构建产物及签名适用性记录。当前安装版没有被本次审计替换。

## 发布前演练门禁

从bundle克隆新目录、manifest全匹配；使用锁定依赖构建；运行媒体/录制/OCR/多画面/知识/快捷键回归；在隔离控制库制造失败升级并回退；确认个人笔记和MedCore数据未改变。仅源码恢复演练通过不能宣称二进制/数据库全链路回滚已验收。
