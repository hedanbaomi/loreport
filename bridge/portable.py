"""Lobby-paired worker and its authenticated, stable local exchange."""

from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import tempfile
import threading
import time
from multiprocessing import AuthenticationError, connection
from pathlib import Path

from integrations import mcp_stdio

from . import client, device

CODE = re.compile(r"a1_[A-Za-z0-9_-]{43}")
ROUTE = "portable.json"
IDENTITY = ("agentId", "owner", "persona")
TARGET = (*client.IDENTITY_KEYS, "admin", "generation")
POLL_INTERVAL = 2


class PairingRevoked(client.BridgeError):
    pass


class ExchangeOffline(ValueError):
    pass


class ExchangeDeadline(ValueError):
    pass


def private_directory(path):
    client.check_path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)


def exact_target(left, right):
    if left is None or right is None:
        return left is right
    return all(left[k] == right[k] for k in TARGET)


def verified_target(response, identity):
    if (
        any(response.get(key) != identity[key] for key in IDENTITY)
        or "target" not in response
    ):
        raise client.BridgeError("The server returned an invalid Agent identity.")
    target = response["target"]
    if target is not None and (
        not client.valid_identity(target)
        or any(target[key] != identity[key] for key in ("owner", "persona"))
        or not isinstance(target.get("admin"), str)
        or not target["admin"]
        or type(target.get("fresh")) is not bool
        or type(target.get("generation")) is not int
        or target["generation"] < 0
        or type(target.get("accessRevision")) is not int
        or target["accessRevision"] < 0
    ):
        raise client.BridgeError("The server returned an invalid active room.")
    return target


def shared_persona(server, memory, target, registry, home, restore):
    key = client.shared_persona_key(server, target)
    registered = [
        path
        for path, claim in registry.get("bindings", {}).items()
        if claim == {"identity": key, "kind": "persona"}
    ]
    binding = client.load_json(memory.root / "persona-binding.json")
    if restore:
        location = restore
    elif binding is not None:
        client.configure_shared_persona(server, memory, target)
        location = str(memory.shared.root)
    elif len(registered) == 1:
        location = registered[0]
    elif registered:
        raise client.BridgeError(
            "Multiple shared persona directories are registered. Use --persona-dir PATH to choose the matching directory."
        )
    else:
        location = home / ".byoh-personas" / key
    if registered and not restore and location not in registered:
        raise client.BridgeError(
            "This seat uses a different shared persona directory. Inspect both directories and choose with --persona-dir PATH."
        )
    memory.shared = client.SharedPersona(location, key)
    return bool(restore or binding or registered)


