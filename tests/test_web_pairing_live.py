"""Exercise web approval through a downloaded zipapp and an isolated HTTP site."""

import json
import os
import queue
import subprocess
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import urlsplit

import agent_accounts
import web_pairing
from room import LOUNGE
from storage import uid
from test_cloud_stdio_live import NO_LISTENERS
from test_room import Player


class WebPairingLiveTests(unittest.TestCase):
    def setUp(self):
        from test_portable_bridge import PortableBridgeTests

        self.enterContext(patch.object(web_pairing, "POLL_INTERVAL", 1))
        self.site = site = PortableBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        self.owner = site.owner
        self.agent = self.owner.api("/api/agents", {"name": "Harbor", "requestId": uid()})
        self.path = "/api/agents/" + self.agent["id"]
        (site.home / "sitecustomize.py").write_text(NO_LISTENERS, encoding="utf-8")
        self.secrets = [b"at1_", b"wp1_"]
        enter = agent_accounts.enter

        def observe(*args, **kwargs):
            result = enter(*args, **kwargs)
            self.secrets.append(result[0]["lease"].encode())
            return result

        self.enterContext(patch.object(agent_accounts, "enter", observe))

    def check_clean(self, data):
        self.assertFalse(any(key in data for key in self.secrets), "Credential exposed")

    def requests(self):
        items = self.owner.api("/api/agents/web-pairings")["requests"]
        self.check_clean(json.dumps(items).encode())
        return items

    def start(self):
        from test_cloud_stdio_live import CloudStdioLiveTests

        home = self.site.home
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PATH") if k in os.environ}
        env.update(HOME=str(home), USERPROFILE=str(home), PYTHONPATH=str(home),
                   PYTHONNOUSERSITE="1", PYTHONUTF8="1", NO_PROXY="*")
        self.proc = proc = subprocess.Popen(
            [self.site.python, "-B", self.site.command[1], "--server", self.site.origin,
             "--transport", "cloud-stdio", "--foreground", "--token-store", "memory",
             "--pair-mode", "web", "--agent-id", self.agent["id"]],
            cwd=home, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.addCleanup(CloudStdioLiveTests.close, proc)
        self.lines = queue.Queue()
        self.events = []

        def drain():
            for line in proc.stdout:
                self.lines.put(line)
            self.lines.put(None)

        threading.Thread(target=drain, daemon=True).start()
        packet = self.read()
        self.assertEqual(packet["event"], "awaiting_approval")
        data = packet["data"]
        self.assertEqual(data["agentId"], self.agent["id"])
        self.assertEqual(data["agentName"], self.agent["name"])
        self.assertGreater(data["expiresIn"], 0)
        self.assertGreater(data["interval"], 0)
        self.assertTrue(data["userCode"])
        self.code = data["userCode"]
        self.secrets.append(self.code.encode())
        uri = urlsplit(data["verificationUri"])
        self.assertEqual((uri.scheme, uri.netloc), ("http", urlsplit(self.site.origin).netloc))
        self.check_clean(data["verificationUri"].encode())
        self.assertTrue((home / "guard-loaded").is_file())
        self.assertEqual(self.call("status")["state"], "awaiting_approval")
        items = self.requests()
        self.assertEqual(len(items), 1)
        item = items[0]
        self.assertEqual(item["agentId"], self.agent["id"])
        self.request = self.path + "/web-pairings/" + item["id"]
        return item

    def read(self):
        try:
            line = self.lines.get(timeout=18)
        except queue.Empty:
            self.fail("Timed out waiting for web pairing")
        self.assertTrue(line, "Bridge exited before responding")
        self.check_clean(line)
        return json.loads(line)

    def call(self, method, **params):
        identifier = uid()
        request = dict(id=identifier, method=method, params=params)
        self.proc.stdin.write(json.dumps(request).encode() + b"\n")
        self.proc.stdin.flush()
        response = self.read()
        while "event" in response:
            self.events.append(response["event"])
            response = self.read()
        self.assertEqual(response["id"], identifier)
        self.assertTrue(response["ok"], method)
        return response["result"]

    def finish(self, *, eof=False):
        if eof:
            self.proc.stdin.close()
        else:
            self.call("shutdown")
        self.assertEqual(self.proc.wait(timeout=8), 0)
        while (line := self.lines.get(timeout=2)) is not None:
            self.check_clean(line)
        self.check_clean(self.proc.stderr.read())
        self.assertFalse((self.site.home / "listener-attempt").exists())
        for path in self.site.root.rglob("*"):
            if path.is_file() and path.suffix != ".pyz":
                self.check_clean(path.read_bytes())

    def approve(self, replace=False):
        result = self.owner.api(self.request + "/approve", {"userCode": self.code, "replace": replace})
        self.check_clean(json.dumps(result).encode())

    def ready(self, room):
        def active():
            state = self.call("status")
            if state["ready"] and state["online"] and state["paired"] and state["target"]["room"] == room:
                return state["target"]

        return self.site.eventually(active)

    def assert_unpaired(self):
        self.assertFalse(self.owner.api("/api/agents")["agents"][0]["paired"])
        self.assertFalse(any(item["status"] == "pending" for item in self.requests()))

    def test_approve_move_mention_and_publish_in_same_process(self):
        self.assertFalse(self.start()["replaceRequired"])
        self.approve()
        self.ready(LOUNGE)
        room = self.site.a
        seat = self.owner.api(self.path + "/room", {"room": room, "role": "pl"})["activeSeat"]
        self.assertEqual(self.ready(room)["seat"], seat)
        event = self.owner.action(room, "chat.send", {"channel": "ic", "mentions": [seat], "text": "Harbor?"})
        turn = self.call("wait", timeout=12)
        self.assertEqual(turn["job"]["event"]["id"], event["id"])
        status = self.call("wake-status")
        self.assertTrue(status["direct"] and status["leaseVerified"])
        self.assertFalse(status["wake"]["enabled"] or status["coldVerified"])
        text = "Present " + uid()
        self.assertTrue(self.call("reply", key=turn["key"], text=text)["queued"])
        self.site.eventually(lambda: (self.call("status")["lastReply"] or {}).get("result") == "published")
        events = self.owner.api("/api/rooms/" + room)["events"]
        self.assertEqual(sum(item.get("text") == text for item in events), 1)
        self.finish()

    def test_replace_requires_confirmation_and_preserves_old_device_until_then(self):
        code = self.owner.api(self.path + "/pair", {"requestId": uid()})["code"]
        device = Player(self.site.origin)
        token = device.api("/api/bridge/agent-pair", {"code": code})["token"]
        self.assertTrue(self.start()["replaceRequired"])
        with self.assertRaises(HTTPError) as rejected:
            self.approve()
        self.assertEqual(rejected.exception.code, 409)
        device.api("/api/bridge/agent-target", token=token)
        self.approve(replace=True)
        self.ready(LOUNGE)
        with self.assertRaises(HTTPError) as revoked:
            device.api("/api/bridge/agent-target", token=token)
        self.assertEqual(revoked.exception.code, 401)
        self.finish()

    def test_owner_denies(self):
        self.start()
        self.owner.api(self.request + "/deny", {})
        self.site.eventually(lambda: self.call("status")["state"] == "denied")
        self.assertIn("denied", self.events)
        self.assert_unpaired()
        self.finish()

    def test_stdio_cancel(self):
        self.start()
        self.call("cancel")
        self.site.eventually(lambda: self.call("status")["state"] == "cancelled")
        self.assert_unpaired()
        self.finish()

    def test_shutdown_retracts_request(self):
        self.start()
        self.finish()
        self.assert_unpaired()

    def test_eof_retracts_request(self):
        self.start()
        self.finish(eof=True)
        self.assert_unpaired()

    def test_owner_cancels(self):
        self.start()
        self.owner.api(self.request + "/cancel", {})
        self.site.eventually(lambda: self.call("status")["state"] == "cancelled")
        self.assert_unpaired()
        self.finish()

    def test_expiry_keeps_status_available(self):
        with patch.object(web_pairing, "TTL_SECONDS", 3):
            self.start()
            self.site.eventually(lambda: self.call("status")["state"] == "expired")
            self.assert_unpaired()
            self.finish()
