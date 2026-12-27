"""Exercise the downloaded foreground process while individual requests stop responding."""

import asyncio
import json
import os
from pathlib import Path
import queue
import subprocess
import threading
import time
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from bridge import client, cloud_stdio, network, portable
import server


@contextmanager
def stall(path):
    arrived, release = threading.Event(), threading.Event()
    dispatch = server.Handler.dispatch

    async def suspended(handler):
        if handler.path == path:
            arrived.set()
            while not release.is_set():
                await asyncio.sleep(0.01)
        return await dispatch(handler)

    with patch.object(server.Handler, "dispatch", suspended):
        try:
            yield arrived
        finally:
            release.set()


class ControlTests(unittest.TestCase):
    def web_command(self):
        from test_cloud_stdio_live import NO_LISTENERS
        from test_portable_bridge import PortableBridgeTests
        from storage import uid

        site = PortableBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        agent = site.owner.api("/api/agents", {"name": "Isolated", "requestId": uid()})
        (site.home / "sitecustomize.py").write_text(NO_LISTENERS, encoding="utf8")
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "PATH") if k in os.environ}
        env.update(HOME=str(site.home), USERPROFILE=str(site.home), PYTHONPATH=str(site.home), NO_PROXY="*")
        cmd = [*site.command, "--transport", "cloud-stdio", "--server", site.origin,
               "--pair-mode", "web", "--agent-id", agent["id"], "--foreground"]
        return site, env, cmd

    def test_shutdown_and_eof_while_preflight_or_web_start_waits_for_response(self):
        from test_cloud_stdio_live import CloudStdioLiveTests

        site, env, cmd = self.web_command()
        for path in ("/agent/manifest.json", "/api/bridge/web-pair/start"):
            for eof in (False, True):
                with self.subTest(path=path, eof=eof), stall(path) as started:
                    child = subprocess.Popen(cmd, cwd=site.home, env=env, stdin=subprocess.PIPE,
                                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    self.addCleanup(CloudStdioLiveTests.close, child)
                    self.assertTrue(started.wait(8))
                    if not eof:
                        child.stdin.write(b'{"id":1,"method":"shutdown"}\n')
                        child.stdin.flush()
                    else:
                        child.stdin.close()
                    self.assertEqual(child.wait(timeout=4), 0)
                    lines = child.stdout.readlines()
                    self.assertEqual(len(lines), 0 if eof else 1)
                    if not eof:
                        self.assertTrue(json.loads(lines[0])["result"]["stopping"])
                    self.assertFalse(child.stderr.read())

            if path == "/agent/manifest.json":
                self.assertFalse(site.owner.api("/api/agents/web-pairings")["requests"])

    def test_preflight_backlog_cannot_hide_shutdown_or_start_a_grant(self):
        from test_cloud_stdio_live import CloudStdioLiveTests

        site, env, cmd = self.web_command()
        for count in (4, 5):
            with self.subTest(count=count), stall("/agent/manifest.json") as started:
                child = subprocess.Popen(cmd, cwd=site.home, env=env, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                self.addCleanup(CloudStdioLiveTests.close, child)
                self.assertTrue(started.wait(8))
                child.stdin.write(b"".join(b'{"id":%d,"method":"status"}\n' % i for i in range(count))
                                  + b'{"id":9,"method":"shutdown"}\n')
                child.stdin.close()
                self.assertEqual(child.wait(timeout=4), int(count > 4))
                response = json.loads(child.stdout.read())
                if count == 4:
                    self.assertEqual(response, {"id": 9, "ok": True, "result": {"stopping": True}})
                else:
                    self.assertEqual(response["error"]["code"], "preflight_queue_full")
                self.assertFalse(child.stderr.read())
                self.assertFalse(site.owner.api("/api/agents/web-pairings")["requests"])

    def test_prefed_frames_survive_slow_preflight_in_order(self):
        from test_cloud_stdio_live import CloudStdioLiveTests

        site, env, cmd = self.web_command()
        lines = queue.Queue()

        def drain():
            for line in child.stdout:
                lines.put(json.loads(line))

        with stall("/agent/manifest.json") as started:
            child = subprocess.Popen(cmd[:cmd.index("--pair-mode")], cwd=site.home, env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.addCleanup(CloudStdioLiveTests.close, child)
            self.assertTrue(started.wait(8))
            threading.Thread(target=drain, daemon=True).start()
            child.stdin.write(b'{"id":1,"method":"status"}\n{"id":2,"method":"shut')
            child.stdin.flush()
            with self.assertRaises(queue.Empty):
                lines.get(timeout=0.15)
        self.assertEqual(lines.get(timeout=6)["event"], "awaiting_pair")
        self.assertEqual(lines.get(timeout=3)["id"], 1)
        child.stdin.write(b'down"}\n')
        child.stdin.flush()
        self.assertEqual(child.wait(timeout=4), 0)
        self.assertTrue(lines.get(timeout=2)["result"]["stopping"])
        self.assertFalse(child.stderr.read())

    def test_cancel_while_approval_poll_is_in_flight(self):
        from test_web_pairing_live import WebPairingLiveTests

        live = WebPairingLiveTests()
        self.addCleanup(live.doCleanups)
        live.setUp()
        with stall("/api/bridge/web-pair/poll") as started:
            live.start()
            self.assertTrue(started.wait(6))
            now = time.monotonic()
            self.assertTrue(live.call("cancel")["cancelled"])
            self.assertEqual(live.read()["event"], "cancelled")
            self.assertLess(time.monotonic() - now, 3)
            self.assertFalse(live.call("status")["paired"])
            live.finish()

    def test_status_call_cannot_block_wait_cancel_or_shutdown(self):
        from test_cloud_stdio_live import CloudStdioLiveTests
        from room import LOUNGE

        live = CloudStdioLiveTests()
        self.addCleanup(live.doCleanups)
        live.setUp()
        live.call("pair", code=live.code())
        live.ready(LOUNGE)

        def post(i, method, **params):
            live.proc.stdin.write(json.dumps(dict(id=i, method=method, params=params)).encode() + b"\n")
            live.proc.stdin.flush()

        with stall("/api/bridge/agent-status") as started:
            post(1, "wait", timeout=30)
            post(2, "status")
            self.assertTrue(started.wait(6))
            then = time.monotonic()
            post(3, "cancel", id=1)
            post(4, "status")
            answers = {item["id"]: item for item in [live.read() for _ in range(3)]}
            self.assertEqual(answers[1]["error"]["code"], "cancelled")
            self.assertTrue(answers[3]["result"]["cancelled"])
            self.assertTrue(answers[4]["result"]["commandPending"])
            self.assertFalse(answers[4]["result"]["waiting"] or answers[4]["result"]["leaseVerified"])
            self.assertLess(time.monotonic() - then, 2)
            post(5, "shutdown")
            self.assertTrue(live.read()["result"]["stopping"])
            self.assertEqual(live.proc.wait(timeout=5), 0)
            self.assertFalse(live.proc.stderr.read())

    def test_command_completion_uses_current_waiting_state_and_bounded_ids(self):
        site = client.Server("http://127.0.0.1:1", socketpair=False, network_profile=network.Profile())
        self.addCleanup(site.close)
        bridge = cloud_stdio.CloudBridge(site, object(), None, {})
        bridge.worker = portable.Worker(site, {}, "fixture", None, None, None, None)
        lines = queue.Queue()
        protocol = cloud_stdio.Protocol(bridge, lambda line: lines.put(json.loads(line)), lambda: True)
        self.addCleanup(protocol.stop)

        def request(i, method, **params):
            protocol.handle(cloud_stdio._encode(dict(id=i, method=method, params=params)))

        started, release = threading.Event(), threading.Event()

        def blocked(*args):
            started.set()
            release.wait(5)
            return {"queued": True}

        with patch.object(bridge, "status", side_effect=blocked):
            request("wait", "wait", timeout=5)
            request("slow", "status")
            self.assertTrue(started.wait(2))
            request("cancel", "cancel", id="wait")
            release.set()
            protocol.command.join(timeout=3)
            answers = {m["id"]: m for m in [lines.get(timeout=2) for _ in range(3)]}
            self.assertFalse(answers["slow"]["result"]["waiting"])
        for j in range(2):
            started.clear()
            release.clear()
            with patch.object(bridge, "tool", side_effect=blocked):
                request(f"reply{j}", "reply")
                self.assertTrue(started.wait(2))
                for i in range(cloud_stdio.RECENT_IDS + 2):
                    request(f"{j}-{i}", "status")
                release.set()
                protocol.command.join(timeout=3)
            self.assertLessEqual(len(protocol.recent), cloud_stdio.RECENT_IDS)
            self.assertTrue(protocol.recent[f"reply{j}"][1])

    def test_keepalive_independent_from_slow_lease_worker(self):
        site = client.Server("http://127.0.0.1:1", socketpair=False, network_profile=network.Profile())
        self.addCleanup(site.close)
        site.lease = "fixture"
        bridge = cloud_stdio.CloudBridge(site, object(), None, {})
        worker = bridge.worker = portable.Worker(site, {}, "fixture", Path(), Path(), None, None)
        renewed = threading.Event()
        observations = []

        def ping(*args, **kwargs):
            observations.append(kwargs["timeout"])
            if len(observations) == 1:
                raise client.HTTPFailure(401)
            renewed.set()
            return {"cursor": 1}

        def slow_sync(*args):
            with worker.lock:
                self.assertTrue(worker.wakeup.wait(2))
                self.assertTrue(renewed.wait(2))

        with (patch.object(client, "HEARTBEAT_INTERVAL", 0.03),
              patch.object(site, "heartbeat", side_effect=ping),
              patch.object(portable, "synchronize", side_effect=slow_sync)):
            bridge._run()
        self.assertFalse(bridge.failed)
        self.assertEqual(observations[:2], [10, 10])
