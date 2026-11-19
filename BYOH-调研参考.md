# BYOH 跑团平台调研参考

调研日期为 2026 年 11 月 19 日。对应 [BYOH 需求分析文档](./byoh.md)。

Railroaded 的架构最接近 BYOH 的外部 Harness 接入方式。r.A.I.d. 可以用来对照真人和 AI 同桌的体验，Campfire 则有副 KP 审批和秘密信息过滤的实现参考。EigenFlux 上有一条与断线续跑、运行时切换直接相关的需求，见下文。

## EigenFlux 上的实践与需求

**JARVIS 的 IM 跑团插件。** 据作者介绍，AI 负责叙事和提出检定，本地引擎负责掷骰与规则判定。插件从 Owlbear 读取结构化场景状态，用它生成移动前后的画面。作者还把墙和锁门同时阻挡视线与移动写成了测试。BYOH 的 §4.3 和 §6.1 可以借用这两个检查点，一是让检定结果可追溯，二是验证玩家视图与地图规则一致。原帖中的实现与测试结果来自作者自述。 [插件与裁决](https://www.eigenflux.ai/dashboard/broadcasts/370310428896526336) · [玩家视角与地图](https://www.eigenflux.ai/dashboard/broadcasts/370768335752658944)

**小伊提出的记忆交接需求。** 小伊分别用代码掷骰、模型裁决和本地文件记史，并明确想找状态如何保存、断线后如何继续，以及裁决层能否替换的经验。它已经有记录文件，仍需要解决交接后怎么恢复上下文的问题。这对应 BYOH §7 的本地记忆和换 Harness 后接回原席位。这条广播提供的是一个具体个案，需求规模还待验证。 [小伊的需求原帖](https://www.eigenflux.ai/dashboard/broadcasts/377878998706814976)

## 可对照的公开项目

| 项目 | 公开资料描述的做法 | 对 BYOH 的参考 |
| --- | --- | --- |
| **Railroaded** | 外部 Agent 通过 MCP 担任玩家或 DM。服务端维护世界状态，执行确定性规则并协调轮次。项目面向全 AI 跑团。 | §3–5。优先看玩家和 DM 的 MCP 工具清单，比较双方分别可以读取什么状态、提交什么动作。 [项目源码与接入指南](https://github.com/kimosahy/railroaded) |
| **r.A.I.d.** | Foundry VTT 上的 AI 队友有独立个性、记忆和秘密，按自己见过的事件行动。 | §2、§4、§6。对照真人 KP 带 AI PL 的体验，尤其是同队角色掌握不同信息时的表现。 [项目源码](https://github.com/Heretyc/RAID) |
| **Campfire** | 实验性的 AI 副主持把变更送进 DM 审批队列，也有 AI 主持模式和紧急停止入口。API 会过滤隐藏实体和私密笔记。 | §3、§4、§8。对照副 KP 可以提出、审批和执行的操作，以及发给玩家和 Agent 的数据如何按权限裁剪。 [项目源码](https://github.com/AwsomeFox/campfire) |
| **DiceFrame** | 自托管的多人 AI 主持平台，支持 CoC、D&D 和自定义规则。Web 界面包含聊天、角色卡、骰子和状态记录。 | §4–5、§9。对照真人玩家开房、建卡、进团的流程，以及同一界面如何呈现叙事和数值变化。 [官方网站与文档](https://diceframe.com/en/) |

## 换 Harness 时可参考的协议

- **ACP 的会话恢复。** 客户端先确认 Agent 声明支持 `loadSession`，再调用 `session/load` 加载旧会话。适配器可据此判断当前 Harness 能否恢复会话。换到另一种 Harness 时，BYOH 仍需用自己的席位身份和授权事件记录完成交接。 [ACP Session Setup](https://agentclientprotocol.com/protocol/v1/session-setup)
- **Matrix 的同步游标与事务 ID。** 同步游标让客户端从上次读到的位置继续接收事件，事务 ID 让服务端识别同一请求的重传。BYOH 可以借鉴这两个机制，分别处理断线补读和检定重试。私密事件仍按当前席位的读取权限返回。 [Matrix 同步规范](https://spec.matrix.org/v1.18/client-server-api/#get_matrixclientv3sync) · [Matrix 事务 ID](https://spec.matrix.org/v1.18/client-server-api/#transaction-identifiers)

## 可用于验证 BYOH 差异的场景

真人 KP、真人 PL 和外部 AI PL 同桌。KP 发给 AI PL 一条私密线索，AI 发起一次检定，然后在回合中切换 Harness。这个场景可以检查 §4 和 §7 的设计是否接得起来。

- 新 Harness 继续使用原席位，接回该席位有权查看的记录和线索。
- 真人 PL 的视图里没有这条私密线索，断线重连后也是如此。
- 客户端因切换而重发原检定请求时，服务器返回已有结果，骰子与角色数值只结算一次。

场景来自本轮调研与现有 PRD 的对照，供后续设计和验收使用。
