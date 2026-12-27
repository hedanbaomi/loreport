"""Private, bounded diagnostics shared by the seat bridge and delegated helper.

Only local literals reach callers. Never interpolate a server response, URL, IDs,
a parameter supplied by a model, or the content of a card into a diagnostic.
"""

import http.client
import json
import re
import socket
import ssl

MAX_BODY = 4096

_STATUS = {
    400: ("bad_request", "请求参数或当前游戏状态不符合要求。请按指令格式核对 data。"),
    401: ("authorization_expired", "登录或席位租约已失效。请检查当前绑定，恢复授权后再同步。"),
    403: ("forbidden", "当前席位、任务或授权范围不允许这项操作。请刷新状态并核对权限。"),
    404: ("unavailable", "目标不存在或当前不可见。请从本团最新可见列表重新选择，勿猜测编号。"),
    405: ("method", "请求方法不匹配。请检查客户端与服务端版本。"),
    408: ("request_timeout", "请求超时。请检查网络与服务状态。"),
    409: ("state_changed", "状态或版本冲突。请刷新当前席位和目标版本，再核对原操作。"),
    410: ("expired", "请求或资源已失效。请刷新当前任务，不要沿用旧引用。"),
    413: ("too_large", "请求体过大。请按接口限制缩小文件或内容，保留必要字段。"),
    415: ("media_type", "不支持该内容类型。请检查 JSON 请求头或附件格式。"),
    422: ("invalid_fields", "字段校验失败。请检查参数类型、范围和互斥字段。"),
    429: ("rate_limited", "请求过于频繁。请等待限流解除，避免连续提交。"),
    500: ("internal_error", "服务端处理异常。请稍后检查服务状态。"),
    501: ("unsupported", "服务端不支持此接口或方法。请核对客户端及服务端版本。"),
    502: ("bad_gateway", "网关未收到有效的上游响应。请检查上游服务或代理。"),
    503: ("service_unavailable", "服务暂时不可用。请等待服务恢复。"),
    504: ("gateway_timeout", "网关等待上游响应超时。请检查上游负载和连接。"),
    520: ("origin_error", "代理收到异常源站响应。请检查源站和反向代理。"),
    521: ("origin_refused", "源站拒绝了代理连接。请检查源站服务。"),
    522: ("origin_connect_timeout", "代理连接源站超时。请检查源站网络与负载。"),
    523: ("origin_unreachable", "代理无法到达源站。请核对源站地址与网络。"),
    524: ("origin_timeout", "源站连接后响应超时。请检查上游服务与负载。"),
    525: ("origin_tls", "代理与源站的 TLS 握手失败。请核对证书与 HTTPS 服务。"),
    526: ("origin_certificate", "源站证书校验失败。请核对证书、域名和有效期。"),
}
_UNKNOWN = "提交结果未确认。先核对原回执，只能用相同操作 ID 和原参数重试，勿重复掷骰或扣值。"
_CHANGED = "请刷新战斗状态，沿用已经完成的骰点和结算。"
_PERMISSION = {
    "cards": "角色卡管理",
    "combat": "战斗管理",
    "map": "地图管理",
    "scenes": "场景管理",
    "npc": "NPC 管理",
    "modules": "模组管理",
    "chat": "发言管理",
    "ledger": "台账管理",
    "secrets": "秘密管理",
    "drafts": "草稿审核",
}
# A code identifies one corrective action. The remaining literals are exact
# responses from compatible servers. Dynamic text is discarded even on a match.
_RULES = {
    "action_id_conflict": (
        "同一操作 ID 已用于另一组参数。先查原回执，不要改参数重放或换号补投。",
        "同一操作 ID 的参数已改变",
    ),
    "invalid_data": (
        "请在 data 内提交对象，核对必填字段及类型。",
        "操作参数必须是对象",
        "操作参数须为对象",
        "操作参数无效",
        "缺少参数或格式不正确",
        "请求必须是 JSON 对象",
    ),
    "job_closed": ("任务已结束或本席无权回复。停止本批操作，重新同步当前任务。", "任务已结束或无权回复"),
    "puzzle_unavailable": (
        "本次不能附卡。请同步当前任务，仅在场内主持回复明确支持时附卡，勿把谜底写进正文。",
        "本次回复不支持互动卡片",
        "当前无法发出互动卡片，请核对主持身份和战役状态",
        "互动卡片仅限 AI 主持通过受托回复发布",
    ),
    "not_in_batch": (
        "该 request 不属于本批。只处理当前任务的 rulingRequests 和待裁定编号，不要抢先处理下一批。",
        "仅可处理本批收到的战棋裁定请求",
    ),
    "rulings_pending": (
        "本回合仍有战棋动作待裁定。先核对 active.pending 并完成原请求，勿推进回合。",
        "尚有本回合的战棋行动待裁定，请先处理",
        "请先处理上一场尚未裁定的动作",
        "请先处理此战棋地图的待裁定动作",
    ),
    "player_turn": (
        "玩家还没有明确结束行动。等待本人结束，不要替玩家推进回合。",
        "请等待玩家主动结束行动，主持裁定不能代为推进回合",
    ),
    "turn_finish_only": (
        "权限变更前已有操作执行。本任务只能回复或由行动人提交 game.end_turn，不能重做动作。",
        "已有操作执行，当前仅可由本人结束行动或回复",
    ),
    "end_already_staged": (
        "本批已有结束行动或响应的指令。保留原指令，提交收尾回复，不要再次结束。",
        "一份草稿只能结束一次行动或临时响应",
    ),
    "host_followup": (
        "已有新的发言或骰点在排队。提交本批裁定，等下一批补充后再判断是否推进。",
        "还有后续消息或骰点排队，请先处理补充",
    ),
    "advance_final": (
        "已暂存回合推进，本轮只能提交收尾回复。不要追加掷骰或第二次推进。",
        "交接草稿的回合推进必须是最后一个操作",
        "交接草稿中已有回合推进操作",
    ),
    "ruling_only": (
        "本次任务只有裁定权限。先完成本批回复，按最新先攻表和下一项主持任务继续，不要让已结束的玩家重复结束。",
        "当前主持任务只能裁定，不能代为推进回合",
    ),
    "player_response": ("正在等待玩家临时响应。处理响应窗口后再继续。", "请等待玩家完成临时响应"),
    "await_roll": (
        "正在等待真人掷骰。请等待本人完成，保留已有骰点，不代投、不推进。",
        "正在等待玩家掷骰，请完成后继续，或由主持取消本次等待",
        "已有新的玩家掷骰请求，请核对最新回合后再操作",
    ),
    "roll_expired": (
        "掷骰请求已完成或失效。刷新 rollRequests，勿重复投骰。",
        "待投骰子已失效",
        "这次掷骰已完成或取消",
        "该次等待已失效",
    ),
    "wrong_roller": (
        "此骰只能由收到提示的真人本人点击。请等玩家操作。",
        "只能点击本人收到的骰子",
        "只能由收到提示的真人玩家点击掷骰",
        "只能投自己的先攻",
    ),
    "already_used": (
        "动作栏已使用或该动作已经结算。请查原回执，勿再扣血、消耗资源或重掷。",
        "本回合已经使用该动作栏，请勿重复结算",
        "该动作已经结算",
    ),
    "already_advanced": (
        "本次交接已推进。只可提交收尾回复，勿再次推进。",
        "本次交接已经推进，只能提交收尾回复",
    ),
    "not_actor": (
        "当前未获准操作这个棋子。核对当前单位、控制席位和反应窗口。",
        "只能使用当前获准行动的棋子",
        "当前不能操作该棋子",
        "无权结束此单位的行动",
        "请等主持人点名或轮到你行动",
    ),
    "reaction_window": ("反应窗口尚未开放。等待主持开启本席响应窗口。", "请等待主持开启你的响应窗口后使用反应"),
    "wrong_phase": (
        "当前不在可行动的战斗阶段。请核对 mode、先攻和当前单位。",
        "请先进入战斗轮",
        "当前没有行动单位",
        "没有可行动单位",
        "当前没有可结束的行动",
        "该单位已结束行动",
    ),
    "archived": (
        "战役已暂停或封存。请核对房间状态，暂停场内操作。",
        "当前只开放场外交流和档案查阅",
        "AI 已冻结",
        "AI 自动响应已暂停",
    ),
    "host_busy": (
        "主持或当前发言批次仍忙。等待当前任务完成后再同步。",
        "主持正在处理其他任务，请稍后再试",
        "AI 连续发言已达上限",
    ),
    "save_attribute": (
        "attribute 要填目标卡上的豁免总加值键，例如「敏捷豁免」。核对原规则与整数 dc。",
        "请使用 NPC 卡上的明确豁免总加值键",
        "请核对目标豁免总加值键和整数 DC",
        "豁免属性与确认过的规则不符",
    ),
    "save_dc": (
        "请用已确认的整数 dc。模板中 dc 和 dcKey 只能选一项，不要自行改 DC。",
        "请使用已确认的 DC",
        "豁免难度只能指定一个来源",
    ),
    "save_target": (
        "单体需沿用原目标。范围豁免的 targets 仅填本场不重复的 NPC 棋子 ID，真人豁免交本人。",
        "单体豁免须对应原目标",
        "仅限不同的 NPC 目标，真人豁免请交给本人",
    ),
    "save_exists": (
        "原待办已投过、已过期或不能发起豁免。查看 saves 和 priorRolls，禁止再投。",
        "该项已有豁免结果，请使用原骰点",
        "此项已有骰点、已过期或不支持主持发起豁免，请核对原记录",
    ),
    "save_result": (
        "伤害动作需按确认的规则填 onSave，减半用 half，免除用 negate。",
        "请指定成功时伤害减半或免除",
        "成功后的效果与确认过的规则不符",
    ),
    "damage_conflict": (
        "模板已有 formula。省略固定伤害 damage，由服务器掷一次伤害骰。",
        "使用模板伤害骰时不能另填固定伤害",
    ),
    "damage_unknown": (
        "缺少明确伤害依据。先询问主持或查规则，只有确定为固定值时才填整数 damage。",
        "缺少确切的伤害规则，请核对后再裁定",
    ),
    "save_only": (
        "非伤害动作只投豁免，省略 damage 和 onSave。查看 saves 后再裁定效果。",
        "非伤害动作只投豁免，后续效果由主持裁定",
    ),
    "rule_changed": (
        "战场、模板或回合已变化。" + _CHANGED,
        "战场或回合已变更，请刷新后重选",
        "战斗模板已变化",
        "模板已变化，请刷新后重试",
        "草案已更新或已处理",
        "请核对当前战场和裁定结果",
    ),
    "action_unknown": (
        "未找到可用动作。核对 action 的原下标或本人 cardAction 原名，卡面改动后重新确认。",
        "本单位没有该动作",
        "本单位没有该卡面动作",
        "请选择一项当前卡面动作，档案变更后请主持重新核对",
    ),
    "insufficient_resource": ("动作资源不足。请核对来源卡上的 resource 和 cost，请勿强行扣值。", "动作资源不足"),
    "out_of_range": (
        "目标超出动作范围。核对双方当前格和地图每格距离，不要修改模板射程。",
        "目标超出已确认的作用距离",
    ),
    "target_unavailable": (
        "目标不可用。请在当前可见棋子中重新核对位置、视线和绑定。",
        "目标不可见或被阻挡",
        "目标不可用",
        "棋子不可用",
        "棋子不可见",
        "目标已经移动，请重新选中当前棋子",
        "目标不在此战斗或绑定已变更",
        "无法裁定不可见的棋子",
    ),
    "save_targets": (
        "范围豁免的 targets 填 1 至 32 个不同的 NPC 棋子 ID，不用卡号或名字。",
        "请逐一列出受影响的 NPC 棋子 ID，不要重复",
    ),
    "rule_mismatch": (
        "规则版本或检定参数不匹配。核对本团最新 ruleGuide 和原回执，停止本轮操作，不要改用其他版本或重复掷骰。",
    ),
    "wrong_ruleset": (
        "检定与本团规则不符。确认 D&D 或 CoC，勿在 CoC 中套用 D&D 豁免。",
        "当前模板不使用 D&D 豁免",
        "动作检定与本团规则不符",
        "效果与本团规则不符",
    ),
    "roll_expression": (
        "expression 应为有效骰式，例如 2d6+3 或 1d20-1。不要在公式里写描述。",
        "骰式格式应为 2d6+3 或 1d20-1",
        "无效骰式",
        "无效宏骰式",
    ),
    "roll_limit": (
        "骰子数量、面数或修正超出限制。请核对 expression、modifier 和额外骰。",
        "骰子数量或面数超出范围",
        "检定修正超出范围",
        "修正值过大",
    ),
    "advantage": (
        "请核对检定规则。优势或劣势只指定一次，CoC 奖惩骰与 D&D 优势不可混用。",
        "优势或劣势只需指定一次",
        "优势状态无效",
        "骰式与面板选择的优势或劣势冲突",
        "奖惩骰或优势与检定不符",
        "先攻优劣势无效",
    ),
    "adjustment": (
        "额外调整仅适用于 d20 检定和豁免。请核对 adjustment 的符号及骰式。",
        "掷骰额外调整应为带符号的数值或骰式",
        "额外调整仅适用于 d20 检定和豁免",
    ),
    "roll_attribute": ("找不到对应属性。按当前卡上的实际名称核对 card 和 attribute，勿猜加值。", "属性不存在"),
    "roll_location": (
        "手动增减或送审时，请把原骰点编号放在 data.change.roll，移除 data.roll。核对是否已结算，勿重掷或重复扣值。",
        "数值变更的骰点编号应放在 change.roll",
    ),
    "roll_duplicate": (
        "已投过先攻或已提交结算。查看原骰点和回执，禁止重投、重复应用或改用手动扣值。",
        "本轮先攻收集已提交过先攻骰，不能重复掷骰",
        "战棋动作已结算，不能重复应用骰点",
        "本次任务已提交该骰点的结算",
    ),
    "roll_hidden": (
        "骰点不可用或可见范围不符。保持原有保密范围，核对暗骰权限与可见记录。",
        "隐藏单位的骰点必须使用暗骰",
        "暗骰对象无效",
        "骰点可见范围无效",
        "骰点不存在或不可见",
        "对抗骰不存在或不可见",
    ),
    "roll_bonus": ("CoC 奖惩骰须为 -2 到 2 的整数。请核对 bonus。", "奖惩骰支持 -2 至 2"),
    "card_change": (
        "缺少 data.change 对象。",
        "缺少变更内容",
    ),
    "card_version": (
        "角色卡已变更。刷新版本和待审内容，勿覆盖新修改。",
        "角色卡版本冲突",
        "角色卡版本无效",
        "角色卡已修改，请按最新卡片重新制作模板",
        "档案已变化，不能继续自动结算",
    ),
    "card_missing": (
        "角色卡不可用。请从本团当前可见卡片重新选择 card。",
        "角色卡不存在",
        "角色卡已变更或不在本团，请重新选择",
        "卡片不可见",
    ),
    "card_archive": ("档案格式或长度不符合限制，请核对原档案与追加内容。", "角色卡档案格式无效", "栏目内容过长"),
    "review_bool": ("approve 必须是布尔值 true 或 false。", "审批标识无效"),
    "review_request": (
        "申请已失效或已处理。刷新待审列表并使用 requests[].id，不能用卡号或席位 ID。",
        "申请不存在或已处理",
        "没有待处理的角色卡申请",
        "请选择有效的待审核申请列表",
    ),
    "scene_command": (
        "请核对场景指令名和当前场景类型。战棋建图使用 scene.tactical。",
        "无效的场景命令",
        "未知场景类型",
        "未知地图命令",
        "未知白板命令",
    ),
    "review_original": ("原卡、规则或目标席位已变化。先核对当前卡并重新预览带入，不得擅自覆盖。",),
    "explicit_roll": (
        "请给出明确骰式，不要调用宏。助手只可按授权使用 public 或 self_gm。",
        "请使用明确骰式，不能调用宏",
    ),
    "helper_npc": ("本人正在代演 NPC，暂停助手代发场内消息。", "代演 NPC 期间不能代发场内消息"),
    "helper_cleanup": ("清理请求需由房主本人发送，助手不能代发。", "请房主本人发送模板清理指令"),
    "prep_permission": (
        "制作战斗模板需要地图、战斗和角色卡管理权限。请核对此席位的授权。",
        "需要地图、战斗和角色卡管理权限",
        "目标 AI 没有制作战斗模板的权限",
    ),
    "prep_review": (
        "AI 只能提交草案，必须由获准的真人复核。请等待确认或打回。",
        "战斗模板必须经真人复查，AI 不得确认或丢弃",
        "制作草案的同一次 AI 请求不能直接确认",
    ),
    "prep_expired": (
        "建模申请已失效或不属于本席。刷新当前申请及 request，不要复用别人的请求。",
        "建模请求不存在或已失效",
        "请求不是交给当前 AI 的",
        "这不是本人的辅助 AI 请求",
    ),
    "prep_participants": (
        "units 必须逐一绑定本次申请的全部原卡。不得漏选、重复、改名或增加其他本团卡。",
        "请在模板中逐一绑定选中的本团角色卡，不要添加其他角色卡",
        "不得重复绑定、改名或覆盖参战角色卡",
    ),
    "prep_npcs": (
        "重做时逐一核对原单位编号、数量及隐藏状态，保留所有临时 NPC，勿公开隐藏信息。",
        "重做时需保留原草案全部临时 NPC 的名称、数量及隐藏状态",
        "原单位编号无效或重复，请核对本次重做名单",
        "引用原单位时不能更换身份、名称或隐藏状态",
    ),
    "prep_layout": (
        "请按申请选择唯一的 scene 或 map，核对 version=1、units 数量和每格距离。",
        "请指定一张战棋地图或提供一份地形",
        "请使用申请指定的地形",
        "战斗模板须为版本 1，含 1 至 32 个单位",
        "请填有效的每格距离",
    ),
    "prep_actions": (
        "核对每个单位的 actions 数组、必填字段及允许的字段。遇到缺数据的复杂效果先交主持。",
        "战棋动作字段不完整或包含未知字段",
        "战棋动作必须是最多 80 项的数组",
        "效果与动作类型不匹配或包含未知字段",
    ),
    "prep_area": (
        "检查 area 的 shape 和 size。蛛网需要 area、effect 与 save，缺少规则时改由主持裁定。",
        "区域需要形状与大小",
        "区域形状或大小无效",
        "蛛网区域需要区域、效果和豁免检定",
    ),
    "prep_limit": (
        "模板数量或体积达到限制。检查草案列表与容量，仅经授权清理闲置模板。",
        "已保存 12 份模板，请房主或真人主持先清理一份闲置模板",
        "草案过多，请删去旧草案",
        "战斗模板超过 128 KiB，请只保留本次遭遇的相关能力",
    ),
    "map_missing": (
        "地图或对象不可用。请刷新本团可见场景，使用当前 scene 和对象 ID。",
        "场景不存在",
        "场景不可见",
        "地图不可见",
        "对象不存在",
        "当前战棋地图不可用",
    ),
    "map_format": (
        "战棋建图应使用 scene.tactical 和 version=1，rows 为 2 至 36 行等宽字符串。",
        "战棋地图请使用 scene.tactical",
        "战棋地图需要 version: 1",
        "rows 应有 2 至 24 行",
        "rows 应有 2 至 36 行",
    ),
    "map_grid": ("请核对 rows 每行宽度一致，列数为 2 至 36，地形符号须在内置表或 legend 中。",),
    "map_asset": (
        "素材引用不可用。请选用内置或本团已授权且类型匹配的素材。",
        "请选用内置或本团同类型的战棋素材",
        "无效的战棋阵营或立绘",
    ),
    "map_cell": (
        "格号不合法或超出边界。使用当前地图内的格号，如 A1，并核对棋子占格。",
        "格号无效，请使用 A1 这样的坐标",
        "格号越界",
        "目标格不可用",
    ),
    "map_route": (
        "手画路线需给出 from 及逐格 route，不能混用 to、x、y 或 path。核对起点和步数。",
        "指定 route 时必须提供 from，并省略 to、x、y 和 path",
        "使用 to 指定格号时请省略 x、y 和 path",
        "路线应包含 1 至 100 步",
        "路径无效",
        "路径终点不一致",
    ),
    "map_blocked": (
        "路线不可达或已变化。按当前起点、可见地形和占格重规划，勿重复移动。",
        "无法到达目标格，请检查可见区域、地形和占格",
        "棋子位置已变化，请重新选择路径",
        "路径已变化，移动申请已失效",
        "棋子已在目标格",
        "请重新确认棋子所在格",
    ),
    "initiative_binding": (
        "请核对本房间当前可见的 initiative 单位 ID 和棋子绑定，不要使用名字或卡号。",
        "先攻单位不存在",
        "先攻单位无效",
        "先攻单位无效，请使用本房间可见的 initiative ID",
        "先攻绑定已变化，请重新选择棋子",
        "战棋绑定有变化或涉及多张地图，请核对全部关联棋子",
    ),
    "library_changed": ("资料库版本已变更。刷新本团目录与 version，再按最新条目读取。", "资料库已更新，请刷新后重试"),
    "library_page": (
        "请按上页 next 读取，offset 使用非负整数，limit 为 1 至 4000，勿越过正文末尾。",
        "每次可读取 1 至 4000 个字符",
        "资料位置无效",
        "超出正文末尾",
    ),
    "library_file": ("资料不可用。重新列出本战役获准的文件，read 填目录返回的 id。", "找不到该资料", "文件编号无效"),
    "library_query": (
        "查模组用 library.query。list 列目录，search 填 q，read 填文件 id 和可选 offset。",
        "资料查询参数无效",
        "资料查询须为对象",
    ),
    "card_query": ("请核对可读卡片与栏目。先用 card.query 的 list 查看目录，再按返回的卡号和栏目读取。",),
    "story_query": ("请用 story.query 的 search 查询公开场内历史，read 需传可见的原事件整数 id。",),
    "lookup_budget": ("本轮查询次数已用完。请根据已有资料回答，资料不足时说明尚缺哪一项。",),
    "lookup_mixed": ("查询与游戏操作不能混发。先读取查询回执，再单独提交仍需执行的动作。",),
    "unverified_write": ("未能核实之前的提交结果，后续操作未执行。请核对原记录，勿重复提交。",),
    "unknown_intent": ("操作未获允许。请核对可用指令及 op、data 对象，不要构造未开放的命令。",),
    "unknown_field": ("操作包含不支持的字段。请按本操作的字段清单提交，勿把其他指令的参数混入。",),
    "field_type": ("字段类型、长度或范围不正确。请核对必填文本、整数和布尔值，不能用字符串代替数字。",),
}

