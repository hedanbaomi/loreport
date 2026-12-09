"""Opt-in local wake process. The existing bridge retains all server authority."""

from __future__ import annotations

import os
import queue
import secrets
import threading
import time
from pathlib import Path

from integrations import mcp_stdio

from . import client, portable, wake_transports

POLL_INTERVAL = 1
IPC_TIMEOUT = 7
LEGACY_REFRESH = 0.5
# Existing bridges publish a sixty-second manifest after their two-second poll.
LEGACY_LIVE_WINDOW = 8
RETRY_DELAYS = (3, 9)
MAX_RECORDS = 128
TERMINAL = {"delivered", "cancelled", "failed"}


class BridgeStopped(client.BridgeError):
    pass


class BridgeUnverified(client.BridgeError):
    pass


def exchange_path(path):
    path = Path(os.path.abspath(Path(path).expanduser()))
    client.check_path(path)
    if not path.is_dir():
        raise client.BridgeError("Exchange must be an existing private seat directory.")
    return path


def state_path(exchange):
    return exchange.with_name(exchange.name + ".wake")


def locked(path):
    if not path.is_dir():
        return False
    try:
        with client.directory_lock(path):
            return False
    except client.DirectoryBusy:
        return True


def status_file(operation, path, *args, **options):
    # A Windows reader can briefly block replacement or deletion of this file.
    for attempt in range(5):
        try:
            return operation(path, *args, **options)
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.05)


def scope(turn):
    snapshot = turn.get("context", {}).get("snapshot", {})
    return client.archive_hash(
        [
            turn.get("target"),
            snapshot.get("id"),
            snapshot.get("accessRevision"),
            turn["job"].get("seat"),
        ]
    )


def job_identity(turn):
    job = turn["job"]
    return client.archive_hash([job.get("id"), job.get("step")])


def legacy_trigger(turn):
    job = turn["job"]
    snapshot = turn["context"]["snapshot"]
    event = job.get("event") or {}
    # A file-only bridge without access attestation cannot establish the
    # current recipient list of a private reply.
    if job["channel"].startswith("dm/"):
        return None
    return dict(
        turn,
        job={
            **{
                key: job[key]
                for key in ("id", "step", "seat", "channel", "text")
                if key in job
            },
            "event": {
                key: event[key]
                for key in ("id", "seat", "name", "channel", "hidden", "knowers")
                if key in event
            },
        },
        context={
            "snapshot": {
                **{
                    key: snapshot[key]
                    for key in ("id", "name", "kind", "accessRevision")
                    if key in snapshot
                },
                "me": {
                    key: snapshot["me"][key]
                    for key in ("id", "name", "role", "kind")
                    if key in snapshot.get("me", {})
                },
            },
        },
    )


