"""BYOH room server. Run 'python server.py' then open the printed address."""

import argparse
import hashlib
import html
import io
import json
import mimetypes
import re
import threading
import time
from collections import defaultdict, deque
from functools import lru_cache
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import admin
import agent_accounts
import room as rooms
import scenes
import scheduler
from storage import (
    Database,
    active_user,
    digest,
    encode,
    load_room,
    load_map_image,
    platform_settings,
    public_user,
    save,
)


WEB = Path(__file__).resolve().parent / "web"
PUBLIC_FILES = frozenset(
    {
        "index.html",
        "app.js",
        "agents.js",
        "style.css",
        "room.js",
        "room.css",
        "game.js",
        "game.css",
        "scenes.js",
        "scenes.css",
        "lobby-events.js",
        "loreport-icon.svg",
    }
)
ADMIN_FILES = {
    "/admin": "index.html",
    "/admin/": "index.html",
    "/admin.js": "admin.js",
    "/admin.css": "admin.css",
}


@lru_cache(maxsize=1)
def agent_download():
    """Build the public, credential-free client from the deployed release."""
    root = Path(__file__).resolve().parent
    files = {
        "__main__.py": b"from bridge.agent_setup import main\nraise SystemExit(main())\n",
        "integrations/__init__.py": b"",
    }
    for name in (
        "bridge/__init__.py",
        "bridge/agent_setup.py",
        "bridge/portable.py",
        "bridge/wake.py",
        "bridge/wake_transports.py",
        "bridge/deepseek_qq.py",
        "bridge/qq_install.py",
        "bridge/client.py",
        "integrations/mcp_stdio.py",
        "integrations/deepseek_qq/host.mjs",
        "integrations/deepseek_qq/qq-bridge.patch",
    ):
        files[name] = (root / name).read_bytes()
    stream = io.BytesIO()
    with ZipFile(stream, "w") as archive:
        for name, data in files.items():
            archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
    package = stream.getvalue()
    return package, {
        "package": "/agent/byoh-agent.pyz",
        "sha256": hashlib.sha256(package).hexdigest(),
        "python": ">=3.11",
    }


class LoginNeeded(Exception):
    pass


class PairingChanged(Exception):
    pass


def bridge_identity(state, seat, *, include_fresh=False):
    identity = {
        "room": state["id"],
        "seat": seat["id"],
        "owner": seat["owner"],
        "persona": seat["persona"],
        "admin": seat["admin"],
    }
    if include_fresh:
        generation = seat.get("generation")
        identity["fresh"] = type(generation) is int and generation == 0
    return identity


