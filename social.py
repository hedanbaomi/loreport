"""Site-wide contacts, direct conversations and isolated device deliveries.

All mutations run inside the caller's BEGIN IMMEDIATE transaction. No campaign
state, room IDs, prompts, or device credentials are part of an inbox projection.
"""
import re
import secrets
import time

from storage import ACTIVE_ACCOUNT, account_name, active_user, digest, encode, uid


class Conflict(Exception):
    """The submitted relationship, message or delivery has changed."""


def _revoke(con, where, args):
    # A worker might still be producing a reply. Remove both its claim and the
    # history pointer, so a later pairing never receives the old device context.
    con.execute(
        f"""UPDATE social_messages SET status='cancelled' WHERE id IN
            (SELECT message FROM social_jobs WHERE result_hash IS NULL AND ({where}))""",
        args,
    )
    con.execute(f"DELETE FROM social_jobs WHERE {where}", args)


def revoke_agent(con, agent, *, friends_only=False):
    if friends_only:
        _revoke(con, "agent=? AND relation<>''", (agent,))
    else:
        _revoke(con, "agent=?", (agent,))
        con.execute("UPDATE agent_accounts SET dm_seen=0 WHERE id=?", (agent,))


# The pair is canonical in both directions. An AI dialog instead has exactly
# one human participant, even when its device belongs to another user.
def _pair(first, second):
    return (first, second) if first < second else (second, first)


def _link(con, first, second):
    return con.execute("SELECT * FROM social_links WHERE a=? AND b=?", _pair(first, second)).fetchone()


def _friend(con, first, second):
    row = _link(con, first, second)
    return row["id"] if row and row["accepted"] else None


