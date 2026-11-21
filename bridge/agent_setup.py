"""Pair the local file bridge and expose its exchange through MCP or one-shot commands."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import queue
import re
import signal
import subprocess
import sys
import threading
from pathlib import Path

from . import client, portable

TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
STARTUP_TIMEOUT = 90
PAIR_IDENTITY_KEYS = (*client.IDENTITY_KEYS, "admin", "fresh")


def emit(value):
    print(json.dumps(value, ensure_ascii=True), flush=True)


def read_code():
    code = sys.stdin.readline(49).rstrip("\r\n")
    if not (TOKEN.fullmatch(code) or portable.CODE.fullmatch(code)):
        raise client.BridgeError(
            "Supply one pairing code from the lobby or room on stdin."
        )
    return code


def bundle_path():
    archive = getattr(__loader__, "archive", None)
    return str(Path(archive).absolute()) if archive else None


def python_executable():
    # The Windows venv launcher can create a second process, and ephemeral
    # environments can disappear while the MCP command is still registered.
    return getattr(sys, "_base_executable", None) or sys.executable


def mcp_command(exchange):
    bundle = bundle_path()
    if bundle:
        args = [bundle, "mcp"]
    else:
        args = [str(Path(__file__).resolve().parents[1] / "integrations/mcp_stdio.py")]
    return {
        "command": python_executable(),
        "args": [*args, "--exchange", str(exchange)],
    }


def private_directory(path):
    client.check_path(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)


def memory_restore_required():
    raise client.BridgeError(
        "Memory restore required. Restore the registered seat memory or supply its "
        "matching directory with --memory PATH, then retry the pairing code."
    )


def verify_memory(memory, identity):
    try:
        return memory.matches(identity) and all(
            client.writable_memory_file(memory.root / name)
            for name in ("persona.json", "campaign.json", "sync.json")
        )
    except (OSError, ValueError):
        return False


def pairing_snapshot(server, code):
    try:
        snapshot = server.pair_info(code)
    except client.HTTPFailure as exc:
        if exc.status == 401:
            raise client.BridgeError(
                "Pairing code expired, was already used, or the seat is unavailable. "
                "Generate a new code in the room."
            ) from None
        raise
    generation = snapshot.get("generation")
    if (
        not client.valid_identity(snapshot)
        or not isinstance(snapshot.get("admin"), str)
        or not snapshot["admin"]
        or type(snapshot.get("fresh")) is not bool
        or type(generation) is not int
        or generation < 0
        or snapshot["fresh"] != (generation == 0)
    ):
        raise client.BridgeError("The server returned an invalid seat identity.")
    return snapshot


def redeem_pairing(server, code, snapshot):
    try:
        credential = server.redeem(code, snapshot).get("credential")
    except client.HTTPFailure as exc:
        if exc.status == 409:
            raise client.BridgeError(
                "The seat changed while setup was preparing. Retry the same pairing code."
            ) from None
        if exc.status == 401:
            raise client.BridgeError(
                "The pairing code expired or is unavailable. Generate a new code in the room."
            ) from None
        raise
    if not isinstance(credential, str) or not TOKEN.fullmatch(credential):
        raise client.BridgeError("The server returned an invalid seat credential.")
    identity = server.identify(credential)
    if any(identity.get(key) != snapshot[key] for key in PAIR_IDENTITY_KEYS):
        raise client.BridgeError(
            "The seat identity changed during pairing. Review the seat in the room."
        )
    return credential


def lock_seat_directory(stack, path):
    try:
        stack.enter_context(client.directory_lock(path))
    except client.DirectoryBusy as exc:
        raise client.BridgeError(
            "A local bridge is already using this seat directory. Reuse its exchange "
            "or stop the running bridge and retry the same pairing code."
        ) from exc


def run_bridge(server, code, restore, persona_dir, ready, wake_config=None):
    if wake_config is not None:
        announce = ready

        def ready(report):
            try:
                wake_report = start_wake(Path(report["exchange"]), wake_config)
            except (client.BridgeError, OSError, ValueError) as exc:
                wake_report = {
                    "ok": False,
                    "enabled": False,
                    "status": "failed",
                    "reason": str(exc)
                    if isinstance(exc, client.BridgeError)
                    else "Could not start the local wake process.",
                }
            announce(dict(report, wake=wake_report))

    if portable.CODE.fullmatch(code):
        return portable.run(server, code, restore, persona_dir, ready, mcp_command)
    identity = pairing_snapshot(server, code)

    home = Path.home()
    registry_root = home / ".byoh"
    key = client.registry_identity(server, identity)
    private_directory(registry_root)
    with client.directory_lock(registry_root, wait=5):
        registry = client.load_json(registry_root / "registry.json", {})
    location = restore or registry.get("paths", {}).get(key)
    bindings = registry.get("bindings", {})
    default_root = home / ".byoh-seats" / key
    memory = client.Memory(location or default_root / "memory")
    exchange = default_root / "exchange"
    for root, kind in ((memory.root, "memory"), (exchange, "exchange")):
        claim = {"identity": key, "kind": kind}
        if client.within(root, registry_root) or any(
            client.within(root, Path(path)) and (root != Path(path) or binding != claim)
            for path, binding in bindings.items()
        ):
            raise client.BridgeError("The seat directories overlap registered state.")
    if client.within(memory.root, exchange):
        raise client.BridgeError("Memory and exchange must use separate directories.")

    pending_path = memory.root / "setup-pending.json"
    if not location and not identity["fresh"]:
        memory_restore_required()
    initialize = not location and not memory.root.exists()
    if initialize and any(
        binding == {"identity": key, "kind": "memory"} for binding in bindings.values()
    ):
        memory_restore_required()
    if not initialize and not memory.root.is_dir():
        memory_restore_required()

    with contextlib.ExitStack() as stack:
        private_directory(default_root.parent)
        private_directory(default_root)
        if initialize:
            # mkdir without exist_ok makes a competing installer fail closed.
            memory.root.mkdir(mode=0o700)
        lock_seat_directory(stack, memory.root)
        if initialize:
            memory.initialize(identity)
            client.atomic_json(pending_path, {"identity": key})
        pending = client.load_json(pending_path)
        if (
            pending is not None
            and (pending != {"identity": key} or not identity["fresh"])
        ) or (not location and pending is None):
            # A preparation from before a competing first connection is not a backup.
            memory_restore_required()
        if not verify_memory(memory, identity):
            memory_restore_required()
        client.require_writable_directory(memory.root)
        client.configure_shared_persona(server, memory, identity, persona_dir)
        private_directory(exchange)
        lock_seat_directory(stack, exchange)
        client.require_writable_directory(exchange)
        adapter = client.FileAdapter(exchange, strict_access=True)
        policy = client.HostPolicy({})
        client.remember_paths(
            registry_root, key, memory, adapter, policy, restore_shared=True
        )
        credential = redeem_pairing(server, code, identity)
        del code
        client.connect_seat(server, credential, memory, identity)
        del credential
        stack.callback(client.report_offline, server)
        # Run the server status callback even if cleaning up the local exchange fails.
        stack.callback(adapter.disconnect)
        if pending is not None:
            client.remove_file(pending_path)
        report = {
            "ok": True,
            "status": "ready",
            "memory": str(memory.root),
            "exchange": str(exchange),
            "pid": os.getpid(),
            "mcp": mcp_command(exchange),
        }
        return client.poll_bridge(
            server, memory, adapter, identity, policy, ready=lambda: ready(report)
        )


def receive_startup(stream, response):
    response.put(stream.readline())


def installer_command():
    bundle = bundle_path()
    entry = [bundle] if bundle else ["-m", "bridge.agent_setup"]
    return [python_executable(), *entry]


def launch_worker(command, payload, timeout, subject):
    detached = (
        {
            "creationflags": subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NEW_PROCESS_GROUP
        }
        if os.name == "nt"
        else {"start_new_session": True}
    )
    process = subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        encoding="utf-8",
        **detached,
    )
    started = False
    try:
        with process.stdin:
            process.stdin.write(payload)
        response = queue.Queue()
        reader = threading.Thread(
            target=receive_startup, args=(process.stdout, response), daemon=True
        )
        reader.start()
        try:
            line = response.get(timeout=timeout)
        except queue.Empty:
            raise client.BridgeError(
                f"The local {subject} did not become ready in time."
            ) from None
        if not line:
            raise client.BridgeError(f"The local {subject} exited during startup.")
        report = json.loads(line)
        if not report.get("ok"):
            raise client.BridgeError(report["error"])
        started = True
        return report
    finally:
        try:
            if not started:
                if process.poll() is None:
                    process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        finally:
            process.stdout.close()


def launch(server, code, restore, persona_dir, wake_config=None):
    command = [*installer_command(), "--server", server.base, "--worker"]
    if restore:
        command.extend(("--memory", restore))
    if persona_dir:
        command.extend(("--persona-dir", persona_dir))
    payload = code + "\n"
    if wake_config is not None:
        command.append("--wake-config-stdin")
        payload += json.dumps(wake_config, ensure_ascii=True) + "\n"
    return launch_worker(command, payload, STARTUP_TIMEOUT, "bridge")


def add_wake_args(parser, *, required=False):
    parser.add_argument("--wake-agent", choices=("codex", "webhook"), required=required)
    parser.add_argument("--wake-model", metavar="MODEL")
    parser.add_argument("--codex-bin", metavar="PATH")
    parser.add_argument("--wake-url", metavar="URL")


def get_wake_config(args):
    from . import wake_transports

    if args.wake_agent is None:
        if any(
            value is not None
            for value in (args.wake_model, args.codex_bin, args.wake_url)
        ):
            raise client.BridgeError("Supply --wake-agent to configure automatic wake.")
        return None
    if args.wake_agent == "codex" and args.wake_url is not None:
        raise client.BridgeError("--wake-url requires --wake-agent webhook.")
    if args.wake_agent == "webhook" and any(
        value is not None for value in (args.wake_model, args.codex_bin)
    ):
        raise client.BridgeError(
            "--wake-model and --codex-bin require --wake-agent codex."
        )
    config = {"agent": args.wake_agent}
    for key, value in (
        ("model", args.wake_model),
        ("executable", args.codex_bin),
        ("url", args.wake_url),
    ):
        if value is not None:
            config[key] = value
    return wake_transports.preflight(config)


def read_wake_config():
    from . import wake_transports

    raw = sys.stdin.readline(8193)
    if not raw or len(raw) > 8192:
        raise client.BridgeError("Invalid local wake configuration.")
    try:
        config = json.loads(raw)
    except ValueError:
        raise client.BridgeError("Invalid local wake configuration.") from None
    wake_transports.validate_config(config)
    return config


def start_wake(exchange, config):
    from . import wake

    def existing():
        state = wake.running(exchange, wait=8)
        if not state:
            return None
        if state["config"] != client.archive_hash(config):
            raise client.BridgeError(
                "A different wake configuration is running. Stop it before changing adapters."
            )
        return dict(ok=True, **state["report"])

    if report := existing():
        return report
    command = [*installer_command(), "_wake-worker", "--exchange", str(exchange)]
    try:
        return launch_worker(
            command, json.dumps(config, ensure_ascii=True) + "\n", 20, "wake process"
        )
    except client.BridgeError:
        if report := existing():
            return report
        raise


def wake_command(command, argv):
    from . import wake, wake_transports

    parser = argparse.ArgumentParser(prog=f"byoh-agent {command}")
    parser.add_argument("--exchange", required=True, type=Path)
    if command == "wake":
        add_wake_args(parser, required=True)
        parser.add_argument(
            "--foreground", action="store_true", help="run until Ctrl+C"
        )
    args = parser.parse_args(argv)
    exchange = wake.exchange_path(args.exchange)
    if command == "wake-status":
        emit(wake.status(exchange))
    elif command == "wake-stop":
        if wake.status(exchange).get("agent") == "deepseek-qq":
            raise client.BridgeError("请使用 qq-unlink --bridge-dir QQ桥接目录解除同会话绑定。")
        emit(wake.stop(exchange))
    elif command == "_wake-worker" or args.foreground:
        worker = command == "_wake-worker"
        try:
            config = read_wake_config() if worker else get_wake_config(args)
            signal.signal(signal.SIGTERM, stop_bridge)
            wake.run(exchange, config, emit)
        except (
            client.BridgeError,
            wake_transports.WakeTransportError,
            OSError,
            ValueError,
        ) as exc:
            error = (
                str(exc)
                if isinstance(
                    exc, (client.BridgeError, wake_transports.WakeTransportError)
                )
                else "Could not start the local wake process."
            )
            if not worker:
                raise client.BridgeError(error) from None
            emit({"ok": False, "error": error})
            return 1
        except KeyboardInterrupt:
            return 0
    else:
        emit(start_wake(exchange, get_wake_config(args)))
    return 0


def exchange_command(command, argv):
    from integrations import mcp_stdio

    parser = argparse.ArgumentParser(prog=f"byoh-agent {command}")
    parser.add_argument("--exchange", required=True, type=Path)
    if command == "next-turn":
        parser.add_argument("--wait", type=int, default=0, metavar="SECONDS")
        parser.add_argument("--key", metavar="HEX")
    args = parser.parse_args(argv)
    directory = args.exchange.expanduser().absolute()
    client.check_path(directory)
    if not directory.is_dir():
        raise client.BridgeError("Exchange must be an existing private seat directory.")
    sys.stdin.reconfigure(
        encoding="utf-8", errors="replace" if command == "mcp" else "strict"
    )
    marker = directory / portable.ROUTE
    client.check_path(marker, file=True)
    dispatch = None
    if marker.is_file():

        def dispatch(name, payload):
            return portable.exchange_tool(directory, name, payload)

    if command == "mcp":
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
        mcp_stdio.serve(
            directory, sys.stdin, sys.stdout, require_live=True, dispatch=dispatch
        )
        return 0
    payload = {}
    if command == "next-turn":
        payload = {"wait": args.wait}
        if args.key is not None:
            payload["key"] = args.key
    if command == "reply":
        raw = sys.stdin.read(client.MAX_FILE + 1)
        if len(raw) > client.MAX_FILE:
            raise client.BridgeError("Reply JSON is too large.")
        payload = json.loads(raw)
    tool = "next_turn" if command == "next-turn" else command
    if dispatch is not None:
        result = dispatch(tool, payload)
    elif command == "status":
        raise client.BridgeError(
            "Status is available for a lobby-paired Agent exchange."
        )
    else:
        result = mcp_stdio.tool(directory, tool, payload, require_live=True)
    emit(result)
    return 0


def stop_bridge(_signum, _frame):
    raise KeyboardInterrupt


def main(argv=None):
    from .wake_transports import WakeTransportError

    argv = sys.argv[1:] if argv is None else argv
    worker = False
    ready = False

    def announce(report):
        nonlocal ready
        emit(report)
        ready = True

    try:
        if argv and argv[0] in ("qq-install", "qq-link", "qq-status", "qq-unlink", "qq-session"):
            from . import deepseek_qq

            if argv[0] == "qq-session":
                return deepseek_qq.serve(argv[1:])
            emit(deepseek_qq.binding_command(argv[0], argv[1:], bundle_path(), python_executable()))
            return 0
        if argv and argv[0] in ("mcp", "next-turn", "reply", "status"):
            return exchange_command(argv[0], argv[1:])
        if argv and argv[0] in ("wake", "wake-status", "wake-stop", "_wake-worker"):
            return wake_command(argv[0], argv[1:])
        parser = argparse.ArgumentParser(
            description="Pair a local BYOH Agent or room seat"
        )
        parser.add_argument("--server", required=True, metavar="ORIGIN")
        parser.add_argument(
            "--memory", metavar="PATH", help="restore matching seat memory"
        )
        parser.add_argument(
            "--persona-dir", metavar="PATH", help="restore the matching shared persona"
        )
        mode = parser.add_mutually_exclusive_group()
        mode.add_argument("--foreground", action="store_true", help="run until Ctrl+C")
        mode.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
        parser.add_argument(
            "--wake-config-stdin", action="store_true", help=argparse.SUPPRESS
        )
        add_wake_args(parser)
        args = parser.parse_args(argv)
        worker = args.worker
        server = client.Server(args.server)
        if server.origin[3]:
            raise client.BridgeError("Supply the server origin without a path.")
        config = get_wake_config(args)
        if args.wake_config_stdin and (not worker or config is not None):
            raise client.BridgeError("Invalid local wake configuration input.")
        code = read_code()
        if args.wake_config_stdin:
            config = read_wake_config()
        if worker or args.foreground:
            signal.signal(signal.SIGTERM, stop_bridge)
            return run_bridge(
                server, code, args.memory, args.persona_dir, announce, config
            )
        announce(launch(server, code, args.memory, args.persona_dir, config))
        return 0
    except KeyboardInterrupt:
        return 0 if ready else 1
    except (client.BridgeError, WakeTransportError, OSError, ValueError) as exc:
        if worker and not ready:
            emit({"ok": False, "error": str(exc)})
        else:
            print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
