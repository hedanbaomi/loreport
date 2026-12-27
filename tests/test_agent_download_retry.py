"""Exercise the published installer with isolated responses and no real network."""
from email.utils import formatdate
import hashlib
import io
import json
from pathlib import Path
import re
import socket
import ssl
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import build_opener, getproxies_environment

GUIDE = Path(__file__).resolve().parents[1] / "web/agent-setup.md"
SCRIPT = re.search(r"`{3}python\n(.+?)\n`{3}", GUIDE.read_text(encoding="utf8"), re.S)[1]
ORIGIN = "https://example.invalid"
PACKAGE = b"fixture"
MANIFEST = json.dumps({
    "package": "/agent/byoh-agent.pyz",
    "sha256": hashlib.sha256(PACKAGE).hexdigest(),
}).encode()


class Response(io.BytesIO):
    status = 200

    def getheader(self, name):
        return str(len(self.getvalue()))


class DownloadRetryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name)

    def install(self, *steps, env=None, origin=ORIGIN):
        with (
            patch.object(Path, "home", return_value=self.home),
            patch.object(sys, "argv", ["download.py", origin]),
            patch.object(sys, "stdout") as output,
            patch("os.environ", env or {}),
            patch("urllib.request.getproxies", side_effect=getproxies_environment),
            patch("urllib.request.build_opener", wraps=build_opener) as opener,
            patch("random.uniform", return_value=0.25),
            patch("time.sleep") as sleep,
            patch("urllib.request.OpenerDirector.open") as request,
        ):
            self.request, self.sleep, self.output = request, sleep, output
            request.side_effect = [Response(v) if isinstance(v, bytes) else v for v in steps]
            scope = {}
            exec(SCRIPT, scope)
            self.proxies = opener.call_args.args[0].proxies
            self.assertEqual(scope["http"].addheaders, [("User-Agent", "Loreport-Agent-Setup/1.0")])
            return Path(output.write.call_args_list[0].args[0]).read_bytes()

    def test_recovers_on_third_attempt_for_each_file(self):
        self.assertEqual(self.install(
            URLError(TimeoutError()), HTTPError(ORIGIN, 503, "", {}, None), MANIFEST,
            URLError(socket.gaierror(socket.EAI_AGAIN, "temporary")), ConnectionResetError(), PACKAGE,
        ), PACKAGE)
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [1.25, 2.25, 1.25, 2.25])
        self.assertEqual([c.kwargs["timeout"] for c in self.request.call_args_list], [60] * 3 + [120] * 3)

    def test_refetches_both_files_once_within_shared_attempt_limits(self):
        self.assertEqual(self.install(
            URLError(TimeoutError()), MANIFEST, b"old", MANIFEST, ConnectionResetError(), PACKAGE,
        ), PACKAGE)
        self.assertEqual([c.args[0].split("/")[-1] for c in self.request.call_args_list],
                         ["manifest.json"] * 2 + ["byoh-agent.pyz", "manifest.json"] + ["byoh-agent.pyz"] * 2)

    def test_retry_after_is_a_minimum_and_must_fit_remaining_budget(self):
        def busy(value, status=429):
            return HTTPError(ORIGIN, status, "", {"Retry-After": value}, None)

        with patch("time.time", return_value=100):
            self.assertEqual(self.install(
                busy("4"), busy(formatdate(109, usegmt=True), 503), MANIFEST,
                busy("invalid", 408), busy("0", 502), PACKAGE,
            ), PACKAGE)
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [4, 9, 1.25, 2.25])
        with self.assertRaisesRegex(SystemExit, "预算"):
            self.install(busy("3600", 504))
        self.sleep.assert_not_called()
        self.assertEqual(self.request.call_count, 1)

    def test_deadline_includes_digest_refresh(self):
        now = [0]

        class SlowResponse(Response):
            def read(self, size):
                now[0] += 50 if self.getvalue() == MANIFEST else 110
                return super().read(size)

        with patch("time.monotonic", side_effect=lambda: now[0]):
            self.assertEqual(self.install(
                SlowResponse(MANIFEST), SlowResponse(b"old"), SlowResponse(MANIFEST), PACKAGE,
            ), PACKAGE)
        self.assertEqual([c.kwargs["timeout"] for c in self.request.call_args_list], [60, 120, 60, 90])

    def test_slow_single_read_does_not_consume_entire_install_budget(self):
        now = [0]

        class LateManifest(Response):
            def read(self, size):
                now[0] += 61
                return super().read(size)

        with patch("time.monotonic", side_effect=lambda: now[0]):
            self.assertEqual(self.install(LateManifest(b"ignored"), MANIFEST, PACKAGE), PACKAGE)
        self.assertEqual(self.request.call_count, 3)
        self.assertEqual(self.sleep.call_count, 1)

    def test_overdue_download_is_never_installed(self):
        now = [0]

        class LatePackage(Response):
            def read(self, size):
                now[0] = 301
                return super().read(size)

        with patch("time.monotonic", side_effect=lambda: now[0]), self.assertRaisesRegex(SystemExit, "超时"):
            self.install(MANIFEST, LatePackage(PACKAGE))
        self.assertFalse(any(self.home.iterdir()))

    def test_proxy_selection(self):
        for env, expected in (
            ({"HTTP_PROXY": "http://ignored"}, {}),
            ({"ALL_PROXY": "fallback"}, {"https": "http://fallback:8080"}),
            ({"HTTPS_PROXY": "upper", "https_proxy": "http://lower:3128/", "ALL_PROXY": "ignored"},
             {"https": "http://lower:3128"}),
            ({"https_proxy": "socks5://ignored", "no_proxy": ".example.invalid:443"}, {}),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(self.install(MANIFEST, PACKAGE, env=env), PACKAGE)
                self.assertEqual(self.proxies, expected)
        self.install(MANIFEST, PACKAGE, env={"ALL_PROXY": "socks://ignored"}, origin="http://[::1]:1234")
        self.assertEqual(self.proxies, {})

    def test_no_proxy_numeric_and_host_entries_match_the_bridge(self):
        for origin, no_proxy in (
            ("https://10.0.0.42", "10.0.0.0/8"), ("https://[2001:db8::1]", "[2001:db8::1]:443"),
            ("https://[2001:db8::1]", "2001:db8::/32"), ("https://example.invalid.", "example.invalid:443")
        ):
            with self.subTest(origin=origin):
                self.install(MANIFEST, PACKAGE, env={"all_proxy": "socks5://ignored", "NO_PROXY": no_proxy}, origin=origin)
                self.assertEqual(self.proxies, {})

    def test_rejects_unsupported_proxy_and_non_https_without_a_request(self):
        for proxy in ("socks5://private:123", "https://private", "http://private:0", "http://private:bad"):
            with self.subTest(proxy=proxy), self.assertRaises(SystemExit) as error:
                self.install(env={"ALL_PROXY": proxy})
            self.assertNotIn("private", str(error.exception))
            self.request.assert_not_called()
        with self.assertRaisesRegex(SystemExit, "HTTPS"):
            self.install(origin="http://example.invalid")
        self.request.assert_not_called()

    def test_failure_limits_and_redaction(self):
        for steps in (
            [TimeoutError("private")] * 3,
            [TimeoutError(), TimeoutError(), MANIFEST, b"old"],
            [MANIFEST, TimeoutError(), TimeoutError(), b"old"],
            [URLError(ConnectionRefusedError("private"))],
            [URLError(socket.gaierror(socket.EAI_NONAME, "private"))],
            [HTTPError(ORIGIN, 401, "private", {}, None)],
            [HTTPError(ORIGIN, 403, "private", {}, None)],
            [HTTPError(ORIGIN, 302, "private", {}, None)],
            [URLError(ssl.SSLCertVerificationError("private"))],
            [b"private"],
            [b" " * 65536 + MANIFEST],
            [MANIFEST, b"x" * (16 * 1024 * 1024 + 1)],
            [MANIFEST, b"old", MANIFEST, b"old"],
        ):
            with self.subTest(count=len(steps)), self.assertRaises(SystemExit) as error:
                self.install(*steps)
            self.assertNotIn("private", str(error.exception))
            self.assertEqual(self.request.call_count, len(steps))
            self.output.write.assert_not_called()
            self.assertFalse(any(self.home.iterdir()))