# The server names these fields, but their actual values may be private.
# Older sites without a play reference use this frozen vocabulary.
FALLBACK_OPTIONS = {
    "kind": ("damage", "heal", "control", "buff", "debuff", "cover", "zone", "check"),
    "check": ("dnd", "coc", "none", "manual", "save"),
    "onSave": ("half", "negate"),
    "origin": ("class", "spell", "weapon", "item", "other"),
    "advantage": ("normal", "advantage", "disadvantage"),
    "slot": ("action", "bonus", "reaction"),
}
_ACTION_TEXT = {
    "adjustment": 120,
    "name": 60,
    "attribute": 80,
    "formula": 120,
    "resource": 80,
    "notes": 600,
    "dcKey": 80,
}
for _key, _options in FALLBACK_OPTIONS.items():
    _RULES["action_" + _key] = (
        f"动作字段 {_key} 无效。请从 {'、'.join(_options)} 中选择。",
        f"动作字段 {_key} 无效",
    )
for _key, _limit in _ACTION_TEXT.items():
    _RULES["action_" + _key] = (
        f"动作字段 {_key} 需为最多 {_limit} 字的文本。请核对内容、长度及换行。",
        f"动作字段 {_key} 应为最多 {_limit} 字的文本",
        f"动作字段 {_key} 不能换行",
    )
