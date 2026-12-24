"""Versioned public rule contracts shared by browsers, CLI and local AI clients.

Profiles describe roll procedures. Decisions about permission, audience, resources,
initiative collection and receipts stay in the existing room/game transaction.
"""
import copy
import json
import re

from storage import digest


class RuleError(ValueError):
    """A check is incompatible with the active table contract."""


DEFAULT = {"dnd": "dnd5e", "coc": "coc7", "custom": "custom"}
PROFILES = {
    "dnd5e": ("dnd", "D&D 5e · 2014", "d20 加调整值对抗 AC 或 DC。专注豁免按 2014 版规则计算。"),
    "dnd5r": ("dnd", "D&D 5R · 2024", "区分属性检定、攻击和豁免。专注 DC 不超过 30，英雄激励和职业特例由主持确认。"),
    "dnd3r": ("dnd", "D&D 3R · 3.5", "攻击命中后检查重击威胁并确认。豁免有自然成败，技能不套用优势或劣势。"),
    "coc7": ("coc", "CoC 7 版", "百分骰，支持奖惩骰和常规、困难、极难三档要求。"),
    "coc6": ("coc", "CoC 6 版", "使用原始特征值、百分比技能和抵抗表。不要把原始特征当作 7 版百分值。"),
    "pf2e": ("custom", "Pathfinder 2e", "比较总值与 DC 的差值，再按自然 20 或 1 调整一个成功等级。"),
    "fate": ("custom", "Fate 核心", "四枚 Fate 骰各取 −1、0、+1。加技能后与对抗值比较。"),
    "pbta": ("custom", "PbtA · 2d6", "采用《地下城世界》常用的 10+、7–9 和 6 以下分档，后果按具体招式裁决。"),
    "custom": ("custom", "自定义", "由主持定义本桌检定。缺少明确规则时先问主持，不默认使用 d20。"),
}
_ALIASES = {
    "dnd5": "dnd5e", "dnd2014": "dnd5e", "5e": "dnd5e",
    "5r": "dnd5r", "dnd2024": "dnd5r", "dnd5e2024": "dnd5r", "dnd5.5e": "dnd5r",
    "dnd3.5": "dnd3r", "dnd3.5e": "dnd3r", "3.5e": "dnd3r", "3r": "dnd3r",
    "coc6e": "coc6", "coc7e": "coc7", "pf2": "pf2e", "pathfinder2e": "pf2e",
    "fatecore": "fate", "dungeonworld": "pbta",
}
MANUAL = "未覆盖的规则先问主持。需要只报点数时明确指定通用骰式，不重复掷骰，不自动扣血或消耗资源。"
CUSTOM_EXAMPLE = {
    "notes": "潜行时可加角色卡上的身手。成功但有代价时，请主持说明需要付出的代价。",
    "checks": [
        {"id": "sneak", "name": "潜行", "expression": "2d6", "method": "bands",
         "attributeMode": "add", "bands": [{"min": 10, "label": "顺利"}, {"min": 7, "label": "成功但有代价"}],
         "fallback": "局势恶化"},
        {"id": "observe", "name": "观察", "expression": "3d6", "method": "pool",
         "attributeMode": "pool", "hitAt": 5, "defaultTarget": 2},
    ],
}


def recognized(value):
    if not isinstance(value, str):
        return None
    compact = re.sub(r"[\s_·-]", "", value.casefold()).replace("d&d", "dnd").replace("版", "")
    compact = compact.replace("龙与地下城", "dnd").replace("克苏鲁", "coc")
    return compact if compact in PROFILES else _ALIASES.get(compact)


def family(profile):
    return PROFILES[profile][0]


def profile_id(room):
    settings = room.get("settings") or {}
    if room.get("kind") == "lounge":
        return "custom"
    from room import room_ruleset

    system = room_ruleset(room)
    profile = recognized(settings.get("ruleProfile"))
    if profile and family(profile) == system:
        return profile
    return DEFAULT[system]


