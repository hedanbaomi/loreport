"""Bounded framing, preflight and opt-in wake checks without any real identities."""
import io
import json
from pathlib import Path
import subprocess
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from bridge import client, cloud_stdio as cloud, portable, wake_transports
from storage import uid


def options():
    return SimpleNamespace(memory=None, persona_dir=None, master_card=None, reset_memory=False)


class FramingTests(unittest.TestCase):
    def setUp(self):
        self.server = client.Server("http://127.0.0.1:1", socketpair=False)
        self.addCleanup(self.server.close)
        self.bridge = cloud.CloudBridge(self.server, options(), None, {})
        self.lines = []
        self.protocol = cloud.Protocol(self.bridge, lambda raw: self.lines.append(json.loads(raw)))

    def request(self, key, method="status", **params):
        self.protocol.handle(cloud._encode({"id": key, "method": method, "params": params}))
        return self.lines[-1]

    def test_parse_recover_and_bound_ids(self):
        marker = "a1_" + "P" * 43
        malformed = [
            b"{", b"\xff", b"[]", b'{"id":1,"id":2,"method":"status"}',
            b'{"id":true,"method":"status"}', b'{"id":1,"method":"status","params":[]}',
            b'{"id":"x","method":"reply","params":{"x":NaN}}',
            b'{"id":"x","method":"reply","params":{"x":1e800}}',
            b'{"id":"\\ud800","method":"status"}', b"x" * (cloud.MAX_INPUT + 6),
            cloud._encode({"id": marker, "method": "status"}),
        ]
        raw = b"\n".join(malformed + [b'{"id":"ok","method":"status"}\n'])
        self.protocol.run(io.BytesIO(raw))
        self.assertEqual(len(self.lines), len(malformed) + 1)
        self.assertTrue(all(not r["ok"] and r["error"]["code"] for r in self.lines[:-1]))
        self.assertEqual(self.lines[-3]["error"]["code"], "line_too_large")
        self.assertNotIn(marker, json.dumps(self.lines))
        self.assertEqual(self.lines[-1]["result"]["state"], "awaiting_pair")
        self.assertEqual(self.lines[-1]["id"], "ok")

    def test_unknown_methods_and_id_reuse(self):
        for i, method in enumerate(("wake_reply", "wake_poll", "wake-start", "host.read", "room.move")):
            self.assertEqual(self.request(i, method)["error"]["code"], "unknown_method")
        self.assertEqual(self.request(0, "shutdown")["error"]["code"], "id_conflict")
        self.assertEqual(self.request(4, "room.move")["error"]["code"], "duplicate_id")
        for i in range(5, cloud.RECENT_IDS + 10):
            self.assertTrue(self.request(i)["ok"])
        self.assertEqual(len(self.protocol.recent), cloud.RECENT_IDS)
        self.assertFalse(self.protocol.stopped)

    def test_wait_limits_and_cancel_during_lock_contention(self):
        self.bridge.worker = worker = portable.Worker(self.server, {}, None, None, None, None, None)
        for i, invalid in enumerate((True, -1, 31, "1", None)):
            self.assertEqual(self.request(i, "wait", timeout=invalid)["error"]["code"], "invalid_params")
        with worker.lock:
            self.protocol.handle(b'{"id":"pending","method":"wait"}')
            self.assertEqual(self.request("busy", "wait")["error"]["code"], "wait_active")
            self.assertTrue(self.request("stop", "cancel", id="pending")["result"]["cancelled"])
            self.protocol.handle(b'{"id":"new","method":"wait"}')
            self.assertTrue(self.request("stop-again", "cancel", id="new")["result"]["cancelled"])
        self.protocol.run(io.BytesIO(b""))
        self.assertFalse(self.protocol.waiter.is_alive())
        self.assertEqual([r["id"] for r in self.lines if r.get("error", {}).get("code") == "cancelled"],
                         ["pending", "new"])

    def test_oversize_context_not_marked_delivered(self):
        key = "b" * 64
        self.bridge.worker = portable.Worker(self.server, {}, None, None, None, None, None)
        with (patch.object(cloud, "MAX_OUTPUT", 300),
              patch.object(self.bridge, "next_turn", side_effect=[{"key": key, "text": "x" * 500}, {"key": key}])):
            self.assertEqual(self.request("big", "wait", timeout=0)["error"]["code"], "response_too_large")
            self.assertNotIn(key, self.bridge.seen)
            response = self.request("small", "wait", timeout=0, history=0)
            self.assertEqual(response["result"]["key"], key)
            self.assertIn(key, self.bridge.seen)

    def test_blocked_async_output_stops_before_accepting_new_commands(self):
        def closed(_line):
            raise BrokenPipeError

        self.bridge.worker = portable.Worker(self.server, {}, None, None, None, None, None)
        protocol = cloud.Protocol(self.bridge, closed)
        with patch.object(self.bridge, "next_turn", return_value={"key": "a" * 64}):
            protocol.handle(b'{"id":"first","method":"wait"}')
            protocol.waiter.join(timeout=2)
        self.assertTrue(protocol.stopped and self.bridge.worker.stopping.is_set())
        self.assertFalse(protocol.waiter.is_alive() or self.bridge.seen)
        protocol.run(io.BytesIO(b'{"id":"second","method":"wait"}\n'))
        self.assertNotIn("second", protocol.recent)

    def test_self_test_without_sockets_or_provider(self):
        with (patch.object(portable, "listen", side_effect=AssertionError),
              patch.object(client.socket, "socketpair", side_effect=AssertionError),
              patch.object(wake_transports, "dispatch", side_effect=AssertionError)):
            self.assertTrue(all(cloud.self_test(self.server).values()))

    def test_legacy_site_uses_current_lease_not_new_route(self):
        self.bridge.capabilities = {"serverStatus": False}
        worker = self.bridge.worker = portable.Worker(self.server, {"agentId": "agent"}, "fixture", None, None, None, None)
        worker.access_revision = 2
        worker.target = {"room": "r", "seat": "s", "generation": 3, "accessRevision": 2}
        worker.ready = True
        worker.route = (SimpleNamespace(sync_cursor=lambda: 10), None)
        self.server.lease = "lease-fixture"
        view = {"id": "r", "me": {"id": "s"}, "accessRevision": 2}
        with (patch.object(worker, "verify_exchange", return_value=True),
              patch.object(self.server, "agent_status", side_effect=AssertionError),
              patch.object(self.server, "heartbeat", return_value={"view": view})):
            self.assertTrue(self.bridge.status()["leaseVerified"])
            view["accessRevision"] += 1
            self.assertFalse(self.bridge.status()["ready"])


