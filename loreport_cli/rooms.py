"""Accounts, rooms, public speech and private threads."""
import argparse
import getpass
import json
from pathlib import Path
import re
import sys
from urllib.parse import quote
import warnings

from .common import add_payload, input_text, optional_room, payload, read_text, select
from .errors import CLIError
from .rules import guide_for

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGES_PER_MESSAGE = 6
ATTACHMENT_ID = re.compile(r"^[0-9a-f]{24}$")


def _sniff_image_mime(raw):
    if len(raw) >= 24 and raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if len(raw) >= 4 and raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if len(raw) >= 14 and raw[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


def _upload_images(ctx, rid, paths):
    if not paths:
        return []
    if len(paths) > MAX_IMAGES_PER_MESSAGE:
        raise CLIError(f"单条消息最多附加 {MAX_IMAGES_PER_MESSAGE} 张图片", 2)
    # Validate the bounded batch before reserving any of the seat's upload quota.
    prepared = []
    for raw_path in paths:
        file_path = Path(raw_path)
        try:
            with file_path.open("rb") as fh:
                body = fh.read(MAX_IMAGE_BYTES + 1)
        except OSError as exc:
            raise CLIError(f"无法读取图片文件：{raw_path}", 2) from exc
        if not body:
            raise CLIError(f"图片文件为空：{raw_path}", 2)
        if len(body) > MAX_IMAGE_BYTES:
            raise CLIError(f"图片文件超过 5 MiB 限制：{raw_path}", 2)
        mime = _sniff_image_mime(body)
        if mime is None:
            raise CLIError(f"不支持的图片格式（仅支持 PNG/JPEG/WebP/GIF）：{raw_path}", 2)
        prepared.append((file_path.name, body, mime))
    uploaded = []
    for idx, (filename, body, mime) in enumerate(prepared):
        headers = {
            "X-Filename": quote(filename, safe=""),
            "X-Request-Id": ctx.request_id(f"att:{idx}"),
        }
        try:
            response = ctx.client.post_bytes(
                f"/api/rooms/{rid}/attachments",
                body,
                content_type=mime,
                extra_headers=headers,
            )
        except CLIError as exc:
            if exc.retryable and not ctx.options.action_id:
                raise CLIError(
                    f"{exc}；如需重试，请保留相同参数并传 --action-id {ctx._action_id}",
                    exc.code,
                    retryable=True,
                ) from exc
            raise
        attachment = response.get("attachment") if isinstance(response, dict) else None
        att_id = attachment.get("id") if isinstance(attachment, dict) else None
        if not isinstance(att_id, str) or not ATTACHMENT_ID.fullmatch(att_id):
            raise CLIError("服务器未返回有效的图片附件 ID")
        uploaded.append(att_id)
    return uploaded


def _message_text(value, stdin, has_images):
    if has_images and value is None and not stdin:
        return ""
    return input_text(value, stdin)


def hidden_input(prompt):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(prompt)
        except (getpass.GetPassWarning, EOFError) as exc:
            raise CLIError("无法安全读取终端输入，请使用该命令的非交互输入选项", 2) from exc


def auth(ctx, a):
    op = a.path.split()[-1]
    if op == "status":
        return ctx.me()
    if op == "logout":
        ctx.me()
        return ctx.client.post("/api/logout", {})
    if op == "reset":
        if not sys.stdin.isatty() and not a.token_file:
            raise CLIError("非交互重置需要 --token-file", 2)
        token = read_text(a.token_file).strip() if a.token_file else hidden_input("重置凭证：")
        data = {"token": token}
        route = "password-reset"
    else:
        name = a.user
        if not name and sys.stdin.isatty():
            print("账号名：", end="", file=sys.stderr, flush=True)
            name = sys.stdin.readline().strip()
        if not name:
            raise CLIError("请用 --user 指定账号名", 2)
        data = {"name": name}
        route = op
    if a.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    elif sys.stdin.isatty():
        password = hidden_input("密码：")
    else:
        raise CLIError("非交互认证需要 --password-stdin", 2)
    if not password:
        raise CLIError("密码不能为空", 2)
    return ctx.client.post("/api/" + route, dict(data, password=password))


def use(ctx, a):
    if a.room_arg or ctx.options.room_explicit:
        ctx.profile.set_room(ctx.room_id(a.room_arg))
    else:
        ctx.me()
    return {"room": ctx.profile.room}


def rules_list(ctx, a):
    catalog = ctx.client.get("/api/rules")
    profiles = catalog.get("profiles")
    if not isinstance(profiles, list) or not profiles or not all(
            isinstance(p, dict) and isinstance(p.get("id"), str)
            and isinstance(p.get("checks"), list) for p in profiles):
        raise CLIError("服务器规则目录无效，请向主持确认桌规")
    return catalog


def rules_show(ctx, a):
    return guide_for(ctx.view(a.room_arg))


def _unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError()
    return obj


def _rule_options(p, editing):
    p.add_argument("--ruleset", choices=("coc", "dnd", "custom", "dnd5e", "dnd5r", "dnd3r",
                                          "coc7", "coc6", "pf2e", "fate", "pbta"),
                   help="旧规则家族或内置版本 ID。其他版本请用 --rule-profile")
    p.add_argument("--rule", help="房间显示的规则名")
    p.add_argument("--rule-profile", metavar="ID", help="具体规则版本，见 rules list")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--custom-rules", metavar="FILE", help="全桌公开的 UTF-8 JSON，含 notes 和 checks")
    if editing:
        group.add_argument("--clear-custom-rules", action="store_true", help="清除自定义说明与检定")


def _rule_changes(ctx, a, changes, view=None):
    if a.rule is not None:
        changes["rule"] = a.rule
    if a.ruleset is not None:
        changes["ruleset"] = a.ruleset
    if a.rule_profile is not None:
        changes["ruleProfile"] = a.rule_profile
    if a.custom_rules is not None or getattr(a, "clear_custom_rules", False):
        if "customRules" in changes:
            raise CLIError("自定义规则请只提供一个来源", 2)
        custom = None
        if a.custom_rules is not None:
            try:
                custom = json.loads(read_text(a.custom_rules), object_pairs_hook=_unique_fields)
                if not isinstance(custom, dict):
                    raise ValueError()
                json.dumps(custom, allow_nan=False)
            except (ValueError, RecursionError) as exc:
                raise CLIError("自定义规则文件须为合法的 JSON 对象，不能有重复字段", 2) from exc
            changes.setdefault("ruleProfile", "custom")
        changes["customRules"] = custom
    family = changes.get("ruleset")
    if family is not None and family not in ("coc", "dnd", "custom"):
        if changes.get("ruleProfile", family) != family:
            raise CLIError("指定了不同的规则版本", 2)
        changes["ruleProfile"] = changes.pop("ruleset")
    if "ruleProfile" not in changes and "customRules" not in changes:
        return
    if view is not None:
        guide_for(view)
    if "ruleProfile" in changes:
        catalog = rules_list(ctx, a)
        profile = next((p for p in catalog["profiles"] if p["id"] == changes["ruleProfile"]), None)
        if not profile or changes.get("ruleset", profile.get("family")) != profile.get("family"):
            raise CLIError("规则版本不存在或家族不匹配，请查看 rules list", 2)
        if changes.get("customRules") is not None and profile["id"] != "custom":
            raise CLIError("自定义规则文件只能用于 custom 版本", 2)


def room(ctx, a):
    op = a.path.split()[-1]
    if op == "list":
        return ctx.me()["rooms"]
    if op == "create":
        data = {"name": a.name}
        _rule_changes(ctx, a, data)
        return ctx.client.post("/api/rooms", data)
    if op == "join":
        return ctx.client.post("/api/join", {"invite": a.invite, **({"name": a.name} if a.name else {})})
    if op == "lounge":
        return ctx.client.post("/api/lounge", {})
    view = ctx.view(a.room_arg)
    if op == "show":
        view["summary"] = {
            "draftSeats": [s["id"] for s in view["seats"] if s.get("draft")],
            "pendingDrafts": len(view["drafts"]), "activeScene": view["scenes"]["active"],
            "combat": {key: view["game"].get(key) for key in ("mode", "round", "current")},
        }
        return view
    if op == "archive":
        return ctx.action(view["id"], "room.archive", {"archived": not a.restore})
    changes = payload(a)
    _rule_changes(ctx, a, changes, view)
    for key in ("frozen", "dndDC", "cardApproval", "map_move_approval",
                "publicLimit", "privateLimit", "listen", "teamHP"):
        value = getattr(a, key)
        if value is not None:
            changes[key] = value
    if a.draft_mode is not None:
        if changes or not a.seat:
            raise CLIError("--draft-mode 是席位设置，需要 --seat 且须与房间设置分次提交", 2)
        return ctx.action(view["id"], "seat.update", {"seat": ctx.seat(view, a.seat), "draft": a.draft_mode == "on"})
    if a.seat:
        raise CLIError("--seat 需要搭配 --draft-mode", 2)
    return ctx.action(view["id"], "room.settings", changes) if changes else view["settings"]


def send(ctx, a):
    view = ctx.view()
    images = getattr(a, "image", None) or []
    text = _message_text(a.text, a.stdin, bool(images))
    data = {"channel": a.channel, "text": text}
    if a.mention:
        data["mentions"] = list(dict.fromkeys(ctx.seat(view, name) for name in a.mention))
    if a.alias:
        data["as"] = a.alias
    if images:
        data["attachments"] = _upload_images(ctx, view["id"], images)
    return ctx.action(view["id"], "chat.send", data)


def dm(ctx, a):
    view = ctx.view()
    images = getattr(a, "image", None) or []
    text = _message_text(a.text, a.stdin, bool(images))
    rid = view["id"]
    target = a.target
    threads = view["threads"]
    new_peer = None
    if target.startswith("dm/"):
        channel = "dm/" + select(threads, target[3:], "私聊")["id"]
    else:
        # Resolve the peer or thread together: an exact ID wins over any name.
        objects = [dict(t, object_type="thread") for t in threads] + [
            dict(s, object_type="seat") for s in view["seats"]]
        match = select(objects, target, "席位或私聊")
        if match["object_type"] == "thread":
            channel = "dm/" + match["id"]
        else:
            peer = match["id"]
            pair = {peer, view["me"]["id"]}
            found = [t for t in threads if set(t["members"]) == pair]
            if len(found) > 1:
                raise CLIError("已有多个一对一私聊，请指定 " + ", ".join("dm/" + t["id"] for t in found), 2)
            if found:
                channel = "dm/" + found[0]["id"]
            else:
                new_peer = peer
    data = {"text": text}
    if images:
        data["attachments"] = _upload_images(ctx, rid, images)
    if new_peer is not None:
        result = ctx.action(rid, "thread.create", {"members": [new_peer]}, step="open-dm:" + new_peer)
        channel = result.get("channel")
        if not channel:
            raise CLIError("当前席位无法读取私聊")
    data["channel"] = channel
    return ctx.action(rid, "chat.send", data)


def edit(ctx, a):
    data = {"event": a.event}
    if a.text is not None or a.stdin:
        data["text"] = input_text(a.text, a.stdin)
    elif a.hide:
        data["hide"] = True
    else:
        data["restore"] = True
    return ctx.action(ctx.room_id(a.room_arg), "timeline.edit", data)


def register(add):
    for name in ("login", "register", "reset", "status", "logout"):
        p = add("auth " + name, auth, {"login": "登录", "register": "注册", "reset": "用一次性凭证重置密码",
                                     "status": "当前人类账号和房间", "logout": "撤销当前会话"}[name])
        if name in ("login", "register", "reset"):
            if name == "reset":
                p.add_argument("--token-file", help="私下保存的一次性重置凭证文件")
            else:
                p.add_argument("--user")
            p.add_argument("--password-stdin", action="store_true")
    add("rules list", rules_list, "列出本站规则版本、可用检定和自定义示例")
    optional_room(add("rules show", rules_show, "查看当前桌规、检定和裁决说明"))
    optional_room(add("use", use, "设置或查看默认房间"))
    for op in ("list", "create", "join", "lounge", "show", "archive", "settings"):
        p = add("room " + op, room, "房间 " + op)
        if op in ("show", "archive", "settings"):
            optional_room(p)
        if op == "create":
            p.add_argument("name")
            _rule_options(p, editing=False)
        if op == "join":
            p.add_argument("invite")
            p.add_argument("--name")
        if op == "archive":
            p.add_argument("--restore", action="store_true")
        if op == "settings":
            add_payload(p)
            _rule_options(p, editing=True)
            p.add_argument("--listen", choices=("off", "read", "intervene"))
            p.add_argument("--team-hp", dest="teamHP", choices=("fuzzy", "exact"))
            for flag, key in (("--dnd-dc","dndDC"), ("--public-limit","publicLimit"), ("--private-limit","privateLimit")):
                p.add_argument(flag, dest=key, type=int)
            for flag, key in (("--card-approval","cardApproval"), ("--map-move-approval","map_move_approval")):
                p.add_argument(flag, dest=key, action=argparse.BooleanOptionalAction)
            group = p.add_mutually_exclusive_group()
            group.add_argument("--freeze", dest="frozen", action="store_true", default=None)
            group.add_argument("--unfreeze", dest="frozen", action="store_false")
            p.add_argument("--draft-mode", choices=("on", "off"))
            p.add_argument("--seat")
    for cmd, channel in (("chat send", "ic"), ("say", "ic"), ("ooc", "ooc")):
        p = add(cmd, send, "发送消息")
        p.add_argument("text", nargs="?")
        p.add_argument("--stdin", action="store_true")
        p.add_argument("--image", action="append", default=[], metavar="FILE", help="附加本地图片（最多 6 张，可重复）")
        if cmd == "chat send":
            p.add_argument("--channel", default=channel)
        else:
            p.set_defaults(channel=channel)
        p.add_argument("--mention", nargs="+", action="extend", default=[])
        p.add_argument("--as", dest="alias")
    p = add("dm", dm, "向一对一席位或现有线程发私聊")
    p.add_argument("target")
    p.add_argument("text", nargs="?")
    p.add_argument("--stdin", action="store_true")
    p.add_argument("--image", action="append", default=[], metavar="FILE", help="附加本地图片（最多 6 张，可重复）")
    p = add("timeline edit", edit, "修订、隐藏或恢复一条事件")
    optional_room(p)
    p.add_argument("event", type=int)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--text")
    mode.add_argument("--stdin", action="store_true")
    mode.add_argument("--hide", action="store_true")
    mode.add_argument("--restore", action="store_true")
