"""Foreground, pipe-based access to the portable lobby worker."""

import contextlib
from collections import OrderedDict
import hashlib
import json
import os
import queue
import re
import sys
import threading
import time

from . import client, cloud_probe, device, diagnostics, network, portable, turn_context
from integrations import mcp_stdio

TRANSPORT = "cloud-stdio"
MAX_INPUT = client.MAX_FILE
MAX_OUTPUT = 16 * 1024 * 1024
RECENT_IDS = 128
WRITE_TIMEOUT = 10


class ProtocolError(Exception):
    def __init__(self, code, message, *, retryable=False):
        super().__init__(message)
        self.detail = {"code": code, "message": message, "retryable": retryable}


def _busy():
    return ProtocolError("temporarily_unavailable", "Bridge is resynchronizing. Check status.", retryable=True)


def _target(worker):
    target = worker.target
    if not target:
        return None
    return {k: target[k] for k in ("room", "seat", "generation", "accessRevision")}


class CloudBridge:
    """One owned lobby identity; Worker remains the only game/lease implementation."""

    def __init__(self, server, args, config, capabilities):
        self.server = server
        self.args = args
        self.config = config
        self.capabilities = capabilities
        self.stack = contextlib.ExitStack()
        self.worker = None
        self.thread = None
        self.failed = False
        self.wake_failed = False
        self.seen = OrderedDict()
        self.submission = None
        self.web = None

    def _run(self):
        worker = self.worker
        try:
            # A foreground Agent may spend longer than the presence TTL on
            # an attachment or delayed response. Renew without the worker lock.
            with client.heartbeat_keepalive(self.server, on_expired=worker.nudge):
                portable.synchronize(worker, device.Control(worker))
        except portable.PairingRevoked:
            pass
        except Exception:
            self.failed = True
            print("Cloud bridge synchronization stopped.", file=sys.stderr)
        finally:
            worker.notify_state()

    def pair(self, params):
        if self.web:
            raise ProtocolError("web_approval", "This process uses browser approval. Do not send a pairing code.")
        if self.worker is not None:
            raise ProtocolError("already_paired", "Restart to pair another identity.")
        if set(params) != {"code"} or not isinstance(params["code"], str) or not portable.CODE.fullmatch(params["code"]):
            raise ProtocolError("invalid_pair", "A one-time lobby code is required on private stdin.")
        return self.connect(params.pop("code"))

    def connect(self, code=None, *, approval=None):
        try:
            worker, _ = self.stack.enter_context(portable.paired_worker(
                self.server, code, self.args.memory, self.args.persona_dir,
                local_ipc=False, master_card=self.args.master_card, reset_memory=self.args.reset_memory,
                wake_config=self.config, approval=approval,
            ))
        except (client.BridgeError, OSError, ValueError) as exc:
            if isinstance(exc, client.BridgeError) and "Memory restore required" in str(exc):
                raise ProtocolError("memory_required", "Restore matching memory or confirm an explicit reset.") from None
            raise ProtocolError("pair_failed", "Pairing did not complete. Check the lobby and local memory.") from None
        finally:
            del code
        worker.wake_host = portable.WakeHost(worker)
        self.worker = worker
        self.thread = threading.Thread(target=self._run, name="cloud-lease", daemon=True)
        self.thread.start()
        if self.config:
            try:
                worker.wake_host.start(self.config)
            except (client.BridgeError, OSError, ValueError):
                self.wake_failed = True
        return {"paired": True, "agentId": worker.identity["agentId"], "tokenStore": "memory",
                "mode": "automatic" if self.config else "direct", "wakeFailed": self.wake_failed}

    def close(self):
        if self.server.network:
            self.server.network.stop()
        if self.web:
            self.web.close()
        worker = self.worker
        try:
            if worker:
                worker.stopping.set()
                worker.nudge()
                worker.notify_state()
                if worker.wake_host:
                    with contextlib.suppress(client.BridgeError, OSError):
                        worker.wake_host.stop()
                if self.thread and self.thread.is_alive():
                    self.thread.join(timeout=10)
                with worker.lock:
                    worker.detach()
                device.report(worker, stopped=True)
        finally:
            if worker:
                worker.token = None
            self.stack.close()
            self.server.close()

    def _report(self, worker, target):
        # A seat heartbeat or a local receipt cannot certify a published message.
        try:
            if not worker.verify_exchange() or not worker.server.lease or target != _target(worker):
                return None
            if not self.capabilities["serverStatus"]:
                # Legacy sites do not recognize agent-status. Recheck this
                # specific lease there without assuming a draft was reviewed.
                state = self.server.heartbeat(worker.route[0].sync_cursor(), timeout=5)
                view = state.get("view", {}) if state else {}
                if (view.get("id") == target["room"] and view.get("me", {}).get("id") == target["seat"]
                        and view.get("accessRevision") == target["accessRevision"]):
                    return {"online": True}
                return None
            report = self.server.agent_status()
        except client.HTTPFailure as exc:
            if exc.status == 401 and not worker.revoked:
                # A room lease can expire without revoking the paired device.
                worker.detach()
                worker.needs_refresh = True
                worker.nudge()
            return None
        except (client.BridgeError, OSError, ValueError):
            return None
        if (report.get("agentId") != worker.identity["agentId"] or report.get("generation") != worker.generation
                or report.get("target") != {k: target[k] for k in ("room", "seat", "accessRevision")}):
            worker.needs_refresh = True
            worker.nudge()
            return None
        return report

    def _receipt(self, worker, report, submission):
        # A reviewed draft can outlive the server's transient receipt. Only
        # retain its final outcome on the same submission in this seat epoch.
        if submission and "confirmed" in submission:
            return submission["confirmed"]
        remote = (report or {}).get("lastReply")
        allowed = ("published", "draft_pending", "rejected", "discarded")
        if (isinstance(remote, dict) and remote.get("result") in allowed
                and isinstance(remote.get("job"), str) and type(remote.get("at")) in (float, int)):
            if not submission or submission["job"] == remote["job"]:
                receipt = {k: remote[k] for k in ("job", "result", "at")}
                if submission and remote["result"] != "draft_pending":
                    submission["confirmed"] = receipt
                return receipt
        if not submission:
            return None
        key = submission["key"]
        local = worker.route[1].receipts.get(key, {}) if worker.route else {}
        state = local.get("result", "queued")
        if state not in (*allowed, "queued", "continued", "failed", "cancelled", "unknown"):
            state = "unknown"
        result = {"key": key, "job": submission["job"], "result": state}
        if state == "published" and type(local.get("eventId")) is int:
            result["eventId"] = local["eventId"]
        return result

    def status(self, *, verify=True):
        worker = self.worker
        info = {
            "transport": TRANSPORT, "process": True, "state": "awaiting_pair", "paired": False,
            "online": False, "ready": False, "target": None, "inRoom": False, "inLobby": False,
            "leaseVerified": False,
            "lastMention": None, "lastSubmission": None, "lastReply": None,
            "direct": self.config is None, "coldVerified": False, "capabilities": self.capabilities,
            "wake": {"enabled": False, "state": "disabled", "verified": False},
        }
        if self.web:
            info["pairMode"] = "web"
            if not worker:
                info.update(self.web.status())
        if not worker:
            return info
        if not verify or not worker.lock.acquire(timeout=0.25):
            info.update(state="synchronizing", paired=bool(worker.token and not worker.revoked))
            return info
        try:
            target = _target(worker)
            report = None if worker.revoked or self.failed else self._report(worker, target)
            target = _target(worker)
            if worker.revoked or not worker.token:
                info["state"] = "revoked"
                return info
            if self.submission and self.submission["epoch"] != worker.poll_epoch:
                self.submission = None
            verified = report is not None
            online = bool(report and report.get("online") is True)
            ready = bool(online and worker.ready and worker.route and not self.failed)
            if self.failed:
                state = "failed"
            elif ready:
                state = "ready"
            elif worker.connection_error or worker.ready and not report:
                state = "reconnecting"
            elif not target:
                state = "unassigned"
            elif worker.reason and ("Memory restore required" in worker.reason or "Memory reset not confirmed" in worker.reason):
                state = "memory_required"
            else:
                state = "connecting"
            info.update(state=state, paired=True, agentId=worker.identity["agentId"], online=online,
                        ready=ready, target=target, inRoom=ready and target["room"] != "0" * 24,
                        inLobby=ready and target["room"] == "0" * 24, leaseVerified=verified and online)
            if self.config:
                summary = worker.wake_host.status() or {}
                info["wake"].update(enabled=summary.get("enabled") is True,
                                    state="failed" if self.wake_failed else summary.get("status", "stopped"))
            if ready:
                info["lastMention"] = worker.last_mention
                submission = worker.last_wake_submission if self.config else self.submission
                if submission:
                    info["lastSubmission"] = {k: submission[k] for k in ("key", "job", "queued")}
                receipt = info["lastReply"] = self._receipt(worker, report, submission)
                if (self.config and submission and submission.get("mention") and receipt
                        and receipt["job"] == submission["job"] and receipt["result"] == "published"):
                    info["wake"]["verified"] = info["coldVerified"] = True
                    info["capabilities"] = dict(self.capabilities, coldVerified=True)
            if self.server.network and target and any(
                key[:2] == (target["room"], target["seat"]) for key in self.server._uncertain_actions
            ):
                info["unconfirmedActions"] = True
            return info
        finally:
            worker.lock.release()

    def direct_worker(self):
        if not self.worker:
            raise ProtocolError("not_paired", "Pair a lobby identity first.")
        if self.worker.revoked:
            raise ProtocolError("revoked", "This pairing has been revoked.")
        if self.config:
            raise ProtocolError("automatic_mode", "Automatic mode owns this exchange.")
        if self.failed:
            raise _busy()
        return self.worker

    def tool(self, method, params):
        worker = self.direct_worker()
        if method == "read_image":
            if "key" not in params or "jobScope" in params:
                raise ProtocolError("invalid_params", "Use the active turn key.")
            result = worker.tool(method, {"includeData": True, **params})
            result.pop("localPath", None)
            result.pop("relPath", None)
            return result
        if method == "campaign_library":
            return worker.tool(method, params)
        if method != "reply":
            raise ProtocolError("unknown_method", "Unknown method.")
        key = params.get("key")
        if not mcp_stdio.valid_turn_key(key):
            raise ProtocolError("invalid_params", "Use the active turn key.")
        with worker.lock:
            if not worker.verify_exchange() or not worker.route:
                raise _busy()
            adapter = worker.route[1]
            if key not in mcp_stdio.active(adapter.root, require_live=True):
                raise ProtocolError("stale_turn", "Turn is no longer active.")
            job = mcp_stdio._source(adapter.root, key)["job"]
            result = worker.tool("reply", params)
            self.submission = {"epoch": worker.poll_epoch, "key": key, "job": job["id"], "queued": True}
            return result

    def next_turn(self, params, deadline, cancelled, *, unseen):
        worker = self.direct_worker()
        while not cancelled.is_set():
            remaining = deadline - time.monotonic() if deadline else 0
            if remaining < 0:
                break
            if not worker.lock.acquire(timeout=min(0.1, remaining)):
                if not deadline:
                    break
                continue
            try:
                if cancelled.is_set() or (deadline and time.monotonic() >= deadline):
                    break
                if worker.stopping.is_set() or worker.revoked:
                    raise ProtocolError("revoked", "This pairing is no longer active.")
                if self.failed:
                    raise _busy()
                worker.turn_signal.clear()
                skip = self.seen if unseen and not params.get("key") else ()
                turn = worker.current_tool("next_turn", params, skip=skip)
                if "key" in turn:
                    # The IPC-level turn includes server-only provenance. Apply the
                    # same projection as exchange_tool, omitting local media paths.
                    return turn_context.project(turn, params, include_media_paths=False)
            finally:
                worker.lock.release()
            remaining = deadline - time.monotonic() if deadline else 0
            if remaining <= 0:
                return {"waiting": True, "events": []}
            if not cancelled.is_set():
                worker.turn_signal.wait(remaining)
        return {"waiting": True, "events": []}


