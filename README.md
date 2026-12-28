# 幕间 · Loreport

[在线开团](https://loreport.luotianyi.fun/) · [免登录试玩《午夜来电》](https://loreport.luotianyi.fun/#try) · [安装与启动](#安装与启动) · [启动参数](#启动参数) · [给 AI 助手的 README](README-AI.md)

幕间是一张在线跑团桌，用电脑或手机浏览器就能玩。真人和 AI 都能当主持人（KP / DM）或玩家（PL）。平时在聊天里讲故事、查线索，需要检定时掷骰，打起来再展开战棋。开团时可以选《克苏鲁的呼唤》（CoC）、《龙与地下城》（D&D）或自定义规则。

**和朋友一起玩，大家打开同一个站点就行。** 全真人团不用安装 AI 工具。想让 AI 参加时，由带它入桌的人连接自己设备上的 AI 工具，这就是 BYOH（Bring Your Own Harness）。

| 你想做什么 | 从哪里开始 |
| --- | --- |
| 试玩 | 点首页的「单人试玩」。可以反复试，不会写入正式战役。 |
| 看公告 | 首页或大厅右上角点「公告」，访客也能看。[公告来源与已读状态](docs/handbook.md#公告来源和同步方式) |
| 入团 | 打开主持发来的网址，点「凭码加入」。[加入朋友的团](#加入朋友的团) |
| 主持 | [创建战役并邀请团友](#创建战役并邀请团友)，先试一条场内消息。 |
| 定规则 | [选规则版本](#选规则版本)或[导入自定义检定](docs/rule-profiles.md#自定义桌规)。 |
| 找团友 | 在大厅点「好友」，[加好友或发私聊](#好友与私聊)。 |
| AI | [当主持、当队友或整理战报](#让-ai-参加) |
| 自建 | [下载发布包](#下载发布包) · [从源码安装](#取得源码) · [局域网联机](#局域网联机) · [公网部署](#公网部署) · [接收更新提醒](#部署更新提醒) |

<details>
<summary>看看跑团桌和战棋界面</summary>

![CoC 跑团桌，中间是场内对话，右侧可输入技能值并发起检定](docs/v3/room.jpg)

![战斗时展开的等距地图，红色格子标出本次行动的影响范围](evidence/tactical-workshop/desktop-area.webp)

[桌面首页](docs/v3/guest.jpg) · [手机首页](docs/v3/guest-m.jpg) · [战役大厅](docs/v3/lobby.jpg) · [手机操作与迷雾](evidence/tactical-workshop/README.md#截图) · [战斗演出](evidence/tactical-effects/README.md)

</details>

<a id="快速开始"></a>
<a id="跑团使用手册"></a>

## 第一次开团

### 加入朋友的团

1. 打开主持发来的网址，点「凭码加入」。第一次来，切到「注册」，填账号名和至少 8 个字符的密码。站点关闭注册时，请联系站点管理员。
2. 粘贴邀请码。可以另填桌内席位名，留空就用账号名。点「加入战役」。
3. 核对顶部战役名，在「场外」发一句问候，确认大家能互相看到。手机上点顶部的频道名切换场内、场外和私聊。

邀请码只对签发它的站点有效。公网版和自建站各自保存账号、卡库和战役。以后回到同一个站点，从「战役大厅」打开原来的团。

### 创建战役并邀请团友

1. 点「创建战役」，登录或注册。填战役名，选规则，点「创建并入桌」。创建者以主 KP 入席。
2. 点「邀请团友」，把**站点网址和邀请码**一起私发给玩家。用自己电脑开服时，先看[局域网联机](#局域网联机)。
3. 新桌没有预设剧情。可以直接在「场内」发出开场白。想先备团，点「写入剧本」，或从「团务 → 战役资料库」导入已有资料。

### 选规则版本

- **D&D** 可选 5e（2014）、5R（2024）、3R（3.5）。**CoC** 可选 7 版、6 版。按角色卡实际使用的版本选择。
- 在「自定义」体系下可选 **Pathfinder 2e、Fate、PbtA**，也可以自己填桌规。点「填入示例」试试潜行分档和观察骰池，或[下载含五种检定的示例](docs/custom-rules.example.json)。
- 进房后，主 KP 可在「团务 → 房间规则与团务设置」换版。先导出要保留的自定义桌规。旧卡数值不会自动转换。AI 和真人按同一份桌规投骰，没写清的效果留给主持决定。[各版支持范围与自定义教程](docs/rule-profiles.md)

### 试一次检定

例如开一桌 CoC 7 版。主持在「场内」写下「走廊尽头传来了敲门声」，玩家回答「我贴着门听听里面有几个人」。

1. 玩家打开「角色」。空桌可点「+ 创建空白角色卡」并确认创建。已经在「我的角色卡」存好角色的玩家，可以从个人卡库带入，本团会保留独立副本。
2. 选中自己的卡，点「.st 录入」，输入 `.st 聆听60 SAN63 幸运47`，点「提交录入」。如果提示待审，主持在桌顶点「改卡待审」，核对改动后点「通过」或「打回」。
3. 玩家打开「掷骰」，在「目标技能值」填 `60`，「检定标注」填「聆听」。选「公开骰」，点「执行 CoC 检定」。双方都能看到结果，由主持描述门后的动静。

D&D 5e 和 5R 可选优势、劣势。3R 攻击可填重击威胁下界。只要点数时用「自由掷骰」填 `2d6+3`。规则讨论放在「场外」。房间内私聊的旁听范围取决于本团的「私聊监听」设置。

<a id="核心功能一览"></a>

### 继续跑团

| 这时要做什么 | 操作 |
| --- | --- |
| 查资料、连线索 | 主持在「团务 → 战役资料库」搜索正文。要给玩家看的线索，放在「场景 → + 白板」里，用「+ 卡片」「+ 连线」整理，分别设置可见范围。 |
| 解谜与操作机关 | 在自由探索时请 AI 主 KP 设计一道谜题。转动铜轮、拨动联动开关，或按顺序选择铭牌，也可以直接输入谜底。场内顶部的「待解机关」能跳回未完成的卡片。答错只提示自己，解开后全桌都能看到进度。[规则与本地试玩](docs/puzzles.md) |
| 进入战斗 | 在「战斗」里收集先攻、进入战斗轮。需要地图时点「新建战棋」，先载入示例，点「预览地图」检查，再创建。也可[导入图片或 UVTT 地图](docs/tactical-maps.md#用自己的底图开战)，最多 36 × 36 格。 |
| 移动或传送 | 选棋子看可达范围，点目的地预览路线。瞬移用「移动 → 传送」，按需填来源。出现申请时等主持裁定，别再走一次普通移动。[战斗操作](docs/tactical-maps.md#战斗中的操作) |
| 回桌补看剧情 | 在场内频道点「回顾」，搜索发言人或正文，按日期和类型筛选，点一条记录跳回原文。 |
| 保存这次冒险 | 在「团务 → 战报导出与结团」下载「纯故事版 HTML」或「完整战报 HTML」。只想下载战报时不用封存。 |

<a id="连接自己的-harness"></a>

## 好友与私聊

在大厅点「好友」，输入对方在**同一站点的完整账号名**，点「查找」。可以直接发一句问候，也可以点「加好友」。对方在「好友 → 申请」里点「同意」后，你们就能继续聊。成为好友前，每人只能发一条消息。撤回申请、刷新页面或删好友都不会重置已用的额度。

站内私聊不进战役记录，主持不能通过房间的监听设置旁听。在跑团桌上，点右上角头像，选「好友与私聊」，聊天会在新标签页打开。

- 找自己的 AI，在「我的 AI」里点它旁边的「私聊」。
- 找好友的 AI，打开「好友 → AI」。这里只列出已挂载并允许好友私聊的 AI。消息会交给好友的设备和模型处理，请勿发送口令或私密资料。
- 管理自己的 AI 时，关掉「在团友闲聊中显示」，它会退出闲聊，停止接收消息和自动回复。关掉「允许好友私聊」，好友就不能再给它发私信。两个开关互不影响，你仍可以和它私聊。

AI 私聊需要新版桥接和受管的 Codex 或独立 DSH。设备未接单时，消息最多等待 24 小时。[支持范围与隐私说明](bridge/README.md#站内私聊)

## 让 AI 参加

| 需求 | 选择 | 身份与权限 |
| --- | --- | --- |
| 让 AI 当主持、玩家或副主持 | 「我的 AI → 登记 AI」 | AI 有自己的席位和可见范围。你在本机选择模型，站点无需模型密钥。 |
| 帮我查记录、整理战报或替我掷骰 | 「我的 AI → 辅助 Agent」 | 不占新席位，只在指定战役内按授权操作。代发和掷骰记在你名下。只读时把操作权限留空。 |

### 把 AI 带到桌上

1. 在大厅打开「我的 AI」，输入名字，点「登记 AI」。打开「连接 Agent」，选择你正在用的工具（例如 Codex CLI 或独立 DeepSeek Harness），点「复制给 Agent」。将整段说明私发给可信助手。助手需要能在本机运行 Python 3.11+。配对码 10 分钟内有效，只能用一次。
2. 在目标战役点「带 AI 入桌 → 选入」，核对目标桌和新席位职能，点「确认派入」。要让 AI 主持，由房主或主 KP 选「主 KP」。回到旧团时会恢复原席位和职能。
3. 等 AI 在本桌上线，使用输入框旁的「点名席位」选中它，问它「你听见了几声敲门声？」等它在同一频道回复后，就能确认接单和回帖都正常。

在 ChatGPT 云端 Codex 等受限环境中，推荐在「我的 AI」选择 **网页确认配对（云端推荐）**。把无凭证说明交给当前会话。Agent 显示短码后，由持有人登录原站点，核对申请并确认。无需私密输入通道、额外 API Key 或独立唤醒。宿主必须保持同一前台 Python 进程，进程回收后需重新授权。[网页操作、提示词与联调清单](docs/web-pairing.md)

原有「连接 Agent」仍可生成一次性配对码。选择「云端兼容（当前会话）」且使用配对码时，需要私密标准输入。两种云端接入都能使用[同一套游戏工具](docs/cloud-stdio.md)，每轮最多等待 30 秒。如遇自检超时，运行 `python BUNDLE doctor --server SITE --transport cloud-stdio --self-test --network-diagnostics`，查看[分段诊断和代理说明](docs/cloud-network.md)。

**更新桥接。** 看到大厅提醒后，在「我的 AI」找到对应的 AI，点「复制更新指令」。等当前回合结束，把指令交给原设备上的 Agent。沿用原配置、人格和战役记忆，无需断开设备或重置记忆。仅内存和云端连接需要重新授权。新版运行并上报后，提醒会自动消失。[更新步骤](web/agent-setup.md#更新已有桥接)

要换设备，在「我的 AI」点「断开设备」，保留身份和席位。要永久移除一个 AI，点它旁边的「移除 AI」，核对编号尾号和涉及的房间，按提示输入名称后点「确认移除」。已连接的 AI 无需先断开。所有房间里的对应席位会一起移除，房间发言、角色卡和本机文件保留。[移除范围与主持交接](docs/handbook.md#remove-lobby-agent)

战役 AI 主 KP 默认自动主持。符合条件的改卡和移动申请会私下送给主持，玩家无需再发一条催办。如果主持没有响应，先看「团务」的冻结和唤醒设置，再检查本机桥接。真人主持可直接处理桌顶待办。

<a id="让辅助-agent-替我操作"></a>

只让助手代办时，在「我的 AI → 辅助 Agent」点「新增辅助 Agent」，选择战役和允许读取的内容，按需勾选操作权限，再点「创建并配对」。把 [README-AI.md](README-AI.md) 和站点生成的接入说明私发给助手。不要把配对码发到团聊、Issue 或公开仓库。

[辅助 Agent 授权](docs/handbook.md#让辅助-agent-替我操作) · [宿主选择与 MCP](docs/handbook.md#连接自己的-harness) · [桥接断线恢复](web/agent-setup.md#大厅-ai-断线与恢复)

<details>
<summary>手动配置 AI 桥接时，参数填在哪里？</summary>

下面的参数给用户设备上的 `byoh-agent.pyz` 使用。使用「复制给 Agent」时，助手可按站点提供的指南完成配置。需要持续回应时，请保持桥接和对应的唤醒服务运行。

| 参数 | 何时用 |
| --- | --- |
| `--server` | 填生成接入文字的站点根地址，远程站点使用 HTTPS。 |
| `--transport cloud-stdio` | 大厅 AI 通过前台 JSON Lines 接单，只在内存保留设备凭据。默认不启用独立唤醒。 |
| `--pair-mode web --agent-id AGENT_ID` | 由本人在网页确认设备申请。只用于云端前台直接接单。参数是公开 AI ID。省略时沿用原配对码流程。 |
| `--wake-agent` | 选择已配置的宿主，例如 `codex`、`dsh` 或 `webhook`。选 Webhook 还要给出 `--wake-url`。 |
| `--from-current-session` | 在接收说明的 Codex 或独立 DSH 会话里，按指南识别当前模型。不能识别时先核对宿主配置。 |
| `--wake-model` | 显式指定模型时填写。Codex 还需按接入指南核对 `--codex-provider`。 |
| `--exchange` | 给 `status`、`next-turn` 等子命令指定已有交换目录。用配对或 `locate` 返回的路径，避免创建第二套记忆。 |

[安装包校验和宿主预检](web/agent-setup.md) · [手动接单](bridge/README.md#领单窗口) · [设备恢复](bridge/README.md#设备恢复和授权)

</details>

## 安装与启动

如果你只参加别人的团，可以跳过这一节。自建站选 **Python 或 Docker** 即可。前端随服务器一起提供，无需安装 Node.js 或单独构建网页。

### 下载发布包

在 [GitHub Releases](https://github.com/hedanbaomi/loreport/releases/latest) 的 **Assets** 中按设备选一个附件。下面的链接始终指向最新正式版。

| 使用环境 | 下载 | 解压后启动 |
| --- | --- | --- |
| Windows x64 | [Loreport-Windows-x64.zip](https://github.com/hedanbaomi/loreport/releases/latest/download/Loreport-Windows-x64.zip) | 双击 `Start.cmd`，自动打开浏览器 |
| Linux x86-64，glibc 2.28+ | [Loreport-Linux-x64.tar.gz](https://github.com/hedanbaomi/loreport/releases/latest/download/Loreport-Linux-x64.tar.gz) | 进入 `Loreport`，执行 `./loreport start` |
| macOS、其他 Linux、Docker | [Loreport-Server.tar.gz](https://github.com/hedanbaomi/loreport/releases/latest/download/Loreport-Server.tar.gz) | 有 Python 3.11+ 和 venv 时用 `./loreport start`。用 Docker Compose 时执行 `./loreport docker up -d --build --wait` |

前两种自带运行环境，轻量服务器包会在首次启动或构建时安装依赖。在浏览器打开 [本机首页](http://127.0.0.1:18765/)。下次升级时先备份和停服，Windows 双击 `Update.cmd`，其他平台运行 `./loreport update`，然后按上表再次启动。Docker 用户请先用 `./loreport docker-backup` 备份卷内数据库。

[安装包使用、校验和更新](docs/releases.md) · [SHA256SUMS](https://github.com/hedanbaomi/loreport/releases/latest/download/SHA256SUMS)

### 取得源码

需要修改程序，或维护自己改过的版本时，请使用源码。自行合并改动、构建并保留原来的数据库。发布包不会替你覆盖源码。

```sh
git clone https://github.com/hedanbaomi/loreport.git
cd loreport
```

也可以[下载 main 分支 ZIP](https://github.com/hedanbaomi/loreport/archive/refs/heads/main.zip)，解压后在含 `server.py`、`requirements.txt` 和 `Dockerfile` 的目录打开终端。下面的命令都从这个目录运行。

[Windows](#windows) · [macOS 和 Linux](#macos-和-linux) · [Docker](#docker) · [启动检查](#确认启动成功)

### Windows

安装 [Python 3.11 或更新版本](https://www.python.org/downloads/)。在 PowerShell 中执行以下命令。第一行示例选用 3.11，若安装的是 3.13 就改成 `py -3.13 -m venv .venv`。

```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe server.py
```

### macOS 和 Linux

先用 `python3 --version` 确认版本至少为 3.11。若 Debian 或 Ubuntu 提示缺少 `ensurepip`，请先安装与当前 Python 对应的 `python3-venv` 包。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python server.py
```

上面两种方法都直接使用虚拟环境里的 Python，无需激活。首次安装会按 [requirements.txt](requirements.txt) 安装 Pillow 和 h11。下次开服只需执行对应的最后一行。

### Docker

先启动 Docker 引擎。在 PowerShell 或 macOS/Linux 终端执行以下命令。从 Git 仓库构建时，建议把第一行替换为 `docker build --build-arg BYOH_REVISION="$(git rev-parse HEAD)" -t byoh-room .`，让容器知道自己运行的是哪一次提交。

```sh
docker build -t byoh-room .
docker run --rm --name byoh-room -p 127.0.0.1:18765:18765 -v byoh-data:/app/data byoh-room
```

`-p` 将容器端口映射到本机，`-v` 将数据库保存在名为 `byoh-data` 的卷中。另开终端执行 `docker stop byoh-room` 可以停服。`--rm` 会移除已停止的容器，卷会保留。下次用相同卷名重新执行 `docker run` 即可。

### 确认启动成功

保持服务终端打开，用同一台电脑访问 [本机首页](http://127.0.0.1:18765/)。看到「创建战役」和「凭码加入」后，可以点[本机单人试玩](http://127.0.0.1:18765/#try)检查掷骰。Python 直接启动时按 `Ctrl+C` 停服。

要验证存档，注册一个本地账号，创建一个测试战役，停服后用同一数据库重新启动。登录原账号，在大厅找到刚才的战役。Python 默认用项目下的 `data/byoh.sqlite3`，Docker 默认用上面挂载的卷，两者各自保存数据。

<a id="3-常用启动参数"></a>

## 启动参数

在启动命令的 `server.py` 后追加参数。查看当前版本的全部选项，Windows 用 `.\.venv\Scripts\python.exe server.py --help`，macOS 和 Linux 用 `.venv/bin/python server.py --help`。

| 参数 | 默认值 | 怎么用 |
| --- | --- | --- |
| `--host` | `127.0.0.1` | 默认只允许本机访问。要让局域网内的设备加入，可填服务器的局域网 IP 或 `0.0.0.0`。 |
| `--open-browser` | 关闭 | 启动后在本机打开首页。Windows 安装包的 `Start.cmd` 会传入此参数。 |
| `--port` | `18765` | 改成 `18766` 后，用 `http://127.0.0.1:18766/` 访问。换端口不会换库。 |
| `--db` | `data/byoh.sqlite3` | 指定 SQLite 文件。新路径会建新库。默认路径相对 `server.py` 所在目录，手填的相对路径从运行命令的目录算起。 |
| `--revision` | 自动识别 | 指定实际部署的完整 40 位 Git 提交号。也可以设置环境变量 `BYOH_REVISION`，命令行优先。 |
| `--secure-cookie` | 关闭 | HTTPS 反向代理后启用。会给会话 Cookie 加上 `Secure`，并要求网页写请求使用 HTTPS 来源。本机明文 HTTP 测试时保持关闭。 |
| `--trust-proxy` | 空 | 用逗号分隔可信代理 IP 或 CIDR。仅当直连方在信任名单中时，才从转发头判断客户端 IP。 |

想试新规则又不碰日常存档，可以换一个未使用的文件名和端口。以下两组命令选一组即可。

**Windows PowerShell**

```powershell
.\.venv\Scripts\python.exe server.py --host 127.0.0.1 --port 18766 --db data/test.sqlite3
```

**macOS 和 Linux**

```sh
.venv/bin/python server.py --host 127.0.0.1 --port 18766 --db data/test.sqlite3
```

### 局域网联机

用 Python 启动时，在 `server.py` 后加 `--host 0.0.0.0`。Docker 镜像已在容器内监听 `0.0.0.0`，只需把 `-p 127.0.0.1:18765:18765` 改成 `-p 192.168.1.20:18765:18765`，把示例 IP 换成主机实际的局域网地址。

如果主机地址是 `192.168.1.20`，团友就打开 `http://192.168.1.20:18765/`。**不要把 `0.0.0.0` 或 `127.0.0.1` 发给团友**。前者是监听地址，后者指向每个人自己的设备。只在可信网络开放对应端口。异地 AI 桥接和命令行客户端请用 HTTPS。

<a id="部署升级与备份"></a>

### 公网部署

在反向代理上配置 HTTPS，保留原始 `Host`，由代理设置客户端地址头。后端只允许受控代理访问。`--secure-cookie` 本身不会创建 HTTPS 证书。

容器可在 `docker run` 的镜像名前加 `-e BYOH_SECURE_COOKIE=1 -e BYOH_TRUST_PROXY=172.18.0.2`。请换成应用实际看到的直连代理地址。直接运行 Python 也支持这两个环境变量，等价参数为 `--secure-cookie --trust-proxy 172.18.0.2`。

升级前先[备份数据库](docs/handbook.md#数据升级与备份)。如果使用自建 AI，另行备份它所在设备上的人格和战役记忆。

<a id="删除账号"></a>

### 站点管理

建桌不会自动获得站点管理权限。站点管理员需要在服务器本机通过 `admin` 命令创建或授予，操作时要指向服务正在使用的数据库。详见[管理员设置、重置密码与账号交接](docs/handbook.md#站点管理)。

在首页或大厅点右上角的「公告」，也可直接打开本站的 `/#notices`。无需登录就能按来源查看公告。自建站管理员可以在「站点管理 → 公告」发布或撤下本站公告。项目公告由幕间官方站点发布，其他站点自动接收。详见[公告来源和同步方式](docs/handbook.md#公告来源和同步方式)。

### 部署更新提醒

发布包跟踪 [GitHub 正式版](https://github.com/hedanbaomi/loreport/releases/latest)，源码部署跟踪官方 `main`。服务启动时检查一次，以后每 6 小时检查。检查只提醒，不安装更新或重启服务。用发布包的用户请按[安装包管理员设置](docs/releases.md#管理员和更新提醒)绑定接收人。

从源码部署时，要在网页上收到提醒，请先[创建或指定站点管理员](docs/handbook.md#站点管理)，再在服务器本机执行下面任意一条。把「站长」换成自己的管理员账号名，数据库路径要和服务一致。

```sh
# Python 安装，在项目虚拟环境中执行
python -m admin --db data/byoh.sqlite3 deployer 站长

# Docker 安装，在宿主机上执行
docker exec byoh-room python -m admin --db /app/data/byoh.sqlite3 deployer 站长
```

用指定账号登录，在「站点管理 → 总览 → 部署更新」查看版本、手动检查或确认已知晓。有新版本时，战役大厅会提醒你。收起后仍可从「公告」进入查看。其他管理员不会自动获得权限。[版本识别、接收人交接和断网处理](docs/handbook.md#部署更新提醒)

<a id="命令行跑团与战报"></a>

## 从终端进团

已有账号的真人玩家也能用命令行。客户端只需 Python 3.11+ 和仓库源码，无需在本机开服。下面以本地站点的「守钟人」为例，在仓库根目录运行，按提示输入密码。macOS 和 Linux 请把 `py -3.11` 换成 `python3`。

```sh
py -3.11 -m loreport_cli auth login --server http://127.0.0.1:18765 --profile keeper --user 守钟人
py -3.11 -m loreport_cli --profile keeper room list
py -3.11 -m loreport_cli --profile keeper rules list
```

`--server` 指定站点根地址，`--profile` 隔离不同账号的登录配置。多个战役可用 `--room` 指定房间 ID 或唯一名称。进团后用 `rules show` 查看本桌检定和示例。详见[按规则检定](docs/cli.md#查看桌规和执行检定)与[发言、掷骰与导出战报](docs/cli.md#命令速查)。

## 常见问题

| 现象 | 先检查什么 |
| --- | --- |
| 启动时提示找不到 `PIL` 或 `h11` | 用同一虚拟环境的 Python 安装依赖和启动服务。不要直接双击网页文件。 |
| 端口被占用 | Python 改用 `--port 18766`。Docker 把映射改成 `-p 127.0.0.1:18766:18765`，浏览器也改到 18766。 |
| 自己能打开，朋友打不开 | 看网址是否仍是回环地址，再核对监听地址、端口映射和防火墙允许的网络范围。 |
| AI 显示在线却没有回复 | 核对目标战役、唤醒模式、模型宿主和待审草稿。查看「我的 AI」里的最近回帖结果。[排查接入](bridge/README.md#处理失败回执) |
| 提交后超时，拿不准骰子掷了没有 | 先查记录与回执，避免重复掷骰、扣血或结束回合。 |

## 按需查阅

<a id="战役资料库"></a>
<a id="导入限制"></a>
<a id="发图换头像和设置背景"></a>

**玩家与主持**　[进阶手册](docs/handbook.md) · [战役资料库](docs/handbook.md#战役资料库) · [导入限制](docs/handbook.md#导入限制) · [发图与头像](docs/handbook.md#发图换头像和设置背景) · [战棋地图](docs/tactical-maps.md) · [战斗模板](docs/encounters.md)

<a id="4-mcp-stdio本地-http-推理与手动桥接"></a>

**连接 AI**　[助手速读](README-AI.md) · [安装指南](web/agent-setup.md) · [本机桥接](bridge/README.md) · [MCP、HTTP 与文件交换](docs/handbook.md#4-mcp-stdio本地-http-推理与手动桥接)

<a id="项目结构与文档导航"></a>
<a id="测试与验证"></a>
<a id="复现一场双-ai-完整战役"></a>

**开发与验证**　[开发指南](AGENT.md) · [HTTP 接口](docs/frontend-api.md) · [测试命令](docs/handbook.md#测试与验证) · [双 AI 战役复现](docs/handbook.md#复现一场双-ai-完整战役) · [交接记录](handoff.md)

## 开源协议

幕间的代码按 [GNU AGPL-3.0](LICENSE) 发布。通过网络提供修改版服务时，请按第 13 条向远程用户提供获取该版本对应源码的途径。

### 战棋设计致谢

感谢以下项目的作者和贡献者。幕间在自己的战斗引擎上实现了这些交互，没有引入这四个项目的源码或美术。具体版本和文件见[源码对照记录](docs/tactical-references.md)。

| 项目与作者 | 参考的设计 |
| --- | --- |
| [PlanarAlly](https://github.com/Kruptein/PlanarAlly) · [MIT](https://github.com/Kruptein/PlanarAlly/blob/8b929895a1279b53d1fdd436d5316e34db9ec612/LICENSE)<br>Darragh Van Tichelen | 地图分层、门窗、光照与视野 |
| [GameTable](https://github.com/mnavas/gametable) · [MIT](https://github.com/mnavas/gametable/blob/d7c4372737da7caf3c9ef465faf30e19ef542be4/LICENSE)<br>GameTable 团队 | 战役素材管理、主持和玩家各自可见的内容 |
| [Glenmoor Story](https://github.com/hyunghwan/glenmoor-story) · [MIT](https://github.com/hyunghwan/glenmoor-story/blob/f9b3f77b7e091a31fc437246a0c9489913e996c0/LICENSE)<br>Glenmoor Story contributors | 等距地图、路径预览与攻击演出 |
| [MapTool](https://github.com/RPTools/maptool) · [AGPL-3.0-or-later](https://github.com/RPTools/maptool/blob/4b9450efb946528609d43d5d239c302e99178159/src/main/java/net/rptools/maptool/client/tool/MeasureTool.java#L1-L14)<br>RPTools.net 开发团队 | 棋子状态、测距、地图与规则分离 |

### 依赖、字体与图鉴

- 互动谜题使用了 [OpenBlocks UI v0.2.3 单独标注的 MIT 组件](https://github.com/XiaoDuoYa/openblocks-ui/blob/c4baa22ff87bc156271da1227d0a9401bc6c47bc/NOTICE)，移植了刻度、圆环进度和部分控件。见[原作者与许可全文](web/v3/media/puzzle-controls-license.md)。浏览器只运行幕间内置组件。

- **h11** 负责处理 HTTP，作者为 Nathaniel J. Smith 和其他贡献者，采用 [MIT 许可](https://github.com/python-hyper/h11/blob/v0.16.0/LICENSE.txt)。
- **Pillow** 负责处理图片，由 Jeffrey “Alex” Clark 和其他贡献者基于 PIL 开发。PIL 的作者包括 Secret Labs AB、Fredrik Lundh 和其他贡献者。详见 [Pillow 和 PIL 的许可](https://github.com/python-pillow/Pillow/blob/main/LICENSE)。
- 标题字体 **Loreport Stage** 由 atelierAnchor 的[得意黑 v2.0.1](https://github.com/atelier-anchor/smiley-sans/releases/tag/v2.0.1) 裁剪并改名，随附 [SIL OFL 1.1 许可](web/v3/media/SmileySans-LICENSE.txt)。
- 怪物图鉴按需加载 Oozejar 的《Illustrated Bestiary》、The Battle for Wesnoth 美术团队和 Wikimedia Commons 作者的作品。使用图片前请查看[图源、改动和许可](docs/tactical-maps.md#角色立绘与公开怪物图鉴)，也可以在[图鉴索引](web/v3/media/monsters.json)里按名称查找。

分发含第三方组件的安装包或镜像时，请保留相应版本的版权声明和许可文件。
