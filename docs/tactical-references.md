# 幕间战棋的实现参考

主持人需要能快速改图，玩家需要看清自己能走到哪里、正在量什么、谁的回合到了。优先改进本地编辑、测距和选中反馈。这三件事都能沿用[战棋 v1](tactical-maps.md) 的格号和本席投影。本轮为门和视野扩展了场景字段。楼层仍由主持分图切换。

下文区分上游实现和幕间建议。成本按改动范围估算，低指单一前端工具，中指多处交互或渲染需要联动，高指涉及持久化、权限或多端协议。源码链接固定到本次读取的提交。三个产品的文档链接会随上游更新。此次只做静态阅读，未运行上游应用，也未引入代码、地图或美术。

## 本轮实际复用

| 幕间实现 | 来源与改动 |
| --- | --- |
| `tactical.py` 的路线与 AI 可达格 | 复用仓库现有 Dijkstra 搜索及占格规则。预览仅使用本席地图和可见棋子，提交时按真实地图复核。 |
| `tactical.py` 的视线和照明 | 参考 Amit Patel 在 [Red Blob Games 的网格线算法](https://www.redblobgames.com/grids/line-drawing/#supercover)和[可见性说明](https://www.redblobgames.com/articles/visibility/)。按整数交点关系自行实现 Python 遍历，经过格角时要求两侧都通透。灯光和视距分别计算。 |
| `web/v3/js/tactical-editor-geometry.js` | 参照 [Arkenforge 的通用 VTT 字段说明](https://arkenforge.com/universal-vtt-files/)处理来源坐标、墙线、门户与光源。自行实现按选区边界切分线段的转换。 |
| 图片处理和战斗展示 | 复用本项目的上传权限与 Pillow 像素遮罩。沿用现有棋子、背景和公开怪物图鉴的[署名与来源](tactical-maps.md#角色立绘与公开怪物图鉴)。截图来自本项目内置素材和合成战役。 |

没有复制四个上游仓库的源码或商业 VTT 的专有实现，也没有下载它们的美术作为游戏资源。下文列的是移植评估。格边墙和多楼层方案需要额外协议，当前实现使用单格门窗。

## 本次演出和场景素材

| 对照模块 | 借鉴内容与移植成本 |
| --- | --- |
| Glenmoor Story，MIT。[动作分段](https://github.com/hyunghwan/glenmoor-story/blob/f9b3f77b7e091a31fc437246a0c9489913e996c0/src/game/scenes/BattleScene.ts#L2702-L2735)、[施放颜色与地形响应](https://github.com/hyunghwan/glenmoor-story/blob/f9b3f77b7e091a31fc437246a0c9489913e996c0/src/game/scenes/battle/scene-effects.ts#L51-L90) | 分离起手、落点和状态反馈。成本中。幕间使用投影格心和立绘锚点，飞行时长跟随距离，独立处理卡面变化。未引入 Phaser、技能系统、美术或音频。 |
| PlanarAlly，MIT。[光晕及形状裁剪](https://github.com/Kruptein/PlanarAlly/blob/8b929895a1279b53d1fdd436d5316e34db9ec612/client/src/game/rendering/auras.ts#L21-L52)、[光照与可见层](https://github.com/Kruptein/PlanarAlly/blob/8b929895a1279b53d1fdd436d5316e34db9ec612/client/src/game/layers/variants/fowLighting.ts#L94-L140) | 光照裁剪用幕间原有的服务端 `lit` 和分席视野。客户端仅在可见亮格上根据已知灯的位置着色。成本中，须适配两种投影和夜景。 |
| GameTable，MIT。[画布与迷雾合成](https://github.com/mnavas/gametable/blob/d7c4372737da7caf3c9ef465faf30e19ef542be4/web/components/TableCanvas.tsx#L330-L386) | 分开处理地图与独立画布。成本低。幕间把短时演出放到视口画布上，限制像素总数，切图、撤权或结束后清理。 |
| MapTool，AGPL v3。[光源位置覆盖层](https://github.com/RPTools/maptool/blob/4b9450efb946528609d43d5d239c302e99178159/src/main/java/net/rptools/maptool/client/ui/zone/LightSourceIconOverlay.java#L24-L37) | 按地图光源位置放置图标。成本低，幕间用场景物件层排序与淡出。仅参考交互，未移植 Java 代码或图标。 |

新增的 `fixtures.svg` 和 `silk.svg` 是本项目为门、窗、灯和蛛网绘制的矢量素材。火焰与雾气是[本项目生成脚本](../evidence/tactical-effects/combustion.mjs)计算的两套 24 帧图。脚本离线调用 FFmpeg 编码 WebP。运行时只使用浏览器 Canvas 2D、CSS 和 Web Audio。其余武器、光束、冰晶、护盾与传送效果直接用几何和声波合成。沿用仓库的内置立绘和背景。本次未引入外部代码、现成特效包、游戏原声或商用平台素材。

## 主持人从哪里开始

[Owlbear Rodeo 入门](https://docs.owlbear.rodeo/docs/getting-started/)把预设战场和自备地图放在创建场景这一步。[Foundry 画布](https://foundryvtt.com/article/canvas-layers/)按背景、瓦片、角色、墙和光源等对象组织工具，[战斗追踪器](https://foundryvtt.com/article/combat/)允许单独管理参战者、先攻和场景关联。[PlanarAlly 文档](https://www.planarally.io/docs/)还区分建图和游玩模式。

幕间已有样例、JSON 和先攻绑定。建议让主持人从空白格或样例进入同一份草稿，切换地形、棋子、迷雾工具时保留视口和未提交内容。预览用主持视角并明确标识，创建时才提交一次 `scene.tactical`。战斗中点先攻条定位本席可见棋子，没有绑定则保留原先攻操作。切图不清表，清表不删图。

## Glenmoor Story 的格子、行动和编辑器

- [投影函数](https://github.com/hyunghwan/glenmoor-story/blob/f9b3f77b7e091a31fc437246a0c9489913e996c0/src/game/iso.ts#L16-L73)先按四分之一圈旋转格坐标，再用列行之差算横向位置、列行之和算纵向位置，最后扣除高程偏移。[战场场景](https://github.com/hyunghwan/glenmoor-story/blob/f9b3f77b7e091a31fc437246a0c9489913e996c0/src/game/scenes/BattleScene.ts#L381-L397)共用视图参数投影格心与菱形。幕间可让俯视和斜视共用格号，路径、指针命中和棋子脚底都走同一组变换。中等成本，重点测非方形地图、边角、多格棋子和缩放后点选。
- [可达格搜索](https://github.com/hyunghwan/glenmoor-story/blob/f9b3f77b7e091a31fc437246a0c9489913e996c0/src/game/runtime-sim.ts#L496-L562)从起点按累计代价扩展，记录各格最低代价和路径，检查通行、占用和攀爬限制。[攻击演出](https://github.com/hyunghwan/glenmoor-story/blob/f9b3f77b7e091a31fc437246a0c9489913e996c0/src/game/runtime-sim.ts#L117-L235)把交锋和演出步骤分开。幕间可以把可达区、悬停路径、目标范围分色显示，保留 `tactical.py` 对实际移动的复算。演出只消费本席收到的新骰点，刷新不重放，预览不结算。直接引进职业、反击和伤害公式会与本团战斗模板冲突。
- [编辑器状态](https://github.com/hyunghwan/glenmoor-story/blob/f9b3f77b7e091a31fc437246a0c9489913e996c0/tools/level-editor/src/lib/editorState.ts#L12-L66)先枚举笔刷覆盖点，再分别改地形和高程；[单位操作](https://github.com/hyunghwan/glenmoor-story/blob/f9b3f77b7e091a31fc437246a0c9489913e996c0/tools/level-editor/src/lib/editorState.ts#L146-L232)独立处理放置、移除和移动。幕间建议把一次按下至松开合并成一次撤销，取消手势恢复原稿。中等成本，需验证拖出画布、触屏滚动、切换工具及 JSON 往返后格号与单位引用一致。

## MapTool 的棋子、状态和尺子

[Token](https://github.com/RPTools/maptool/blob/4b9450efb946528609d43d5d239c302e99178159/src/main/java/net/rptools/maptool/model/Token.java#L1771-L1819)保存实例状态，[CampaignProperties](https://github.com/RPTools/maptool/blob/4b9450efb946528609d43d5d239c302e99178159/src/main/java/net/rptools/maptool/model/CampaignProperties.java#L279)提供战役级状态图层定义，[TokenStateFunction](https://github.com/RPTools/maptool/blob/4b9450efb946528609d43d5d239c302e99178159/src/main/java/net/rptools/maptool/client/functions/TokenStateFunction.java#L99-L143)按战役登记的名称检查状态。幕间可将本席已有状态绘成图标，展开显示原名与来源。显示层不推断生命值，新增或移除效果仍经角色卡或战斗模板。成本低，尤其要测同名棋子与隐藏状态。

[MeasureTool](https://github.com/RPTools/maptool/blob/4b9450efb946528609d43d5d239c302e99178159/src/main/java/net/rptools/maptool/client/tool/MeasureTool.java#L99-L194)在网格上使用路径计算器，支持中途拐点；自由地图另存折线路径。幕间可先做本地尺子，明确区分两种读数。攻击距离取双方占格间最近的切比雪夫距离，行走代价沿路径逐步累计。两格直线间若有墙，射程读数仍可为两格，能否穿墙另行裁定。测量本身不移动棋子、不消耗行动。单段尺子成本低，多段与触屏撤点成本中等。

## PlanarAlly 的楼层、门与视野

[楼层排序](https://github.com/Kruptein/PlanarAlly/blob/8b929895a1279b53d1fdd436d5316e34db9ec612/client/src/game/layers/floor.ts#L5-L15)遍历楼层及其画布，更新堆叠顺序、可见性和重绘标记。[墙体等形状的遮挡属性](https://github.com/Kruptein/PlanarAlly/blob/8b929895a1279b53d1fdd436d5316e34db9ec612/client/src/game/systems/properties/vision.ts#L5-L25)按楼层维护阻挡对象。[门](https://github.com/Kruptein/PlanarAlly/blob/8b929895a1279b53d1fdd436d5316e34db9ec612/client/src/game/systems/logic/door/index.ts#L157-L190)能分别切换移动、视线或两者。这样可以表达能看穿但不能通过的栅栏。

[视野计算](https://github.com/Kruptein/PlanarAlly/blob/8b929895a1279b53d1fdd436d5316e34db9ec612/client/src/game/vision/te.ts#L26-L55)沿受约束的三角网生成可见多边形，并单独处理能看见表面却看不到背后的物体。[视野层](https://github.com/Kruptein/PlanarAlly/blob/8b929895a1279b53d1fdd436d5316e34db9ec612/client/src/game/layers/variants/fowVision.ts#L17-L46)按具有视野权限的棋子绘制，[照明层](https://github.com/Kruptein/PlanarAlly/blob/8b929895a1279b53d1fdd436d5316e34db9ec612/client/src/game/layers/variants/fowLighting.ts#L54-L116)另算环境光。幕间可先分离地形、棋子和临时提示的重绘。若引入动态门，建议用格边表示门，服务端先更新通行与遮挡，再按席裁剪地图、路径、事件和 AI 局部图。光效只能画在已授权区域。成本高，必须覆盖门两侧不同席位、转角遮挡、关门后重连和旧缓存失效。

[存档上传](https://github.com/Kruptein/PlanarAlly/blob/8b929895a1279b53d1fdd436d5316e34db9ec612/client/src/dashboard/games/ImportGame.vue#L39-L64)先查询分片上限，[服务端迁移](https://github.com/Kruptein/PlanarAlly/blob/8b929895a1279b53d1fdd436d5316e34db9ec612/server/src/export/campaign.py#L577-L610)按地点、楼层、图层重建关系。这是战役存档导入。幕间 v1 可以先用独立场景表达楼层，保留显式切图；要支持跨层视线和单位穿层，还需设计楼梯对应关系、行动消耗和双方可见性。

## GameTable 的素材、多人同步和导入导出

[连接快照](https://github.com/mnavas/gametable/blob/d7c4372737da7caf3c9ef465faf30e19ef542be4/backend/app/routers/ws.py#L31-L60)为主持与玩家构建不同结构，玩家只收到已揭示的雾区和非隐藏棋子。[移动处理](https://github.com/mnavas/gametable/blob/d7c4372737da7caf3c9ef465faf30e19ef542be4/backend/app/routers/ws.py#L162-L198)核对战役、锁定和席位归属，[广播](https://github.com/mnavas/gametable/blob/d7c4372737da7caf3c9ef465faf30e19ef542be4/backend/app/realtime.py#L48-L78)支持只发主持或另传玩家数据。幕间已有按席投影和长轮询，直接沿用即可。仅分主持与玩家两类无法覆盖副主持、私有地图和 AI 任务授权。验收时要对照首次进入、移动后增量、掉线重连三种结果。

[受限素材读取](https://github.com/mnavas/gametable/blob/d7c4372737da7caf3c9ef465faf30e19ef542be4/backend/app/routers/uploads.py#L23-L42)核对战役所有者。[导出](https://github.com/mnavas/gametable/blob/d7c4372737da7caf3c9ef465faf30e19ef542be4/backend/app/bundle.py#L61-L108)收集文件并替换引用，[导入](https://github.com/mnavas/gametable/blob/d7c4372737da7caf3c9ef465faf30e19ef542be4/backend/app/bundle.py#L231-L321)定位清单、检查成员并分别处理公开和受限资源。幕间可先只导出可复用布局，列出缺失素材，要求在目标房间重新绑定人物和私有立绘。完整跨团包成本高，需限制文件数和解压量，拒绝越界路径，逐项重建引用，失败时不发布半张地图。

## 代码与素材许可

[README 中的致谢](../README.md#战棋设计致谢)记录了设计参考。核对上述版本及幕间的战棋实现后，未发现随幕间分发的上游代码或美术。今后若引入 PlanarAlly、GameTable 或 Glenmoor Story 的软件副本或实质性部分，应按 [MIT 许可](https://opensource.org/license/mit)随副本保留原版权声明和许可声明。只列项目名或仓库链接无法代替这些声明。MapTool 的[测距工具](https://github.com/RPTools/maptool/blob/4b9450efb946528609d43d5d239c302e99178159/src/main/java/net/rptools/maptool/client/tool/MeasureTool.java#L1-L14)等源文件标明适用 AGPL 第 3 版或更高版本。

| 项目 | 根许可 | 美术和内容的核查范围 |
| --- | --- | --- |
| PlanarAlly | [MIT](https://github.com/Kruptein/PlanarAlly/blob/8b929895a1279b53d1fdd436d5316e34db9ec612/LICENSE) | [字体目录](https://github.com/Kruptein/PlanarAlly/blob/8b929895a1279b53d1fdd436d5316e34db9ec612/client/src/core/fonts/LICENSE.txt)另附 Apache 2.0。未确认其他插画可单独分发。 |
| MapTool | [AGPL v3](https://github.com/RPTools/maptool/blob/4b9450efb946528609d43d5d239c302e99178159/LICENSE) | 本次只参考交互与职责划分，未核准图标、品牌和地图的独立使用权。 |
| GameTable | [MIT](https://github.com/mnavas/gametable/blob/d7c4372737da7caf3c9ef465faf30e19ef542be4/LICENSE) | [内容说明](https://github.com/mnavas/gametable/blob/d7c4372737da7caf3c9ef465faf30e19ef542be4/content/README.md#L7-L16)将示例冒险 The Sunless Shrine 标为 CC BY 4.0。该声明不能代表任意上传素材。 |
| Glenmoor Story | [MIT](https://github.com/hyunghwan/glenmoor-story/blob/f9b3f77b7e091a31fc437246a0c9489913e996c0/LICENSE) | [项目说明](https://github.com/hyunghwan/glenmoor-story/blob/f9b3f77b7e091a31fc437246a0c9489913e996c0/README.md)明确区分第三方美术与音频，[素材清单](https://github.com/hyunghwan/glenmoor-story/blob/f9b3f77b7e091a31fc437246a0c9489913e996c0/docs/assets/asset-replacement-manifest.md#L45-L105)逐项列出来源及 CC0 标记。 |

如后续选用具体素材，需逐件核对原始发布页、授权范围和署名要求，并在幕间素材索引中记录来源与改动。
