"""Lobby AI identities, reusable seats, and scoped bridge credentials."""

import base64
import hmac
import re
import secrets
import time

import room as rooms
import scheduler
from storage import active_user, digest, encode, load_room, save, uid


class InvalidCredential(Exception):
    pass


class TargetChanged(Exception):
    pass


class UnavailableRoom(PermissionError):
    pass


def _fields(data, expected):
    if data.keys() != expected:
        raise ValueError("参数不完整或包含不支持的字段")


def _room_id(value):
    if not isinstance(value, str) or not re.fullmatch("[a-f0-9]{24}", value):
        raise ValueError("房间 ID 无效")
    return value


def owned(con, agent_id, owner):
    account = con.execute(
        "SELECT * FROM agent_accounts WHERE id=? AND owner=?", (agent_id, owner)
    ).fetchone()
    if account is None:
        raise LookupError("AI 不存在")
    return account


def _member(con, state, owner):
    membership = con.execute(
        "SELECT seat FROM members WHERE room=? AND user=?", (state["id"], owner)
    ).fetchone()
    return state["seats"].get(membership["seat"]) if membership else None


def _bound_seat(con, state, account):
    binding = con.execute(
        "SELECT seat FROM agent_seats WHERE agent=? AND room=?",
        (account["id"], state["id"]),
    ).fetchone()
    return state["seats"].get(binding["seat"]) if binding else None


def _site_archived(con, rid):
    return con.execute("SELECT 1 FROM site_archives WHERE room=?", (rid,)).fetchone()


def _can_enter(con, state, owner):
    if state.get("archived") or _site_archived(con, state["id"]):
        return False
    actor = _member(con, state, owner)
    return bool(actor and rooms.human(actor) and actor["role"] != "observer")


def _valid_assignment(con, account, state, seat):
    return (
        state["id"] == account["active_room"]
        and seat.get("agentId") == account["id"]
        and seat.get("kind") == "ai"
        and seat["owner"] == seat["admin"] == account["owner"]
        and seat["persona"] == account["persona"]
        and _can_enter(con, state, account["owner"])
    )


def _assignment(con, account):
    if account["active_room"]:
        state = load_room(con, account["active_room"])
        seat = _bound_seat(con, state, account)
        if seat and _valid_assignment(con, account, state, seat):
            return state, seat
    return None, None


def public_agent(con, account):
    state, seat = _assignment(con, account)
    online = False
    if seat and seat["status"] not in ("standby", "offline"):
        online = rooms.recently_seen(state["id"], seat["id"]) and bool(
            con.execute(
                "SELECT 1 FROM keys WHERE room=? AND seat=? AND type='agent_lease' AND expires>?",
                (state["id"], seat["id"], time.time()),
            ).fetchone()
        )
    return {
        "id": account["id"],
        "name": account["name"],
        "persona": account["persona"],
        "activeRoom": state["id"] if state else None,
        "activeSeat": seat["id"] if seat else None,
        "role": seat["role"] if seat else None,
        "online": online,
        "paired": bool(account["token_hash"]),
        "pairingPending": bool(
            con.execute(
                "SELECT 1 FROM agent_pairs WHERE agent=? AND code_hash IS NOT NULL AND expires>?",
                (account["id"], time.time()),
            ).fetchone()
        ),
    }


def list_owned(con, owner):
    accounts = con.execute(
        "SELECT * FROM agent_accounts WHERE owner=? ORDER BY name,id", (owner,)
    ).fetchall()
    return {
        "agents": [public_agent(con, account) for account in accounts],
        "legacy": [
            dict(row)
            for row in con.execute(
                """SELECT r.id AS room,s.key AS seat,json_extract(s.value,'$.name') AS name,
                          json_extract(r.body,'$.name') AS roomName
                   FROM members m JOIN rooms r ON r.id=m.room,
                        json_each(r.body,'$.seats') s
                   WHERE m.user=? AND json_extract(s.value,'$.kind')='ai'
                     AND json_extract(s.value,'$.owner')=m.user
                     AND json_extract(s.value,'$.admin')=m.user
                     AND NOT EXISTS (SELECT 1 FROM agent_seats a WHERE a.room=r.id AND a.seat=s.key)
                     AND NOT EXISTS (SELECT 1 FROM site_archives sa WHERE sa.room=r.id)
                   ORDER BY roomName,name,s.key""",
                (owner,),
            )
        ],
    }