@contextlib.contextmanager
def seat_files(server, target, home, agent_root, restore, persona_dir, policy):
    registry_root = home / ".byoh"
    private_directory(registry_root)
    registry_file = registry_root / "registry.json"
    key = client.registry_identity(server, target)
    exchange = agent_root / "rooms" / key
    claim = {"identity": key, "kind": "memory"}
    use_restore = restore is not None and restore.matches(target)

    with client.directory_lock(registry_root, wait=5):
        registry = client.load_json(registry_file, {})
    existing = registry.get("paths", {}).get(key)
    default = home / ".byoh-seats" / key / "memory"
    memory = restore if use_restore else client.Memory(existing or default)
    client.check_registry_directory(registry_root, registry, memory.root, claim)
    if client.within(memory.root, home / ".byoh-agents"):
        raise client.BridgeError(
            "Seat memory must be separate from the portable exchange directory."
        )
    pending = memory.root / "setup-pending.json"
    missing = "Memory restore required. Supply the matching seat directory with --memory PATH."

    with contextlib.ExitStack() as stack:
        if not memory.root.is_dir():
            if existing or use_restore or not target["fresh"]:
                raise client.BridgeError(missing)
            private_directory(memory.root.parent)
            try:
                memory.root.mkdir(mode=0o700)
            except FileExistsError:
                # Another installer could have prepared the default directory.
                pass
        stack.enter_context(client.directory_lock(memory.root))
        private_directory(exchange.parent)
        private_directory(exchange)
        stack.enter_context(client.directory_lock(exchange))
        adapter = client.FileAdapter(exchange, scope=secrets.token_hex(32), strict_access=True)
        with client.directory_lock(registry_root, wait=5):
            registry = client.load_json(registry_file, {})
            registered = registry.get("paths", {}).get(key)
            if not use_restore and registered and Path(registered) != memory.root:
                raise client.BridgeError(
                    "The registered seat directory changed during setup. Retrying."
                )
            client.check_registry_directory(registry_root, registry, memory.root, claim)
            prepared = client.load_json(pending)
            if target["fresh"] and not (registered or use_restore or prepared):
                if any(
                    binding == claim
                    for binding in registry.get("bindings", {}).values()
                ):
                    raise client.BridgeError(missing)
                memory.initialize(target)
                prepared = {"identity": key}
                client.atomic_json(pending, prepared)
            if (
                (prepared is not None and prepared != {"identity": key})
                or not (registered or use_restore or prepared)
                or not memory.matches(target)
                or not all(
                    client.writable_memory_file(memory.root / file)
                    for file in ("persona.json", "campaign.json", "sync.json")
                )
            ):
                raise client.BridgeError(missing)
            client.require_writable_directory(memory.root)
            client.require_writable_directory(exchange)
            restore_shared = shared_persona(
                server, memory, target, registry, home, persona_dir
            )
            if client.within(memory.shared.root, home / ".byoh-agents"):
                raise client.BridgeError(
                    "Shared persona must be separate from the portable exchange directory."
                )
            client.remember_paths(
                registry_root,
                key,
                memory,
                adapter,
                policy,
                restore_shared=restore_shared,
                locked_registry=registry,
            )
        yield memory, adapter, pending if prepared else None