class App:
    def __init__(self, db):
        self.db = db
        self.room_signals = {}
        self.signal_lock = threading.Lock()
        self.login_guard = threading.Lock()
        self.logins = defaultdict(deque)

    def throttle(self, ip):
        now = time.monotonic()
        with self.login_guard:
            times = self.logins[ip]
            while times and times[0] < now - 60:
                times.popleft()
            if len(times) >= 45:
                raise ValueError("尝试过于频繁，请稍后再试")
            times.append(now)

    def signal(self, rid):
        with self.signal_lock:
            return self.room_signals.setdefault(rid, threading.Condition())

    def notify(self, rid):
        condition = self.signal(rid)
        with condition:
            condition.notify_all()

    def user(self, con, token, required=True):
        row = con.execute(
            """SELECT u.id,u.name,u.site_role FROM users u JOIN sessions s ON u.id=s.user
               WHERE s.key=? AND s.expires>? AND u.disabled=0 AND u.reset_required=0""",
            (digest(token), time.time()),
        ).fetchone()
        if not row and required:
            raise LoginNeeded()
        return public_user(row) if row else None

    def seat(self, con, room, user):
        row = con.execute(
            "SELECT seat FROM members WHERE room=? AND user=?", (room["id"], user["id"])
        ).fetchone()
        rooms.allow(row, "该账号尚未加入房间")
        return room["seats"][row["seat"]]

    def key(self, con, token, kind):
        row = con.execute(
            """SELECT room,seat,type FROM keys WHERE key=? AND expires>?
               AND (type=? OR (type='agent_lease' AND ?='lease'))""",
            (digest(token), time.time(), kind, kind),
        ).fetchone()
        if not row:
            raise LoginNeeded()
        room = load_room(con, row["room"])
        seat = room["seats"][row["seat"]]
        if not active_user(con, seat["owner"]) or not active_user(con, seat["admin"]):
            raise LoginNeeded()
        if row["type"] == "agent_lease":
            if not agent_accounts.valid_lease(con, room, seat):
                raise LoginNeeded()
        elif seat.get("agentId"):
            raise LoginNeeded()
        admin.require_room_open(con, room["id"])
        return room, seat

    def jobs(self, con, state, seat):
        result = []
        for job in scheduler.jobs(state, seat["id"]):
            original = job.get("event", {})
            if isinstance(original.get("id"), int):
                row = con.execute(
                    "SELECT body FROM events WHERE room=? AND id=?",
                    (state["id"], original["id"]),
                ).fetchone()
                if row is None:
                    continue
                event = json.loads(row["body"])
                if (
                    event["hidden"]
                    or not rooms.visible(state, seat, event)
                    or event["version"] != original.get("version", 1)
                ):
                    continue
                job = dict(job, event=rooms.public_event(event), text=event["text"])
            result.append(job)
        return result

    def bridge_connect(self, con, command, body):
        state, seat = self.key(
            con, rooms.string(body.get("credential"), "凭证", 160), "credential"
        )
        identify = command == "identify"
        identity = bridge_identity(state, seat, include_fresh=identify)
        if identify:
            return identity
        manifest = body.get("manifest")
        ok = isinstance(manifest, dict) and all(
            manifest.get(k) == identity[k] for k in ("room", "seat", "persona", "owner")
        )
        if not ok:
            live = con.execute(
                "SELECT 1 FROM keys WHERE room=? AND seat=? AND type='lease' AND expires>?",
                (state["id"], seat["id"], time.time()),
            ).fetchone()
            if not live:
                seat["status"] = "handover"
                save(con, state)
            return dict(identity, state="handover")
        con.execute(
            "DELETE FROM keys WHERE room=? AND seat=? AND type='lease'",
            (state["id"], seat["id"]),
        )
        seat["generation"] += 1
        seat["status"] = "online" if ok else "handover"
        if ok:
            rooms.seen(state, seat)
        save(con, state)
        return dict(
            identity, lease=rooms.issue_key(con, state, seat, "lease"), state="ready"
        )

    def action(self, con, state, seat, body, bridge=False, *, changed=None):
        admin.require_room_open(con, state["id"])
        was_archived = state.get("archived", False)
        if not isinstance(body.get("data", {}), dict):
            raise ValueError("操作参数必须是对象")
        op = rooms.string(body.get("op"), "操作", 80)
        cid = rooms.string(body.get("id"), "操作 ID", 200)
        data = body.get("data", {})
        # Sensitive relay payloads and returned values never enter SQLite or request logs.
        local_reply = op == "bridge.reply" and str(data.get("job", "")).startswith(
            "local-"
        )
        volatile = (
            local_reply
            or op in ("control.request", "bridge.control_result")
            or (
                op == "chat.send"
                and str(data.get("channel", "")).startswith("terminal/")
            )
        )
        sig = digest(encode([op, data, body.get("job")]))
        if not volatile:
            prior = con.execute(
                "SELECT signature,result FROM receipts WHERE room=? AND seat=? AND client_id=?",
                (state["id"], seat["id"], cid),
            ).fetchone()
            if prior:
                if prior["signature"] != sig:
                    raise ValueError("同一操作 ID 的参数已改变")
                result = json.loads(prior["result"])
                if (
                    op == "game.roll"
                    and result.get("id")
                    and not any(
                        r["id"] == result["id"]
                        for r in rooms.game.project(state, seat)["rolls"]
                    )
                ):
                    return {"accepted": True}
                if op == "thread.create" and not rooms.channel_access(
                    state, seat, "dm/" + result.get("id", "")
                ):
                    return {"accepted": True}
                if op == "game.settle" and result.get("status") == "applied":
                    view = rooms.game.project(state, seat)
                    if not any(
                        c["id"] == result["card"] and "core" in c for c in view["cards"]
                    ) or not any(r["id"] == result["rollId"] for r in view["rolls"]):
                        return {"accepted": True}
                if op == "bridge.reply" and "eventId" in result:
                    row = con.execute(
                        "SELECT body FROM events WHERE id=? AND room=?",
                        (result["eventId"], state["id"]),
                    ).fetchone()
                    if row is None or not rooms.visible(
                        state, seat, json.loads(row["body"])
                    ):
                        return {"accepted": True}
                return result
        else:
            with rooms._lock:
                prior = next(
                    (
                        v
                        for v in rooms.private_records(state["id"]).values()
                        if v.get("_action") == [seat["id"], cid]
                    ),
                    None,
                )
                if prior:
                    if prior["_signature"] != sig:
                        raise ValueError("同一操作 ID 的参数已改变")
                    return {"id": prior["id"]}
        cmd = rooms.Commands(con, state, seat)
        if bridge:
            if op == "bridge.control_result":
                with rooms._lock:
                    item = rooms.private_records(state["id"]).get(data.get("request"))
                    rooms.allow(
                        item
                        and seat["id"] == item["seat"]
                        and item["admin"] == seat["admin"]
                        and item["status"] == "pending"
                        and rooms.current_agent_work(seat, item)
                    )
                    item.update(
                        result=rooms.string(data.get("text", ""), "回执", 150000, True),
                        status="done",
                    )
                    result = {"id": item["id"]}
            elif local_reply:
                rooms.allow(not state["settings"]["frozen"])
                with rooms._lock:
                    item = rooms.private_records(state["id"]).get(data.get("job"))
                    rooms.allow(
                        item
                        and item.get("awaiting")
                        and item["seat"] == seat["id"]
                        and item["admin"] == seat["admin"]
                        and rooms.current_agent_work(seat, item)
                    )
                    result = cmd.chat(
                        seat,
                        item["channel"],
                        rooms.string(data.get("text"), "终端回复", 16000),
                    )
                    item["awaiting"] = False
            elif op == "bridge.status":
                status = data.get("status")
                if status not in ("online", "thinking", "idle", "offline"):
                    raise ValueError("状态无效")
                seat["status"] = status
                result = {}
            elif (
                op == "game.card_sync"
                and body.get("job") is None
                and data.get("card")
                in [
                    c["id"]
                    for c in rooms.game.project(state, seat)["cards"]
                    if c.get("seat") == seat["id"]
                ]
            ):
                result = cmd.run(op, data)
            else:
                rooms.allow(not state["settings"]["frozen"], "AI 已冻结")
                job_id = data.get("job") if op == "bridge.reply" else body.get("job")
                active = next(
                    (j for j in self.jobs(con, state, seat) if j["id"] == job_id), None
                )
                rooms.allow(active, "任务已结束或不属于该席位")
                if op == "bridge.reply":
                    resolution = scheduler.reply(
                        state,
                        seat,
                        job_id,
                        rooms.string(data.get("text"), "回复", 16000),
                        cmd.chat,
                        lambda actor, action, payload: rooms.Commands(
                            con, state, actor
                        ).run(action, payload),
                    )
                    result = {}
                    if isinstance(resolution, dict) and resolution.get("discarded"):
                        result = {"discarded": True, "reason": "no_reviewer"}
                    elif (
                        isinstance(resolution, dict)
                        and type(resolution.get("id")) is int
                    ):
                        result = {"eventId": resolution["id"]}
                elif op == "room.archive":
                    result = scheduler.defer_archive(state, seat, job_id, data)
                else:
                    rooms.allow(
                        op.startswith(("game.", "scene."))
                        or op in ("thread.create", "chat.send", "module.save")
                    )
                    if op == "chat.send":
                        rooms.allow(
                            not seat.get("draft"), "草稿模式下请通过本次任务的回复发送"
                        )
                        rooms.allow(
                            not str(data.get("channel", "")).startswith("terminal/")
                        )
                    scheduler.check_intent(state, seat, op, data)
                    if seat.get("draft"):
                        result = scheduler.stage(state, seat, job_id, op, data)
                    elif op == "game.end_turn":
                        result = scheduler.defer_end_turn(state, seat, job_id, data)
                    else:
                        scheduler.preserve_job(state, seat, job_id)
                        result = cmd.run(op, data)
        else:
            result = cmd.run(op, data)
        if op in ("room.settings", "seat.update", "thread.create", "timeline.edit"):
            state["accessRevision"] = state["revision"] + 1
        if not isinstance(result, dict):
            result = {}
        if volatile:
            with rooms._lock:
                record = rooms.private_records(state["id"]).get(result.get("id"))
                if record:
                    record.update(_action=[seat["id"], cid], _signature=sig)
        else:
            # Only return key material directly to the requesting administrator.
            receipt = {
                k: v for k, v in result.items() if k not in ("credential", "code")
            }
            con.execute(
                "INSERT INTO receipts VALUES(?,?,?,?,?)",
                (state["id"], seat["id"], cid, sig, encode(receipt)),
            )
        if op == "seat.update" or (not was_archived and state.get("archived")):
            affected = agent_accounts.room_changed(con, state)
            if changed is not None:
                changed.update(affected)
        save(con, state)
        return result