def _short(value, limit, label, *, empty=False):
    if (not isinstance(value, str) or len(value) > limit or not (empty or value.strip())
            or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]", value)
            or (not empty and any(c in value for c in "\r\n"))):
        raise RuleError(f"{label}无效，最多 {limit} 个字符")
    return value.strip()


def _integer(value, label, low=-1000000, high=1000000):
    if type(value) is not int or not low <= value <= high:
        raise RuleError(f"{label}应是 {low} 至 {high} 的整数")
    return value


def _check_definition(raw):
    import game

    if not isinstance(raw, dict):
        raise RuleError("自定义检定应为对象")
    cid = raw.get("id")
    if not isinstance(cid, str) or not re.fullmatch("[a-z][a-z0-9_-]{0,31}", cid):
        raise RuleError("检定编号应以小写字母开头，只含小写字母、数字、下划线和短横线，最多 32 位")
    name = _short(raw.get("name"), 40, "检定名")
    method = raw.get("method")
    if method not in ("high", "low", "bands", "pool", "manual"):
        raise RuleError("未知的检定方式")
    expr = re.sub(r"\s+", "", _short(raw.get("expression"), 120, "检定骰式").lower())
    terms = game._dice_terms(expr)
    if not any(isinstance(t, tuple) for t in terms):
        raise RuleError("检定骰式至少要有一枚骰子")
    mode = raw.get("attributeMode", "none")
    if not (mode in ("none", "add") or (method in ("high", "low") and mode == "target")
            or (method == "pool" and mode == "pool")):
        raise RuleError("角色卡取值方式与检定不匹配")
    result = dict(id=cid, name=name, expression=expr, method=method, attributeMode=mode)
    if method in ("high", "low", "pool") and "defaultTarget" in raw:
        result["defaultTarget"] = _integer(raw["defaultTarget"], "默认目标")
    if method == "pool":
        if len(terms) != 1 or not isinstance(terms[0], tuple) or terms[0][0] != 1:
            raise RuleError("骰池须是单个正骰式，如 4d6")
        result["hitAt"] = _integer(raw.get("hitAt"), "单骰成功线", 1, terms[0][3])
    if method == "bands":
        bands = raw.get("bands")
        if not isinstance(bands, list) or not 1 <= len(bands) <= 8:
            raise RuleError("分档检定需要 1 至 8 个门槛")
        result["bands"] = []
        for item in bands:
            if not isinstance(item, dict) or item.keys() != {"min", "label"}:
                raise RuleError("每档只填最低值和结果名")
            n = _integer(item["min"], "分档门槛")
            result["bands"].append({"min": n, "label": _short(item["label"], 40, "结果名")})
        if len({row["min"] for row in result["bands"]}) != len(bands):
            raise RuleError("分档门槛不能重复")
        result["bands"].sort(key=lambda row: row["min"], reverse=True)
        result["fallback"] = _short(raw.get("fallback"), 40, "其余结果")
    if raw.keys() - result.keys():
        raise RuleError("自定义检定含不适用的字段，请按当前判定方式填写")
    return result


def validate_custom(data):
    if data is None:
        return None
    if not isinstance(data, dict) or data.keys() - {"notes", "checks"}:
        raise RuleError("桌规只接受 notes 说明和 checks 检定")
    notes = _short(data.get("notes", ""), 2400, "桌规说明", empty=True)
    raw = data.get("checks", [])
    if not isinstance(raw, list) or len(raw) > 12:
        raise RuleError("每桌最多 12 个自定义检定")
    checks = [_check_definition(item) for item in raw]
    if len({item["id"] for item in checks}) != len(checks):
        raise RuleError("同桌不能有重复的检定编号")
    return {"notes": notes, "checks": checks} if notes or checks else None


def revision(room):
    settings = room.get("settings") or {}
    profile = profile_id(room)
    components = [1, settings.get("_ruleEpoch", 0), profile]
    if profile == "custom":
        components += [settings.get("rule"), settings.get("customRules")]
    return digest(json.dumps(components, ensure_ascii=False, sort_keys=True))[:16]


