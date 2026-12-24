"""Text-only site announcements and the built-in, read-only project feed.

The public HTTPS origin is the authority. A deployment can publish to the
project feed only if the origin itself reports that installation's identity.
No session, account, room, site identifier or reading receipt is sent upstream.
"""
import http.client
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.request

from storage import audit, digest, encode, uid

PROJECT_FEED = "https://loreport.luotianyi.fun/api/notices/project"
REFRESH_SECONDS = 60
STALE_SECONDS = 24 * 3600
MAX_ACTIVE = 50
MAX_BYTES = 1024 * 1024
_LOG = logging.getLogger(__name__)


class _FixedOrigin(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _download(*, probe=False):
    url = PROJECT_FEED + ("?probe=1" if probe else "")
    opener = urllib.request.build_opener(_FixedOrigin())
    request = urllib.request.Request(url, headers={
        "User-Agent": "Loreport-Notices/1.0", "Accept": "application/json",
        "Cache-Control": "no-cache",
    })
    with opener.open(request, timeout=4) as response:
        if (response.status != 200 or response.geturl() != url
                or response.headers.get_content_type() != "application/json"):
            raise ValueError("unexpected notice source")
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("project notices too large")
    return json.loads(body.decode("utf-8"))


def _text(value, limit, label):
    if (not isinstance(value, str) or not 1 <= len(value.strip()) <= limit
            or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]", value)):
        raise ValueError(f"{label}长度应为 1 至 {limit} 个字符，并且只能包含文本")
    return value.strip()


def _identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{24}", value):
        raise ValueError("公告编号无效")
    return value


def _validated(feed):
    if not isinstance(feed, dict) or type(feed.get("version")) is not int or feed["version"] != 1:
        raise ValueError("unsupported notice format")
    identity = _identifier(feed.get("issuer"))
    items = feed.get("items")
    if not isinstance(items, list) or len(items) > MAX_ACTIVE:
        raise ValueError("invalid notice count")
    seen, result = set(), []
    for notice in items:
        if not isinstance(notice, dict) or notice.get("scope") != "project":
            raise ValueError("invalid notice scope")
        key = _identifier(notice.get("id"))
        created, expires = notice.get("createdAt"), notice.get("expiresAt")
        if (key in seen or type(created) is not int or type(expires) is not int
                or not 0 < created < 253402300800 or not 0 <= expires < 253402300800
                or (expires and expires <= created)):
            raise ValueError("invalid project notice")
        seen.add(key)
        result.append({"id": key, "scope": "project", "createdAt": created, "expiresAt": expires,
                       "title": _text(notice.get("title"), 80, "标题"),
                       "body": _text(notice.get("body"), 4000, "正文")})
    return {"issuer": identity, "items": result}


class ProjectSource:
    """One refresh at a time, on demand. Never hold SQLite open over the network."""

    def __init__(self):
        # Fresh per server, never persisted or taken from the request Host.
        # A copy of the official database must remain a subscriber.
        self.instance = uid()
        self._origin = None
        self._probe = lambda: _download(probe=True)
        self._probe_lock = threading.Lock()
        self._probe_next = 0
        self._verified_until = 0
        self._download = _download
        self._lock = threading.Lock()
        self._next = 0

    def ready(self):
        # On a cold origin a subscriber may be the very first visitor. Verify
        # via a non-recursive, content-free endpoint before serving any rows.
        if self._origin is not None:
            return True
        if time.monotonic() < self._probe_next or not self._probe_lock.acquire(blocking=False):
            return False
        try:
            if self._origin is None:
                self._probe_next = time.monotonic() + 15
                try:
                    identity = _validated(self._probe())["issuer"]
                except (OSError, ValueError, http.client.HTTPException, RecursionError):
                    return False
                if self._origin is None:
                    self._origin = identity == self.instance
            return True
        finally:
            self._probe_lock.release()

    @property
    def publisher(self):
        # Database copies, account roles and deployer bindings cannot establish this.
        return self._origin is True and time.monotonic() < self._verified_until

    def refresh(self, db, *, project_action=None):
        # Busy and denied are different outcomes, including during cold start.
        if not self._lock.acquire(blocking=False):
            return None
        try:
            # Active publishers recheck before each write. A subscriber cannot
            # force a refresh on every rejected request.
            if time.monotonic() < self._next and not (project_action and self.publisher):
                return False
            self._next = time.monotonic() + REFRESH_SECONDS
            try:
                snapshot = _validated(self._download())
                payload = encode(snapshot)
            except (OSError, ValueError, http.client.HTTPException, RecursionError):
                _LOG.info("Project notices unavailable. Using any recent cached notices.")
                # The verified origin may need to recall an entry even if
                # the full feed cannot be read. Still require live identity.
                if project_action == "revoke" and self.publisher:
                    try:
                        self._origin = _validated(self._probe())["issuer"] == self.instance
                    except (OSError, ValueError, http.client.HTTPException, RecursionError):
                        pass
                    else:
                        if self._origin:
                            return True
                if project_action:
                    self._verified_until = 0
                return False
            with db.transaction(True) as con:
                con.execute("UPDATE notice_source SET received=?, payload=? WHERE id=1",
                            (int(time.time()), payload))
            self._origin = snapshot["issuer"] == self.instance
            self._verified_until = time.monotonic() + 2 * REFRESH_SECONDS if self._origin else 0
            return self.publisher
        finally:
            self._lock.release()


def _active(con, scope, now):
    return [dict(row) for row in con.execute(
        """SELECT id,scope,title,body,created AS createdAt,expires AS expiresAt
           FROM notices WHERE scope=? AND revoked=0 AND (expires=0 OR expires>?)
           ORDER BY created DESC,rowid DESC LIMIT ?""", (scope, now, MAX_ACTIVE),
    )]


def feed(con, source):
    # An unverified database copy never serves its old issuer's rows.
    return {"version": 1, "issuer": source.instance,
            "items": _active(con, "project", int(time.time())) if source._origin else []}


def _source(con, now, source):
    if source._origin:
        return _active(con, "project", now)
    row = con.execute("SELECT * FROM notice_source WHERE id=1").fetchone()
    if not row["payload"] or row["received"] < now - STALE_SECONDS:
        return []
    cached = json.loads(row["payload"])
    return [item for item in cached["items"] if not item["expiresAt"] or item["expiresAt"] > now]


def inbox(con, user, source):
    now = int(time.time())
    project = _source(con, now, source)
    items = _active(con, "site", now) + project
    read = set()
    if user:
        read = {tuple(row) for row in con.execute(
            "SELECT scope,notice FROM notice_reads WHERE user=?", (user["id"],))}
    for item in items:
        item["read"] = (item["scope"], item["id"]) in read
    return {"items": sorted(items, key=lambda n: n["createdAt"], reverse=True)}


def mark_read(con, user, data, source):
    if data.keys() != {"scope", "id"} or data["scope"] not in ("site", "project"):
        raise ValueError("需要指定公告来源和编号")
    nid = _identifier(data["id"])
    if not any(item["scope"] == data["scope"] and item["id"] == nid for item in inbox(con, user, source)["items"]):
        raise LookupError("公告已过期或撤回")
    con.execute("INSERT OR IGNORE INTO notice_reads(user,scope,notice) VALUES(?,?,?)",
                (user["id"], data["scope"], nid))
    return {"ok": True}


def manage(con, actor, post, data, source):
    """Called only after the same site-admin authorization as the dashboard."""
    now = int(time.time())
    publisher = source.publisher
    if not post:
        rows = con.execute(
            """SELECT id,scope,title,body,created AS createdAt,expires AS expiresAt,revoked AS revokedAt
               FROM notices WHERE scope='site' OR ?
               ORDER BY (revoked=0 AND (expires=0 OR expires>?)) DESC,created DESC,rowid DESC LIMIT 200""",
            (publisher, now),
        )
        return {"canPublishProject": publisher, "items": [dict(row) for row in rows]}
    op, scope, request_id = data.get("op"), data.get("scope"), data.get("requestId")
    if scope not in ("site", "project") or op not in ("publish", "revoke"):
        raise ValueError("公告范围或操作无效")
    if scope == "project" and not publisher:
        raise PermissionError("只有幕间官方站点管理员可以管理项目公告")
    if not isinstance(request_id, str) or not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,120}", request_id):
        raise ValueError("请求编号无效")
    signature = digest(encode(sorted(data.items())))
    prior = con.execute(
        "SELECT notice,signature FROM notice_requests WHERE actor=? AND request_id=?", (actor["id"], request_id),
    ).fetchone()
    if prior:
        if signature != prior["signature"]:
            raise ValueError("请求编号已用于不同的公告操作")
        return {"ok": True, "id": prior["notice"]}
    if op == "publish":
        if data.keys() != {"op", "scope", "title", "body", "expiresAt", "requestId"}:
            raise ValueError("发布公告参数无效")
        title = _text(data["title"], 80, "标题")
        body = _text(data["body"], 4000, "正文")
        expires = data["expiresAt"]
        if type(expires) is not int or (expires != 0 and not now < expires < 253402300800):
            raise ValueError("请选择未来的过期时间")
        if len(_active(con, scope, now)) >= MAX_ACTIVE:
            raise ValueError("该范围已有 50 条有效公告，请先撤回旧公告")
        nid = uid()
        con.execute(
            "INSERT INTO notices(id,scope,title,body,created,expires) VALUES(?,?,?,?,?,?)",
            (nid, scope, title, body, now, expires),
        )
    else:
        if data.keys() != {"op", "scope", "id", "requestId"}:
            raise ValueError("撤回公告参数无效")
        nid = _identifier(data["id"])
        if not con.execute(
            "UPDATE notices SET revoked=? WHERE id=? AND scope=? AND revoked=0", (now, nid, scope)
        ).rowcount:
            raise LookupError("公告不存在或已撤回")
    con.execute(
        "INSERT INTO notice_requests(actor,request_id,signature,notice) VALUES(?,?,?,?)",
        (actor["id"], request_id, signature, nid),
    )
    audit(con, actor, "notice." + op, "notice", nid, {"scope": scope})
    return {"ok": True, "id": nid}