for _key, _limits in (("dc", "1 至 1000000"), ("cost", "1 至 1000000"), ("bonus", "-2 至 2")):
    _RULES["action_" + _key] = (
        f"动作字段 {_key} 需为 {_limits} 的整数，请勿传字符串或布尔值。",
        f"动作字段 {_key} 超出整数范围",
    )
for _key, _name in _PERMISSION.items():
    _RULES["permission_" + _key] = (
        f"本席缺少{_name}权限。请由获准的主持处理，或请主主持核对 {_key} 授权。",
        "需要主持权限：" + _key,
    )
_MESSAGES = {text: code for code, (_, *texts) in _RULES.items() for text in texts}
_QUERIES = {"library.query": "library_query", "story.query": "story_query", "card.query": "card_query"}
CARD_DELTA = (
    '手动增减数值用 game.change，data.card 填本团可见角色卡的 id，data.change 里填 '
    'kind="core"、key、action="delta" 和整数 value，扣除用负数。按骰点调整时在 change.roll 填原骰点 id，勿重掷或重复结算。'
)
ROLL_SETTLEMENT = (
    '普通骰全额结算用 game.settle，data.card 填本团可见角色卡的 id，data.roll 填原骰点的 id，'
    'data.key 填实际资源名，data.direction 填 damage 或 heal。勿重掷或重复扣值。'
)