def _string_id(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{24}", value):
        raise ValueError("联系人编号无效")
    return value


def _fields(data, required, optional=()):
    if not set(required) <= data.keys() <= set(required) | set(optional):
        raise ValueError("参数缺失或包含多余字段")


def _text(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 4000:
        raise ValueError("消息长度应为 1 至 4000 个字符")
    if "\x00" in value or re.search(r"[\ud800-\udfff]", value):
        raise ValueError("消息中包含无效字符")
    return value.strip()


def _number(value, parameter):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,19}", value):
        value = int(value)
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError(f"{parameter}无效")
    return value


def _receipt(con, me, request_id, action):
    if not isinstance(request_id, str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,120}", request_id):
        raise ValueError("请求编号无效")
    signature = digest(encode(action))
    prior = con.execute(
        "SELECT signature,message FROM social_receipts WHERE actor=? AND request_id=?",
        (me, request_id),
    ).fetchone()
    if prior and prior["signature"] != signature:
        raise Conflict("此请求编号已用于另一项操作")
    return signature, prior


def _record(con, me, rid, other, signature, message=None):
    con.execute(
        "INSERT INTO social_receipts(actor,request_id,other,signature,message) VALUES (?,?,?,?,?)",
        (me, rid, other, signature, message),
    )


def _person(row, link, me, agents=()):
    if not link:
        relation = "none"
    elif link["accepted"]:
        relation = "friend"
    else:
        relation = "outgoing" if link["requester"] == me else "incoming"
    avatar = row["avatar_id"] if relation == "friend" else None
    return {
        "kind": "user", "id": row["id"], "name": row["name"],
        "avatar": f"/api/avatars/{avatar}" if avatar else None,
        "relation": relation, "relationId": link["id"] if link else None,
        "agents": list(agents),
    }


def _device(row, me):
    # Avoid reusing the account owner's agent projection here. The owner may
    # also have a private campaign, persona, terminal, and device diagnostics.
    avatar = row["avatar_id"]
    return {
        "kind": "agent", "id": row["id"], "name": row["name"],
        "avatar": f"/api/avatars/{avatar}" if avatar else None,
        "ownerId": row["owner"], "ownerName": row["owner_name"],
        "own": row["owner"] == me, "paired": bool(row["paired"]),
        "ready": bool(row["paired"] and row["dm_seen"] > time.time() - 90),
    }


_DEVICE_COLUMNS = """SELECT g.id,g.name,g.avatar_id,g.owner,u.name AS owner_name,
                            g.token_hash IS NOT NULL AS paired,g.friends_dm,g.dm_seen
                     FROM agent_accounts g JOIN users u ON u.id=g.owner
                     WHERE u.disabled=0 AND u.reset_required=0"""


def _devices(con, me, owners):
    groups = {}
    if owners:
        rows = con.execute(
            _DEVICE_COLUMNS + """
            AND g.owner IN (SELECT value FROM json_each(?))
            AND (g.owner=? OR (g.friends_dm=1 AND g.token_hash IS NOT NULL))
            ORDER BY g.name COLLATE NOCASE,g.id""", (encode(list(owners)), me),
        )
        for row in rows:
            groups.setdefault(row["owner"], []).append(_device(row, me))
    return groups


def _user(con, me, value, *, by_name=False):
    column = "name" if by_name else "id"
    row = con.execute(
        f"SELECT id,name,avatar_id FROM users WHERE {column}=? AND {ACTIVE_ACCOUNT}", (value,)
    ).fetchone()
    if not row:
        raise LookupError("没有找到可联系的用户")
    if row["id"] == me:
        raise ValueError("这是你自己的账号，可以直接在我的 AI 中找它聊天")
    return row


def _peer(con, me, kind, target):
    """Return the public profile, dialog identity and current authority."""
    _string_id(target)
    if kind == "user":
        row = _user(con, me, target)
        link = _link(con, me, target)
        friends = link and link["accepted"]
        devices = _devices(con, me, [target]).get(target, ()) if friends else ()
        return _person(row, link, me, devices), (*_pair(me, target), ""), link["id"] if friends else ""
    if kind != "agent":
        raise ValueError("联系人类型无效")
    row = con.execute(_DEVICE_COLUMNS + " AND g.id=?", (target,)).fetchone()
    relation = ""
    if not row:
        raise LookupError("该 AI 当前不可联系")
    if row["owner"] != me:
        relation = _friend(con, me, row["owner"])
        if not row["friends_dm"] or not row["paired"] or not relation:
            raise LookupError("该 AI 当前不可联系")
    return _device(row, me), (me, "", target), relation


def can_read_avatar(con, me, owner, scope, avatar):
    if scope not in ("user", "agent") or not owner or not _friend(con, me, owner):
        return False
    if not active_user(con, owner):
        return False
    if scope == "user":
        return bool(con.execute("SELECT 1 FROM users WHERE id=? AND avatar_id=?", (owner, avatar)).fetchone())
    return bool(con.execute(
        """SELECT 1 FROM agent_accounts WHERE owner=? AND avatar_id=?
           AND friends_dm=1 AND token_hash IS NOT NULL""", (owner, avatar),
    ).fetchone())


def _friend_action(con, me, data):
    _fields(data, ("op", "userId", "requestId"), ("relationId",))
    other = _string_id(data["userId"])
    op, rid, expected = data["op"], data["requestId"], data.get("relationId")
    if op not in ("request", "accept", "decline", "cancel", "remove"):
        raise ValueError("未知好友操作")
    if op == "request":
        if expected is not None:
            raise ValueError("新申请不能指定旧关系")
    else:
        _string_id(expected)
    _user(con, me, other)
    signature, prior = _receipt(con, me, rid, [op, other, expected])
    if prior:
        return {"ok": True}
    pair = _pair(me, other)
    current = _link(con, me, other)
    now = int(time.time())
    if op == "request":
        if current:
            if current["accepted"]:
                raise Conflict("你们已经是好友了")
            if current["requester"] != me:
                raise Conflict("对方已发来申请，请在好友申请中确认")
        else:
            con.execute(
                "INSERT INTO social_links(a,b,id,requester,changed) VALUES(?,?,?,?,?)",
                (*pair, uid(), me, now),
            )
    else:
        if not current or expected != current["id"]:
            raise Conflict("这份申请或好友关系已失效，请刷新")
        if current["accepted"] != (op == "remove"):
            raise Conflict("好友关系已变更，请刷新")
        if op != "remove" and (current["requester"] == me) != (op == "cancel"):
            raise PermissionError("只有申请接收方能同意或拒绝，发起方可以撤回")
        if op == "accept":
            con.execute("UPDATE social_links SET accepted=1,changed=? WHERE id=?", (now, expected))
        else:
            con.execute("DELETE FROM social_links WHERE id=?", (expected,))
            if op == "remove":
                _revoke(con, "relation=?", (expected,))
    _record(con, me, rid, other, signature)
    return {"ok": True}


_QUEUE_TTL = 24 * 3600
_LEASE = 300
_BACKLOG = 8


def _message(row, side, *, preview=False):
    status = row["status"]
    if status == "thinking" and (row["lease_until"] or 0) <= time.time():
        status = "failed"
    if status == "queued" and row["at"] <= time.time() - _QUEUE_TTL:
        status = "failed"
    text = row["body"]
    if preview and len(text) > 100:
        text = text[:100] + "…"
    return {"id": row["id"], "text": text, "mine": row["side"] == side,
            "at": row["at"], "status": status}


_VISIBLE_CHATS = """
    SELECT c.id AS chat,c.last_id,c.agent,u.id AS peer_user,u.name,u.avatar_id,
           CASE WHEN c.a=:me THEN 0 ELSE 1 END AS viewer
    FROM social_chats c
    LEFT JOIN agent_accounts g ON c.agent<>'' AND g.id=c.agent
    JOIN users u ON u.id=CASE WHEN c.agent<>'' THEN g.owner
                             WHEN c.a=:me THEN c.b ELSE c.a END
    WHERE (c.a=:me OR c.b=:me) AND u.disabled=0 AND u.reset_required=0
      AND (c.agent='' OR g.owner=:me OR
          (g.friends_dm=1 AND g.token_hash IS NOT NULL AND EXISTS (
              SELECT 1 FROM social_links l WHERE l.a=min(:me,g.owner)
              AND l.b=max(:me,g.owner) AND l.accepted=1)))
"""
_CONTACTS = """
    SELECT u.id AS id,u.name,u.avatar_id,l.id AS relation_id,l.requester,l.accepted
    FROM social_links l JOIN users u ON u.id=CASE WHEN l.a=:me THEN l.b ELSE l.a END
    WHERE (l.a=:me OR l.b=:me) AND u.disabled=0 AND u.reset_required=0
"""


def summary(con, me):
    counts = {"me": me}
    pending = con.execute(
        "SELECT count(*) FROM (" + _CONTACTS + ") WHERE accepted=0 AND requester<>:me", counts
    ).fetchone()[0]
    unread = con.execute(
        "SELECT count(*) FROM social_messages m JOIN (" + _VISIBLE_CHATS +
        ") v ON v.chat=m.chat WHERE m.unread_by=:me", counts,
    ).fetchone()[0]
    return {"unread": unread, "pending": pending}


def _inbox(con, me):
    contacts = con.execute(_CONTACTS + " ORDER BY l.changed DESC,u.name COLLATE NOCASE,l.id",
                           {"me": me}).fetchall()
    agents = _devices(con, me, [me] + [r["id"] for r in contacts if r["accepted"]])
    devices = {agent["id"]: agent for items in agents.values() for agent in items}
    people, chats = {}, []
    groups = {"incoming": [], "outgoing": [], "friend": []}
    for row in contacts:
        link = {"id": row["relation_id"], "requester": row["requester"], "accepted": row["accepted"]}
        person = _person(row, link, me, agents.get(row["id"], ()))
        people[row["id"]] = person
        groups[person["relation"]].append(person)
    # Resolve both human and agent authorizations before selecting even a preview.
    rows = con.execute(
        f"""WITH visible AS ({_VISIBLE_CHATS}),
            unread AS (SELECT chat,count(*) AS n FROM social_messages
                       WHERE unread_by=:me GROUP BY chat)
            SELECT v.*,m.id,m.body,m.side,m.at,m.status,j.lease_until,coalesce(n,0) AS unread
            FROM visible v JOIN social_messages m ON m.id=v.last_id
            LEFT JOIN social_jobs j ON j.message=m.id LEFT JOIN unread ON unread.chat=v.chat
            ORDER BY m.id DESC""", {"me": me},
    )
    for row in rows:
        if row["agent"]:
            peer = devices[row["agent"]]
        else:
            peer = people.get(row["peer_user"])
            if not peer:
                peer = _person({"id": row["peer_user"], "name": row["name"]}, None, me)
        chats.append({"peer": peer, "unread": row["unread"],
                      "last": _message(row, row["viewer"], preview=True)})
    return {"friends": groups["friend"], "incoming": groups["incoming"], "outgoing": groups["outgoing"],
            "mine": agents.get(me, []), "chats": chats, "unread": sum(c["unread"] for c in chats),
            "pending": len(groups["incoming"])}


def _dialog(con, identity):
    row = con.execute(
        "SELECT id FROM social_chats WHERE a=? AND b=? AND agent=?", identity,
    ).fetchone()
    return row["id"] if row else None


def _limit(con, peer, chat, side):
    if peer["kind"] == "user":
        if peer["relation"] != "friend" and chat and con.execute(
            "SELECT 1 FROM social_messages WHERE chat=? AND side=? AND introduction=1", (chat, side),
        ).fetchone():
            return "你已发过一条陌生人消息，成为好友后可以继续聊"
    elif not peer["paired"]:
        return "请先在「我的 AI」中连接这位 AI"
    elif chat:
        now = int(time.time())
        pending = con.execute(
            """SELECT count(*) FROM social_jobs j JOIN social_messages m ON j.message=m.id
               WHERE m.chat=? AND j.result_hash IS NULL
                 AND ((j.claim_hash IS NULL AND m.at>?) OR j.lease_until>?)""",
            (chat, now - _QUEUE_TTL, now),
        ).fetchone()[0]
        if pending >= _BACKLOG:
            return "这位 AI 还有多条消息待处理，请等它回复后再发"
    return ""


def _chat(con, me, data):
    _fields(data, ("kind", "id"), ("before",))
    peer, identity, _ = _peer(con, me, data["kind"], data["id"])
    chat = _dialog(con, identity)
    side = int(me != identity[0])
    before = _number(data.get("before", 2**63-1), "分页编号")
    rows = con.execute(
        """SELECT m.*,j.lease_until FROM social_messages m
           LEFT JOIN social_jobs j ON j.message=m.id
           WHERE m.chat=? AND m.id<? ORDER BY m.id DESC LIMIT 51""",
        (chat, before),
    ).fetchall()
    reason = _limit(con, peer, chat, side)
    page = rows[:50]
    unread_before = con.execute(
        "SELECT count(*) FROM social_messages WHERE chat=? AND unread_by=? AND id<?",
        (chat, me, page[-1]["id"]),
    ).fetchone()[0] if len(rows) > 50 else 0
    return {"peer": peer, "messages": [_message(r, side) for r in reversed(page)],
            "more": len(rows) > 50, "unreadBefore": unread_before, "canSend": not reason, "reason": reason}


def _read(con, me, data):
    _fields(data, ("kind", "id", "through"), ("from",))
    _, identity, _ = _peer(con, me, data["kind"], data["id"])
    chat = _dialog(con, identity)
    through = _number(data["through"], "已读位置")
    start = _number(data["from"], "已读起点") if "from" in data else 0
    if start > through:
        raise ValueError("已读区间无效")
    for mid in {start, through} - {0}:
        if not con.execute("SELECT 1 FROM social_messages WHERE id=? AND chat=?", (mid, chat)).fetchone():
            raise LookupError("找不到这条消息")
    con.execute(
        "UPDATE social_messages SET unread_by=NULL WHERE unread_by=? AND chat=? AND id BETWEEN ? AND ?",
        (me, chat, start, through),
    )
    return {"ok": True}


def _append(con, chat, side, text, status, unread_by=None, introduction=False):
    mid = con.execute(
        """INSERT INTO social_messages(chat,side,body,at,status,unread_by,introduction)
           VALUES(?,?,?,?,?,?,?)""",
        (chat, side, text, int(time.time()), status, unread_by, introduction),
    ).lastrowid
    con.execute("UPDATE social_chats SET last_id=? WHERE id=?", (mid, chat))
    return mid


def _send(con, me, data):
    _fields(data, ("kind", "id", "requestId", "text"))
    text = _text(data["text"])
    peer, identity, relation = _peer(con, me, data["kind"], data["id"])
    signature, prior = _receipt(con, me, data["requestId"], ["send", *identity, text])
    chat = _dialog(con, identity)
    side = int(me != identity[0])
    if prior:
        mid = prior["message"]
    else:
        if reason := _limit(con, peer, chat, side):
            raise PermissionError(reason)
        if not chat:
            chat = con.execute("INSERT INTO social_chats(a,b,agent) VALUES(?,?,?)", identity).lastrowid
        if peer["kind"] == "agent":
            mid = _append(con, chat, side, text, "queued")
            con.execute(
                """INSERT INTO social_jobs(id,agent,author,relation,message) VALUES(?,?,?,?,?)""",
                (uid(), peer["id"], me, relation, mid),
            )
            other = peer["ownerId"]
        else:
            other = peer["id"]
            mid = _append(con, chat, side, text, "sent", other, introduction=not relation)
        _record(con, me, data["requestId"], other, signature, mid)
    row = con.execute(
        """SELECT m.*,j.lease_until FROM social_messages m
           LEFT JOIN social_jobs j ON j.message=m.id WHERE m.id=? AND m.chat=?""", (mid, chat),
    ).fetchone()
    if not row:
        raise LookupError("消息已不存在")
    return {"message": _message(row, side)}


def request(con, me, post, path, data):
    if not post:
        if path in ("/api/social", "/api/social/summary"):
            _fields(data, ())
            return summary(con, me) if path.endswith("summary") else _inbox(con, me)
        if path == "/api/social/user":
            _fields(data, ("name",))
            row = _user(con, me, account_name(data["name"]), by_name=True)
            return {"user": _peer(con, me, "user", row["id"])[0]}
        if path == "/api/social/chat":
            return _chat(con, me, data)
    else:
        if path == "/api/social/friend":
            return _friend_action(con, me, data)
        if path == "/api/social/send":
            return _send(con, me, data)
        if path == "/api/social/read":
            return _read(con, me, data)
    raise LookupError("无此联系人操作")


def _authorized(con, account, job):
    if job["author"] == account["owner"]:
        return job["relation"] == ""
    return (account["friends_dm"] and active_user(con, job["author"])
            and _friend(con, job["author"], account["owner"]) == job["relation"])


def _history(con, job):
    # Only successful earlier exchanges from this exact friendship and device.
    rows = con.execute(
        """SELECT q.body,r.body FROM social_jobs j
           JOIN social_messages q ON q.id=j.message JOIN social_messages r ON r.id=j.reply
           WHERE j.agent=? AND j.author=? AND j.relation=? AND j.message<?
           ORDER BY j.message DESC LIMIT 8""",
        (job["agent"], job["author"], job["relation"], job["message"]),
    )
    history = []
    remaining = 12000
    for question, answer in rows:
        remaining -= len(question) + len(answer)
        if remaining < 0:
            break
        history.append((question, answer))
    return [{"role": role, "text": text} for q, a in reversed(history)
            for role, text in (("user", q), ("assistant", a))]


def _finish(con, job, status, *, result_hash=None, response=None):
    con.execute("UPDATE social_messages SET status=? WHERE id=?", (status, job["message"]))
    if result_hash:
        con.execute(
            "UPDATE social_jobs SET result_hash=?,reply=? WHERE id=?", (result_hash, response, job["id"]),
        )
    else:
        con.execute("DELETE FROM social_jobs WHERE id=?", (job["id"],))


def claim(con, account, data):
    """A device has one active lease. A lost answer never triggers a second generation."""
    _fields(data, ())
    now = int(time.time())
    aid = account["id"]
    if account["dm_seen"] < now - 20:
        con.execute("UPDATE agent_accounts SET dm_seen=? WHERE id=?", (now, aid))
    rows = con.execute(
        """SELECT j.*,m.at,m.body,u.name FROM social_jobs j
           JOIN social_messages m ON m.id=j.message JOIN users u ON u.id=j.author
           WHERE j.agent=? AND j.result_hash IS NULL ORDER BY j.message LIMIT 64""", (aid,),
    ).fetchall()
    for job in rows:
        if not _authorized(con, account, job):
            _finish(con, job, "cancelled")
            continue
        if job["claim_hash"]:
            if job["lease_until"] > now:
                break
            _finish(con, job, "failed")
            continue
        if job["at"] <= now - _QUEUE_TTL:
            _finish(con, job, "failed")
            continue
        claim_id = secrets.token_urlsafe(32)
        con.execute(
            "UPDATE social_jobs SET claim_hash=?,lease_until=? WHERE id=?",
            (digest(claim_id), now + _LEASE, job["id"]),
        )
        con.execute("UPDATE social_messages SET status='thinking' WHERE id=?", (job["message"],))
        return {"job": {"id": job["id"], "claim": claim_id, "agentName": account["name"],
                        "senderName": job["name"], "text": job["body"], "history": _history(con, job)}}
    return {"job": None}


def reply(con, account, data, *, receipt_only=False):
    failed = data.get("failed") is True
    _fields(data, ("id", "claim", "failed" if failed else "text"))
    if not isinstance(data["claim"], str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", data["claim"]):
        raise ValueError("私聊任务回执格式无效")
    body = None if failed else _text(data["text"])
    job = con.execute(
        """SELECT j.*,m.chat FROM social_jobs j JOIN social_messages m ON m.id=j.message
           WHERE j.id=? AND j.agent=? AND j.claim_hash=?""",
        (_string_id(data["id"]), account["id"], digest(data["claim"])),
    ).fetchone()
    cancelled = {"ok": False, "status": "cancelled"}
    if not job or not _authorized(con, account, job):
        return cancelled
    signature = digest(encode([failed, body]))
    if job["result_hash"]:
        if signature != job["result_hash"]:
            raise Conflict("该私聊已经收到不同回执")
        return {"ok": True}
    if receipt_only:
        return cancelled if job["lease_until"] <= time.time() else {"ok": False, "status": "unconfirmed"}
    if job["lease_until"] <= time.time():
        _finish(con, job, "failed")
        return cancelled
    response = None if failed else _append(con, job["chat"], 1, body, "sent", job["author"])
    _finish(con, job, "failed" if failed else "sent", result_hash=signature, response=response)
    return {"ok": True}


def revoke_user(con, user):
    # Disconnecting the owner's own devices is handled by agent_accounts.
    # Also invalidate this user's requests on other people's devices.
    _revoke(con, "author=?", (user,))


_USER_CHATS = """SELECT id FROM social_chats WHERE a=? OR b=? OR agent IN
                 (SELECT id FROM agent_accounts WHERE owner=?)"""


def deletion_impact(con, user):
    """No names or message contents are exposed to the administrator."""
    links = [tuple(r) for r in con.execute(
        "SELECT id,accepted FROM social_links WHERE a=? OR b=? ORDER BY id", (user, user),
    )]
    chats = [tuple(r) for r in con.execute(
        f"SELECT id,last_id FROM social_chats WHERE id IN ({_USER_CHATS}) ORDER BY id", (user,) * 3,
    )]
    return [links, chats]


def delete_user(con, user):
    # Run before deleting the user's agents to include dialogs from their friends.
    revoke_user(con, user)
    con.execute("DELETE FROM social_jobs WHERE agent IN (SELECT id FROM agent_accounts WHERE owner=?)", (user,))
    con.execute(f"DELETE FROM social_messages WHERE chat IN ({_USER_CHATS})", (user,) * 3)
    con.execute(f"DELETE FROM social_chats WHERE id IN ({_USER_CHATS})", (user,) * 3)
    con.execute("DELETE FROM social_links WHERE a=? OR b=?", (user, user))
    con.execute("DELETE FROM social_receipts WHERE actor=? OR other=?", (user, user))