def _drop_room_keys(con, state, seat):
    con.execute("DELETE FROM keys WHERE room=? AND seat=?", (state["id"], seat["id"]))


def _pause_seat(con, state, seat):
    _drop_room_keys(con, state, seat)
    scheduler.cancel(state, seat["id"])
    seat["status"] = "standby"
    seat["agentEpoch"] = seat.get("agentEpoch", 0) + 1


def _bind(con, account, state, seat):
    seat["agentId"] = account["id"]
    con.execute(
        "INSERT INTO agent_seats VALUES(?,?,?)",
        (account["id"], state["id"], seat["id"]),
    )


def _destination(con, account, user, rid, role):
    if _site_archived(con, rid):
        raise UnavailableRoom("站点已封存该房间")
    if rid == rooms.LOUNGE:
        row = con.execute("SELECT 1 FROM rooms WHERE id=?", (rid,)).fetchone()
        if row:
            state = load_room(con, rid)
            if state.get("archived"):
                raise UnavailableRoom("房间已结团")
            if _member(con, state, user["id"]) is None:
                rooms.join_lounge(con, user)
                state = load_room(con, rid)
        else:
            rooms.join_lounge(con, user)
            state = load_room(con, rid)
    else:
        state = load_room(con, rid)
    if not _can_enter(con, state, user["id"]):
        raise UnavailableRoom("请先以非旁观者身份加入未结团的房间")
    seat = _bound_seat(con, state, account)
    if not seat:
        seat = rooms.make_ai_seat(
            state,
            _member(con, state, user["id"]),
            account["name"],
            "pl" if rid == rooms.LOUNGE else role,
            account["persona"],
        )
        if rid == rooms.LOUNGE:
            seat["wake"] = "free"
        state["seats"][seat["id"]] = seat
        _bind(con, account, state, seat)
    return state, seat


def _assign(con, account, destination, origin=None):
    """Change active assignment, leaving an in-flight command's origin for its caller to save."""
    new_room, new_seat = destination if destination else (None, None)
    old_rid = account["active_room"]
    new_rid = new_room["id"] if new_room else None
    if old_rid == new_rid:
        return set()
    changed = set()
    if old_rid:
        old_room = origin if origin is not None else load_room(con, old_rid)
        old_seat = _bound_seat(con, old_room, account)
        if old_seat:
            _pause_seat(con, old_room, old_seat)
            if origin is None:
                save(con, old_room)
            changed.add(old_rid)
    if new_room:
        _pause_seat(con, new_room, new_seat)
        save(con, new_room)
        changed.add(new_rid)
    con.execute(
        "UPDATE agent_accounts SET active_room=?,generation=generation+1 WHERE id=?",
        (new_rid, account["id"]),
    )
    return changed


def _default_lounge(con, account, user, origin=None):
    destination = None
    if account["active_room"] != rooms.LOUNGE and user:
        try:
            destination = _destination(con, account, user, rooms.LOUNGE, "pl")
        except UnavailableRoom:
            pass
    return _assign(con, account, destination, origin)


def create(con, user, data):
    if "legacyRoom" in data or "legacySeat" in data:
        _fields(data, {"legacyRoom", "legacySeat", "requestId"})
        rid = _room_id(data["legacyRoom"])
        sid = rooms.string(data["legacySeat"], "席位 ID", 120)
        signature = digest(encode([rid, sid]))
    else:
        _fields(data, {"name", "requestId"})
        name = rooms.string(data["name"], "名称", 80)
        signature = digest(encode([name]))
        rid = None
    request = rooms.string(data["requestId"], "请求 ID", 200)
    prior = con.execute(
        "SELECT signature,agent FROM agent_creations WHERE owner=? AND request_id=?",
        (user["id"], request),
    ).fetchone()
    if prior:
        if prior["signature"] != signature:
            raise ValueError("同一请求 ID 的参数已改变")
        return public_agent(con, owned(con, prior["agent"], user["id"])), set()
    persona = uid()
    if rid:
        state = load_room(con, rid)
        seat = rooms.target(state, sid)
        rooms.allow(
            not _site_archived(con, rid)
            and _member(con, state, user["id"])
            and seat["kind"] == "ai"
            and seat["owner"] == seat["admin"] == user["id"]
            and not seat.get("agentId"),
            "只有同时持有和管理的旧 AI 席位可以认领",
        )
        name, persona = seat["name"], seat["persona"]
    aid = uid()
    con.execute(
        "INSERT INTO agent_accounts(id,owner,name,persona) VALUES(?,?,?,?)",
        (aid, user["id"], name, persona),
    )
    account = owned(con, aid, user["id"])
    changed = set()
    if rid:
        _bind(con, account, state, seat)
        _pause_seat(con, state, seat)
        save(con, state)
        changed.add(rid)
    changed.update(_default_lounge(con, account, user))
    con.execute(
        "INSERT INTO agent_creations VALUES(?,?,?,?)",
        (user["id"], request, signature, aid),
    )
    return public_agent(con, owned(con, aid, user["id"])), changed