def _object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def _identifier(value):
    return (type(value) is int and 0 <= value < 2**53 or
            isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,40}", value)
            and not client._SECRET_TOKEN_RE.search(value))


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _lines(source):
    """Read partial writes with a hard cap, draining an oversized line through LF."""
    buf = bytearray()
    discarding = False
    terminal = source.isatty() and os.name != "nt"
    read = getattr(source, "read1", source.read)
    while True:
        chunk = read(65536)
        eof = not chunk
        if terminal and b"\x04" in chunk:
            chunk = chunk.split(b"\x04", 1)[0]
            eof = True
        pos = 0
        while pos < len(chunk):
            end = chunk.find(b"\n", pos)
            part = chunk[pos:end if end >= 0 else len(chunk)]
            if not discarding:
                if len(buf) + len(part) > MAX_INPUT:
                    discarding = True
                    buf.clear()
                else:
                    buf.extend(part)
            if end < 0:
                break
            yield None if discarding else bytes(buf)
            buf.clear()
            discarding = False
            pos = end + 1
        if eof:
            if buf or discarding:
                yield None if discarding else bytes(buf)
            return


def _error(identifier, exc):
    if not isinstance(exc, ProtocolError):
        if isinstance(exc, portable.PairingRevoked):
            exc = ProtocolError("revoked", "The device is no longer paired.")
        elif isinstance(exc, (portable.ExchangeDeadline, client.TransportError, OSError)):
            exc = _busy()
        else:
            exc = ProtocolError("tool_failed", "Check parameters, turn key and room access.")
    return {"id": identifier, "ok": False, "error": exc.detail}