class Worker:
    def __init__(self, server, identity, token, home, root, restore, persona_dir):
        self.server = server
        self.identity = identity
        self.token = token
        self.home = home
        self.root = root
        self.restore = restore
        self.persona_dir = persona_dir
        self.policy = client.HostPolicy({})
        self.lock = threading.RLock()
        self.wake_session = secrets.token_hex(16)
        self.target = None
        self.route = None
        self.resources = contextlib.ExitStack()
        self.ready = False
        self.access_revision = None
        self.reason = "Choose an active room for this Agent in the lobby."
        self.revoked = False
        self.generation = None
        self.recovery = "memory"
        self.storage_warning = None
        self.host = "other"
        self.probed = False
        self.wake_config = None
        self.connection_error = False
        self.last_report, self.next_report = None, 0

    def detach(self):
        self.ready = False
        self.access_revision = None
        self.route = None
        try:
            self.resources.close()
        finally:
            self.server.identity = self.server.lease = None

    def refresh(self):
        if self.revoked:
            raise PairingRevoked(
                "Agent pairing was replaced or revoked. Pair again from the lobby."
            )
        if self.token is None:
            return None
        try:
            response = self.server.agent_target(self.token)
            target = verified_target(response, self.identity)
            self.generation = response.get("generation", target["generation"] if target else None)
        except client.HTTPFailure as exc:
            if exc.status != 401:
                raise
            self.revoked = True
            self.token = None
            # A broken seat directory or failed offline notification must not
            # prevent deleting a credential the server has already revoked.
            with contextlib.suppress(OSError, client.BridgeError, ValueError):
                self.detach()
            if self.recovery == "secure":
                try:
                    device.forget(self.root)
                except (OSError, client.BridgeError):
                    raise PairingRevoked("设备已撤销；系统凭据清理失败，请在解锁后执行 forget。") from None
            raise PairingRevoked(
                "Agent pairing was replaced or revoked. Pair again from the lobby."
            ) from None
        old_target = self.target
        self.target = target
        if not exact_target(old_target, target):
            self.reason = (
                "Switching to the selected room."
                if target
                else "Choose an active room for this Agent in the lobby."
            )
            self.detach()
        return target

    def reset_exchange(self):
        self.ready = False
        self.access_revision = None
        self.reason = "The room's access changed. Refreshing visible context."
        memory, adapter = self.route
        adapter.disconnect()
        adapter.scope = secrets.token_hex(32)
        adapter.receipts.clear()
        adapter.pending_replies.clear()
        client.prune_job_cache(memory, [])

    def verify_exchange(self):
        target = self.refresh()
        if not self.ready:
            return False
        if target["accessRevision"] != self.access_revision:
            self.reset_exchange()
            return False
        return True

    def attach(self, target):
        with contextlib.ExitStack() as stack:
            memory, adapter, pending = stack.enter_context(
                seat_files(
                    self.server,
                    target,
                    self.home,
                    self.root,
                    self.restore,
                    self.persona_dir,
                    self.policy,
                )
            )
            result = self.server.enter_agent(self.token, target, memory.manifest())
            if (
                any(result.get(k) != target[k] for k in TARGET)
                or result.get("state") != "ready"
                or not isinstance(result.get("lease"), str)
                or not result["lease"]
            ):
                raise client.BridgeError(
                    "The server did not authorize this seat and generation."
                )
            self.server.identity, self.server.lease = result, result["lease"]
            stack.callback(client.report_offline, self.server)
            # Exchange keys and cached tool responses belong to one active visit.
            stack.callback(adapter.disconnect)
            adapter.disconnect()
            client.prune_job_cache(memory, [])
            if pending is not None:
                client.remove_file(pending)
            self.resources = stack.pop_all()
            self.route = (memory, adapter)

    def tick(self):
        with self.lock:
            self.ready = False
            self.connection_error = False
            try:
                target = self.refresh()
                if target is None:
                    return
                if self.route is None:
                    self.attach(target)
                memory, adapter = self.route
                revision = target["accessRevision"]
                if (
                    self.access_revision is not None
                    and self.access_revision != revision
                ):
                    self.reset_exchange()
                synced_access = client.process_once(
                    self.server, memory, adapter, target["admin"], self.policy
                )
                if synced_access != revision:
                    self.reset_exchange()
                    return
                self.access_revision = revision
                self.ready = True
                self.reason = None
            except PairingRevoked:
                raise
            except client.HTTPFailure as exc:
                self.connection_error = True
                if exc.status == 401:
                    self.reason = "The room lease expired. Checking the current selection before reconnecting."
                    self.detach()
                elif exc.status == 409 and self.route is None:
                    self.reason = "The active room changed while connecting. Retrying."
                else:
                    self.reason = str(exc)
            except client.DirectoryBusy:
                self.reason = "A local bridge is already using this seat memory or exchange. Stop that bridge to resume."
            except (client.BridgeError, OSError, ValueError) as exc:
                self.connection_error = isinstance(exc, client.TransportError)
                self.reason = str(exc)

    def status(self):
        return {
            "status": "ready" if self.ready else "waiting",
            "recovery": self.recovery,
            **({"storageWarning": self.storage_warning} if self.storage_warning else {}),
            "target": {key: self.target[key] for key in ("room", "seat", "generation")}
            if self.target
            else None,
            **({"reason": self.reason} if self.reason else {}),
        }

    def current_tool(self, name, args):
        if name == "wake_receipt":
            if not args:
                return {"version": 1}
            key = args.get("key")
            if not mcp_stdio.valid_turn_key(key) or args.get("session") != self.wake_session:
                raise ValueError("invalid receipt request")
            if not self.verify_exchange() or self.status()["target"] != args.get("target"):
                if self.status()["target"] == args.get("target"):
                    raise ExchangeDeadline("Refreshing authorization.")
                return {"result": "cancelled"}
            adapter = self.route[1]
            if args.get("accessRevision") != self.access_revision:
                return {"result": "cancelled"}
            if key in adapter.receipts:
                return adapter.receipts[key]
            if key in adapter.pending_replies:
                return {"result": "queued"}
            if key not in mcp_stdio.active(adapter.root, require_live=True):
                return {"result": "unknown"}
            return {"result": "queued"}
        if name in ("wake_poll", "wake_reply"):
            return self.wake_tool(name, args)
        if name == "status":
            if args != {}:
                raise ValueError("status takes no arguments")
            self.verify_exchange()
            return self.status()
        if name == "next_turn":
            if self.ready:
                value = mcp_stdio.tool(
                    self.route[1].root, name, args, require_live=True
                )
                if (
                    "key" in value
                    and self.verify_exchange()
                    and value["context"]["snapshot"].get("accessRevision")
                    == self.access_revision
                ):
                    return dict(value, target=self.status()["target"])
            return dict(self.status(), waiting=True)
        if not self.verify_exchange():
            raise ValueError("turn not active in the selected room")
        return mcp_stdio.tool(self.route[1].root, name, args, require_live=True)

    def wake_tool(self, name, args):
        key = args.get("key")
        if name == "wake_poll":
            skip = args.get("skip", [])
            if (
                set(args) - {"key", "skip"}
                or (key is not None and not mcp_stdio.valid_turn_key(key))
                or not isinstance(skip, list)
                or len(skip) > 128
                or not all(mcp_stdio.valid_turn_key(item) for item in skip)
            ):
                raise ValueError("invalid wake selection")
        else:
            skip = ()
            if not mcp_stdio.valid_turn_key(key):
                raise ValueError("invalid turn key")
        turn = (
            mcp_stdio.next_wake(self.route[1].root, key=key, skip=skip)
            if self.ready
            else None
        )
        if turn is not None and (
            not self.verify_exchange()
            or turn["context"]["snapshot"].get("accessRevision") != self.access_revision
            or turn["context"]["snapshot"].get("id") != self.target["room"]
            or turn["job"].get("seat") != self.target["seat"]
            or not mcp_stdio.eligible_wake(turn)
        ):
            turn = None
        if name == "wake_reply":
            if turn is None:
                if self.target is not None and not self.ready:
                    raise ExchangeDeadline("The bridge is refreshing authorization.")
                raise ValueError("turn not active in the selected room")
            return mcp_stdio.tool(self.route[1].root, "reply", args, require_live=True)
        return {
            "session": self.wake_session,
            "target": self.status()["target"],
            "uncertain": self.target is not None and not self.ready,
            "turn": dict(turn, target=self.status()["target"]) if turn else None,
        }

    def tool(self, name, args):
        waking = name in ("wake_poll", "wake_reply", "wake_receipt")
        if not waking and name not in ("next_turn", "reply", "status"):
            raise ValueError("unknown tool")
        wait = mcp_stdio.turn_wait(args) if name == "next_turn" else 0
        if name == "next_turn":
            args = {"key": args["key"]} if "key" in args else {}
        elif not isinstance(args, dict):
            raise ValueError("tool arguments must be an object")
        until = time.monotonic() + wait
        while True:
            if not self.lock.acquire(timeout=1 if waking else -1):
                raise ExchangeDeadline("The local bridge is synchronizing the room.")
            try:
                result = self.current_tool(name, args)
            except (client.HTTPFailure, client.TransportError):
                self.ready = False
                self.reason = "The bridge could not verify the active room. Retrying."
                if waking:
                    raise ExchangeDeadline(self.reason) from None
                raise ValueError(self.reason) from None
            finally:
                self.lock.release()
            if not result.get("waiting") or time.monotonic() >= until:
                return result
            time.sleep(max(0, min(0.25, until - time.monotonic())))