def _check(cid, name, expression, *, system="generic", method="high", mode="none",
           target="required", params=(), description="", sample=None, **extra):
    args = list(params)
    if mode != "none":
        args.append("attribute")
    if mode == "auto":
        args.append("attributeMode")
    if mode in ("stat", "pool"):
        args.append("value")
    if target != "none":
        args.append("target")
    example = dict(ruleCheck=cid, system=system, expression=expression)
    if target == "required":
        example["target"] = 60 if system == "coc" else 15
    if sample:
        example.update(sample)
    return dict(id=cid, name=name, expression=expression, system=system,
                method=method, attributeMode=mode, target=target, params=args,
                description=description, example=example, **extra)


def _custom(check):
    method, mode = check["method"], check["attributeMode"]
    target = "optional" if "defaultTarget" in check else "required"
    if method in ("bands", "manual"):
        target = "none"
    fields = {k: check[k] for k in ("defaultTarget", "bands", "fallback", "hitAt") if k in check}
    desc = {
        "high": "总值达到或超过目标即成功。",
        "low": "总值不超过目标即成功。",
        "manual": "仅记录点数，按桌规交由主持裁决。",
        "pool": f"每枚骰达到 {check.get('hitAt')} 记一次成功，成功数达到目标即通过。",
        "bands": "按总值匹配达到的最高档，低于全部门槛取其余结果。",
    }[method]
    return _check(check["id"], check["name"], check["expression"], method=method,
                  mode=mode, target=target, description=desc, params=("modifier",),
                  sample={"target": 2} if method == "pool" and target == "required" else None,
                  **fields)


def _dnd(profile):
    third = profile == "dnd3r"
    def d20(cid, name, description, *, target="required", sample=None, **extra):
        params = ["modifier"]
        if not third:
            params.append("advantage")
        if cid == "attack" and third:
            params.append("threat")
        if cid == "initiative":
            params.append("initiative")
        return _check(cid, name, "1d20", system="dnd", method=cid, target=target,
                      mode="none" if cid == "death" else "auto", params=params,
                      description=description, sample=sample or {"modifier": 3}, **extra)

    checks = [d20("ability", "属性检定" if third else "属性与技能检定", "总值与 DC 比较，技能的自然 1 或 20 不自动决定成败。")]
    if third:
        checks.append(d20("skill", "技能检定", "使用卡上技能总加值或填写修正，与 DC 比较。"))
    checks += [
        d20("attack", "攻击检定", "命中且进入威胁范围时，以同一加值自动确认重击。伤害和倍率另行裁定。"
            if third else "与 AC 比较。自然 1 未命中，自然 20 重击。伤害另掷。", targetLabel="目标 AC"),
        d20("save", "豁免检定", "强韧、反射或意志。自然 1 自动失败，20 自动成功。"
            if third else "使用对应豁免加值，与 DC 比较。"),
        d20("initiative", "先攻", "用敏捷调整值或卡上先攻加值。收集先攻时勾选提交。", target="none",
            sample={"modifier": 2, "initiative": True}),
    ]
    if not third:
        checks += [
            d20("death", "死亡豁免", "DC 10。自然 1 记两次失败，自然 20 恢复 1 HP。由主持更新卡面。", target="none"),
            d20("concentration", "专注豁免", "按实际单次伤害的一半向下取整，最低 DC 10"
                + ("，最高 DC 30。" if profile == "dnd5r" else "。"),
                targetLabel="本次受到的伤害", sample={"modifier": 3, "target": 28}),
        ]
    return checks


def _coc(profile):
    sixth = profile == "coc6"
    bonus = () if sixth else ("bonus",)
    def percentile(cid, name, text):
        return _check(cid, name, "1d100", system="coc", method=cid, mode="target",
                      params=bonus if cid != "san" else (), description=text)
    checks = [percentile("skill", "技能检定", "按技能百分值或更低判成功，特殊结果由主持确认。"
                         if sixth else "按百分值、半值和五分之一值区分成功等级。")]
    if sixth:
        checks += [
            _check("stat", "特征 ×5", "1d100", system="coc", method="stat", mode="stat",
                   target="none", description="选择 6 版原始特征或输入原值。灵感用 INT、幸运用 POW、知识用 EDU。",
                   valueLabel="原始特征值", sample={"value": 12}),
            _check("resist", "抵抗表", "1d100", system="coc", method="resist", mode="stat",
                   description="基础 50%，主动每高一点加 5%，每低一点减 5%。输入双方原值。",
                   targetLabel="被动特征值", valueLabel="主动特征值", sample={"value": 13, "target": 10}),
        ]
    else:
        checks += [percentile("hard", "困难检定", "填完整技能值。需达到半值或更好。"),
                   percentile("extreme", "极难检定", "填完整技能值。需达到五分之一或更好。")]
    checks.append(percentile("san", "理智检定", "与当前 SAN 比较。损失数值由主持确认，不自动扣除。"))
    return checks


