"""Offline tests of the cloud device's clock, network and terminal boundaries."""

import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch

from bridge import client, cloud_probe, cloud_stdio, network
from bridge.web_approval import Approval
from storage import uid


class AuthorizationTransportTests(unittest.TestCase):
    def setUp(self):
        self.aid = uid()
        self.server = client.Server("https://cloud.invalid", socketpair=False)
        self.addCleanup(self.server.close)
        self.events = []
        self.auth = Approval(self.server, self.aid, self.events.append)
        self.auth.state = "awaiting_approval"
        self.auth._secret = "wp1_" + "F" * 43
        self.clock = 200.0
        self.auth.deadline = self.clock + 600
        self.sleeps = []
        self.enterContext(patch("bridge.web_approval.time.monotonic", side_effect=lambda: self.clock))

        def sleep(delay):
            self.sleeps.append(delay)
            self.clock += delay
            return False

        self.enterContext(patch.object(self.auth.stopping, "wait", side_effect=sleep))
        self.request = self.enterContext(patch.object(self.server, "web_authorization"))

    def test_timeout_backoff_throttle_and_advised_minimum(self):
        self.request.side_effect = [
            client.TransportError("offline"), TimeoutError(), client.HTTPFailure(503),
            client.HTTPFailure(429), {"status": "pending", "interval": 8},
            {"status": "slow_down", "interval": 9}, {"status": "approved", "snapshot": {"agentId": self.aid}},
        ]
        self.assertEqual(self.auth._poll(), "approved")
        self.assertEqual(self.sleeps, [5, 10, 20, 40, 60, 8, 13])
        self.assertEqual(self.request.call_count, 7)

    def test_only_transient_manifest_reads_retry(self):
        manifest = {"package": "/agent/byoh-agent.pyz", "sha256": "a" * 64,
                    "webPairing": {"version": 1}, "cloudStdio": {"version": 1}}
        lost = client.TransportError("unavailable")
        lost.__cause__ = TimeoutError("private")
        server = client.Server("https://cloud.invalid", socketpair=False, network_profile=network.Profile())
        self.addCleanup(server.close)
        raw = json.dumps(manifest).encode()
        for transient in (lost, client.HTTPFailure(503)):
            def advance(delay):
                self.clock += delay
                return False

            with (patch.object(server._poll_pool, "request", side_effect=[transient, (raw, "application/json")]) as get,
                  patch.object(server._api_pool, "request", return_value=(b'{"user":null,"rooms":[]}', "application/json")),
                  patch.object(server.network.stopping, "wait", side_effect=advance) as sleep):
                self.assertTrue(cloud_probe.check_site(server)["webPairing"])
                self.assertEqual(get.call_count, 2)
                self.assertEqual(sleep.call_count, 1)
                self.assertTrue(1 <= sleep.call_args.args[0] <= 1.5)
        with patch.object(server._poll_pool, "request", side_effect=client.HTTPFailure(403)) as denied:
            with self.assertRaises(client.HTTPFailure):
                cloud_probe.check_site(server)
            self.assertEqual(denied.call_count, 1)

    def test_advised_retry_after_and_permanent_denials_during_web_poll(self):
        self.request.side_effect = [client.HTTPFailure(429, retry_after=90), {"status": "denied"}]
        self.assertEqual(self.auth._poll(), "denied")
        self.assertEqual(self.sleeps, [5, 90])
        for error in (client.HTTPFailure(403), PermissionError("fixture")):
            self.request.reset_mock()
            self.request.side_effect = error
            with self.assertRaises((client.HTTPFailure, PermissionError)):
                self.auth._poll()
            self.request.assert_called_once()

    def test_expiry_during_outage_does_not_claim(self):
        self.auth.deadline = self.clock + 9
        self.request.side_effect = TimeoutError()
        self.auth._run(self.fail)
        self.assertEqual(self.sleeps, [5, 4])
        self.assertEqual(self.request.call_count, 1)
        self.assertEqual(self.auth.state, "expired")
        self.assertIsNone(self.auth._secret)

    def test_lost_claim_response_has_no_automatic_retry_or_raw_diagnostic(self):
        self.request.side_effect = [
            {"status": "approved", "snapshot": {"agentId": self.aid}},
            TimeoutError("private transport detail " + self.auth._secret), {"status": "claimed"},
        ]
        self.auth._run(lambda approval: approval.claim(approval.snapshot))
        self.assertEqual([c.args[0] for c in self.request.call_args_list], ["poll", "claim", "cancel"])
        self.assertEqual(self.auth.status()["errorCode"], "claim_unconfirmed")
        self.assertIsNone(self.auth._secret)
        self.assertIsNone(self.auth.snapshot)
        output = json.dumps(self.events)
        self.assertFalse(any(text in output for text in ("private transport detail", "wp1_", "snapshot")))

    def test_no_cross_target_or_automatic_replacement_on_bad_poll(self):
        self.request.side_effect = [{"status": "approved", "snapshot": {"agentId": uid()}}, {}]
        connect = Mock()
        self.auth._run(connect)
        connect.assert_not_called()
        self.assertEqual(self.auth.state, "error")
        self.assertEqual([c.args[0] for c in self.request.call_args_list], ["poll", "cancel"])

    def test_closed_reader_before_claim_preserves_the_other_device(self):
        self.request.side_effect = [{"status": "approved", "snapshot": {"agentId": self.aid}}, {}]
        bridge = cloud_stdio.CloudBridge(self.server, None, None, {})
        bridge.web = self.auth
        reader, writer = os.pipe()
        with (os.fdopen(reader, "rb") as receive, os.fdopen(writer, "wb") as stream,
              cloud_stdio._outbound(stream) as endpoints):
            protocol = cloud_stdio.Protocol(bridge, *endpoints)
            self.auth.send = protocol.send

            def connect(*, approval):
                self.assertEqual(json.loads(receive.readline())["event"], "approved")
                receive.close()
                approval.claim(approval.snapshot)

            self.auth._run(connect)
            self.assertTrue(protocol.stopped)
        self.assertEqual([c.args[0] for c in self.request.call_args_list], ["poll", "cancel"])
        self.assertIsNone(self.auth._secret)

    def test_cancel_during_preflight_never_claims(self):
        self.request.side_effect = [{"status": "approved", "snapshot": {"agentId": self.aid}}, {}]

        def connect(*, approval):
            self.assertTrue(approval.cancel())
            approval.claim(approval.snapshot)

        self.auth._run(connect)
        self.assertEqual(self.auth.state, "cancelled")
        self.assertEqual([c.args[0] for c in self.request.call_args_list], ["poll", "cancel"])


