"""Per-cloud-server I/O policy. Only anonymous preflight measurements are retained."""

import contextlib
from contextvars import ContextVar
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import errno
import http.client
import math
import random
import re
import socket
import ssl
import threading
import time


TRANSIENT_HTTP = frozenset({408, 429, 502, 503, 504})
_current = ContextVar("byoh_attempt", default=None)
_scope = ContextVar("byoh_scope", default=(None, None))
current = _current.get


class ProxyConfigurationError(OSError):
    """The configured proxy cannot be used safely."""


class Cancelled(OSError):
    """The caller cancelled this network operation."""


def retry_after(value):
    """Return a minimum wait, never shorten a server's Retry-After."""
    if not value:
        return None
    value = value.strip()
    if value.isascii() and value.isdigit():
        return int(value) if len(value) <= 10 else 10**10
    try:
        stamp = parsedate_to_datetime(value)
        if stamp.tzinfo:
            return max(0, math.ceil(stamp.timestamp() - time.time()))
    except (ValueError, IndexError, TypeError, OverflowError, OSError):
        pass
    return None


def policy_denied(exc):
    # Winsock connect_ex/SO_ERROR may return WSAEACCES without a PermissionError.
    return isinstance(exc, PermissionError) or getattr(exc, "errno", None) in (errno.EPERM, errno.EACCES, 10013)


def classify(exc, stage):
    """Only categories and protocol status codes may reach the caller."""
    status = getattr(exc, "status", None)
    cause = exc.__cause__ or exc
    if stage == "proxyTunnel" and isinstance(cause, OSError):
        match = re.match(r"Tunnel connection failed: ([0-9]{3})\b", str(cause))
        if match:
            status = int(match[1])
    if status is not None:
        if status in (401, 403, 407, 451):
            return "proxy_denied" if stage == "proxyTunnel" else "access_denied", False, status
        category = {408: "timeout", 429: "rate_limited"}.get(status, "unavailable" if status >= 500 else "http")
        return category, status in TRANSIENT_HTTP, status
    if isinstance(cause, ProxyConfigurationError):
        return "proxy_configuration", False, None
    if isinstance(cause, Cancelled):
        return "cancelled", False, None
    if isinstance(cause, ssl.SSLCertVerificationError):
        return "tls_certificate", False, None
    if isinstance(cause, ssl.SSLError):
        return "tls", False, None
    if isinstance(cause, socket.gaierror):
        return "dns", cause.errno == socket.EAI_AGAIN, None
    if policy_denied(cause):
        return "network_policy", False, None
    if isinstance(cause, TimeoutError):
        return "timeout", True, None
    if isinstance(cause, ConnectionRefusedError):
        return "refused", False, None
    if isinstance(cause, (ConnectionError, http.client.IncompleteRead)) or getattr(cause, "errno", None) in (
        errno.ENETUNREACH, errno.EHOSTUNREACH, errno.ENETDOWN, errno.ETIMEDOUT,
    ):
        return "interrupted", True, None
    if isinstance(cause, (ValueError, http.client.HTTPException)) or stage in ("response", "body", "validate"):
        return "invalid_response", False, None
    return "network", False, None


def _ms(duration):
    return round(max(duration, 0.0) * 1000, 2)