def _checks(profile, custom):
    if family(profile) == "dnd":
        return _dnd(profile)
    if family(profile) == "coc":
        return _coc(profile)
    if profile == "pf2e":
        return [_check("test", "四级检定", "1d20", method="degree", mode="add", params=("modifier",),
                       description=PROFILES[profile][2], sample={"modifier": 7, "target": 20})]
    if profile == "fate":
        return [_check("test", "Fate 对抗", "4d3-8", method="fate", mode="add", params=("modifier",),
                       description=PROFILES[profile][2], targetLabel="对抗值", sample={"modifier": 2, "target": 2})]
    if profile == "pbta":
        return [_custom(dict(id="move", name="招式检定", expression="2d6", method="bands",
                             attributeMode="add", bands=[{"min": 10, "label": "完全成功"},
                                                         {"min": 7, "label": "部分成功"}],
                             fallback="未命中，由主持推进后果"))]
    return [_custom(check) for check in custom.get("checks", [])]


def _public(profile, custom):
    family_name, name, description = PROFILES[profile]
    return {"id": profile, "family": family_name, "name": name, "description": description,
            "checks": _checks(profile, custom)}


def catalog():
    return {"profiles": [_public(profile, {}) for profile in PROFILES],
            "customExample": copy.deepcopy(CUSTOM_EXAMPLE)}


def configured(room):
    return (profile_id(room) not in DEFAULT.values()
            or bool((room.get("settings") or {}).get("customRules")))


def guide(room):
    settings = room.get("settings") or {}
    profile = profile_id(room)
    custom = (settings.get("customRules") or {}) if profile == "custom" else {}
    data = _public(profile, custom)
    data["profile"] = data.pop("id")
    data.update(revision=revision(room), rule=settings.get("rule") or data["name"],
                notes=custom.get("notes", ""), manual=MANUAL,
                configured=bool(custom) or profile not in DEFAULT.values())
    return data


COC6_CHARACTERISTICS = frozenset(
    "力量 体质 体型 体形 敏捷 外貌 智力 意志 教育 str con siz dex app int pow edu "
    "strength constitution size dexterity appearance intelligence power education".split()
)


def coc6_result(roll, target):
    return "成功" if roll <= target else "失败"


def hit_3r(natural, total, ac):
    return natural == 20 or (natural != 1 and total >= ac)


def threat_3r(natural, total, ac, threat=20):
    return natural >= threat and hit_3r(natural, total, ac)


_COMMON_ROLL_FIELDS = {"ruleCheck", "ruleRevision", "expression", "system", "card", "label",
                       "audience", "visibility", "tactical"}


