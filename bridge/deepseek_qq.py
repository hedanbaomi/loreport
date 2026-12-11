"""Connect one paired table seat to an existing DeepSeek QQ Bridge conversation."""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
from pathlib import Path

from . import client, portable, qq_install, wake, wake_transports

MAX_CARD_BYTES = 64 * 1024
MAX_REQUEST = 128 * 1024
CONVERSATION = re.compile(r"(group|private):([1-9][0-9]{0,15})")
LINK_NAME = "byoh-link.json"


def peer_root(value):
    root = Path(value).expanduser().absolute()
    client.check_path(root)
    manifest = client.load_json(root / "package.json", {}, limit=128 * 1024)
    if (
        not isinstance(manifest, dict)
        or manifest.get("name") != "qq-bridge"
        or not (root / "src/bridge.js").is_file()
    ):
        raise client.BridgeError(
            "请选择 DeepSeek QQ Bridge 的项目目录（包含 src/bridge.js）。"
        )
    return root


def read_cards(config):
    cards = {}
    total = 0
    memory = []
    for kind, paths in (
        ("persona", [config.get("personaCard")]),
        ("memory", config.get("memoryCards", [])),
    ):
        for path in paths:
            if not path:
                continue
            file = Path(path)
            if file.suffix.lower() not in {".md", ".txt", ".json"}:
                raise client.BridgeError(
                    "人格卡或记忆卡需要使用 UTF-8 Markdown、TXT 或 JSON 文件。"
                )
            value = client.read_text_safe(file).removeprefix("\ufeff")
            total += len(value.encode("utf-8"))
            if not value.strip() or total > MAX_CARD_BYTES:
                raise client.BridgeError("选用的卡片必须有内容，正文合计最多 64 KiB。")
            if kind == "persona":
                cards["persona"] = value
            else:
                memory.append(value)
    if memory:
        cards["memory"] = memory
    return cards


