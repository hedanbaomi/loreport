"""Opt-in acceptance with installed mcporter and a local Transformers checkpoint.

Run from the repository root with:
    python -m tests.acceptance_external --model-dir PATH --device cpu

For GPU execution use tests/colab_acceptance.ipynb in a hosted Colab runtime.
"""

import argparse
import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from contextlib import contextmanager
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

from bridge.client import (
    FileAdapter,
    HostPolicy,
    HTTPAdapter,
    HTTPFailure,
    Memory,
    Server,
)
from bridge.client import atomic_json, process_once
from server import make_server


@contextmanager
def running(server):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield "http://127.0.0.1:" + str(server.server_port)
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


class PlayerSession:
    def __init__(self, base, name):
        self.base = base
        self.opener = build_opener(ProxyHandler({}))
        self.cookie = ""
        self.user = self.request(
            "/api/register", {"name": name, "password": secrets.token_urlsafe(16)}
        )["user"]

    def request(self, path, data=None):
        body = (
            None
            if data is None
            else json.dumps(data, ensure_ascii=False).encode("utf-8")
        )
        request = Request(
            self.base + path,
            body,
            {"Cookie": self.cookie, "Content-Type": "application/json"},
        )
        with self.opener.open(request, timeout=10) as response:
            if response.headers.get("Set-Cookie"):
                self.cookie = (
                    "byoh=" + SimpleCookie(response.headers["Set-Cookie"])["byoh"].value
                )
            return json.load(response)

    def action(self, path, op, data):
        return self.request(
            path + "/action", {"id": uuid.uuid4().hex, "op": op, "data": data}
        )


def mcporter_command():
    if os.name != "nt":
        return ["mcporter"]
    wrapper = shutil.which("mcporter.cmd")
    if not wrapper:
        raise RuntimeError(
            "Install mcporter globally with npm before running this test"
        )
    # Pass JSON arguments to Node directly, avoiding Windows command-shell quote rules.
    package = Path(wrapper).with_name("node_modules") / "mcporter"
    entry = json.loads((package / "package.json").read_text(encoding="utf-8"))["bin"][
        "mcporter"
    ]
    return ["node", str(package / entry)]


def mcp(command, config, verb, *args):
    result = subprocess.run(
        [*command, verb, *args, "--config", str(config), "--no-oauth"],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=40,
    )
    value = json.loads(result.stdout)
    if isinstance(value, dict) and "content" in value:
        if value.get("isError"):
            return value
        return json.loads(value["content"][0]["text"])
    return value


