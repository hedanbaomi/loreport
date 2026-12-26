"""Recovery of a paired, downloaded cloud bridge against a disposable HTTP site."""

import json
import sqlite3
import unittest
from contextlib import closing
from unittest.mock import patch

import server
import test_cloud_stdio_live as live


class CloudStdioRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.client = client = live.CloudStdioLiveTests()
        self.addCleanup(client.doCleanups)
        client.setUp()
        client.call("pair", code=client.code())
        client.owner.api(client.path + "/room", {"room": client.room, "role": "pl"})
        self.target = client.ready(client.room)

    def test_network_outage_and_lease_expiry_keep_pairing(self):
        client = self.client
        original = server.Handler.dispatch

        async def offline(handler):
            if handler.path.startswith("/api/bridge/"):
                return None  # Close the connection without sending an HTTP response.
            return await original(handler)

        before = client.call("status")
        with patch.object(server.Handler, "dispatch", offline):
            status = client.call("status")
            self.assertEqual(status["state"], "reconnecting")
            self.assertTrue(status["paired"])
            self.assertFalse(status["online"] or status["ready"] or status["leaseVerified"])
        self.assertEqual(client.ready(client.room), self.target)

        with closing(sqlite3.connect(client.site.root / "site.sqlite3")) as db, db:
            changed = db.execute("UPDATE keys SET expires=0 WHERE room=? AND seat=? AND type='agent_lease'",
                                 (client.room, self.target["seat"]))
            self.assertEqual(changed.rowcount, 1)
        turn = client.mention(self.target["seat"], "Can you hear me?")
        after = client.call("status")
        self.assertEqual(after["agentId"], before["agentId"])
        self.assertEqual(after["target"], self.target)
        self.assertTrue(after["leaseVerified"] and after["paired"])
        client.call("reply", key=turn["key"], text="Yes.")
        client.outcome("published")
        client.shutdown()

    def test_lost_action_responses_and_ordered_backlog(self):
        client = self.client
        seat = self.target["seat"]
        turn = client.mention(seat, "Roll once.")
        backlog = [client.owner.action(client.room, "chat.send",
                                       {"channel": "ic", "mentions": [seat], "text": text})
                   for text in ("Check the door.", "Check the window.")]
        original = server.Handler.dispatch
        dropped = set()

        async def lose_receipt(handler):
            response = await original(handler)
            if handler.path == "/api/bridge/action" and response.status == 200:
                op = json.loads(handler.request.body)["op"]
                if op in ("game.roll", "bridge.reply") and op not in dropped:
                    dropped.add(op)
                    return None  # The transaction committed before the socket closed.
            return response

        replies = ["Rolling.", "Door and window checked."]
        with patch.object(server.Handler, "dispatch", lose_receipt):
            client.call("reply", key=turn["key"], text=replies[0],
                        intents=[{"op": "game.roll", "data": {"expression": "1d20"}}])
            client.outcome("published")
        self.assertEqual(dropped, {"game.roll", "bridge.reply"})
        # One pending wake per seat. The latest triggers it, with both messages in order.
        turn = client.call("wait", timeout=12)
        self.assertEqual(turn["job"]["event"]["id"], backlog[-1]["id"])
        events = turn["context"]["snapshot"]["events"]
        ids = [event["id"] for event in backlog]
        self.assertEqual([event["id"] for event in [*events, turn["job"]["event"]] if event["id"] in ids], ids)
        client.call("reply", key=turn["key"], text=replies[1])
        client.outcome("published")
        view = client.view()
        self.assertEqual(len(view["game"]["rolls"]), 1)
        self.assertEqual([e["text"] for e in view["events"] if e.get("text") in replies], replies)
        client.shutdown()
