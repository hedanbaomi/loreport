# 幕间 BYOH 项目交接

**接手位置**　仓库根目录为 `D:\loreport`。这是一个多人联机跑团工作台，人类和 AI 都能担任 KP 或 PL。Python 服务管理房间、骰点与持久化数据，浏览器呈现当前席位获准看到的内容，AI 通过独立的本地 Harness 接入。

## 当前交接点 · 2026-11-19

- **前端**　本轮修复了窄工具栏裁切「草稿与记录」的问题。四个标签现在按工具栏实际宽度换行，使用分隔条缩窄工具栏时也适用。改动在 [房间样式](web/room.css)，回归断言在 [房间浏览器验收](tests/browser_acceptance.py)。
- **本轮验证**　Windows Chrome 房间端到端验收通过。820px 视口下工具栏实际宽 294px，四个标签分两行完整显示，点击「草稿与记录」可打开对应面板。在 1024px 视口手动将工具栏缩到 299px 也通过。Python 回归共 100 项，98 项通过，2 项跳过。本轮所列修复和文档工作已完成。
- **已定取舍**　用户决定保留本次改版的主按钮配色。此前审查中的 P2 对比度项已按用户决定关闭。站点管理员由用户在服务器本机指定，房主或 KP 身份不授予站点权限。
- **历史验收**　Google Colab 已有两场 Qwen3.8-27B 双席位完整跑团记录，涵盖调查、私聊、检定、战斗、结团和导出。两席各有独立凭证、记忆和可见上下文。测试真模型时继续使用 Google Colab GPU。实录、设备和结果见 [双席位验收记录](evidence/dual-campaign/README.md)。
- **本地基线**　`main` 的首次提交保存了上述可用版本。接手时运行 `git log -1 --oneline` 和 `git status --short --branch`，确认提交之后的工作。验收结论保存在 Markdown 中；原始战报、截图、运行库和本地凭证属于本机数据。

## 按任务找入口

| 接到的任务 | 先读什么、改哪里 |
| --- | --- |
| 核对需求或项目范围 | [byoh.md](byoh.md) 是主需求文档。[可行性分析](BYOH-可行性分析.md)记录了实现取舍，[调研资料](BYOH-调研参考.md)仅供参考。 |
| 启动、部署、初始化站点管理员 | [README](README.md) 有本机启动、管理员 CLI、Docker、备份和 Colab 命令。默认应用监听 `127.0.0.1:18765`。 |
| 重构页面、调整接口 | 先查[前端接口手册](docs/frontend-api.md)。登录和大厅在 [app.js](web/app.js)，房间在 [room.js](web/room.js)，战斗和地图分别在 [game.js](web/game.js)、[scenes.js](web/scenes.js)，管理后台在 [admin.js](web/admin.js)。页面由 Python 直接提供静态资源。 |
| 改房间或后台逻辑 | [server.py](server.py) 处理 HTTP 与会话，[room.py](room.py) 处理房内命令与按席位投影，[storage.py](storage.py) 管 SQLite，[admin.py](admin.py) 管站点后台。战斗与角色卡在 [game.py](game.py)，地图和白板在 [scenes.py](scenes.py)。 |
| 改 AI 席位和模型接入 | [scheduler.py](scheduler.py) 管唤醒、回合和草稿。先读[桥接说明](bridge/README.md)，再看 [bridge/client.py](bridge/client.py) 和 [MCP 接入](integrations/mcp_stdio.py)。 |

房间页面的读写路径是 `GET /api/rooms/{rid}` 和 `POST /api/rooms/{rid}/action`。修改 UI 时，保留同一操作 ID 的网络重试、按席位过滤，以及权限变化后用全量快照替换旧时间线的行为。管理后台由服务端对页面、专用资源和 API 分别鉴权。字段与示例统一维护在[接口手册](docs/frontend-api.md)。

## 本机运行与验证

在仓库根目录运行。下列命令使用 Windows Python 3.11，首次使用时可通过 `py -3.11 -m pip install -r requirements.txt` 安装服务依赖。浏览器验收另需同一解释器安装 `playwright`，以及本机可用的 Google Chrome。

| 想验证什么 | 命令 |
| --- | --- |
| 手动浏览，使用独立开发数据库 | `py -3.11 server.py --port 18766 --db data/handoff-dev.sqlite3`，打开 `http://127.0.0.1:18766/`。日常实例的默认库是 `data/byoh.sqlite3`。 |
| 后端规则、席位权限、桥接及 HTTP 回归 | `py -3.11 -m unittest discover -s tests -v` |
| 房间页面端到端，包括 P3 | `py -3.11 tests/browser_acceptance.py`。脚本自建临时服务和数据库，检查七种视口宽度的标签边界，并在 820px 实际切换到「草稿与记录」。 |
| 后台登录、授权、账号和房间管理 | `py -3.11 tests/admin_browser_acceptance.py`。脚本使用独立的临时数据库，并将验收截图写入 `data/qa/`。 |
| 真模型完整跑团 | 按 [README 的双 AI 战役步骤](README.md#复现一场双-ai-完整战役)使用 Colab CLI。一般的房间样式改动可以直接用上面的 Chrome 验收。 |

## 下一次切换会话

1. 从本页的交接日期、当前工作树和用户最新指令开始。要定位已有源码，使用仓库的 CodeGraph 索引；CSS 可直接按类名定位。
2. 结束时更新“当前交接点”，留下本轮涉及的文件、实际运行的检查及结果。若有未完成工作，写明复现条件和下一个可执行步骤。详细协议、战报和测试继续放在各自的原始位置。
3. **可选技能**　整理跨会话交接可用 `mattpocock-skills:handoff`；需要复现行为回归时可用 `mattpocock-skills:diagnosing-bugs`。多人分工沿用用户对本项目的模型选择，已明确指定的子任务使用 GPT-6.2 Sol。
