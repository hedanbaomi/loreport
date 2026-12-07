"""Accounts, rooms, public speech and private threads."""
import argparse
import getpass
import sys
import warnings

from .common import add_payload, input_text, optional_room, payload, read_text, select
from .errors import CLIError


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


def room(ctx, a):
    op = a.path.split()[-1]
    if op == "list":
        return ctx.me()["rooms"]
    if op == "create":
        data = {"name": a.name}
        for key in ("rule", "ruleset"):
            if getattr(a, key) is not None:
                data[key] = getattr(a, key)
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
    for key in ("frozen", "ruleset", "rule", "dndDC", "cardApproval", "map_move_approval",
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
    text = input_text(a.text, a.stdin)
    data = {"channel": a.channel, "text": text}
    if a.mention:
        data["mentions"] = list(dict.fromkeys(ctx.seat(view, name) for name in a.mention))
    if a.alias:
        data["as"] = a.alias
    return ctx.action(view["id"], "chat.send", data)


def dm(ctx, a):
    view = ctx.view()
    text = input_text(a.text, a.stdin)
    rid = view["id"]
    target = a.target
    threads = view["threads"]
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
                result = ctx.action(rid, "thread.create", {"members": [peer]}, step="open-dm:" + peer)
                channel = result.get("channel")
                if not channel:
                    raise CLIError("当前席位无法读取私聊")
    return ctx.action(rid, "chat.send", {"channel": channel, "text": text})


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
    optional_room(add("use", use, "设置或查看默认房间"))
    for op in ("list", "create", "join", "lounge", "show", "archive", "settings"):
        p = add("room " + op, room, "房间 " + op)
        if op in ("show", "archive", "settings"):
            optional_room(p)
        if op == "create":
            p.add_argument("name")
            p.add_argument("--ruleset", choices=("coc", "dnd", "custom"))
            p.add_argument("--rule")
        if op == "join":
            p.add_argument("invite")
            p.add_argument("--name")
        if op == "archive":
            p.add_argument("--restore", action="store_true")
        if op == "settings":
            add_payload(p)
            p.add_argument("--ruleset", choices=("coc", "dnd", "custom"))
            p.add_argument("--rule")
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
    p = add("timeline edit", edit, "修订、隐藏或恢复一条事件")
    optional_room(p)
    p.add_argument("event", type=int)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--text")
    mode.add_argument("--stdin", action="store_true")
    mode.add_argument("--hide", action="store_true")
    mode.add_argument("--restore", action="store_true")
