import contextlib
import io
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import admin
from server import make_server
from storage import Database, digest, new_password, platform_settings, uid
from tests.test_room import Player

PASSWORD = "local-test-password"


class AdminMigrationTests(unittest.TestCase):
    def test_concurrent_startup_preserves_legacy_accounts_and_sessions(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "legacy.sqlite3"
            salt, hashed = new_password(PASSWORD)
            with contextlib.closing(sqlite3.connect(path)) as con:
                con.executescript("""
                    CREATE TABLE users(id TEXT PRIMARY KEY,name TEXT UNIQUE COLLATE NOCASE,salt BLOB,password BLOB);
                    CREATE TABLE sessions(key TEXT PRIMARY KEY,user TEXT,expires INTEGER);
                """)
                con.execute(
                    "INSERT INTO users VALUES(?,?,?,?)",
                    ("legacy", "旧账户", salt, hashed),
                )
                con.execute(
                    "INSERT INTO sessions VALUES(?,?,?)",
                    (digest("old-test-session"), "legacy", int(time.time() + 120)),
                )
                con.commit()

            ready = threading.Barrier(6)

            def migrate():
                ready.wait(timeout=5)
                return Database(path)

            with ThreadPoolExecutor(max_workers=6) as pool:
                databases = list(pool.map(lambda _: migrate(), range(6)))
            db = databases[0]
            with db.transaction() as con:
                self.assertEqual(
                    con.execute("SELECT COUNT(*) FROM sessions").fetchone()[0], 1
                )
                self.assertEqual(
                    con.execute("PRAGMA integrity_check").fetchone()[0], "ok"
                )
                self.assertTrue(platform_settings(con)["registrationsOpen"])
            _, user = db.authenticate("旧账户", PASSWORD, False)
            self.assertEqual(
                user,
                {
                    "id": "legacy",
                    "name": "旧账户",
                    "siteRole": "member",
                    "isAdmin": False,
                },
            )


class LiveAdminTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db_path = Path(temp.name) / "server.sqlite3"
        self.service = make_server("127.0.0.1", 0, self.db_path)
        thread = threading.Thread(target=self.service.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.service.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.service.shutdown)
        self.origin = f"http://127.0.0.1:{self.service.server_port}"
        self.root, self.owner, self.visitor = (Player(self.origin) for _ in range(3))
        self.run_cli("create", "管理", PASSWORD)
        self.root_user = self.auth(self.root, "管理", "login")
        self.owner_user = self.auth(self.owner, "主持")

    def run_cli(self, command, name, password=None):
        credentials = new_password(password) if password else None
        with (
            patch.object(admin, "_interactive_password", return_value=credentials),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            admin.main(["--db", str(self.db_path), command, name])

    def auth(self, client, name, endpoint="register", password=PASSWORD):
        return client.api("/api/" + endpoint, {"name": name, "password": password})[
            "user"
        ]

    def expect_http(self, status, call, *args, **kwargs):
        with self.assertRaises(HTTPError) as exc:
            call(*args, **kwargs)
        self.assertEqual(exc.exception.code, status)

    def create_room(self, name="旧港"):
        return self.owner.api("/api/rooms", {"name": name})["id"]

    def connect_agent(self, credential):
        identity = self.visitor.api("/api/bridge/identify", {"credential": credential})
        return self.visitor.api(
            "/api/bridge/connect", {"credential": credential, "manifest": identity}
        )["lease"]

    def test_local_management_in_container_without_passwd_entry(self):
        with patch("admin.getpass.getuser", side_effect=OSError("No username set in the environment")):
            self.run_cli("grant", "主持")
        self.assertTrue(self.auth(self.owner, "主持", "login")["isAdmin"])

    def test_disabled_account_cannot_acquire_new_bridge_authority(self):
        other = self.auth(self.visitor, "协作玩家")
        room = self.create_room()
        invite = self.owner.api("/api/rooms/" + room)["invite"]
        self.visitor.api("/api/join", {"invite": invite})
        delegated = self.owner.action(room, "seat.add", {"name": "记录员"})["seat"]
        self.owner.action(
            room, "seat.update", {"seat": delegated, "admin": other["id"]}
        )
        locked = "/api/admin/users/" + self.owner_user["id"]
        self.root.api(locked, {"disabled": True})
        self.expect_http(
            403, self.visitor.action, room, "seat.key", {"seat": delegated}
        )
        active = self.visitor.action(room, "seat.add", {"name": "本席伙伴"})["seat"]
        self.expect_http(
            403,
            self.visitor.action,
            room,
            "seat.update",
            {"seat": active, "admin": self.owner_user["id"]},
        )
        self.root.api(locked, {"disabled": False})
        self.assertIn(
            "credential", self.visitor.action(room, "seat.key", {"seat": delegated})
        )

    def test_privilege_boundaries_and_metadata_projection(self):
        room = self.create_room("旧港%号")
        self.owner.action(room, "module.save", {"name": "保密资料", "text": "禁止公开"})
        self.owner.action(room, "chat.send", {"channel": "ooc", "text": "团内谈话"})
        view_path = "/api/rooms/" + room
        invite = self.owner.api(view_path)["invite"]
        self.assertFalse(self.owner.api("/api/me")["user"]["isAdmin"])
        self.assertTrue(self.root.api("/api/me")["user"]["isAdmin"])
        for path in ("/api/admin/dashboard", "/api/admin/accounts", "/admin"):
            with self.subTest(path=path):
                self.expect_http(401, self.visitor.api, path)
                self.expect_http(403, self.owner.api, path)
        self.expect_http(
            403,
            self.owner.api,
            "/api/admin/users/" + self.owner_user["id"],
            {
                "siteRole": "admin",
            },
        )
        self.expect_http(403, self.root.api, view_path)
        result = self.root.api("/api/admin/rooms?q=%25&status=active")
        self.assertEqual(result["total"], 1)
        self.assertEqual(result["items"][0]["ownerName"], "主持")
        self.assertEqual(result["items"][0]["name"], "旧港%号")
        serialized = json.dumps(result, ensure_ascii=False)
        for private in (invite, "保密资料", "禁止公开", "团内谈话"):
            self.assertNotIn(private, serialized)
        self.assertEqual(self.root.api("/api/admin/rooms?page=2")["items"], [])
        counts = self.root.api("/api/admin/dashboard")["counts"]
        self.assertEqual(
            (counts["users"], counts["admins"], counts["rooms"]), (2, 1, 1)
        )

    def test_registrations_and_single_use_account_invitation(self):
        settings = {"siteName": "夜间跑团", "registrationsOpen": False}
        self.assertEqual(self.root.api("/api/admin/settings", settings), settings)
        self.assertEqual(self.visitor.api("/api/me")["settings"], settings)
        self.expect_http(403, self.auth, self.visitor, "申请者")
        invite_request = {"name": "受邀人", "requestId": uid()}
        invitation = self.root.api("/api/admin/users", invite_request)
        token = invitation["resetToken"]
        self.assertFalse(invitation["user"]["disabled"])
        self.assertTrue(invitation["user"]["resetRequired"])
        self.assertEqual(invitation["user"]["siteRole"], "member")
        self.expect_http(400, self.root.api, "/api/admin/users", invite_request)
        self.expect_http(
            400,
            self.root.api,
            "/api/admin/users",
            {
                "name": "受邀人",
                "requestId": uid(),
            },
        )
        self.expect_http(403, self.auth, self.visitor, "受邀人", "login")
        self.assertEqual(
            self.visitor.api(
                "/api/password-reset",
                {
                    "token": token,
                    "password": PASSWORD,
                },
            ),
            {},
        )
        self.expect_http(
            403,
            self.visitor.api,
            "/api/password-reset",
            {
                "token": token,
                "password": PASSWORD,
            },
        )
        self.assertFalse(self.auth(self.visitor, "受邀人", "login")["isAdmin"])
        audit = self.root.api("/api/admin/audit")["items"]
        self.assertIn("user.password_changed", {row["action"] for row in audit})
        self.assertNotIn(token, json.dumps(audit))

    def test_disable_revokes_sessions_and_both_seat_principals_keys(self):
        participant = self.auth(self.visitor, "接入管理员")
        room = self.create_room()
        path = "/api/rooms/" + room
        self.visitor.api("/api/join", {"invite": self.owner.api(path)["invite"]})
        ai = self.owner.action(room, "seat.add", {"name": "场内 AI"})
        self.owner.action(
            room, "seat.update", {"seat": ai["seat"], "admin": participant["id"]}
        )
        credential = self.visitor.action(room, "seat.key", {"seat": ai["seat"]})[
            "credential"
        ]
        lease = self.connect_agent(credential)
        self.visitor.api("/api/bridge/state", token=lease)
        user_path = "/api/admin/users/" + participant["id"]
        self.assertTrue(self.root.api(user_path, {"disabled": True})["disabled"])
        self.expect_http(401, self.visitor.api, path)
        self.expect_http(403, self.auth, self.visitor, "接入管理员", "login")
        self.expect_http(401, self.visitor.api, "/api/bridge/state", token=lease)
        self.expect_http(
            401, self.visitor.api, "/api/bridge/identify", {"credential": credential}
        )
        self.root.api(user_path, {"disabled": True})
        self.root.api(user_path, {"disabled": False})
        self.expect_http(401, self.visitor.api, path)
        self.expect_http(
            401, self.visitor.api, "/api/bridge/identify", {"credential": credential}
        )
        self.auth(self.visitor, "接入管理员", "login")
        fresh = self.visitor.action(room, "seat.key", {"seat": ai["seat"]})[
            "credential"
        ]
        self.visitor.api("/api/bridge/state", token=self.connect_agent(fresh))
        actions = [e["action"] for e in self.root.api("/api/admin/audit")["items"]]
        self.assertEqual(actions.count("user.disable"), 1)
        self.assertEqual(actions.count("user.enable"), 1)

    def test_password_reset_replaces_pending_token_and_locks_old_access(self):
        room = self.create_room()
        ai = self.owner.action(room, "seat.add", {"name": "已连接 AI"})
        old_lease = self.connect_agent(ai["credential"])
        user_path = "/api/admin/users/" + self.owner_user["id"]
        first_request = {"requestId": uid()}
        first = self.root.api(user_path + "/password", first_request)
        self.expect_http(400, self.root.api, user_path + "/password", first_request)
        self.expect_http(
            400,
            self.root.api,
            "/api/admin/users",
            {
                "name": "复用操作 ID",
                **first_request,
            },
        )
        second = self.root.api(user_path + "/password", {"requestId": uid()})
        self.assertNotEqual(first["resetToken"], second["resetToken"])
        self.expect_http(401, self.owner.api, "/api/rooms/" + room)
        self.expect_http(403, self.auth, self.owner, "主持", "login")
        self.expect_http(401, self.visitor.api, "/api/bridge/state", token=old_lease)
        self.expect_http(
            401,
            self.visitor.api,
            "/api/bridge/identify",
            {"credential": ai["credential"]},
        )
        self.expect_http(
            403,
            self.visitor.api,
            "/api/password-reset",
            {
                "token": first["resetToken"],
                "password": "changed-test-password",
            },
        )
        self.visitor.api(
            "/api/password-reset",
            {
                "token": second["resetToken"],
                "password": "changed-test-password",
            },
        )
        self.expect_http(403, self.auth, self.owner, "主持", "login")
        self.auth(self.owner, "主持", "login", "changed-test-password")
        self.owner.api("/api/rooms/" + room)
        self.expect_http(
            401,
            self.visitor.api,
            "/api/bridge/identify",
            {"credential": ai["credential"]},
        )
        audit_log = self.root.api("/api/admin/audit")["items"]
        self.assertEqual(
            sum(row["action"] == "user.password_reset" for row in audit_log), 2
        )
        audit = json.dumps(audit_log)
        self.assertNotIn(first["resetToken"], audit)
        self.assertNotIn(second["resetToken"], audit)

    def test_concurrent_token_issuance_and_redemption_each_succeed_once(self):
        user_path = "/api/admin/users/" + self.owner_user["id"] + "/password"
        payload = {"requestId": uid()}

        def request(client, path, data):
            try:
                return 200, client.api(path, data)
            except HTTPError as exc:
                return exc.code, None

        with ThreadPoolExecutor(max_workers=2) as pool:
            issuance = [
                pool.submit(request, self.root, user_path, payload) for _ in range(2)
            ]
            created, duplicate = sorted(f.result() for f in issuance)
            self.assertEqual((created[0], duplicate[0]), (200, 400))
            token = created[1]["resetToken"]
            with self.service.app.db.transaction() as con:
                stored = con.execute(
                    "SELECT token_hash FROM password_resets WHERE user_id=?",
                    (self.owner_user["id"],),
                ).fetchone()
                self.assertEqual(stored["token_hash"], digest(token))
            attempts = [
                pool.submit(
                    request,
                    Player(self.origin),
                    "/api/password-reset",
                    {"token": token, "password": "new-concurrent-password"},
                )
                for _ in range(2)
            ]
            self.assertEqual(sorted(f.result()[0] for f in attempts), [200, 403])

    def test_protected_last_admin_and_local_recovery(self):
        own_path = "/api/admin/users/" + self.root_user["id"]
        self.expect_http(403, self.root.api, own_path, {"disabled": True})
        self.expect_http(403, self.root.api, own_path, {"siteRole": "member"})
        self.expect_http(
            403, self.root.api, own_path + "/password", {"requestId": uid()}
        )
        self.run_cli("grant", "主持")
        self.expect_http(401, self.owner.api, "/api/admin/dashboard")
        self.assertTrue(self.auth(self.owner, "主持", "login")["isAdmin"])
        self.owner.api(own_path, {"siteRole": "member"})
        self.expect_http(401, self.root.api, "/api/admin/dashboard")
        self.assertFalse(self.auth(self.root, "管理", "login")["isAdmin"])
        self.run_cli("reset", "主持", "replacement-local-password")
        self.expect_http(401, self.owner.api, "/api/admin/dashboard")
        self.expect_http(403, self.auth, self.owner, "主持", "login")
        new_user = self.auth(self.owner, "主持", "login", "replacement-local-password")
        self.assertTrue(new_user["isAdmin"])

    def test_archive_is_read_only_and_reversible_without_site_membership(self):
        room = self.create_room()
        room_path = "/api/rooms/" + room
        site_path = "/api/admin/rooms/" + room
        ai = self.owner.action(room, "seat.add", {"name": "已连接 AI"})
        lease = self.connect_agent(ai["credential"])
        start = self.owner.api(room_path)
        self.assertTrue(self.root.api(site_path, {"archived": True})["siteArchived"])
        archived = self.owner.api(room_path + "?after=" + str(start["revision"]))
        self.assertGreater(archived["revision"], start["revision"])
        self.assertTrue(archived["archived"])
        self.expect_http(
            403, self.owner.action, room, "room.archive", {"archived": False}
        )
        self.expect_http(
            403,
            self.visitor.api,
            "/api/bridge/identify",
            {"credential": ai["credential"]},
        )
        self.expect_http(401, self.visitor.api, "/api/bridge/state", token=lease)
        self.expect_http(403, self.root.api, room_path)
        self.assertFalse(self.root.api(site_path, {"archived": False})["siteArchived"])
        self.assertFalse(self.owner.api(room_path)["archived"])
        self.assertGreater(self.owner.api(room_path)["revision"], archived["revision"])
        self.visitor.api(
            "/api/bridge/state", token=self.connect_agent(ai["credential"])
        )
