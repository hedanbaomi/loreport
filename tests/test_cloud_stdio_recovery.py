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

    def test_denied_reply_is_not_posted_again(self):
        client = self.client
        turn = client.mention(self.target["seat"], "Check refusal.")
        original = server.Handler.dispatch
        writes = []

        async def deny(handler):
            if handler.path == "/api/bridge/action":
                op = json.loads(handler.request.body)["op"]
                if op in ("bridge.reply", "bridge.fail"):
                    writes.append(op)
                    return handler.send(403, {"error": "refused"})
            return await original(handler)

        with patch.object(server.Handler, "dispatch", deny):
            client.call("reply", key=turn["key"], text="Blocked.")
            client.outcome("rejected")
            client.owner.action(client.room, "chat.send", {"channel": "ic", "text": "Continue."})
            self.assertTrue(client.call("wait", timeout=1)["waiting"])
            client.shutdown()
        self.assertEqual(writes, ["bridge.reply"])
        self.assertFalse(any(event.get("text") == "Blocked." for event in client.view()["events"]))

    def test_lost_action_responses_and_ordered_backlog(self):
        self.check_recovery(disconnect=True)

    def test_503_after_commit_and_ordered_backlog(self):
        self.check_recovery(disconnect=False)

    def check_recovery(self, *, disconnect):
        client = self.client
        seat = self.target["seat"]
        turn = client.mention(seat, "Roll once.")
        backlog = [client.owner.action(client.room, "chat.send",
                                       {"channel": "ic", "mentions": [seat], "text": text})
                   for text in ("Check the door.", "Check the window.")]
        original = server.Handler.dispatch
        requests = []
        committed = {}
        recovered = {}

        async def lose_receipt(handler):
            if handler.path not in ("/api/bridge/action", "/api/bridge/receipt"):
                return await original(handler)
            body = json.loads(handler.request.body or b"{}")
            op = body.get("op")
            route = handler.path.rsplit("/", 1)[1]
            if route == "action" and op not in ("game.roll", "bridge.reply"):
                return await original(handler)
            requests.append((handler.request.method, route, body))
            response = await original(handler)
            if response.status == 200:
                if route == "receipt":
                    recovered[op] = json.loads(response.body)
                elif op not in committed:
                    committed[op] = json.loads(response.body)
                    return None if disconnect else handler.send(503, {"error": "temporary outage"})
            return response

        replies = ["Rolling.", "Door and window checked."]
        with patch.object(server.Handler, "dispatch", lose_receipt):
            client.call("reply", key=turn["key"], text=replies[0],
                        intents=[{"op": "game.roll", "data": {"expression": "1d20"}}])
            client.outcome("published")
            # One pending wake per seat. The latest triggers it, with both messages in order.
            turn = client.call("wait", timeout=12)
            self.assertEqual(turn["job"]["event"]["id"], backlog[-1]["id"])
            events = turn["context"]["snapshot"]["events"]
            ids = [event["id"] for event in backlog]
            self.assertEqual([event["id"] for event in [*events, turn["job"]["event"]] if event["id"] in ids], ids)
            client.call("reply", key=turn["key"], text=replies[1])
            client.outcome("published")
            client.shutdown()
        self.assertEqual([(method, route, body.get("op")) for method, route, body in requests], [
            ("POST", "action", "game.roll"),
            ("POST", "receipt", "game.roll"),
            ("POST", "action", "bridge.reply"),
            ("POST", "receipt", "bridge.reply"),
            ("POST", "action", "bridge.reply"),
        ])
        for index in (0, 2):
            body = requests[index][2]
            self.assertTrue(body["id"])
            self.assertEqual(requests[index + 1][2], body)
            self.assertEqual(recovered[body["op"]], {"found": True, "result": committed[body["op"]]})
        self.assertNotEqual(requests[2][2]["id"], requests[4][2]["id"])
        view = client.view()
        self.assertEqual(len(view["game"]["rolls"]), 1)
        self.assertEqual([e["text"] for e in view["events"] if e.get("text") in replies], replies)