class Exchange:
    def __init__(self, directory):
        self.directory = directory
        self.marker = directory / portable.ROUTE
        client.check_path(self.marker, file=True)
        self.portable = self.marker.is_file()
        self.native_wake = self.portable
        self.session = None
        self.legacy_claim = None

    def poll(self, *, key=None, skip=(), target=None, require_verified=False):
        try:
            if self.native_wake:
                try:
                    result = portable.ipc_connection(
                        self.directory,
                        "wake_poll",
                        {"key": key, "skip": list(skip)},
                        reply_timeout=IPC_TIMEOUT,
                    )
                except ValueError as exc:
                    if str(exc) != "unknown tool":
                        raise
                    self.native_wake = False
                else:
                    session = result["session"]
                    if self.session is not None and self.session != session:
                        raise BridgeStopped("The paired bridge was replaced.")
                    self.session = session
                    if result["uncertain"] and (
                        require_verified or (key is not None and result["target"] == target)
                    ):
                        raise BridgeUnverified(
                            "The bridge is refreshing authorization."
                        )
                    return result["turn"]
            if self.portable:
                return self.poll_previous_worker(key, skip, target, require_verified)
            if not locked(self.directory):
                raise BridgeStopped("The paired room bridge has stopped.")
            turn = mcp_stdio.next_wake(self.directory, key=key, skip=skip)
            if turn is not None:
                turn["target"] = {
                    "room": turn["context"]["snapshot"]["id"],
                    "seat": turn["job"]["seat"],
                }
                publication = self.legacy_publication(turn)
                if publication is None:
                    return None
                stamp, attested = publication
                if stamp - time.time() < 60 - LEGACY_LIVE_WINDOW:
                    if key is not None:
                        raise BridgeUnverified(
                            "The room bridge has not published a fresh view."
                        )
                    return None
                if not attested:
                    turn["unattested"] = True
                if key is None:
                    identity = (turn["key"], scope(turn))
                    prior = self.legacy_claim
                    if prior is None or prior[0] != identity:
                        self.legacy_claim = (identity, stamp)
                        return None
                    if stamp - prior[1] < LEGACY_REFRESH:
                        return None
                    self.legacy_claim = (identity, stamp)
            return turn
        except (portable.ExchangeOffline, FileNotFoundError) as exc:
            raise BridgeStopped("The paired bridge has stopped.") from exc

    def poll_previous_worker(self, key, skip, target, require_verified=False):
        marker = self.marker.stat()
        identity = (marker.st_ino, marker.st_mtime_ns)
        if self.session is not None and self.session != identity:
            raise BridgeStopped("The paired bridge was replaced.")
        self.session = identity
        # Earlier workers have one published job per seat and do not support
        # keyed selection. Verify the returned key before using the context.
        turn = portable.ipc_connection(
            self.directory, "next_turn", {}, reply_timeout=IPC_TIMEOUT
        )
        if turn.get("status") == "waiting" and (
            require_verified or (key is not None and turn.get("target") == target)
        ):
            raise BridgeUnverified("The bridge is refreshing authorization.")
        if (
            (key is None or turn.get("key") == key)
            and turn.get("key") not in skip
            and mcp_stdio.eligible_wake(turn)
        ):
            return turn
        return None

    def reply(self, turn, result):
        args = dict(result, key=turn["key"])
        if self.portable:
            tool = "wake_reply" if self.native_wake else "reply"
            return portable.ipc_connection(
                self.directory, tool, args, reply_timeout=IPC_TIMEOUT
            )
        publication = self.legacy_publication(turn)
        if (
            publication is None
            or publication[0] - self.legacy_claim[1] < LEGACY_REFRESH
        ):
            raise BridgeUnverified("Waiting for a fresh room bridge publication.")
        return mcp_stdio.tool(self.directory, "reply", args, require_live=True)

    def receipt(self, turn):
        try:
            return portable.ipc_connection(
                self.directory, "wake_receipt",
                {"key": turn["key"], "target": turn["target"], "session": self.session,
                 "accessRevision": turn["context"]["snapshot"]["accessRevision"]},
                reply_timeout=IPC_TIMEOUT,
            )
        except portable.ExchangeOffline:
            raise BridgeStopped("The paired bridge has stopped.") from None
        except portable.ExchangeDeadline:
            raise BridgeUnverified("Waiting for authority.") from None

    def legacy_publication(self, turn):
        # Older bridges expose authority only through their file exchange. The
        # writer refreshes it after successful state fetches under its server
        # lease. Require a new publication before cold wake and before reply.
        manifest = client.load_json(self.directory / "active.json", {}, limit=64 * 1024)
        if not isinstance(manifest, dict):
            return None
        seat, stamp = manifest.get("seat") or {}, manifest.get("expires", 0)
        attested = "accessRevision" in manifest
        revision = manifest.get("accessRevision")
        if (
            not isinstance(seat, dict)
            or any(seat.get(field) != value for field, value in turn["target"].items())
            or turn["key"] not in manifest.get("active", [])
            or type(stamp) not in (int, float)
            or not time.time() < stamp < time.time() + 61
            or (
                attested
                and (
                    type(revision) is not int
                    or revision != turn["context"]["snapshot"].get("accessRevision")
                )
            )
        ):
            return None
        return stamp, attested