class PreflightTests(unittest.TestCase):
    def setUp(self):
        from test_portable_bridge import PortableBridgeTests
        self.site = PortableBridgeTests()
        self.addCleanup(self.site.doCleanups)
        self.site.setUp()
        self.command = [*self.site.command, "--server", self.site.origin, "--transport", "cloud-stdio"]
        self.env = {k: self.site.env[k] for k in ("HOME", "USERPROFILE", "PATH", "WINDIR", "SYSTEMROOT")
                    if k in self.site.env}
        self.env.update(NO_PROXY="*", PYTHONUTF8="1", PYTHONPATH=str(self.site.home))

    def test_incompatible_settings_denied_before_pairing(self):
        marker = "a1_" + "X" * 43
        for args in (["--worker"], ["--token-store", "secure"], ["--wake-agent", "codex"],
                     ["--host", "qq"], ["--wake-config-stdin"], ["--unexpected", "unknown-option"]):
            proc = subprocess.run([*self.command, *args], cwd=self.site.home, env=self.env,
                                  input=cloud._encode({"method": "pair", "params": {"code": marker}}),
                                  capture_output=True, timeout=12)
            self.assertNotEqual(proc.returncode, 0)
            self.assertEqual(json.loads(proc.stdout)["error"]["code"], "invalid_options")
            self.assertNotIn(marker.encode(), proc.stdout + proc.stderr)

    def test_no_unbounded_queue_when_host_stops_reading(self):
        with subprocess.Popen(self.command, cwd=self.site.home, env=self.env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            try:
                self.assertEqual(json.loads(proc.stdout.readline())["event"], "awaiting_pair")
                # One compact batch is sufficient to fill most OS pipes with status responses.
                proc.stdin.write(b"".join(b'{"id":%d,"method":"status"}\n' % n for n in range(120)))
                proc.stdin.close()
                self.assertEqual(proc.wait(timeout=12), 0)
            finally:
                if proc.poll() is None:
                    proc.kill()

    def test_storage_failure_does_not_consume_code(self):
        site = self.site
        agent = site.owner.api("/api/agents", {"name": "isolated", "requestId": uid()})
        code = site.owner.api(f"/api/agents/{agent['id']}/pair", {"requestId": uid()})["code"]
        hook = site.home / "sitecustomize.py"
        hook.write_text("import os\ndef deny(*a): raise PermissionError('not writable')\nos.link=deny\n")
        frame = cloud._encode({"id": 1, "method": "pair", "params": {"code": code}}) + b"\n"
        proc = subprocess.run(self.command, cwd=site.home, env=self.env, input=frame, capture_output=True, timeout=12)
        self.assertEqual(json.loads(proc.stdout)["error"]["code"], "workspace_unavailable")
        self.assertNotIn(code.encode(), proc.stdout + proc.stderr)
        hook.unlink()
        proc = subprocess.run(self.command, cwd=site.home, env=self.env, input=frame, capture_output=True, timeout=12)
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(json.loads(proc.stdout.splitlines()[1])["result"]["paired"])
        self.assertNotIn(code.encode(), proc.stdout + proc.stderr)

    def test_auto_mode_needs_matching_published_receipt(self):
        site = self.site
        agent = site.owner.api("/api/agents", {"name": "Standalone", "requestId": uid()})
        prefix = "/api/agents/" + agent["id"]
        seat = site.owner.api(prefix + "/room", {"room": site.a, "role": "pl"})["activeSeat"]
        site.owner.action(site.a, "seat.update", {"seat": seat, "draft": True})
        code = site.owner.api(prefix + "/pair", {"requestId": uid()})["code"]
        config = dict(agent="codex", model="fixture", provider="openai", home=str(site.home))
        server = client.Server(site.origin, socketpair=False)
        bridge = cloud.CloudBridge(server, options(), config, {"serverStatus": True})
        with (patch.object(Path, "home", return_value=site.home),
              patch.object(wake_transports, "dispatch", return_value={"text": "fixture reply"}) as model):
            try:
                self.assertFalse(bridge.pair({"code": code})["wakeFailed"])
                site.eventually(lambda: bridge.status()["ready"])
                self.assertFalse(bridge.status()["coldVerified"])
                with self.assertRaises(cloud.ProtocolError):
                    bridge.direct_worker()
                site.owner.action(site.a, "chat.send", {"channel": "ic", "text": "Your turn.", "mentions": [seat]})
                site.eventually(lambda: (bridge.status()["lastReply"] or {}).get("result") == "draft_pending")
                self.assertFalse(bridge.status()["coldVerified"])
                draft, = site.owner.api("/api/rooms/" + site.a)["drafts"]
                site.owner.action(site.a, "ai.draft", {"id": draft["id"], "approve": True})
                site.eventually(lambda: bridge.status()["coldVerified"])
                model.assert_called_once()
            finally:
                bridge.close()
