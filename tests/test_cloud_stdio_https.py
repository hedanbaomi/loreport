"""The packaged cloud bridge must verify TLS through an environment CONNECT proxy."""

import http.client
import json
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

        class Origin(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def forward(self):
                hits.append((self.command, urlsplit(self.path).path))
                if self.path == "/agent/manifest.json":
                    clients.append(self.headers.get("User-Agent"))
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
                self.assertEqual(self.hits, [("GET", "/agent/manifest.json")])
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

    def test_forbidden_manifest_is_not_a_connection_timeout_or_a_grant(self):
        self.refuse_manifest.set()
        result = self.run_bundle([*self.foreground, "--pair-mode", "web", "--agent-id", self.agent_id])
        self.assertNotEqual(result.returncode, 0)
        report = json.loads(result.stdout)
        self.assertTrue(report["capabilities"]["httpsOutbound"])
        self.assertEqual(report["capabilities"]["httpStatus"], 403)
        self.assertNotIn("private diagnostic", result.stdout + result.stderr)
        self.assertEqual(self.hits, [("GET", "/agent/manifest.json")])

    def test_untrusted_certificate_stops_before_pair(self):
        del self.site.env["SSL_CERT_FILE"]
        pair = json.dumps({"id": "1", "method": "pair", "params": {"code": self.code}})
        for command in ([*self.site.command, "doctor", *self.flags, "--self-test"], self.foreground,
                        [*self.foreground, "--pair-mode", "web", "--agent-id", self.agent_id]):
            with self.subTest(mode=command[2]):
                self.tunnels.clear()
                result = self.run_bundle(command, pair + "\n")
                self.assertNotEqual(result.returncode, 0)
                self.assertTrue(self.tunnels)
                self.assertEqual(self.hits, [])
                self.assertNotIn("awaiting_pair", result.stdout)
                report = json.loads(result.stdout)
                self.assertIs(report["ok"], False)
                self.assertTrue(report["error"]["code"])
                self.assertTrue(report["error"]["message"])