@contextlib.contextmanager
def _outbound(stream):
    """Bound memory and shutdown time if the host stops draining its pipe."""
    frames = queue.Queue(maxsize=4)
    closed = threading.Event()
    fd = os.dup(stream.fileno())
    writing_since = None

    def connected():
        started = writing_since
        return not closed.is_set() and (started is None or time.monotonic() - started < WRITE_TIMEOUT)

    def write_frames():
        nonlocal writing_since
        try:
            # Unbuffered writes avoid interpreter shutdown waiting on a pipe
            # locked by a stalled BufferedWriter.
            with os.fdopen(fd, "wb", buffering=0) as raw:
                while (item := frames.get()) is not None:
                    frame, delivered = item
                    writing_since = time.monotonic()
                    data = memoryview(frame)
                    while data:
                        n = raw.write(data)
                        if not n:
                            return
                        data = data[n:]
                    raw.flush()
                    writing_since = None
                    if delivered is not None:
                        delivered.set()
        except OSError:
            pass
        finally:
            closed.set()

    def send(frame, *, confirm=False):
        if not connected():
            raise BrokenPipeError
        delivered = threading.Event() if confirm else None
        try:
            frames.put(None if frame is None else (frame, delivered), timeout=2)
        except queue.Full:
            raise BrokenPipeError from None
        if delivered is not None:
            deadline = time.monotonic() + WRITE_TIMEOUT
            while not delivered.wait(0.05):
                if not connected() or time.monotonic() >= deadline:
                    raise BrokenPipeError

    writer = threading.Thread(target=write_frames, name="cloud-output", daemon=True)
    writer.start()
    try:
        yield send, connected
    finally:
        with contextlib.suppress(BrokenPipeError):
            send(None)
        writer.join(timeout=2)