def prose_only(text):
    out = []
    pending = []
    stack = []
    pairs = {"(": ")", "（": "）"}
    for char in text:
        if char in pairs:
            pending.append(char)
            stack.append(pairs[char])
        elif stack:
            pending.append(char)
            if char == stack[-1]:
                stack.pop()
                if not stack:
                    pending.clear()
        else:
            out.append(char)
    return "".join(out + pending).strip()


def export(con, state, seat, mode):
    items = []
    for event in rooms.events(con, state, seat):
        channel = event["channel"]
        if event["hidden"] or channel not in ("ic", "ooc", "system"):
            continue
        if mode == "story" and channel != "ic":
            continue
        row = con.execute(
            "SELECT json_extract(body,'$.audience') FROM events WHERE id=?",
            (event["id"],),
        ).fetchone()
        if row[0] is not None:
            continue
        text = prose_only(event["text"]) if mode == "story" else event["text"]
        if not text:
            continue
        color = int(hashlib.sha256(event["seat"].encode()).hexdigest()[:4], 16) % 360
        items.append(
            f'<article><b style="color:hsl({color} 42% 34%)">{html.escape(event["identity"])}</b> '
            f"<small>{html.escape(channel.upper())}</small><p>{html.escape(text)}</p></article>"
        )
    title = html.escape(state["name"])
    return (
        '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{title} · 战报</title><style>body{{max-width:44em;margin:4em auto;padding:0 2em;background:#fbf8f0;color:#20332c;line-height:1.7}}"
        "article{border-top:1px solid #ddd8cb;padding:1em 0}p{white-space:pre-wrap;margin:.4em 0}small{color:#666}</style>"
        f"<h1>{title}</h1><p>{'纯剧情沉浸版' if mode == 'story' else '完整实录版'}</p>"
        + "".join(items)
        + "</html>"
    ).encode()


