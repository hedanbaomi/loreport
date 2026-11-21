"""Site administration. The CLI requires access to the server database."""

import argparse
import getpass
import json
import re
import secrets
import sqlite3
import sys
import time

import agent_accounts
from storage import (
    ACTIVE_ACCOUNT,
    DEFAULT_DB,
    Database,
    account_name,
    audit,
    digest,
    encode,
    load_room,
    new_password,
    platform_settings,
    save,
    uid,
)

PAGE_SIZE = 25
RESET_SECONDS = 30 * 60
ROOM_ARCHIVED = (
    "(sa.room IS NOT NULL OR COALESCE(json_extract(r.body,'$.archived'),0)=1)"
)


def require_admin(user):
    if not user or user["siteRole"] != "admin":
        raise PermissionError("需要站点管理员权限")


def room_is_archived(con, room_id):
    return (
        con.execute("SELECT 1 FROM site_archives WHERE room=?", (room_id,)).fetchone()
        is not None
    )


def require_room_open(con, room_id):
    if room_is_archived(con, room_id):
        raise PermissionError("站点已封存该房间")


def _user(con, user_id):
    row = con.execute(
        "SELECT id,name,site_role,disabled,reset_required FROM users WHERE id=?",
        (user_id,),
    ).fetchone()
    if row is None:
        raise LookupError("账户不存在")
    return row


def _user_item(row):
    return {
        "id": row["id"],
        "name": row["name"],
        "siteRole": row["site_role"],
        "disabled": bool(row["disabled"]),
        "resetRequired": bool(row["reset_required"]),
        "localPasswordOnly": row["site_role"] == "admin",
    }


def _revoke_access(con, user_id):
    con.execute("DELETE FROM sessions WHERE user=?", (user_id,))
    rooms = {
        row["room"]
        for row in con.execute("SELECT room FROM members WHERE user=?", (user_id,))
    }
    rows = con.execute(
        """
        DELETE FROM keys
        WHERE EXISTS (
            SELECT 1 FROM rooms r, json_each(r.body,'$.seats') s
            WHERE r.id=keys.room AND s.key=keys.seat
              AND (json_extract(s.value,'$.owner')=? OR json_extract(s.value,'$.admin')=?)
        )
        RETURNING room
        """,
        (user_id, user_id),
    )
    rooms.update(row["room"] for row in rows)
    rooms.update(agent_accounts.revoke_user(con, user_id))
    return rooms


def _update_user(con, actor, row, data):
    _fields(data, {"siteRole", "disabled"})
    old_role, old_disabled = row["site_role"], bool(row["disabled"])
    role = data.get("siteRole", old_role)
    disabled = data.get("disabled", old_disabled)
    if role not in ("member", "admin") or type(disabled) is not bool:
        raise ValueError("账户角色或停用状态无效")
    if old_role == role and old_disabled == disabled:
        return _user_item(row), ()

    if (
        old_role == "admin"
        and not old_disabled
        and not row["reset_required"]
        and (disabled or role != "admin")
    ):
        peer = con.execute(
            "SELECT 1 FROM users WHERE id!=? AND site_role='admin' AND "
            + ACTIVE_ACCOUNT
            + " LIMIT 1",
            (row["id"],),
        ).fetchone()
        if peer is None:
            raise PermissionError("必须保留至少一名可用的站点管理员")
    if old_role != "admin" and role == "admin" and (disabled or row["reset_required"]):
        raise ValueError("晋升前须启用账户并完成口令重置")

    user_id = row["id"]
    con.execute(
        "UPDATE users SET site_role=?,disabled=? WHERE id=?", (role, disabled, user_id)
    )
    rooms = set()
    if old_role != role:
        con.execute("DELETE FROM sessions WHERE user=?", (user_id,))
        if not (disabled and not old_disabled):
            rooms.update(agent_accounts.revoke_user(con, user_id))
        audit(con, actor, "user.role", "user", user_id, {"from": old_role, "to": role})
    if old_disabled != disabled:
        if disabled:
            con.execute("DELETE FROM password_resets WHERE user_id=?", (user_id,))
            rooms.update(_revoke_access(con, user_id))
        audit(
            con, actor, "user.disable" if disabled else "user.enable", "user", user_id
        )
    return _user_item(_user(con, user_id)), rooms


def _issue_reset(con, user_id):
    token = secrets.token_urlsafe(32)
    expires = int(time.time()) + RESET_SECONDS
    con.execute(
        """
        INSERT INTO password_resets(user_id,token_hash,expires) VALUES(?,?,?)
        ON CONFLICT(user_id) DO UPDATE SET token_hash=excluded.token_hash,expires=excluded.expires
        """,
        (user_id, digest(token), expires),
    )
    con.execute("UPDATE users SET reset_required=1 WHERE id=?", (user_id,))
    return {"resetToken": token, "expiresAt": expires * 1000}