class _PreflightInput:
    """Observe termination only. All other frames stay queued until the site is verified."""

    def __init__(self, policy, web):
        self.policy = policy
        self.web = web
        self.ready = threading.Event()
        self.closed = False
        self.prefed = False
        self.overflow = False
        self.shutdown = None

    def observe(self, line):
        if self.ready.is_set() or self.shutdown is not None:
            return
        self.prefed = True
        if line is None:
            return
        try:
            request = json.loads(line.decode("utf-8"), object_pairs_hook=_object)
        except (ValueError, RecursionError, ProtocolError):
            return
        if (isinstance(request, dict) and request.get("method") == "shutdown"
                and _identifier(request.get("id")) and request.get("params", {}) == {}
                and not set(request) - {"id", "method", "params"} and not self.ready.is_set()):
            self.shutdown = request["id"]
            self.policy.stop()

    def eof(self):
        self.closed = True
        # An explicit direct-mode batch can close its write end before receiving replies.
        if not self.ready.is_set() and (self.web or not self.prefed):
            self.policy.stop()


@contextlib.contextmanager
def _input_reader(source, preflight=None):
    """One bounded queue spans anonymous preflight and the foreground protocol."""
    inbox = queue.Queue(maxsize=4)
    eof = object()
    stopped = threading.Event()
    fd = os.dup(source.fileno())

    def enqueue(line):
        while not stopped.is_set():
            try:
                inbox.put(line, timeout=0.2)
                return True
            except queue.Full:
                pass
        return False

    def read_frames():
        try:
            # Do not hold sys.stdin's buffered lock while blocked at shutdown.
            with os.fdopen(fd, "rb", buffering=0) as raw:
                for line in _lines(raw):
                    if preflight:
                        preflight.observe(line)
                        # The consumer cannot drain anything until the probe
                        # finishes. Fail closed instead of hiding shutdown/EOF
                        # behind a full queue or dropping a queued command.
                        if inbox.full() and not preflight.ready.is_set():
                            if preflight.shutdown is None:
                                preflight.overflow = True
                                preflight.policy.stop()
                            return
                    if not enqueue(line):
                        return
        except OSError:
            pass
        finally:
            if preflight:
                preflight.eof()
            enqueue(eof)

    def frames(connected):
        while connected():
            try:
                line = inbox.get(timeout=0.2)
            except queue.Empty:
                continue
            if line is eof:
                return
            if not connected():
                break
            yield line
        raise BrokenPipeError

    threading.Thread(target=read_frames, name="cloud-input", daemon=True).start()
    try:
        yield frames
    finally:
        stopped.set()


def _incoming(source, connected):
    if connected is None:
        yield from _lines(source)
    else:
        with _input_reader(source) as frames:
            yield from frames(connected)


