"""Transactional account and room records."""

import base64
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from pathlib import Path


def uid():
    return secrets.token_hex(12)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


DEFAULT_DB = Path(__file__).resolve().parent / "data" / "byoh.sqlite3"
DEFAULT_SITE_NAME = "幕间"
ACTIVE_ACCOUNT = "disabled=0 AND reset_required=0"
BUSY_TIMEOUT = 12


def account_name(name):
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 48:
        raise ValueError("账户名长度无效")
    return name.strip()


def password_hash(password, salt):
    return hashlib.scrypt(
        password.encode(), salt=salt, n=2**15, r=8, p=1, maxmem=67108864
    )


def new_password(password):
    if not isinstance(password, str) or not 8 <= len(password) <= 256:
        raise ValueError("口令长度应为 8 至 256 个字符")
    salt = os.urandom(16)
    return salt, password_hash(password, salt)


def public_user(row):
    role = row["site_role"]
    return {
        "id": row["id"],
        "name": row["name"],
        "siteRole": role,
        "isAdmin": role == "admin",
    }


def active_user(con, user_id):
    return (
        con.execute(
            "SELECT 1 FROM users WHERE id=? AND " + ACTIVE_ACCOUNT, (user_id,)
        ).fetchone()
        is not None
    )


def platform_settings(con):
    row = con.execute(
        "SELECT site_name,registrations_open FROM platform_settings WHERE id=1"
    ).fetchone()
    return {
        "siteName": row["site_name"],
        "registrationsOpen": bool(row["registrations_open"]),
    }


def audit(con, actor, action, target_type, target_id, details=None):
    con.execute(
        """INSERT INTO admin_audit
           (at,actor_id,actor,action,target_type,target_id,details)
           VALUES(?,?,?,?,?,?,?)""",
        (
            int(time.time() * 1000),
            actor.get("id"),
            actor["name"],
            action,
            target_type,
            target_id,
            encode(details or {}),
        ),
    )


