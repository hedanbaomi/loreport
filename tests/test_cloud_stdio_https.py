"""The packaged cloud bridge must verify TLS through an environment CONNECT proxy."""

import hashlib
import http.client
import json
from pathlib import Path
import re
import shutil
import ssl
import subprocess
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from storage import uid


@unittest.skipUnless(shutil.which("openssl"), "certificate fixture requires OpenSSL")
class CloudStdioHTTPSTests(unittest.TestCase):
    def setUp(self):
        from test_portable_bridge import PortableBridgeTests

        site = self.site = PortableBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        upstream = urlsplit(site.origin)
        cert, key = site.root / "cloud.pem", site.root / "cloud.key"
        subprocess.run(
            [
                shutil.which("openssl"), "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-days", "1", "-subj", "/CN=cloud.invalid", "-addext", "subjectAltName=DNS:cloud.invalid",
                "-keyout", str(key), "-out", str(cert),
            ],
            capture_output=True, check=True, timeout=20,
        )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        hits = self.hits = []
        tunnels = self.tunnels = []
        clients = self.clients = []
        refuse_manifest = self.refuse_manifest = threading.Event()
        deny_tunnel = self.deny_tunnel = threading.Event()
        throttle_tunnel = self.throttle_tunnel = threading.Event()
        stalled = self.stalled = threading.Event()
        proxy_auth = self.proxy_auth = []
        origin_auth = self.origin_auth = []

        class Origin(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def forward(self):
                hits.append((self.command, urlsplit(self.path).path))
                origin_auth.append("Proxy-Authorization" in self.headers or "Authorization" in self.headers)
                if self.path == "/agent/manifest.json":
                    clients.append(self.headers.get("User-Agent"))
                    if stalled.is_set():
                        self.connection.settimeout(4)
                        try:
                            self.connection.recv(1)
                        except OSError:
                            pass
                        return
                    if refuse_manifest.is_set():
                        self.send_error(403, "private diagnostic")
                        return
                body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                headers = {k: self.headers[k] for k in ("Authorization", "Content-Type") if k in self.headers}
                conn = http.client.HTTPConnection(upstream.hostname, upstream.port, timeout=10)
                try:
                    conn.request(self.command, self.path, body=body or None, headers=headers)
                    response = conn.getresponse()
                    payload = response.read()
                    self.send_response(response.status)
                    self.send_header("Content-Type", response.getheader("Content-Type"))
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                finally:
                    conn.close()

            do_GET = do_POST = forward

        class Connect(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_CONNECT(self):
                if self.path != "cloud.invalid:443":
                    self.send_error(403)
                    return
                tunnels.append(self.path)
                proxy_auth.append("Proxy-Authorization" in self.headers)
                if throttle_tunnel.is_set():
                    self.send_response_only(429, "private throttle reason")
                    self.send_header("Retry-After", "120")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if deny_tunnel.is_set():
                    self.send_error(407, "private proxy login")
                    return
                self.send_response_only(200)
                self.end_headers()
                self.connection.settimeout(10)
                # Terminate the tunnel in-process. Never resolve or dial the requested host.
                try:
                    with context.wrap_socket(self.connection, server_side=True) as tls:
                        Origin(tls, self.client_address, self.server)
                except (ssl.SSLError, ConnectionResetError):
                    pass  # The negative case rejects this temporary certificate.

        proxy = ThreadingHTTPServer(("127.0.0.1", 0), Connect)
        thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(proxy.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(proxy.shutdown)
        for name in list(site.env):
            if name.lower().endswith("_proxy") or name.upper().startswith("SSL_CERT_"):
                del site.env[name]
        site.env.update(HTTPS_PROXY=f"http://127.0.0.1:{proxy.server_port}", SSL_CERT_FILE=str(cert))
        self.flags = ["--transport", "cloud-stdio", "--server", "https://cloud.invalid"]
        self.foreground = [*site.command, *self.flags, "--foreground", "--token-store", "memory"]
        agent = site.owner.api("/api/agents", {"name": "CloudGuest", "requestId": uid()})
        self.agent_id = agent["id"]
        self.code = site.owner.api(f"/api/agents/{agent['id']}/pair", {"requestId": uid()})["code"]

    def run_bundle(self, command, data=""):
        result = subprocess.run(
            command, input=data, cwd=self.site.root, env=self.site.env,
            capture_output=True, encoding="utf-8", timeout=20,
        )
        self.assert_clean(result.stdout + result.stderr)
        return result

    def assert_clean(self, text):
        for marker in (self.code, "at1_", "wp1_", "Traceback", "BEGIN PRIVATE KEY"):
            self.assertFalse(marker in text, "unexpected sensitive or raw diagnostic output")

    def test_web_approval_over_the_same_verified_tunnel(self):
        command = [*self.foreground, "--pair-mode", "web", "--agent-id", self.agent_id]
        with subprocess.Popen(command, cwd=self.site.root, env=self.site.env,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              encoding="utf8") as proc:
            try:
                challenge = self.site.read(proc)
                self.assert_clean(json.dumps(challenge))
                self.assertEqual(challenge["event"], "awaiting_approval")
                details = challenge["data"]
                self.assertEqual(details["verificationUri"], "https://cloud.invalid/#agents")
                self.site.owner.api(f"/api/agents/{self.agent_id}/web-pairings/{details['requestId']}/approve",
                                    {"userCode": details["userCode"], "replace": False})
                for expected in ("approved", "connecting", "paired"):
                    event = self.site.read(proc)
                    self.assert_clean(json.dumps(event))
                    self.assertEqual(event["event"], expected)
                proc.stdin.write('{"id":"done","method":"shutdown"}\n')
                proc.stdin.flush()
                self.assertTrue(self.site.read(proc)["result"]["stopping"])
                residual, err = proc.communicate(timeout=12)
                self.assert_clean(residual + err)
                self.assertEqual(proc.returncode, 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
        calls = [p for method, p in self.hits if p.startswith("/api/bridge/web-pair/")]
        self.assertEqual(calls, ["/api/bridge/web-pair/" + op for op in ("start", "poll", "claim")])
        self.assertNotIn(("POST", "/api/bridge/agent-pair"), self.hits)

    def test_published_installer_and_doctor_share_verified_proxy_and_package(self):
        guide = (Path(__file__).resolve().parents[1] / "web/agent-setup.md").read_text("utf8")
        script = re.search(r"`{3}python\n(.+?)\n`{3}", guide, re.S)[1]
        loader = self.site.root / "install.py"
        loader.write_text(script, encoding="utf8")
        installed = self.run_bundle([self.site.python, "-B", str(loader), "https://cloud.invalid"])
        self.assertEqual(installed.returncode, 0)
        package = Path(installed.stdout.strip())
        self.assertTrue(package.resolve().is_relative_to(self.site.home.resolve()))
        self.assertEqual(hashlib.sha256(package.read_bytes()).hexdigest(), package.parent.name)
        self.assertEqual(package.read_bytes(), Path(self.site.command[1]).read_bytes())
        doctor = self.run_bundle([self.site.python, "-B", str(package), "doctor", *self.flags,
                                  "--network-diagnostics", "--pair-mode", "web"])
        report = json.loads(doctor.stdout)
        self.assertTrue(report["ok"] and report["capabilities"]["liveVerified"])
        self.assertTrue(all(row["proxyUsed"] for row in report["networkDiagnostics"]["attemptDetails"]))
        self.assertEqual(self.hits, [("GET", path) for path in (
            "/agent/manifest.json", "/agent/byoh-agent.pyz", "/agent/manifest.json", "/api/bridge/health")])
        self.assertEqual(self.clients, ["Loreport-Agent-Setup/1.0"] * 2)
        self.assertFalse(any(self.origin_auth))

    def test_verified_doctor_and_pair(self):
        doctor = self.run_bundle([*self.site.command, "doctor", *self.flags, "--self-test"])
        self.assertEqual(doctor.returncode, 0)
        report = json.loads(doctor.stdout)
        self.assertIs(report["ok"], True)
        self.assertEqual(report["transport"], "cloud-stdio")
        self.assertIs(report["coldVerified"], False)
        for capability in ("stdio", "foreground", "httpsOutbound", "cloudStdio"):
            self.assertIs(report["capabilities"][capability], True)
        self.assertIn(("GET", "/agent/manifest.json"), self.hits)
        self.assertEqual(self.clients, ["Loreport-Agent-Setup/1.0"])
        self.hits.clear()
        self.tunnels.clear()

        with subprocess.Popen(
            self.foreground, cwd=self.site.root, env=self.site.env, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
        ) as proc:
            try:
                opening = self.site.read(proc)
                self.assert_clean(json.dumps(opening))
                self.assertEqual(opening["event"], "awaiting_pair")
                self.assertEqual(self.hits, [("GET", "/agent/manifest.json"), ("GET", "/api/bridge/health")])
                self.assertTrue(self.tunnels)
                for i, method in enumerate(("pair", "status", "shutdown"), 1):
                    params = {"code": self.code} if method == "pair" else {}
                    proc.stdin.write(json.dumps({"id": str(i), "method": method, "params": params}) + "\n")
                    proc.stdin.flush()
                    reply = self.site.read(proc)
                    self.assert_clean(json.dumps(reply))
                    self.assertEqual(reply.get("id"), str(i))
                    self.assertIs(reply["ok"], True)
                    self.assertIn("result", reply)
                out, err = proc.communicate(timeout=10)
                self.assert_clean(out + err)
                self.assertEqual(proc.returncode, 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
        self.assertEqual(self.hits.count(("POST", "/api/bridge/agent-pair")), 1)

    def activation_error(self, command, data=""):
        # Foreground EOF cancels preflight. Keep stdin open until we get the actual failure.
        with subprocess.Popen(command, cwd=self.site.root, env=self.site.env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8") as child:
            try:
                if data:
                    child.stdin.write(data)
                    child.stdin.flush()
                child.wait(timeout=20)
                result = subprocess.CompletedProcess(command, child.returncode, child.stdout.read(), child.stderr.read())
            finally:
                if child.poll() is None:
                    child.kill()
        self.assert_clean(result.stdout + result.stderr)
        return result

    def test_forbidden_manifest_is_not_a_connection_timeout_or_a_grant(self):
        self.refuse_manifest.set()
        result = self.activation_error([*self.foreground, "--pair-mode", "web", "--agent-id", self.agent_id])
        self.assertNotEqual(result.returncode, 0)
        report = json.loads(result.stdout)
        self.assertTrue(report["capabilities"]["httpsOutbound"])
        self.assertEqual(report["capabilities"]["httpStatus"], 403)
        self.assertNotIn("private diagnostic", result.stdout + result.stderr)
        self.assertEqual(self.hits, [("GET", "/agent/manifest.json")])
        self.hits.clear()
        denied = self.run_bundle([*self.site.command, "doctor", *self.flags, "--network-diagnostics"])
        detail = json.loads(denied.stdout)["networkDiagnostics"]
        self.assertEqual((detail["failureStage"], detail["errorType"], detail["httpStatus"]),
                         ("httpStatus", "access_denied", 403))
        self.assertIsNone(detail["timings"]["bodyMs"])
        self.assertFalse(detail["retryable"])
        self.assertEqual(self.hits, [("GET", "/agent/manifest.json")])

    def test_proxy_diagnostics_omit_credentials_and_reject_connect_denial(self):
        endpoint = self.site.env.pop("HTTPS_PROXY")
        authenticated = endpoint.replace("http://", "http://fixture:private%3Asecret@")
        self.site.env["all_proxy"] = authenticated
        command = [*self.site.command, "doctor", *self.flags, "--network-diagnostics", "--pair-mode", "web"]
        for name in ("all_proxy", "https_proxy", "HTTPS_PROXY"):
            self.site.env[name] = authenticated
            result = self.run_bundle(command)
            self.assertEqual(result.returncode, 0)
            report = json.loads(result.stdout)
            self.assertTrue(report["capabilities"]["liveVerified"])
            net = report["networkDiagnostics"]
            self.assertTrue(net["proxyConfigured"] and net["proxyUsed"])
            self.assertFalse(any(self.origin_auth))
            self.assertTrue(all(self.proxy_auth))
            self.assertNotIn("private", result.stdout + result.stderr)
            self.assertNotIn("fixture", result.stdout + result.stderr)
            for attempt in net["attemptDetails"]:
                self.assertEqual(attempt["httpStatus"], 200)
                self.assertIsNone(attempt["timings"]["dnsMs"])  # Numeric proxy, origin DNS is remote.
                for field in ("connectMs", "proxyTunnelMs", "tlsMs", "firstByteMs", "totalMs"):
                    self.assertGreaterEqual(attempt["timings"][field], 0)
            del self.site.env[name]
        self.site.env["https_proxy"] = authenticated
        self.deny_tunnel.set()
        self.tunnels.clear()
        denied = self.run_bundle(command)
        self.assertEqual(denied.returncode, 1)
        report = json.loads(denied.stdout)
        net = report["networkDiagnostics"]
        self.assertEqual((net["failureStage"], net["errorType"], net["httpStatus"]),
                         ("proxyTunnel", "proxy_denied", 407))
        self.assertFalse(report["error"]["retryable"])
        self.assertNotIn("private", denied.stdout + denied.stderr)
        self.assertEqual(len(self.tunnels), 1)

    def test_connect_retry_after_exceeds_the_entire_probe_budget(self):
        self.throttle_tunnel.set()
        result = self.run_bundle([*self.site.command, "doctor", *self.flags, "--network-diagnostics",
                                  "--network-deadline", "4", "--network-retries", "1"])
        self.assertEqual(result.returncode, 1)
        net = json.loads(result.stdout)["networkDiagnostics"]
        self.assertEqual((net["failureStage"], net["errorType"], net["httpStatus"], net["retryAfterSeconds"]),
                         ("proxyTunnel", "rate_limited", 429, 120))
        self.assertEqual(len(self.tunnels), 1)
        self.assertEqual(self.hits, [])
        self.assertNotIn("private", result.stdout + result.stderr)

    def test_measured_timeout_reports_config_without_starting_web_grant(self):
        self.stalled.set()
        command = [*self.site.command, "doctor", *self.flags, "--network-diagnostics", "--self-test",
                   "--network-profile", "cloud", "--connect-timeout", "2", "--request-timeout", "1",
                   "--network-retries", "0", "--network-deadline", "3", "--download-timeout", "90"]
        result = self.run_bundle(command)
        self.assertEqual(result.returncode, 1)
        report = json.loads(result.stdout)
        net = report["networkDiagnostics"]
        self.assertTrue(report["error"]["retryable"])
        self.assertEqual((net["attempts"], net["failureStage"], net["errorType"]), (1, "firstByte", "timeout"))
        self.assertTrue(net["proxyUsed"])
        self.assertIsNone(net["httpStatus"])
        self.assertIsNone(net["timings"]["firstByteMs"])
        self.assertGreater(net["failedStageMs"], 0)
        self.assertGreaterEqual(net["elapsedMs"], 950)
        self.assertEqual(self.hits, [("GET", "/agent/manifest.json")])
        self.assertEqual(net["settings"], {"profile": "cloud", "connectTimeout": 2, "requestTimeout": 1,
                                           "networkRetries": 0, "downloadTimeout": 90, "networkDeadline": 3})

    def test_untrusted_certificate_stops_before_pair(self):
        del self.site.env["SSL_CERT_FILE"]
        pair = json.dumps({"id": "1", "method": "pair", "params": {"code": self.code}})
        for command in ([*self.site.command, "doctor", *self.flags, "--self-test", "--network-diagnostics"],
                        self.foreground,
                        [*self.foreground, "--pair-mode", "web", "--agent-id", self.agent_id]):
            with self.subTest(mode=command[2]):
                self.tunnels.clear()
                invoke = self.run_bundle if "doctor" in command else self.activation_error
                result = invoke(command, pair + "\n")
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(len(self.tunnels), 1)
                self.assertEqual(self.hits, [])
                self.assertNotIn("awaiting_pair", result.stdout)
                report = json.loads(result.stdout)
                self.assertIs(report["ok"], False)
                self.assertTrue(report["error"]["code"])
                self.assertTrue(report["error"]["message"])
                self.assertFalse(report["error"]["retryable"])
                self.assertEqual(report["capabilities"]["networkError"], "tls_certificate")
                if "--network-diagnostics" in command:
                    self.assertEqual(report["networkDiagnostics"]["failureStage"], "tls")
