"""Two independent connection pools reading and writing one disposable WAL database."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Thread
from urllib.error import HTTPError
import unittest

from server import make_server
from storage import uid
from test_room import Player


class RoomConcurrencyTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.origins = []
        for _ in range(2):
            site = make_server("127.0.0.1", 0, Path(tmp.name) / "site.sqlite3")
            thread = Thread(target=site.serve_forever)
            thread.start()
            self.addCleanup(site.server_close)
            self.addCleanup(thread.join, 5)
            self.addCleanup(site.shutdown)
            self.origins.append(f"http://127.0.0.1:{site.server_port}")
        self.owner = Player(self.origins[0])
        self.credentials = {"name": "Room owner", "password": "room-race-fixture"}
        self.owner.api("/api/register", self.credentials)
        self.rid = self.owner.api("/api/rooms", {"name": "Shared database"})["id"]
        self.path = f"/api/rooms/{self.rid}"

    def test_conflicting_retries_commit_one_event_across_connections(self):
        request_id = uid()
        clients = [Player(origin) for origin in self.origins * 3]
        for client in clients:
            client.api("/api/login", self.credentials)
            client.api(self.path)
        barrier = Barrier(len(clients))

        def send(i):
            text = str(i % 2)
            barrier.wait(timeout=10)
            try:
                answer = clients[i].action(
                    self.rid, "chat.send", {"channel": "ic", "text": text}, request_id
                )
                return text, 200, answer["id"]
            except HTTPError as err:
                return text, err.code, None

        with ThreadPoolExecutor(max_workers=len(clients)) as pool:
            results = list(pool.map(send, range(len(clients))))
        for client in clients[:2]:
            visible = [
                e for e in client.api(self.path)["events"] if e["channel"] == "ic"
            ]
            self.assertEqual(len(visible), 1)
            winner = visible[0]
            for text, status, event_id in results:
                if text == winner["text"]:
                    self.assertEqual((status, event_id), (200, winner["id"]))
                else:
                    self.assertEqual(status, 400)

    def test_cached_permissions_follow_grant_and_revoke_on_another_connection(self):
        guest = Player(self.origins[1])
        guest.api("/api/register", {"name": "Guest", "password": "room-race-fixture"})
        guest.api("/api/join", {"invite": self.owner.api(self.path)["invite"]})
        seat = guest.api(self.path)["me"]["id"]
        self.owner.action(
            self.rid, "module.save", {"name": "Restricted", "text": "For referee only"}
        )
        self.assertEqual(guest.api(self.path)["modules"], [])
        self.owner.action(
            self.rid,
            "seat.update",
            {"seat": seat, "role": "assistant", "permissions": ["modules"]},
        )
        privileged = guest.api(self.path)
        self.assertEqual(
            [m["text"] for m in privileged["modules"]], ["For referee only"]
        )
        self.owner.action(
            self.rid, "seat.update", {"seat": seat, "role": "pl", "permissions": []}
        )
        fresh = guest.api(self.path + f"?after={privileged['revision']}&wait=1")
        self.assertGreater(fresh["accessRevision"], privileged["accessRevision"])
        self.assertEqual(fresh["modules"], [])
        self.assertEqual(guest.api(self.path)["modules"], [])