class Database:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._enable_wal()
        with self.transaction(True) as con:
            schema = """
            CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE, salt BLOB, password BLOB);
            CREATE TABLE IF NOT EXISTS sessions(key TEXT PRIMARY KEY,user TEXT,expires INTEGER);
            CREATE TABLE IF NOT EXISTS rooms(id TEXT PRIMARY KEY,invite TEXT UNIQUE,revision INTEGER,updated INTEGER,body TEXT);
            CREATE TABLE IF NOT EXISTS members(room TEXT,user TEXT,seat TEXT,PRIMARY KEY(room,user));
            CREATE INDEX IF NOT EXISTS members_user ON members(user);
            CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,room TEXT,body TEXT);
            CREATE INDEX IF NOT EXISTS events_room ON events(room,id);
            CREATE INDEX IF NOT EXISTS events_revision ON events(room,json_extract(body,'$.revision'));
            CREATE TABLE IF NOT EXISTS corrections(event INTEGER,version INTEGER,body TEXT,PRIMARY KEY(event,version));
            CREATE TABLE IF NOT EXISTS keys(key TEXT PRIMARY KEY, room TEXT, seat TEXT, type TEXT, expires INTEGER);
            CREATE INDEX IF NOT EXISTS keys_seat ON keys(room,seat,type);
            CREATE TABLE IF NOT EXISTS agent_accounts(
                id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL, persona TEXT NOT NULL,
                active_room TEXT, generation INTEGER NOT NULL DEFAULT 0, token_hash TEXT UNIQUE
            );
            CREATE INDEX IF NOT EXISTS agent_accounts_owner ON agent_accounts(owner);
            CREATE INDEX IF NOT EXISTS agent_accounts_room ON agent_accounts(active_room);
            CREATE TABLE IF NOT EXISTS agent_seats(
                agent TEXT NOT NULL, room TEXT NOT NULL, seat TEXT NOT NULL,
                PRIMARY KEY(agent,room), UNIQUE(room,seat)
            );
            CREATE TABLE IF NOT EXISTS agent_creations(
                owner TEXT NOT NULL, request_id TEXT NOT NULL, signature TEXT NOT NULL, agent TEXT NOT NULL,
                PRIMARY KEY(owner,request_id)
            );
            CREATE TABLE IF NOT EXISTS agent_pairs(
                agent TEXT NOT NULL, request_id TEXT NOT NULL, code_hash TEXT UNIQUE, expires INTEGER NOT NULL,
                PRIMARY KEY(agent,request_id)
            );
            CREATE TABLE IF NOT EXISTS audio_assets(room TEXT,key TEXT,mime TEXT,body BLOB, PRIMARY KEY(room,key));
            CREATE TABLE IF NOT EXISTS map_assets(room TEXT,key TEXT,body BLOB, PRIMARY KEY(room,key));
            CREATE TABLE IF NOT EXISTS receipts(room TEXT,seat TEXT,client_id TEXT,signature TEXT,result TEXT,
                PRIMARY KEY(room,seat,client_id));
            CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user);
            CREATE TABLE IF NOT EXISTS platform_settings(
                id INTEGER PRIMARY KEY CHECK(id=1),
                site_name TEXT NOT NULL,
                registrations_open INTEGER NOT NULL CHECK(registrations_open IN (0,1))
            );
            CREATE TABLE IF NOT EXISTS site_archives(room TEXT PRIMARY KEY);
            CREATE TABLE IF NOT EXISTS admin_audit(
                id INTEGER PRIMARY KEY AUTOINCREMENT, at INTEGER NOT NULL,
                actor_id TEXT, actor TEXT NOT NULL, action TEXT NOT NULL,
                target_type TEXT NOT NULL, target_id TEXT NOT NULL, details TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS password_resets(
                user_id TEXT PRIMARY KEY, token_hash TEXT NOT NULL UNIQUE,
                expires INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS admin_issuances(
                actor_id TEXT NOT NULL, request_id TEXT NOT NULL, signature TEXT NOT NULL,
                PRIMARY KEY(actor_id,request_id)
            );
            """
            for statement in schema.strip().rstrip(";").split(";"):
                con.execute(statement)
            columns = {c["name"] for c in con.execute("PRAGMA table_info(users)")}
            definitions = {
                "site_role": "TEXT NOT NULL DEFAULT 'member' CHECK(site_role IN ('member','admin'))",
                "disabled": "INTEGER NOT NULL DEFAULT 0 CHECK(disabled IN (0,1))",
                "reset_required": "INTEGER NOT NULL DEFAULT 0 CHECK(reset_required IN (0,1))",
            }
            for name, definition in definitions.items():
                if name not in columns:
                    con.execute(f"ALTER TABLE users ADD COLUMN {name} {definition}")
            con.execute(
                "INSERT OR IGNORE INTO platform_settings VALUES(1,?,1)",
                (DEFAULT_SITE_NAME,),
            )

    def _enable_wal(self):
        deadline = time.monotonic() + BUSY_TIMEOUT
        with closing(
            sqlite3.connect(self.path, timeout=BUSY_TIMEOUT, isolation_level=None)
        ) as con:
            while True:
                try:
                    con.execute("PRAGMA journal_mode=WAL").fetchone()
                    return
                except sqlite3.OperationalError as exc:
                    # SQLite may bypass its busy handler during a journal-mode switch.
                    if (
                        exc.sqlite_errorcode
                        not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                        or time.monotonic() >= deadline
                    ):
                        raise
                    time.sleep(0.05)

    @contextmanager
    def transaction(self, write=False):
        con = sqlite3.connect(self.path, timeout=BUSY_TIMEOUT, isolation_level=None)
        con.row_factory = sqlite3.Row
        try:
            con.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield con
            con.commit()
        except BaseException:
            con.rollback()
            raise
        finally:
            con.close()

    @staticmethod
    def session(con, user):
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        con.execute("DELETE FROM sessions WHERE expires<=?", (now,))
        con.execute(
            "INSERT INTO sessions VALUES(?,?,?)",
            (digest(token), user, now + 30 * 86400),
        )
        return token

    def authenticate(self, name, password, register):
        name = account_name(name)
        if not isinstance(password, str) or not 1 <= len(password) <= 256:
            raise ValueError("账户名或口令长度无效")
        if register:
            salt, phash = new_password(password)
            user = uid()
            with self.transaction(True) as con:
                if not platform_settings(con)["registrationsOpen"]:
                    raise PermissionError("当前已关闭自助注册")
                try:
                    row = con.execute(
                        """INSERT INTO users(id,name,salt,password) VALUES(?,?,?,?)
                           RETURNING id,name,site_role""",
                        (user, name, salt, phash),
                    ).fetchone()
                except sqlite3.IntegrityError as exc:
                    raise ValueError("该账户名已被使用") from exc
                return self.session(con, user), public_user(row)
        with self.transaction() as con:
            row = con.execute(
                "SELECT id,salt,password FROM users WHERE name=?", (name,)
            ).fetchone()
        phash = password_hash(password, row["salt"] if row else bytes(16))
        if not row or not secrets.compare_digest(row["password"], phash):
            raise PermissionError("账户名或口令不正确")
        with self.transaction(True) as con:
            # Reset or disable may have committed while scrypt was running.
            current = con.execute(
                "SELECT id,name,site_role FROM users WHERE id=? AND salt=? AND password=? AND "
                + ACTIVE_ACCOUNT,
                (row["id"], row["salt"], phash),
            ).fetchone()
            if current is None:
                raise PermissionError("账户名或口令不正确")
            return self.session(con, current["id"]), public_user(current)

    def consume_password_reset(self, token, password):
        invalid = "重置码无效或已过期"
        if (
            not isinstance(token, str)
            or re.fullmatch("[a-zA-Z0-9_-]{43}", token) is None
        ):
            raise PermissionError(invalid)
        key = digest(token)
        query = """
            SELECT u.id,u.name FROM password_resets p
            JOIN users u ON u.id=p.user_id
            WHERE p.token_hash=? AND p.expires>? AND u.disabled=0
              AND u.reset_required=1 AND u.site_role='member'
        """
        with self.transaction() as con:
            if con.execute(query, (key, int(time.time()))).fetchone() is None:
                raise PermissionError(invalid)
        salt, phash = new_password(password)
        with self.transaction(True) as con:
            row = con.execute(query, (key, int(time.time()))).fetchone()
            if row is None:
                raise PermissionError(invalid)
            con.execute(
                "UPDATE users SET salt=?,password=?,reset_required=0 WHERE id=?",
                (salt, phash, row["id"]),
            )
            con.execute("DELETE FROM password_resets WHERE user_id=?", (row["id"],))
            audit(con, dict(row), "user.password_changed", "user", row["id"])


