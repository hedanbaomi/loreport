"""Cloud policy tests use a synthetic clock and in-memory transports, never the public site."""

from email.utils import formatdate
import http.client
import json
import socket
import ssl
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from bridge import client, cloud_probe, network


CAP = {"version": 1}
MANIFEST = {"package": "/agent/byoh-agent.pyz", "sha256": "f" * 64, "networkProbe": CAP,
            "cloudStdio": CAP, "webPairing": CAP, "actionReceipt": CAP}


def raw(data):
    return json.dumps(data).encode(), "application/json"


class NetworkTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.delays = []
        self.enterContext(patch.object(network.time, "monotonic", side_effect=lambda: self.now))
        self.enterContext(patch.object(network.random, "uniform", return_value=0.25))
        self.server = client.Server("https://cloud.invalid", socketpair=False, network_profile=network.Profile())
        self.addCleanup(self.server.close)
        self.policy = self.server.network
        self.enterContext(patch.object(self.policy.stopping, "wait", side_effect=self.wait))

    def wait(self, delay):
        self.delays.append(delay)
        self.now += delay
        return False

    def health(self, *args):
        self.assertEqual(args[3], "GET")
        self.assertNotIn("Authorization", args[6])
        self.assertFalse(args[-1])
        self.assertRegex(args[4], r"^/api/bridge/health\?nonce=[0-9a-f]{32}$")
        return raw(dict(MANIFEST, nonce=args[4].split("=")[1]))

    def probe(self, *outcomes):
        with (patch.object(self.server._poll_pool, "request", side_effect=outcomes) as first,
              patch.object(self.server._api_pool, "request", side_effect=self.health) as second):
            caps = cloud_probe.check_site(self.server)
            self.assertEqual(first.call_count, len(outcomes))
            self.assertEqual(second.call_count, 1)
            self.assertTrue(caps["liveVerified"] and caps["actionReceipt"] and caps["webPairing"])
            return self.policy.diagnostics()

    def test_fast_and_transient_dns_timeout_reset_status_recovery(self):
        details = self.probe(raw(MANIFEST))
        self.assertEqual([r["operation"] for r in details["attemptDetails"]], ["manifest", "health"])
        self.assertEqual(details["settings"]["requestTimeout"], 60)
        self.assertIsNone(details["timings"]["tlsMs"])
        for exc in [socket.gaierror(socket.EAI_AGAIN, "private"), TimeoutError("private"),
                    ConnectionResetError(), http.client.IncompleteRead(b"private"),
                    *(client.HTTPFailure(code) for code in (408, 429, 502, 503, 504))]:
            with self.subTest(error=type(exc), status=getattr(exc, "status", None)):
                summary = self.probe(exc, raw(MANIFEST))
                self.assertIsNone(summary["errorType"])
                first, recovered, _ = summary["attemptDetails"]
                self.assertTrue(first["retryable"])
                self.assertEqual(recovered["attempt"], 2)
                self.assertEqual(first["backoffMs"], 1250)
                self.assertNotIn("private", json.dumps(summary))

    def test_consumed_budget_and_retry_cap(self):
        for seconds, expected in ((210, [60, 60, 60]), (65, [60, 3.75])):
            self.policy.profile = network.Profile(deadline=seconds)
            actual = []

            def timeout(*args):
                attempt = network.current()
                attempt.mark("firstByte")
                actual.append(args[7])
                self.now += args[7]
                raise TimeoutError("private")

            with (patch.object(self.server._poll_pool, "request", side_effect=timeout),
                  self.assertRaises(client.TransportError)):
                cloud_probe.check_site(self.server)
            self.assertEqual(actual, expected)
            summary = self.policy.diagnostics()
            self.assertTrue(summary["retryable"])
            self.assertEqual(summary["errorType"], "timeout")
            self.assertEqual(summary["failureStage"], "firstByte")
            self.assertEqual(summary["attempts"], len(expected))
            self.assertIsNone(summary["timings"]["firstByteMs"])
            self.assertLessEqual(summary["elapsedMs"], 1000 * seconds)

    def test_retry_after_is_minimum_and_never_extends_deadline(self):
        with patch.object(network.time, "time", return_value=100):
            self.assertEqual(network.retry_after(formatdate(117, usegmt=True)), 17)
            self.assertEqual(network.retry_after("17"), 17)
            self.assertIsNone(network.retry_after("private server string"))
        self.probe(client.HTTPFailure(429, retry_after=8), client.HTTPFailure(503), raw(MANIFEST))
        self.assertEqual(self.delays, [8, 2.25])
        with (patch.object(self.server._poll_pool, "request", side_effect=client.HTTPFailure(429, retry_after=999)) as get,
              self.assertRaises(client.HTTPFailure)):
            cloud_probe.check_site(self.server)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(self.policy.diagnostics()["retryAfterSeconds"], 999)

    def test_rejections_are_final_and_diagnostics_are_allowlisted(self):
        for error, category in [
            (client.HTTPFailure(401), "access_denied"), (client.HTTPFailure(403), "access_denied"),
            (client.HTTPFailure(500), "unavailable"), (socket.gaierror(socket.EAI_NONAME, "private"), "dns"),
            (ConnectionRefusedError("private"), "refused"), (PermissionError("private"), "network_policy"),
            (ssl.SSLCertVerificationError("private"), "tls_certificate"), (ssl.SSLError("private"), "tls")
        ]:
            self.policy.fatal = None
            with (self.subTest(error=category),
                  patch.object(self.server._poll_pool, "request", side_effect=error) as send,
                  self.assertRaises(client.BridgeError)):
                cloud_probe.check_site(self.server)
            self.assertEqual(send.call_count, 1)
            report = self.policy.diagnostics()
            self.assertFalse(report["retryable"])
            self.assertEqual(report["errorType"], category)
            self.assertNotIn("private", json.dumps(report))

    def test_dynamic_health_rejects_stale_cached_reply_lies_and_bad_json(self):
        for wrong in (dict(MANIFEST, nonce="0" * 32), dict(MANIFEST, sha256="0" * 64),
                      dict(MANIFEST, webPairing={"version": True}), None):
            def stale(*args):
                if not wrong:
                    return b"not json private", "text/html"
                return raw({"nonce": args[4].split("=")[1], **wrong})

            with (patch.object(self.server._poll_pool, "request", return_value=raw(MANIFEST)),
                  patch.object(self.server._api_pool, "request", side_effect=stale) as second,
                  self.assertRaises(client.BridgeError)):
                cloud_probe.check_site(self.server)
            self.assertEqual(second.call_count, 1)
            summary = self.policy.diagnostics()
            self.assertEqual(summary["errorType"], "invalid_response")
            self.assertEqual(summary["failureStage"], "validate")
            self.assertFalse(summary["retryable"])
            self.assertNotIn("private", json.dumps(summary))

    def test_invalid_manifest_never_probes_or_pairs(self):
        for invalid in (dict(MANIFEST, package="/elsewhere"), dict(MANIFEST, networkProbe={"version": False}), {}):
            with (patch.object(self.server._poll_pool, "request", return_value=raw(invalid)),
                  patch.object(self.server._api_pool, "request") as api, self.assertRaises(client.BridgeError)):
                cloud_probe.check_site(self.server)
            api.assert_not_called()

    def test_long_poll_includes_transport_slack_and_heartbeat_is_short(self):
        self.server.lease = "fixture"
        with (patch.object(self.server._poll_pool, "request", return_value=raw({})) as poll,
              patch.object(self.server._api_pool, "request", return_value=raw({})) as api):
            self.server.state(5, wait=30)
            self.assertIn("wait=30", poll.call_args.args[4])
            self.assertEqual(poll.call_args.args[7], 90)
            self.server.heartbeat(5)
            self.assertEqual(api.call_args.args[7], 10)
            self.server.download_attachment("fixture", "a" * 24)
            self.assertEqual(api.call_args.args[7], 120)
            self.server.agent_target("fixture")
            self.assertEqual(api.call_args.args[7], 60)

    def test_retry_cancelled_without_second_attempt(self):
        self.server.lease = 'fixture'
        stop = threading.Event()

        def abort(_):
            stop.set()
            return False

        with (network.scope(cancelled=stop), patch.object(self.policy.stopping, "wait", side_effect=abort),
              patch.object(self.server._api_pool, "request", side_effect=TimeoutError) as send,
              self.assertRaises(client.TransportError)):
            self.server.download_attachment("fixture", "a" * 24)
        self.assertEqual(send.call_count, 1)

    def test_writes_never_use_automatic_stale_or_transport_retry(self):
        self.server.lease = "fixture"
        for op in ("game.roll", "game.card_sync", "game.encounter_act", "bridge.reply"):
            with self.subTest(op=op), patch.object(self.server._api_pool, "request", side_effect=TimeoutError) as send:
                for _ in range(2):
                    with self.assertRaises(client.TransportError):
                        self.server.action(op, {}, "id-" + op)
                self.assertEqual(send.call_count, 1)
                self.assertFalse(send.call_args.args[-1])
        calls = [
            lambda: self.server.pair_agent("fixture", {}),
            lambda: self.server.redeem("fixture", {}),
            lambda: self.server.web_authorization("start", {}),
            lambda: self.server.web_authorization("claim", {"expected": {}}, "fixture"),
            lambda: self.server.agent_dm("fixture", {"text": "fixture"}),
        ]
        for call in calls:
            with (patch.object(self.server._api_pool, "request", side_effect=client.HTTPFailure(503)) as send,
                  self.assertRaises(client.HTTPFailure)):
                call()
            self.assertEqual(send.call_count, 1)
            self.assertFalse(send.call_args.args[-1])
        self.assertEqual(self.delays, [])

    def test_failed_connect_does_not_quarantine_a_write_that_was_never_sent(self):
        self.policy.receipts = True
        self.server.lease = "fixture"
        with (patch("urllib.request.getproxies", return_value={}),
              patch.object(socket, "getaddrinfo", side_effect=socket.gaierror(socket.EAI_AGAIN, "dns")),
              patch.object(socket, "socket") as create):
            with self.assertRaises(client.TransportError) as error:
                self.server.action("game.roll", {"expression": "1d20"}, "new-turn")
            create.assert_not_called()
            self.assertTrue(error.exception.before_send)
            self.assertFalse(self.server._uncertain_actions)
        with patch.object(self.server._api_pool, "request", return_value=raw({"rollId": 1})) as send:
            self.assertEqual(self.server.action("game.roll", {"expression": "1d20"}, "new-turn"), {"rollId": 1})
            self.assertEqual(send.call_args.args[4], "/api/bridge/action")
            send.assert_called_once()

    def test_inactive_reply_receipt_unavailable_does_not_block_new_tasks(self):
        self.policy.receipts = True
        self.policy.profile = network.Profile(retries=0)
        missing = [raw({"found": False}), client.HTTPFailure(404), client.HTTPFailure(503), TimeoutError()]
        for index, lookup in enumerate(missing):
            job = {"id": f"old{index}", "step": 0}
            data = {"job": job["id"], "text": "fixture"}
            with (self.subTest(index=index), tempfile.TemporaryDirectory() as temp,
                  patch.object(self.server._api_pool, "request", side_effect=[
                      TimeoutError(), raw({"found": False}), lookup,
                  ]) as send):
                with self.assertRaises(client.UnconfirmedAction):
                    self.server.action("bridge.reply", data, "job:" + job["id"])
                adapter = client.FileAdapter(temp, strict_access=True)
                key = adapter.exchange_key(job)
                adapter.pending_replies[key] = (job, data)
                adapter.reconcile(self.server, [{"id": "next"}])
                self.assertEqual(adapter.receipts[key], {"result": "unknown"})
                self.assertNotIn(key, adapter.pending_replies)
                self.assertEqual([c.args[4] for c in send.call_args_list],
                                 ["/api/bridge/action", "/api/bridge/receipt", "/api/bridge/receipt"])

    def test_expired_lease_during_receipt_still_requests_reattachment(self):
        self.policy.receipts = True
        args = ("bridge.reply", {"job": "old", "text": "fixture"}, "job:old")
        with patch.object(self.server._api_pool, "request", side_effect=[
            TimeoutError(), client.HTTPFailure(401), raw({"found": False}),
        ]) as send:
            with self.assertRaises(client.HTTPFailure) as denied:
                self.server.action(*args)
            self.assertEqual(denied.exception.status, 401)
            with self.assertRaises(client.UnconfirmedAction):
                self.server.action(*args)
            self.assertEqual([c.args[4] for c in send.call_args_list],
                             ["/api/bridge/action", "/api/bridge/receipt", "/api/bridge/receipt"])

    def test_proxy_cooldown_cannot_turn_an_unsent_write_into_an_uncertain_write(self):
        self.policy.receipts = True
        args = ("game.roll", {"expression": "1d20"}, "unsent")

        def denied(*args):
            network.current().mark("proxyTunnel")
            raise client.ProxyTunnelError(429, retry_after=120)

        with patch.object(self.server._api_pool, "request", side_effect=denied) as send:
            for _ in range(2):
                with self.assertRaises(client.TransportError) as error:
                    self.server.action(*args)
                self.assertTrue(error.exception.before_send)
                self.assertEqual(error.exception.retry_after, 120)
                self.assertFalse(self.server._uncertain_actions)
            send.assert_called_once()

    def test_uncertain_action_only_reads_until_exact_receipt_is_visible(self):
        self.policy.receipts = True
        for index, lost in enumerate([ConnectionResetError(), client.HTTPFailure(503), (b"{", "application/json")]):
            args = "game.encounter_act", {"move": 1}, f"id{index}"
            with patch.object(self.server._api_pool, "request", side_effect=[
                lost, raw({"found": False}), raw({"found": True, "result": {"accepted": True}}),
            ]) as send:
                with self.assertRaises(client.TransportError):
                    self.server.action(*args)
                with self.assertRaises(client.BridgeError):
                    self.server.action(args[0], {"move": 2}, args[2])
                self.assertEqual(self.server.action(*args), {"accepted": True})
                calls = [c.args for c in send.call_args_list]
                self.assertEqual([row[4] for row in calls], ["/api/bridge/action"] + ["/api/bridge/receipt"] * 2)
                self.assertEqual(len({row[5] for row in calls}), 1)

    def test_reset_cannot_be_repeated_by_automatic_reconnect(self):
        with patch.object(self.server._api_pool, "request", side_effect=TimeoutError) as send:
            for generation in (1, 1, 3):
                with self.assertRaises(client.BridgeError):
                    self.server.enter_agent("fixture", {"room": "a", "seat": "b", "generation": generation},
                                            {}, reset_memory=True)
            self.assertEqual(send.call_count, 1)

    def test_first_address_permission_denied_never_tries_another(self):
        addresses = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (ip, 443))
                     for ip in ("192.0.2.3", "192.0.2.4")]
        for code in (1, 13, 10013):
            self.policy.fatal = None
            with (patch.object(client, "_resolve_host_interruptible", return_value=addresses),
                  patch.object(socket, "socket") as create):
                create.return_value.connect_ex.side_effect = [code, 0]
                with self.assertRaises(client.TransportError):
                    self.policy.perform("manifest", 60, lambda _: client._connect_socket_interruptible(
                        "example.invalid", 443, self.now + 30, None, None))
                create.assert_called_once()
                self.assertEqual(self.policy.diagnostics()["errorType"], "network_policy")

    def test_expired_or_cancelled_send_cannot_write_more_bytes(self):
        sock = Mock()
        abort = threading.Event()

        def send(data):
            abort.set()
            return 1

        sock.send.side_effect = send

        def transfer(deadline):
            return self.policy.perform("write", 60, lambda _: client._send_all_interruptible(
                sock, b"abcdef", deadline, None, None))

        with self.assertRaises(client.TransportError):
            transfer(self.now - 1)
        sock.send.assert_not_called()
        with network.scope(cancelled=abort), self.assertRaises(client.TransportError):
            transfer(self.now + 2)
        sock.send.assert_called_once()

    def test_retry_after_coordinates_sync_poll_and_heartbeat(self):
        self.server.lease = "fixture"
        with patch.object(self.server._poll_pool, "request", side_effect=client.HTTPFailure(429, retry_after=60)):
            with self.assertRaises(client.HTTPFailure):
                self.server.state(4, wait=20)
        with patch.object(self.server._api_pool, "request", return_value=raw({})) as api:
            for operation in (self.server.heartbeat, self.server.state):
                with self.assertRaises(client.HTTPFailure):
                    operation(4)
            api.assert_not_called()
            self.now += 60
            self.server.heartbeat(4)
            api.assert_called_once()

    def test_dead_pooled_connection_dropped_before_a_write(self):
        pool = self.server._api_pool
        stale, fresh = Mock(), Mock()
        stale._byoh_proxy = None
        pool._idle.append((stale, self.now))
        with (patch("urllib.request.getproxies", return_value={}),
              patch.object(client.select, "select", return_value=([stale.sock], [], [])),
              patch.object(pool, "_new_conn", return_value=fresh)):
            chosen, reused, _ = self.policy.perform("write", 60, lambda _: pool._acquire(60))
        self.assertIs(chosen, fresh)
        self.assertFalse(reused)
        stale.close.assert_called_once()

    def test_proxy_selection_and_unsupported_proxy_never_leaks_or_dials_direct(self):
        for settings, host, port, expected in (
            ({"https": "http://user:private@proxy.invalid:8081", "all": "other"}, "cloud.invalid", 443, "proxy.invalid"),
            ({"https": "proxy.invalid", "no": ".invalid:443"}, "cloud.invalid", 443, None),
            ({"https": "proxy.invalid", "no": ".invalid:8443"}, "cloud.invalid", 443, "proxy.invalid"),
            ({"all": "default.invalid"}, "cloud.invalid", 443, "default.invalid"),
            ({"https": "proxy.invalid", "no": "10.0.0.0/8"}, "10.0.0.42", 443, None),
            ({"http": "localhost:3"}, "cloud.invalid", 443, None),
        ):
            with patch("urllib.request.getproxies", return_value=settings):
                chosen = self.policy.perform("manifest", 60, lambda _: client._resolve_proxy("https", host, port))
            self.assertEqual(chosen[0] if chosen else None, expected)
            self.assertNotIn("private", json.dumps(self.policy.diagnostics()))
        for proxy in ("https://private@unsupported", "socks5://private", "http://private:0", "https://"):
            self.policy.fatal = None
            with (patch("urllib.request.getproxies", return_value={"all": proxy}),
                  patch.object(socket, "getaddrinfo") as resolver, self.assertRaises(client.TransportError)):
                cloud_probe.check_site(self.server)
            resolver.assert_not_called()
            self.assertEqual(self.policy.diagnostics()["errorType"], "proxy_configuration")
            self.assertNotIn("private", json.dumps(self.policy.diagnostics()))


if __name__ == "__main__":
    unittest.main()