def check_request(room, data):
    """Return the live definition. A stale client must not choose a different die."""
    typed = "ruleCheck" in data or "ruleRevision" in data
    if not typed:
        if "value" in data or "threat" in data:
            raise RuleError("请指定规则检定及本桌规则版本")
        if configured(room):
            if (data.get("system", "generic") != "generic" or not isinstance(data.get("expression"), str)
                    or not data["expression"].strip()
                    or data.keys() - (_COMMON_ROLL_FIELDS | {"initiative"})):
                raise RuleError("请按本桌规则选择检定，或用明确的通用骰式只报点数")
        return None
    current = guide(room)
    if data.get("ruleRevision") != current["revision"]:
        raise RuleError("本桌规则已变化，请刷新并核对旧回执，勿自动重掷")
    item = next((c for c in current["checks"] if c["id"] == data.get("ruleCheck")), None)
    if not item:
        raise RuleError("这张桌没有该检定，请查看当前规则或请主持裁决")
    if data.get("system") != item["system"] or data.get("expression") != item["expression"]:
        raise RuleError("骰式或规则体系与本桌检定不符，请刷新规则")
    if data.keys() - (_COMMON_ROLL_FIELDS | set(item["params"])):
        raise RuleError("本项检定不支持这些参数，请核对规则说明")
    mode = item["attributeMode"]
    if "attribute" in data:
        if (not isinstance(data.get("card"), str) or not data["card"]
                or not isinstance(data["attribute"], str) or not data["attribute"].strip()):
            raise RuleError("请指定有权读取的角色卡和字段")
        if (current["profile"] == "coc6" and item["id"] == "skill"
                and data["attribute"].strip().casefold() in COC6_CHARACTERISTICS):
            raise RuleError("6 版原始特征请用特征 ×5，技能检定需要百分值")
        if "value" in data or (mode == "target" and "target" in data):
            raise RuleError("请在角色卡属性与直接填值之间任选一种")
    elif "attributeMode" in data or (mode == "stat" and "value" not in data):
        raise RuleError("请填原始特征值或指定角色卡字段")
    if item["target"] == "required" and "target" not in data and not (mode == "target" and "attribute" in data):
        raise RuleError("请填写" + item.get("targetLabel", "检定目标"))
    if data.get("attributeMode", "modifier") not in ("modifier", "score"):
        raise RuleError("角色数值类型无效")
    if data.get("advantage", "normal") not in ("normal", "advantage", "disadvantage"):
        raise RuleError("优势状态无效")
    if type(data.get("initiative", False)) is not bool:
        raise RuleError("先攻标记无效")
    _integer(data.get("bonus", 0), "奖惩骰", -2, 2)
    _integer(data.get("threat", 20), "威胁下界", 2, 20)
    for key in ("value", "modifier", "target"):
        if key in data:
            _integer(data[key], key)
    return item