@dataclass(frozen=True)
class Profile:
    name: str = "cloud"
    connect: float = 30
    request: float = 60
    download: float = 120
    retries: int = 2
    deadline: float = 210

    @classmethod
    def from_args(cls, args):
        name = args.network_profile or "cloud"
        defaults = cls() if name == "cloud" else cls("standard", 10, 30, 30, 1, 100)
        values = {}
        for key, option in (("connect", "connect_timeout"), ("request", "request_timeout"),
                            ("download", "download_timeout"), ("deadline", "network_deadline"),
                            ("retries", "network_retries")):
            value = getattr(args, option)
            values[key] = getattr(defaults, key) if value is None else value
        if any(not math.isfinite(values[key]) or not 0.1 <= values[key] <= limit for key, limit in
               (("connect", 300), ("request", 600), ("download", 900), ("deadline", 3600))):
            raise ValueError("invalid timeout")
        if not 0 <= values["retries"] <= 2:
            raise ValueError("invalid retry limit")
        return cls(name, **values)

    def settings(self):
        return {"profile": self.name, "connectTimeout": self.connect, "requestTimeout": self.request,
                "downloadTimeout": self.download, "networkRetries": self.retries, "networkDeadline": self.deadline}

    def budget(self, kind, timeout):
        if kind == "download":
            return self.download, self.retries
        if kind == "poll":
            return self.request + timeout, 0
        if kind in ("heartbeat", "cleanup"):
            return min(self.request, timeout), 0
        if kind in ("query", "manifest", "health", "legacyApi", "receipt"):
            return self.request, self.retries
        return self.request, 0  # Writes and operations with their own retry/renewal loop.


@contextlib.contextmanager
def scope(deadline=None, cancelled=None):
    """Tighten the I/O budget for one caller, e.g. a cancellable wait or device grant."""
    outer_deadline, outer_cancelled = _scope.get()
    if outer_deadline is not None:
        deadline = min(outer_deadline, deadline) if deadline is not None else outer_deadline
    token = _scope.set((deadline, cancelled or outer_cancelled))
    try:
        yield
    finally:
        _scope.reset(token)


class Attempt:
    def __init__(self, policy, kind, deadline):
        self.policy = policy
        self.kind = kind
        self.deadline = deadline
        self.cancelled = _scope.get()[1]
        self.started = self.since = time.monotonic()
        self.stage = "proxyConfig"
        self.proxy_configured = self.proxy_used = False
        self.reused = False
        self.status = None
        self.timings = dict.fromkeys(("dnsMs", "connectMs", "proxyTunnelMs", "tlsMs", "firstByteMs", "bodyMs"))

    def check(self):
        if (self.policy.stopping.is_set() and self.kind != "cleanup") or (self.cancelled and self.cancelled.is_set()):
            raise Cancelled()
        if time.monotonic() >= self.deadline:
            raise TimeoutError()

    def mark(self, stage):
        now = time.monotonic()
        key = self.stage + "Ms"
        if key in self.timings:
            self.timings[key] = _ms(now - self.since)
        self.stage, self.since = stage, now

    def connect_limit(self):
        return min(self.policy.profile.connect, self.deadline - time.monotonic())

    def record(self, error, retryable, status):
        now = time.monotonic()
        timings = dict(self.timings, totalMs=_ms(now - self.started))
        return {"operation": self.kind, "proxyConfigured": self.proxy_configured, "proxyUsed": self.proxy_used,
                "reused": self.reused, "httpStatus": status if status is not None else self.status,
                "timeoutMs": _ms(self.deadline - self.started), "elapsedMs": timings["totalMs"],
                "failureStage": self.stage if error else None, "errorType": error,
                "failedStageMs": _ms(now - self.since) if error else None,
                "retryable": retryable, "timings": timings}

