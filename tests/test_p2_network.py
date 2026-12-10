"""Tests for P2-1 HTTP/1.1 keep-alive pooling, TLS reuse, and poll interruption."""

import asyncio
import errno
import json
import os
import select
import shutil
import socket
import ssl
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import room
from bridge import client
from bridge.client import (
    BridgeError,
    FileAdapter,
    HostPolicy,
    HTTPFailure,
    Memory,
    PollInterrupted,
    Server,
    TransportError,
    process_once,
    request_data,
    request_json,
)
from server import make_server
from storage import load_room, uid
from test_room import Player


def _make_self_signed_cert(root: Path):
    cert = root / "localhost.pem"
    key = root / "localhost.key"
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
    return cert, key


class _CountingForwarder:
    """Async TCP (optionally TLS-terminating) stream forwarder preserving HTTP/1.1 keep-alive."""

    def __init__(self, upstream_host, upstream_port, *, ssl_context=None):
        self.upstream_host = upstream_host
        self.upstream_port = upstream_port
        self.ssl_context = ssl_context
        self.connections = 0
        self.client_ports = []
        self._lock = threading.Lock()
        self._ready = threading.Event()
        self._loop = None
        self._stop = None
        self.port = None
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()
        if not self._ready.wait(timeout=5):
            raise RuntimeError("forwarder did not start")
        return self

    def close(self):
        if self._loop is not None and self._stop is not None:
            self._loop.call_soon_threadsafe(self._stop.set)
        self._thread.join(timeout=5)

    def _run(self):
        asyncio.run(self._serve())

    async def _pipe(self, reader, writer):
        try:
            while True:
                data = await reader.read(65536)
                if not data:
                    break
                writer.write(data)
                await writer.drain()
        except (OSError, asyncio.CancelledError):
            pass
        finally:
            try:
                if writer.can_write_eof():
                    writer.write_eof()
            except OSError:
                pass

    async def _handle(self, reader, writer):
        peer = writer.get_extra_info("peername")
        with self._lock:
            self.connections += 1
            if peer:
                self.client_ports.append(peer[1])
        up_writer = None
        try:
            up_reader, up_writer = await asyncio.open_connection(
                self.upstream_host, self.upstream_port
            )
            await asyncio.gather(
                self._pipe(reader, up_writer),
                self._pipe(up_reader, writer),
                return_exceptions=True,
            )
        except OSError:
            pass
        finally:
            for stream in (up_writer, writer):
                if stream is not None:
                    try:
                        stream.close()
                    except OSError:
                        pass

    async def _serve(self):
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        srv = await asyncio.start_server(
            self._handle, "127.0.0.1", 0, ssl=self.ssl_context
        )
        self.port = srv.sockets[0].getsockname()[1]
        self._ready.set()
        try:
            async with srv:
                await self._stop.wait()
        finally:
            pass


class _ScriptedRawHTTPServer:
    """Raw TCP server for exact HTTP/1.1 keep-alive, EOF, RST, redirect, and size tests."""

    def __init__(self, handler):
        self.handler = handler
        self.accepted = 0
        self._lock = threading.Lock()
        self._sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._sock.bind(("127.0.0.1", 0))
        self._sock.listen(16)
        self._sock.settimeout(0.2)
        self.port = self._sock.getsockname()[1]
        self._stop = threading.Event()
        self._threads = []
        self._accept_thread = threading.Thread(target=self._accept_loop, daemon=True)

    def start(self):
        self._accept_thread.start()
        return self

    def close(self):
        self._stop.set()
        try:
            self._sock.close()
        except OSError:
            pass
        self._accept_thread.join(timeout=5)
        for thread in self._threads:
            thread.join(timeout=2)

    def _accept_loop(self):
        while not self._stop.is_set():
            try:
                conn, addr = self._sock.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            with self._lock:
                self.accepted += 1
                conn_id = self.accepted
            t = threading.Thread(
                target=self._serve_conn, args=(conn, conn_id), daemon=True
            )
            self._threads.append(t)
            t.start()

    def _serve_conn(self, conn, conn_id):
        try:
            self.handler(conn, conn_id, self._stop)
        finally:
            try:
                conn.close()
            except OSError:
                pass


def _read_http_request(conn):
    buf = bytearray()
    conn.settimeout(5.0)
    while b"\r\n\r\n" not in buf:
        chunk = conn.recv(4096)
        if not chunk:
            return None
        buf.extend(chunk)
    head, rest = bytes(buf).split(b"\r\n\r\n", 1)
    lines = head.decode("latin-1").split("\r\n")
    method, path, _ = lines[0].split(" ", 2)
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    length = int(headers.get("content-length", "0"))
    body = bytearray(rest)
    while len(body) < length:
        chunk = conn.recv(4096)
        if not chunk:
            break
        body.extend(chunk)
    return method, path, headers, bytes(body[:length])


def _send_json_response(conn, status, obj, *, close=False, extra_headers=()):
    body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    lines = [
        f"HTTP/1.1 {status} OK",
        "Content-Type: application/json",
        f"Content-Length: {len(body)}",
        "Connection: close" if close else "Connection: keep-alive",
        *extra_headers,
        "",
        "",
    ]
    conn.sendall("\r\n".join(lines).encode("latin-1") + body)


class LiveServerMixin:
    def start_live_server(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.http = make_server("127.0.0.1", 0, self.root / "server.sqlite")
        thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)
        self.app = self.http.app
        self.direct_origin = f"http://127.0.0.1:{self.http.server_port}"
        self.browser = Player(self.direct_origin)
        self.owner = self.browser.api(
            "/api/register", {"name": "KP", "password": "fixture-password"}
        )["user"]
        with self.app.db.transaction(True) as con:
            self.room_id = room.create(con, self.owner, {"name": "NetRoom"})["id"]
            state = load_room(con, self.room_id)
            self.kp = next(iter(state["seats"]))
            result = self.app.action(
                con,
                state,
                state["seats"][self.kp],
                {
                    "op": "seat.add",
                    "id": "create-ai",
                    "data": {"name": "Bot", "persona": "persona"},
                },
            )
            self.seat, self.credential = result["seat"], result["credential"]

    def human(self, op, data):
        with self.app.db.transaction(True) as con:
            state = load_room(con, self.room_id)
            return self.app.action(
                con,
                state,
                state["seats"][self.kp],
                {"op": op, "data": data, "id": uuid.uuid4().hex},
            )

    def connect_seat_server(self, origin):
        server = Server(origin)
        self.addCleanup(server.close)
        identity = server.identify(self.credential)
        memory = Memory(self.root / ("mem-" + uuid.uuid4().hex[:8]))
        memory.root.mkdir()
        memory.initialize(identity)
        server.connect(self.credential, memory.manifest())
        return server, memory, identity