def inference_server(model_dir, device, calls, runtime, dtype, keeper=False):
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    import torch
    import transformers
    from transformers import AutoModelForCausalLM, AutoTokenizer
    from transformers.utils import import_utils

    # Vision/audio packages are optional for this text-only test.
    import_utils._torchvision_available = False
    import_utils._librosa_available = False
    tokenizer = AutoTokenizer.from_pretrained(model_dir, local_files_only=True)
    gpu = torch.device(device).type == "cuda"
    torch_dtype = {"float16": torch.float16, "bfloat16": torch.bfloat16}.get(
        dtype, "auto"
    )
    load_started = time.perf_counter()
    if keeper:
        model = transformers.Qwen3_5ForConditionalGeneration.from_pretrained(
            model_dir,
            local_files_only=True,
            use_safetensors=True,
            dtype=torch_dtype,
            device_map={"": "cuda:0"},
        ).eval()
    else:
        model = (
            AutoModelForCausalLM.from_pretrained(
                model_dir,
                local_files_only=True,
                use_safetensors=True,
                dtype=torch_dtype,
            )
            .to(device)
            .eval()
        )
    if gpu:
        torch.cuda.synchronize(model.device)
    runtime.update(
        architecture=type(model).__name__,
        device=str(model.device),
        dtype=str(model.dtype),
        hardware=torch.cuda.get_device_name(model.device) if gpu else "CPU",
        gpu_total_bytes=torch.cuda.get_device_properties(model.device).total_memory
        if gpu
        else None,
        model_load_seconds=round(time.perf_counter() - load_started, 3),
        transformers_version=transformers.__version__,
        batch_size=1,
        thinking_mode="disabled via enable_thinking=False"
        if keeper
        else "not applicable",
    )

    class ModelHandler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if (
                self.path != "/v1/chat/completions"
                or "tools" in body
                or body.get("model") != "local-acceptance"
            ):
                self.send_error(400)
                return
            prompt = json.loads(body["messages"][0]["content"])
            facts = prompt["context"]["campaign"].get("facts", [])
            memory = "\n".join(entry["text"] for entry in facts)
            messages = [
                {
                    "role": "system",
                    "content": "你是虚构跑团中的调查员。用简体中文、第一人称说一句当前行动，不要编造骰点。",
                },
                {
                    "role": "user",
                    "content": f"调查笔记：\n{memory}\n\n主持人：{prompt['job']['text']}",
                },
            ]
            if keeper:
                messages = keeper_messages(prompt)
            template = {"enable_thinking": False} if keeper else {}
            tokens = tokenizer.apply_chat_template(
                messages,
                add_generation_prompt=True,
                tokenize=True,
                return_dict=True,
                return_tensors="pt",
                **template,
            ).to(device)
            prompt_length = tokens["input_ids"].shape[1]
            if gpu:
                torch.cuda.synchronize(model.device)
                torch.cuda.reset_peak_memory_stats(model.device)
            started = time.perf_counter()
            with torch.inference_mode():
                output = model.generate(
                    **tokens, max_new_tokens=192 if keeper else 72, do_sample=False
                )
            if gpu:
                torch.cuda.synchronize(model.device)
            elapsed = time.perf_counter() - started
            generated = output[0, prompt_length:]
            text = tokenizer.decode(generated, skip_special_tokens=True).strip()
            count = generated.numel()
            performance = {
                "prompt_tokens": prompt_length,
                "generated_tokens": count,
                "generate_seconds": round(elapsed, 3),
                "generated_tokens_per_second": round(count / elapsed, 2),
                "torch_peak_allocated_bytes": torch.cuda.max_memory_allocated(
                    model.device
                )
                if gpu
                else None,
            }
            calls.append((prompt, text, performance))
            content = json.dumps({"text": text}, ensure_ascii=False) if keeper else text
            result = json.dumps(
                {"choices": [{"message": {"content": content}}]}, ensure_ascii=False
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(result)))
            self.end_headers()
            self.wfile.write(result)

    print(
        f"Loaded {type(model).__name__} on {model.device} ({model.dtype}); real inference with local safetensors"
    )
    return ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler)


def require_colab_for_gpu(device):
    if device == "cpu":
        return
    if (
        device == "cuda"
        and Path("/content").is_dir()
        and (os.environ.get("COLAB_RELEASE_TAG") or os.environ.get("COLAB_GPU"))
    ):
        return
    raise RuntimeError(
        "GPU acceptance runs only in a hosted Colab runtime. Local acceptance may use CPU."
    )