_FALLBACKS = {
    "game.roll": "核对 expression、card、attribute 和规则系统。",
    "game.change": "核对 card、change.kind 和本次变更所需字段。",
    "game.encounter_rule": "核对本批 request、模板 id、decision、目标属性和已投骰点。",
    "game.encounter_act": "核对 actor、turn、action 或 cardAction、目标及距离。",
    "game.encounter_prepare": "核对本次申请的选卡、地图、站位及单位动作表。",
    "game.review": "核对 requests[].id、布尔值 approve 和待审状态。",
    "game.next": "核对当前行动、玩家结束信号、临时响应及待办。",
    "game.unit_batch": "核对 units 列表、先攻值 score 和本团席位或卡号。",
    "scene.tactical": "核对 version、rows、scale、unit 和先攻绑定。",
    "scene.move": "核对当前 scene、棋子 ID、起点和路线。",
    "chat.send": "核对当前频道及发言授权，私聊需要有效的会话编号。",
    "bridge.reply": "核对当前任务编号、频道和席位授权，勿重复发送。",
}
_HELPER_SCOPE = {
    "game.roll": "核对 roll 掷骰授权，仅用明确骰式，不能调用宏。",
    "game.end_turn": "核对 endTurn 授权，并确认本人控制当前行动或临时响应单位。",
    "game.encounter_prepare": "核对 encounter 授权、分配给本助手的 request 及所选卡片可读范围。",
    "game.encounter_act": "核对 encounterAct 授权、可见棋子与本席主持权限。",
    "library.query": "核对本团 library 读取授权、房间状态和主持权限。",
    "chat.send": "核对目标频道的代发授权。私聊还要求本人属于该会话。",
}
_HELPER_GRANT = "请核对本团助手获准的读取来源、代操作范围和本人当前权限。"
# These fields give specific feedback for the bridge's legacy HTTP 400 reviewer.
_REVIEW = (
    ("审批标识无效", "review_bool"),
    ("申请不存在或已处理", "review_request"),
    ("请选择有效的待审核申请列表", "review_request"),
    ("角色卡版本冲突", "card_version"),
    ("目标席位原角色卡", "review_original"),
    ("目标席位已有角色卡", "review_original"),
    ("目标席位已离开", "review_original"),
    ("战役规则已变化", "review_original"),
    ("角色卡档案格式无效", "card_archive"),
)


