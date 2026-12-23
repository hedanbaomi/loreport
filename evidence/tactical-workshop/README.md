# 战棋编辑与动态视野验收

2026-12-23，Windows，Python 3.11.9、Pillow 9.5.0、Node 24.22.1。基线为 `20dc6968a6abfc41a5b8a2032a5ec69812587ff1`。使用回环地址、临时 SQLite 和合成战役。桌面截图为 1440 × 900，手机为 Chrome 159.0.8154.110 的 390 × 844 触摸模拟。没有操作生产站或调用外部模型。

## 截图

2026-12-24 在新建战役中重新截取首行两张编辑器画面。没有本团旧地图时，复用提示整行省略。桌面和触屏均检查了编辑器与无状态棋子中没有多余的 `null` 文本。其余截图及下方历史测试计数保持原样。

| 检查点 | 桌面 | 手机 |
| --- | --- | --- |
| 画笔拖过 D2 和 E2，撤销后重做 | [编辑器](desktop-editor.webp) | [编辑器](mobile-editor.webp) |
| B4 到 E4 穿过困难地形，走 3 步，消耗 4 格，余 2 格 | [路线](desktop-path.webp) | [路线](mobile-path.webp) |
| F4 为圆心，半径 2 格，覆盖 13 格 | [等距](desktop-area.webp) | [等距](mobile-area.webp) |
| 切换俯视，行动者和目标保持选中 | [俯视](desktop-top.webp) | [俯视](mobile-top.webp) |

同一战役的[主持画面](desktop-host.webp)可见三枚棋子。手机玩家在 B4，AI 席位在 H4，C3 有隐藏单位。下图依次显示关门、开门、再关门。再次关门后，灰蓝色地格只保留地形记忆。刷新后看不到 H4 棋子，AI 也收不到 B4 的当前位置。

| 初次抵达 | 主持开门 | 再次关门 |
| --- | --- | --- |
| ![门后全黑](mobile-fog.webp) | ![出现灯塔守卫](mobile-lit.webp) | ![地形记忆](mobile-memory.webp) |

## PR #37 扩图及审查复测

行列上限已扩到 36。对 1296 个格号逐一做双向转换，覆盖 Z、AA 和 AJ。桌面及手机触摸模拟都在编辑器画到 AJ36 并撤销，再让棋子从 Z36 走到 AJ36。原先同耗费路径绕到第 31 行，调整前后端的寻路排序后，直线耗费 10 格。手画路线仍按提交的每一步复核。

下方 Python 命令追加 `-k test_ai_diagnostics`，运行 422 项全部通过。独立审查指出两处问题，已修复并用以下命令复测。Python 108 项、Node 6 项全部通过，0 跳过。两组 Python 用例有重合。11 个浏览器脚本均通过，修正地图复制后再次运行编辑器脚本，桌面和手机均保留窗下困难地形。新增 8 × 8 像素底图配 36 × 36 格的测试，确认边界像素不会显示未授权区域。Schema 验证通过 7 份旧示例及最大地图，拒绝 6 份越界输入。

```bash
py -3.11 -B -m unittest discover -s tests -v -k test_tactical -k test_scenes -k test_helpers -k test_ai_diagnostics
node --test tests/tactical_editor_geometry.mjs
py -3.11 -B tests/tactical_workshop_browser.py
```

## 初版结果与复现

[测试清单](checks.txt)仅记录用例名和运行结果，未保留请求正文。Python 选定 402 项全部通过，0 跳过，耗时 181.732 秒。该范围覆盖战棋、战斗模板与结算，也检查了存储升级、辅助席位和桥接。没有运行全仓所有测试。

在工作树根目录用 Git Bash 执行。旧服务先创建带字符格、图例和视距的战棋存档。新服务重开同一个临时数据库后，测试比对两位用户的视图和导出，再让旧服务打包的桥接连接新服务，验证切房和回复。

```bash
baseline=$(mktemp -d)
git archive 20dc696 | tar -xf - -C "$baseline"
export PYTHONUTF8=1 BYOH_PREVIOUS_SOURCE="$(cygpath -w "$baseline")"
py -3.11 -B -m unittest discover -s tests -v \
  -k test_tactical -k test_scenes -k test_encounter -k test_site_guide \
  -k test_previous_release -k test_storage_upgrade -k test_battle \
  -k test_bridge_live -k test_turn_context -k test_game -k test_room. \
  -k test_docker_context -k test_wake_transports -k test_agent_download \
  -k test_helper -k test_settlement_receipts -k test_room_hot_paths
node --test tests/tactical_editor_geometry.mjs
```

Node 几何测试 5 项全部通过，覆盖非零地图原点、裁切、长线与开口、灯光缩放和无效输入。另用 Draft 2020-12 校验 Schema，7 张内置图和 1 张动态地图通过，1 份非法光源样例被拒绝。运行时未增加依赖。

以下 11 个 Playwright 脚本退出码均为 0，合计输出 23 条 PASS。新增两项使用本机 Chrome，旧脚本按项目惯例使用 Chromium 或 Chrome。

```bash
py -3.11 -B tests/tactical_workshop_browser.py --out evidence/tactical-workshop
py -3.11 -B tests/tactical_vision_browser.py --out evidence/tactical-workshop
for name in tactical_art tactical_chat encounter encounter_review encounter_roll tactical_grid tactical_path tactical tactical_catalog
do
  py -3.11 -B "tests/${name}_browser.py" || exit 1
done
```

- 编辑器实测用合成的 UVTT，先只应用地形，再上传已校准的选区。桌面和手机均验证选棋、移动预览、四种自定义范围、门灯状态和刷新恢复。触控拖画后首次撤销曾被滚动手势吞掉，修复后通过。
- 联机实测同时检查浏览器接收的 JSON、可见元素和 AI 桥接投影。另测伤害、治疗和状态反馈，并检查减少动画偏好。移动审批重试、临时响应后保留步耗、相同 ID 掷骰一次与桥接重连由 `test_tactical_workshop.py` 覆盖。自动结算另见 `test_encounters.py`。
- 独立复核发现临时响应会刷新移动额度，AI 标记会挤超字节预算，辅助客户端会丢失共有光照，模板遗漏了视距。修复后复核通过。没有测试实体手机、第三方导出器的全部变体或真实模型对战。

[建图及兼容性说明](../../docs/tactical-maps.md) · [上游源码、算法与授权范围](../../docs/tactical-references.md)