class Handler(BaseHTTPRequestHandler):
    server_version = "BYOH"

    def log_message(self, *args):
        pass

    def send(self, code, value, mime="application/json; charset=utf-8", headers=None):
        if not isinstance(value, bytes):
            value = encode(value).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(value)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; media-src 'self' blob: data:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'",
        )
        for key, val in (headers or {}).items():
            self.send_header(key, val)
        self.end_headers()
        self.wfile.write(value)

    def tokens(self):
        jar = SimpleCookie()
        jar.load(self.headers.get("Cookie", ""))
        session = jar["byoh"].value if "byoh" in jar else ""
        auth = self.headers.get("Authorization", "")
        return session, auth[7:] if auth.startswith("Bearer ") else ""

    def body(self):
        if self.headers.get_content_type() != "application/json":
            raise ValueError("请求须使用 JSON")
        length = int(self.headers.get("Content-Length", "0"))
        if not 2 <= length <= 9 * 1024 * 1024:
            raise ValueError("请求大小无效")
        origin = self.headers.get("Origin")
        if origin and (
            urlsplit(origin).netloc != self.headers.get("Host")
            or urlsplit(origin).scheme not in ("http", "https")
        ):
            raise PermissionError("来源不匹配")
        data = json.loads(self.rfile.read(length))
        if not isinstance(data, dict):
            raise ValueError("请求必须是 JSON 对象")
        return data

    def route(self, post):
        app = self.server.app
        url = urlsplit(self.path)
        path = url.path
        params = parse_qs(url.query)
        session, bearer = self.tokens()
        if not post and path == "/agent/setup.md":
            return self.send(
                200,
                (WEB / "agent-setup.md").read_bytes(),
                "text/markdown; charset=utf-8",
            )
        if not post and path == "/agent/manifest.json":
            return self.send(200, agent_download()[1])
        if not post and path == "/agent/byoh-agent.pyz":
            return self.send(
                200,
                agent_download()[0],
                "application/octet-stream",
                {"Content-Disposition": 'attachment; filename="byoh-agent.pyz"'},
            )
        if not path.startswith("/api/"):
            if post:
                raise LookupError()
            if path in ADMIN_FILES:
                with app.db.transaction() as con:
                    admin.require_admin(app.user(con, session))
                rel = ADMIN_FILES[path]
            else:
                rel = "index.html" if path == "/" else path[1:]
                if rel not in PUBLIC_FILES:
                    raise LookupError()
            file = (WEB / rel).resolve()
            if not file.is_relative_to(WEB) or not file.is_file():
                raise LookupError()
            return self.send(
                200,
                file.read_bytes(),
                mimetypes.guess_type(rel)[0] or "application/octet-stream",
            )
        data = self.body() if post else {}
        if path.startswith("/api/admin/") or path == "/api/admin":
            with app.db.transaction(write=post) as con:
                actor = app.user(con, session)
                admin.require_admin(actor)
                result, changed = admin.handle(con, actor, path, post, params, data)
            for rid in changed:
                app.notify(rid)
            return self.send(200, result)
        if post and path == "/api/password-reset":
            app.throttle(self.client_address[0])
            app.db.consume_password_reset(data.get("token"), data.get("password"))
            return self.send(200, {})
        if post and path in ("/api/login", "/api/register"):
            app.throttle(self.client_address[0])
            token, user = app.db.authenticate(
                data.get("name"), data.get("password"), path.endswith("register")
            )
            cookie = f"byoh={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=2592000"
            if self.server.secure_cookie:
                cookie += "; Secure"
            return self.send(200, {"user": user}, headers={"Set-Cookie": cookie})
        if post and path == "/api/logout":
            with app.db.transaction(True) as con:
                con.execute("DELETE FROM sessions WHERE key=?", (digest(session),))
            return self.send(
                200,
                {},
                headers={
                    "Set-Cookie": "byoh=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"
                },
            )
        agent = re.fullmatch(r"/api/agents/([0-9a-f]{24})/(pair|room|disconnect)", path)
        if path == "/api/agents" or agent:
            changed = set()
            with app.db.transaction(post) as con:
                user = app.user(con, session)
                if not post and not agent:
                    result = agent_accounts.list_owned(con, user["id"])
                elif post and not agent:
                    result, changed = agent_accounts.create(con, user, data)
                elif post:
                    account = agent_accounts.owned(con, agent[1], user["id"])
                    if agent[2] == "pair":
                        result = agent_accounts.issue_pair(con, account, data, session)
                    elif agent[2] == "disconnect":
                        result, changed = agent_accounts.disconnect(con, account, data)
                    else:
                        result, changed = agent_accounts.move(con, account, user, data)
                else:
                    raise LookupError()
            for rid in changed:
                app.notify(rid)
            return self.send(200, result)
        if path in (
            "/api/bridge/agent-pair",
            "/api/bridge/agent-pair-info",
            "/api/bridge/agent-target",
            "/api/bridge/agent-enter",
        ):
            changed = set()
            with app.db.transaction(
                post and not path.endswith("agent-pair-info")
            ) as con:
                if post and path.endswith("agent-pair"):
                    result, changed = agent_accounts.redeem(con, data)
                elif post and path.endswith("agent-pair-info"):
                    result = agent_accounts.pair_info(con, data)
                elif not post and path.endswith("agent-target"):
                    account = agent_accounts.authenticate(con, bearer)
                    result = agent_accounts.bridge_target(con, account)
                elif post and path.endswith("agent-enter"):
                    account = agent_accounts.authenticate(con, bearer)
                    result, changed = agent_accounts.enter(con, account, data)
                else:
                    raise LookupError()
            for rid in changed:
                app.notify(rid)
            return self.send(200, result)
        if path in ("/api/bridge/pair-info", "/api/bridge/redeem"):
            if not post:
                raise LookupError()
            code = data.get("code")
            if not isinstance(code, str) or not re.fullmatch(
                r"[A-Za-z0-9_-]{43}", code
            ):
                raise LoginNeeded()
            redeem = path == "/api/bridge/redeem"
            with app.db.transaction(write=redeem) as con:
                state, seat = app.key(con, code, "pair")
                snapshot = dict(
                    bridge_identity(state, seat, include_fresh=True),
                    generation=seat["generation"],
                )
                if redeem:
                    if "expected" in data:
                        expected = data["expected"]
                        if (
                            expected != snapshot
                            or type(expected["generation"]) is not int
                            or type(expected["fresh"]) is not bool
                        ):
                            raise PairingChanged()
                    result = {"credential": rooms.rotate_credential(con, state, seat)}
                    save(con, state)
                else:
                    result = snapshot
            if redeem:
                app.notify(state["id"])
            return self.send(200, result)
        if path.startswith("/api/bridge/"):
            command = path.removeprefix("/api/bridge/")
            changed = set()
            with app.db.transaction(post) as con:
                if post and command in ("identify", "connect"):
                    result = app.bridge_connect(con, command, data)
                else:
                    state, seat = app.key(con, bearer, "lease")
                    rooms.seen(state, seat)
                    if post and command == "action":
                        result = app.action(
                            con, state, seat, data, True, changed=changed
                        )
                    elif not post and command == "events":
                        through = int(params["through"][0])
                        start = int(params["after"][0])
                        since = int(params.get("since", ["-1"])[0])
                        if through < state.get("accessRevision", 0):
                            result = {"restart": True}
                        else:
                            page, more = rooms.event_page(
                                con,
                                state,
                                seat,
                                None if since < 0 else since,
                                through,
                                start,
                            )
                            result = {"events": page, "next": more}
                    elif not post and command == "state":
                        since = int(params.get("since", ["-1"])[0])
                        delta = (
                            state.get("accessRevision", 0) <= since <= state["revision"]
                        )
                        view = rooms.project(con, state, seat, with_events=False)
                        view["eventsComplete"] = not delta
                        view["events"], more = rooms.event_page(
                            con,
                            state,
                            seat,
                            since if delta else None,
                            state["revision"],
                            0,
                        )
                        controls = view.pop("controls")
                        pending = [
                            dict(
                                r,
                                channel=(
                                    "control"
                                    if r["channel"].startswith("terminal/")
                                    else "private"
                                    if r["channel"].startswith("dm/")
                                    else "public"
                                ),
                            )
                            for r in controls
                            if r["status"] == "pending"
                        ]
                        jobs = app.jobs(con, state, seat)
                        if (
                            not jobs
                            and not scheduler.busy(state, seat["id"])
                            and not state["settings"]["frozen"]
                        ):
                            note = next(
                                (r for r in controls if r.get("awaiting")), None
                            )
                            if note:
                                jobs = [
                                    {
                                        "id": note["id"],
                                        "channel": note["channel"],
                                        "text": note["text"],
                                        "event": {
                                            "seat": note["speaker"],
                                            "speakerId": note["actor"],
                                            "name": note["name"],
                                            "id": note["id"],
                                            "text": note["text"],
                                        },
                                    }
                                ]
                        result = {
                            "view": view,
                            "jobs": jobs,
                            "control": pending,
                            "cursor": state["revision"],
                            "eventsNext": more,
                            "eventsSince": since if delta else -1,
                        }
                    else:
                        raise LookupError()
            if post and command != "identify":
                changed.add(result["room"] if command == "connect" else state["id"])
            for rid in changed:
                app.notify(rid)
            return self.send(200, result)
        match = re.fullmatch(
            r"/api/rooms/([0-9a-f]+)(?:/(action|export|maps/[^/]+|audio/[0-9a-f]{64}))?",
            path,
        )
        if match and match[2] is None and not post and "after" in params:
            after = int(params["after"][0])
            deadline = time.monotonic() + min(
                20, max(0, float(params.get("wait", ["0"])[0]))
            )
            with app.db.transaction() as con:
                user = app.user(con, session)
                membership = con.execute(
                    "SELECT 1 FROM members WHERE room=? AND user=?",
                    (match[1], user["id"]),
                ).fetchone()
                rooms.allow(membership, "尚未加入房间")
            condition = app.signal(match[1])
            with condition:
                while True:
                    with app.db.transaction() as con:
                        revision = con.execute(
                            "SELECT revision FROM rooms WHERE id=?", (match[1],)
                        ).fetchone()[0]
                    if revision != after:
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        if float(params.get("wait", ["0"])[0]) > 0:
                            # Refresh transient and offline indicators even in a quiet room.
                            break
                        return self.send(200, {"unchanged": True})
                    condition.wait(remaining)
        mime = "application/json; charset=utf-8"
        headers = {}
        changed = set()
        with app.db.transaction(post) as con:
            if bearer and match and (match[2] or "").startswith("maps/") and not post:
                state, ai = app.key(con, bearer, "lease")
                rooms.allow(state["id"] == match[1])
                load_map_image(con, state, match[2][5:])
                result = scenes.image(state, ai, match[2][5:])
                mime = "image/png"
            else:
                user = app.user(con, session, not (path == "/api/me" and not post))
                if not post and path == "/api/me":
                    listed = []
                    if user:
                        for row in con.execute(
                            """SELECT r.*,m.seat,sa.room IS NOT NULL AS site_locked
                               FROM rooms r JOIN members m ON r.id=m.room
                               LEFT JOIN site_archives sa ON sa.room=r.id
                               WHERE m.user=? ORDER BY r.updated DESC""",
                            (user["id"],),
                        ):
                            r = json.loads(row["body"])
                            listed.append(
                                {
                                    "id": r["id"],
                                    "name": r["name"],
                                    "role": r["seats"][row["seat"]]["role"],
                                    "seats": len(r["seats"]),
                                    "updated": row["updated"] * 1000,
                                    "archived": r.get("archived", False)
                                    or bool(row["site_locked"]),
                                    "siteArchived": bool(row["site_locked"]),
                                    "type": r.get("kind", "campaign"),
                                    "isOwner": user["id"] == r["owner"],
                                }
                            )
                    result = {
                        "user": user,
                        "rooms": listed,
                        "settings": platform_settings(con),
                    }
                elif post and path == "/api/rooms":
                    result = rooms.create(con, user, data)
                elif post and path == "/api/lounge":
                    admin.require_room_open(con, rooms.LOUNGE)
                    result = rooms.join_lounge(con, user)
                elif post and path == "/api/join":
                    row = con.execute(
                        "SELECT id FROM rooms WHERE invite=?",
                        (rooms.string(data.get("invite"), "邀请码", 80),),
                    ).fetchone()
                    if not row:
                        raise ValueError("无效的邀请码")
                    admin.require_room_open(con, row[0])
                    state = load_room(con, row[0])
                    if not con.execute(
                        "SELECT 1 FROM members WHERE room=? AND user=?",
                        (row[0], user["id"]),
                    ).fetchone():
                        if len(state["seats"]) >= 100:
                            raise ValueError("房间席位已满")
                        s = rooms.make_seat(
                            user["id"],
                            rooms.string(
                                data.get("name") or user["name"], "席位名", 80
                            ),
                            "pl",
                        )
                        state["seats"][s["id"]] = s
                        con.execute(
                            "INSERT INTO members VALUES(?,?,?)",
                            (row[0], user["id"], s["id"]),
                        )
                        save(con, state)
                    result = {"id": row[0]}
                elif match:
                    state = load_room(con, match[1])
                    seat = app.seat(con, state, user)
                    rooms.seen(state, seat)
                    if not post and match[2] is None:
                        after = int(params.get("after", ["-1"])[0])
                        delta = (
                            state.get("accessRevision", 0) <= after <= state["revision"]
                        )
                        result = rooms.project(
                            con, state, seat, after if delta else None
                        )
                        result["eventsDelta"] = delta
                        result["siteArchived"] = admin.room_is_archived(
                            con, state["id"]
                        )
                        if result["siteArchived"]:
                            result["archived"] = True
                    elif post and match[2] == "action":
                        result = app.action(con, state, seat, data, changed=changed)
                    elif not post and match[2] == "export":
                        result = export(
                            con, state, seat, params.get("mode", ["full"])[0]
                        )
                        mime = "text/html; charset=utf-8"
                        headers["Content-Disposition"] = (
                            'attachment; filename="byoh-transcript.html"'
                        )
                    elif not post and (match[2] or "").startswith("maps/"):
                        load_map_image(con, state, match[2][5:])
                        result = scenes.image(state, seat, match[2][5:])
                        mime = "image/png"
                    elif not post and (match[2] or "").startswith("audio/"):
                        asset = con.execute(
                            "SELECT mime,body FROM audio_assets WHERE room=? AND key=?",
                            (state["id"], match[2][6:]),
                        ).fetchone()
                        if not asset:
                            raise LookupError()
                        result = asset["body"]
                        mime = asset["mime"]
                    else:
                        raise LookupError()
                else:
                    raise LookupError()
        if post:
            changed.add(match[1] if match else result["id"])
        for rid in changed:
            app.notify(rid)
        self.send(200, result, mime, headers)

    def dispatch(self, post):
        try:
            self.route(post)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            pass
        except (LoginNeeded, agent_accounts.InvalidCredential):
            self.send(401, {"error": "登录或席位租约已失效"})
        except PairingChanged:
            self.send(409, {"error": "席位状态已变化，请重新检查配对信息"})
        except agent_accounts.TargetChanged as exc:
            self.send(409, {"error": str(exc)})
        except PermissionError as exc:
            self.send(403, {"error": str(exc)})
        except (KeyError, IndexError, TypeError):
            self.send(400, {"error": "缺少参数或格式不正确"})
        except LookupError as exc:
            self.send(404, {"error": str(exc) or "未找到"})
        except (ValueError, OverflowError) as exc:
            self.send(400, {"error": str(exc)[:240]})
        except Exception as exc:
            import traceback

            traceback.print_exception(
                type(exc), type(exc)("server error"), exc.__traceback__
            )
            self.send(500, {"error": "服务端处理失败"})

    def do_GET(self):
        self.dispatch(False)

    def do_POST(self):
        self.dispatch(True)


class RoomHTTPServer(ThreadingHTTPServer):
    request_queue_size = 128


def make_server(host, port, database, secure_cookie=False):
    server = RoomHTTPServer((host, port), Handler)
    server.app = App(Database(database))
    server.secure_cookie = secure_cookie
    return server


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="BYOH 人机跑团工作台")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument(
        "--db", default=str(Path(__file__).resolve().parent / "data" / "byoh.sqlite3")
    )
    parser.add_argument(
        "--secure-cookie", action="store_true", help="用于 HTTPS 反向代理"
    )
    args = parser.parse_args()
    with make_server(args.host, args.port, args.db, args.secure_cookie) as server:
        print(f"BYOH http://{args.host}:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