class WebOptionsTests(unittest.TestCase):
    def setUp(self):
        from test_portable_bridge import PortableBridgeTests

        self.site = site = PortableBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        self.aid = site.owner.api("/api/agents", {"name": "WebDevice", "requestId": uid()})["id"]
        self.base = ["--server", site.origin, "--transport", "cloud-stdio"]
        self.flags = ["--pair-mode", "web", "--agent-id", self.aid]
        self.env = {k: site.env[k] for k in ("HOME", "USERPROFILE", "PATH", "WINDIR", "SYSTEMROOT") if k in site.env}
        self.env.update(NO_PROXY="*", PYTHONUTF8="1", PYTHONPATH=str(site.home))

    def invoke(self, args):
        with subprocess.Popen([*self.site.command, *args], env=self.env, cwd=self.site.home,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            try:
                if args[0] == "doctor":
                    child.stdin.close()
                child.wait(timeout=15)
                output, errors = child.stdout.read(), child.stderr.read()
            finally:
                if child.poll() is None:
                    child.kill()
        self.assertFalse(any(marker in output + errors for marker in (b"wp1_", b"at1_", b"Traceback")))
        return json.loads(output)

    def test_invalid_network_limits_stop_before_any_grant(self):
        for name, value in (
            ("connect-timeout", "inf"), ("request-timeout", "nan"), ("download-timeout", "0"),
            ("network-deadline", "-1"), ("network-retries", "3"), ("network-profile", "mystery"),
        ):
            result = self.invoke([*self.base, *self.flags, "--" + name, value])
            self.assertEqual(result["error"]["code"], "invalid_options")
        self.assertFalse(self.site.owner.api("/api/agents/web-pairings")["requests"])

    def test_no_wake_storage_or_invalid_target_fallback(self):
        for flags in (
            ["--pair-mode", "web"], ["--agent-id", self.aid], ["--pair-mode", "web", "--agent-id", "invalid"],
            [*self.flags, "--token-store", "secure"], [*self.flags, "--worker"],
            [*self.flags, "--wake-agent", "codex", "--wake-model", "fixture", "--codex-provider", "openai"],
            [*self.flags, "--from-current-session"], [*self.flags, "--dsh-session", "fixture"],
        ):
            answer = self.invoke(self.base + flags)
            self.assertEqual(answer["error"]["code"], "invalid_options")
        self.assertFalse(self.site.owner.api("/api/agents/web-pairings")["requests"])

    def test_doctor_is_passive_and_rejects_legacy_site_in_web_mode(self):
        import server

        result = self.invoke(["doctor", *self.base, *self.flags, "--self-test"])
        self.assertTrue(result["capabilities"]["webPairing"])
        self.assertFalse(result["coldVerified"])
        package, manifest = server.agent_download()
        old = {k: v for k, v in manifest.items() if k != "webPairing"}
        with patch.object(server, "agent_download", return_value=(package, old)):
            result = self.invoke([*self.base, *self.flags])
            self.assertEqual(result["error"]["code"], "web_pairing_unavailable")
            result = self.invoke(["doctor", *self.base])
            self.assertTrue(result["ok"])
            self.assertFalse(result["capabilities"]["webPairing"])
        self.assertFalse(self.site.owner.api("/api/agents/web-pairings")["requests"])

    def test_read_only_home_blocks_start_before_issuing_any_grant(self):
        hook = Path(self.site.home) / "sitecustomize.py"
        hook.write_text("import os\ndef deny(*a): raise PermissionError('read only')\nos.link=deny\n")
        result = self.invoke(self.base + self.flags)
        self.assertEqual(result["error"]["code"], "workspace_unavailable")
        self.assertFalse(self.site.owner.api("/api/agents/web-pairings")["requests"])

    def test_request_throttle_has_actionable_safe_error(self):
        import web_pairing
        with patch.object(web_pairing, "MAX_GRANTS", 0):
            result = self.invoke(self.base + self.flags)
        self.assertEqual(result["error"]["code"], "web_pairing_failed")
        self.assertEqual(result["capabilities"]["httpStatus"], 429)
        self.assertIn("60", result["error"]["message"])