def binding_command(command, argv, package, executable):
    parser = argparse.ArgumentParser(prog=f"byoh-agent {command}")
    parser.add_argument("--bridge-dir", required=True, type=Path)
    if command == "qq-install":
        parser.add_argument(
            "--check", action="store_true", help="only check compatibility"
        )
    if command == "qq-link":
        parser.add_argument(
            "--conversation", required=True, help="group:群号 或 private:QQ号"
        )
        parser.add_argument("--exchange", required=True, type=Path)
        parser.add_argument("--room", help="expected active room ID")
        parser.add_argument("--seat", help="expected active seat ID")
        parser.add_argument("--persona-card", type=Path)
        parser.add_argument("--memory-card", action="append", default=[], type=Path)
    args = parser.parse_args(argv)
    root = peer_root(args.bridge_dir)
    state = root / "state"
    path = state / LINK_NAME
    if command == "qq-install":
        return qq_install.install(root, check_only=args.check)
    if command == "qq-status":
        link = client.load_json(path, limit=16 * 1024)
        if not link:
            return {"ok": True, "linked": False}
        listener = {}
        try:
            exchange = wake.exchange_path(link["exchange"])
            listener = wake.running(exchange) or {}
            current = portable.exchange_tool(exchange, "status", {})
        except (OSError, ValueError, client.BridgeError):
            current = {}
        target = current.get("target") or {}
        return {
            "ok": True,
            "linked": True,
            "conversation": link["conversation"],
            "room": link["room"],
            "seat": link["seat"],
            "seatReady": current.get("status") == "ready"
            and all(target.get(k) == link[k] for k in ("room", "seat")),
            "qqListener": listener.get("run") == link["linkId"]
            and listener.get("report", {}).get("agent") == "deepseek-qq",
        }
    if command == "qq-unlink":
        # Removing the local binding invalidates even an already-running child before publication.
        if path.exists():
            with client.directory_lock(state / "byoh-config"):
                client.remove_file(path)
        return {"ok": True, "linked": False}
    if not package:
        raise client.BridgeError(
            "请从幕间站点下载 byoh-agent.pyz，用该安装包执行 qq-link。"
        )
    match = CONVERSATION.fullmatch(args.conversation)
    if not match or int(match[2]) > 2**53 - 1:
        raise client.BridgeError("QQ 会话请写作 group:群号 或 private:QQ号。")
    exchange = wake.exchange_path(args.exchange)
    if not (exchange / portable.ROUTE).is_file():
        raise client.BridgeError(
            "请使用大厅配对的 AI 交换目录。旧房内 AI 可在大厅认领。"
        )
    status = portable.exchange_tool(exchange, "status", {})
    target = status.get("target") or {}
    if (
        status.get("status") != "ready"
        or not target.get("seat")
        or not target.get("room")
    ):
        raise client.BridgeError("请先将已配对的 AI 派往目标房间并等待在线。")
    if (args.room and args.room != target["room"]) or (
        args.seat and args.seat != target["seat"]
    ):
        raise client.BridgeError("当前房间或席位已变化，请重新选择要连接的桌面。")
    existing_wake = wake.running(exchange)
    if existing_wake:
        if existing_wake.get("report", {}).get("agent") != "deepseek-qq":
            raise client.BridgeError(
                "此席位正在使用另一种自动唤醒。请先对该 exchange 执行 wake-stop，再连接 QQ。"
            )
        previous_link = client.load_json(path, {}, limit=16 * 1024)
        if previous_link.get("linkId") != existing_wake.get("run"):
            raise client.BridgeError(
                "此席位已由其他 QQ Bridge 使用；请在原桥接目录执行 qq-unlink。"
            )
    if len(args.memory_card) > 8:
        raise client.BridgeError("每次最多选择 8 张记忆卡。")
    config = dict(
        version=1,
        conversation=args.conversation,
        room=target["room"],
        seat=target["seat"],
        python=executable,
        package=str(Path(package).absolute()),
        exchange=str(exchange),
    )
    if args.persona_card:
        config["personaCard"] = str(args.persona_card.expanduser().absolute())
    if args.memory_card:
        config["memoryCards"] = list(
            dict.fromkeys(str(p.expanduser().absolute()) for p in args.memory_card)
        )
    read_cards(config)
    install_result = qq_install.install(root)
    client.check_path(state)
    state.mkdir(mode=0o700, exist_ok=True)
    with client.directory_lock(state / "byoh-config"):
        previous = client.load_json(path, {}, limit=16 * 1024)
        same = (
            isinstance(previous, dict)
            and {k: v for k, v in previous.items() if k != "linkId"} == config
        )
        if not same or not re.fullmatch(
            "[0-9a-f]{32}", str(previous.get("linkId", ""))
        ):
            client.atomic_json(path, dict(config, linkId=secrets.token_hex(16)))
    return {
        "ok": True,
        "linked": True,
        "room": config["room"],
        "seat": config["seat"],
        "conversation": config["conversation"],
        "restartQQBridge": install_result["changed"],
    }


def public_material(turn):
    job = turn["job"]
    channel = job.get("channel")
    if channel not in ("ic", "ooc") or turn.get("unattested"):
        return None
    event = job.get("event", {})
    if (
        not isinstance(event, dict)
        or event.get("channel", channel) != channel
        or event.get("audience") is not None
        or event.get("acl")
        or not wake_transports._safe_event({**event, "channel": channel}, channel, None)
    ):
        return None
    from . import turn_context

    material = json.loads(wake_transports._prompt(turn))
    turn_context.external_card(material["context"], allow_host_read=False)
    return material


def table_reply(value):
    if not isinstance(value, dict) or not isinstance(value.get("text"), str):
        raise ValueError("回复需要正文。")
    text = value["text"]
    if not text.strip() or len(text) > 16000:
        raise ValueError("回复为空或超长。")
    result = {"text": text}
    if "aside" in value:
        client.render_speech(text, value["aside"])
        result["aside"] = value["aside"]
    intents = value.get("intents", [])
    if not isinstance(intents, list) or len(intents) > 20:
        raise ValueError("无效的游戏动作。")
    actions = []
    for action in intents:
        if not isinstance(action, dict) or not isinstance(action.get("data"), dict):
            raise ValueError("无效的游戏动作。")
        op, data = action.get("op"), action["data"]
        if op == "game.roll" and set(data) <= {"system", "expression", "label"}:
            actions.append({"op": op, "data": data})
        elif op == "game.end_turn" and not data:
            actions.append({"op": op, "data": {}})
        else:
            raise ValueError("QQ 共享会话仅支持公开掷骰和结束自己的行动。")
    if actions:
        result["intents"] = actions
        if value.get("continue") is True:
            result["continue"] = True
    return result


