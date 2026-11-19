"""Linux namespace smoke check for a Harness with one exchange mount."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


class HarnessSandboxTests(unittest.TestCase):
    @unittest.skipUnless(
        sys.platform == "linux" and shutil.which("bwrap") and os.getuid() != 0,
        "requires Linux bubblewrap and a non-root operator",
    )
    def test_file_harness_only_sees_its_exchange(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            exchange = root / "exchange"
            exchange.mkdir()
            (exchange / "request.json").write_text(
                '{"job":"sandbox-smoke"}', encoding="utf-8"
            )
            outside = root / "private-other-seat.json"
            outside.write_text('{"test":"visibility marker"}', encoding="utf-8")
            command = [
                "bwrap",
                "--unshare-all",
                "--new-session",
                "--die-with-parent",
                "--clearenv",
                "--ro-bind",
                "/usr",
                "/usr",
                "--symlink",
                "usr/bin",
                "/bin",
                "--symlink",
                "usr/lib",
                "/lib",
                "--symlink",
                "usr/lib64",
                "/lib64",
                "--proc",
                "/proc",
                "--dev",
                "/dev",
                "--tmpfs",
                "/tmp",
                "--bind",
                str(exchange),
                "/exchange",
                "--remount-ro",
                "/",
                "--chdir",
                "/exchange",
                "/usr/bin/python3",
                "-c",
                """
import json
import os
import socket
import sys
from pathlib import Path

assert os.getuid() != 0
assert "BYOH_TEST_PRIVATE" not in os.environ
assert {name for _, name in socket.if_nameindex()} == {"lo"}
assert not Path(sys.argv[1]).exists()
assert not Path("/var/run/docker.sock").exists()
try:
    Path("/sandbox-outside-write").write_text("unexpected")
except OSError:
    pass
else:
    raise AssertionError("sandbox root is writable")
request = json.loads(Path("request.json").read_text())
Path("response.json").write_text(json.dumps({"text": request["job"]}))
""",
                str(outside),
            ]
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=10,
                env={**os.environ, "BYOH_TEST_PRIVATE": "synthetic visibility marker"},
            )
            if result.returncode and (
                "Operation not permitted" in result.stderr
                or "No permissions" in result.stderr
            ):
                self.skipTest("host blocked unprivileged namespaces")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                json.loads((exchange / "response.json").read_text(encoding="utf-8")),
                {"text": "sandbox-smoke"},
            )


if __name__ == "__main__":
    unittest.main()
