"""Readable terminal views. JSON consumers receive the unmodified objects."""
import json
import re
from datetime import datetime, timezone


def safe(value):
    text = str(value)
    return "".join(ch if ch in "\n\t" or ch.isprintable() else "�" for ch in text)


def event_line(event):
    when = datetime.fromtimestamp(event["at"] / 1000, timezone.utc).astimezone().isoformat(timespec="seconds")
    if event.get("hidden"):
        body = "〔已隐藏〕"
    else:
        text = event.get("text") or ""
        atts = event.get("attachments")
        if isinstance(atts, list) and atts:
            names = [
                str(a.get("name") or a.get("id") or "image")
                for a in atts
                if isinstance(a, dict)
            ]
            tag = f"[图片×{len(names)}: {', '.join(names)}]" if names else ""
            body = f"{text} {tag}".strip() if tag else text
        else:
            body = text
    return f'#{event["id"]}  {when}  [{event["channel"]}] {event["identity"]}　{body}'


def _show_rules(guide):
    print(safe(f'{guide.get("rule") or guide.get("name")}  ·  {guide.get("profile")}  ·  {guide["revision"]}'))
    for key in ("description", "notes"):
        if guide.get(key):
            print(safe(guide[key]))
    for check in guide["checks"]:
        cid = check["id"]
        print(safe(f'  {check["name"]}  ·  {check["expression"]}  ·  {check.get("description", "")}'))
        if check.get("bands"):
            bands = [f'≥{b["min"]} {b["label"]}' for b in check["bands"]]
            print(safe("    " + " / ".join(bands) + " / 其余 " + check["fallback"]))
        # Only render protocol identifiers and literal numeric flags as a command.
        if re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", cid):
            cmd = ["roll", "--check", cid]
            example = check.get("example") or {}
            for key in ("modifier", "value", "target", "threat", "bonus"):
                if type(example.get(key)) is int:
                    cmd.extend(["--mod" if key == "modifier" else "--" + key, str(example[key])])
            hints = []
            if "defaultTarget" in check:
                hints.append("默认目标 " + str(check["defaultTarget"]))
            for key in ("value", "target"):
                if check.get(key + "Label"):
                    hints.append("--" + key + " 填" + check[key + "Label"])
            print(safe("    例  " + " ".join(cmd) + "".join("  ·  " + hint for hint in hints)))
    print(safe(guide.get("manual") or "未列出的检定请主持裁决。"))


def show(command, result):
    if command == "rules list":
        for profile in result["profiles"]:
            ids = "、".join(c["id"] for c in profile["checks"])
            print(safe(f'{profile["id"]}  {profile.get("name", "")}  ·  {profile.get("description", "")}'))
            print(safe("  " + (ids or "由主持配置检定")))
        return
    if command == "rules show":
        _show_rules(result)
        return
    if command == "room watch":
        state = result.get("state", {})
        names = [s["name"] for s in state.get("seats", []) if s.get("status") == "thinking"]
        header = f'[{result["type"]}] 版本 {result["revision"]}'
        if state:
            header += f' · {state["name"]} · {"AI 已冻结" if state["settings"].get("frozen") else "AI 可响应"}'
            header += f' · {len(state.get("drafts", []))} 份待审草稿'
            if names:
                header += " · 思考中 " + "、".join(names)
        print(safe(header), flush=True)
        for event in result["events"]:
            print(safe(event_line(event)), flush=True)
        return
    if command == "chat history":
        for event in result:
            print(safe(event_line(event)))
        return
    if command in ("room list", "seat list", "draft list"):
        for row in result:
            fields = (row.get("id"), row.get("name"), row.get("role"), row.get("status"), row.get("channel"), row.get("text"))
            print(safe("  ".join(str(value) for value in fields if value is not None)))
        if not result:
            print("没有可见记录")
        return
    if command == "room show":
        settings = result["settings"]
        summary = result["summary"]
        ruleset = result.get("ruleset") or "custom"
        rule = settings.get("rule") or ruleset
        print(safe(f'{result["name"]}  {result["id"]}  ·  {rule} ({ruleset})'))
        if result.get("invite"):
            print(safe("邀请码  " + result["invite"]))
        active = next((s["name"] for s in result["scenes"]["items"] if s["id"] == summary["activeScene"]), "无")
        print(safe(f'AI 冻结 {settings.get("frozen")}  ·  待审草稿 {summary["pendingDrafts"]}'
                   f'  ·  场景 {active}  ·  战斗 {summary["combat"]["mode"]} / 第 {summary["combat"]["round"]} 轮'))
        for seat in result["seats"]:
            print(safe(f'  {seat["id"]}  {seat["name"]}  {seat["role"]}  {seat["status"]}'
                       + ("  草稿审批" if seat.get("draft") else "")))
        return
    if command == "ops":
        print("命令\n" + "\n".join("  " + item for item in result["commands"]))
        print("房间动作\n" + "\n".join("  " + item for item in result["ops"]))
        return
    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False), flush=True)
