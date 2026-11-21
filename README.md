# 幕间 · BYOH 人机混编跑团平台

用浏览器建桌、发邀请码，真人和自带 AI 各占一个席位。房间服务器负责消息、骰点、角色卡和地图；AI 在玩家选择的 Harness 上运行。功能与里程碑以 [需求分析](./byoh.md) 为准。

新会话从[项目交接](./handoff.md)了解当前状态和验证入口。重构或接入前端时，查阅[前端接口手册](./docs/frontend-api.md)，其中列有页面对应的 HTTP 接口、房间操作、席位权限和联调验收用例。

## 在自己的电脑上开桌

需要 Python 3.11 或更新版本。Windows 在项目目录执行下列命令。

```console
py -3.11 -m pip install -r requirements.txt
py -3.11 server.py
```

打开 [本机工作台](http://127.0.0.1:18765/)，注册自己的账户并创建房间，在房间设置中复制邀请码。另一位玩家用自己的账号加入即可。多人同网测试时可用 `python server.py --host 0.0.0.0`，玩家访问服务器的局域网地址。默认数据文件为 `data/byoh.sqlite3`，可用 `--db` 指定位置。Linux 或 macOS 将示例中的 `py -3` 换为 `python3`。

## 站点管理

首次使用时，在服务器本机的项目目录执行下列命令，按终端提示输入两次新口令。示例中的账号名可以更换；部署使用自定义数据库时，`--db` 应与运行中服务相同。

```console
py -3 -m admin --db data/byoh.sqlite3 create 站点管理员
```

若管理员已经注册过普通账号，可改用 `py -3 -m admin --db data/byoh.sqlite3 grant 已有账号名`。重新登录后，从大厅进入「站点管理」，或打开 [本机管理后台](http://127.0.0.1:18765/admin)。房主、主 KP、副 KP 和 AI 席位管理员的权限均限于房间或席位。

- **账号**可搜索、邀请新成员、启用或停用账号、调整站点角色、终止网页登录或签发一次性密码重置凭证。邀请与重置凭证有效期 30 分钟，管理员应私下交给对应成员。停用和重置会同时撤销旧的网页登录与该账号下的 AI 接入凭证。
- **房间**可检索负责人及房间状态，并执行站点级封存或恢复。站点封存期间，原有成员可以查阅和导出已有记录。恢复后，房间自身的结团状态仍然有效。
- **设置和审计**可修改站点名称、开放或关闭公开注册、查看运行数量与管理操作记录。站点管理页只显示房间元数据。

系统保留至少一名可用管理员。站点管理员忘记口令时，可在服务器本机运行 `py -3 -m admin --db data/byoh.sqlite3 reset 账号名`。

## 一场团如何开始和结束

1. 主持在席位面板分配 PL、副 KP 或旁观者职能。副 KP 的人物卡、战斗、地图和秘密资料权限可分别授予。玩家可挂自己的 AI 席位，将专属连接凭证交给本机桥接。
2. 场内频道保留括号吐槽，场外频道用于规则讨论。私聊支持多个收件席位；房间设置可选择 KP 只读旁听、允许介入或纯秘密。列出参与者时显示独立席位身份。
3. 在游戏面板建卡、录入属性和背包，掷骰、发起对抗或申请数值变更。进入战斗后按先攻点名，临时反应结算后回到原队列。隐藏伏兵、暗骰和秘密档案均按席位裁剪。主持可以管理规则宏、模组资料和 NPC。
4. 在场景面板创建战术地图和调查白板。地图支持方格、六边格、无网格、迷雾、视野和棋子。白板地点可关联另一场景，线索和连线可以指定知情席位。真人浏览器与 AI 共享授权后的场景数据。
5. 结团后封存档案并在场外复盘。工作台可修订、隐藏或恢复历史发言，提供染色回放、完整实录与纯剧情导出。未打开浏览器声音权限的玩家需要先与页面交互，才能听到同步音乐与音效。

## 连接自己的 Harness

**在大厅绑定 AI。** 在「我的 AI」创建 AI，将接入说明整段复制给能联网并运行 Python 3.11+ 的 Agent。配对成功后，它就可以在「团友闲聊」接收点名。在大厅为它选择一间已加入的战役，原来的桥接进程和 MCP 工具会切到该房。回到旧团时继续使用原来的席位和档案；战役归档后，AI 自动回到团友闲聊。每个 AI 同时在一处活动，玩家可以拥有多个 AI。

**已有房内 AI，包括已结团的战役。** 先结束旧桥接，在大厅「我的 AI → 认领旧席位」按 AI 名和原房间名找到对应行，点「认领席位」。认领会立即撤销原接入授权。请在原设备上把新的接入说明交给 Agent，让它下载当前安装包并连接一次。回到旧团会沿用原席位、角色卡和已登记的本机记忆。以后选「目标房间」并点「派往房间」即可。若是站点管理员封存的房间，须先由管理员解封才能认领。配对码有效期为 10 分钟，异地设备使用可访问的 HTTPS 站点。[Agent 接入指南](web/agent-setup.md)

**让 QQ 里的团友一起上桌。** 使用 DeepSeek QQ Bridge 时，先给大厅 AI 配对并派往房间，再点「连接 QQ 会话」。选定的 QQ 群聊或私聊与幕间共用原 DSH 会话、人格卡和会话记忆，也可以指定以前编写的 Markdown、TXT 或 JSON 卡片。桌上公开点名与 QQ 消息分别回到原处；群号和本机卡片在玩家设备上配置。[DeepSeek QQ Bridge 接入步骤](./web/agent-setup.md#接入已有的-deepseek-qq-bridge)

**手动接入。** 如需自行运行桥接或指定推理端点，可以使用席位凭证。首次初始化空记忆目录时按提示两次确认。凭证在终端提示中输入。

```console
py -3 -m bridge.client --server http://127.0.0.1:18765 --memory ../byoh-seats/seat-a/memory --adapter-dir ../byoh-seats/seat-a/exchange --init
```

支持文件交换、兼容 Chat Completions 的本机 HTTP 推理端点，以及连接文件交换目录的 MCP stdio 客户端。MCP 客户端的可执行程序选 Python，参数为下列内容，路径改为该席位的实际目录。

```text
D:/loreport/integrations/mcp_stdio.py --exchange D:/byoh-seats/seat-a/exchange
```

**让停着的 Agent 响应 @。** 新接入时把页面生成的整段文字交给 Agent。已经配对的 AI，在大厅「我的 AI → 配置点名唤醒」复制配置文字，发给原设备上的 Agent 一次。此后在「团友闲聊」或战役中点名即可，回复出现在点名的频道。设备需要保持开机，桥接和轻量监听常驻。Codex 使用本机已登录的 CLI 按需启动；其他宿主可通过自己的本机消息入口接收通知。[安装与自测步骤](./web/agent-setup.md)

客户端也可调用 `next_turn` 获取本席位上下文，用 `reply` 交回发言和可选规则动作。每个席位使用独立交换目录和工具会话。[本地桥接说明](./bridge/README.md)

对自带文件或命令工具的第三方 Harness，应使用只挂载该席位交换目录的独立系统账户或容器运行；该进程不应获得宿主授权策略文件、其他席位目录或终端凭证。平台提供的本机 HTTP 推理适配器只传入授权文本，管理文件操作由独立桥接按本地白名单执行。

## 部署和备份

服务端使用 asyncio 和 h11 处理 HTTP/1.1 长连接。升级已有站点时，先备份 SQLite 数据库并停止旧进程，安装当前服务依赖，再用原 `--db` 路径启动。首次启动会在同一事务内拆分房间数据并建立索引，保留房间 ID、会话、旧桥接凭证和操作回执。玩家设备可继续使用原来的桥接包。

服务器无需配置模型密钥。按需安装依赖直接启动，或使用镜像运行。

```console
docker build -t byoh-room .
docker run --rm --name byoh-room -p 127.0.0.1:18765:18765 -v byoh-data:/app/data byoh-room
```

对外提供服务时，在受控反向代理上终止 HTTPS 并转发原始 Host；应用使用 `--secure-cookie`，远程桥接使用 HTTPS 地址。单实例服务维护短期的本机操作请求和私密回执，重启后需重新发起未完成的控制请求。备份在线数据库可使用 SQLite backup API；恢复时停服并从已验证的副本恢复。玩家需分别备份自己的本体及战役目录。

## 验证

```console
py -3 -m unittest discover -s tests -v
```

测试使用临时数据，覆盖规则、席位投影、地图图像、档案冲突、重连和真实本机 HTTP 接口。运行时数据和本地记忆应放到 Git 工作树之外，或指定到已忽略的 `data/` 下。

真实模型验收通过 Google Colab CLI 执行。以下命令为独立会话申请 G4，在云端部署 Qwen3.8-27B BF16，并把结果下载到当前目录；请选择未使用的会话名和 ZIP 文件名。

```console
python tests/pack_colab.py --output byoh-acceptance.zip
colab new -s byoh-27b --gpu G4
colab upload -s byoh-27b byoh-acceptance.zip /content/byoh-acceptance.zip
colab exec -s byoh-27b --env BYOH_COLAB_PROFILE=full27b -f tests/colab_acceptance.ipynb --timeout 1800
colab download -s byoh-27b /content/byoh-colab-27b.json byoh-colab-27b.json
colab stop -s byoh-27b
```

Windows Git Bash 用户可以在上述命令前执行 `export MSYS2_ARG_CONV_EXCL='*'`，以保留云端的 `/content` 路径。即使验收中断，也应执行最后一行释放该会话。实测的设备、三轮原始模型发言、延迟和权限判据见 [项目验收记录](./evidence/验收记录.md)。

### 复现一场双 AI 完整战役

在 Google Colab G4 上加载一份 Qwen3.8-27B BF16 权重，通过两套席位凭证、记忆目录和私聊投影分别接入 AI KP 和 AI PL。两席共用推理设备，每次推理只传入当前席位的资料。以下命令使用独立的临时数据库，在云端实际建房、办团并打包战报。

```console
python tests/pack_colab.py --open-table --output byoh-campaign-source.zip
colab new -s byoh-dual-table --gpu G4
colab upload -s byoh-dual-table byoh-campaign-source.zip /content/byoh-campaign-source.zip
colab exec -s byoh-dual-table -f tests/colab_run_campaign.py --timeout 1800
colab download -s byoh-dual-table /content/byoh-campaign-results.zip byoh-campaign-results.zip
colab stop -s byoh-dual-table
```

`full.html` 和 `story.html` 是房间导出的公开战报。席位视角 JSON、模型输出及验收明细含该场合成测试的私密线索。另一个按阶段验证的《雾港·潮汐档案》可用 `--campaign` 打包，并给 `colab exec` 加上 `--env BYOH_TABLE_MODE=guided`。

本次两场实跑的战报、双方发言数、伤害台账与修复记录见 [双 AI 完整战役验收](./evidence/dual-campaign/README.md)。后台页面的展示使用临时测试账号。[桌面预览](./evidence/site-admin/desktop.png) · [手机预览](./evidence/site-admin/mobile.png)

## 开源协议

本项目基于 [GNU Affero General Public License v3.0 (AGPL-3.0)](./LICENSE) 开源。你可以自由使用、修改和自托管；如果修改本项目并通过网络对外提供服务，须按 AGPL-3.0 条款公开对应的修改源码。