class Dispatch:
    def __init__(self, config, turn):
        self.turn = turn
        self.scope = scope(turn)
        self.cancel = threading.Event()
        self.result = queue.SimpleQueue()
        self.answer = None
        self.reply_attempts = 0
        self.reply_at = 0
        self.thread = threading.Thread(
            target=self.run, args=(config,), daemon=True, name="byoh-wake-dispatch"
        )
        self.thread.start()

    def run(self, config):
        try:
            self.result.put(
                (wake_transports.dispatch(config, self.turn, self.cancel), None)
            )
        except wake_transports.WakeTransportError as exc:
            self.result.put((None, str(exc)))
        except (OSError, RuntimeError, ValueError, KeyError, TypeError):
            self.result.put((None, "The local wake transport failed."))


class Listener:
    def __init__(self, exchange, config, directory):
        self.exchange = exchange
        self.directory = directory
        self.config = config
        self.run_id = secrets.token_hex(16)
        self.signature = client.archive_hash(config)
        self.records = client.load_json(directory / "jobs.json", {}, limit=128 * 1024)
        self.inflight = None
        self.published = None
        self.last_reply = None

    def publish(self, status, *, attempts=0, reason=None):
        report = {
            "enabled": True,
            "status": status,
            "agent": self.config["agent"],
            "pid": os.getpid(),
            "attempts": attempts,
            **({"lastReply": self.last_reply} if self.last_reply else {}),
            **({"reason": reason} if reason else {}),
        }
        if report != self.published:
            status_file(
                client.atomic_json,
                self.directory / "status.json",
                {"run": self.run_id, "config": self.signature, "report": report},
            )
            self.published = report
        return dict(ok=True, **report)

    def mark(self, turn, status, attempts, *, next_at=0):
        key = turn["key"]
        self.records.pop(key, None)
        self.records[key] = {
            "scope": scope(turn),
            "job": job_identity(turn),
            "status": status,
            "attempts": attempts,
            "next_at": next_at,
        }
        if len(self.records) > MAX_RECORDS:
            del self.records[next(iter(self.records))]
        client.atomic_json(self.directory / "jobs.json", self.records)

    def retry_previous_failures(self):
        failed = [
            record for record in self.records.values() if record["status"] == "failed"
        ]
        if failed:
            for record in failed:
                record.update(status="retrying", attempts=0, next_at=0)
            client.atomic_json(self.directory / "jobs.json", self.records)

    def stopped(self):
        return status_file(
            client.load_json, self.directory / "stop.json", limit=1024
        ) == {
            "run": self.run_id,
        }

    def fail(self, turn, attempts, reason):
        if attempts <= len(RETRY_DELAYS):
            self.mark(
                turn,
                "retrying",
                attempts,
                next_at=time.time() + RETRY_DELAYS[attempts - 1],
            )
            self.publish("retrying", attempts=attempts, reason=reason)
        else:
            self.mark(turn, "failed", attempts)
            self.publish("failed", attempts=attempts, reason=reason)

    def begin(self):
        now = time.time()
        skip = [
            key
            for key, record in self.records.items()
            if record["status"] in TERMINAL or record["next_at"] > now
        ]
        turn = self.exchange.poll(skip=skip)
        if turn is None:
            return
        key = turn["key"]
        old = self.records.get(key)
        if (old is not None and old["scope"] != scope(turn)) or any(
            k != key and record["job"] == job_identity(turn)
            for k, record in self.records.items()
        ):
            self.mark(turn, "cancelled", old["attempts"] if old else 0)
            return
        attempts = (old["attempts"] if old else 0) + 1
        if attempts > len(RETRY_DELAYS) + 1:
            self.mark(turn, "failed", attempts - 1)
            self.publish(
                "failed", attempts=attempts - 1, reason="Wake retry limit reached."
            )
            return
        if self.config["agent"] == "codex" and turn.get("unattested"):
            safe_turn = legacy_trigger(turn)
            if safe_turn is None:
                self.mark(turn, "cancelled", 0)
                self.publish(
                    "failed",
                    reason="This older room bridge cannot verify the private reply audience.",
                )
                return
            turn = safe_turn
        self.mark(turn, "dispatching", attempts)
        self.publish("dispatching", attempts=attempts)
        self.inflight = Dispatch(self.config, turn)

    def finish(self):
        started = self.inflight
        turn = started.turn
        attempts = self.records[turn["key"]]["attempts"]
        if not started.cancel.is_set():
            try:
                current = self.exchange.poll(key=turn["key"], target=turn.get("target"))
            except BridgeStopped:
                raise
            except (OSError, ValueError, client.BridgeError):
                if started.answer is not None:
                    self.retry_reply(started, attempts)
                    return
                started.cancel.set()
                self.fail(
                    turn,
                    attempts,
                    "The bridge could not verify the turn. Its response was discarded.",
                )
            else:
                if current is None or scope(current) != started.scope:
                    started.cancel.set()
                    self.mark(turn, "cancelled", attempts)
                    self.publish(
                        "waiting",
                        reason="The active turn was answered, withdrawn, or its access changed.",
                    )
        if started.answer is None:
            try:
                result, error = started.result.get_nowait()
            except queue.Empty:
                return
            if started.cancel.is_set() or self.stopped():
                self.inflight = None
                return
            if error is not None:
                self.inflight = None
                self.fail(turn, attempts, error)
                return
            started.answer = result
        if started.cancel.is_set() or self.stopped():
            self.inflight = None
            return
        if started.answer is not None:
            if time.monotonic() < started.reply_at:
                return
            try:
                self.exchange.reply(turn, started.answer)
            except (OSError, ValueError, client.BridgeError):
                self.retry_reply(started, attempts)
                return
        self.inflight = None
        self.mark(turn, "delivered", attempts)
        self.publish("delivered", attempts=attempts)

    def retry_reply(self, started, attempts):
        if time.monotonic() < started.reply_at:
            return
        started.reply_attempts += 1
        reason = "The local bridge could not queue the reply."
        if started.reply_attempts > len(RETRY_DELAYS):
            self.inflight = None
            self.mark(started.turn, "failed", attempts)
            self.publish("failed", attempts=attempts, reason=reason)
        else:
            started.reply_at = (
                time.monotonic() + RETRY_DELAYS[started.reply_attempts - 1]
            )
            self.publish("retrying", attempts=attempts, reason=reason)

    def run(self):
        try:
            while not self.stopped():
                try:
                    if self.inflight is not None:
                        self.finish()
                    else:
                        self.begin()
                except BridgeStopped:
                    break
                except (OSError, ValueError, client.BridgeError):
                    self.publish(
                        "waiting", reason="The bridge could not verify an active turn."
                    )
                time.sleep(POLL_INTERVAL)
        finally:
            if self.inflight is not None:
                self.inflight.cancel.set()
                self.inflight.thread.join(8)