def move(con, account, user, data):
    if not {"room"} <= data.keys() <= {"room", "role"}:
        raise ValueError("需要指定目标房间")
    role = data.get("role", "pl")
    if not isinstance(role, str) or role not in rooms.ROLES:
        raise ValueError("职能无效")
    rid = rooms.LOUNGE if data["room"] == "lounge" else _room_id(data["room"])
    destination = _destination(con, account, user, rid, role)
    changed = _assign(con, account, destination)
    return public_agent(con, owned(con, account["id"], user["id"])), changed


def room_changed(con, state, *, archived=False):
    """Detach active AI when the room closes or the owner's human seat becomes unusable."""
    changed = set()
    for account in con.execute(
        "SELECT * FROM agent_accounts WHERE active_room=?", (state["id"],)
    ).fetchall():
        if not archived and _can_enter(con, state, account["owner"]):
            continue
        user = con.execute(
            "SELECT id,name FROM users WHERE id=? AND disabled=0 AND reset_required=0",
            (account["owner"],),
        ).fetchone()
        changed.update(_default_lounge(con, account, user, origin=state))
    return changed


def issue_pair(con, account, data, session):
    _fields(data, {"requestId"})
    request = rooms.string(data["requestId"], "请求 ID", 200)
    # The caller can recover a lost response with the same login and request ID.
    # SQLite only stores a digest of the code, and the cookie itself stays in the browser.
    message = encode(["agent-pair", account["id"], request]).encode()
    signature = hmac.digest(session.encode(), message, "sha256")
    code = "a1_" + base64.urlsafe_b64encode(signature).decode().rstrip("=")
    key = digest(code)
    now = int(time.time())
    prior = con.execute(
        "SELECT code_hash,expires FROM agent_pairs WHERE agent=? AND request_id=?",
        (account["id"], request),
    ).fetchone()
    if prior:
        if prior["code_hash"] != key or prior["expires"] <= now:
            raise TargetChanged("本次配对码已失效，请生成新的配对码")
        return {"code": code, "expiresAt": prior["expires"] * 1000}
    expires = now + rooms.PAIRING_SECONDS
    con.execute("UPDATE agent_pairs SET code_hash=NULL WHERE agent=?", (account["id"],))
    con.execute(
        "INSERT INTO agent_pairs VALUES(?,?,?,?)",
        (account["id"], request, key, expires),
    )
    return {"code": code, "expiresAt": expires * 1000}


def _identity(account):
    return {
        "agentId": account["id"],
        "owner": account["owner"],
        "persona": account["persona"],
    }


def _revoke_lease(con, account):
    changed = set()
    if account["active_room"]:
        state = load_room(con, account["active_room"])
        seat = _bound_seat(con, state, account)
        if seat:
            _pause_seat(con, state, seat)
            save(con, state)
            changed.add(state["id"])
    con.execute(
        "UPDATE agent_accounts SET generation=generation+1 WHERE id=?", (account["id"],)
    )
    return changed


def _disconnect(con, account):
    con.execute(
        "UPDATE agent_pairs SET code_hash=NULL WHERE agent=? AND code_hash IS NOT NULL",
        (account["id"],),
    )
    if not account["token_hash"]:
        return set()
    con.execute(
        "UPDATE agent_accounts SET token_hash=NULL WHERE id=?", (account["id"],)
    )
    return _revoke_lease(con, account)


def disconnect(con, account, data):
    _fields(data, set())
    changed = _disconnect(con, account)
    return public_agent(con, owned(con, account["id"], account["owner"])), changed


