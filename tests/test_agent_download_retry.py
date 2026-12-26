"""Exercise the published installer with isolated responses and no real network."""
import hashlib
import io
import json
from pathlib import Path
import re
import ssl
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError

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

    def install(self, *steps):
        with (
            patch.object(Path, "home", return_value=self.home),
            patch.object(sys, "argv", ["download.py", ORIGIN]),
            patch.object(sys, "stdout") as output,
            patch("time.sleep") as sleep,
            patch("urllib.request.OpenerDirector.open") as request,
        ):
            self.request, self.sleep, self.output = request, sleep, output
            request.side_effect = [Response(v) if isinstance(v, bytes) else v for v in steps]
            exec(SCRIPT, {})
            return Path(output.write.call_args_list[0].args[0]).read_bytes()

    def test_recovers_and_refetches_both_files_once(self):
        self.assertEqual(self.install(
            URLError(TimeoutError()), HTTPError(ORIGIN, 503, "", {}, None),
            MANIFEST, b"old", MANIFEST, PACKAGE,
        ), PACKAGE)
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [1, 2])
        self.assertEqual([c.args[0].split("/")[-1] for c in self.request.call_args_list],
                         ["manifest.json"] * 3 + ["byoh-agent.pyz", "manifest.json", "byoh-agent.pyz"])

    def test_failure_limits_and_redaction(self):
        for steps in (
            [TimeoutError("private")] * 3,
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