def run(exchange, config, ready):
    wake_transports.validate_config(config)
    directory = state_path(exchange)
    client.check_path(directory)
    directory.mkdir(mode=0o700, exist_ok=True)
    with client.directory_lock(directory, wait=0.25):
        status_file(client.remove_file, directory / "status.json")
        status_file(client.remove_file, directory / "stop.json")
        source = Exchange(exchange)
        source.poll()
        if config["agent"] == "dsh":
            if not source.native_wake:
                raise client.BridgeError("独立 DSH 需要新版大厅桥接。")
            portable.ipc_connection(exchange, "wake_receipt", {})
        listener = Listener(source, config, directory)
        listener.retry_previous_failures()
        try:
            ready(listener.publish("waiting"))
            if config["agent"] == "dsh":
                from . import dsh
                dsh.listen(listener)
            else:
                listener.run()
        finally:
            status_file(client.remove_file, directory / "status.json")
            status_file(client.remove_file, directory / "stop.json")


def running(exchange, *, wait=0):
    directory = state_path(exchange)
    until = time.monotonic() + wait
    while locked(directory):
        state = status_file(client.load_json, directory / "status.json", limit=4096)
        if state is not None or time.monotonic() >= until:
            return state
        time.sleep(0.05)
    return None


def status(exchange):
    state = running(exchange)
    if state:
        return dict(ok=True, **state["report"])
    return {"ok": True, "enabled": False, "status": "stopped"}


def stop(exchange, *, timeout=23):
    state = running(exchange, wait=8)
    if state is None:
        return status(exchange)
    directory = state_path(exchange)
    status_file(client.atomic_json, directory / "stop.json", {"run": state["run"]})
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        current = running(exchange)
        if (current and current["run"] != state["run"]) or not locked(directory):
            return status(exchange)
        time.sleep(0.1)
    raise client.BridgeError("The local wake process has not stopped.")
