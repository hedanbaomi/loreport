"""Network preflight and read-only receipt recovery on a disposable HTTP site."""

import io
import json
import unittest
from http.client import RemoteDisconnected
from unittest.mock import patch
from zipfile import ZipFile

import server
import test_pairing as pairing

ACTION = "/api/bridge/action"
RECEIPT = "/api/bridge/receipt"
HEALTH = "/api/bridge/health?nonce="


class CloudNetworkTests(unittest.TestCase):
    auth = pairing.LivePairingTests.auth
    expect_http = pairing.LivePairingTests.expect_http
    identify = pairing.LivePairingTests.identify
    connect = pairing.LivePairingTests.connect
    setUp = pairing.LivePairingTests.setUp

    def lease(self, credential=None):
        credential = credential or self.credential
        return self.connect(credential, self.identify(credential))["lease"]

    def test_public_preflight(self):
        nonce = "abcdef01" * 4
        with patch.object(self.db, "transaction", side_effect=AssertionError):
            manifest = self.bridge.api("/agent/manifest.json")
            with self.bridge.client.open(self.origin + HEALTH + nonce, timeout=5) as response:
                self.assertIn("no-store", response.headers["Cache-Control"])
                self.assertEqual(json.load(response), dict(nonce=nonce, sha256=manifest["sha256"],
                                                          cloudStdio={"version": 1}, webPairing={"version": 1}))
        for field in ("networkProbe", "actionReceipt"):
            self.assertEqual(manifest[field], {"version": 1})
        for package in (server.helper_download(), server.agent_download()[0]):
            with ZipFile(io.BytesIO(package)) as archive:
                self.assertIn("bridge/network.py", archive.namelist())
        for value in ("", nonce.upper(), nonce[:-1], nonce + "&", nonce + "&nonce=" + nonce,
                      nonce + "&extra=", "%61" + nonce[1:]):
            self.expect_http(400, self.bridge.api, HEALTH + value)
        self.expect_http(404, self.bridge.api, HEALTH + nonce, {})

    def test_lost_roll_response(self):
        other = self.owner.action(self.room, "seat.add", {"name": "Other"})
        other_lease = self.lease(other["credential"])
        lease = self.lease()
        self.owner.action(self.room, "chat.send", {"channel": "ic", "mentions": [self.seat["seat"]], "text": "Roll"})
        state = self.bridge.api("/api/bridge/state", token=lease)
        body = dict(op="game.roll", id="roll", data={"expression": "1d20"}, job=state["jobs"][0]["id"],
                    accessRevision=state["view"]["accessRevision"])
        for invalid in (None, self.credential):
            self.expect_http(401, self.bridge.api, RECEIPT, body, invalid)
        with patch.object(server.rooms, "seen", side_effect=AssertionError), patch.object(
                server.rooms, "Commands", side_effect=AssertionError):
            self.assertEqual(self.bridge.api(RECEIPT, body, lease), {"found": False})
        self.assertEqual(self.owner.api(self.room_path)["revision"], state["view"]["revision"])
        original = server.Handler.dispatch

        async def lose_response(handler):
            response = await original(handler)
            return None if handler.path == ACTION and response.status == 200 else response

        with patch.object(server.Handler, "dispatch", lose_response), self.assertRaises(RemoteDisconnected):
            self.bridge.api(ACTION, body, lease)
        found = self.bridge.api(RECEIPT, body, lease)
        self.assertEqual(found, {"found": True, "result": self.bridge.api(ACTION, body, lease)})
        self.assertEqual(self.bridge.api(RECEIPT, body, other_lease), {"found": False})
        self.assertEqual(len(self.owner.api(self.room_path)["game"]["rolls"]), 1)
        for changed in (dict(data={"expression": "1d6"}), dict(job="other"), dict(op="game.next")):
            self.expect_http(400, self.bridge.api, RECEIPT, dict(body, **changed), lease)
        for stale in (-1, False):
            self.expect_http(403, self.bridge.api, RECEIPT, dict(body, accessRevision=stale), lease)
        with patch.object(server.rooms.game, "project", return_value={"rolls": []}):
            self.assertEqual(self.bridge.api(RECEIPT, body, lease), {"found": True, "result": {"accepted": True}})
        self.lease()
        self.expect_http(401, self.bridge.api, RECEIPT, body, lease)

    def test_card_sync_without_job(self):
        lease = self.lease()
        self.owner.action(self.room, "game.card_create", dict(self.seat, id=self.seat["seat"], name="Scout"))
        card = self.owner.api(self.room_path)["game"]["cards"][0]
        body = dict(op="game.card_sync", id="sync", data=dict(card=card["id"], base=card["archiveVersion"],
                                                             archive={"history": "Road"}))
        result = self.bridge.api(ACTION, body, lease)
        revision = self.owner.api(self.room_path)["revision"]
        self.assertEqual(self.bridge.api(RECEIPT, body, lease), {"found": True, "result": result})
        self.assertEqual(self.owner.api(self.room_path)["revision"], revision)

    def test_combat_next_recovery_does_not_advance_twice(self):
        self.owner.action(self.room, "seat.update", dict(self.seat, role="kp"))
        self.owner.action(self.room, "game.unit_batch", {"units": [{"name": "A", "score": 10},
                                                                  {"name": "B", "score": 4}]})
        lease = self.lease()
        self.owner.action(self.room, "chat.send", {"channel": "ic", "mentions": [self.seat["seat"]], "text": "Next"})
        state = self.bridge.api("/api/bridge/state", token=lease)
        self.bridge.api(ACTION, dict(op="game.mode", id="mode", data={"mode": "combat"},
                                     job=state["jobs"][0]["id"]), lease)
        body = dict(op="game.next", id="next", data={}, job=state["jobs"][0]["id"])
        result = self.bridge.api(ACTION, body, lease)
        self.assertEqual(self.bridge.api(RECEIPT, body, lease), {"found": True, "result": result})
        self.assertEqual(self.bridge.api(ACTION, body, lease), result)
        game = self.owner.api(self.room_path)["game"]
        self.assertEqual(game["current"], game["initiative"][0]["id"])