def revoke_user(con, owner):
    changed = set()
    for account in con.execute(
        "SELECT * FROM agent_accounts WHERE owner=?", (owner,)
    ).fetchall():
        changed.update(_disconnect(con, account))
    return changed


def _pair_account(con, code):
    if not isinstance(code, str) or not re.fullmatch(r"a1_[A-Za-z0-9_-]{43}", code):
        raise InvalidCredential()
    key = digest(code)
    account = con.execute(
        """SELECT a.* FROM agent_accounts a JOIN agent_pairs p ON a.id=p.agent
           WHERE p.code_hash=? AND p.expires>?""",
        (key, time.time()),
    ).fetchone()
    if not account or not active_user(con, account["owner"]):
        raise InvalidCredential()
    return account, key


def _pair_snapshot(con, account):
    return dict(bridge_target(con, account), generation=account["generation"])


def pair_info(con, data):
    _fields(data, {"code"})
    account, _ = _pair_account(con, data["code"])
    return _pair_snapshot(con, account)


def redeem(con, data):
    if not {"code"} <= data.keys() <= {"code", "expected"}:
        raise ValueError("参数不完整或包含不支持的字段")
    account, key = _pair_account(con, data["code"])
    if "expected" in data:
        expected = data["expected"]
        snapshot = _pair_snapshot(con, account)
        if (
            expected != snapshot
            or type(expected["generation"]) is not int
            or (
                expected["target"] is not None
                and (
                    type(expected["target"]["generation"]) is not int
                    or type(expected["target"]["fresh"]) is not bool
                    or type(expected["target"]["accessRevision"]) is not int
                )
            )
        ):
            raise TargetChanged("AI 活动席位已变化，请重新检查配对信息")
    con.execute("UPDATE agent_pairs SET code_hash=NULL WHERE code_hash=?", (key,))
    token = "at1_" + secrets.token_urlsafe(32)
    con.execute(
        "UPDATE agent_accounts SET token_hash=? WHERE id=?",
        (digest(token), account["id"]),
    )
    changed = _revoke_lease(con, account)
    return dict(_identity(account), token=token), changed


def authenticate(con, token):
    if not re.fullmatch(r"at1_[A-Za-z0-9_-]{43}", token):
        raise InvalidCredential()
    account = con.execute(
        "SELECT * FROM agent_accounts WHERE token_hash=?", (digest(token),)
    ).fetchone()
    if not account or not active_user(con, account["owner"]):
        raise InvalidCredential()
    return account


def _target(account, state, seat):
    seat_generation = seat.get("generation")
    return {
        "room": state["id"],
        "seat": seat["id"],
        "owner": seat["owner"],
        "persona": seat["persona"],
        "admin": seat["admin"],
        "fresh": type(seat_generation) is int and seat_generation == 0,
        "generation": account["generation"],
        "accessRevision": state.get("accessRevision", 0),
    }


def bridge_target(con, account):
    state, seat = _assignment(con, account)
    return dict(
        _identity(account), target=_target(account, state, seat) if seat else None
    )


def enter(con, account, data):
    state, seat = _assignment(con, account)
    manifest = data.get("manifest")
    binding = _target(account, state, seat) if seat else None
    if (
        not binding
        or data.get("room") != binding["room"]
        or data.get("seat") != binding["seat"]
        or type(data.get("generation")) is not int
        or data["generation"] != binding["generation"]
        or not isinstance(manifest, dict)
        or any(
            manifest.get(k) != binding[k] for k in ("room", "seat", "owner", "persona")
        )
    ):
        raise TargetChanged("AI 活动席位已变化，请重新查询")
    seat["generation"] = seat.get("generation", 0) + 1
    seat["status"] = "online"
    lease = rooms.issue_key(con, state, seat, "agent_lease")
    rooms.seen(state, seat)
    save(con, state)
    return dict(binding, agentId=account["id"], lease=lease, state="ready"), {
        state["id"]
    }


def valid_lease(con, state, seat):
    aid = seat.get("agentId")
    account = con.execute("SELECT * FROM agent_accounts WHERE id=?", (aid,)).fetchone()
    return bool(
        account
        and account["token_hash"]
        and _valid_assignment(con, account, state, seat)
        and _bound_seat(con, state, account) is seat
    )
