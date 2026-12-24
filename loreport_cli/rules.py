"""Build a single check from the current server guide, shared by both clients."""
import re

from .errors import CLIError


def guide_for(view):
    guide = view.get("ruleGuide")
    if (not isinstance(guide, dict) or not isinstance(guide.get("checks"), list)
            or not isinstance(guide.get("revision"), str)
            or not re.fullmatch(r"[0-9a-f]{16}", guide["revision"])):
        raise CLIError("服务器未提供有效的桌规指南，请向主持确认规则，勿猜测骰式或重复掷骰")
    return guide


def check_data(guide, check_id, revision, values):
    if revision is not None and revision != guide["revision"]:
        raise CLIError("桌规已变更，请先核对原回执和当前桌规，勿重复掷骰", 2)
    checks = [item for item in guide["checks"] if isinstance(item, dict) and item.get("id") == check_id]
    if len(checks) != 1 or not check_id:
        raise CLIError("当前桌规不支持这项检定，请查看可用检定或请主持裁决", 2)
    check = checks[0]
    params = check.get("params")
    expression = check.get("expression")
    if (not isinstance(params, list) or not all(isinstance(k, str) for k in params)
            or check.get("system") not in ("generic", "dnd", "coc")
            or not isinstance(expression, str) or not expression.strip()):
        raise CLIError("检定说明不完整，请主持裁决")
    unsupported = values.keys() - set(params)
    if unsupported:
        raise CLIError("本检定不支持参数 " + "、".join(sorted(unsupported)) + "，请核对桌规或请主持裁决", 2)
    mode = check.get("attributeMode")
    attr = "attribute" in values
    if "attributeMode" in values and not attr:
        raise CLIError("--attribute-mode 需要指定 --attribute", 2)
    if attr and ("value" in values or ("target" in values and mode == "target")):
        raise CLIError("卡面属性和对应的手填数值只能选一项", 2)
    if mode == "stat" and not attr and "value" not in values:
        raise CLIError("请用 --value 提供数值，或用可读卡的属性", 2)
    if check.get("target") == "required" and "target" not in values and not (attr and mode == "target"):
        raise CLIError("请用 --target 指定目标值", 2)
    return {"ruleCheck": check_id, "ruleRevision": guide["revision"],
            "expression": expression, "system": check["system"], **values}