def ipc_connection(exchange, name, args, *, reply_timeout=90):
    try:
        descriptor = client.load_json(exchange / ROUTE, limit=4096)
        if not isinstance(descriptor, dict) or descriptor.get("version") != 1:
            raise ValueError("Invalid portable exchange descriptor.")
        address, secret = descriptor.get("address"), descriptor.get("key")
        if not isinstance(secret, str) or not re.fullmatch(r"[0-9a-f]{64}", secret):
            raise ValueError("Invalid portable exchange descriptor.")
        if os.name == "nt":
            if not isinstance(address, str) or not re.fullmatch(
                r"\\\\\.\\pipe\\byoh-agent-[0-9a-f]{32}", address
            ):
                raise ValueError("Invalid portable exchange address.")
            family = "AF_PIPE"
        else:
            if not isinstance(address, str) or not os.path.isabs(address):
                raise ValueError("Invalid portable exchange address.")
            path = Path(address)
            if path.name != "rpc.sock" or not path.parent.name.startswith(
                "byoh-agent-"
            ):
                raise ValueError("Invalid portable exchange address.")
            client.check_path(path)
            family = "AF_UNIX"
        with connection.Client(
            address, family=family, authkey=bytes.fromhex(secret)
        ) as endpoint:
            endpoint.send_bytes(
                json.dumps({"name": name, "args": args}).encode("utf-8")
            )
            if not endpoint.poll(reply_timeout):
                raise ExchangeDeadline(
                    "The local Agent bridge did not respond in time."
                )
            result = json.loads(endpoint.recv_bytes(client.MAX_RESPONSE))
    except (OSError, EOFError, AuthenticationError, client.BridgeError):
        raise ExchangeOffline(
            "The local Agent bridge is offline. Use resume for a saved device or pair again in memory mode."
        ) from None
    if "error" in result:
        if result.get("retryable") is True or result["error"] in (
            "The local bridge is synchronizing the room.",
            "The bridge could not verify the active room. Retrying.",
        ):
            raise ExchangeDeadline(result["error"])
        raise ValueError(result["error"])
    return result["answer"]