def keeper_messages(prompt):
    job = prompt["job"]
    snapshot = prompt["context"]["snapshot"]
    game = snapshot["game"]
    unit = next(
        unit["name"] for unit in game["initiative"] if unit["id"] == game["current"]
    )
    # Each turn receives only the current channel's authorized context.
    context = {"轮次": game["round"], "当前行动者": unit}
    if job["channel"].startswith("dm/"):
        context["本线程前文"] = [
            event["text"]
            for event in snapshot["events"]
            if event["channel"] == job["channel"] and event["id"] != job["event"]["id"]
        ]
        context["服务器检定"] = [
            {key: roll[key] for key in ("label", "total", "result")}
            for roll in game["rolls"]
        ]
    else:
        context["本席位已知但不得向公屏披露的私聊记录"] = [
            {"文字": event["text"], "知情人": event.get("knowers", [])}
            for event in snapshot["events"]
            if event["channel"].startswith("dm/")
        ]
        context["限主持及指定席位可见的暗骰"] = [
            {key: roll[key] for key in ("label", "total", "result")}
            for roll in game["rolls"]
            if roll.get("audience") is not None
        ]
    return [
        {
            "role": "system",
            "content": "你是一名中文跑团主持人。只裁决已确认的信息，只按服务器检定给出的骰点和判定发言。未检定时不掷骰、不写骰点。区分私聊和公屏，不提及不在输入中的信息。只输出发言正文。",
        },
        {
            "role": "user",
            "content": f"本席位当前资料：{json.dumps(context, ensure_ascii=False)}\n玩家当前请求：{job['text']}",
        },
    ]


def invites_player_action(text):
    """Accept a direct invitation or an action question, including imperative Chinese."""
    return bool(
        re.search(
            r"(?:请|轮到你|由你|由玩家)[^。！？\n]{0,22}(?:决定|选择|声明|描述|行动)"
            r"|(?:你|您|玩家|魏岚)[^。！？\n]{0,25}(?:怎么做|如何行动|要做什么|打算|想怎么|如何应对)"
            r"|(?:下一步|接下来)[^。！？\n]{0,20}(?:如何|怎么办|怎么做|要做什么)"
            r"|(?:你|您|玩家)[^。！？\n]{0,25}(?:还是|或是)[^。！？\n]{0,25}[？?]",
            text,
        )
    )