class Network:
    """No process-wide defaults. A single cloud foreground process owns this policy."""

    def __init__(self, profile):
        self.profile = profile
        self.stopping = threading.Event()
        self.measurements = []
        self.started = None
        self.elapsed = 0
        self.receipts = False
        self.cleanup_until = None
        self.fatal = None
        self._cooldowns = {}
        self._lock = threading.Lock()

    def stop(self):
        if not self.stopping.is_set():
            self.cleanup_until = time.monotonic() + 2
            self.stopping.set()

    def start_probe(self):
        self.started = time.monotonic()
        self.measurements.clear()

    def finish_probe(self, invalid=False):
        self.elapsed = _ms(time.monotonic() - self.started)
        if invalid and self.measurements and not self.measurements[-1]["errorType"]:
            self.measurements[-1].update(failureStage="validate", errorType="invalid_response", retryable=False)

    def diagnostics(self):
        last = self.measurements[-1] if self.measurements else {}
        return {**last, "elapsedMs": self.elapsed, "attempts": len(self.measurements),
                "attemptDetails": self.measurements, "settings": self.profile.settings()}

    def perform(self, kind, timeout, make_request, *, endpoint=None):
        from . import client

        duration, retries = self.profile.budget(kind, timeout)
        cap, cancelled = _scope.get()
        deadline = time.monotonic() + self.profile.deadline
        if cap is not None:
            deadline = min(cap, deadline)
        if kind == "cleanup" and self.cleanup_until is not None:
            deadline = min(deadline, self.cleanup_until)
        if self.fatal:
            raise client.TransportError("Network access denied.") from PermissionError()
        probe = kind in ("manifest", "health", "legacyApi")
        for number in range(retries + 1):
            # Long polling, reconnect and heartbeat share /state but not a socket.
            with self._lock:
                # A CONNECT limit covers this site's tunnel, including writes
                # on other routes. Never misreport it as an origin response.
                for key in ("proxyTunnel", endpoint):
                    if key not in self._cooldowns:
                        continue
                    until, status = self._cooldowns[key]
                    remaining = until - time.monotonic()
                    if remaining > 0:
                        failure = client.ProxyTunnelError if key == "proxyTunnel" else client.HTTPFailure
                        raise failure(status, retry_after=math.ceil(remaining))
                    del self._cooldowns[key]
            attempt = Attempt(self, kind, min(deadline, time.monotonic() + duration))
            token = _current.set(attempt)
            try:
                attempt.check()
                result = make_request(attempt.deadline - time.monotonic())
                attempt.check()
                if probe:
                    self.measurements.append(dict(attempt.record(None, False, None), attempt=number + 1))
                return result
            except client.PollInterrupted:
                raise
            except (client.BridgeError, OSError, ValueError, http.client.HTTPException) as exc:
                error, transient, status = classify(exc, attempt.stage)
                # These phases finish before HTTP sends origin headers. Once
                # writing begins, even an immediate reset has unknown outcome.
                if isinstance(exc, client.TransportError) and attempt.stage in ("dns", "connect", "proxyTunnel", "tls"):
                    exc.before_send = True
                    exc.stage = attempt.stage
                if error in ("network_policy", "proxy_configuration", "proxy_denied", "tls_certificate") or (
                    error == "access_denied" and status in (403, 407, 451) and kind in ("poll", "sync", "authority", "admission")
                ):
                    self.fatal = error
                advice = getattr(exc, "retry_after", None)
                record = dict(attempt.record(error, transient, status), attempt=number + 1)
                if advice is not None:
                    record["retryAfterSeconds"] = advice
                    key = "proxyTunnel" if attempt.stage == "proxyTunnel" else endpoint
                    if key and transient and advice > 0:
                        with self._lock:
                            until = time.monotonic() + advice
                            if self._cooldowns.get(key, (0,))[0] < until:
                                self._cooldowns[key] = (until, status)
                if probe:
                    self.measurements.append(record)
                delay = max(advice or 0, 2**number + random.uniform(0, 0.5))
                if (not transient or number >= retries or time.monotonic() + delay >= deadline
                        or self.stopping.is_set() or (cancelled and cancelled.is_set())):
                    if isinstance(exc, client.BridgeError):
                        raise
                    raise client.TransportError("Network request failed.") from exc
                record["backoffMs"] = _ms(delay)
            finally:
                _current.reset(token)
            until = time.monotonic() + delay
            while (remaining := until - time.monotonic()) > 0:
                if (cancelled and cancelled.is_set()) or self.stopping.wait(min(remaining, 0.1) if cancelled else remaining):
                    raise client.TransportError("Network request cancelled.") from Cancelled()
