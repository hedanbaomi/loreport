import concurrent.futures
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path

import server
from storage import uid


class Player:
    def __init__(self, base):
        self.base = base
        self.client = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(CookieJar()),
        )

    def api(self, path, body=None, token=None):
        request = urllib.request.Request(
            self.base + path,
            None if body is None else json.dumps(body).encode(),
            {"Content-Type": "application/json"},
        )
        if token:
            request.add_header("Authorization", "Bearer " + token)
        try:
            opened = self.client.open(request, timeout=10)
        except urllib.error.HTTPError as exc:
            exc.close()
            raise
        with opened as response:
            raw = response.read()
            return (
                json.loads(raw)
                if response.headers.get_content_type() == "application/json"
                else raw
            )

    def action(self, room, op, data, key=None):
        return self.api(
            f"/api/rooms/{room}/action", {"op": op, "data": data, "id": key or uid()}
        )


class LiveRoom(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        service = server.make_server("127.0.0.1", 0, Path(temp.name) / "room.sqlite")
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(service.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(service.shutdown)
        self.kp, self.pl, self.other = [
            Player(f"http://127.0.0.1:{service.server_port}") for _ in range(3)
        ]
        for n, p in enumerate((self.kp, self.pl, self.other)):
            p.api(
                "/api/register",
                {"name": "团友" + str(n), "password": "local-test-pass"},
            )
        self.room = self.kp.api("/api/rooms", {"name": "观星台"})["id"]
        self.path = "/api/rooms/" + self.room
        self.view = lambda p: p.api(self.path)
        invite = self.view(self.kp)["invite"]
        for p in (self.pl, self.other):
            p.api("/api/join", {"invite": invite})

    def test_secrets_corrections_and_export(self):
        kp, pl, other = (
            self.view(p)["me"]["id"] for p in (self.kp, self.pl, self.other)
        )
        self.kp.action(self.room, "room.settings", {"listen": "off"})
        tid = self.pl.action(
            self.room, "thread.create", {"members": [other], "name": "暗线"}
        )["id"]
        self.pl.action(
            self.room, "chat.send", {"channel": "dm/" + tid, "text": "private marker"}
        )
        self.assertNotIn("private marker", json.dumps(self.view(self.kp)))
        event = self.pl.action(
            self.room, "chat.send", {"channel": "ic", "text": "天亮了（骰运真好）"}
        )["id"]
        self.kp.action(
            self.room, "timeline.edit", {"event": event, "text": "傍晚了（骰运真好）"}
        )
        full = self.pl.api(self.path + "/export?mode=full").decode()
        story = self.pl.api(self.path + "/export?mode=story").decode()
        self.assertIn("傍晚了（骰运真好）", full)
        self.assertNotIn("private marker", full)
        self.assertIn("傍晚了", story)
        self.assertNotIn("骰运真好", story)
        self.kp.action(self.room, "timeline.edit", {"event": event, "hide": True})
        self.assertFalse(
            next(e["text"] for e in self.view(self.pl)["events"] if e["id"] == event)
        )
        self.kp.action(self.room, "timeline.edit", {"event": event, "restore": True})
        self.assertIn("傍晚了", self.pl.api(self.path + "/export").decode())

    def test_retry_atomic_and_privilege(self):
        cid = uid()

        def roll(_):
            return self.pl.action(self.room, "game.roll", {"expression": "1d6"}, cid)

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as workers:
            list(workers.map(roll, range(6)))
        self.assertEqual(1, len(self.view(self.pl)["game"]["rolls"]))
        with self.assertRaises(urllib.error.HTTPError):
            self.pl.action(self.room, "game.roll", {"expression": "1d100"}, cid)
        with self.assertRaises(urllib.error.HTTPError):
            self.pl.action(self.room, "seat.add", {"name": "无权席位", "role": "kp"})
        mid = self.kp.action(
            self.room,
            "module.save",
            {"name": "密卷", "kind": "module", "text": "secret module marker"},
        )
        self.assertTrue(mid["id"])
        self.assertNotIn("secret module marker", json.dumps(self.view(self.pl)))

    def test_relay_rotation_and_seat_handover(self):
        info = self.pl.action(self.room, "seat.add", {"name": "记录者", "role": "pl"})
        token = info["credential"]
        sid = info["seat"]
        who = self.pl.api("/api/bridge/identify", {"credential": token})

        def connect(m):
            return self.pl.api(
                "/api/bridge/connect", {"credential": token, "manifest": m}
            )

        self.assertEqual("handover", connect({})["state"])
        lease = connect(who)["lease"]
        self.pl.action(
            self.room,
            "control.request",
            {
                "seat": sid,
                "channel": "ic",
                "operation": "host.read",
                "path": "notes.txt",
            },
        )
        state = self.pl.api("/api/bridge/state", token=lease)
        self.assertEqual("public", state["control"][0]["channel"])
        self.pl.api(
            "/api/bridge/action",
            {
                "op": "bridge.control_result",
                "id": uid(),
                "data": {
                    "request": state["control"][0]["id"],
                    "text": "private contents",
                },
            },
            lease,
        )
        self.assertIn("private contents", json.dumps(self.view(self.pl)))
        self.assertNotIn("private contents", json.dumps(self.view(self.kp)))
        with self.assertRaises(urllib.error.HTTPError):
            self.kp.action(
                self.room,
                "control.request",
                {"seat": sid, "operation": "host.read", "path": "notes.txt"},
            )
        connect(who)
        with self.assertRaises(urllib.error.HTTPError):
            self.pl.api("/api/bridge/state", token=lease)
        newadmin = self.view(self.other)["me"]["owner"]
        self.pl.action(self.room, "seat.update", {"seat": sid, "admin": newadmin})
        self.assertNotIn("private contents", json.dumps(self.view(self.other)))
        with self.assertRaises(urllib.error.HTTPError):
            connect(who)