def read_code(response, status):
    """Read at most one small JSON refusal. The gateway and HTML are opaque."""
    if status not in (400, 403, 404, 409, 422):
        return None
    try:
        headers = getattr(response, "headers", None)
        if isinstance(headers, http.client.HTTPMessage) and headers.get_content_type() != "application/json":
            return None
        length = getattr(response, "length", None)
        if type(length) is int and length > MAX_BODY:
            return None
        raw = response.read(MAX_BODY + 1)
        if len(raw) > MAX_BODY:
            return None
        body = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError, OSError, http.client.HTTPException):
        return None
    if status in (400, 409, 422) and isinstance(body, dict) and body.get("errorCode") == "rule_mismatch":
        return "rule_mismatch"
    message = body.get("error") if isinstance(body, dict) else None
    if not isinstance(message, str):
        return None
    if status == 404:
        # Do not disclose whether an out-of-scope resource exists.
        return "library_file" if message == "找不到该资料" else None
    if code := _MESSAGES.get(message):
        return code
    if status == 400:
        for prefix, code in _REVIEW:
            if message.startswith(prefix):
                return code
        if " 含未知字段 " in message:
            return "unknown_field"
        if message.endswith(("必须是整数", "超出整数范围", "应为布尔值", "应为对象", "不能为空或过长")):
            return "field_type"
        if re.fullmatch(
            r"第 [0-9]{1,2} 行宽度无效，请使用等宽的 2 至 (?:24|36) 列|(?:[A-Z]|A[A-J])[0-9]{1,2} 有未定义的地形符号", message
        ):
            return "map_grid"
    return None