class NetworkTransportUnitTests(unittest.TestCase):
    def test_one_shot_sends_connection_close_and_ignores_proxy(self):
        seen_headers = []
        ports = []

        def handle(conn, conn_id, _stop):
            req = _read_http_request(conn)
            if req is None:
                return
            _, _, headers, _ = req
            seen_headers.append(headers)
            ports.append(conn.getpeername()[1])
            _send_json_response(conn, 200, {"ok": True}, close=True)

        srv = _ScriptedRawHTTPServer(handle).start()
        self.addCleanup(srv.close)
        url = f"http://127.0.0.1:{srv.port}/ping"
        with patch.dict(
            os.environ,
            {"HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1"},
        ):
            self.assertEqual(request_json(url), {"ok": True})
            self.assertEqual(request_json(url), {"ok": True})
        self.assertEqual(srv.accepted, 2)
        self.assertEqual(
            [h.get("connection") for h in seen_headers], ["close", "close"]
        )

    def test_redirect_refused_closes_connection_and_never_follows(self):
        seen_paths = []

        def handle(conn, conn_id, _stop):
            while True:
                req = _read_http_request(conn)
                if req is None:
                    return
                _, path, _, _ = req
                seen_paths.append(path)
                code = int(path.strip("/"))
                _send_json_response(
                    conn,
                    code,
                    {"moved": True},
                    close=False,
                    extra_headers=("Location: /redirect-target",),
                )

        srv = _ScriptedRawHTTPServer(handle).start()
        self.addCleanup(srv.close)
        server = Server(f"http://127.0.0.1:{srv.port}")
        self.addCleanup(server.close)
        for code in (301, 302, 307, 308):
            with self.assertRaisesRegex(BridgeError, "redirect refused") as ctx:
                request_json(
                    f"http://127.0.0.1:{srv.port}/{code}",
                    pool=server._api_pool,
                    retry_stale=True,
                )
            self.assertNotIsInstance(ctx.exception, HTTPFailure)
            self.assertNotIsInstance(ctx.exception, TransportError)
            self.assertEqual(len(server._api_pool._idle), 0)
        self.assertEqual(seen_paths, ["/301", "/302", "/307", "/308"])
        self.assertEqual(srv.accepted, 4)

    def test_http_errors_and_response_size_cap_close_connection(self):
        def handle(conn, conn_id, _stop):
            while True:
                req = _read_http_request(conn)
                if req is None:
                    return
                _, path, _, _ = req
                if path == "/err401":
                    _send_json_response(conn, 401, {"error": "unauth"}, close=False)
                elif path == "/err503":
                    _send_json_response(conn, 503, {"error": "busy"}, close=False)
                elif path == "/big":
                    body = b"x" * 65
                    headers = (
                        "HTTP/1.1 200 OK\r\n"
                        "Content-Type: application/octet-stream\r\n"
                        f"Content-Length: {len(body)}\r\n"
                        "Connection: keep-alive\r\n\r\n"
                    ).encode("latin-1")
                    conn.sendall(headers + body)
                elif path == "/exact":
                    body = b"y" * 64
                    headers = (
                        "HTTP/1.1 200 OK\r\n"
                        "Content-Type: application/octet-stream\r\n"
                        f"Content-Length: {len(body)}\r\n"
                        "Connection: keep-alive\r\n\r\n"
                    ).encode("latin-1")
                    conn.sendall(headers + body)

        srv = _ScriptedRawHTTPServer(handle).start()
        self.addCleanup(srv.close)
        server = Server(f"http://127.0.0.1:{srv.port}")
        self.addCleanup(server.close)

        for path, code in (("/err401", 401), ("/err503", 503)):
            with self.assertRaises(HTTPFailure) as ctx:
                request_json(
                    f"http://127.0.0.1:{srv.port}{path}",
                    pool=server._api_pool,
                    retry_stale=True,
                )
            self.assertEqual(ctx.exception.status, code)
            self.assertEqual(len(server._api_pool._idle), 0)

        with self.assertRaisesRegex(BridgeError, "response too large"):
            request_data(
                f"http://127.0.0.1:{srv.port}/big",
                limit=64,
                pool=server._api_pool,
                retry_stale=True,
            )
        self.assertEqual(len(server._api_pool._idle), 0)

        body, ctype = request_data(
            f"http://127.0.0.1:{srv.port}/exact",
            limit=64,
            pool=server._api_pool,
            retry_stale=True,
        )
        self.assertEqual(body, b"y" * 64)
        self.assertEqual(ctype, "application/octet-stream")
        self.assertEqual(len(server._api_pool._idle), 1)
        # Subsequent request reuses that exact connection.
        accepted_before = srv.accepted
        body2, _ = request_data(
            f"http://127.0.0.1:{srv.port}/exact",
            limit=64,
            pool=server._api_pool,
            retry_stale=True,
        )
        self.assertEqual(body2, b"y" * 64)
        self.assertEqual(srv.accepted, accepted_before)

    def test_http10_will_close_never_reuses_socket(self):
        client_ports = []

        class HTTP10Handler(BaseHTTPRequestHandler):
            # BaseHTTPRequestHandler defaults to HTTP/1.0 (will_close=True).
            def do_GET(self):
                client_ports.append(self.client_address[1])
                body = json.dumps({"view": {"events": []}, "cursor": 1}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), HTTP10Handler)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

        server = Server(f"http://127.0.0.1:{srv.server_port}")
        self.addCleanup(server.close)
        server.lease = "lease-10"
        for _ in range(3):
            res = server.state()
            self.assertEqual(res["cursor"], 1)
            self.assertEqual(len(server._api_pool._idle), 0)
        self.assertEqual(len(client_ports), 3)
        self.assertEqual(len(set(client_ports)), 3)

    def test_api_pool_lifo_cap_and_idle_ttl_eviction(self):
        gate = threading.Event()
        entered = threading.Barrier(3, timeout=5)
        conn_ids_by_path = {}
        lock = threading.Lock()

        def handle(conn, conn_id, _stop):
            while True:
                req = _read_http_request(conn)
                if req is None:
                    return
                _, path, _, _ = req
                if path.startswith("/hold/"):
                    entered.wait()
                    gate.wait(timeout=5)
                with lock:
                    conn_ids_by_path.setdefault(path, []).append(conn_id)
                _send_json_response(conn, 200, {"conn": conn_id}, close=False)

        srv = _ScriptedRawHTTPServer(handle).start()
        self.addCleanup(srv.close)
        server = Server(f"http://127.0.0.1:{srv.port}")
        self.addCleanup(server.close)
        base = f"http://127.0.0.1:{srv.port}"

        results = []

        def worker(idx):
            results.append(
                request_json(
                    f"{base}/hold/{idx}", pool=server._api_pool, retry_stale=True
                )
            )

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(3)]
        for t in threads:
            t.start()
        time.sleep(0.05)
        gate.set()
        for t in threads:
            t.join(timeout=5)
        self.assertEqual(len(results), 3)
        # Max 2 idle connections retained in _api_pool.
        self.assertEqual(len(server._api_pool._idle), 2)
        newest_conn_sock = server._api_pool._idle[-1][0].sock
        newest_lport = newest_conn_sock.getsockname()[1]

        # LIFO: next request reuses the most recently returned connection.
        r1 = request_json(f"{base}/lifo", pool=server._api_pool, retry_stale=True)
        self.assertEqual(server._api_pool._idle[-1][0].sock.getsockname()[1], newest_lport)
        r2 = request_json(f"{base}/lifo2", pool=server._api_pool, retry_stale=True)
        self.assertEqual(r1["conn"], r2["conn"])

        # Idle TTL eviction opens a fresh connection after TTL expires.
        server._api_pool.idle_ttl = 0.05
        time.sleep(0.08)
        accepted_before = srv.accepted
        r3 = request_json(f"{base}/after-ttl", pool=server._api_pool, retry_stale=True)
        self.assertEqual(srv.accepted, accepted_before + 1)
        self.assertNotEqual(r3["conn"], r2["conn"])

    def test_stale_keepalive_retries_once_for_retryable_endpoints_only(self):
        # Mode: after serving 1st request on conn_id, close socket so
        # the cached idle socket becomes stale on next use.
        mode = {"action": "close_after_first", "calls": []}
        rst_gate = threading.Event()
        rst_sent = threading.Event()
        lock = threading.Lock()

        def handle(conn, conn_id, _stop):
            served = 0
            while True:
                req = _read_http_request(conn)
                if req is None:
                    return
                method, path, _, _ = req
                with lock:
                    mode["calls"].append((conn_id, method, path))
                    action = mode["action"]
                if action == "always_drop":
                    return
                if action == "timeout":
                    time.sleep(0.4)
                    return
                _send_json_response(conn, 200, {"ok": True, "conn": conn_id}, close=False)
                served += 1
                if action == "close_after_first" and served == 1:
                    return
                if action == "rst_on_signal" and served == 1:
                    rst_gate.wait(timeout=5)
                    conn.setsockopt(
                        socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0)
                    )
                    conn.close()
                    rst_sent.set()
                    return

        srv = _ScriptedRawHTTPServer(handle).start()
        self.addCleanup(srv.close)
        server = Server(f"http://127.0.0.1:{srv.port}")
        self.addCleanup(server.close)
        server.lease = "lease-stale"

        # 1. Warm pool with identify (served on conn 1, then server closes conn 1).
        self.assertEqual(server.identify("cred")["conn"], 1)
        time.sleep(0.05)  # allow FIN to arrive so conn 1 is genuinely stale
        # Retryable endpoints recover automatically on fresh connection via 1 retry!
        retryable_calls = [
            lambda: server.state(),
            lambda: server.heartbeat(1),
            lambda: server.action("bridge.status", {"status": "online"}, "id-1"),
            lambda: server.agent_report("tok", {"bridge": {"state": "ready"}}),
            lambda: server.agent_target("tok"),
            lambda: server.pair_info("code"),
            lambda: server.pair_agent_info("code"),
            lambda: server.identify("cred"),
        ]
        prev_conn = 1
        for call in retryable_calls:
            res = call()
            self.assertGreater(res["conn"], prev_conn)
            prev_conn = res["conn"]
            time.sleep(0.05)

        # 2. TCP RST on an idle reused socket also retries once and succeeds.
        server._api_pool.close()
        mode["action"] = "rst_on_signal"
        res_warm = server.state()
        self.assertEqual(len(server._api_pool._idle), 1)
        rst_gate.set()
        self.assertTrue(rst_sent.wait(timeout=5))
        time.sleep(0.05)
        mode["action"] = "keep_open"
        res_after_rst = server.action("bridge.status", {"status": "online"}, "id-2")
        self.assertGreater(res_after_rst["conn"], res_warm["conn"])

        # 3. Non-retryable endpoints NEVER auto-retry on a stale reused connection!
        server._api_pool.close()
        mode["action"] = "close_after_first"
        non_retryable = [
            lambda: server.pair_agent("code", {}),
            lambda: server.redeem("code", {}),
            lambda: server.enter_agent(
                "tok", {"room": "r", "seat": "s", "generation": 1}, {}
            ),
            lambda: server.connect("cred", {}),
            lambda: server.handover("cred"),
        ]
        for call in non_retryable:
            # Put a stale connection in _api_pool first.
            server.state()
            time.sleep(0.05)
            accepted_before = srv.accepted
            with self.assertRaises(TransportError):
                call()
            # Must NOT have opened a fresh retry connection!
            self.assertEqual(srv.accepted, accepted_before)

        # 4. Fresh connection failure (reused=False) NEVER retries even when retry_stale=True.
        server._api_pool.close()
        mode["action"] = "always_drop"
        accepted_before = srv.accepted
        with self.assertRaises(TransportError):
            server.state()
        self.assertEqual(srv.accepted, accepted_before + 1)

        # 5. TimeoutError on a reused connection is NOT retried.
        mode["action"] = "keep_open"
        server.state()
        self.assertEqual(len(server._api_pool._idle), 1)
        mode["action"] = "timeout"
        accepted_before = srv.accepted
        with self.assertRaises(TransportError):
            server.agent_report("tok", {}, timeout=0.08)
        self.assertEqual(srv.accepted, accepted_before)

    def test_stale_keepalive_retry_on_poll_pool(self):
        def handle(conn, conn_id, _stop):
            req = _read_http_request(conn)
            if req is None:
                return
            _send_json_response(
                conn,
                200,
                {"view": {"events": []}, "cursor": conn_id, "jobs": [], "control": []},
                close=False,
            )
            # Immediately close after first poll response so conn becomes stale.

        srv = _ScriptedRawHTTPServer(handle).start()
        self.addCleanup(srv.close)
        server = Server(f"http://127.0.0.1:{srv.port}")
        self.addCleanup(server.close)
        server.lease = "lease-poll"

        r1 = server.state(1, wait=1)
        self.assertEqual(r1["cursor"], 1)
        self.assertEqual(len(server._poll_pool._idle), 1)
        time.sleep(0.05)
        r2 = server.state(1, wait=1)
        self.assertEqual(r2["cursor"], 2)
        self.assertEqual(srv.accepted, 2)

    def test_interrupt_poll_wakes_silent_peer_under_500ms(self):
        gate = threading.Event()
        parked = threading.Event()

        class SilentHandler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                if "wait=20" in self.path:
                    parked.set()
                    gate.wait(timeout=10)
                body = json.dumps(
                    {"view": {"events": []}, "cursor": 1, "jobs": [], "control": []}
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        class QuietHTTPServer(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                pass

        srv = QuietHTTPServer(("127.0.0.1", 0), SilentHandler)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.addCleanup(gate.set)

        server = Server(f"http://127.0.0.1:{srv.server_port}")
        self.addCleanup(server.close)
        server.lease = "lease-silent"

        # Idle interrupt_poll() is a safe no-op.
        server.interrupt_poll()

        errors = []

        def run_poll():
            try:
                server.state(1, wait=20)
            except BaseException as exc:
                errors.append(exc)

        poll_thread = threading.Thread(target=run_poll, daemon=True)
        poll_thread.start()
        self.assertTrue(parked.wait(timeout=5))
        t0 = time.monotonic()
        server.interrupt_poll()
        poll_thread.join(timeout=2)
        elapsed = time.monotonic() - t0

        self.assertFalse(poll_thread.is_alive())
        self.assertLess(elapsed, 0.5)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], PollInterrupted)
        self.assertIsInstance(errors[0], BridgeError)
        self.assertNotIsInstance(errors[0], TransportError)
        self.assertEqual(len(server._poll_pool._idle), 0)

    def test_interrupt_poll_during_connect_race_aborts_immediately(self):
        # Interrupt arrives after _poll_gen advances but before on_socket runs.
        server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server_sock.bind(("127.0.0.1", 0))
        server_sock.listen(1)
        port = server_sock.getsockname()[1]
        self.addCleanup(server_sock.close)

        server = Server(f"http://127.0.0.1:{port}")
        self.addCleanup(server.close)
        server.lease = "lease-race"

        orig_connect = client._HTTPConnection.connect

        def racing_connect(conn_self):
            # Trigger interrupt_poll() BEFORE super().connect() invokes on_socket!
            server.interrupt_poll()
            orig_connect(conn_self)

        with patch.object(client._HTTPConnection, "connect", racing_connect):
            with self.assertRaises(PollInterrupted):
                server.state(1, wait=20)
        self.assertEqual(len(server._poll_pool._idle), 0)

    def test_interrupt_poll_during_stalled_tls_handshake_aborts_under_500ms(self):
        client_hello = []
        hello_seen = threading.Event()
        peer_release = threading.Event()
        peer_eof = threading.Event()

        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        port = listener.getsockname()[1]
        self.addCleanup(listener.close)
        self.addCleanup(peer_release.set)

        def stall_after_client_hello():
            listener.settimeout(5.0)
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            try:
                conn.settimeout(5.0)
                data = conn.recv(4096)
                client_hello.append(data)
                hello_seen.set()
                # Hold peer socket open silently until test releases it;
                # poll thread must abort WITHOUT closing the peer first.
                peer_release.wait(timeout=10.0)
                conn.settimeout(0.5)
                try:
                    if conn.recv(1) == b"":
                        peer_eof.set()
                except OSError:
                    peer_eof.set()
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

        peer_thread = threading.Thread(target=stall_after_client_hello, daemon=True)
        peer_thread.start()
        self.addCleanup(peer_thread.join, 5)

        server = Server(f"https://127.0.0.1:{port}")
        self.addCleanup(server.close)
        server.lease = "lease-tls-stall"

        errors = []
        poll_thread = threading.Thread(
            target=lambda: _capture(errors, lambda: server.state(1, wait=20)),
            daemon=True,
        )
        poll_thread.start()
        self.assertTrue(hello_seen.wait(timeout=5.0))
        self.assertTrue(client_hello and client_hello[0].startswith(b"\x16\x03"))
        self.assertTrue(poll_thread.is_alive())
        self.assertFalse(peer_release.is_set())

        t0 = time.monotonic()
        server.interrupt_poll()
        poll_thread.join(timeout=2.0)
        elapsed = time.monotonic() - t0

        self.assertFalse(poll_thread.is_alive())
        self.assertFalse(peer_release.is_set())
        self.assertLess(elapsed, 0.5)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], PollInterrupted)
        self.assertNotIsInstance(errors[0], TransportError)
        self.assertEqual(len(server._poll_pool._idle), 0)

        # Verify the worker closed its TLS socket cleanly in its own thread.
        peer_release.set()
        self.assertTrue(peer_eof.wait(timeout=2.0))

    def test_interrupt_poll_during_stalled_tcp_connect_aborts_and_closes_socket(self):
        real_socket_cls = socket.socket
        real_select = select.select
        in_progress = getattr(errno, "WSAEWOULDBLOCK", errno.EWOULDBLOCK)

        for scheme in ("http", "https"):
            with self.subTest(scheme=scheme):
                connect_started = threading.Event()
                stalled_socks = []
                select_checks = {"wlist": False, "xlist": False}

                class _StalledConnectSocket(real_socket_cls):
                    def __init__(self, *args, **kwargs):
                        super().__init__(*args, **kwargs)
                        self.was_blocking_at_connect = None
                        self.was_closed = False

                    def connect_ex(self, address):
                        self.was_blocking_at_connect = self.getblocking()
                        stalled_socks.append(self)
                        connect_started.set()
                        return in_progress

                    def close(self):
                        self.was_closed = True
                        super().close()

                def filtered_select(rlist, wlist, xlist, timeout=None):
                    stalled_set = set(stalled_socks)
                    if stalled_set and (
                        any(s in stalled_set for s in wlist)
                        or any(s in stalled_set for s in xlist)
                    ):
                        if any(s in stalled_set for s in wlist):
                            select_checks["wlist"] = True
                        if any(s in stalled_set for s in xlist):
                            select_checks["xlist"] = True
                        return real_select(
                            rlist,
                            [s for s in wlist if s not in stalled_set],
                            [s for s in xlist if s not in stalled_set],
                            timeout,
                        )
                    return real_select(rlist, wlist, xlist, timeout)

                server = Server(f"{scheme}://127.0.0.1:1")
                self.addCleanup(server.close)
                server.lease = f"lease-tcp-stall-{scheme}"

                errors = []
                with (
                    patch.object(client.socket, "socket", _StalledConnectSocket),
                    patch.object(client.select, "select", filtered_select),
                ):
                    poll_thread = threading.Thread(
                        target=lambda: _capture(
                            errors, lambda: server.state(1, wait=20)
                        ),
                        daemon=True,
                    )
                    poll_thread.start()
                    self.assertTrue(connect_started.wait(timeout=5.0))
                    self.assertTrue(poll_thread.is_alive())

                    t0 = time.monotonic()
                    server.interrupt_poll()
                    poll_thread.join(timeout=2.0)
                    elapsed = time.monotonic() - t0

                self.assertFalse(poll_thread.is_alive())
                self.assertLess(elapsed, 0.5)
                self.assertEqual(len(errors), 1)
                self.assertIsInstance(errors[0], PollInterrupted)
                self.assertNotIsInstance(errors[0], TransportError)
                self.assertEqual(len(stalled_socks), 1)
                self.assertFalse(stalled_socks[0].was_blocking_at_connect)
                self.assertTrue(stalled_socks[0].was_closed)
                self.assertEqual(stalled_socks[0].fileno(), -1)
                self.assertTrue(select_checks["wlist"])
                self.assertTrue(select_checks["xlist"])
                self.assertEqual(len(server._poll_pool._idle), 0)

    def test_stalled_tls_handshake_times_out_with_connect_timeout(self):
        peer_release = threading.Event()
        hellos = []
        eof_events = []

        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(4)
        port = listener.getsockname()[1]
        self.addCleanup(listener.close)
        self.addCleanup(peer_release.set)

        def accept_two_stalls():
            listener.settimeout(5.0)
            conns = []
            try:
                for _ in range(2):
                    try:
                        conn, _ = listener.accept()
                    except OSError:
                        break
                    conns.append(conn)
                    conn.settimeout(2.0)
                    data = conn.recv(4096)
                    hellos.append(data)
                    eof_seen = threading.Event()
                    eof_events.append(eof_seen)

                    def wait_eof(c=conn, ev=eof_seen):
                        try:
                            c.settimeout(2.0)
                            if c.recv(1) == b"":
                                ev.set()
                        except OSError:
                            ev.set()

                    threading.Thread(target=wait_eof, daemon=True).start()
                peer_release.wait(timeout=10.0)
            finally:
                for c in conns:
                    try:
                        c.close()
                    except OSError:
                        pass

        peer_thread = threading.Thread(target=accept_two_stalls, daemon=True)
        peer_thread.start()
        self.addCleanup(peer_thread.join, 5)

        server = Server(f"https://127.0.0.1:{port}")
        self.addCleanup(server.close)
        server.lease = "lease-tls-timeout"

        with patch.object(client, "CONNECT_TIMEOUT", 0.2):
            # 1. _PollPool (wait=20 -> HTTP timeout=35s) must time out handshake in ~0.2s.
            t0 = time.monotonic()
            with self.assertRaises(TransportError) as ctx:
                server.state(1, wait=20)
            elapsed_poll = time.monotonic() - t0
            self.assertIsInstance(ctx.exception.__cause__, TimeoutError)
            self.assertLess(elapsed_poll, 1.5)
            self.assertEqual(len(server._poll_pool._idle), 0)

            # 2. _api_pool (default timeout=30s) also bounds handshake by CONNECT_TIMEOUT.
            t0 = time.monotonic()
            with self.assertRaises(TransportError) as ctx2:
                server.state()
            elapsed_api = time.monotonic() - t0
            self.assertIsInstance(ctx2.exception.__cause__, TimeoutError)
            self.assertLess(elapsed_api, 1.5)
            self.assertEqual(len(server._api_pool._idle), 0)

        self.assertEqual(len(hellos), 2)
        for hello in hellos:
            self.assertTrue(hello.startswith(b"\x16\x03"))
        for ev in eof_events:
            self.assertTrue(ev.wait(timeout=2.0))
        peer_release.set()

    def test_connect_exceptional_so_error_falls_back_to_next_address(self):
        def handle(conn, conn_id, _stop):
            req = _read_http_request(conn)
            if req is None:
                return
            _send_json_response(
                conn,
                200,
                {"view": {"events": []}, "cursor": 7, "jobs": [], "control": []},
                close=False,
            )

        srv = _ScriptedRawHTTPServer(handle).start()
        self.addCleanup(srv.close)

        real_socket_cls = socket.socket
        real_select = select.select
        in_progress = getattr(errno, "WSAEWOULDBLOCK", errno.EWOULDBLOCK)
        failed_socks = []
        call_count = {"connect_ex": 0}

        class _FailFirstSocket(real_socket_cls):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.was_closed = False

            def connect_ex(self, address):
                call_count["connect_ex"] += 1
                if call_count["connect_ex"] == 1:
                    failed_socks.append(self)
                    return in_progress
                return super().connect_ex(address)

            def getsockopt(self, level, optname, *args):
                if (
                    self in failed_socks
                    and level == socket.SOL_SOCKET
                    and optname == socket.SO_ERROR
                ):
                    return errno.ECONNREFUSED
                return super().getsockopt(level, optname, *args)

            def close(self):
                self.was_closed = True
                super().close()

        def select_with_exceptional(rlist, wlist, xlist, timeout=None):
            for s in failed_socks:
                if s in xlist:
                    return ([], [], [s])
            return real_select(rlist, wlist, xlist, timeout)

        two_addrs = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", srv.port)),
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", srv.port)),
        ]

        with patch.object(client, "is_loopback", return_value=True):
            server = Server(f"http://dualstack.test:{srv.port}")
        self.addCleanup(server.close)
        server.lease = "lease-fallback"

        with (
            patch.object(client.socket, "getaddrinfo", return_value=two_addrs),
            patch.object(client.socket, "socket", _FailFirstSocket),
            patch.object(client.select, "select", select_with_exceptional),
        ):
            res = server.state(1, wait=1)

        self.assertEqual(res["cursor"], 7)
        self.assertEqual(call_count["connect_ex"], 2)
        self.assertEqual(len(failed_socks), 1)
        self.assertTrue(failed_socks[0].was_closed)
        self.assertEqual(failed_socks[0].fileno(), -1)

    def test_numeric_ip_bypasses_getaddrinfo_and_dns_thread(self):
        def handle(conn, conn_id, _stop):
            while True:
                req = _read_http_request(conn)
                if req is None:
                    return
                _send_json_response(
                    conn,
                    200,
                    {"view": {"events": []}, "cursor": conn_id, "jobs": [], "control": []},
                    close=False,
                )

        srv = _ScriptedRawHTTPServer(handle).start()
        self.addCleanup(srv.close)

        real_thread = threading.Thread
        dns_threads = []

        def tracking_thread(*args, **kwargs):
            if kwargs.get("name") == "bridge-dns":
                dns_threads.append((args, kwargs))
            return real_thread(*args, **kwargs)

        with (
            patch.object(
                client.socket,
                "getaddrinfo",
                side_effect=AssertionError("numeric IP must bypass getaddrinfo"),
            ),
            patch.object(client.threading, "Thread", side_effect=tracking_thread),
        ):
            deadline = time.monotonic() + 5.0
            self.assertEqual(
                client._resolve_host_interruptible(
                    "127.0.0.1", srv.port, deadline, None, None
                ),
                [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", srv.port))],
            )
            if socket.has_ipv6:
                expected_v6 = [
                    (
                        socket.AF_INET6,
                        socket.SOCK_STREAM,
                        0,
                        "",
                        ("::1", srv.port, 0, 0),
                    )
                ]
                self.assertEqual(
                    client._resolve_host_interruptible(
                        "::1", srv.port, deadline, None, None
                    ),
                    expected_v6,
                )
                self.assertEqual(
                    client._resolve_host_interruptible(
                        "[::1]", srv.port, deadline, None, None
                    ),
                    expected_v6,
                )

            server = Server(f"http://127.0.0.1:{srv.port}")
            self.addCleanup(server.close)
            server.lease = "lease-numeric"
            self.assertEqual(server.state()["cursor"], 1)
            self.assertEqual(server.state(1, wait=1)["cursor"], 2)
            self.assertEqual(
                request_json(f"http://127.0.0.1:{srv.port}/ping")["cursor"], 3
            )
        self.assertEqual(dns_threads, [])

        # Scoped IPv6 and bracketed IPv4 must NOT take the numeric IP fast path.
        self.assertIsNone(client._numeric_ip_addrs("fe80::1%1", srv.port))
        self.assertIsNone(client._numeric_ip_addrs("[127.0.0.1]", srv.port))
        fallback_calls = []
        sentinel = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", srv.port))
        ]

        def record_getaddrinfo(host, port, *args, **kwargs):
            fallback_calls.append((host, port))
            return sentinel

        with patch.object(
            client.socket, "getaddrinfo", side_effect=record_getaddrinfo
        ):
            deadline = time.monotonic() + 5.0
            self.assertEqual(
                client._resolve_host_interruptible(
                    "fe80::1%1", srv.port, deadline, None, None
                ),
                sentinel,
            )
            self.assertEqual(
                client._resolve_host_interruptible(
                    "[127.0.0.1]", srv.port, deadline, None, None
                ),
                sentinel,
            )
        self.assertEqual(
            fallback_calls, [("fe80::1%1", srv.port), ("[127.0.0.1]", srv.port)]
        )

    def test_resolve_host_with_wake_r_and_no_wake_notify_does_not_stall(self):
        wake_r, wake_w = socket.socketpair()
        wake_r.setblocking(False)
        wake_w.setblocking(False)
        self.addCleanup(wake_r.close)
        self.addCleanup(wake_w.close)

        expected = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", 8080))]

        # 1. Slow-ish DNS (~0.05s) with wake_notify=None resolves promptly well
        # before a 5.0s deadline (and does not falsely time out on the 20ms slice).
        def delayed_getaddrinfo(host, port, *args, **kwargs):
            time.sleep(0.05)
            return expected

        with patch.object(
            client.socket, "getaddrinfo", side_effect=delayed_getaddrinfo
        ):
            t0 = time.monotonic()
            got = client._resolve_host_interruptible(
                "no-notify.invalid",
                8080,
                time.monotonic() + 5.0,
                wake_r,
                lambda: False,
                wake_notify=None,
            )
            elapsed = time.monotonic() - t0
        self.assertEqual(got, expected)
        self.assertLess(elapsed, 0.5)

        # 2. Blocked DNS with wake_notify=None still honors deadline timeout AND
        # immediate wake_r abort.
        release = threading.Event()
        all_exited = threading.Event()
        entered = threading.Event()
        exit_lock = threading.Lock()
        exited = {"n": 0}
        self.addCleanup(release.set)

        def blocked_getaddrinfo(host, port, *args, **kwargs):
            entered.set()
            release.wait(timeout=5.0)
            try:
                return expected
            finally:
                with exit_lock:
                    exited["n"] += 1
                    if exited["n"] >= 2:
                        all_exited.set()

        with patch.object(
            client.socket, "getaddrinfo", side_effect=blocked_getaddrinfo
        ):
            t0 = time.monotonic()
            with self.assertRaises(TimeoutError):
                client._resolve_host_interruptible(
                    "no-notify-timeout.invalid",
                    8080,
                    time.monotonic() + 0.12,
                    wake_r,
                    lambda: False,
                    wake_notify=None,
                )
            self.assertLess(time.monotonic() - t0, 0.6)

            entered.clear()
            aborted = {"flag": False}
            errors = []
            t = threading.Thread(
                target=lambda: _capture(
                    errors,
                    lambda: client._resolve_host_interruptible(
                        "no-notify-abort.invalid",
                        8080,
                        time.monotonic() + 5.0,
                        wake_r,
                        lambda: aborted["flag"],
                        wake_notify=None,
                    ),
                ),
                daemon=True,
            )
            t.start()
            self.assertTrue(entered.wait(timeout=5.0))
            t0 = time.monotonic()
            aborted["flag"] = True
            wake_w.send(b"\x01")
            t.join(timeout=2.0)
            self.assertFalse(t.is_alive())
            self.assertLess(time.monotonic() - t0, 0.5)
            self.assertEqual(len(errors), 1)
            self.assertIsInstance(errors[0], PollInterrupted)

        release.set()
        self.assertTrue(all_exited.wait(timeout=5.0))

    def test_interrupt_poll_during_blocked_dns_aborts_and_ignores_late_result(self):
        poll2_parked = threading.Event()
        poll2_release = threading.Event()
        self.addCleanup(poll2_release.set)

        def handle(conn, conn_id, _stop):
            req = _read_http_request(conn)
            if req is None:
                return
            poll2_parked.set()
            poll2_release.wait(timeout=5.0)
            _send_json_response(
                conn,
                200,
                {"view": {"events": []}, "cursor": 42, "jobs": [], "control": []},
                close=False,
            )

        srv = _ScriptedRawHTTPServer(handle).start()
        self.addCleanup(srv.close)

        for connect_timeout in (0.15, 10.0):
            with self.subTest(connect_timeout=connect_timeout):
                dns_entered = threading.Event()
                dns_release = threading.Event()
                dns_exited = threading.Event()
                self.addCleanup(dns_release.set)

                def blocked_getaddrinfo(host, port, *args, **kwargs):
                    dns_entered.set()
                    dns_release.wait(timeout=5.0)
                    try:
                        return [
                            (
                                socket.AF_INET,
                                socket.SOCK_STREAM,
                                0,
                                "",
                                ("127.0.0.1", srv.port),
                            )
                        ]
                    finally:
                        dns_exited.set()

                server = Server(f"https://slow-dns.invalid:{srv.port}")
                self.addCleanup(server.close)
                server.lease = "lease-dns-cancel"

                errors = []
                with (
                    patch.object(client, "CONNECT_TIMEOUT", connect_timeout),
                    patch.object(
                        client.socket, "getaddrinfo", side_effect=blocked_getaddrinfo
                    ),
                ):
                    poll_thread = threading.Thread(
                        target=lambda: _capture(
                            errors, lambda: server.state(5, wait=20)
                        ),
                        daemon=True,
                    )
                    poll_thread.start()
                    self.assertTrue(dns_entered.wait(timeout=5.0))
                    self.assertTrue(poll_thread.is_alive())
                    self.assertFalse(dns_release.is_set())

                    t0 = time.monotonic()
                    server.interrupt_poll()
                    poll_thread.join(timeout=2.0)
                    elapsed = time.monotonic() - t0

                self.assertFalse(poll_thread.is_alive())
                self.assertFalse(dns_release.is_set())
                self.assertLess(elapsed, 0.5)
                self.assertEqual(len(errors), 1)
                self.assertIsInstance(errors[0], PollInterrupted)
                self.assertNotIsInstance(errors[0], TransportError)
                self.assertEqual(len(server._poll_pool._idle), 0)

                # Releasing the blocked DNS late must NOT connect to the server.
                dns_release.set()
                self.assertTrue(dns_exited.wait(timeout=5.0))
                time.sleep(0.05)
                self.assertEqual(srv.accepted, 0)

        # Late DNS completion from a cancelled poll must not connect or break a
        # subsequent parked poll on the same Server instance.
        poll2_parked.clear()
        poll2_release.clear()
        dns1_entered = threading.Event()
        dns1_release = threading.Event()
        dns1_exited = threading.Event()
        self.addCleanup(dns1_release.set)
        dns_calls = {"count": 0}
        dns_lock = threading.Lock()

        def first_blocked_then_fast(host, port, *args, **kwargs):
            with dns_lock:
                dns_calls["count"] += 1
                call_idx = dns_calls["count"]
            if call_idx == 1:
                dns1_entered.set()
                dns1_release.wait(timeout=5.0)
                try:
                    return [
                        (
                            socket.AF_INET,
                            socket.SOCK_STREAM,
                            0,
                            "",
                            ("127.0.0.1", srv.port),
                        )
                    ]
                finally:
                    dns1_exited.set()
            return [
                (
                    socket.AF_INET,
                    socket.SOCK_STREAM,
                    0,
                    "",
                    ("127.0.0.1", srv.port),
                )
            ]

        with patch.object(client, "is_loopback", return_value=True):
            reused_server = Server(f"http://slow-dns.invalid:{srv.port}")
        self.addCleanup(reused_server.close)
        reused_server.lease = "lease-dns-next-poll"

        errors1 = []
        results2 = []
        errors2 = []
        with patch.object(
            client.socket, "getaddrinfo", side_effect=first_blocked_then_fast
        ):
            t1 = threading.Thread(
                target=lambda: _capture(
                    errors1, lambda: reused_server.state(5, wait=20)
                ),
                daemon=True,
            )
            t1.start()
            self.assertTrue(dns1_entered.wait(timeout=5.0))
            t0 = time.monotonic()
            reused_server.interrupt_poll()
            t1.join(timeout=2.0)
            self.assertFalse(t1.is_alive())
            self.assertLess(time.monotonic() - t0, 0.5)
            self.assertEqual(len(errors1), 1)
            self.assertIsInstance(errors1[0], PollInterrupted)
            self.assertEqual(srv.accepted, 0)

            # Start next poll BEFORE releasing poll 1's blocked DNS!
            t2 = threading.Thread(
                target=lambda: _capture(
                    errors2, lambda: results2.append(reused_server.state(5, wait=20))
                ),
                daemon=True,
            )
            t2.start()
            self.assertTrue(poll2_parked.wait(timeout=5.0))
            self.assertEqual(srv.accepted, 1)

            # Now release poll 1's late DNS; poll 2 must remain parked undisturbed
            # and no extra TCP connection may be opened.
            dns1_release.set()
            self.assertTrue(dns1_exited.wait(timeout=5.0))
            time.sleep(0.05)
            self.assertTrue(t2.is_alive())
            self.assertEqual(srv.accepted, 1)

            poll2_release.set()
            t2.join(timeout=5.0)

        self.assertFalse(t2.is_alive())
        self.assertEqual(errors2, [])
        self.assertEqual(len(results2), 1)
        self.assertEqual(results2[0]["cursor"], 42)
        self.assertEqual(srv.accepted, 1)

    def test_blocked_dns_natural_timeout_across_poll_api_and_oneshot(self):
        def handle(conn, conn_id, _stop):
            req = _read_http_request(conn)
            if req is None:
                return
            _send_json_response(
                conn,
                200,
                {"view": {"events": []}, "cursor": conn_id, "jobs": [], "control": []},
                close=False,
            )

        srv = _ScriptedRawHTTPServer(handle).start()
        self.addCleanup(srv.close)

        dns_release = threading.Event()
        self.addCleanup(dns_release.set)
        lock = threading.Lock()
        entered_count = {"n": 0}
        exited_count = {"n": 0}
        all_exited = threading.Event()

        def blocked_getaddrinfo(host, port, *args, **kwargs):
            with lock:
                entered_count["n"] += 1
            dns_release.wait(timeout=5.0)
            try:
                return [
                    (
                        socket.AF_INET,
                        socket.SOCK_STREAM,
                        0,
                        "",
                        ("127.0.0.1", srv.port),
                    )
                ]
            finally:
                with lock:
                    exited_count["n"] += 1
                    if exited_count["n"] >= 3:
                        all_exited.set()

        server = Server(f"https://slow-dns.invalid:{srv.port}")
        self.addCleanup(server.close)
        server.lease = "lease-dns-timeout"

        with (
            patch.object(client, "CONNECT_TIMEOUT", 0.15),
            patch.object(
                client.socket, "getaddrinfo", side_effect=blocked_getaddrinfo
            ),
        ):
            # 1. _PollPool (wait=20 -> HTTP timeout=35s) times out within CONNECT_TIMEOUT.
            t0 = time.monotonic()
            with self.assertRaises(TransportError) as ctx_poll:
                server.state(5, wait=20)
            self.assertLess(time.monotonic() - t0, 1.0)
            self.assertIsInstance(ctx_poll.exception.__cause__, TimeoutError)
            self.assertFalse(dns_release.is_set())
            self.assertEqual(len(server._poll_pool._idle), 0)

            # 2. _api_pool (default timeout=30s) times out within CONNECT_TIMEOUT.
            t0 = time.monotonic()
            with self.assertRaises(TransportError) as ctx_api:
                server.state()
            self.assertLess(time.monotonic() - t0, 1.0)
            self.assertIsInstance(ctx_api.exception.__cause__, TimeoutError)
            self.assertFalse(dns_release.is_set())
            self.assertEqual(len(server._api_pool._idle), 0)

            # 3. _one_shot_request also bounds DNS within CONNECT_TIMEOUT.
            t0 = time.monotonic()
            with self.assertRaises(TransportError) as ctx_oneshot:
                request_json(
                    f"http://slow-dns.invalid:{srv.port}/ping", timeout=30
                )
            self.assertLess(time.monotonic() - t0, 1.0)
            self.assertIsInstance(ctx_oneshot.exception.__cause__, TimeoutError)
            self.assertFalse(dns_release.is_set())

        self.assertEqual(entered_count["n"], 3)
        dns_release.set()
        self.assertTrue(all_exited.wait(timeout=5.0))
        time.sleep(0.05)
        self.assertEqual(srv.accepted, 0)

        # gaierror from background DNS propagates cleanly as TransportError.
        with patch.object(
            client.socket,
            "getaddrinfo",
            side_effect=socket.gaierror(socket.EAI_NONAME, "name not resolved"),
        ):
            with self.assertRaises(TransportError) as ctx_gai:
                server.state(5, wait=20)
            self.assertIsInstance(ctx_gai.exception.__cause__, socket.gaierror)

        # Rapid back-to-back hostname polls with instant DNS must never spuriously
        # trip PollInterrupted via leftover wake_r bytes.
        def close_handle(conn, conn_id, _stop):
            req = _read_http_request(conn)
            if req is None:
                return
            _send_json_response(
                conn,
                200,
                {"view": {"events": []}, "cursor": conn_id, "jobs": [], "control": []},
                close=True,
            )

        close_srv = _ScriptedRawHTTPServer(close_handle).start()
        self.addCleanup(close_srv.close)
        fast_addr = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", close_srv.port))
        ]
        with patch.object(client, "is_loopback", return_value=True):
            fast_server = Server(f"http://fast-dns.invalid:{close_srv.port}")
        self.addCleanup(fast_server.close)
        fast_server.lease = "lease-fast-dns"
        with patch.object(client.socket, "getaddrinfo", return_value=fast_addr):
            for idx in range(1, 11):
                res = fast_server.state(idx, wait=1)
                self.assertEqual(res["cursor"], idx)

    def test_bounded_inflight_dns_cap_and_recovery(self):
        def handle(conn, conn_id, _stop):
            while True:
                req = _read_http_request(conn)
                if req is None:
                    return
                _send_json_response(
                    conn,
                    200,
                    {"view": {"events": []}, "cursor": 99, "jobs": [], "control": []},
                    close=False,
                )

        srv = _ScriptedRawHTTPServer(handle).start()
        self.addCleanup(srv.close)

        cap = client.MAX_INFLIGHT_DNS
        dns_release = threading.Event()
        self.addCleanup(dns_release.set)
        lock = threading.Lock()
        stats = {"entered": 0, "active": 0, "max_active": 0, "exited": 0}
        all_saturated = threading.Event()
        all_exited = threading.Event()

        def saturated_getaddrinfo(host, port, *args, **kwargs):
            with lock:
                stats["entered"] += 1
                stats["active"] += 1
                if stats["active"] > stats["max_active"]:
                    stats["max_active"] = stats["active"]
                if stats["entered"] >= cap:
                    all_saturated.set()
            dns_release.wait(timeout=5.0)
            try:
                return [
                    (
                        socket.AF_INET,
                        socket.SOCK_STREAM,
                        0,
                        "",
                        ("127.0.0.1", srv.port),
                    )
                ]
            finally:
                with lock:
                    stats["active"] -= 1
                    stats["exited"] += 1
                    if stats["exited"] >= cap:
                        all_exited.set()

        with patch.object(client, "is_loopback", return_value=True):
            server = Server(f"http://saturated-dns.invalid:{srv.port}")
        self.addCleanup(server.close)
        server.lease = "lease-dns-cap"

        with patch.object(
            client.socket, "getaddrinfo", side_effect=saturated_getaddrinfo
        ):
            # Fill all MAX_INFLIGHT_DNS slots with timed-out background lookups.
            fill_errors = []

            def fill_one():
                try:
                    request_json(
                        f"http://saturated-dns.invalid:{srv.port}/fill", timeout=30
                    )
                except BaseException as exc:
                    fill_errors.append(exc)

            with patch.object(client, "CONNECT_TIMEOUT", 0.08):
                fill_threads = [
                    threading.Thread(target=fill_one, daemon=True) for _ in range(cap)
                ]
                for t in fill_threads:
                    t.start()
                self.assertTrue(all_saturated.wait(timeout=5.0))
                for t in fill_threads:
                    t.join(timeout=5.0)
                    self.assertFalse(t.is_alive())

            self.assertEqual(len(fill_errors), cap)
            for exc in fill_errors:
                self.assertIsInstance(exc, TransportError)
                self.assertIsInstance(exc.__cause__, TimeoutError)
            self.assertEqual(stats["entered"], cap)
            self.assertEqual(stats["max_active"], cap)

            # Additional _api_pool and _PollPool requests do NOT spawn new DNS threads
            # and fail cleanly with TimeoutError("DNS resolver busy").
            with patch.object(client, "CONNECT_TIMEOUT", 0.1):
                t0 = time.monotonic()
                with self.assertRaises(TransportError) as ctx_api:
                    server.state()
                self.assertLess(time.monotonic() - t0, 1.0)
                self.assertIsInstance(ctx_api.exception.__cause__, TimeoutError)
                self.assertIn("DNS resolver busy", str(ctx_api.exception.__cause__))

                t0 = time.monotonic()
                with self.assertRaises(TransportError) as ctx_poll:
                    server.state(5, wait=20)
                self.assertLess(time.monotonic() - t0, 1.0)
                self.assertIsInstance(ctx_poll.exception.__cause__, TimeoutError)
                self.assertIn("DNS resolver busy", str(ctx_poll.exception.__cause__))

            # Waiting for a saturated DNS slot on _PollPool is ALSO interruptible!
            with patch.object(client, "CONNECT_TIMEOUT", 10.0):
                interrupt_errors = []
                waiting_poll = threading.Thread(
                    target=lambda: _capture(
                        interrupt_errors, lambda: server.state(5, wait=20)
                    ),
                    daemon=True,
                )
                waiting_poll.start()
                time.sleep(0.06)
                self.assertTrue(waiting_poll.is_alive())
                t0 = time.monotonic()
                server.interrupt_poll()
                waiting_poll.join(timeout=2.0)
                elapsed = time.monotonic() - t0
                self.assertFalse(waiting_poll.is_alive())
                self.assertLess(elapsed, 0.5)
                self.assertEqual(len(interrupt_errors), 1)
                self.assertIsInstance(interrupt_errors[0], PollInterrupted)

            # Still zero extra getaddrinfo calls beyond MAX_INFLIGHT_DNS!
            self.assertEqual(stats["entered"], cap)
            self.assertEqual(stats["max_active"], cap)

            # Release blocked DNS calls and wait for all slots to return cleanly.
            dns_release.set()
            self.assertTrue(all_exited.wait(timeout=5.0))
            deadline = time.monotonic() + 2.0
            acquired = 0
            try:
                while acquired < cap and time.monotonic() < deadline:
                    if client._DNS_SEMAPHORE.acquire(timeout=0.05):
                        acquired += 1
                self.assertEqual(acquired, cap)
            finally:
                for _ in range(acquired):
                    client._DNS_SEMAPHORE.release()
            self.assertEqual(srv.accepted, 0)

        # Once slots recover, normal hostname resolution succeeds on both pools.
        fast_addr = [
            (socket.AF_INET, socket.SOCK_STREAM, 0, "", ("127.0.0.1", srv.port))
        ]
        with patch.object(client.socket, "getaddrinfo", return_value=fast_addr):
            self.assertEqual(server.state()["cursor"], 99)
            self.assertEqual(server.state(5, wait=1)["cursor"], 99)

    def test_arm_poll_catches_interrupt_before_state_enters_without_http(self):
        def handle(conn, conn_id, _stop):
            req = _read_http_request(conn)
            if req is None:
                return
            _send_json_response(
                conn,
                200,
                {"view": {"events": []}, "cursor": conn_id, "jobs": [], "control": []},
                close=False,
            )

        srv = _ScriptedRawHTTPServer(handle).start()
        self.addCleanup(srv.close)
        server = Server(f"http://127.0.0.1:{srv.port}")
        self.addCleanup(server.close)
        server.lease = "lease-armed"

        # arm_poll() -> interrupt_poll() -> state(wait=20) raises immediately with 0 HTTP requests.
        server.arm_poll()
        server.interrupt_poll()
        with self.assertRaises(PollInterrupted):
            server.state(1, wait=20)
        self.assertEqual(srv.accepted, 0)

        # Armed interrupt was consumed; a subsequent state(wait=20) runs normally.
        server.arm_poll()
        res = server.state(1, wait=20)
        self.assertEqual(res["cursor"], 1)
        self.assertEqual(srv.accepted, 1)

    def test_process_once_reuses_prefetched_state(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            memory = Memory(root / "memory")
            memory.root.mkdir()
            identity = {"room": "r", "seat": "s", "persona": "p", "owner": "u"}
            memory.initialize(identity)
            adapter = FileAdapter(root / "exchange")
            calls = []

            class CountingServer:
                def state(self, since=None):
                    calls.append(since)
                    return {
                        "view": {"events": [{"id": "e1", "text": "hello"}]},
                        "cursor": 5,
                        "jobs": [],
                        "control": [],
                    }

            fake = CountingServer()
            prefetched = fake.state()
            self.assertEqual(len(calls), 1)
            process_once(fake, memory, adapter, "admin", HostPolicy({}), state=prefetched)
            # Did NOT issue a second server.state() call.
            self.assertEqual(len(calls), 1)
            snapshot = json.loads((memory.root / "snapshot.json").read_text("utf-8"))
            self.assertEqual(snapshot["events"], [{"id": "e1", "text": "hello"}])


class LiveNetworkTransportTests(LiveServerMixin, unittest.TestCase):
    def setUp(self):
        self.start_live_server()

    def test_http_keepalive_reuse_across_api_and_poll_channels(self):
        proxy = _CountingForwarder("127.0.0.1", self.http.server_port).start()
        self.addCleanup(proxy.close)
        origin = f"http://127.0.0.1:{proxy.port}"
        server, _, _ = self.connect_seat_server(origin)

        # Multiple sequential API requests reuse a single TCP connection.
        state1 = server.state()
        self.assertEqual(proxy.connections, 1)
        server.heartbeat(state1["cursor"])
        server.action("bridge.status", {"status": "online"}, "act-1")
        state2 = server.state(state1["cursor"])
        server.action("bridge.status", {"status": "idle"}, "act-2")
        state3 = server.state(state2["cursor"])
        self.assertEqual(proxy.connections, 1)

        # Dedicated _poll_pool opens 1 separate connection and reuses it across polls.
        cursor = state3["cursor"]
        for idx in range(3):
            holder = []

            def do_poll(cur=cursor):
                holder.append(server.state(cur, wait=20, lease=server.lease))

            t = threading.Thread(target=do_poll, daemon=True)
            t.start()
            time.sleep(0.08)
            self.human("chat.send", {"channel": "ooc", "text": f"wake-{idx}"})
            t.join(timeout=5)
            self.assertEqual(len(holder), 1)
            cursor = holder[0]["cursor"]
        # Exactly 2 TCP connections total: 1 for _api_pool + 1 for _poll_pool.
        self.assertEqual(proxy.connections, 2)

    @unittest.skipUnless(
        shutil.which("openssl"), "certificate fixture requires OpenSSL"
    )
    def test_https_keepalive_reuse_ssl_context_cache_and_poll_interrupt(self):
        cert, key = _make_self_signed_cert(self.root)
        server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        server_ctx.load_cert_chain(cert, key)
        proxy = _CountingForwarder(
            "127.0.0.1", self.http.server_port, ssl_context=server_ctx
        ).start()
        self.addCleanup(proxy.close)
        origin = f"https://localhost:{proxy.port}"

        # Without SSL_CERT_FILE trusting the disposable cert, TLS verification rejects it.
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SSL_CERT_FILE", None)
            os.environ.pop("SSL_CERT_DIR", None)
            untrusted = Server(origin)
            self.addCleanup(untrusted.close)
            with self.assertRaises(TransportError):
                untrusted.identify(self.credential)

        # With SSL_CERT_FILE set, verified HTTPS reuses 1 TLS connection for API calls.
        with patch.dict(
            os.environ,
            {
                "SSL_CERT_FILE": str(cert),
                "HTTPS_PROXY": "http://127.0.0.1:1",
            },
        ):
            conns_before = proxy.connections
            server, _, _ = self.connect_seat_server(origin)
            ctx1 = server._ssl_context()
            ctx2 = server._ssl_context()
            self.assertIs(ctx1, ctx2)

            state = server.state()
            server.heartbeat(state["cursor"])
            server.action("bridge.status", {"status": "online"}, "tls-1")
            state2 = server.state(state["cursor"])
            # All API calls shared a single TLS handshake!
            self.assertEqual(proxy.connections - conns_before, 1)

            # Parked HTTPS wait=20 long-poll is interrupted in < 500ms with PollInterrupted.
            cursor = state2["cursor"]
            errors = []

            def park():
                try:
                    server.state(cursor, wait=20, lease=server.lease)
                except BaseException as exc:
                    errors.append(exc)

            t = threading.Thread(target=park, daemon=True)
            t.start()
            time.sleep(0.15)
            t0 = time.monotonic()
            server.interrupt_poll()
            t.join(timeout=2)
            elapsed = time.monotonic() - t0
            self.assertFalse(t.is_alive())
            self.assertLess(elapsed, 0.5)
            self.assertEqual(len(errors), 1)
            self.assertIsInstance(errors[0], PollInterrupted)

            # Next HTTPS poll works normally after interruption.
            woken = []
            t2 = threading.Thread(
                target=lambda: woken.append(server.state(cursor, wait=20)),
                daemon=True,
            )
            t2.start()
            time.sleep(0.1)
            self.human("chat.send", {"channel": "ooc", "text": "after-interrupt"})
            t2.join(timeout=5)
            self.assertEqual(len(woken), 1)
            self.assertGreater(woken[0]["cursor"], cursor)

            # Changing SSL_CERT_FILE invalidates cached SSLContext.
            with patch.dict(os.environ, {"SSL_CERT_FILE": str(cert) + ".other"}):
                ctx_changed_key = (
                    os.environ.get("SSL_CERT_FILE"),
                    os.environ.get("SSL_CERT_DIR"),
                )
                self.assertNotEqual(ctx_changed_key, server._ssl_cache_key)

    def test_interrupt_poll_wakes_live_http_server_fresh_and_reused_sockets(self):
        server, _, _ = self.connect_seat_server(self.direct_origin)
        cursor = server.state()["cursor"]

        # Case 1: interrupt fresh poll socket parked on server.py wait=20.
        errors = []
        t1 = threading.Thread(
            target=lambda: _capture(
                errors, lambda: server.state(cursor, wait=20, lease=server.lease)
            ),
            daemon=True,
        )
        t1.start()
        time.sleep(0.15)
        t0 = time.monotonic()
        server.interrupt_poll()
        t1.join(timeout=2)
        self.assertFalse(t1.is_alive())
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], PollInterrupted)

        # Case 2: complete one poll so _poll_pool holds a warm reused socket,
        # then park again on that reused socket and interrupt it (must NOT retry as stale!).
        got = []
        t2 = threading.Thread(
            target=lambda: got.append(server.state(cursor, wait=20)), daemon=True
        )
        t2.start()
        time.sleep(0.1)
        self.human("chat.send", {"channel": "ooc", "text": "warm-poll"})
        t2.join(timeout=5)
        self.assertEqual(len(got), 1)
        self.assertEqual(len(server._poll_pool._idle), 1)
        cursor2 = got[0]["cursor"]

        errors2 = []
        t3 = threading.Thread(
            target=lambda: _capture(
                errors2, lambda: server.state(cursor2, wait=20, lease=server.lease)
            ),
            daemon=True,
        )
        t3.start()
        time.sleep(0.15)
        t0 = time.monotonic()
        server.interrupt_poll()
        t3.join(timeout=2)
        self.assertFalse(t3.is_alive())
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(len(errors2), 1)
        self.assertIsInstance(errors2[0], PollInterrupted)
        self.assertEqual(len(server._poll_pool._idle), 0)

    def test_concurrent_heartbeat_action_and_agent_report_while_long_poll_parked(self):
        # Create and pair a real lobby agent so agent_report, heartbeat, action, and
        # state(wait=20) all exercise real server.py endpoints simultaneously.
        agent = self.browser.api(
            "/api/agents", {"name": "NetAgent", "requestId": uid()}
        )
        pair = self.browser.api(
            f"/api/agents/{agent['id']}/pair", {"requestId": uid()}
        )
        server = Server(self.direct_origin)
        self.addCleanup(server.close)
        snapshot = server.pair_agent_info(pair["code"])
        agent_token = server.pair_agent(pair["code"], snapshot)["token"]
        target_resp = server.agent_target(agent_token)
        target = target_resp["target"]
        manifest = {k: target[k] for k in client.IDENTITY_KEYS}
        entered = server.enter_agent(agent_token, target, manifest)
        server.identity = entered
        server.lease = entered["lease"]
        initial = server.state()
        cursor = initial["cursor"]

        # Park Channel B on wait=20 with explicit lease snapshot while clearing server.lease later.
        poll_result = []
        poll_errors = []
        lease_snapshot = server.lease

        def run_long_poll():
            try:
                poll_result.append(
                    server.state(cursor, wait=20, lease=lease_snapshot)
                )
            except BaseException as exc:
                poll_errors.append(exc)

        poll_thread = threading.Thread(target=run_long_poll, daemon=True)
        poll_thread.start()
        time.sleep(0.15)
        self.assertTrue(poll_thread.is_alive())

        # Concurrent heartbeat on Channel A must NOT block behind parked Channel B.
        t0 = time.monotonic()
        hb = server.heartbeat(cursor)
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(hb["cursor"], cursor)
        self.assertTrue(poll_thread.is_alive())

        # Concurrent agent_report on Channel A must NOT block behind parked Channel B.
        t0 = time.monotonic()
        report_resp = server.agent_report(
            agent_token,
            {
                "generation": target["generation"],
                "target": {
                    k: target[k] for k in ("room", "seat", "accessRevision")
                },
                "bridge": {"state": "ready", "recovery": "memory"},
                "wake": {
                    "host": "other",
                    "capability": "manual",
                    "verification": "unknown",
                    "state": "disabled",
                },
            },
        )
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertIsInstance(report_resp, dict)
        self.assertTrue(poll_thread.is_alive())

        # Concurrent action on Channel A completes immediately AND wakes parked long-poll!
        t0 = time.monotonic()
        server.action("bridge.status", {"status": "thinking"}, "conc-1")
        # Clear server.lease right after action to verify explicit lease snapshot isolation.
        server.lease = None
        poll_thread.join(timeout=2)
        self.assertFalse(poll_thread.is_alive())
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(poll_errors, [])
        self.assertEqual(len(poll_result), 1)
        self.assertGreater(poll_result[0]["cursor"], cursor)
        self.assertEqual(poll_result[0]["view"]["me"]["status"], "thinking")

    def test_server_close_interrupts_poll_and_cleans_up_sockets(self):
        server, _, _ = self.connect_seat_server(self.direct_origin)
        cursor = server.state()["cursor"]
        self.assertEqual(len(server._api_pool._idle), 1)

        errors = []
        poll_thread = threading.Thread(
            target=lambda: _capture(
                errors, lambda: server.state(cursor, wait=20, lease=server.lease)
            ),
            daemon=True,
        )
        poll_thread.start()
        time.sleep(0.15)
        t0 = time.monotonic()
        server.close()
        poll_thread.join(timeout=2)
        self.assertFalse(poll_thread.is_alive())
        self.assertLess(time.monotonic() - t0, 0.5)
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], PollInterrupted)
        self.assertEqual(len(server._api_pool._idle), 0)
        self.assertEqual(len(server._poll_pool._idle), 0)
        self.assertIsNone(server._poll_pool._wake_holder[0])


def _capture(bucket, fn):
    try:
        fn()
    except BaseException as exc:
        bucket.append(exc)


if __name__ == "__main__":
    unittest.main()
