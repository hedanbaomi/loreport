"""Run the downloaded cloud bridge with pipes and a disposable loopback site."""

import base64
import hashlib
import io
import json
import os
import queue
import subprocess
import threading
import unittest
from unittest.mock import patch

from PIL import Image

import agent_accounts
from room import LOUNGE
from storage import uid
from test_room import Player


# Loaded only in the child, before the zipapp imports any transport modules.
NO_LISTENERS = """
from multiprocessing import connection
import socket
from pathlib import Path

def blocked(*args, **kwargs):
    Path("listener-attempt").touch()
    raise PermissionError("listeners disabled")

connection.Listener.__init__ = blocked
socket.socket.bind = socket.socket.listen = socket.socketpair = blocked
Path("guard-loaded").touch()
"""


class CloudStdioLiveTests(unittest.TestCase):
    def setUp(self):
        from test_portable_bridge import PortableBridgeTests

        self.site = site = PortableBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        self.owner = site.owner
        self.room = site.a
        guest = Player(site.origin)
        manifest = guest.api("/agent/manifest.json")
        self.assertEqual(manifest["cloudStdio"]["version"], 1)
        self.assertEqual(manifest["package"], "/agent/byoh-agent.pyz")
        package = guest.api(manifest["package"])
        self.assertEqual(hashlib.sha256(package).hexdigest(), manifest["sha256"])
        (site.home / "agent.pyz").write_bytes(package)
        (site.home / "sitecustomize.py").write_text(NO_LISTENERS, encoding="utf-8")
        agent = self.owner.api("/api/agents", {"name": "Harbor", "requestId": uid()})
        self.path = "/api/agents/" + agent["id"]
        self.secrets = []
        # Observe the actual server-issued values without altering the wire protocol.
        for name, field in (("redeem", "token"), ("enter", "lease")):
            def observe(*args, original=getattr(agent_accounts, name), key=field, **kwargs):
                result = original(*args, **kwargs)
                self.secrets.append(result[0][key].encode())
                return result

            self.enterContext(patch.object(agent_accounts, name, observe))
        self.start()

    def code(self):
        code = self.owner.api(self.path + "/pair", {"requestId": uid()})["code"]
        self.secrets.append(code.encode())
        return code

    def start(self):
        home = self.site.home
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PATH") if k in os.environ}
        env.update(HOME=str(home), USERPROFILE=str(home), PYTHONPATH=str(home),
                   PYTHONNOUSERSITE="1", PYTHONUTF8="1", NO_PROXY="*")
        self.lines = queue.Queue()
        self.output = []
        self.proc = proc = subprocess.Popen(
            [self.site.python, "-B", "agent.pyz", "--server", self.site.origin,
             "--transport", "cloud-stdio", "--foreground", "--token-store", "memory"],
            cwd=home, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        self.addCleanup(self.close, proc)

        def drain(lines, output):
            for line in proc.stdout:
                output.append(line)
                lines.put(line)
            lines.put(None)

        threading.Thread(target=drain, args=(self.lines, self.output), daemon=True).start()
        self.assertEqual(self.read()["event"], "awaiting_pair")
        self.assertTrue((home / "guard-loaded").is_file())

    @staticmethod
    def close(proc):
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        proc.stdin.close()
        proc.stdout.close()
        proc.stderr.close()

    def read(self):
        try:
            line = self.lines.get(timeout=18)
        except queue.Empty:
            self.fail("Cloud bridge response timed out")
        self.assertTrue(line, "Cloud bridge exited before its response")
        self.assertFalse(any(secret in line for secret in self.secrets), "Credential in stdout")
        return json.loads(line)

    def call(self, method, *, request_id=None, error=None, **params):
        request = {"id": request_id or uid(), "method": method, "params": params}
        self.proc.stdin.write(json.dumps(request).encode() + b"\n")
        self.proc.stdin.flush()
        response = self.read()
        self.assertEqual(response["id"], request["id"])
        self.assertIs(response["ok"], error is None)
        if error:
            self.assertEqual(response["error"]["code"], error)
        else:
            return response["result"]

    def shutdown(self):
        self.call("shutdown")
        self.assertEqual(self.proc.wait(timeout=8), 0)
        self.assertIsNone(self.lines.get(timeout=2))
        self.assertFalse((self.site.home / "listener-attempt").exists())
        self.output.append(self.proc.stderr.read())
        for path in self.site.home.rglob("*"):
            if path.is_file() and path.name != "agent.pyz":
                self.output.append(path.read_bytes())
        self.assertFalse(any(secret in data for secret in self.secrets for data in self.output),
                         "Credential in child output or profile")

    def ready(self, room):
        def active():
            state = self.call("status")
            target = state["target"]
            if state["paired"] and state["online"] and state["ready"] and target and target["room"] == room:
                return target

        return self.site.eventually(active)

    def outcome(self, expected):
        self.site.eventually(lambda: (self.call("status")["lastReply"] or {}).get("result") == expected)

    def view(self):
        return self.owner.api("/api/rooms/" + self.room)

    def mention(self, seat, text):
        event = self.owner.action(self.room, "chat.send", {"channel": "ic", "mentions": [seat], "text": text})
        turn = self.call("wait", timeout=12)
        self.assertEqual(turn["job"]["event"]["id"], event["id"])
        return turn

    def test_one_time_pairing_revocation_and_shutdown(self):
        expired = self.code()
        fresh = self.code()
        self.call("pair", code=expired, error="pair_failed")
        self.assertFalse(self.call("status")["paired"])
        self.call("pair", code=fresh)
        self.ready(LOUNGE)
        self.assertGreaterEqual(len(self.secrets), 4)  # Two codes, device token and room lease.
        self.owner.api(self.path + "/disconnect", {})
        self.site.eventually(lambda: self.call("status")["state"] == "revoked")
        status = self.call("status")
        self.assertFalse(status["paired"] or status["ready"] or status["online"])
        self.shutdown()
        self.start()
        self.call("pair", code=fresh, error="pair_failed")
        self.assertFalse(self.call("status")["paired"])
        self.shutdown()

    def test_owner_removes_connected_identity_during_turn(self):
        other = self.owner.api("/api/agents", {"name": "Beacon", "requestId": uid()})
        self.call("pair", code=self.code())
        self.ready(LOUNGE)
        seat = self.owner.api(self.path + "/room", {"room": self.room, "role": "pl"})["activeSeat"]
        self.assertEqual(self.ready(self.room)["seat"], seat)
        turn = self.mention(seat, "Harbor, what do you see?")

        preview = self.owner.api(self.path + "/remove-preview")
        self.assertTrue(preview["paired"])
        removed = self.owner.api(self.path + "/remove", {
            "confirmName": preview["name"], "impact": preview["impact"],
        })
        self.assertTrue(removed["removed"])
        self.assertEqual(removed["id"], preview["id"])
        self.site.eventually(lambda: self.call("status")["state"] == "revoked")
        status = self.call("status")
        self.assertFalse(status["paired"] or status["ready"] or status["online"])
        self.call("reply", key=turn["key"], text="Late reply", error="revoked")
        self.assertEqual(self.owner.api("/api/agents")["agents"], [other])
        self.assertNotIn(seat, [member["id"] for member in self.view()["seats"]])
        self.shutdown()

    def test_move_private_visibility_roll_and_draft_review(self):
        self.call("pair", code=self.code())
        lounge = self.ready(LOUNGE)
        peer = Player(self.site.origin)
        peer.api("/api/register", {"name": "Scout", "password": "test-only-password"})
        peer.api("/api/join", {"invite": self.view()["invite"]})
        peer_seat = peer.api("/api/rooms/" + self.room)["me"]["id"]
        channel = self.owner.action(self.room, "thread.create", {"members": [peer_seat]})["channel"]
        secret = "hidden-" + uid()
        self.owner.action(self.room, "chat.send", {"channel": channel, "text": secret})
        moved = self.owner.api(self.path + "/room", {"room": self.room, "role": "pl"})
        seat = moved["activeSeat"]
        target = self.ready(self.room)
        self.assertEqual(target["seat"], seat)
        self.assertGreater(target["generation"], lounge["generation"])
        first = self.mention(seat, "Harbor, search the door.")
        self.assertFalse(secret in json.dumps(first))
        status = self.call("wake-status")
        self.assertTrue(status["inRoom"] and status["direct"] and status["leaseVerified"])
        self.assertFalse(status["wake"]["enabled"] or status["coldVerified"])
        self.assertEqual(status["lastMention"]["eventId"], first["job"]["event"]["id"])
        self.assertTrue(self.call("wait", timeout=0)["waiting"])
        self.assertEqual(self.call("next_turn", key=first["key"], history=0, wait=2)["key"], first["key"])
        reply = dict(request_id="roll-1", key=first["key"], text="I search the door.",
                     intents=[{"op": "game.roll", "data": {"expression": "1d20"}}])
        self.assertTrue(self.call("reply", **reply)["queued"])
        self.assertTrue(self.call("reply", **reply)["queued"])
        self.call("reply", **{**reply, "text": "A different answer."}, error="id_conflict")
        self.outcome("published")
        self.owner.action(self.room, "seat.update", {"seat": seat, "draft": True})
        for approve in (False, True):
            text = "Review " + uid()
            turn = self.mention(seat, "What do you see?")
            self.assertNotEqual(turn["key"], first["key"])
            self.call("reply", key=turn["key"], text=text)
            self.outcome("draft_pending")
            view = self.view()
            self.assertFalse(any(event.get("text") == text for event in view["events"]))
            self.owner.action(self.room, "ai.draft", {"id": view["drafts"][0]["id"], "approve": approve})
            self.outcome("published" if approve else "rejected")
            self.assertEqual(any(event.get("text") == text for event in self.view()["events"]), approve)
        view = self.view()
        self.assertEqual(len(view["game"]["rolls"]), 1)
        self.assertEqual(sum(event.get("text") == reply["text"] for event in view["events"]), 1)
        self.shutdown()

    def test_private_turn_image_memory_and_switch_clearance(self):
        self.call("pair", code=self.code())
        self.ready(LOUNGE)
        who = self.owner.api(self.path + "/room", {"room": self.room, "role": "pl"})["activeSeat"]
        self.ready(self.room)
        private = self.owner.action(self.room, "thread.create", {"members": [who]})["channel"]
        pixels = io.BytesIO()
        Image.new("RGB", (12, 18), (95, 10, 187)).save(pixels, format="PNG")
        media = self.owner.api("/api/rooms/" + self.room + "/attachments", {
            "data": base64.b64encode(pixels.getvalue()).decode(), "filename": "clue.png",
        })["attachment"]
        clue = "hidden-" + uid()
        eid = self.owner.action(self.room, "chat.send", {
            "channel": private, "attachments": [media["id"]], "text": clue,
        })["id"]
        turn = self.call("wait", timeout=10)
        self.assertEqual(turn["job"]["channel"], private)
        self.assertIn(clue, json.dumps(turn))
        params = {"key": turn["key"], "eventId": eid, "attachmentId": media["id"]}
        image = self.call("read_image", **params)
        self.assertNotIn("localPath", image)
        with Image.open(io.BytesIO(base64.b64decode(image["data"]))) as decoded:
            self.assertEqual(decoded.size, (12, 18))
        self.call("reply", key=turn["key"], text="Received.",
                  memory={"campaign": [{"event": eid, "text": clue}]})
        self.outcome("published")
        self.assertTrue(any(e["text"] == "Received." and e["channel"] == private for e in self.view()["events"]))
        public = self.mention(who, "Any public updates?")
        self.assertNotIn(clue, json.dumps(public))
        self.call("read_image", **dict(params, key=public["key"]), error="tool_failed")
        self.owner.api(self.path + "/room", {"room": self.site.b, "role": "pl"})
        self.ready(self.site.b)
        self.call("reply", key=public["key"], text="Stale reply.", error="stale_turn")
        self.assertIsNone(self.call("status")["lastReply"])
        self.assertIsNone(self.call("status")["lastMention"])
        self.shutdown()

    def test_wait_cancel_wait_partial_writes_and_eof(self):
        self.call("pair", code=self.code())
        self.ready(LOUNGE)
        self.assertTrue(self.call("status")["inLobby"])
        commands = [
            ("a", "wait", {"timeout": 30}), ("b", "status", {}),
            ("c", "cancel", {"id": "a"}), ("d", "wait", {"timeout": 1}),
        ]
        messages = b"".join(json.dumps(dict(id=i, method=m, params=p)).encode() + b"\n" for i, m, p in commands)
        for part in (messages[:3], messages[3:25], messages[25:]):
            self.proc.stdin.write(part)
            self.proc.stdin.flush()
        packets = {item["id"]: item for item in (self.read() for _ in commands)}
        self.assertEqual(packets["a"]["error"]["code"], "cancelled")
        self.assertTrue(packets["b"]["result"]["waiting"])
        self.assertTrue(packets["c"]["result"]["cancelled"])
        self.assertEqual(packets["d"]["result"], {"waiting": True, "events": []})
        self.proc.stdin.write(b'{"id":"pending","method":"wait","params":{"timeout":30}}\n')
        self.proc.stdin.close()
        self.assertEqual(self.read()["error"]["code"], "cancelled")
        self.assertEqual(self.proc.wait(timeout=8), 0)
