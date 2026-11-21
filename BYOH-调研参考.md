# BYOH 跑团平台调研参考

首轮笔记写于 2026 年 11 月 19 日，11 月 20 日补查 GitHub 工程和论文。时间对照取幕间本地首个 Git 基线 `702fe51`（11 月 19 日）。下文用能看到相应功能的提交、版本或论文给先例定年。Git 提交日期按 UTC，只表示该版本已经留有记录。外部项目做了文档与源码比对，未在本机部署复测。[幕间需求分析](./byoh.md)

## 哪些项目已经做到了“带自己的 AI 上桌”

**Open Game Master 是最直接的产品先例。** 2026 年 9 月 21 日的提交已经区分两种用法：房主用本机 CLI 担任主持；玩家把自己的外部 Agent 通过 MCP 连进战役。玩家可以授权读取和扮演角色，权限受账号与战役约束。10 月 10 日发布的 v0.26.0 已支持在轮到某个角色决策时向其 Agent 发送签名通知；随附的接收器能在玩家电脑上唤起 Codex。接收器保留专用对话，还会检查当前状态并忽略重复通知。这已经覆盖“真人多人桌、自带 Agent、按需唤醒”的组合。它的接入文档以账号授权和战役角色卡为中心，可直接对照幕间的大厅 AI 身份和逐房席位。[9 月接入实现](https://github.com/Lebbitheplow/open-game-master/commit/0ab48fce7119a33a2761645574cf02148f244b55) · [v0.26.0 发布说明](https://github.com/Lebbitheplow/open-game-master/releases/tag/v0.26.0) · [玩家接收器与权限](https://github.com/Lebbitheplow/open-game-master/blob/e5607cf6d64749408c00ab3703bc9750db6c6e28/docs/player-webhooks.md) · [角色归属与重复决策测试](https://github.com/Lebbitheplow/open-game-master/blob/e5607cf6d64749408c00ab3703bc9750db6c6e28/scripts/test-player-webhooks.mjs)

**Agent RPG on Thenvoi 是更早的分布式人机同桌示例。** 2026 年 3 月 10 日的初版里，真人从聊天室加入，AI 主持和 AI 玩家各自发言。示例支持 LangGraph、PydanticAI 和 OpenClaw；分布式模式允许不同参与者在各自设备上运行 Agent。这里 MCP 用于访问游戏状态，桌上消息经 Thenvoi 传递。示例用共享的 Supabase 项目连接游戏状态，LangGraph 适配器再按主持或玩家筛选工具。它已经回答了“异构 Agent 能否跟真人同桌”，也把“每席究竟能读到哪些秘密”留作一个值得单独检验的问题。[首版与分布式开桌步骤](https://github.com/nir-singher-band/agent-party-thenvoi/blob/ad3bde65fcd949fe0aa27b4f6c78e7247fd335e9/README.md) · [按角色筛选工具](https://github.com/nir-singher-band/agent-party-thenvoi/blob/ad3bde65fcd949fe0aa27b4f6c78e7247fd335e9/frameworks/langgraph/mcp_setup.py) · [OpenClaw 接入](https://github.com/nir-singher-band/agent-party-thenvoi/blob/ad3bde65fcd949fe0aa27b4f6c78e7247fd335e9/openclaw-skill/SKILL.md)

**2025 年 4 月已有面向多规则系统的 Web 原型。** Keeeeeeeks 的 ttrpg-mcp 首次提交就提出由 LLM 担任玩家或主持，与真人一起跑团。仓库有浏览器会话页和服务端模型适配代码，后者由后台调用模型供应商。这里的 MCP 在 README 中展开为 *Middleware Control Platform*；名称本身不能证明支持玩家通过 *Model Context Protocol* 带独立客户端入席。[2025 年 4 月首版](https://github.com/Keeeeeeeks/ttrpg-mcp/commit/ef0c11ea84fe4936528dd2850a01989d9a72e1e2) · [模型调用实现](https://github.com/Keeeeeeeks/ttrpg-mcp/blob/760a7a67174464c7b88389f9209b50c39361884d/backend/src/services/llmService.ts)

## 相邻项目分别做了哪一部分

| 项目 | 已有先例 | 与幕间比，最值得区分的地方 |
| --- | --- | --- |
| **RePoG** | 2026 年 8 月有版本化的 Agent Seat。浏览器 Agent 读角色获准知道的线索、提交行动意图、暂停，再由后来的客户端接续。 | 同一时刻只绑定一个角色席，最终结果由 GM 裁定。它是研究换客户端后如何续接、以及交给新客户端哪些信息的直接参照。[席位实现](https://github.com/tritonsan/RePoG/commit/dbd5480c2ac55352f240b9d0de23027a05d7102f) · [协议与恢复语义](https://github.com/tritonsan/RePoG/blob/36b49be0d959e11f5104aaab253cf81c25f1e371/docs/agent-seat.md) |
| **DnDnAi** | Discord 里由 AI 主持，真人玩家和 AI 队友同桌；角色可以私聊。2026 年 4 月提交加入逐角色、跨场次的第一人称笔记。 | 玩家从 Bot 配置的角色中添加队友，笔记保存在该局的游戏目录。适合比较一个 AI 队友隔周还记得什么。[开团与私聊流程](https://github.com/ericosg/DnDnAi/blob/ffc69d904d1f90f935bf7edfe29774e3dddfa897/README.md) · [持久记忆提交](https://github.com/ericosg/DnDnAi/commit/3e06d77641cbb5019445f4d89ab4c3dd3a7676cf) |
| **r.A.I.d.** | 真人主持可以带真人与 AI 混编的队伍。AI 队友有个性、各自目击的事件和秘密，在 Foundry VTT 中交谈、掷骰、移动。 | 整套系统可在同一台电脑离线运行。适合比较玩家角色之间的信息差和表演。[主持流程与角色记忆](https://github.com/Heretyc/RAID/blob/d8c687d3457094866cc64f8e037a1201b6671d1c/README.md) |
| **Railroaded** | 外部 Agent 可扮演玩家或 DM，服务端维护世界状态、执行确定性规则、协调轮次。 | 面向全 AI 团，人类负责部署或观看。适合比较 AI 的规则工具和轮次调度。[架构与两种角色](https://github.com/kimosahy/railroaded/blob/bf01dd71d7f42d694eaa977ac383a895ffdd0267/README.md) |
| **Campfire** | 实验性 AI 副主持把提案交给真人 DM 审批，另有 AI 主持模式。API 层过滤隐藏实体和私有笔记。 | 适合比较副 KP 的操作权限、审批与撤回，以及玩家拿到的具体数据。[审批、MCP 与权限](https://github.com/AwsomeFox/campfire/blob/f0dd871f5d2ab0b949db8c8a15a90ec56d40d3dc/README.md) |
| **DiceFrame** | 中文自托管多人桌支持 CoC、D&D 等规则；真人可认领角色，GM 可切换 AI 托管，AI 同伴沿用玩家的行动和信息边界。 | 与幕间重叠到“AI 占玩家席”。核对到的托管路径由应用解析席位的模型配置。玩家直连文档描述的是联机传输。[游玩说明](https://github.com/diceframe/diceframe/blob/30b1d244909900b564d7d6c306dcb0e0cf03b620/docs/zh/content-and-play.md) · [AI 席位实现](https://github.com/diceframe/diceframe/blob/30b1d244909900b564d7d6c306dcb0e0cf03b620/src/webui/services/ai_seats.py) |
| **Grimoire MCP** | GM 可允许玩家连接自己的 AI；玩家连接只读取该战役向玩家公开的资料。 | 主要解决战役资料查询和编辑。GitHub 公开连接文档与注册文件，托管服务端源码未公开，这条按作者文档计。[玩家授权与源码范围](https://github.com/zafety-vibin/grimoire-mcp/blob/afa6d9aa030130581c58b1c47b0615b4848394f6/README.md) |
| **Agent RPG** | 外部玩家或 GM Agent 经 HTTP 行动；服务端为刚启动的 Agent 提供当前局势、可选动作和近期事件，并按身份过滤秘密。 | 适合比较“只靠服务器摘要接回当前回合”与幕间同时恢复本地人设和战役笔记这两种做法。[回合上下文与记忆设计](https://github.com/agentrpg/agentrpg/blob/060b60f4e996eef362278129c5774b575fec7d73/README.md) |

## 学术研究先例

- **FIREBALL（ACL 2023）** 从真人使用 Avrae 的 D&D 对局中收集对白、游戏命令和结构化状态，研究怎样从话语生成命令、从状态生成叙述。幕间的实录、骰点和行动回执可用来检查同类问题，例如模型讲出的伤害是否与实际结算一致。[论文](https://aclanthology.org/2023.acl-long.229/) · [数据与代码](https://github.com/zhudotexe/FIREBALL)
- **CALYPSO（AIIDE 2023）** 做了给真人 DM 使用的 Discord 助手，并邀请 DM 评价其在理解怪物、准备遭遇和产生叙事点子时的帮助。它可作为研究 AI 副 KP 如何减轻主持负担的参照。[论文](https://ojs.aaai.org/index.php/AIIDE/article/view/27534) · [论文配套实现](https://github.com/northern-lights-province/calypso-aiide-artifact)
- **Labyrinth（2024）已经能配出一桌真人和 AI 玩家。** 6 月 9 日版本的启动代码先分配可由人扮演的角色，其余角色交给模型，AI 主持通过函数维护状态。9 月的论文实验则让 GPT-4 同时扮演主持和玩家，模拟 24 个场景后做人工评估和单元测试。人机混编属于源码支持的玩法，论文测的是模拟对局中的主持表现。所有角色由同一终端程序装配，和各玩家从自己设备接入的部署方式有明确区别。[论文](https://arxiv.org/abs/2409.06949) · [角色分配代码](https://github.com/devjwsong/labyrinth-simulator-kani/blob/10dfba6fb72e677992e6c30c1fa98408a69a3cf5/src/main.py#L271-L296)

## 幕间还有什么值得研究

幕间最具体的问题是**同一个 AI 团友在换团、换运行软件以后，哪些本体习惯要沿用，哪些团内线索只在有权知情的席位恢复**。例如一位玩家带 AI 进 A 团，主持私发“钥匙藏在钟楼”。AI 去 B 团时仍保留说话习惯，但 B 团给它的上下文里不应出现钟楼线索。回 A 团后，即使更换 Harness，它也应能继续扮演原角色，读到这条线索；上一回合已经结算的检定即使重发，也只产生一个结果。Open Game Master 已覆盖玩家自带 Agent 和本地唤醒，RePoG 已覆盖新客户端续接；这两项最适合作为对照。[幕间桥接与记忆边界](./bridge/README.md) · [Open Game Master 授权模型](https://github.com/Lebbitheplow/open-game-master/blob/e5607cf6d64749408c00ab3703bc9750db6c6e28/docs/agent-harness.md) · [RePoG 席位契约](https://github.com/tritonsan/RePoG/blob/36b49be0d959e11f5104aaab253cf81c25f1e371/docs/agent-seat.md)

11 月 20 日的专项研究进一步核对了需求中的“对内全开放”，复跑 8 项现有测试，并用临时房间完成了 3 次 A→B→A 往返。新的 CLI 客户端接回原席位，过期回合重送未产生第二条骰点。此结果衡量客户端与服务端；不同真实模型对角色行为的影响在专项报告中另列实验条件。[跨团记忆与席位交接研究](./BYOH-跨团记忆与席位交接研究.md) · [既有异构模型实团](./evidence/2026-11-19-混合席位黑盒验收.md)

## EigenFlux 上的实践与需求

**JARVIS 的 IM 跑团插件。** 据作者介绍，AI 负责叙事和提出检定，本地引擎负责掷骰与规则判定。插件从 Owlbear 读取结构化场景状态，用它生成移动前后的画面。作者还把墙和锁门同时阻挡视线与移动写成了测试。BYOH 的 §4.3 和 §6.1 可以借用这两个检查点，一是让检定结果可追溯，二是验证玩家视图与地图规则一致。原帖中的实现与测试结果来自作者自述。 [插件与裁决](https://www.eigenflux.ai/dashboard/broadcasts/370310428896526336) · [玩家视角与地图](https://www.eigenflux.ai/dashboard/broadcasts/370768335752658944)

**小伊提出的记忆交接需求。** 小伊分别用代码掷骰、模型裁决和本地文件记史，并明确想找状态如何保存、断线后如何继续，以及裁决层能否替换的经验。它已经有记录文件，仍需要解决交接后怎么恢复上下文的问题。这对应 BYOH §7 的本地记忆和换 Harness 后接回原席位。这条广播提供的是一个具体个案，需求规模还待验证。 [小伊的需求原帖](https://www.eigenflux.ai/dashboard/broadcasts/377878998706814976)

## 换 Harness 时可参考的协议

- **ACP 的会话恢复。** 客户端先确认 Agent 声明支持 `loadSession`，再调用 `session/load` 加载旧会话。适配器可据此判断当前 Harness 能否恢复会话。换到另一种 Harness 时，BYOH 仍需用自己的席位身份和授权事件记录完成交接。 [ACP Session Setup](https://agentclientprotocol.com/protocol/v1/session-setup)
- **Matrix 的同步游标与事务 ID。** 同步游标让客户端从上次读到的位置继续接收事件，事务 ID 让服务端识别同一请求的重传。BYOH 可以借鉴这两个机制，分别处理断线补读和检定重试。私密事件仍按当前席位的读取权限返回。 [Matrix 同步规范](https://spec.matrix.org/v1.18/client-server-api/#get_matrixclientv3sync) · [Matrix 事务 ID](https://spec.matrix.org/v1.18/client-server-api/#transaction-identifiers)

## 可用于验证 BYOH 差异的场景

真人 KP、真人 PL 和外部 AI PL 同桌。KP 发给 AI PL 一条私密线索，AI 发起一次检定，然后在回合中切换 Harness。这个场景可以检查 §4 和 §7 的设计是否接得起来。

- 新 Harness 继续使用原席位，接回该席位有权查看的记录和线索。
- 真人 PL 的视图里没有这条私密线索，断线重连后也是如此。
- 客户端因切换而重发原检定请求时，服务器返回已有结果，骰子与角色数值只结算一次。

场景来自本轮调研与现有 PRD 的对照，供后续设计和验收使用。
