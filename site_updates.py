"""Read-only GitHub main or packaged release watcher. The server operator, never a web request,
chooses the one active administrator who may see the result in this install.
The watcher owns no database connection, performs no installs and sends no local
revision, deployment identity, user information or GitHub credentials upstream.
"""

import http.client
import json
import logging
import os
import re
import sqlite3
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from functools import partial
from pathlib import Path

import release_info

ORIGIN = "https://api.github.com/repos/hedanbaomi/loreport/commits?sha=main&per_page=50"
HISTORY = 50
INTERVAL = 6 * 3600
RETRY = 15 * 60
COOLDOWN = 10 * 60
MAX_BYTES = 2 * 1024 * 1024
_SHA = re.compile("[0-9a-f]{40}")
_LOG = logging.getLogger(__name__)


def _file(db, suffix):
    db = Path(db).resolve()
    return db.with_name(db.name + "." + suffix)


def _save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            stream.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def bind(db, name):
    """Host-only operation. Never create a database or promote an account."""
    db = Path(db)
    if not db.is_file():
        raise ValueError("数据库不存在，请用 --db 指定服务端的数据库文件")
    path = _file(db, "deployer")
    if name is None:
        path.unlink(missing_ok=True)
        return
    con = sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)
    try:
        row = con.execute(
            """SELECT id,(SELECT coalesce(max(id),0) FROM admin_audit)
               FROM users WHERE name=? AND site_role='admin'
               AND disabled=0 AND reset_required=0""", (name,)
        ).fetchone()
        if not row or not re.fullmatch("[0-9a-f]{24}", row[0]):
            raise ValueError("请指定已启用、口令可用的站点管理员账号")
        _save(path, f"{row[0]}:{row[1]}".encode("ascii"))
    finally:
        con.close()


def installed_revision(pinned="", root=Path(__file__).resolve().parent):
    """Capture the installed revision once. A fetch alone is not an upgrade."""
    if pinned:
        if not _SHA.fullmatch(pinned.lower()):
            raise ValueError("BYOH_REVISION 需要完整的 40 位 Git 提交号")
        return pinned.lower()
    if (root / ".git").exists():
        try:
            result = subprocess.run(
                ["git", "--no-optional-locks", "rev-parse", "--verify", "HEAD"],
                cwd=root, capture_output=True, timeout=3, check=False,
                env={k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")},
            )
            value = result.stdout.decode("ascii").strip()
            if result.returncode == 0 and _SHA.fullmatch(value):
                return value
        except (OSError, UnicodeError, subprocess.TimeoutExpired):
            pass
    return ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _history(rows):
    if not isinstance(rows, list) or not 1 <= len(rows) <= HISTORY:
        raise ValueError("invalid history length")
    if any(not isinstance(s, str) or not _SHA.fullmatch(s) for s in rows):
        raise ValueError("invalid revision")
    if len(set(rows)) != len(rows):
        raise ValueError("duplicate revision")
    return rows


def _rate_limit(exc, now):
    if not isinstance(exc, urllib.error.HTTPError) or exc.code not in (403, 429):
        return 0
    headers = exc.headers or {}
    after = headers.get("Retry-After") or ""
    reset = headers.get("X-RateLimit-Reset") or ""
    if re.fullmatch(r"[0-9]{1,10}", after):
        return now + min(86400, int(after))
    if headers.get("X-RateLimit-Remaining") == "0" and re.fullmatch(r"[0-9]{1,11}", reset):
        return min(now + 86400, int(reset))
    return 0


def fetch(etag):
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "Loreport-Updates/1.0"}
    if etag:
        headers["If-None-Match"] = etag
    req = urllib.request.Request(ORIGIN, headers=headers)
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        response = opener.open(req, timeout=6)
    except urllib.error.HTTPError as exc:
        with exc:
            if exc.code == 304 and etag and exc.geturl() == ORIGIN:
                return None, etag
            raise
    with response:
        if (response.status != 200 or response.geturl() != ORIGIN
                or response.headers.get_content_type() != "application/json"):
            raise ValueError("unexpected update response")
        body = response.read(MAX_BYTES + 1)
        if len(body) > MAX_BYTES:
            raise ValueError("oversized update response")
        tag = response.headers.get("ETag", "")
        if not re.fullmatch('(?:W/)?"[a-zA-Z0-9._:-]{1,128}"', tag):
            tag = ""
    data = json.loads(body.decode("utf8"))
    if not isinstance(data, list) or not all(isinstance(c, dict) for c in data):
        raise ValueError("invalid commit list")
    return _history([c.get("sha") for c in data]), tag