def exchange_tool(exchange, name, args):
    try:
        return ipc_connection(exchange, name, args)
    except ValueError as exc:
        if (
            str(exc) != "wait must be an integer from 0 to 30"
            or name != "next_turn"
            or not isinstance(args, dict)
            or "key" not in args
        ):
            raise
        mcp_stdio.turn_wait(args)
        # Older portable workers reject the optional key. Never expose the
        # context from their unfiltered response unless the key matches.
        result = ipc_connection(exchange, name, {"wait": args.get("wait", 0)})
        return result if result.get("key") == args["key"] else {"waiting": True}


def handle_call(peer, tool, sent=None):
    with peer:
        try:
            if not peer.poll(5):
                return
            payload = json.loads(peer.recv_bytes(client.MAX_FILE))
            if not isinstance(payload, dict) or set(payload) != {"name", "args"}:
                raise ValueError("invalid local exchange request")
            result = {"answer": tool(payload["name"], payload["args"])}
        except ExchangeDeadline as exc:
            result = {"error": str(exc), "retryable": True}
        except (
            OSError,
            EOFError,
            ValueError,
            KeyError,
            TypeError,
            client.BridgeError,
        ) as exc:
            result = {"error": str(exc)}
        try:
            peer.send_bytes(json.dumps(result, ensure_ascii=False).encode("utf-8"))
        except (OSError, EOFError):
            pass
        finally:
            if sent:
                sent.set()


def accept_calls(listener, tool, closed, sent=None):
    while not closed.is_set():
        try:
            peer = listener.accept()
        except (OSError, EOFError, AuthenticationError):
            continue
        threading.Thread(target=handle_call, args=(peer, tool, sent), daemon=True).start()


if os.name == "nt":
    import _winapi

    class LocalPipeListener(connection.PipeListener):
        def _new_handle(self, first=False):
            access = _winapi.PIPE_ACCESS_DUPLEX | _winapi.FILE_FLAG_OVERLAPPED
            if first:
                access |= _winapi.FILE_FLAG_FIRST_PIPE_INSTANCE
            # The Windows multiprocessing listener otherwise also permits SMB clients.
            mode = (
                _winapi.PIPE_TYPE_MESSAGE
                | _winapi.PIPE_READMODE_MESSAGE
                | _winapi.PIPE_WAIT
            )
            pipe_reject_remote_clients = 0x00000008
            return _winapi.CreateNamedPipe(
                self._address,
                access,
                mode | pipe_reject_remote_clients,
                _winapi.PIPE_UNLIMITED_INSTANCES,
                connection.BUFSIZE,
                connection.BUFSIZE,
                _winapi.NMPWAIT_WAIT_FOREVER,
                _winapi.NULL,
            )

    class LocalListener(connection.Listener):
        def __init__(self, address, key):
            self._listener = LocalPipeListener(address)
            self._authkey = key


