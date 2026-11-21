"""Async HTTP/1.1 transport for the room service."""

import asyncio
import socket
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from email.message import Message
from email.utils import formatdate
from http import HTTPStatus

import h11


MAX_REQUEST_BODY = 9 * 1024 * 1024
IO_TIMEOUT = 30
WORKERS = 8


@dataclass
class Request:
    method: str
    path: str
    headers: Message
    body: bytes
    client_address: tuple
    watch_peer: Callable


@dataclass
class Response:
    status: int
    headers: list
    body: bytes


class RequestRejected(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class SocketInput:
    """Keep a disconnect read reusable by the next pipelined request."""

    def __init__(self, sock):
        self.sock = sock
        self.loop = asyncio.get_running_loop()
        self.pending = None

    async def read(self):
        pending, self.pending = self.pending, None
        if pending is not None:
            return await pending
        return await self.loop.sock_recv(self.sock, 65536)

    @contextmanager
    def watch(self):
        """Resolve True on socket failure and False on a peer half-close."""
        peer_closed = self.loop.create_future()

        def finished(task):
            if not task.cancelled():
                try:
                    data = task.result()
                except OSError:
                    peer_closed.set_result(True)
                else:
                    if not data:
                        peer_closed.set_result(False)

        if self.pending is None:
            self.pending = asyncio.create_task(self.loop.sock_recv(self.sock, 1))
        pending = self.pending
        pending.add_done_callback(finished)
        try:
            yield peer_closed
        finally:
            pending.remove_done_callback(finished)

    async def cancel(self):
        if self.pending is not None:
            self.pending.cancel()
            await asyncio.gather(self.pending, return_exceptions=True)


class AsyncHTTPServer:
    """Bind synchronously and serve connections on one asyncio loop."""

    request_queue_size = 128

    def __init__(self, address, app, handler, error_response, *, secure_cookie=False):
        self.app = app
        self.handler = handler
        self.error_response = error_response
        self.secure_cookie = secure_cookie
        self._lifecycle = threading.Lock()
        self._stopped = threading.Event()
        self._stopped.set()
        self._shutting_down = False
        self._loop = None
        self._stop = None
        self._closed = False
        self._clients = {}
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            else:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(address)
            sock.listen(self.request_queue_size)
            sock.setblocking(False)
        except BaseException:
            sock.close()
            raise
        self.socket = sock
        self.server_address = sock.getsockname()
        self.server_name, self.server_port = self.server_address

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.server_close()

    def serve_forever(self, poll_interval=0.5):
        with self._lifecycle:
            if self._closed or not self._stopped.is_set():
                raise RuntimeError("HTTP server already serving or closed")
            self._stopped.clear()
        try:
            asyncio.run(self._serve())
        finally:
            with self._lifecycle:
                self._loop = self._stop = None
                self._stopped.set()

    def shutdown(self):
        with self._lifecycle:
            self._shutting_down = True
            if self._loop is not None:
                self._loop.call_soon_threadsafe(self._stop.set)
        self._stopped.wait()

    def server_close(self):
        self.shutdown()
        with self._lifecycle:
            if self._closed:
                return
            self._closed = True
            self.socket.close()
            self.app.db.close()

    async def _serve(self):
        loop = asyncio.get_running_loop()
        with self._lifecycle:
            if self._shutting_down:
                return
            self._loop = loop
            self._stop = asyncio.Event()
        self.app.runtime.bus.attach(loop)
        self._executor = ThreadPoolExecutor(
            max_workers=WORKERS, thread_name_prefix="byoh-db"
        )
        self._admission = asyncio.Semaphore(WORKERS)
        accept = asyncio.create_task(self._accept())
        stop = asyncio.create_task(self._stop.wait())
        try:
            await asyncio.wait((accept, stop), return_when=asyncio.FIRST_COMPLETED)
            if accept.done():
                accept.result()
        finally:
            accept.cancel()
            stop.cancel()
            await asyncio.gather(accept, stop, return_exceptions=True)
            for client in self._clients:
                client.cancel()
            await asyncio.gather(*self._clients, return_exceptions=True)
            self._executor.shutdown(wait=True, cancel_futures=True)
            self.app.runtime.bus.detach(loop)
            with self._lifecycle:
                self._loop = self._stop = None

    async def work(self, function, *args):
        await self._admission.acquire()
        try:
            result = asyncio.get_running_loop().run_in_executor(
                self._executor, function, *args
            )
        except BaseException:
            self._admission.release()
            raise
        result.add_done_callback(self._work_done)
        return await asyncio.shield(result)

    def _work_done(self, result):
        self._admission.release()
        # A disconnected client may have cancelled its await.
        if not result.cancelled():
            result.exception()

    async def _accept(self):
        # Direct async socket operations use IOCP on Windows while allowing
        # deterministic socket close even when the peer resets the connection.
        loop = asyncio.get_running_loop()
        while not self._stop.is_set():
            try:
                sock, address = await loop.sock_accept(self.socket)
            except ConnectionError:
                continue
            try:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            except OSError:
                sock.close()
                continue
            client = asyncio.create_task(self._connection(sock, address))
            self._clients[client] = sock
            client.add_done_callback(self._client_done)

    def _client_done(self, client):
        self._clients.pop(client).close()

    async def _connection(self, sock, address):
        conn = h11.Connection(h11.SERVER)
        stream = SocketInput(sock)
        try:
            while True:
                try:
                    async with asyncio.timeout(IO_TIMEOUT):
                        request = await self._read(conn, stream, address)
                except h11.RemoteProtocolError as exc:
                    await self._reject(
                        conn, sock, exc.error_status_hint, "HTTP 请求格式无效"
                    )
                    return
                except RequestRejected as exc:
                    await self._reject(conn, sock, exc.status, str(exc))
                    return
                if request is None:
                    return
                response = await self.handler(self, request)
                if response is None:
                    return
                async with asyncio.timeout(IO_TIMEOUT):
                    await self._send(
                        conn, sock, response, head=request.method == "HEAD"
                    )
                if (
                    conn.our_state is h11.MUST_CLOSE
                    or conn.their_state is h11.MUST_CLOSE
                ):
                    return
                conn.start_next_cycle()
        except (TimeoutError, OSError, h11.LocalProtocolError):
            pass
        finally:
            await stream.cancel()

    async def _read(self, conn, stream, address):
        headers = Message()
        body = bytearray()
        while True:
            event = conn.next_event()
            if event is h11.NEED_DATA:
                conn.receive_data(await stream.read())
            elif isinstance(event, h11.Request):
                if len(event.target) > 8192 or not event.target.isascii():
                    raise RequestRejected(400, "HTTP 请求路径无效")
                for name, value in event.headers:
                    headers[name.decode("ascii")] = value.decode("latin-1")
                # The service accepts length-delimited request bodies.
                if headers.get("Transfer-Encoding") is not None:
                    raise RequestRejected(400, "请求大小无效")
                if int(headers.get("Content-Length", "0")) > MAX_REQUEST_BODY:
                    raise RequestRejected(400, "请求大小无效")
                method = event.method.decode("ascii")
                path = event.target.decode("ascii")
                if conn.client_is_waiting_for_100_continue:
                    await stream.loop.sock_sendall(
                        stream.sock,
                        conn.send(
                            h11.InformationalResponse(status_code=100, headers=[])
                        ),
                    )
            elif isinstance(event, h11.Data):
                body.extend(event.data)
            elif isinstance(event, h11.EndOfMessage):
                return Request(
                    method,
                    path,
                    headers,
                    bytes(body),
                    address,
                    stream.watch,
                )
            elif isinstance(event, h11.ConnectionClosed):
                return None

    async def _reject(self, conn, sock, status, message):
        response = self.error_response(status, {"error": message})
        response.headers.append(("Connection", "close"))
        async with asyncio.timeout(IO_TIMEOUT):
            await self._send(conn, sock, response)

    @staticmethod
    async def _send(conn, sock, response, *, head=False):
        event = h11.Response(
            status_code=response.status,
            reason=HTTPStatus(response.status).phrase,
            headers=[
                ("Server", "BYOH"),
                ("Date", formatdate(usegmt=True)),
                *response.headers,
            ],
        )
        loop = asyncio.get_running_loop()
        packet = conn.send(event)
        if not head:
            for offset in range(0, len(response.body), 65536):
                chunk = response.body[offset : offset + 65536]
                packet += conn.send(h11.Data(data=chunk))
                await loop.sock_sendall(sock, packet)
                packet = b""
        packet += conn.send(h11.EndOfMessage())
        if packet:
            await loop.sock_sendall(sock, packet)