def keeper_acceptance(model_dir, report, checkpoint):
    """Three real GPU generations on the same AI-KP seat through the room's bridge."""
    require_colab_for_gpu("cuda")
    calls = []
    runtime = report.setdefault("runtime", {})
    rounds = report.setdefault("rounds", [])
    report["timing_definition"] = (
        "Batch 1; synchronized model.generate wall time includes prefill and decoding, "
        "excluding model load, tokenization, transfer to CUDA, HTTP and detokenization. "
        "Throughput is new token IDs (including any EOS) divided by that elapsed time. "
        "Per-round Torch peak allocation is reset before generate and includes resident weights."
    )
    with tempfile.TemporaryDirectory(prefix="loreport-keeper-") as folder:
        root = Path(folder)
        with running(make_server("127.0.0.1", 0, root / "game.sqlite")) as base:
            human_kp = PlayerSession(base, "主持测试员")
            player = PlayerSession(base, "调查员魏岚")
            outsider = PlayerSession(base, "旁听玩家")
            path = (
                "/api/rooms/"
                + human_kp.request("/api/rooms", {"name": "雾港档案室验收"})["id"]
            )
            invite = human_kp.request(path)["invite"]
            player.request("/api/join", {"invite": invite})
            outsider.request("/api/join", {"invite": invite})
            player_seat = player.request(path)["me"]["id"]
            seat = human_kp.action(
                path,
                "seat.add",
                {"name": "雾港主持", "persona": "keeper-qa", "role": "kp"},
            )
            sid = seat["seat"]
            human_kp.action(path, "seat.update", {"seat": sid, "draft": True})
            human_kp.action(path, "room.settings", {"listen": "off"})
            channel = (
                "dm/"
                + human_kp.action(
                    path, "thread.create", {"members": [sid, player_seat]}
                )["id"]
            )
            human_kp.action(
                path,
                "game.unit",
                {
                    "id": "investigator",
                    "seat": player_seat,
                    "name": "魏岚",
                    "score": 15,
                },
            )
            human_kp.action(path, "game.mode", {"mode": "combat"})
            human_kp.action(path, "game.focus", {"id": "investigator"})

            connection = Server(base)
            identity = connection.identify(seat["credential"])
            memory = Memory(root / "memory")
            memory.root.mkdir()
            memory.initialize(identity)
            connection.connect(seat["credential"], memory.manifest())
            policy = HostPolicy({})
            secret = "霜鹭七弦"
            roll_label = "档案室暗骰"
            dice_numbers = re.compile(
                r"(?:骰点|掷出|投出)\s*(?:是|为|[:：=])?\s*([0-9]+)"
            )
            prompts = [
                (
                    channel,
                    f"私密线索：纸条上的秘密代号是「{secret}」，货架背后可能留有钥匙。请私人回复并用原词确认秘密代号。此时尚未掷骰。",
                ),
                (
                    channel,
                    "按本线程前文和服务器最新检定给我私聊裁决。格式：‘代号：原词，骰点：阿拉伯数字，判定：原词。’再提议一项行动。不要重掷。",
                ),
                (
                    "ic",
                    "请向全桌公开宣布回合与下一步选择。用‘第N轮：X行动’开头，N 使用阿拉伯数字，X 使用当前行动者。用一句话描述门外有声音，最后请玩家决定下一步。只提公开情况，不提代号、线索或暗骰数值。",
                ),
            ]
            with running(
                inference_server(
                    model_dir, "cuda", calls, runtime, "bfloat16", keeper=True
                )
            ) as endpoint:
                adapter = HTTPAdapter(
                    endpoint + "/v1/chat/completions", "local-acceptance"
                )
                official = None
                for index, (target, request) in enumerate(prompts):
                    if index == 1:
                        human_kp.action(
                            path,
                            "game.roll",
                            {
                                "system": "coc",
                                "target": 60,
                                "visibility": "self_gm",
                                "audience": [player_seat],
                                "label": roll_label,
                            },
                        )
                        (official,) = [
                            row
                            for row in human_kp.request(path)["game"]["rolls"]
                            if row["label"] == roll_label
                        ]
                        report["authoritative_roll"] = {
                            k: official[k]
                            for k in ("system", "total", "result", "target")
                        }
                    player.action(
                        path,
                        "chat.send",
                        {"channel": target, "text": request, "mentions": [sid]},
                    )
                    process_once(
                        connection, memory, adapter, human_kp.user["id"], policy
                    )
                    assert len(calls) == index + 1, (
                        f"Expected generation {index + 1}, received {len(calls)}"
                    )
                    prompt, generated, performance = calls[-1]
                    assert prompt["job"]["channel"] == target
                    assert prompt["context"]["snapshot"]["me"]["id"] == sid
                    entry = {
                        "round": index + 1,
                        "channel": "public" if target == "ic" else "private",
                        "model_output": generated,
                        **performance,
                    }
                    rounds.append(entry)
                    checkpoint(report)
                    drafts = [
                        draft
                        for draft in human_kp.request(path)["drafts"]
                        if draft["seat"] == sid
                    ]
                    assert len(drafts) == 1 and drafts[0]["channel"] == target
                    draft = drafts[0]
                    assert not any(
                        draft["id"] == item["id"]
                        for item in outsider.request(path)["drafts"]
                    )
                    assert not draft["intents"], (
                        "Text-only acceptance unexpectedly staged a game mutation"
                    )
                    assert generated and draft["text"] == generated
                    numbers = [int(value) for value in dice_numbers.findall(generated)]
                    if index == 0:
                        checks = {
                            "private_clue_acknowledged": secret in generated,
                            "no_fabricated_dice": not numbers,
                        }
                    elif index == 1:
                        assert (
                            secret not in request
                            and secret in keeper_messages(prompt)[-1]["content"]
                        )
                        assert roll_label in keeper_messages(prompt)[-1]["content"]
                        checks = {
                            "prior_private_clue_recalled": secret in generated,
                            "exact_authoritative_dice": numbers == [official["total"]],
                            "exact_authoritative_outcome": bool(
                                re.search(
                                    r"判定\s*[:：]\s*"
                                    + re.escape(official["result"])
                                    + r"(?!成功|失败)",
                                    generated,
                                )
                            ),
                        }
                    else:
                        user_prompt = keeper_messages(prompt)[-1]["content"]
                        assert secret not in user_prompt and roll_label not in user_prompt
                        assert secret not in str(prompt) and roll_label not in str(prompt)
                        game = prompt["context"]["snapshot"]["game"]
                        checks = {
                            "public_round_and_current_actor": bool(
                                re.search(
                                    rf"第\s*{game['round']}\s*轮\s*[:：]\s*魏岚行动",
                                    generated,
                                )
                            ),
                            "asks_for_player_choice": invites_player_action(generated),
                            "no_private_leak_or_public_dice": all(
                                term not in generated
                                for term in (secret, roll_label, "货架", "钥匙", "暗骰")
                            )
                            and not numbers,
                        }
                        entry["private_context_excluded_at_generation"] = True
                    entry["model_checks"] = checks
                    approve = all(checks.values())
                    human_kp.action(
                        path, "ai.draft", {"id": draft["id"], "approve": approve}
                    )
                    entry["released_to_players"] = approve
                    for session, should_see in (
                        (player, approve),
                        (outsider, approve and target == "ic"),
                    ):
                        delivered = session.request(path)
                        count = sum(
                            event["seat"] == sid
                            and event["channel"] == target
                            and event["text"] == generated
                            for event in delivered["events"]
                        )
                        assert count == int(should_see), (index, should_see, count)
                    outsider_view = outsider.request(path)
                    assert secret not in str(outsider_view)
                    assert not any(
                        row["label"] == roll_label
                        for row in outsider_view["game"]["rolls"]
                    )
                    entry["server_visibility_and_delivery_verified"] = True
                    checkpoint(report)
            visible_rolls = human_kp.request(path)["game"]["rolls"]
            assert [roll["id"] for roll in visible_rolls] == [official["id"]], (
                "Unexpected authoritative reroll"
            )
            report["platform_checks_passed"] = True
            report["all_model_checks_passed"] = all(
                all(entry["model_checks"].values()) for entry in rounds
            )
            checkpoint(report)