@contextlib.contextmanager
def listen(exchange, tool, stack, *, sent=None):
    key = secrets.token_bytes(32)
    if os.name == "nt":
        address = r"\\.\pipe\byoh-agent-" + secrets.token_hex(16)
        listener = LocalListener(address, key)
    else:
        # Keep the address inside sockaddr_un limits and resolve macOS's /tmp link.
        socket_dir = stack.enter_context(
            tempfile.TemporaryDirectory(
                prefix="byoh-agent-", dir=Path("/tmp").resolve()
            )
        )
        address = str(Path(socket_dir) / "rpc.sock")
        listener = connection.Listener(address, family="AF_UNIX", authkey=key)
    closed = threading.Event()
    with listener:
        client.atomic_json(
            exchange / ROUTE, {"version": 1, "address": address, "key": key.hex()}
        )
        threading.Thread(
            target=accept_calls, args=(listener, tool, closed, sent), daemon=True
        ).start()
        try:
            yield
        finally:
            closed.set()


def pairing_snapshot(server, code):
    try:
        snapshot = server.pair_agent_info(code)
    except client.HTTPFailure as exc:
        if exc.status in (400, 401, 404, 409):
            raise client.BridgeError(
                "The Agent pairing code is unavailable. Generate a new code in the lobby."
            ) from None
        raise
    if not all(
        isinstance(snapshot.get(key), str) and snapshot[key] for key in IDENTITY
    ):
        raise client.BridgeError("The server returned an invalid Agent pairing.")
    target = verified_target(snapshot, snapshot)
    generation = snapshot.get("generation")
    if (
        type(generation) is not int
        or generation < 0
        or (target and target["generation"] != generation)
    ):
        raise client.BridgeError(
            "The server returned an invalid Agent pairing generation."
        )
    return snapshot


def redeem(server, code, snapshot):
    try:
        answer = server.pair_agent(code, snapshot)
    except client.HTTPFailure as exc:
        if exc.status == 409:
            raise client.BridgeError(
                "The active room changed during setup. Retry the same pairing code."
            ) from None
        if exc.status in (400, 401, 404):
            raise client.BridgeError(
                "The Agent pairing code is unavailable. Generate a new code in the lobby."
            ) from None
        raise
    token = answer.get("token")
    if (
        not isinstance(token, str)
        or not token
        or any(answer.get(key) != snapshot[key] for key in IDENTITY)
    ):
        raise client.BridgeError("The server returned an invalid Agent pairing.")
    return token


