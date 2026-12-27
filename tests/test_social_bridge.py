"""Offline device DM tests. No user profile or real inference endpoint."""
import json
import socket
import ssl
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from bridge import client, dsh, network, portable, social, wake, wake_transports as transport


def job(name="A"):
    return dict(id="a" * 24, claim="opaque-secret", agentName="Agent", senderName=name,
                history=[dict(role="user", text=name + " prior", key="private"),
                         dict(role="assistant", text="hello")], text=name + " latest",
                context={"game": "private"}, persona="private", session="private")


class SocialBridge(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.server = Mock()
        self.worker = portable.Worker(self.server, {}, "at1_test", self.root, self.root, None, None)
        self.listener = SimpleNamespace(config={"agent": "codex", "home": str(self.root)},
                                        inflight=None, stop_event=threading.Event(), published=None,
                                        model_lock=threading.RLock(), social_busy=False)
        self.consumer = social.Consumer(self.worker, self.listener)

    def test_only_device_bearer_never_room_lease(self):
        server = client.Server("http://127.0.0.1:1")
        self.addCleanup(server.close)
        server.lease = "private"
        with patch.object(client, "request_json") as request:
            for payload in (None, {"id": "a" * 24, "claim": "opaque", "text": "hi"}):
                server.agent_dm("at1_test", payload)
                args, kwargs = request.call_args
                self.assertEqual(args, (server.base + "/api/bridge/agent-dm" +
                                        ("-reply" if payload else ""), payload or {}))
                self.assertEqual(kwargs["token"], "at1_test")
                self.assertFalse(kwargs["retry_stale"])
                self.assertNotIn("private", str(kwargs))

    def test_codex_subprocess_separate_contacts_no_resume_no_tools(self):
        # Fake CLI runs in the real cancellable process group, reading only stdin.
        script = self.root / "cli.py"
        script.write_text("""
import json, pathlib, sys
args = sys.argv[1:]
assert '--ephemeral' in args and 'resume' not in args
assert 'mcp_servers={}' in args and '--ignore-user-config' in args
assert '--ignore-rules' in args and 'read-only' in args
assert 'shell_tool' in args and 'code_mode_host' in args and 'memories' in args
assert not list(pathlib.Path.cwd().iterdir())
body = json.loads(sys.stdin.buffer.read())
assert set(body) == {'agentName', 'senderName', 'text', 'history'}
name = body['senderName']
assert body['history'] == [{'role':'user','text':name+' prior'}, {'role':'assistant','text':'hello'}]
assert body['text'] == name + ' latest'
inst = next(s for s in args if s.startswith('model_instructions_file='))
instructions = pathlib.Path(json.loads(inst.split('=',1)[1])).read_text(encoding='utf8')
assert 'game.' not in instructions and 'persona' not in instructions
pathlib.Path(args[args.index('--output-last-message')+1]).write_text(json.dumps({'text':name+' reply'}))
print(json.dumps({'type':'turn.completed'}))
""", encoding="utf8")
        with patch.object(transport, "_find_codex", return_value="offline"), \
             patch.object(transport, "_codex_argv", return_value=[sys.executable, str(script)]):
            for name in ("A", "B"):
                self.assertEqual(social.infer(self.listener.config, job(name), threading.Event()), name + " reply")

    def test_dsh_new_session_and_workspace_no_mcp(self):
        config = dict(agent="dsh", home=str(self.root), node=sys.executable, entry=str(self.root / "bin.js"),
                      profile="acp", session="game-id", workspace=str(self.root), model="p/test")
        roots = []

        def enter(peer):
            self.assertIsNone(peer.config["session"])
            self.assertIsNone(peer.attachments_home)
            self.assertNotEqual(Path(peer.config["workspace"]), self.root)
            self.assertEqual(list(Path(peer.config["workspace"]).iterdir()), [])
            self.assertNotIn(peer.root, roots)
            roots.append(peer.root)
            peer.route, peer.effort = {}, None
            model = json.dumps(["p", "test"])
            options = {"sessionId": "new", "configOptions": [
                {"category": "model", "id": "model", "currentValue": model,
                 "options": [{"options": [{"value": model}]}]}
            ]}
            peer.call = Mock(side_effect=[options, options, '{"text":"hello"}'])
            return peer

        def close(peer, *exc):
            self.assertEqual(peer.call.call_args_list[0].args, ("session/new",))
            self.assertEqual(peer.call.call_args_list[0].kwargs["mcpServers"], [])
            raw = peer.call.call_args_list[-1].kwargs["prompt"][0]["text"]
            self.assertNotIn("private", raw)
            self.assertNotIn("opaque-secret", raw)
            self.assertNotIn("game-id", raw)

        with patch.object(dsh.ACP, "__enter__", enter), patch.object(dsh.ACP, "__exit__", close):
            for name in ("A", "B"):
                self.assertEqual(social.infer(config, job(name), threading.Event()), "hello")
        self.assertTrue(all(not p.parent.exists() for p in roots))

    def test_no_room_switch_and_uncertain_write_retries_identical_reply(self):
        self.worker.target = None
        post = self.server.agent_dm
        post.side_effect = [{"job": job()}, client.TransportError("lost"), client.HTTPFailure(502), {"ok": True}]

        def switch(*args):
            self.worker.target = {"room": "new"}
            self.worker.poll_epoch += 1
            return "done"

        with patch.object(social, "infer", side_effect=switch) as infer, \
             patch.object(self.consumer.stop, "wait"):
            self.consumer.poll()
        infer.assert_called_once()
        self.assertEqual(post.call_count, 4)
        for call in post.call_args_list[1:]:
            self.assertEqual(call.args, ("at1_test", {"id":"a"*24, "claim":"opaque-secret", "text":"done"}))

    def test_cloud_dns_recovery_reuses_generated_reply(self):
        self.server.network = network.Network(network.Profile())
        self.server.network.receipts = True
        reply = {"id": "a" * 24, "claim": "opaque", "text": "answer"}
        failure = client.TransportError("dns")
        failure.before_send = True
        failure.__cause__ = socket.gaierror(socket.EAI_AGAIN, "temporary")
        self.server.agent_dm.side_effect = [failure, {"ok": True}]
        with patch.object(social.time, "monotonic", return_value=0) as clock:
            def advance(seconds):
                clock.return_value += seconds

            with patch.object(self.consumer.stop, "wait", side_effect=advance):
                self.consumer.deliver(reply, float("inf"))
            self.assertTrue(1 <= clock.return_value <= 1.5)
        self.assertEqual(self.server.agent_dm.call_count, 2)
        for call in self.server.agent_dm.call_args_list:
            self.assertIs(call.args[1], reply)
        self.server.dm_receipt.assert_not_called()

    def test_cloud_unsent_backoff_respects_expiry_and_revocation(self):
        self.server.network = network.Network(network.Profile())
        failure = client.TransportError("busy")
        failure.before_send = True
        failure.stage = "proxyTunnel"
        failure.status = 503
        failure.retry_after = 15
        self.server.agent_dm.side_effect = failure
        with patch.object(self.consumer.stop, "wait") as wait:
            self.consumer.deliver({}, social.time.monotonic() + 10)
            wait.assert_not_called()
            wait.side_effect = lambda seconds: setattr(self.worker, "revoked", True)
            self.consumer.deliver({}, float("inf"))
            wait.assert_called_once()
        self.assertEqual(self.server.agent_dm.call_count, 2)

    def test_cloud_unsent_terminal_failure_never_retries_or_checks_receipt(self):
        self.server.network = network.Network(network.Profile())
        self.server.network.receipts = True
        for cause in (ssl.SSLCertVerificationError(), PermissionError(), OSError("Tunnel connection failed: 407")):
            failure = client.TransportError("denied")
            failure.before_send = True
            failure.stage = "proxyTunnel" if type(cause) is OSError else "tls"
            failure.__cause__ = cause
            self.server.agent_dm.side_effect = failure
            self.consumer.deliver({}, float("inf"))
            self.server.agent_dm.assert_called_once()
            self.server.agent_dm.reset_mock()
        self.server.dm_receipt.assert_not_called()

    def test_cloud_uncertain_response_only_queries_existing_dm(self):
        self.server.network = network.Network(network.Profile())
        self.server.network.receipts = True
        self.server.agent_dm.side_effect = client.TransportError("lost")
        reply = {"id": "a" * 24, "claim": "opaque", "text": "answer"}
        self.consumer.deliver(reply, float("inf"))
        self.server.agent_dm.assert_called_once_with("at1_test", reply)
        self.server.dm_receipt.assert_called_once_with("at1_test", reply)

    def test_stop_or_revoke_discards_inflight_result(self):
        for reason in ("stop", "revoke", "replace", "shutdown"):
            self.server.reset_mock()
            self.server.agent_dm.return_value = {"job": job()}

            def cancel(*args):
                if reason == "stop":
                    self.consumer.stop.set()
                elif reason == "revoke":
                    self.worker.revoked = True
                elif reason == "replace":
                    self.worker.token = "at1_other"
                else:
                    self.worker.stopping.set()
                self.assertTrue(args[-1].is_set())
                return "late"

            with patch.object(social, "infer", side_effect=cancel):
                self.consumer.poll()
            self.server.agent_dm.assert_called_once_with("at1_test")
            self.consumer.stop.clear()
            self.worker.revoked = False
            self.worker.token = "at1_test"
            self.worker.stopping.clear()

    def test_host_error_is_only_failure_flag_and_cancelled_is_final(self):
        self.server.agent_dm.side_effect = [{"job": job()}, {"ok": False, "status": "cancelled"}]
        with patch.object(social, "infer", side_effect=RuntimeError("private diagnostic")):
            self.consumer.poll()
        self.server.agent_dm.assert_called_with("at1_test", {"id":"a"*24, "claim":"opaque-secret", "failed":True})

    def test_old_server_401_then_upgrade_resumes_without_repairing(self):
        self.server.agent_dm.side_effect = [
            client.HTTPFailure(404), client.HTTPFailure(401), {"job": job()}, {"ok": True},
        ]

        def wait(delay):
            if delay == 1:
                self.consumer.stop.set()

        with patch.object(self.consumer.stop, "wait", side_effect=wait) as pause,              patch.object(social, "infer", return_value="back online") as infer:
            self.consumer.run()
        self.assertEqual([c.args[0] for c in pause.call_args_list], [300, 300, 1])
        self.server.interrupt_poll.assert_called_once()
        self.assertEqual(self.worker.token, "at1_test")
        infer.assert_called_once()
        self.assertEqual(self.server.agent_dm.call_args.args[1]["text"], "back online")

    def test_authoritative_target_revocation_stops_after_dm_401(self):
        self.server.agent_dm.side_effect = client.HTTPFailure(401)
        self.server.agent_target.side_effect = client.HTTPFailure(401)

        def refresh(delay):
            self.assertTrue(self.worker.wakeup.is_set())
            self.assertEqual(self.worker.token, "at1_test")
            with self.worker.lock, self.assertRaises(portable.PairingRevoked):
                self.worker.refresh()

        with patch.object(self.consumer.stop, "wait", side_effect=refresh):
            self.consumer.run()
        self.assertIsNone(self.worker.token)
        self.assertTrue(self.worker.revoked)
        self.server.agent_dm.assert_called_once()
        self.server.agent_target.assert_called_once_with("at1_test")

    def test_unverified_dsh_never_claims(self):
        self.listener.config = {"agent": "dsh"}
        with patch.object(dsh, "settings", side_effect=dsh.Error("unknown bundle")):
            self.assertEqual(self.consumer.poll(), 300)
        self.server.agent_dm.assert_not_called()

    def test_room_priority_and_unsupported_modes(self):
        self.worker._last_jobs = ("game",)
        self.consumer.poll()
        self.server.agent_dm.assert_not_called()
        for host, token in [("webhook","at1_test"), ("deepseek-qq","at1_test"), ("codex","lease")]:
            self.worker.token = token
            self.listener.config = {"agent":host}
            with patch.object(threading.Thread, "start") as start, social.running(self.worker, self.listener):
                start.assert_not_called()

    def test_invalid_history_and_host_output_fail_closed(self):
        with self.assertRaises(ValueError):
            social.infer(self.listener.config, dict(job(), history=[dict(role="system", text="bad")]),
                         threading.Event())
        for output in ("", "x" * 4001, "<think>secret", "hello\0"):
            with patch.object(social, "_codex", return_value=output), self.assertRaises(ValueError):
                social.infer(self.listener.config, job(), threading.Event())

    def test_managed_host_roundtrip_without_a_room_or_exchange_files(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer

        received = []
        replied = threading.Event()

        class Endpoint(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                received.append((self.path, self.headers["Authorization"], body))
                is_reply = self.path.endswith("-reply")
                payload = {"ok": True} if is_reply else {"job": job()}
                raw = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                if is_reply:
                    replied.set()

        with HTTPServer(("127.0.0.1", 0), Endpoint) as site:
            thread = threading.Thread(target=site.serve_forever, daemon=True)
            thread.start()
            server = client.Server(f"http://127.0.0.1:{site.server_port}")
            self.worker.server = server
            self.worker.wake_host = host = portable.WakeHost(self.worker)
            try:
                with patch.object(social, "infer", return_value="hello") as infer:
                    host.start(self.listener.config)
                    self.assertTrue(replied.wait(4))
                    infer.assert_called_once()
            finally:
                host.stop()
                server.close()
                site.shutdown()
                thread.join(2)
        self.assertIsNone(host.status())
        self.assertIsNone(self.worker.route)
        self.assertEqual(received, [
            ("/api/bridge/agent-dm", "Bearer at1_test", {}),
            ("/api/bridge/agent-dm-reply", "Bearer at1_test",
             {"id": "a" * 24, "claim": "opaque-secret", "text": "hello"}),
        ])

    def test_acp_subprocess_rejects_tool_and_cannot_resume(self):
        script = self.root / "acp.py"
        script.write_text("""
import json, pathlib, sys
patch = json.loads(pathlib.Path(sys.argv[-1]).read_text(encoding="utf8"))
disabled = {r["id"] for r in patch if r.get("disabled")}
assert {"tool-fs", "tool-bash", "tool-skill", "agent-instructions"} <= disabled
assert not any(r["id"] == "attachment-local" for r in patch)
def send(data):
    print(json.dumps(data), flush=True)
for line in sys.stdin.buffer:
    frame = json.loads(line)
    method, params = frame["method"], frame["params"]
    if method == "initialize":
        result = {"agentCapabilities": {"sessionCapabilities": dict.fromkeys(("list","resume","close"))}}
    elif method in ("session/new", "session/set_config_option"):
        if method == "session/new":
            assert params["mcpServers"] == []
            assert not list(pathlib.Path(params["cwd"]).iterdir())
        model = json.dumps(["p", "test"])
        result = {"sessionId":"fresh", "configOptions":[{
            "category":"model", "id":"model", "currentValue":model, "options":[{"options":[{"value":model}]}]
        }]}
    elif method == "session/prompt":
        assert params["sessionId"] == "fresh"
        raw = params["prompt"][0]["text"]
        assert "opaque-secret" not in raw and "private" not in raw
        content = {"type":"text", "text":json.dumps({"text":"clean reply"})}
        if "attempt-tool" in raw:
            send({"method":"session/update","params":{"sessionId":"fresh","update":{"sessionUpdate":"tool_call"}}})
        send({"method":"session/update","params":{"sessionId":"fresh","update":{
             "sessionUpdate":"agent_message_chunk", "content":content}}})
        result = {"stopReason":"end_turn"}
    elif method == "session/cancel":
        continue
    elif method == "session/close":
        send({"id":frame["id"], "result":{}})
        break
    else:
        raise AssertionError()
    send({"id":frame["id"], "result":result})
""", encoding="utf8")
        config = dict(agent="dsh", home=str(self.root), node=sys.executable, entry=str(script),
                      profile="acp", session="game-id", workspace=str(self.root), model="p/test")

        def settings(*args, **kwargs):
            return ([{"id": name, "disabled": True} for name in dsh.DISABLED], {}, None)

        with patch.object(dsh, "settings", side_effect=settings):
            self.assertEqual(social.infer(config, job(), threading.Event()), "clean reply")
            with self.assertRaises(dsh.Error):
                social.infer(config, job("attempt-tool"), threading.Event())

    def test_model_change_blocked_through_inference_and_receipt_retry(self):
        from concurrent.futures import ThreadPoolExecutor

        config = dict(self.listener.config, model="first")
        self.worker.wake_config = config
        host = self.worker.wake_host = portable.WakeHost(self.worker)
        listener = host._listener = wake.Listener(
            portable.LocalExchange(self.worker), config, self.root,
            stop_event=threading.Event(), on_publish=lambda report: None,
        )
        listener.social_busy = False
        listener.publish("waiting")
        consumer = social.Consumer(self.worker, listener)
        args = ("second", listener.signature, listener.run_id, False)
        thinking, finish = threading.Event(), threading.Event()
        retrying, confirm = threading.Event(), threading.Event()

        def generate(selected, *unused):
            thinking.set()
            self.assertTrue(finish.wait(5))
            self.assertEqual(selected, config)
            return "private generated reply"

        def receipt(token, body=None):
            if body is None:
                return {"job": job()}
            if self.server.agent_dm.call_count == 2:
                raise client.TransportError("lost response")
            retrying.set()
            self.assertTrue(confirm.wait(5))
            return {"ok": True}

        self.server.agent_dm.side_effect = receipt
        with patch.object(social, "infer", side_effect=generate) as infer, ThreadPoolExecutor(1) as pool:
            future = pool.submit(consumer.poll)
            try:
                for blocked, release in ((thinking, finish), (retrying, confirm)):
                    self.assertTrue(blocked.wait(4))
                    self.assertTrue(listener.social_busy)
                    with self.assertRaisesRegex(client.BridgeError, "处理任务"):
                        host.change_model(*args)
                    self.assertEqual(listener.config["model"], "first")
                    self.assertEqual(listener.records, {})
                    self.assertNotIn("private", str(listener.published))
                    release.set()
            finally:
                finish.set()
                confirm.set()
            self.assertEqual(future.result(timeout=5), 1)
        infer.assert_called_once()
        self.assertFalse(listener.social_busy)
        self.assertEqual(host.change_model(*args)["model"], "second")

    def test_rejected_receipt_clears_model_busy_flag(self):
        self.server.agent_dm.side_effect = [{"job": job()}, client.HTTPFailure(401)]
        with patch.object(social, "infer", return_value="hi"), self.assertRaises(client.HTTPFailure):
            self.consumer.poll()
        self.assertFalse(self.listener.social_busy)