def review_reason(code):
    return _RULES[code][0] if any(code == key for _, key in _REVIEW) else None


def option_advice(key, options):
    """Keep receipt language local even when the site has newer enum values."""
    if options and tuple(options[key]) != FALLBACK_OPTIONS[key]:
        return f"动作字段 {key} 无效。请按本次 encounterGuide 的可选值修正。"
    return _RULES["action_" + key][0]


def action_option_hint(action, options=None):
    """Only name known enum fields, even when an invalid value is not a string."""
    for key in FALLBACK_OPTIONS:
        if key in action and action[key] not in (options or FALLBACK_OPTIONS)[key]:
            return option_advice(key, options)
    return None


def local(code):
    return {"errorCode": code, "error": _RULES[code][0]}


def describe(status, code=None, *, op=None, helper=False, writing=False, pairing=False):
    """Return only short, locally authored advice. Never decide execution or retry."""
    if not isinstance(op, str):
        op = None
    if status in (400, 403, 404, 409, 422) and isinstance(code, str) and code in _RULES:
        reason = _RULES[code][0]
    else:
        code, reason = _STATUS.get(
            status,
            (
                ("upstream_error", "上游服务异常。请核对服务状态。")
                if status >= 500
                else ("http_error", "请求未完成。请检查接口、授权和服务状态。")
            ),
        )
        if 300 <= status < 400:
            code, reason = "redirect", "已拒绝重定向。请确认站点地址和代理配置。"
        elif pairing and status in (400, 401, 403, 409):
            code, reason = "pairing", "配对未确认。请核对当前绑定、配对码有效期及席位状态，勿公开配对码。"
        elif helper and status in (401, 403):
            if status == 401:
                code, reason = "helper_expired", "助手授权已失效。请由本人核对授权并重新配对。"
            else:
                code, reason = "helper_scope", "当前助手操作被拒绝。" + _HELPER_SCOPE.get(op, _HELPER_GRANT)
        elif status in (400, 422) and op in _QUERIES:
            code = _QUERIES[op]
            reason = _RULES[code][0]
        elif status in (400, 403, 422) and op in _FALLBACKS:
            reason = ("请求校验未通过。" if status != 403 else reason) + _FALLBACKS[op]
    if status in (400, 422) and code in ("card_missing", "card_change", "bad_request", "invalid_fields"):
        if op in ("game.change", "game.request"):
            reason += CARD_DELTA.replace("game.change", op)
        elif op == "game.settle":
            reason += ROLL_SETTLEMENT
    if writing and (status >= 500 or status in (408, 429)):
        reason += _UNKNOWN
    return {"httpStatus": status, "errorCode": code, "error": f"HTTP {status} · {reason}"}


