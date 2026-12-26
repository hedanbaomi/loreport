"""Exercise the downloaded bridge through a real terminal with local IPC denied."""

import json
import os
import select
import subprocess
import time
import unittest

from storage import uid


DENY_BIND = """
import errno
import socket
from pathlib import Path

def deny(sock, *args, **kwargs):
    Path("listener-attempt").touch()
    raise PermissionError(errno.EPERM, "listeners disabled")

socket.socket.bind = socket.socket.listen = deny
Path("guard-loaded").touch()
"""


@unittest.skipUnless(os.name == "posix" and hasattr(os, "openpty"), "requires a POSIX terminal")
class CloudTerminalTests(unittest.TestCase):
    def setUp(self):
        from test_portable_bridge import PortableBridgeTests

        self.site = site = PortableBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        (site.home / "sitecustomize.py").write_text(DENY_BIND, encoding="utf-8")
        self.env = dict(HOME=str(site.home), PYTHONPATH=str(site.home), PYTHONNOUSERSITE="1",
                        PYTHONUTF8="1", NO_PROXY="*", PATH=os.defpath)
        self.attempt = site.home / "listener-attempt"

    def test_detect_permission_denied(self):
        result = subprocess.run([*self.site.command, "detect"], cwd=self.site.home, env=self.env,
                                input=b"", capture_output=True, timeout=15, check=True)
        caps = json.loads(result.stdout)["capabilities"]
        self.assertTrue(self.attempt.exists())
        self.assertIs(caps["unixSocket"], False)
        self.assertEqual(caps["unixSocketError"], "EPERM")
        self.assertEqual(caps["recommendedTransport"], "cloud-stdio")
        doctor = subprocess.run([*self.site.command, "doctor", "--server", self.site.origin],
                                cwd=self.site.home, env=self.env, capture_output=True, input=b"", timeout=15)
        self.assertNotEqual(doctor.returncode, 0)
        self.assertEqual(json.loads(doctor.stdout)["capabilities"]["unixSocketError"], "EPERM")
        self.attempt.unlink()
        result = subprocess.run([*self.site.command, "doctor", "--server", self.site.origin,
                                 "--transport", "cloud-stdio", "--self-test"], cwd=self.site.home,
                                env=self.env, capture_output=True, input=b"", timeout=15, check=True)
        self.assertTrue(json.loads(result.stdout)["ok"])
        self.assertFalse(self.attempt.exists())

    def test_shutdown(self):
        self.run_terminal(eof=False)

    def test_ctrl_d(self):
        self.run_terminal(eof=True)

    def run_terminal(self, *, eof):
        import termios

        site = self.site
        agent = site.owner.api("/api/agents", {"name": "Terminal", "requestId": uid()})
        code = site.owner.api(f"/api/agents/{agent['id']}/pair", {"requestId": uid()})["code"].encode()
        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        saved = termios.tcgetattr(slave)
        self.assertTrue(saved[3] & termios.ECHO)
        command = [*site.command, "--server", site.origin, "--transport", "cloud-stdio",
                   "--foreground", "--token-store", "memory"]
        proc = subprocess.Popen(command, cwd=site.home, env=self.env, stdin=slave, stdout=slave, stderr=slave)
        self.addCleanup(proc.wait, timeout=5)
        self.addCleanup(proc.kill)
        pending = bytearray()

        def read():
            deadline = time.monotonic() + 15
            while b"\n" not in pending:
                if not select.select([master], [], [], max(0, deadline - time.monotonic()))[0]:
                    self.fail("Timed out waiting for terminal response")
                pending.extend(os.read(master, 65536))
            self.assertFalse(code in pending, "Pairing code echoed to terminal")
            line, _, rest = pending.partition(b"\n")
            pending[:] = rest
            return json.loads(line)

        self.assertEqual(read()["event"], "awaiting_pair")
        self.assertFalse(termios.tcgetattr(slave)[3] & (termios.ECHO | termios.ECHONL | termios.ICANON))
        os.write(master, b'{"id":1,"method":"pair","params":{"code":"' + code + b'"}}\n')
        self.assertTrue(read()["result"]["paired"])
        # Split a multibyte character. The complete frame must reach method dispatch.
        frame = '{"id":2,"method":"测试"}\n'.encode()
        split = frame.index("测".encode()) + 1
        os.write(master, frame[:split])
        self.assertFalse(select.select([master], [], [], 0.1)[0])
        os.write(master, frame[split:])
        self.assertEqual(read()["error"]["code"], "unknown_method")
        if eof:
            os.write(master, b"\x04")
        else:
            os.write(master, b'{"id":3,"method":"shutdown"}\n')
            self.assertTrue(read()["result"]["stopping"])
        self.assertEqual(proc.wait(timeout=15), 0)
        self.assertEqual(termios.tcgetattr(slave), saved)
        self.assertTrue((site.home / "guard-loaded").exists())
        self.assertFalse(self.attempt.exists())
        self.assertFalse(pending or select.select([master], [], [], 0)[0], "Unexpected terminal output")