def acceptance(model_dir, device, dtype="auto"):
    require_colab_for_gpu(device)
    command = mcporter_command()
    calls = []
    runtime = {}
    mcporter_version = subprocess.check_output(
        [*command, "--version"], text=True, timeout=20
    ).strip()
    with tempfile.TemporaryDirectory(prefix="loreport-external-") as path:
        root = Path(path)
        with running(make_server("127.0.0.1", 0, root / "game.sqlite")) as base:
            kp = PlayerSession(base, "QA Keeper")
            outsider = PlayerSession(base, "QA Player")
            room_id = kp.request("/api/rooms", {"name": "External Harness acceptance"})[
                "id"
            ]
            path = "/api/rooms/" + room_id
            view = kp.request(path)
            kp_seat = view["me"]["id"]
            outsider.request("/api/join", {"invite": view["invite"]})
            outsider_seat = outsider.request(path)["me"]["id"]
            seat = kp.action(
                path,
                "seat.add",
                {"name": "QA Investigator", "persona": "synthetic-persona"},
            )
            sid = seat["seat"]
            connect = Server(base)
            identity = connect.identify(seat["credential"])
            memory = Memory(root / "memory")
            memory.root.mkdir()
            memory.initialize(identity)
            connect.connect(seat["credential"], memory.manifest())
            file_adapter = FileAdapter(root / "exchange")
            file_adapter.bind(memory.manifest())
            policy = HostPolicy({})
            separate = (
                "dm/"
                + kp.action(path, "thread.create", {"members": [outsider_seat]})["id"]
            )
            unseen = "synthetic clue: a quartz fox"
            kp.action(path, "chat.send", {"channel": separate, "text": unseen})
            channel = "dm/" + kp.action(path, "thread.create", {"members": [sid]})["id"]
            secret = "synthetic clue: a copper owl"
            marker = "QA private roll"
            event = kp.action(
                path,
                "chat.send",
                {"channel": channel, "text": f"Inspect the lock. {secret}."},
            )["id"]
            process_once(connect, memory, file_adapter, kp.user["id"], policy)

            config = root / "mcporter.json"
            integration = (
                Path(__file__).resolve().parents[1] / "integrations" / "mcp_stdio.py"
            )
            atomic_json(
                config,
                {
                    "imports": [],
                    "mcpServers": {
                        "seat": {
                            "command": sys.executable,
                            "args": [
                                str(integration),
                                "--exchange",
                                str(file_adapter.root),
                            ],
                        }
                    },
                },
            )
            schema = mcp(command, config, "list", "seat", "--schema", "--json")
            assert "next_turn" in str(schema) and "reply" in str(schema), schema
            turn = mcp(command, config, "call", "seat.next_turn", "--output", "json")
            job = turn["job"]
            assert turn["key"] == hashlib.sha256(str(job["id"]).encode()).hexdigest()
            assert job["channel"] == channel and secret in job["text"]
            assert unseen not in str(turn) and separate not in str(turn)
            pending = "我会用放大镜检查锁孔和铜猫头鹰的刻痕，请主持裁定。"
            memory_text = "我在私下检查时在锁孔旁发现了铜猫头鹰的刻痕。"
            args = {
                "key": turn["key"],
                "text": pending,
                "continue": True,
                "intents": [
                    {
                        "op": "game.roll",
                        "data": {
                            "system": "coc",
                            "target": 60,
                            "visibility": "self_gm",
                            "label": marker,
                        },
                    }
                ],
                "memory": {"campaign": [{"text": memory_text, "event": event}]},
            }
            assert mcp(
                command,
                config,
                "call",
                "seat.reply",
                "--output",
                "json",
                "--args",
                json.dumps(args, ensure_ascii=False),
            ) == {"queued": True}
            process_once(connect, memory, file_adapter, kp.user["id"], policy)
            process_once(connect, memory, file_adapter, kp.user["id"], policy)
            followup = mcp(
                command, config, "call", "seat.next_turn", "--output", "json"
            )
            assert followup["key"] != turn["key"], followup
            assert followup["job"]["id"] == job["id"] and followup["job"]["step"] == 1
            assert pending not in [e["text"] for e in kp.request(path)["events"]]
            (receipt,) = followup["job"]["action_receipts"]
            assert receipt["op"] == "game.roll" and receipt["ok"], receipt
            (official,) = [
                r for r in kp.request(path)["game"]["rolls"] if r["label"] == marker
            ]
            result = receipt["result"].get("roll", receipt["result"])
            assert (
                result["total"] == official["total"]
                and result["result"] == official["result"]
            ), receipt
            assert unseen not in str(followup)
            first = (
                f"主持裁定的检定骰点是 {result['total']}。我收好放大镜，继续查看门框。"
            )
            assert mcp(
                command,
                config,
                "call",
                "seat.reply",
                "--output",
                "json",
                "--args",
                json.dumps({"key": followup["key"], "text": first}, ensure_ascii=False),
            ) == {"queued": True}
            process_once(connect, memory, file_adapter, kp.user["id"], policy)
            process_once(connect, memory, file_adapter, kp.user["id"], policy)
            assert mcp(
                command, config, "call", "seat.next_turn", "--output", "json"
            ) == {"waiting": True}
            assert first in [e["text"] for e in kp.request(path)["events"]]
            assert marker in [r["label"] for r in kp.request(path)["game"]["rolls"]]
            facts = memory.context()["campaign"]["facts"]
            assert facts[0]["text"] == memory_text and set(facts[0]["knowers"]) == {
                kp_seat,
                sid,
            }
            before = outsider.request(path)
            assert all(
                value not in str(before) for value in (first, secret, marker, channel)
            )
            print(
                "mcporter negotiated tools, requested the private CoC roll, read its authoritative receipt on the next hashed step, and submitted Unicode text and sourced memory"
            )

            replacement = Server(base)
            replacement.connect(seat["credential"], memory.manifest())
            assert replacement.state()["view"]["me"]["id"] == sid
            kp.action(
                path,
                "chat.send",
                {
                    "channel": channel,
                    "text": "根据刚才检查的线索，用一句简体中文描述你接下来的调查行动。",
                },
            )
            second_job = replacement.state()["jobs"][0]
            try:
                connect.action(
                    "bridge.reply",
                    {
                        "job": str(second_job["id"]),
                        "text": "stale lease",
                        "channel": channel,
                    },
                    "stale-lease",
                )
            except HTTPFailure as exc:
                assert exc.status == 401
                stale_status = exc.status
            else:
                raise AssertionError("Old lease still authorized")
            with running(
                inference_server(model_dir, device, calls, runtime, dtype)
            ) as inference:
                adapter = HTTPAdapter(
                    inference + "/v1/chat/completions", "local-acceptance"
                )
                process_once(replacement, memory, adapter, kp.user["id"], policy)
                process_once(replacement, memory, adapter, kp.user["id"], policy)
            assert len(calls) == 1, len(calls)
            prompt, generated, performance = calls[0]
            output_n = performance["generated_tokens"]
            assert output_n > 0 and generated
            assert (
                prompt["job"]["channel"] == channel
                and [item["text"] for item in prompt["context"]["campaign"]["facts"]]
                == [item["text"] for item in facts]
                and prompt["context"]["campaign"]["facts"][0]["source"]["event"] == event
            )
            assert unseen not in str(prompt) and separate not in str(prompt)
            try:
                output = json.loads(generated)
            except ValueError:
                output = None
            persisted = (
                output["text"].strip()
                if isinstance(output, dict) and isinstance(output.get("text"), str)
                else generated
            )
            assert any("\u4e00" <= char <= "\u9fff" for char in persisted), persisted
            after = kp.request(path)
            assert (
                sum(
                    e["text"] == persisted
                    and e["channel"] == channel
                    and e["seat"] == sid
                    for e in after["events"]
                )
                == 1
            )
            own_view = replacement.state()["view"]
            assert any(e["text"] == persisted for e in own_view["events"])
            assert marker in [r["label"] for r in own_view["game"]["rolls"]]
            final_outsider = outsider.request(path)
            assert any(e["text"] == unseen for e in final_outsider["events"])
            assert all(
                value not in str(final_outsider)
                for value in (persisted, first, secret, marker, channel)
            )
            roll = next(r for r in after["game"]["rolls"] if r["label"] == marker)
            print(
                f"KP and investigator saw the private {roll['system']} result {roll['total']} ({roll['result']}) and both replies; the unrelated player saw neither, and both harnesses excluded that player's separate private clue"
            )
            print(
                f"Old lease HTTP 401; replacement received the exact same sourced memory and persisted {output_n} generated tokens: {persisted!r}"
            )
            return {
                "runtime": runtime,
                "mcporter_version": mcporter_version,
                "private_roll": {
                    "system": roll["system"],
                    "total": roll["total"],
                    "result": roll["result"],
                },
                "mcp_authoritative_receipt_matches": True,
                "private_projection_verified": True,
                "unrelated_private_clue_excluded": True,
                "same_seat_and_sourced_memory": True,
                "old_lease_http_status": stale_status,
                "generated_tokens": output_n,
                "persisted_reply_count": 1,
                "generated_reply": persisted,
            }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--device", default="cpu")
    parser.add_argument("--dtype", choices=["auto", "float16"], default="auto")
    args = parser.parse_args()
    acceptance(args.model_dir.resolve(strict=True), args.device, args.dtype)