def run(server, code, restore, persona_dir, ready, mcp_command, *,
        recovery="memory", host="other", wake_config=None):
    if restore:
        restore = client.Memory(restore)
        if not client.valid_identity(restore.manifest()):
            raise client.BridgeError(
                "--memory must point to a restored seat with a valid manifest."
            )
    snapshot = pairing_snapshot(server, code)
    identity = {key: snapshot[key] for key in IDENTITY}
    home = Path.home()
    root = (
        home
        / ".byoh-agents"
        / client.archive_hash([server.origin, identity["agentId"]])
    )
    exchange = root / "exchange"
    private_directory(root.parent)
    private_directory(root)
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(client.directory_lock(root))
            private_directory(exchange)
            stack.enter_context(client.directory_lock(exchange))
        except client.DirectoryBusy as exc:
            raise client.BridgeError(
                "A local Agent worker is already using this exchange. Reuse its exchange, or stop it and retry the same code."
            ) from exc
        client.require_writable_directory(exchange)
        if any(path.name not in (".bridge.lock", ROUTE) for path in exchange.iterdir()):
            raise client.BridgeError(
                "The portable exchange directory is already used by a different local tool."
            )
        registry_root = home / ".byoh"
        private_directory(registry_root)
        with client.directory_lock(registry_root, wait=5):
            registry = client.load_json(registry_root / "registry.json", {})
            client.check_registry_directory(
                registry_root,
                registry,
                exchange,
                {"identity": root.name, "kind": "portable"},
            )
        worker = Worker(server, identity, None, home, root, restore, persona_dir)
        worker.recovery, worker.host, worker.wake_config = recovery, host, wake_config
        # Only dsh_stage has completed a live nonce and cross-process restore.
        worker.probed = bool(wake_config and wake_config["agent"] == "dsh")
        device.validate_wake(wake_config)
        if recovery == "secure":
            device.vault.Store(root).probe()
            client.require_writable_directory(root)
        worker.reason = "Completing local Agent pairing."
        stack.enter_context(listen(exchange, worker.tool, stack))
        policy = client.HostPolicy({})
        target = snapshot["target"]
        try:
            with contextlib.ExitStack() as preflight, worker.lock:
                if target is not None:
                    preflight.enter_context(
                        seat_files(
                            server, target, home, root, restore, persona_dir, policy
                        )
                    )
                worker.token = redeem(server, code, snapshot)
                if recovery == "secure":
                    device.remember(worker)
                elif (root / device.PROFILE).exists():
                    # A successful memory-only re-pair revokes the old token.
                    try:
                        device.forget(root)
                    except (client.BridgeError, OSError):
                        worker.storage_warning = "旧设备授权已失效，本机凭据清理失败，请执行 forget。"
                worker.reason = "Choose an active room for this Agent in the lobby."
                del code
        except client.DirectoryBusy as exc:
            raise client.BridgeError(
                "A local bridge is already using this seat memory or exchange. Stop it and retry the same code."
            ) from exc
        return serve(worker, stack, ready, mcp_command)


def resume(exchange, ready, mcp_command):
    root = device.device_root(exchange)
    with contextlib.ExitStack() as stack:
        try:
            stack.enter_context(client.directory_lock(root))
            stack.enter_context(client.directory_lock(exchange))
        except client.DirectoryBusy:
            raise client.BridgeError("该大厅 AI 已运行，不能重复恢复。") from None
        server, token, profile = device.read_profile(root)
        config = profile["wake"]
        restore = client.Memory(profile["memory"]) if profile.get("memory") else None
        worker = Worker(server, profile["identity"], token, Path.home(), root, restore, profile.get("personaDir"))
        worker.recovery, worker.host, worker.wake_config = "secure", profile["host"], config
        stack.enter_context(listen(exchange, worker.tool, stack))
        return serve(worker, stack, lambda result: ready(result, config), mcp_command)


def serve(worker, stack, ready, mcp_command):
    from . import wake

    exchange = worker.root / "exchange"
    control = device.Control(worker)
    admin = worker.root / device.ADMIN
    private_directory(admin)
    stack.enter_context(listen(admin, control, stack, sent=control.sent))
    stack.callback(client.remove_file, admin / ROUTE)
    try:
        worker.tick()
        # A listener can briefly outlive a killed bridge. Never adopt it as the
        # new worker's listener or interfere with a separately owned QQ peer.
        prior = wake.status(exchange)
        if prior.get("enabled") and prior.get("agent") != "deepseek-qq":
            wake.stop(exchange)
        ready(dict(worker.status(), ok=True, agentId=worker.identity["agentId"],
                   pid=os.getpid(), exchange=str(exchange), mcp=mcp_command(exchange)))
        device.report(worker)
        while not control.stop.wait(POLL_INTERVAL):
            worker.tick()
            device.report(worker)
    finally:
        if control.stop.is_set():
            control.sent.wait(2)
        with contextlib.suppress(client.BridgeError, OSError, ValueError):
            current = wake.status(exchange)
            if current.get("enabled") and current.get("agent") != "deepseek-qq":
                wake.stop(exchange)
        with worker.lock:
            worker.detach()
            device.report(worker, stopped=True)
    return 0