def _reset_password(con, actor, row):
    if row["site_role"] == "admin":
        raise PermissionError("站点管理员的口令须在服务器本机重置")
    if row["disabled"]:
        raise PermissionError("请先启用该账户")
    user_id = row["id"]
    response = _issue_reset(con, user_id)
    rooms = _revoke_access(con, user_id)
    audit(con, actor, "user.password_reset", "user", user_id)
    return response, rooms


def _claim_issuance(con, actor, request_id, operation, subject):
    if (
        not isinstance(request_id, str)
        or re.fullmatch("[a-zA-Z0-9_-]{16,80}", request_id) is None
    ):
        raise ValueError("操作 ID 无效")
    signature = digest(encode((operation, subject)))
    created = con.execute(
        "INSERT OR IGNORE INTO admin_issuances VALUES(?,?,?)",
        (actor["id"], request_id, signature),
    ).rowcount
    if created:
        return
    stored = con.execute(
        "SELECT signature FROM admin_issuances WHERE actor_id=? AND request_id=?",
        (actor["id"], request_id),
    ).fetchone()
    if stored["signature"] != signature:
        raise ValueError("同一操作 ID 的参数已改变")
    raise ValueError("重置码已签发且仅显示一次。如未收到，请重新发放。")


def _invite_member(con, actor, data):
    _fields(data, {"name", "requestId"}, required=True)
    name = account_name(data.get("name"))
    _claim_issuance(con, actor, data.get("requestId"), "create", name)
    user_id = uid()
    try:
        con.execute(
            "INSERT INTO users(id,name,salt,password,reset_required) VALUES(?,?,?,?,1)",
            (user_id, name, secrets.token_bytes(16), secrets.token_bytes(64)),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError("该账户名已被使用") from exc
    response = _issue_reset(con, user_id)
    response["user"] = _user_item(_user(con, user_id))
    audit(con, actor, "user.create", "user", user_id, {"siteRole": "member"})
    return response


def _fields(data, allowed, required=False):
    if set(data) - allowed or (required and not data):
        raise ValueError("操作参数无效")


def _update_settings(con, actor, data):
    _fields(data, {"siteName", "registrationsOpen"}, required=True)
    old = platform_settings(con)
    name = data.get("siteName", old["siteName"])
    opened = data.get("registrationsOpen", old["registrationsOpen"])
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 60:
        raise ValueError("站点名称须为 1 至 60 个字符")
    if type(opened) is not bool:
        raise ValueError("注册状态无效")
    current = {"siteName": name.strip(), "registrationsOpen": opened}
    if current != old:
        con.execute(
            "UPDATE platform_settings SET site_name=?,registrations_open=? WHERE id=1",
            (current["siteName"], opened),
        )
        audit(
            con,
            actor,
            "settings.update",
            "settings",
            "site",
            {
                key: {"from": old[key], "to": value}
                for key, value in current.items()
                if value != old[key]
            },
        )
    return current


def _query_param(params, key, default):
    values = params.get(key)
    if not values:
        return default
    if len(values) != 1:
        raise ValueError("筛选参数重复")
    return values[0]


def _page(params):
    page = int(_query_param(params, "page", "1"))
    if not 1 <= page <= 1_000_000:
        raise ValueError("页码无效")
    return page


def _paged(con, page, fields, source, params, order, transform):
    total = con.execute("SELECT COUNT(*) " + source, params).fetchone()[0]
    rows = con.execute(
        "SELECT " + fields + " " + source + " ORDER BY " + order + " LIMIT ? OFFSET ?",
        (*params, PAGE_SIZE, (page - 1) * PAGE_SIZE),
    )
    return {
        "items": [transform(row) for row in rows],
        "total": total,
        "page": page,
        "pageSize": PAGE_SIZE,
    }


def _like(params):
    query = _query_param(params, "q", "").strip()
    if len(query) > 120:
        raise ValueError("搜索字词过长")
    return (
        "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    )


def _users(con, params):
    status = _query_param(params, "status", "all")
    role = _query_param(params, "role", "all")
    statuses = {
        "all": "1",
        "active": ACTIVE_ACCOUNT,
        "disabled": "disabled=1",
        "reset": "disabled=0 AND reset_required=1",
    }
    if status not in statuses or role not in ("all", "member", "admin"):
        raise ValueError("账户筛选条件无效")
    query = _like(params)
    return _paged(
        con,
        _page(params),
        "id,name,site_role,disabled,reset_required",
        "FROM users WHERE (" + statuses[status] + ") AND (?='all' OR site_role=?) "
        "AND (name LIKE ? ESCAPE '\\' OR id LIKE ? ESCAPE '\\')",
        (role, role, query, query),
        "name COLLATE NOCASE,id",
        _user_item,
    )


_ROOM_SOURCE = """
    FROM rooms r
    LEFT JOIN site_archives sa ON sa.room=r.id
    LEFT JOIN users u ON u.id=json_extract(r.body,'$.owner')
"""
_ROOM_FIELDS = (
    """
    r.id, json_extract(r.body,'$.name') AS name,
    COALESCE(json_extract(r.body,'$.kind'),'campaign') AS type,
    COALESCE(u.name,'') AS ownerName,
    (SELECT COUNT(*) FROM json_each(r.body,'$.seats')) AS seats,
    sa.room IS NOT NULL AS siteArchived,
    """
    + ROOM_ARCHIVED
    + """ AS archived,
    r.updated*1000 AS updated
"""
)


def _room_item(row):
    item = dict(row)
    item["siteArchived"] = bool(item["siteArchived"])
    item["archived"] = bool(item["archived"])
    return item


def _rooms(con, params):
    status = _query_param(params, "status", "all")
    status_filters = {
        "all": "1",
        "active": "NOT " + ROOM_ARCHIVED,
        "archived": ROOM_ARCHIVED,
    }
    if status not in status_filters:
        raise ValueError("房间筛选条件无效")
    query = _like(params)
    return _paged(
        con,
        _page(params),
        _ROOM_FIELDS,
        _ROOM_SOURCE
        + " WHERE "
        + status_filters[status]
        + """ AND (
            json_extract(r.body,'$.name') LIKE ? ESCAPE '\\'
            OR r.id LIKE ? ESCAPE '\\' OR u.name LIKE ? ESCAPE '\\'
        )""",
        (query, query, query),
        "r.updated DESC,r.id",
        _room_item,
    )


def _archive_room(con, actor, room_id, data):
    _fields(data, {"archived"}, required=True)
    archived = data.get("archived")
    if type(archived) is not bool:
        raise ValueError("封存状态无效")
    query = "SELECT " + _ROOM_FIELDS + _ROOM_SOURCE + " WHERE r.id=?"
    row = con.execute(query, (room_id,)).fetchone()
    if row is None:
        raise LookupError("房间不存在")
    if bool(row["siteArchived"]) == archived:
        return _room_item(row), ()
    state = load_room(con, room_id)
    changed = {room_id}
    if archived:
        con.execute("INSERT INTO site_archives(room) VALUES(?)", (room_id,))
        con.execute(
            "DELETE FROM keys WHERE room=? AND type IN ('lease','agent_lease')",
            (room_id,),
        )
        changed.update(agent_accounts.room_changed(con, state, archived=True))
    else:
        con.execute("DELETE FROM site_archives WHERE room=?", (room_id,))
    con.execute("DELETE FROM keys WHERE room=? AND type='pair'", (room_id,))
    save(con, state)
    audit(con, actor, "room.archive" if archived else "room.restore", "room", room_id)
    return _room_item(con.execute(query, (room_id,)).fetchone()), changed


def _audit(con, params):
    def item(row):
        return dict(row, details=json.loads(row["details"]))

    return _paged(
        con,
        _page(params),
        "id,at,actor,actor_id AS actorId,action,target_type AS targetType,target_id AS targetId,details",
        "FROM admin_audit",
        (),
        "id DESC",
        item,
    )


def _dashboard(con):
    members = con.execute(
        """
        SELECT COUNT(*) AS users,
               COUNT(CASE WHEN disabled=0 AND reset_required=0 THEN 1 END) AS activeUsers,
               COUNT(CASE WHEN disabled=1 THEN 1 END) AS disabledUsers,
               COUNT(CASE WHEN site_role='admin' THEN 1 END) AS admins
        FROM users
        """
    ).fetchone()
    rooms = con.execute(
        "SELECT COUNT(*) AS rooms,COUNT(CASE WHEN "
        + ROOM_ARCHIVED
        + " THEN 1 END) AS archivedRooms FROM rooms r LEFT JOIN site_archives sa ON sa.room=r.id"
    ).fetchone()
    now = int(time.time())
    sessions = con.execute(
        "SELECT COUNT(*) FROM sessions s JOIN users u ON u.id=s.user WHERE s.expires>? AND "
        + ACTIVE_ACCOUNT,
        (now,),
    ).fetchone()[0]
    leases = con.execute(
        "SELECT COUNT(*) FROM keys WHERE type IN ('lease','agent_lease') AND expires>?",
        (now,),
    ).fetchone()[0]
    return {
        "status": "ok",
        "counts": dict(
            members, **dict(rooms), activeSessions=sessions, activeLeases=leases
        ),
        "settings": platform_settings(con),
    }


def handle(con, user, path, post, params, data):
    """Dispatch authenticated requests inside the caller's DB transaction."""
    require_admin(user)
    if path == "/api/admin/settings":
        return (
            _update_settings(con, user, data) if post else platform_settings(con)
        ), ()
    if post and path == "/api/admin/users":
        return _invite_member(con, user, data), ()
    if not post:
        if path == "/api/admin/dashboard":
            return _dashboard(con), ()
        readers = {
            "/api/admin/users": _users,
            "/api/admin/rooms": _rooms,
            "/api/admin/audit": _audit,
        }
        if path in readers:
            return readers[path](con, params), ()
    else:
        room = re.fullmatch(r"/api/admin/rooms/([0-9a-f]{24})", path)
        if room:
            return _archive_room(con, user, room[1], data)
        account = re.fullmatch(
            r"/api/admin/users/([0-9a-f]{24})(?:/(password|sessions))?", path
        )
        if account:
            row = _user(con, account[1])
            if account[2] is None:
                return _update_user(con, user, row, data)
            if account[2] == "password":
                _fields(data, {"requestId"}, required=True)
                _claim_issuance(con, user, data.get("requestId"), "reset", row["id"])
                return _reset_password(con, user, row)
            _fields(data, set())
            revoked = con.execute(
                "DELETE FROM sessions WHERE user=?", (row["id"],)
            ).rowcount
            if revoked:
                audit(
                    con, user, "user.sessions", "user", row["id"], {"revoked": revoked}
                )
            return {"revoked": revoked}, ()
    raise LookupError()


def _local_create(con, actor, name, credentials):
    if con.execute("SELECT 1 FROM users WHERE site_role='admin' LIMIT 1").fetchone():
        raise PermissionError("已存在站点管理员，请使用 grant 或 reset")
    user_id = uid()
    try:
        con.execute(
            "INSERT INTO users(id,name,salt,password,site_role) VALUES(?,?,?,?,'admin')",
            (user_id, name, *credentials),
        )
    except sqlite3.IntegrityError as exc:
        raise ValueError("该账户名已被使用，可用 grant 升级现有账户") from exc
    audit(con, actor, "user.create", "user", user_id, {"siteRole": "admin"})


def _interactive_password():
    if not sys.stdin.isatty():
        raise ValueError("请在本机交互式终端输入口令")
    first = getpass.getpass("新口令：")
    second = getpass.getpass("重复口令：")
    if not secrets.compare_digest(first.encode(), second.encode()):
        raise ValueError("两次输入的口令不同")
    return new_password(first)


def main(argv=None):
    parser = argparse.ArgumentParser(description="管理 BYOH 站点账户")
    parser.add_argument(
        "--db", default=str(DEFAULT_DB), help="服务端 SQLite 数据库路径"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("create", help="在没有管理员时创建首个站点管理员").add_argument(
        "name"
    )
    commands.add_parser("grant", help="晋升现有可用账户为站点管理员").add_argument(
        "name"
    )
    commands.add_parser("reset", help="通过本机终端重置现有账户口令").add_argument(
        "name"
    )
    args = parser.parse_args(argv)
    try:
        name = account_name(args.name)
        actor = {"name": "本机操作员 · " + getpass.getuser()}
        credentials = None if args.command == "grant" else _interactive_password()
        db = Database(args.db)
        with db.transaction(True) as con:
            if args.command == "create":
                _local_create(con, actor, name, credentials)
            else:
                user = con.execute(
                    "SELECT id FROM users WHERE name=?", (name,)
                ).fetchone()
                if user is None:
                    raise LookupError("账户不存在")
                row = _user(con, user["id"])
                if args.command == "grant":
                    if row["disabled"] or row["reset_required"]:
                        raise ValueError("晋升前须启用账户并完成口令重置")
                    _update_user(con, actor, row, {"siteRole": "admin"})
                else:
                    con.execute(
                        "UPDATE users SET salt=?,password=?,reset_required=0 WHERE id=?",
                        (*credentials, row["id"]),
                    )
                    con.execute(
                        "DELETE FROM password_resets WHERE user_id=?", (row["id"],)
                    )
                    _revoke_access(con, row["id"])
                    audit(con, actor, "user.password_changed", "user", row["id"])
    except (ValueError, PermissionError, LookupError, sqlite3.Error, OSError) as exc:
        parser.exit(1, f"{exc}\n")
    print("已完成。")


if __name__ == "__main__":
    main()
