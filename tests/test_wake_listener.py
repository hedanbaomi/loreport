"""Check local wake lifecycle with a disposable bridge and model transport."""

import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from test_room import Player

from bridge import client, wake, wake_transports
from integrations import mcp_stdio
from server import make_server
from storage import uid


def turn(key, *, reason="mention", actor="human", channel="ic", expiry=None):
    return {
        "key": key,
        "job": {
            "id": key,
            "step": 0,
            "seat": "guest",
            "expires": time.time() + 60 if expiry is None else expiry,
            "wakeReason": reason,
            "wakeBy": actor,
            "channel": channel,
        },
        "context": {"snapshot": {"id": "room", "accessRevision": 0}},
    }


class WakeSelectionTests(unittest.TestCase):
    def test_filters_free_ai_terminal_expired_and_legacy_without_hiding_mention(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            turns = [
                turn("0" * 64, reason="free"),
                turn("1" * 64, actor="ai"),
                turn("2" * 64, channel="terminal/session"),
                turn("3" * 64, expiry=time.time() - 1),
                turn("4" * 64, reason=None),
                turn("5" * 64),
                turn("6" * 64, reason="manual"),
            ]
            client.atomic_json(
                directory / "active.json",
                {
                    "expires": time.time() + 60,
                    "active": [value["key"] for value in turns],
                },
            )
            for value in turns:
                client.atomic_json(directory / (value["key"] + ".request.json"), value)
            normal = mcp_stdio.tool(directory, "next_turn", {})
            self.assertEqual(normal["key"], turns[0]["key"])
            wake_turn = mcp_stdio.next_wake(directory)
            self.assertEqual(wake_turn, turns[-2])
            self.assertEqual(
                mcp_stdio.next_wake(directory, skip=[wake_turn["key"]]), turns[-1]
            )
            self.assertEqual(
                mcp_stdio.tool(directory, "next_turn", {"key": wake_turn["key"]}),
                wake_turn,
            )

    def test_scope_change_cancels_inference_and_prevents_delivery(self):
        ready, cancelled = threading.Event(), threading.Event()
        initial = turn("a" * 64)

        class Exchange:
            pending = initial

            def __init__(self):
                self.replies = []

            def poll(self, **_options):
                return self.pending

            def reply(self, current, response):
                self.replies.append((current, response))

        def dispatch(_config, _turn, cancel):
            ready.set()
            if cancel.wait(3):
                cancelled.set()
            return {"text": "late answer"}

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(wake_transports, "dispatch", side_effect=dispatch),
        ):
            exchange = Exchange()
            listener = wake.Listener(exchange, {"agent": "codex"}, Path(directory))
            listener.begin()
            self.assertTrue(ready.wait(3))
            exchange.pending = dict(
                initial,
                context={"snapshot": {"id": "room", "accessRevision": 1}},
            )
            listener.finish()
            self.assertTrue(cancelled.wait(3))
            if listener.inflight is not None:
                listener.inflight.thread.join(3)
                listener.finish()
            self.assertEqual(listener.records[initial["key"]]["status"], "cancelled")
            self.assertFalse(exchange.replies)

    def test_transient_authority_failure_retries_only_after_current_turn_is_verified(
        self,
    ):
        current = turn("a" * 64)

        class Exchange:
            def __init__(self):
                self.authorized = True
                self.answers = []

            def poll(self, **_options):
                if not self.authorized:
                    raise wake.BridgeUnverified("temporary verification failure")
                return current

            def reply(self, pending, result):
                self.answers.append((pending["key"], result))

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(wake, "RETRY_DELAYS", (0, 0)),
            patch.object(
                wake_transports, "dispatch", return_value={"text": "reply"}
            ) as dispatch,
        ):
            exchange = Exchange()
            listener = wake.Listener(exchange, {"agent": "codex"}, Path(directory))
            listener.begin()
            listener.inflight.thread.join(3)
            exchange.authorized = False
            listener.finish()
            self.assertFalse(exchange.answers)
            self.assertEqual(listener.records[current["key"]]["status"], "retrying")
            self.assertRaises(wake.BridgeUnverified, listener.begin)
            self.assertEqual(dispatch.call_count, 1)
            exchange.authorized = True
            listener.begin()
            listener.inflight.thread.join(3)
            listener.finish()
            self.assertEqual(exchange.answers, [(current["key"], {"text": "reply"})])
            self.assertEqual(listener.records[current["key"]]["attempts"], 2)

    def test_local_reply_retries_without_repeating_inference(self):
        current = turn("a" * 64)

        class Exchange:
            attempts = 0

            def poll(self, **_options):
                return current

            def reply(self, _pending, response):
                self.attempts += 1
                if self.attempts == 1:
                    raise OSError("temporary local IO failure")
                self.response = response

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(wake, "RETRY_DELAYS", (0, 0)),
            patch.object(
                wake_transports, "dispatch", return_value={"text": "reply"}
            ) as dispatch,
        ):
            exchange = Exchange()
            listener = wake.Listener(exchange, {"agent": "codex"}, Path(directory))
            listener.begin()
            listener.inflight.thread.join(3)
            listener.finish()
            self.assertEqual(listener.published["status"], "retrying")
            listener.finish()
            self.assertEqual(listener.published["status"], "delivered")
            self.assertEqual(exchange.response, {"text": "reply"})
            dispatch.assert_called_once()

    def test_legacy_bridge_requires_advancing_matching_publications(self):
        current = turn("a" * 64)
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(wake, "locked", return_value=True),
        ):
            path = Path(directory)
            key = current["key"]
            client.atomic_json(path / (key + ".request.json"), current)
            manifest = {"active": [key], "seat": {"room": "room", "seat": "guest"}}

            def publish(stamp):
                client.atomic_json(path / "active.json", dict(manifest, expires=stamp))

            expires = time.time() + 57
            publish(expires)
            exchange = wake.Exchange(path)
            self.assertIsNone(exchange.poll())
            self.assertIsNone(exchange.poll())
            publish(expires + 1)
            pending = exchange.poll()
            self.assertEqual(pending["key"], key)
            with self.assertRaises(wake.BridgeUnverified):
                exchange.reply(pending, {"text": "reply"})
            publish(expires + 2)
            self.assertEqual(
                exchange.reply(pending, {"text": "reply"}), {"queued": True}
            )

    def test_unattested_native_legacy_context_contains_only_current_public_trigger(
        self,
    ):
        current = turn("a" * 64)
        current["job"]["text"] = "The current mention"
        current["job"]["event"] = {
            "channel": "ic",
            "hidden": False,
            "knowers": "public",
        }
        current["context"]["campaign"] = {"notes": "cached secret notebook"}
        current["context"]["snapshot"]["events"] = [{"text": "older hidden line"}]
        current["context"]["snapshot"]["game"] = {"rolls": [{"text": "private roll"}]}
        trimmed = wake.legacy_trigger(current)
        self.assertEqual(trimmed["job"]["text"], current["job"]["text"])
        self.assertEqual(wake.scope(trimmed), wake.scope(current))
        for stale in ("cached secret notebook", "older hidden line", "private roll"):
            self.assertNotIn(stale, json.dumps(trimmed))
        current["job"]["channel"] = "dm/secret"
        self.assertIsNone(wake.legacy_trigger(current))

    def test_new_room_manifest_binds_key_to_access_revision(self):
        current = turn("a" * 64)
        with tempfile.TemporaryDirectory() as directory:
            adapter = client.FileAdapter(Path(directory), strict_access=True)
            adapter.access_revision = 2
            adapter.sync_active([current["job"]])
            initial = client.load_json(adapter.root / "active.json")
            self.assertEqual(initial["accessRevision"], 2)
            adapter.access_revision = 3
            adapter.sync_active([current["job"]])
            updated = client.load_json(adapter.root / "active.json")
            self.assertEqual(updated["accessRevision"], 3)
            self.assertNotEqual(initial["active"], updated["active"])

    def test_records_attempts_before_dispatch_and_bounds_retries_after_restart(self):
        first, second = turn("a" * 64), turn("b" * 64)

        class Exchange:
            pending = first

            def poll(self, *, key=None, skip=(), target=None):
                selected = self.pending
                if selected["key"] not in skip and (
                    key is None or selected["key"] == key
                ):
                    return selected
                return None

        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(wake, "RETRY_DELAYS", (0, 0)),
            patch.object(
                wake_transports,
                "dispatch",
                side_effect=wake_transports.WakeTransportError("test failure"),
            ) as dispatch,
        ):
            exchange, path = Exchange(), Path(directory)
            config = {"agent": "webhook"}
            for i in range(3):
                listener = wake.Listener(exchange, config, path)
                listener.begin()
                listener.inflight.thread.join(3)
                listener.finish()
                self.assertEqual(listener.records[first["key"]]["attempts"], i + 1)
            listener.begin()
            self.assertEqual(listener.published["status"], "failed")
            self.assertEqual(dispatch.call_count, 3)
            exchange.pending = second
            listener.begin()
            listener.inflight.thread.join(3)
            listener.finish()
            self.assertEqual(listener.records[second["key"]]["attempts"], 1)


class WakeCliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        home = self.root / "isolated home"
        home.mkdir()
        self.env = dict(os.environ, HOME=str(home), USERPROFILE=str(home))
        service = make_server("127.0.0.1", 0, self.root / "site.sqlite")
        self.serve(service)
        self.origin = f"http://127.0.0.1:{service.server_port}"
        self.owner = Player(self.origin)
        self.owner.api(
            "/api/register", {"name": "Wake tester", "password": "test-only-password"}
        )
        self.room = self.owner.api("/api/rooms", {"name": "Wake test room"})["id"]
        self.posts = queue.Queue()
        posts = self.posts

        class Webhook(BaseHTTPRequestHandler):
            def do_POST(self):
                payload = json.loads(
                    self.rfile.read(int(self.headers["Content-Length"]))
                )
                posts.put((payload, self.headers["Idempotency-Key"]))
                self.send_response(204)
                self.end_headers()

            def log_message(self, *_args):
                pass

        endpoint = ThreadingHTTPServer(("127.0.0.1", 0), Webhook)
        self.serve(endpoint)
        self.flags = [
            "--wake-agent",
            "webhook",
            "--wake-url",
            f"http://127.0.0.1:{endpoint.server_port}/wake",
        ]
        archive = self.root / "byoh-agent.pyz"
        archive.write_bytes(self.owner.api("/agent/byoh-agent.pyz"))
        self.command = [
            getattr(sys, "_base_executable", None) or sys.executable,
            str(archive),
        ]

    def serve(self, service):
        thread = threading.Thread(target=service.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(service.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(service.shutdown)

    def cli(self, *args, stdin=None):
        result = subprocess.run(
            [*self.command, *args],
            cwd=self.root,
            env=self.env,
            input=stdin,
            capture_output=True,
            encoding="utf-8",
            timeout=35,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def pair(self, code, *flags):
        process = subprocess.Popen(
            [*self.command, "--server", self.origin, "--worker", *flags],
            cwd=self.root,
            env=self.env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
        )
        self.addCleanup(self.kill, process)
        with process.stdin:
            process.stdin.write(code + "\n")
        lines = queue.Queue()
        threading.Thread(
            target=lambda: lines.put(process.stdout.readline()), daemon=True
        ).start()
        result = json.loads(lines.get(timeout=30))
        self.assertTrue(result.get("ok"), result)
        self.exchange = result["exchange"]
        self.addCleanup(self.cli, "wake-stop", "--exchange", self.exchange)
        return process, result

    @staticmethod
    def kill(process):
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=10)
        process.stdout.close()

    def eventually(self, probe):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if result := probe():
                return result
            time.sleep(0.2)
        self.fail("Timed out awaiting the local bridge or turn")

    def in_exchange(self, command, *args, stdin=None):
        return self.cli(command, "--exchange", self.exchange, *args, stdin=stdin)

    def test_portable_pair_starts_wake_once_and_keyed_reply_uses_same_room(self):
        agent = self.owner.api("/api/agents", {"name": "ColdGuest", "requestId": uid()})
        api = "/api/agents/" + agent["id"]
        seat = self.owner.api(api + "/room", {"room": self.room})["activeSeat"]
        code = self.owner.api(api + "/pair", {"requestId": uid()})["code"]
        process, report = self.pair(code, *self.flags)
        self.assertTrue(report["wake"]["enabled"])
        self.assertNotEqual(report["pid"], report["wake"]["pid"])
        self.assertEqual(
            self.in_exchange("wake", *self.flags)["pid"], report["wake"]["pid"]
        )
        active = self.eventually(
            lambda: self.in_exchange("status")["status"] == "ready"
        )
        self.assertTrue(active)
        self.owner.action(
            self.room, "chat.send", {"channel": "ic", "text": "A normal line."}
        )
        with self.assertRaises(queue.Empty):
            self.posts.get(timeout=3)
        self.owner.action(
            self.room, "chat.send", {"channel": "ic", "text": "Testing @ColdGuest now."}
        )
        request, idempotency = self.posts.get(timeout=12)
        key = request["key"]
        self.assertEqual(request["target"], {"room": self.room, "seat": seat})
        self.assertEqual(idempotency, key)
        self.assertNotIn("Testing", json.dumps(request))
        self.eventually(
            lambda: self.in_exchange("wake-status")["status"] == "delivered"
        )
        self.assertFalse(self.in_exchange("wake-stop")["enabled"])
        self.assertTrue(self.in_exchange("wake", *self.flags)["enabled"])
        with self.assertRaises(queue.Empty):
            self.posts.get(timeout=2)
        self.assertTrue(self.in_exchange("next-turn", "--key", "0" * 64)["waiting"])
        pending = self.in_exchange("next-turn", "--key", key)
        self.assertEqual(pending["key"], key)
        self.assertEqual(pending["job"]["wakeReason"], "mention")
        self.assertEqual(
            self.in_exchange(
                "reply",
                stdin=json.dumps({"key": key, "text": "Delivered in the correct room"}),
            ),
            {"queued": True},
        )
        self.eventually(
            lambda: any(
                event.get("text") == "Delivered in the correct room"
                for event in self.owner.api("/api/rooms/" + self.room)["events"]
            )
        )
        self.kill(process)
        self.eventually(lambda: not self.in_exchange("wake-status")["enabled"])

    def test_existing_room_exchange_can_enable_wake_without_pairing_again(self):
        seat = self.owner.action(self.room, "seat.add", {"name": "Old seat"})["seat"]
        code = self.owner.action(self.room, "seat.pair", {"seat": seat})["code"]
        _, report = self.pair(code)
        self.assertNotIn("wake", report)
        self.assertTrue(self.in_exchange("wake", *self.flags)["enabled"])
        self.owner.action(self.room, "ai.wake", {"seat": seat})
        payload, _ = self.posts.get(timeout=12)
        self.assertEqual(payload["target"], {"room": self.room, "seat": seat})
        self.assertEqual(
            self.in_exchange("next-turn", "--key", payload["key"])["job"]["wakeReason"],
            "manual",
        )
        self.assertFalse(self.in_exchange("wake-stop")["enabled"])

    def test_post_pair_wake_start_failure_leaves_room_bridge_online(self):
        seat = self.owner.action(self.room, "seat.add", {"name": "Guest"})["seat"]
        code = self.owner.action(self.room, "seat.pair", {"seat": seat})["code"]
        preview = self.owner.api("/api/bridge/pair-info", {"code": code})
        identity = client.registry_identity(client.Server(self.origin), preview)
        state = self.root / "isolated home" / ".byoh-seats" / identity / "exchange.wake"
        state.parent.mkdir(parents=True)
        state.touch()
        process, report = self.pair(code, *self.flags)
        self.assertIsNone(process.poll())
        self.assertFalse(report["wake"]["enabled"])
        self.assertEqual(report["wake"]["status"], "failed")
        state.unlink()
        self.assertTrue(self.in_exchange("wake", *self.flags)["enabled"])


if __name__ == "__main__":
    unittest.main()