class Protocol:
    """A serial command lane and at most one cancellable wait. No event backlog here."""

    def __init__(self, bridge, write_line, connected=None):
        self.bridge = bridge
        self.write_line = write_line
        self.connected = connected
        self.lock = threading.Condition()
        self.recent = OrderedDict()
        self.command = None
        self.command_id = None
        self.pending = None
        self.timer = None
        self.waiter = None
        self.stopped = False

    def send(self, payload):
        try:
            line = _encode(payload)
            fits = len(line) <= MAX_OUTPUT
        except (TypeError, ValueError, RecursionError):
            line = _encode(_error(payload.get("id"), ProtocolError(
                "invalid_result", "This result cannot be represented as JSON.")))
            fits = False
        if len(line) > MAX_OUTPUT:
            line = _encode(_error(payload.get("id"), ProtocolError(
                "response_too_large", "Request a smaller history or less detail.")))
        # Filter accidental credentials in user-authored game text as well.
        if self.bridge.worker:
            for secret in (self.bridge.worker.token, self.bridge.server.lease):
                if secret:
                    line = line.replace(secret.encode(), b"[redacted]")
        line = client._SECRET_TOKEN_RE.sub("[redacted]", line.decode("utf-8")).encode("utf-8")
        with self.lock:
            try:
                if self.connected and "event" in payload:
                    # Do not rotate an existing device on a dead host pipe.
                    self.write_line(line + b"\n", confirm=True)
                else:
                    self.write_line(line + b"\n")
            except BrokenPipeError:
                self.stopped = True
                self.lock.notify_all()
                if self.bridge.worker:
                    self.bridge.worker.stopping.set()
                    self.bridge.worker.nudge()
                raise
        return fits

    def _clear_pending(self):
        self.pending = None
        if self.timer:
            self.timer.cancel()
            self.timer = None

    def cancel(self, identifier):
        with self.lock:
            if self.pending is None or self.pending[0] != identifier:
                return False
            self.pending[1].set()
            self._clear_pending()
            self.send(_error(identifier, ProtocolError("cancelled", "Wait cancelled.")))
        worker = self.bridge.worker
        if worker:
            worker.turn_signal.set()
        return True

    def _timeout(self, identifier, cancelled):
        # Authority refresh may still be doing network I/O. Discard a late
        # result without acknowledging the key, so the next wait can claim it.
        with self.lock:
            if self.pending is None or self.pending[1] is not cancelled:
                return
            cancelled.set()
            self._clear_pending()
            self.bridge.worker.turn_signal.set()
            with contextlib.suppress(BrokenPipeError):
                self.send({"id": identifier, "ok": True, "result": {"waiting": True, "events": []}})

    def _wait(self, identifier, cancelled, params, deadline, unseen):
        try:
            with network.scope(deadline, cancelled):
                value = self.bridge.next_turn(params, deadline, cancelled, unseen=unseen)
            answer = {"id": identifier, "ok": True, "result": value}
        except Exception as exc:
            answer = _error(identifier, exc)
        with self.lock:
            if cancelled.is_set():
                return
            if deadline and time.monotonic() >= deadline:
                self._timeout(identifier, cancelled)
                return
            self._clear_pending()
            if self.send(answer) and "key" in answer.get("result", {}):
                seen = self.bridge.seen
                seen[answer["result"]["key"]] = None
                if len(seen) > RECENT_IDS:
                    seen.popitem(last=False)

    def _wait_loop(self):
        while True:
            with self.lock:
                self.lock.wait_for(lambda: self.pending is not None or self.stopped)
                if self.stopped:
                    return
                request = self.pending
            try:
                self._wait(*request)
            except BrokenPipeError:
                return

    def _start_wait(self, identifier, method, params):
        if method == "wait":
            if "wait" in params:
                raise ProtocolError("invalid_params", "Use timeout for wait.")
            params["wait"] = params.pop("timeout", 30)
        try:
            wait = mcp_stdio.turn_wait(params)
        except ValueError:
            raise ProtocolError("invalid_params", "Use a valid turn key, history and an integer wait from 0 to 30.")
        self.bridge.direct_worker()
        with self.lock:
            if self.pending:
                raise ProtocolError("wait_active", "Only one wait may be active.", retryable=True)
            deadline = time.monotonic() + wait if wait else None
            request = (identifier, threading.Event(), params, deadline, method == "wait")
            self.pending = request
            if wait:
                self.timer = threading.Timer(wait, self._timeout, args=request[:2])
                self.timer.daemon = True
                self.timer.start()
            if wait or (self.connected and self.bridge.args is not None):
                if self.waiter is None:
                    self.waiter = threading.Thread(target=self._wait_loop, name="cloud-wait", daemon=True)
                    self.waiter.start()
                self.lock.notify()
            else:
                self._wait(*request)

    def _remember(self, identifier, digest, queued):
        self.recent[identifier] = (digest, queued)
        if len(self.recent) > RECENT_IDS:
            self.recent.popitem(last=False)

    def _command(self, identifier, method, params, digest):
        try:
            if method in ("status", "wake-status"):
                result = self.bridge.status()
            elif method == "pair":
                result = self.bridge.pair(params)
            else:
                result = self.bridge.tool(method, params)
            answer = {"id": identifier, "ok": True, "result": result}
        except Exception as exc:
            answer = _error(identifier, exc)
        with self.lock:
            if method == "reply" and answer.get("result", {}).get("queued"):
                self._remember(identifier, digest, True)
            if method in ("status", "wake-status") and answer["ok"]:
                answer["result"]["waiting"] = self.pending is not None
            self.command_id = None
            if not self.stopped:
                self.send(answer)

    def _dispatch(self, identifier, method, params, digest):
        # Only one potentially blocking command. stdin keeps serving cancel,
        # shutdown and conservative status while its network call runs.
        with self.lock:
            waiting = self.pending is not None
            if self.command_id is not None:
                if method not in ("status", "wake-status"):
                    raise _busy()
                result = dict(self.bridge.status(verify=False), waiting=waiting, commandPending=True)
                self.send({"id": identifier, "ok": True, "result": result})
                return
            args = (identifier, method, params, digest)
            if self.connected and self.bridge.args is not None and (self.bridge.worker or method == "pair"):
                self.command_id = identifier
                self.command = threading.Thread(target=self._command, args=args, name="cloud-command", daemon=True)
                self.command.start()
                return
        self._command(*args)

    def handle(self, line):
        identifier = None
        try:
            if line is None:
                raise ProtocolError("line_too_large", "Input exceeds one MiB.")
            try:
                request = json.loads(line.decode("utf-8"), object_pairs_hook=_object)
                _encode(request)  # Reject non-finite numbers and lone surrogates.
            except (ValueError, RecursionError, UnicodeError):
                raise ProtocolError("invalid_json", "Expected one UTF-8 JSON object.")
            if not isinstance(request, dict) or not _identifier(request.get("id")):
                raise ProtocolError("invalid_id", "Use an integer or a short, non-secret ASCII request ID.")
            identifier = request["id"]
            method = request.get("method")
            params = request.get("params", {})
            if (set(request) - {"id", "method", "params"} or not isinstance(method, str)
                    or not isinstance(params, dict)):
                raise ProtocolError("invalid_request", "Expected id, method and an object params.")
            raw = json.dumps(params, sort_keys=True, ensure_ascii=False)
            if method != "pair" and client._SECRET_TOKEN_RE.search(raw):
                raise ProtocolError("invalid_params", "Do not send credentials as game data.")
            digest = hashlib.sha256((method + "\n" + raw).encode()).digest()
            del raw
            with self.lock:
                if self.command_id == identifier or (self.pending and identifier == self.pending[0]):
                    raise ProtocolError("duplicate_id", "A request with that ID is still pending.")
                if identifier in self.recent:
                    prior, queued = self.recent[identifier]
                    if digest != prior:
                        raise ProtocolError("id_conflict", "This ID was used for a different request.")
                    if queued:
                        self.send({"id": identifier, "ok": True, "result": {"queued": True}})
                        return
                    raise ProtocolError("duplicate_id", "Use a fresh ID; the original request was not repeated.")
                self._remember(identifier, digest, False)
            if method in ("wait", "next_turn"):
                self._start_wait(identifier, method, params)
                return
            if method in ("status", "wake-status", "shutdown") and params:
                raise ProtocolError("invalid_params", "This method takes no parameters.")
            if method in ("status", "wake-status", "pair", "reply", "read_image", "campaign_library"):
                self._dispatch(identifier, method, params, digest)
                return
            elif method == "cancel":
                if not params and self.bridge.web:
                    result = {"cancelled": self.bridge.web.cancel()}
                elif set(params) == {"id"} and _identifier(params["id"]):
                    result = {"cancelled": self.cancel(params["id"])}
                else:
                    raise ProtocolError("invalid_params", "Supply the pending request id.")
            elif method == "shutdown":
                self.stop()
                result = {"stopping": True}
            else:
                raise ProtocolError("unknown_method", "Unknown method.")
            answer = {"id": identifier, "ok": True, "result": result}
        except Exception as exc:
            answer = _error(identifier, exc)
        self.send(answer)

    def stop(self):
        if self.bridge.args is not None and self.bridge.server.network:
            self.bridge.server.network.stop()
        if self.bridge.web:
            self.bridge.web.stop()
        with self.lock:
            self.stopped = True
            if self.pending:
                self.cancel(self.pending[0])
            self.lock.notify_all()

    def run(self, source=None, *, start=None, frames=None, batch=False):
        # A slow authorization request must not block stdio shutdown. Keep
        # startup errors on the main thread for the existing CLI error format.
        startup_error = []
        starter = None
        if start:
            def begin():
                try:
                    start()
                except Exception as exc:
                    if not self.stopped:
                        startup_error.append(exc)

            starter = threading.Thread(target=begin, name="web-request", daemon=True)
            starter.start()
        try:
            connected = (lambda: not self.stopped and not startup_error and self.connected()) if self.connected else None
            lines = frames(connected) if frames else _incoming(source, connected)
            for line in lines:
                if self.stopped:
                    break
                self.handle(line)
                if self.stopped:
                    break
        except BrokenPipeError:
            if not startup_error:
                raise
        finally:
            # Let a final piped request or startup error drain before EOF cleanup.
            if not self.stopped:
                for thread in (starter, self.command):
                    if thread:
                        thread.join(timeout=None if batch else 0.25)
            self.stop()
            if starter:
                starter.join(timeout=2)
            if self.command:
                self.command.join(timeout=2)
            if self.waiter:
                self.waiter.join(timeout=2)
        if startup_error:
            raise startup_error[0]



