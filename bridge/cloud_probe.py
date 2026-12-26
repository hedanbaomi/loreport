"""Side-effect bounded transport checks. No pairing code or inference is needed."""

import contextlib
import errno
import os
from pathlib import Path
import re
import secrets
import socket
import sys
import tempfile

from . import client, network


def capabilities(*, probe_local=False):
    stdin = getattr(sys.stdin, "buffer", None)
    stdout = getattr(sys.stdout, "buffer", None)
    try:
        stdio = bool(stdin and stdout and stdin.readable() and stdout.writable())
    except (OSError, ValueError):
        stdio = False
    report = {
        "stdio": stdio, "foreground": stdio and hasattr(os, "getpid"),
        "unixSocket": "unknown", "httpsOutbound": "unknown",
        "cloudStdio": stdio and sys.version_info >= (3, 11),
        "persistentProcess": "unknown", "externalWake": "unknown", "coldVerified": False,
    }
    if probe_local and os.name != "nt":
        report["unixSocket"] = False
        if hasattr(socket, "AF_UNIX"):
            try:
                from multiprocessing.connection import Listener
                with tempfile.TemporaryDirectory(prefix="byoh-test-", dir=Path("/tmp").resolve()) as directory:
                    with Listener(str(Path(directory) / "probe.sock"), family="AF_UNIX"):
                        report["unixSocket"] = True
            except (OSError, ValueError, ImportError) as exc:
                report["unixSocketError"] = errno.errorcode.get(getattr(exc, "errno", None), "unavailable")
        if not report["unixSocket"] and report["cloudStdio"]:
            report["recommendedTransport"] = "cloud-stdio"
    return report


@contextlib.contextmanager
def private_input(stream):
    """Disable echo before announcing readiness. Refuse unsupported terminals."""
    if not stream.isatty():
        yield
        return
    fd = stream.fileno()
    if os.name == "nt":
        import ctypes
        import msvcrt
        handle = ctypes.c_void_p(msvcrt.get_osfhandle(fd))
        mode = ctypes.c_uint()
        kernel = ctypes.windll.kernel32
        if not kernel.GetConsoleMode(handle, ctypes.byref(mode)):
            raise OSError("console mode unavailable")
        if not kernel.SetConsoleMode(handle, mode.value & ~0x0004):
            raise OSError("cannot suppress echo")
        try:
            yield
        finally:
            kernel.SetConsoleMode(handle, mode.value)
    else:
        import termios

        saved = termios.tcgetattr(fd)
        quiet = termios.tcgetattr(fd)
        quiet[3] &= ~(termios.ECHO | termios.ECHONL | termios.ICANON)
        quiet[6][termios.VMIN] = 1
        quiet[6][termios.VTIME] = 0
        termios.tcsetattr(fd, termios.TCSAFLUSH, quiet)
        try:
            yield
        finally:
            termios.tcsetattr(fd, termios.TCSANOW, saved)


def check_workspace():
    # FileAdapter commits a response with a hard link under the real user home.
    home = Path.home()
    client.check_path(home)
    with tempfile.TemporaryDirectory(dir=home, prefix=".byoh-probe-") as name:
        folder = Path(name)
        with client.directory_lock(folder):
            source = folder / "probe"
            source.write_bytes(b"ok")
            linked = folder / "reply"
            os.link(source, linked)
            if linked.read_bytes() != b"ok":
                raise OSError("exchange unavailable")


def _v1(source, name):
    value = source.get(name)
    return isinstance(value, dict) and type(value.get("version")) is int and value["version"] == 1


def check_site(server):
    """Exercise poll and API connections before spending any pairing authority."""
    policy = server.network
    policy.start_probe()
    valid = False
    try:
        with network.scope(policy.started + policy.profile.deadline):
            manifest = client.request_json(server.base + "/agent/manifest.json", pool=server._poll_pool,
                                           limit=64 * 1024, purpose="manifest")
            if (manifest.get("package") != "/agent/byoh-agent.pyz"
                    or not isinstance(manifest.get("sha256"), str)
                    or not re.fullmatch("[0-9a-f]{64}", manifest["sha256"])):
                raise client.BridgeError("Invalid public Agent manifest.")
            live = "networkProbe" in manifest
            if live:
                if not _v1(manifest, "networkProbe"):
                    raise client.BridgeError("Unsupported network probe.")
                nonce = secrets.token_hex(16)
                response = client.request_json(server.base + "/api/bridge/health?nonce=" + nonce,
                                               pool=server._api_pool, limit=4096, purpose="health")
                if (response.get("nonce") != nonce or response.get("sha256") != manifest["sha256"]
                        or any(_v1(response, key) != _v1(manifest, key) for key in ("cloudStdio", "webPairing"))):
                    raise client.BridgeError("Live service did not match its manifest.")
            else:
                # Previous releases have no nonce endpoint. Exercise their
                # anonymous API and report the weaker check explicitly.
                guest = client.request_json(server.base + "/api/me", pool=server._api_pool,
                                            limit=64 * 1024, purpose="legacyApi")
                if "user" not in guest or guest["user"] is not None or guest.get("rooms") != []:
                    raise client.BridgeError("Invalid anonymous API response.")
            policy.receipts = live and _v1(manifest, "actionReceipt")
            valid = True
            return {"serverStatus": _v1(manifest, "cloudStdio"), "webPairing": _v1(manifest, "webPairing"),
                    "apiReachable": True, "liveVerified": live, "actionReceipt": policy.receipts}
    finally:
        policy.finish_probe(invalid=not valid)