class Monitor:
    """One background worker per serving process. Readers never wait for GitHub."""

    @classmethod
    def for_install(cls, db, pinned=""):
        package = release_info.read_install()
        if package is None:
            return cls(db, installed_revision(pinned))
        return cls(db, package["tag"], asset=package["asset"])

    def __init__(self, db, revision, *, asset="", download=None, clock=time.time):
        self.local = revision
        self.asset = asset
        if asset:
            # Validate both pieces of install metadata before composing a cache path.
            release_info.asset_url(revision, asset)
            self._download = download or partial(release_info.fetch_latest, asset)
        else:
            self._download = download or fetch
        self._clock = clock
        self._cache = _file(db, f"{asset}.updates.json" if asset else "updates.json")
        self._binding = _file(db, "deployer")
        self._condition = threading.Condition()
        self._stopped = False
        self._worker = None
        self._queued = False
        self._reading = False
        self._etag = ""
        self._history = []
        self._checked = 0
        self._ack = ""
        self._error = False
        self._failures = 0
        self._retry = 0
        self._next = 0
        self._restore()

    def allows(self, con, actor):
        if not actor or not actor.get("isAdmin") or actor.get("siteRole") != "admin":
            return False
        try:
            if not self._binding.is_file() or self._binding.is_symlink():
                return False
            with self._binding.open("rb") as f:
                saved = re.fullmatch(rb"([a-f0-9]{24}):([0-9]{1,19})", f.read(48))
        except OSError:
            return False
        if not saved or saved[1] != actor["id"].encode("ascii"):
            return False
        # Changing a role, disabling or resetting an account ends its binding.
        # Web promotion alone must never resurrect the previous operator.
        marker = int(saved[2])
        if marker > con.execute("SELECT coalesce(max(id),0) FROM admin_audit").fetchone()[0]:
            return False
        return con.execute(
            """SELECT 1 FROM admin_audit WHERE id>? AND target_type='user' AND target_id=?
               AND action IN ('user.role','user.disable','user.password_changed','user.password_reset')
               LIMIT 1""", (marker, actor["id"]),
        ).fetchone() is None

    def _validate_history(self, rows):
        if not self.asset:
            return _history(rows)
        if not isinstance(rows, list) or len(rows) != 1:
            raise ValueError("invalid release history")
        release_info.version_key(rows[0])
        return rows

    def _restore(self):
        try:
            with self._cache.open("rb") as f:
                data = json.loads(f.read(8193))
            checked = data["checked"]
            history = self._validate_history(data["history"])
            if not (type(checked) is int and 0 < checked <= self._clock()):
                return
            self._history = history
            self._checked = checked
            installed = data.get("installed")
            seen = data.get("seen")
            if not self.local:
                # Losing a build marker is not an upstream change. Preserve
                # pending updates, but don't alert for a tip we ran or acknowledged.
                if history[0] in (installed, seen):
                    self._ack = history[0]
            elif installed == self.local and seen == history[0]:
                self._ack = history[0]
        except (OSError, KeyError, TypeError, ValueError, RecursionError):
            pass

    def _persist(self):
        data = dict(installed=self.local, checked=self._checked,
                    history=self._history, seen=self._ack)
        _save(self._cache, json.dumps(data).encode("ascii"))

    def _status(self):
        if not self._history:
            return "unknown"
        if not self.local:
            return "tracking" if self._history[0] == self._ack else "changed"
        if self.local == self._history[0]:
            return "current"
        if self.asset:
            if release_info.version_key(self.local) > release_info.version_key(self._history[0]):
                return "ahead"
            return "available"
        if self.local in self._history:
            return "available"
        return "different"

    def view(self):
        with self._condition:
            head = self._history[0] if self._history else ""
            status = self._status()
            result = {
                "state": status, "installed": self.local, "head": head,
                "checkedAt": self._checked, "nextCheckAt": int(self._next),
                "canCheckAt": int(self._retry), "coolingDown": self._clock() < self._retry,
                "error": self._error,
                "checking": self._queued or self._reading,
                "notify": status in ("available", "different", "changed") and head != self._ack,
            }
            if self.asset:
                result.update(
                    channel="release", asset=self.asset,
                    releaseUrl=release_info.page_url(head) if head else "",
                    downloadUrl=release_info.asset_url(head, self.asset) if status == "available" else "",
                )
            return result

    def handle(self, post, data):
        with self._condition:
            if not post:
                return self.view()
            if data == {"op": "check"}:
                if not self._reading and not self._queued and self._clock() >= self._retry:
                    self._queued = True
                    self._condition.notify()
            elif (data.keys() == {"op", "head"} and data["op"] == "acknowledge"
                  and self._history and data["head"] == self._history[0]):
                old = self._ack
                self._ack = self._history[0]
                try:
                    self._persist()
                except OSError as exc:
                    self._ack = old
                    raise ValueError("无法保存已读状态，请检查数据目录") from exc
            else:
                raise ValueError("操作无效或远端版本已变化，请刷新后重试")
            return self.view()

    def _poll(self):
        with self._condition:
            self._reading = True
            self._queued = False
            self._retry = int(self._clock()) + COOLDOWN
        try:
            history, tag = self._download(self._etag)
            if history is None:
                if not self._etag or not self._history:
                    raise ValueError("no prior response")
            else:
                if self.asset:
                    history = [history["tag"]]
                self._validate_history(history)
        except (OSError, http.client.HTTPException, ValueError, RecursionError) as exc:
            with self._condition:
                self._error = True
                now = int(self._clock())
                limit = _rate_limit(exc, now)
                self._retry = max(self._retry, limit)
                self._next = max(limit, now + min(INTERVAL, RETRY * 2 ** min(5, self._failures)))
                self._failures += 1
                self._reading = False
            _LOG.warning("幕间暂时无法检查 GitHub 更新，将自动重试。")
            return
        with self._condition:
            previous = self._history[0] if self._history else ""
            if history is not None:
                self._history = history
            head = self._history[0]
            if not self.local and not previous:
                self._ack = head
            if self._ack != head:
                self._ack = ""
            self._etag = tag
            self._error = False
            self._failures = 0
            self._checked = int(self._clock())
            self._next = self._checked + INTERVAL
            self._reading = False
            try:
                self._persist()
            except OSError:
                _LOG.warning("幕间版本检查仅保留在内存中，请检查数据目录。")
            if self.view()["notify"]:
                if self.asset:
                    _LOG.warning("幕间有新版本 %s · %s", head, release_info.page_url(head))
                    return
                message = {"available": "有新版本", "changed": "远端有新提交",
                           "different": "版本不同，请核对部署来源"}[self._status()]
                _LOG.warning("幕间%s · 官方 main %s · https://github.com/hedanbaomi/loreport/commits/main/",
                             message, head[:12])

    def _run(self):
        while True:
            with self._condition:
                if self._stopped:
                    return
                delay = self._next - self._clock()
                if not self._queued and delay > 0:
                    self._condition.wait(timeout=min(delay, INTERVAL))
                    continue
            self._poll()

    def __enter__(self):
        self._worker = threading.Thread(name="Loreport update check",
                                        target=self._run, daemon=True)
        self._worker.start()
        return self

    def __exit__(self, *args):
        with self._condition:
            self._stopped = True
            self._condition.notify()
        self._worker.join(timeout=1)