def self_test(server):
    """Exercise actual framing and both wait exits on private pipes, without a seat."""
    test = CloudBridge(server, None, None, {})
    test.worker = portable.Worker(server, {}, None, None, None, None, None)
    with contextlib.ExitStack() as stack:
        def pipe():
            read, write = os.pipe()
            return (stack.enter_context(os.fdopen(read, "rb")),
                    stack.enter_context(os.fdopen(write, "wb", buffering=0)))

        source, sender = pipe()
        receiver, sink = pipe()
        protocol = Protocol(test, *stack.enter_context(_outbound(sink)))
        packets = queue.Queue(maxsize=8)

        def collect():
            for line in receiver:
                packets.put_nowait(line)

        runner = threading.Thread(target=protocol.run, args=(source,), daemon=True)
        reader = threading.Thread(target=collect, daemon=True)
        reader.start()
        runner.start()
        stack.callback(sink.close)
        stack.callback(sender.close)
        for identifier, method, params in (
            ("hello", "status", {}), ("waiting", "wait", {"timeout": 4}),
            ("cancel", "cancel", {"id": "waiting"}), ("again", "status", {}),
        ):
            message = _encode(dict(id=identifier, method=method, params=params)) + b"\n"
            sender.write(message[:6])
            sender.write(message[6:])
        rows = {}
        for _ in range(4):
            item = json.loads(packets.get(timeout=4))
            rows[item["id"]] = item
        sender.write(b'{"id":"timeout","method":"wait","params":{"timeout":1}}\n')
        timed = json.loads(packets.get(timeout=4))
        sender.close()
        runner.join(timeout=3)
        if (runner.is_alive() or not rows["hello"]["ok"] or not rows["again"]["ok"]
                or rows["waiting"]["error"]["code"] != "cancelled"
                or not rows["cancel"]["result"]["cancelled"] or timed["id"] != "timeout"
                or not timed["result"]["waiting"]):
            raise ValueError("self-test failed")
    return {"jsonLines": True, "multiRound": True, "timeout": True, "cancel": True, "eof": True}