def _roll_dnd(profile, spec, data, base, target):
    import game

    mode = spec["method"]
    if mode == "concentration":
        damage = _integer(target, "伤害", 1)
        target = max(10, damage // 2)
        if profile == "dnd5r":
            target = min(target, 30)
    elif mode == "death":
        target = 10
    advantage = data.get("advantage", "normal")
    modifier = _integer(base + data.get("modifier", 0), "总修正")
    total, detail = game._dnd_check("", advantage, modifier, None)
    natural = detail[0]["chosen"]
    if mode == "concentration":
        detail[0]["damage"] = damage
    if mode == "initiative":
        result = None
    elif mode == "death":
        result = {1: "两次失败", 20: "恢复 1 HP，待更新卡面"}.get(natural, "成功" if total >= 10 else "失败")
    elif mode == "attack":
        hit = hit_3r(natural, total, target)
        result = "命中" if hit else "未命中"
        if profile == "dnd3r" and threat_3r(natural, total, target, data.get("threat", 20)):
            # A confirmation belongs to the same server receipt, not a second action.
            confirm, (extra,) = game._dnd_check("", "normal", modifier, None)
            detail.append(dict(extra, confirmation=True, total=confirm))
            result = "重击已确认" if hit_3r(extra["chosen"], confirm, target) else "命中，未确认重击"
        elif profile != "dnd3r" and natural == 20:
            result = "重击"
    elif profile == "dnd3r" and mode == "save":
        result = "成功" if hit_3r(natural, total, target) else "失败"
    else:
        result = "成功" if total >= target else "失败"
    return total, detail, result, target


def _roll_coc(profile, spec, data, base, target):
    import game

    mode = spec["method"]
    if mode in ("resist", "stat"):
        active = _integer(base, "主动特征值", 0)
        if mode == "resist":
            passive = _integer(target, "被动特征值", 0)
            target = max(0, min(100, 50 + 5 * (active - passive)))
        else:
            target = min(100, active * 5)
    target = _integer(target, "百分目标", 0)
    total, detail = game._coc_roll(data.get("bonus", 0))
    if mode in ("resist", "stat"):
        detail[0]["active"] = active
        if mode == "resist":
            detail[0]["passive"] = passive
    if profile == "coc6" or mode == "san":
        result = coc6_result(total, target)
    else:
        result = game._check_result(total, target, "coc")
        if mode in ("hard", "extreme"):
            required = target // (2 if mode == "hard" else 5)
            if result not in ("大成功", "大失败", "失败") and total > required:
                result = "失败"
            target = required
    return total, detail, result, target


def _roll_custom(spec, data, base, target):
    import game

    expr, method = spec["expression"], spec["method"]
    if method == "pool" and spec["attributeMode"] == "pool" and ("value" in data or "attribute" in data):
        expr = f"{_integer(base, '骰池枚数', 1, 100)}d" + expr.split("d")[1]
        base = 0
    modifier = _integer(base + data.get("modifier", 0), "总修正")
    total, detail = game._dice(expr)
    if method == "pool":
        total = sum(v >= spec["hitAt"] for v in detail[0]["values"])
        detail[0].update(hits=total, hitAt=spec["hitAt"])
    elif method == "fate":
        detail[0]["faces"] = [value - 2 for value in detail[0]["values"]]
    if modifier:
        detail.append({"modifier": modifier, "adjustment": True})
        total += modifier
    if method == "bands":
        result = next((row["label"] for row in spec["bands"] if total >= row["min"]), spec["fallback"])
    elif method == "manual":
        result = None
    elif method == "degree":
        diff = total - target
        rank = 3 if diff >= 10 else 2 if diff >= 0 else 1 if diff > -10 else 0
        rank += {20: 1, 1: -1}.get(detail[0]["values"][0], 0)
        result = ("大失败", "失败", "成功", "大成功")[min(3, max(0, rank))]
    elif method == "fate":
        margin = total - target
        result = ("失败" if margin < 0 else "平手" if margin == 0 else
                  "成功" if margin < 3 else "出色成功")
    else:
        passed = total <= target if method == "low" else total >= target
        result = "成功" if passed else "失败"
    return total, detail, result, target


def roll(room, spec, data, attribute_value):
    """Validate every operand before asking the existing cryptographic dice source."""
    import game

    profile = profile_id(room)
    target = data.get("target", spec.get("defaultTarget"))
    base = data.get("value", 0)
    if attribute_value is not None:
        attr = _integer(attribute_value, "角色属性")
        mode = spec["attributeMode"]
        if mode == "target":
            target = attr
        elif mode == "auto":
            score = data["attribute"].strip().casefold() in game._DND_ABILITY_SCORES
            base = ((attr - 10) // 2 if data.get("attributeMode", "score" if score else "modifier") == "score"
                    else attr)
        else:
            base = attr
    if spec["system"] == "dnd":
        return _roll_dnd(profile, spec, data, base, target)
    if spec["system"] == "coc":
        return _roll_coc(profile, spec, data, base, target)
    return _roll_custom(spec, data, base, target)


def annotation(spec, data, detail, target):
    """Short public dice notation, including any confirmation, without a card dump."""
    expr = spec["expression"]
    if spec["system"] == "dnd":
        first = detail[0]
        mode = {"advantage": "优势 ", "disadvantage": "劣势 "}.get(data.get("advantage"), "")
        expr = mode + "d20 " + "/".join(map(str, first["values"])) + f'{first["modifier"]:+d}'
        if len(detail) == 2:
            expr += f'，确认 {detail[1]["total"]}'
    elif spec["system"] == "coc":
        bonus = data.get("bonus", 0)
        if bonus:
            expr += f" 奖惩 {bonus:+d}"
    else:
        if spec["method"] == "pool":
            expr = f'{detail[0]["dice"]} ≥{spec["hitAt"]} 计数'
        elif spec["method"] == "fate":
            expr = "4dF"
        if detail[-1].get("adjustment"):
            expr += f' {detail[-1]["modifier"]:+d}'
    return f'{spec["name"]} · {expr}' + (f" 对 {target}" if target is not None else "")