def lookup_error(row):
    """Rebuild lookup failures without copying arbitrary text from a saved result."""
    op = row["op"]
    code, status = row.get("errorCode"), row.get("httpStatus")
    if not isinstance(code, str) or code not in _RULES:
        code = None
    if type(status) is int and 400 <= status <= 599:
        return describe(status, code, op=op)
    return local(code or _QUERIES[op])


def receipt_summary(receipt):
    """Allow a private disposition and delivery note, never the response body."""
    keys = ("index", "op", "ok", "deliveryNotice")
    if receipt.get("ok") is False:
        keys += ("error", "httpStatus", "errorCode")
    return {k: receipt[k] for k in keys if k in receipt}


def guide(job, context):
    """Explain a failed or recovered action only within the private turn."""
    if any(
        row.get("errorCode") or row.get("deliveryNotice")
        for row in job.get("action_receipts", ())
        if isinstance(row, dict)
    ):
        context["receiptGuide"] = (
            "按 index 和 op 核对每项回执。error、errorCode、httpStatus、deliveryNotice 仅供私下排查，"
            "不要照抄到聊天或记忆。沿用成功结果，失败项先纠正原因。权限不足、等待玩家或结果不明时"
            "先停下核实，勿重复掷骰、扣值、发言或推进。"
        )


