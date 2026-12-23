# 行动演出、场景和私下审核验收

这里的画面来自临时站点里的合成战役「末班钟声」。Chrome 桌面窗口为 1440×900，触屏仿真为 390×844。截图直接取自运行中的战斗面板，每次实际掷骰的数值可不同。

| 观察点 | Chrome 截图 |
| --- | --- |
| 火球从玉灯法师的灯前飞出，到落点才膨胀 | [起手](desktop-cast.webp) · [爆开](desktop-fire.webp) · [手机](mobile-fire.webp) |
| 不同动作与作用位置 | [银光锐语](desktop-silver.webp) · [闪电束](desktop-lightning.webp) · [护盾](desktop-ward.webp) |
| 可见空地之间的传送 | [自定义道具与外观](mobile-choice.webp) · [两端银雾](desktop-teleport.webp) |
| 场景和待办 | [夜幕与灯光](desktop-night.webp) · [战斗中核对改卡](desktop-card.webp) |

## 如何复查

从仓库根目录执行下列命令。使用本机 Python 3.11、Playwright、Chrome、Node。所有应用写操作都指向独立测试站点，不需要模型凭据。

```bash
node --test tests/tactical_cues.mjs tests/tactical_editor_geometry.mjs
py -3.11 -B -m unittest discover -s tests -v -k test_host_approvals -k test_auto_host.PackagedHostTests -k test_decision_wake
py -3.11 -B tests/tactical_effects_browser.py --out evidence/tactical-effects
for suite in tactical_workshop tactical_vision tactical_grid tactical_path tactical tactical_art tactical_chat tactical_catalog encounter encounter_roll encounter_review table_notifications phone_table card_actions; do
  py -3.11 -B "tests/${suite}_browser.py" || exit 1
done
```

- Node 10 项通过。包含首屏、重复、先隐藏后恢复、动作标签精确匹配、格号 AJ36、投射距离、UVTT 和裁切。
- 首轮 Python 接单专项 16 项通过。站点打包的桥接在临时房间实际领取改卡和传送任务，按指定编号回执。未连接真实模型或真实群聊。另测只唤醒一个主持、忙碌时排队、撤回、重复提交、草稿、断线、手动模式和私密内容隔离。
- 独立审查后，`py -3.11 -B -m unittest discover -s tests -k test_host_approvals.PrivateApproval -k test_agent_report.AgentReportTests.test_private_application -v` 14 项通过，覆盖过期心跳、棋子投影、私下审核禁用图片和大厅最后回复。不同轮次有重复覆盖。
- 上面 15 个浏览器脚本通过。新脚本检查 12 种画法、移动和传送、普通步行没有演出层、切换视角、失去目标、刷新、减少动态效果、音效开关、战棋内审卡和桌顶提醒。手机为 Chrome 触屏仿真，未在实体机试听。
- 演出图集可通过 `node evidence/tactical-effects/combustion.mjs` 重新生成，需本机提供 FFmpeg。视觉层不调用房间写接口。来源与授权见[参考清单](../../docs/tactical-references.md#本次演出和场景素材)。

传送来源是可选说明，不校验法术、种族或道具名称。地图管理员自行决定是否开放自主传送。距离、使用次数、法术位、抗性等规则保留给本团裁定。新私下审核任务需要新版监听器，点名或手动模式不会自动接单。若 AI 未提交决定，申请保持待审。