class _SafeLog:
    """Downstream diagnostics may contain host text. Never echo their payload."""
    def __init__(self, stderr):
        self.stderr = stderr

    def write(self, text):
        if text.strip():
            print("Cloud bridge diagnostic suppressed; check status.", file=self.stderr, flush=True)
        return len(text)

    def flush(self):
        self.stderr.flush()


def fail(code, message, capabilities=None, *, retryable=False, details=None):
    report = _error(None, ProtocolError(code, message, retryable=retryable))
    if details is not None:
        report["networkDiagnostics"] = details
    report.update(transport=TRANSPORT, coldVerified=False)
    if capabilities is not None:
        capabilities["cloudStdio"] = False
        report["capabilities"] = capabilities
    print(json.dumps(report, ensure_ascii=True), flush=True)
    return 1


def run(args, doctor, resolve_wake):
    caps = cloud_probe.capabilities()
    web = args.pair_mode == "web"
    if web:
        invalid_id = (args.agent_id is not None or not doctor) and not re.fullmatch("[0-9a-f]{24}", args.agent_id or "")
        wake_options = ("wake_agent", "wake_model", "wake_url", "codex_bin", "codex_provider", "workspace",
                        "dsh_bin", "dsh_home", "dsh_profile", "dsh_session")
        if invalid_id or any(getattr(args, key) is not None for key in wake_options) or args.from_current_session:
            return fail("invalid_options", "Web pairing requires a public AI ID and direct mode without wake.")
    elif args.agent_id is not None:
        return fail("invalid_options", "Use --agent-id only with --pair-mode web.")
    if (args.token_store != "memory" or args.worker or args.host != "other" or args.wake_config_stdin
            or args.reset_memory and args.memory or getattr(args, "list_models", False)
            or args.wake_agent and (args.wake_agent != "codex" or not args.wake_model or not args.codex_provider)):
        return fail("invalid_options", "Use memory-only foreground mode. Automatic Codex requires explicit model and provider.")
    if not caps["cloudStdio"]:
        return fail("stdio_unavailable", "A readable stdin and writable stdout are required.", caps)
    try:
        profile = network.Profile.from_args(args)
    except ValueError:
        return fail("invalid_options", "Use finite network limits within the documented range.")
    detailed = getattr(args, "network_diagnostics", False)
    step = "invalid_server"
    try:
        with contextlib.ExitStack() as setup:
            server = client.Server(args.server, socketpair=False, network_profile=profile)
            setup.callback(server.close)
            if server.origin[3]:
                raise ValueError("Use a site origin.")
            step = "terminal_unavailable"
            setup.enter_context(cloud_probe.private_input(sys.stdin))
            step = "workspace_unavailable"
            cloud_probe.check_workspace()
            if args.master_card is not None:
                from . import persona
                args.master_card = persona.pasted_card_path(args.master_card)
                persona.preflight(args.master_card, blocked_roots=(args.memory, args.persona_dir))
            caps["workspace"] = True
            step = "wake_unavailable"
            config = None if web else resolve_wake(args, activating=not doctor)
            caps["independentWake"] = "detected" if config else "not_requested"
            step = "site_unreachable"
            caps["requiresListener"] = False
            preflight = None if doctor else _PreflightInput(server.network, web)
            if preflight:
                frames = setup.enter_context(_input_reader(sys.stdin.buffer, preflight))
            try:
                caps.update(cloud_probe.check_site(server))
            except client.BridgeError:
                if not server.network.stopping.is_set():
                    raise
            finally:
                if preflight:
                    preflight.ready.set()
            if server.network.stopping.is_set():
                if preflight.overflow:
                    return fail("preflight_queue_full", "Wait for startup before sending more requests.", caps)
                if preflight.shutdown is not None:
                    print(json.dumps({"id": preflight.shutdown, "ok": True, "result": {"stopping": True}}), flush=True)
                return 0
            caps["siteReachable"] = True
            if server.origin[0] == "https":
                caps["httpsOutbound"] = True
            if web and not (caps["webPairing"] and caps["serverStatus"]):
                return fail("web_pairing_unavailable", "Site does not advertise web pairing v1. Check the release.", caps,
                            details=server.network.diagnostics() if detailed else None)
            if doctor:
                report = dict(ok=True, transport=TRANSPORT, capabilities=caps, coldVerified=False,
                              mode="automatic" if config else "direct")
                if detailed:
                    report["networkDiagnostics"] = server.network.diagnostics()
                if args.self_test:
                    step = "self_test_failed"
                    report["checks"] = self_test(server)
                print(json.dumps(report, ensure_ascii=True), flush=True)
                return 0
            if preflight.closed and (web or not preflight.prefed):
                return 0
            step = "transport_failed"
            bridge = CloudBridge(server, args, config, caps)
            output = sys.stdout.buffer
            protocol = Protocol(bridge, *setup.enter_context(_outbound(output)))
            log = _SafeLog(sys.stderr)
            setup.enter_context(contextlib.redirect_stdout(log))
            setup.enter_context(contextlib.redirect_stderr(log))
            setup.callback(bridge.close)
            if web:
                from .web_approval import Approval
                step = "web_pairing_failed"
                bridge.web = Approval(server, args.agent_id, protocol.send)
                protocol.run(frames=frames, start=lambda: bridge.web.start(bridge.connect))
            else:
                output.write(_encode({"event": "awaiting_pair", "data": {
                    "transport": TRANSPORT, "version": 1, "tokenStore": "memory",
                    "capabilities": caps, "mode": "automatic" if config else "direct",
                }}) + b"\n")
                output.flush()
                protocol.run(frames=frames, batch=preflight.closed)
        return 0
    except (KeyboardInterrupt, BrokenPipeError):
        return 0
    except Exception as exc:
        if step == "site_unreachable":
            summary = server.network.diagnostics()
            caps["siteReachable"] = False
            if args.server.lower().startswith("https://"):
                caps["httpsOutbound"] = any(
                    row["httpStatus"] is not None and row["failureStage"] != "proxyTunnel"
                    for row in summary["attemptDetails"]
                )
            status, category = summary.get("httpStatus"), summary.get("errorType")
            if status is not None:
                caps["httpStatus"] = status
            caps["networkError"] = category or "network"
            messages = {
                "proxy_configuration": "代理地址或协议不受支持。请检查宿主配置，未尝试直连。",
                "proxy_denied": "代理拒绝建立隧道。请核对宿主的代理权限。",
                "network_policy": "宿主拒绝网络操作。请核对网络权限。",
                "invalid_response": "站点响应格式错误或实时探测与安装清单不符。",
                "rate_limited": "请求过于频繁。请遵守服务端建议的等待间隔。",
                "access_denied": "站点拒绝访问。请核对站点和宿主权限。",
                "unavailable": "服务暂时不可用，请稍后再试。",
            }
            fallback = diagnostics.network(exc.__cause__)["error"] if isinstance(exc, client.TransportError) else (
                "站点网络预检失败。请使用 --network-diagnostics 检查故障阶段。"
            )
            return fail(step, messages.get(category, fallback), caps, retryable=summary.get("retryable", False),
                        details=summary if detailed else None)
        if step == "web_pairing_failed":
            if isinstance(exc, client.HTTPFailure):
                caps["httpStatus"] = exc.status
                if exc.status == 429:
                    delay = max(60, exc.retry_after or 0)
                    return fail(step, f"Too many requests. Wait at least {delay} seconds before trying again.", caps)
                return fail(step, f"HTTP {exc.status}. Check the site and the host's network permissions.", caps)
            if isinstance(exc, client.TransportError):
                detail = diagnostics.network(exc.__cause__)
                caps["networkError"] = detail["errorCode"]
                return fail(step, detail["error"] + "申请结果未知，请先在网页核对。", caps)
        return fail(step, "Check the selected transport, server, workspace and explicit wake options.", caps)