def load_room(con, rid):
    row = con.execute("SELECT * FROM rooms WHERE id=?", (rid,)).fetchone()
    if row is None:
        raise LookupError("房间不存在")
    state = json.loads(row["body"])
    state["revision"] = row["revision"]
    return state


def save(con, room):
    for scene in room.get("scenes", {}).get("items", []):
        image = scene.get("image")
        if not image or image.startswith("map:"):
            continue
        pixels = base64.b64decode(image, validate=True)
        key = hashlib.sha256(pixels).hexdigest()
        con.execute(
            "INSERT OR IGNORE INTO map_assets VALUES(?,?,?)", (room["id"], key, pixels)
        )
        scene["image"] = "map:" + key
    room["revision"] += 1
    con.execute(
        "UPDATE rooms SET revision=?, updated=?, body=? WHERE id=?",
        (room["revision"], int(time.time()), encode(room), room["id"]),
    )


def load_map_image(con, room, scene_id):
    """Hydrate a single image solely for the authorized raster projection."""
    scene = next(
        (
            entry
            for entry in room.get("scenes", {}).get("items", [])
            if entry["id"] == scene_id
        ),
        None,
    )
    if (
        scene
        and isinstance(scene.get("image"), str)
        and scene["image"].startswith("map:")
    ):
        blob = con.execute(
            "SELECT body FROM map_assets WHERE room=? AND key=?",
            (room["id"], scene["image"][4:]),
        ).fetchone()
        if not blob:
            raise LookupError("底图资源不存在")
        scene["image"] = base64.b64encode(blob[0]).decode("ascii")