def recovery(status, ok):
    """An ambiguous write was retried with its original operation key."""
    label = f"HTTP {status}" if type(status) is int and 400 <= status <= 599 else "响应中断"
    if ok:
        return f"此前 {label}。现已按原操作 ID 收到回执，以本次结果为准，勿重复提交。"
    return f"此前 {label}。原操作是否生效仍需核对，不得重新发起或换号重试。"


def network(exc, *, writing=False):
    if isinstance(exc, ssl.SSLCertVerificationError):
        code, text = "tls_certificate", "TLS 证书验证失败。请核对站点地址、系统时间和证书链。"
    elif isinstance(exc, ssl.SSLError):
        code, text = "tls", "TLS 连接失败。请核对站点证书和代理。"
    elif isinstance(exc, socket.gaierror):
        code, text = "dns", "站点域名解析失败。请检查地址和 DNS。"
    elif isinstance(exc, ConnectionRefusedError):
        code, text = "refused", "连接被拒绝。请核对服务地址、端口和服务状态。"
    elif isinstance(exc, TimeoutError):
        code, text = "timeout", "等待连接或响应超时。请检查网络和服务负载。"
    else:
        code, text = "interrupted", "连接中断或响应不完整。请核对网络和代理状态。"
    return {"errorCode": code, "error": text + (_UNKNOWN if writing else "")}


def upstream_status(text):
    """Only a conventional HTTP status marker, never arbitrary digits from an ID."""
    match = re.search(
        r"\b(?:http(?:/[12](?:\.[01])?)?(?: error)?|status(?:[ _-]?code)?)"
        r"""["'\s:=]+([45][0-9]{2})\b""",
        text,
        re.IGNORECASE,
    )
    return int(match[1]) if match else None


def endpoint(status, *, webhook=False):
    """A provider or local listener is independent of game authorization."""
    if 300 <= status < 400:
        text = "已拒绝重定向，请检查配置的本机地址。"
    elif status in (400, 415, 422):
        text = (
            "请求被拒绝。请核对接收端需要的请求格式。"
            if webhook
            else "请求格式被拒绝。请检查模型参数、输入格式和上下文长度。"
        )
    elif status in (401, 403):
        text = "请检查监听端的访问设置。" if webhook else "请核对推理服务登录状态与模型使用权限。"
    elif status == 404:
        text = "请检查监听路径。" if webhook else "请核对推理服务地址、接口路径和模型名称。"
    elif status == 413:
        text = "输入体积超过服务限制。请缩减请求或附件。"
    elif status in (408, 429) or (status >= 500 and status in _STATUS):
        text = _STATUS[status][1]
    else:
        text = "请检查本机接收端。" if webhook else "请检查推理服务配置和可用性。"
    return f"HTTP {status} · {text}"