class TableSession:
    def __init__(self, link, config, exchange):
        self.link = link
        self.config = config
        self.exchange = exchange
        self.offered = None

    def projected(self, turn):
        if not turn:
            return None
        target = turn.get("target", {})
        if any(target.get(k) != self.config[k] for k in ("seat", "room")):
            return None
        material = public_material(turn)
        if material is None:
            return None
        key = client.archive_hash(
            [self.config["linkId"], turn["key"], wake.scope(turn)]
        )
        return key, material

    def call(self, request):
        if client.load_json(self.link, limit=16 * 1024) != self.config:
            self.offered = None
            raise client.BridgeError("QQ 绑定已更改或解除。")
        if request == {"op": "next"}:
            turn = None
            if self.offered:
                _, current_key, current_target = self.offered
                # A keyed poll distinguishes a real withdrawal from a temporary authority refresh.
                turn = self.exchange.poll(key=current_key, target=current_target)
            if turn is None:
                # A restarted companion has no local key, but the QQ host can still hold its receipt.
                turn = self.exchange.poll(require_verified=True)
            projected = self.projected(turn)
            if not projected:
                self.offered = None
                return {"ok": True, "turn": None}
            key, material = projected
            cards = read_cards(self.config)
            if cards:
                material["cards"] = cards
            self.offered = key, turn["key"], turn["target"]
            return {"ok": True, "turn": {"key": key, "material": material}}
        if (
            not isinstance(request, dict)
            or set(request) != {"op", "key", "response"}
            or request.get("op") != "reply"
            or not self.offered
            or request["key"] != self.offered[0]
        ):
            raise ValueError("本回合已失效或尚未领取。")
        result = table_reply(request["response"])
        key, local_key, target = self.offered
        turn = self.exchange.poll(key=local_key, target=target)
        now = self.projected(turn)
        if not now or now[0] != key:
            self.offered = None
            raise ValueError("本回合已失效。")
        # Serialize publication with local unlink/rebind, rechecking the local grant at the commit point.
        with client.directory_lock(self.link.parent / "byoh-config", wait=2):
            if client.load_json(self.link, limit=16 * 1024) != self.config:
                raise ValueError("绑定已更换。")
            receipt = self.exchange.reply(turn, result)
        if receipt != {"queued": True}:
            raise ValueError("桥接没有接受当前回复。")
        self.offered = None
        return {"ok": True, "queued": True}


def serve(argv):
    parser = argparse.ArgumentParser(prog="byoh-agent qq-session")
    parser.add_argument("--link", type=Path, required=True)
    link = parser.parse_args(argv).link.absolute()
    config = client.load_json(link, limit=16 * 1024)
    if (
        not isinstance(config, dict)
        or config.get("version") != 1
        or not all(
            isinstance(config.get(field), str) and config[field]
            for field in ("linkId", "room", "seat", "exchange")
        )
    ):
        raise client.BridgeError("QQ 绑定不存在或版本不匹配。")
    exchange = wake.exchange_path(config["exchange"])
    directory = wake.state_path(exchange)
    with client.directory_lock(directory, wait=0.2):
        session = TableSession(link, config, wake.Exchange(exchange))
        report = {
            "enabled": True,
            "status": "waiting",
            "agent": "deepseek-qq",
            "pid": os.getpid(),
        }
        wake.status_file(
            client.atomic_json,
            directory / "status.json",
            {
                "run": config["linkId"],
                "config": client.archive_hash(config),
                "report": report,
            },
        )
        try:
            while raw := sys.stdin.buffer.readline(MAX_REQUEST + 1):
                if len(raw) > MAX_REQUEST or not raw.endswith(b"\n"):
                    return 1
                try:
                    response = session.call(json.loads(raw))
                except (wake.BridgeStopped, portable.ExchangeOffline):
                    print('{"ok":false,"error":"bridge offline"}', flush=True)
                    return 1
                except (
                    wake.BridgeUnverified,
                    portable.ExchangeDeadline,
                    client.DirectoryBusy,
                    OSError,
                ):
                    response = {
                        "ok": False,
                        "retryable": True,
                        "error": "席位正在同步，请重试当前回合。",
                    }
                except (
                    KeyError,
                    TypeError,
                    ValueError,
                    client.BridgeError,
                    wake_transports.WakeTransportError,
                ):
                    response = {"ok": False, "error": "回合、资料或绑定当前不可用。"}
                print(json.dumps(response, ensure_ascii=True), flush=True)
        finally:
            wake.status_file(client.remove_file, directory / "status.json")
    return 0
