"""Foreground-only lobby approval. Device secrets never cross the JSON Lines API."""

import contextlib
import math
import re
import sys
import threading
import time

from . import client, network


def _interval(value):
    if type(value) is not int or not 1 <= value <= 600:
        raise ValueError("Invalid polling interval.")
    return value


class Approval:
    """A single grant, owned by one process. Only the poller can consume it."""

    def __init__(self, server, agent_id, send):
        self.server = server
        self.agent_id = agent_id
        self.send = send
        self._secret = None
        self.snapshot = None
        self.state = "starting"
        self.problem = None
        self.deadline = 0
        self.delay = 5
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        self.closing = threading.Event()
        self.thread = None

    def start(self, connect):
        platform = {"win32": "windows", "darwin": "macos", "linux": "linux"}.get(sys.platform, "other")
        with network.scope(cancelled=self.stopping):
            try:
                result = self.server.web_authorization("start", {"agentId": self.agent_id, "platform": platform})
            except client.BridgeError:
                if self.stopping.is_set():
                    self._publish("cancelled")
                    return
                raise
        secret = result.pop("deviceCode", None)
        if not isinstance(secret, str) or not re.fullmatch(r"wp1_[A-Za-z0-9_-]{43}", secret):
            raise ValueError("Invalid device authorization.")
        self._secret = secret
        ttl, code = result.get("expiresIn"), result.get("userCode")
        name, request_id = result.get("agentName"), result.get("requestId")
        if (result.get("agentId") != self.agent_id or result.get("status") != "pending"
                or not isinstance(request_id, str) or not re.fullmatch("[0-9a-f]{24}", request_id)
                or not isinstance(name, str) or not name or len(name) > 256
                or type(ttl) is not int or not 1 <= ttl <= 600
                or not isinstance(code, str) or not re.fullmatch("[A-Z0-9]{4}-[A-Z0-9]{4}", code)):
            raise ValueError("Invalid authorization details.")
        if self.stopping.is_set():
            self._retract()
            self._secret = None
            self._publish("cancelled")
            return
        self.deadline = time.monotonic() + ttl
        self.delay = _interval(result.get("interval", 5))
        # Never accept a redirect or an approval URL supplied in a response.
        self._publish("awaiting_approval", userCode=code, verificationUri=self.server.base + "/#agents",
                      expiresIn=ttl, interval=self.delay, agentName=name, requestId=request_id)
        self.thread = threading.Thread(target=self._run, args=(connect,), name="web-approval", daemon=True)
        self.thread.start()

    def _publish(self, state, **details):
        with self.lock:
            self.state = state
            self.problem = details.get("code")
        if not self.closing.is_set():
            self.send({"event": state, "data": {"status": state, "agentId": self.agent_id, **details}})

    def status(self):
        with self.lock:
            info = {"state": self.state, "agentId": self.agent_id, "pairMode": "web"}
            if self.state in ("awaiting_approval", "approved", "connecting"):
                info.update(expiresIn=max(0, math.ceil(self.deadline - time.monotonic())), interval=self.delay)
            if self.problem:
                info["errorCode"] = self.problem
            return info

    def cancel(self):
        with self.lock:
            if self.state not in ("starting", "awaiting_approval", "approved") or self.stopping.is_set():
                return False
            self.stopping.set()
            return True

    def _retract(self):
        if self._secret:
            with contextlib.suppress(client.BridgeError, OSError, ValueError):
                self.server.web_authorization("cancel", {}, self._secret)

    def stop(self):
        self.closing.set()
        self.stopping.set()

    def close(self):
        self.stop()
        if self.thread and self.thread.ident is not None:
            self.thread.join()
        else:
            self._retract()
            self._secret = None

    def _poll(self):
        interval = self.delay
        while not self.stopping.is_set():
            remaining = self.deadline - time.monotonic()
            if remaining <= 0:
                return "expired"
            if self.stopping.wait(min(self.delay, remaining)):
                break
            if self.deadline <= time.monotonic():
                return "expired"
            try:
                with network.scope(self.deadline, self.stopping):
                    answer = self.server.web_authorization("poll", {}, self._secret)
            except client.HTTPFailure as exc:
                if exc.status in (401, 410):
                    return "revoked"
                if exc.status not in network.TRANSIENT_HTTP:
                    raise
                self.delay = max(interval, exc.retry_after or 0,
                                 60 if exc.status == 429 else min(60, self.delay * 2))
                continue
            except (client.TransportError, OSError) as exc:
                if self.stopping.is_set():
                    break
                if not (type(exc) is client.TransportError and not exc.__cause__) and not network.classify(exc, "")[1]:
                    raise
                self.delay = max(interval, getattr(exc, "retry_after", None) or 0, min(60, self.delay * 2))
                continue
            if self.stopping.is_set():
                break
            state = answer.get("status")
            if state in ("denied", "cancelled", "expired", "revoked"):
                return state
            if state == "approved":
                self.snapshot = answer.get("snapshot")
                if not isinstance(self.snapshot, dict) or self.snapshot.get("agentId") != self.agent_id:
                    raise ValueError("Unexpected target.")
                return state
            if state not in ("pending", "slow_down"):
                raise ValueError("Unexpected approval state.")
            advised = _interval(answer.get("interval", interval))
            interval = max(advised, interval + 5 if state == "slow_down" else interval)
            self.delay = interval
        return "cancelled"

    def claim(self, snapshot):
        """Single-use commit point after the portable worker's local preflight."""
        with self.lock:
            if (self.stopping.is_set() or self.state != "approved" or not self._secret
                    or time.monotonic() >= self.deadline):
                raise client.BridgeError("Approval unavailable.")
            self.state = "connecting"
        self._publish("connecting")
        if self.stopping.is_set() or time.monotonic() >= self.deadline:
            raise client.BridgeError("Approval unavailable.")
        # Never replay this POST on a timeout or lost response.
        with network.scope(self.deadline, self.stopping):
            answer = self.server.web_authorization("claim", {"expected": snapshot}, self._secret)
        token = answer.get("token")
        if (answer.get("status") != "claimed" or not isinstance(token, str)
                or not re.fullmatch(r"at1_[A-Za-z0-9_-]{43}", token)):
            raise ValueError("Invalid device result.")
        self._secret = None
        return answer

    def _run(self, connect):
        state, details = "error", {}
        try:
            state = self._poll()
            if state == "approved":
                self._publish("approved")
                connected = connect(approval=self)
                state = "paired"
                details = {"paired": True, "tokenStore": connected["tokenStore"], "mode": "direct"}
        except Exception as exc:
            if self.stopping.is_set() and self.state != "connecting":
                state = "cancelled"
            elif self.deadline <= time.monotonic() and self.state != "connecting":
                state = "expired"
            else:
                state = "error"
                # Never forward raw network errors, file paths or server data.
                if self.state == "connecting":
                    code = "claim_unconfirmed"
                elif getattr(exc, "detail", {}).get("code") == "memory_required":
                    code = "memory_required"
                else:
                    code = "authorization_failed"
                details = {"code": code}
        finally:
            if state in ("error", "cancelled"):
                self._retract()
            self._secret = self.snapshot = None
            with contextlib.suppress(BrokenPipeError):
                self._publish(state, **details)
