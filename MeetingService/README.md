# 课堂扩屏 1.0 远程课堂

## 开课前自检

在 Mac 上双击本目录的 `check.command`。已打包的应用可在访达中右击应用，选择“显示包内容”，打开 `Contents/Resources/MeetingService`。首次使用会安装会议依赖，已安装且版本符合时可离线自检。需要 Python 3.9 至 3.12，可通过环境变量 `MEETING_PYTHON` 指定。若原虚拟环境解释器失效，会将旧环境移至同目录的 previous 开头的备份目录。

自检使用合成音视频和临时会议，验证双路传输、字幕与音频、重连、录制解码、撤权、限流。不会开启摄像头或麦克风。看到 `6/6 OK` 即通过。仅保存检查摘要，终端会显示文件位置。请勿同时运行多个自检。自检不验证外网连通性。正常主持仍使用 `local.command`。

## 在 Mac 上试用

打开「课堂扩屏 → 远程课堂 → 创建课堂」，选择「启动本机会议服务」。首次启动会安装 Python 依赖和经过 SHA-256 校验的 LiveKit Server 1.13.11。保留终端窗口，使用默认地址 http://127.0.0.1:7888，填写显示姓名后创建课堂。本机主持凭据由应用读取。另开一个客户端即可用单次邀请码入会。服务需要 Python 3.9–3.12。自动下载适用于 Apple Silicon macOS 15 及以上，也可通过 LIVEKIT_BINARY 选择已安装的同版本可执行文件。

同一 Wi-Fi 的手机和平板请选择「启动局域网会议服务」。主持地址会切换到 7898，分享邀请会附带这台 Mac 的 HTTPS 局域网地址。首次连接时，用隔空投送或 USB 将「在访达中显示手机信任证书」里的 **ClassroomLens-CA.crt** 交给你自己的设备。iOS/iPadOS 在设置安装该描述文件，再到「通用 → 关于本机 → 证书信任设置」启用它。Android 在安全设置中安装 CA 证书。Android 仅对 .local 域名接受用户信任的 CA。使用邀请附带的 Mac 主机名，两端须能解析局域网 mDNS。请只传 .crt。Mac 需要允许 7899/TCP、7891/TCP 和 7892/UDP 入站。如学校 Wi-Fi 隔离客户端，可改用下方的 HTTPS 部署方式。结束服务在启动它的终端按 Control-C。

## 使用

- 在 Mac 邀请旁听者或移动机位。邀请码十分钟内可用一次。需要多位成员时逐一生成新码。旁听者不能分发新邀请。
- 在 Mac 勾选要直播的画面，最多九路。移动机位通过独立上行传入 Mac。主持人把它接入本地画面，再勾选对应画面即可转给全班。主持人可开启自己的麦克风，也可在成员菜单中转播一个机位的声音。
- 手机用机位邀请加入后，可以分别开启相机和麦克风，同时接收课堂下行。旁听邀请仅授予下行。成员可举手、聊天。主持人开启课堂实时字幕后，旁听端显示同一份字幕。
- 主持人在成员菜单分别授予或撤销课堂录像、仅录音两项权限。录音或录像由服务端完成。停止后可在课堂中导出 MP4 或 Ogg。撤销权限、移出成员或结束课堂会停止相关录制。该权限覆盖应用的会议录制功能。操作系统截图、外部录屏由设备系统管理。
- 网络指示显示媒体连接质量和控制 API 往返耗时。WebRTC 音轨与视频轨独立传输，字幕使用独立 WebSocket 并通过状态接口补上最新文本。视频使用自适应订阅和关键帧请求；重连后的实际恢复时间随网络及编码器变化。

## Linux 公网部署

需要 Linux 主机、Docker Compose、指向该主机的域名和公网 IPv4。当前配置为单主机部署。以下命令在解压后的 MeetingService 目录中执行，替换示例域名和地址。

```sh
python3 configure.py private --domain class.example.edu --public-ip 203.0.113.10
docker compose --env-file private/.env config --quiet
docker compose --env-file private/.env up -d --build
```

开放 80/TCP、443/TCP 供 Caddy 签发证书和接入 HTTPS/WSS。媒体使用 7882/UDP，备用 7881/TCP；TURN 使用 3478/UDP，默认中继端口范围为 30000–40000/UDP。7880、7888 仅绑定回环。官方 SFU 的 ICE/TURN 请根据运营商和校园网络实测；仅允许 443/TCP 的网络还需要另行配置 TURN/TLS。部署不会自动更改系统防火墙。

Mac 输入 https://class.example.edu，创建时使用部署主机 private/credentials.json 中的 host 凭据，仅通过可信渠道交给主持人。所有参与者使用同一 HTTPS 域名和各自的邀请码。Docker 编译时下载固定版本的 Python 依赖。媒体由独立 SFU 进程转发；每个录制任务在独立进程编码，整台主机最多同时四个录制任务。节点容量还需按实际 CPU、出口带宽及同时在线人数压测。

## 数据、出勤和备份

本机数据位于 ~/Library/Application Support/ClassroomLens/MeetingService，局域网模式为同级 MeetingService-LAN，部署版位于 private/state。meetings.sqlite3 保存角色、出入时间、聊天和管理操作，recordings 保存已完成的文件。本机和部署版共用服务代码。备份时先正常停止服务，再连同数据库、私有配置与录制目录一起备份。不要分发 private 或 Application Support 中的私有配置。

```sh
python3 attendance.py private/state/meetings.sqlite3 > attendance.csv
```

出勤表按 SFU 实际连接记录显示 UTC 起止时间和秒数。机位上行和旁听下行各有一行，二者的重叠时间不可相加作为听课时长。显示姓名由参与者填写，审计中另有稳定的成员 ID。管理操作在 SQLite 的 events 表，录像只包含主持人发布到下行的内容。
