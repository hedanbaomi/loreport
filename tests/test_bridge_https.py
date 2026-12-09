"""Exercise the distributed zipapp through a disposable TLS terminator.

Only the child processes trust this fixture certificate. It is never installed.
"""

import http.client
import re
import shutil
import ssl
import subprocess
import sys
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from bridge import client
from storage import uid


class HTTPSOnboardingTests(unittest.TestCase):
    def test_remote_plain_http_is_refused(self):
        with self.assertRaises(client.BridgeError):
            client.Server("http://untrusted.invalid")
        self.assertEqual(client.Server("https://table.example.org").origin[2], 443)

    @unittest.skipUnless(
        shutil.which("openssl"), "certificate fixture requires OpenSSL"
    )
    def test_download_pair_and_receive_over_verified_https(self):
        from test_portable_bridge import PortableBridgeTests

        site = PortableBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        upstream = urlsplit(site.origin)
        hits = set()

        class Proxy(BaseHTTPRequestHandler):
            def forward(self):
                body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
                conn = http.client.HTTPConnection(
                    upstream.hostname, upstream.port, timeout=10
                )
                try:
                    hits.add(urlsplit(self.path).path)
                    headers = {
                        k: self.headers[k]
                        for k in ("Authorization", "Content-Type")
                        if k in self.headers
                    }
                    conn.request(
                        self.command, self.path, body=body or None, headers=headers
                    )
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

            def log_message(self, *args):
                pass

        cert = site.root / "temporary.pem"
        key = site.root / "temporary.key"
        subprocess.run(
            [
                shutil.which("openssl"),
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=localhost",
                "-addext",
                "subjectAltName=DNS:localhost",
                "-keyout",
                str(key),
                "-out",
                str(cert),
            ],
            capture_output=True,
            check=True,
            timeout=20,
        )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert, key)
        proxy = ThreadingHTTPServer((upstream.hostname, 0), Proxy)
        proxy.socket = context.wrap_socket(proxy.socket, server_side=True)
        thread = threading.Thread(target=proxy.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(proxy.server_close)
        self.addCleanup(thread.join, 5)
        self.addCleanup(proxy.shutdown)
        site.origin = f"https://localhost:{proxy.server_port}"
        site.env.update(
            SSL_CERT_FILE=str(cert), NO_PROXY="localhost", no_proxy="localhost"
        )
        guide = site.owner.api("/agent/setup.md").decode()
        script = re.search(
            r"\x60{3}python\n(.+?)\n\x60{3}", guide.replace("\r\n", "\n"), re.S
        )[1]
        result = subprocess.run(
            [sys.executable, "-I", "-", site.origin],
            input=script,
            cwd=site.home,
            env=site.env,
            encoding="utf-8",
            capture_output=True,
            timeout=30,
            check=True,
        )
        bundle = Path(result.stdout.strip())
        self.assertTrue(bundle.is_relative_to(site.home))
        site.command[1] = str(bundle)
        agent = site.owner.api(
            "/api/agents", {"name": "HTTPSGuest", "requestId": uid()}
        )
        report = site.start(agent)
        self.assertEqual(report["status"], "ready")
        self.assertTrue(
            {
                "/agent/manifest.json",
                "/agent/byoh-agent.pyz",
                "/api/bridge/agent-pair-info",
                "/api/bridge/agent-pair",
                "/api/bridge/agent-enter",
                "/api/bridge/state",
            }
            <= hits
        )
