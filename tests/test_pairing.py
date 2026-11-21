"""Exercise seat pairing through the HTTP API and an isolated SQLite database."""

import json
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import HTTPError

import admin
from server import make_server
from storage import digest, new_password, uid
from test_room import Player


PASSWORD = "pairing-fixture-password"


class LivePairingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        service = make_server("127.0.0.1", 0, Path(temp.name) / "pairing.sqlite3")
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(service.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(service.shutdown)
        self.db = service.app.db
        self.origin = f"http://127.0.0.1:{service.server_port}"
        self.owner, self.bridge = (Player(self.origin) for _ in range(2))
        self.owner_user = self.auth(self.owner, "Owner")
        self.room = self.owner.api("/api/rooms", {"name": "Pairing test"})["id"]
        self.room_path = f"/api/rooms/{self.room}"
        ai = self.owner.action(self.room, "seat.add", {"name": "Agent"})
        self.seat = {"seat": ai["seat"]}
        self.credential = ai["credential"]

    def auth(self, player, name, endpoint="register", password=PASSWORD):
        return player.api(f"/api/{endpoint}", {"name": name, "password": password})[
            "user"
        ]

    def join(self):
        player = Player(self.origin)
        user = self.auth(player, "Player")
        player.api("/api/join", {"invite": self.owner.api(self.room_path)["invite"]})
        return player, user

    def site_admin(self):
        administrator = Player(self.origin)
        with self.db.transaction(True) as con:
            admin._local_create(
                con, {"name": "Local operator"}, "Site admin", new_password(PASSWORD)
            )
        self.auth(administrator, "Site admin", "login")
        return administrator

    def expect_http(self, status, call, *args, **kwargs):
        with self.assertRaises(HTTPError) as error:
            call(*args, **kwargs)
        self.assertEqual(error.exception.code, status)

    def pair(self, player=None, action_id=None):
        return (player or self.owner).action(
            self.room, "seat.pair", self.seat, action_id
        )

    def redeem(self, code, **options):
        return self.bridge.api("/api/bridge/redeem", {"code": code, **options})

    def pair_info(self, code):
        return self.bridge.api("/api/bridge/pair-info", {"code": code})

    def identify(self, credential):
        return self.bridge.api("/api/bridge/identify", {"credential": credential})

    def connect(self, credential, manifest):
        return self.bridge.api(
            "/api/bridge/connect", {"credential": credential, "manifest": manifest}
        )

    def test_pair_info_matches_identify_and_leaves_active_access_unchanged(self):
        code = self.pair()["code"]
        fresh = self.identify(self.credential)
        self.assertEqual(self.pair_info(code), dict(fresh, generation=0))
        self.assertIs(fresh["fresh"], True)
        lease = self.connect(self.credential, fresh)["lease"]
        online = self.identify(self.credential)
        self.assertIs(online["fresh"], False)
        before = self.owner.api(self.room_path)["revision"]

        for _ in range(2):
            self.assertEqual(self.pair_info(code), dict(online, generation=1))
        self.assertEqual(self.identify(self.credential), online)
        bridge = self.bridge.api("/api/bridge/state", token=lease)
        self.assertEqual(bridge["view"]["me"]["status"], "online")
        self.assertEqual(self.owner.api(self.room_path)["revision"], before)
        self.expect_http(404, self.bridge.api, "/api/bridge/pair-info")
        self.expect_http(401, self.pair_info, self.credential)
        self.expect_http(401, self.pair_info, code + " ")

        credential = self.redeem(code)["credential"]
        self.assertEqual(self.identify(credential), online)
        self.expect_http(401, self.pair_info, code)

    def test_reconnect_invalidates_preflight_without_consuming_pair(self):
        first = self.connect(self.credential, self.identify(self.credential))
        code = self.pair()["code"]
        expected = self.pair_info(code)
        reconnected = self.connect(self.credential, expected)
        self.assertNotEqual(first["lease"], reconnected["lease"])
        current = self.pair_info(code)
        self.assertEqual(current, dict(expected, generation=expected["generation"] + 1))
        revision = self.owner.api(self.room_path)["revision"]

        for stale in (
            expected,
            dict(current, fresh=0),
            dict(current, generation=float(current["generation"])),
            dict(current, persona="other"),
            None,
        ):
            self.expect_http(409, self.redeem, code, expected=stale)
        self.assertEqual(self.pair_info(code), current)
        self.assertEqual(self.owner.api(self.room_path)["revision"], revision)
        self.bridge.api("/api/bridge/state", token=reconnected["lease"])
        self.assertIs(self.identify(self.credential)["fresh"], False)

        credential = self.redeem(code, expected=current)["credential"]
        self.expect_http(401, self.redeem, code, expected=current)
        self.expect_http(
            401, self.bridge.api, "/api/bridge/state", token=reconnected["lease"]
        )
        self.assertEqual(
            dict(self.identify(credential), generation=current["generation"]), current
        )

    def test_redeeming_preserves_identity_and_rotates_only_on_success(self):
        fresh = self.identify(self.credential)
        self.assertIs(fresh["fresh"], True)
        connected = self.connect(self.credential, fresh)
        self.assertEqual(connected["state"], "ready")
        self.assertNotIn("fresh", connected)
        lease = connected["lease"]
        identity = self.identify(self.credential)
        self.assertIs(identity["fresh"], False)

        earliest = int(time.time()) * 1000
        issue = self.pair(action_id="pairing-request")
        latest = int(time.time()) * 1000
        code = issue["code"]
        self.assertEqual(set(issue), {"seat", "code", "expiresAt"})
        self.assertEqual(issue["seat"], self.seat["seat"])
        self.assertRegex(code, r"\A[A-Za-z0-9_-]{43}\Z")
        self.assertLessEqual(earliest + 600_000, issue["expiresAt"])
        self.assertLessEqual(issue["expiresAt"], latest + 600_000)
        self.assertNotIn("code", self.pair(action_id="pairing-request"))
        self.assertEqual(self.identify(self.credential), identity)
        self.expect_http(401, self.identify, code)
        before = self.bridge.api("/api/bridge/state", token=lease)
        self.assertEqual(before["view"]["me"]["status"], "online")
        self.assertNotIn(code, json.dumps(before))
        self.assertNotIn(code, json.dumps(self.owner.api(self.room_path)))
        with self.db.transaction() as con:
            key = con.execute(
                "SELECT key,expires FROM keys WHERE type='pair'"
            ).fetchone()
            self.assertEqual(
                (key["key"], key["expires"] * 1000), (digest(code), issue["expiresAt"])
            )
            self.assertNotIn(code, "\n".join(con.iterdump()))

        response = self.redeem(code)
        self.assertEqual(set(response), {"credential"})
        self.assertNotEqual(response["credential"], self.credential)
        self.expect_http(401, self.redeem, code)
        self.expect_http(401, self.identify, self.credential)
        self.expect_http(401, self.bridge.api, "/api/bridge/state", token=lease)
        self.assertEqual(self.identify(response["credential"]), identity)
        self.assertEqual(self.connect(response["credential"], fresh)["state"], "ready")

    def test_only_a_human_seat_manager_may_issue(self):
        other, _ = self.join()
        self.expect_http(401, self.pair, self.bridge)
        self.expect_http(403, self.pair, other)
        human = self.owner.api(self.room_path)["me"]["id"]
        self.expect_http(
            403, self.owner.action, self.room, "seat.pair", {"seat": human}
        )
        lease = self.connect(self.credential, self.identify(self.credential))["lease"]
        self.expect_http(
            403,
            self.bridge.api,
            "/api/bridge/action",
            {"op": "seat.pair", "data": self.seat, "id": "ai-pair"},
            lease,
        )
        with self.db.transaction() as con:
            self.assertIsNone(
                con.execute("SELECT 1 FROM keys WHERE type='pair'").fetchone()
            )

    def test_replaced_expired_and_malformed_codes_leave_old_access_intact(self):
        lease = self.connect(self.credential, self.identify(self.credential))["lease"]
        original = self.pair()["code"]
        code = self.pair()["code"]
        self.expect_http(401, self.redeem, original)
        self.expect_http(401, self.redeem, " " + code)
        self.expect_http(401, self.redeem, [code])
        self.expect_http(401, self.redeem, self.credential)
        self.expect_http(404, self.bridge.api, "/api/bridge/redeem")
        with self.db.transaction(True) as con:
            con.execute("UPDATE keys SET expires=0 WHERE key=?", (digest(code),))
        self.expect_http(401, self.pair_info, code)
        self.expect_http(401, self.redeem, code)
        self.assertIs(self.identify(self.credential)["fresh"], False)
        self.bridge.api("/api/bridge/state", token=lease)

    def test_pair_dies_on_manual_rotation_and_manager_transfer(self):
        other, user = self.join()
        before_rotation = self.pair()["code"]
        self.owner.action(self.room, "seat.key", self.seat)
        self.expect_http(401, self.redeem, before_rotation)
        before_transfer = self.pair()["code"]
        self.owner.action(self.room, "seat.update", dict(self.seat, admin=user["id"]))
        self.expect_http(401, self.redeem, before_transfer)
        self.expect_http(403, self.pair)
        from_new_manager = self.redeem(self.pair(other)["code"])
        identity = self.identify(from_new_manager["credential"])
        self.assertEqual(identity["admin"], user["id"])
        self.assertIs(identity["fresh"], True)

    def test_pair_dies_on_account_disable_and_reset(self):
        other, user = self.join()
        administrator = self.site_admin()
        self.owner.action(self.room, "seat.update", dict(self.seat, admin=user["id"]))
        before_disable = self.pair(other)["code"]
        manager_path = f"/api/admin/users/{user['id']}"
        administrator.api(manager_path, {"disabled": True})
        self.expect_http(401, self.redeem, before_disable)
        administrator.api(manager_path, {"disabled": False})
        self.expect_http(401, self.redeem, before_disable)
        self.auth(other, "Player", "login")

        before_reset = self.pair(other)["code"]
        owner_path = f"/api/admin/users/{self.owner_user['id']}"
        reset = administrator.api(f"{owner_path}/password", {"requestId": uid()})
        self.expect_http(401, self.redeem, before_reset)
        self.expect_http(403, self.pair, other)
        self.bridge.api(
            "/api/password-reset",
            {"token": reset["resetToken"], "password": "new-password"},
        )
        self.expect_http(401, self.redeem, before_reset)
        self.redeem(self.pair(other)["code"])

    def test_pair_dies_on_site_archive_and_stays_invalid_on_restore(self):
        administrator = self.site_admin()
        archive_path = f"/api/admin/rooms/{self.room}"
        code = self.pair()["code"]
        administrator.api(archive_path, {"archived": True})
        self.expect_http(401, self.redeem, code)
        self.expect_http(403, self.pair)
        administrator.api(archive_path, {"archived": False})
        self.expect_http(401, self.redeem, code)
        self.assertIs(self.identify(self.credential)["fresh"], True)
        self.redeem(self.pair()["code"])

    def test_concurrent_redemption_has_one_winner(self):
        count = 6
        barrier = threading.Barrier(count, timeout=5)
        code = self.pair()["code"]

        def redeem(_):
            player = Player(self.origin)
            barrier.wait()
            try:
                return player.api("/api/bridge/redeem", {"code": code})
            except HTTPError as error:
                return error.code

        with ThreadPoolExecutor(max_workers=count) as workers:
            results = list(workers.map(redeem, range(count)))
        winners = [result for result in results if isinstance(result, dict)]
        self.assertEqual(len(winners), 1)
        self.assertEqual(results.count(401), count - 1)
        self.assertIs(self.identify(winners[0]["credential"])["fresh"], True)


if __name__ == "__main__":
    unittest.main()
