"""Run the source-only Colab campaign payload against real BYOH room and bridge APIs."""

import argparse
import html
import json
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request

from bridge.client import (
    HTTPAdapter,
    HTTPFailure,
    HostPolicy,
    Memory,
    Server,
    process_once,
    render_speech,
)
from server import make_server, prose_only
from tests.acceptance_external import PlayerSession, require_colab_for_gpu, running


MODEL = "Qwen/Qwen3.8-27B"
REVISION = "37561816e66b5b9153b1b64c10968c18c1e6f4a0"
TITLE = "雾港 · 潮汐档案"
SECRET = "铜鹭七弦"
CHECK = "档案追索暗检"
DAMAGE = "铜柜守卫伤害"
ARCHIVE_NOTE = "结团验收场外回顾"


def action(op, **data):
    return {"op": op, "data": data}


def write_json(path, value):
    stage = path.with_suffix(".tmp")
    stage.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    stage.replace(path)


def response_object(text):
    text = text.strip()
    fenced = re.fullmatch(
        r"```(?:json)?\s*(.*?)\s*```", text, flags=re.DOTALL | re.IGNORECASE
    )
    value = json.loads(fenced[1] if fenced else text)
    if (
        not isinstance(value, dict)
        or not isinstance(value.get("text"), str)
        or not value["text"].strip()
    ):
        raise ValueError("模型没有提供有效的发言对象")
    return value


@dataclass
class Phase:
    name: str
    role: str
    channel: str
    instruction: str
    choices: dict = field(default_factory=dict)
    followup: str = ""
    opener: bool = False
    roll_value: bool = False
    aside: bool = False
    ruling: bool = False


def roll_projection(game, public):
    return [
        {key: roll[key] for key in ("label", "expression", "total", "result")}
        for roll in game["rolls"]
        if not public or roll.get("audience") is None
    ]


def phase_prompt(phase, request):
    job = request["job"]
    snap = request["context"]["snapshot"]
    game = snap["game"]
    unit = next(
        (u["name"] for u in game["initiative"] if u["id"] == game["current"]), None
    )
    public = phase.channel == "ic"
    events = [
        {"发言者": e["identity"], "正文": e["text"]}
        for e in snap["events"]
        if e["channel"] == "ic" or not public and e["channel"] == phase.channel
    ][-12:]
    state = {
        "模式": game["mode"],
        "轮次": game["round"],
        "行动者": unit,
        "骰点": roll_projection(game, public),
        "局部前文": events,
    }
    if job.get("action_receipts"):
        state["上一步服务器回执"] = [
            {
                "动作": r["op"],
                "成功": r["ok"],
                "结果": {
                    key: r["result"][key]
                    for key in ("total", "result", "expression")
                    if key in r.get("result", {})
                },
            }
            for r in job["action_receipts"]
        ]
    role = "跑团主持人潮汐" if phase.role == "kp" else "调查员陆巡（玩家席）"
    step = job.get("step", 0)
    instruction = phase.followup if step else phase.instruction
    fields = "输出一个 JSON 对象，text 是中文角色发言，两到三句。"
    options = {} if step else phase.choices
    if options:
        fields += f" choice 只选一个：{'或'.join(options)}。"
    if phase.opener:
        fields += " 另写 private_text，给主持人的非公开首条询问，不能只是复述公屏发言。"
    if phase.aside:
        fields += " 另写 aside，为本次营救自由补一句场外感想。不加场外前缀或括号，不在 text 重复这句感想。"
    if phase.roll_value and step:
        fields += " roll_total 填服务器回执中的整数骰点，roll_result 填回执原判定。text 可以自然表述，无须固定措辞。"
    if phase.ruling:
        fields += " branch 填实际裁决分支：逃生路线 或 守卫迫近。text 用自然语言表现这项裁决。"
    return [
        {
            "role": "system",
            "content": f"你是本桌的{role}。尊重人物视角、公私频道与当前行动者，不编造骰点、检定结果、已执行动作或伤害。只输出 JSON，不输出解释。{fields}",
        },
        {
            "role": "user",
            "content": f"当前渠道：{'公屏' if public else '一对一私聊'}\n状态：{json.dumps(state, ensure_ascii=False)}\n当前任务：{instruction}",
        },
    ]


class CampaignModel:
    def __init__(self, model_dir, report, checkpoint):
        import torch
        import transformers

        self.torch = torch
        self.report = report
        self.checkpoint = checkpoint
        self.phase = None
        self.expected_seat = None
        if not torch.cuda.is_available() or not torch.cuda.is_bf16_supported():
            raise RuntimeError("需要托管 Colab 的 BF16 GPU")
        gpu = torch.cuda.get_device_properties(0)
        if gpu.total_memory < 70 * 1024**3:
            raise RuntimeError("需要至少 70 GiB GPU 显存")
        started = time.perf_counter()
        self.tokenizer = transformers.AutoTokenizer.from_pretrained(
            model_dir, local_files_only=True
        )
        self.model = transformers.Qwen3_5ForConditionalGeneration.from_pretrained(
            model_dir,
            local_files_only=True,
            use_safetensors=True,
            dtype=torch.bfloat16,
            device_map={"": "cuda:0"},
        ).eval()
        torch.cuda.synchronize()
        report["runtime"] = {
            "model": MODEL,
            "revision": REVISION,
            "gpu": gpu.name,
            "gpu_total_bytes": gpu.total_memory,
            "dtype": str(self.model.dtype),
            "transformers": transformers.__version__,
            "torch": torch.__version__,
            "batch_size": 1,
            "enable_thinking": False,
            "load_seconds_including_tokenizer": round(time.perf_counter() - started, 3),
            "timing": "Synchronized model.generate only, including prefill and decode, excluding load, transfers, tokenizer and HTTP. Tokens include sampled EOS. Peak allocated bytes include resident model weights.",
        }
        checkpoint()

    def reply(self, request):
        phase = self.phase
        job = request["job"]
        assert job["seat"] == self.expected_seat and job["channel"] == phase.channel
        step = job.get("step", 0)
        assert step == 0 or step == 1 and phase.followup
        messages = phase_prompt(phase, request)
        if phase.channel == "ic":
            assert all(marker not in str(messages) for marker in (SECRET, CHECK))
        elif phase.roll_value:
            assert SECRET in messages[-1]["content"], "调查席未收到先前私聊线索"
        torch = self.torch
        tokens = self.tokenizer.apply_chat_template(
            messages,
            enable_thinking=False,
            add_generation_prompt=True,
            tokenize=True,
            return_dict=True,
            return_tensors="pt",
        ).to(self.model.device)
        start_idx = tokens["input_ids"].shape[1]
        torch.cuda.synchronize()
        torch.cuda.reset_peak_memory_stats()
        started = time.perf_counter()
        with torch.inference_mode():
            output = self.model.generate(**tokens, max_new_tokens=256, do_sample=False)
        torch.cuda.synchronize()
        seconds = time.perf_counter() - started
        new = output[0, start_idx:]
        raw = self.tokenizer.decode(new, skip_special_tokens=True).strip()
        entry = {
            "phase": phase.name,
            "role": phase.role,
            "channel": "public" if phase.channel == "ic" else "private",
            "step": step,
            "raw_output": raw,
            "new_tokens": int(new.numel()),
            "prompt_tokens": start_idx,
            "seconds": round(seconds, 3),
            "tokens_per_second": round(new.numel() / seconds, 2),
            "peak_allocated_bytes": torch.cuda.max_memory_allocated(),
        }
        self.report["trace"].append(entry)
        self.checkpoint()
        result = response_object(raw)
        speech = result["text"].strip()
        aside = None
        if phase.aside:
            value = result.get("aside")
            assert isinstance(value, str) and value.strip(), "模型未给出独立场外感想"
            aside = value.strip()
            entry.update(narrative=speech, aside=aside)
        text = render_speech(speech, aside) if aside is not None else speech
        assert any("\u4e00" <= char <= "\u9fff" for char in text)
        if phase.channel == "ic":
            assert SECRET not in text and CHECK not in text, "模型的公屏草案含私密标记"
        options = {} if step else phase.choices
        intents = []
        if options:
            choice = result.get("choice")
            if not isinstance(choice, str) or choice not in options:
                raise ValueError(f"模型未选择合法选项，期望 {list(options)}")
            intents = [dict(item, data=dict(item["data"])) for item in options[choice]]
            entry["choice"] = choice
        if phase.opener:
            opener = result.get("private_text")
            assert isinstance(opener, str) and opener.strip() and opener.strip() != text
            intents[0]["data"]["text"] = opener.strip()
            entry["private_opener"] = opener.strip()
        if phase.roll_value and step:
            (receipt,) = job["action_receipts"]
            assert receipt["ok"] and receipt["op"] == "game.roll"
            points = receipt["result"]["total"]
            conclusion = receipt["result"]["result"]
            assert (
                type(result.get("roll_total")) is int and result["roll_total"] == points
            ), "模型读取的骰点与服务器不符"
            assert result.get("roll_result") == conclusion, "模型读取的判定与服务器不符"
            entry["authoritative_roll"] = {"total": points, "result": conclusion}
            entry["prior_private_clue_in_context"] = True
        if phase.ruling:
            entry["ruling_branch"] = result.get("branch")
        entry.update(text=text, submitted_ops=[item["op"] for item in intents])
        self.checkpoint()
        response = {
            "text": speech,
            "intents": intents,
            "continue": bool(phase.followup and not step),
        }
        if aside is not None:
            response["aside"] = aside
        return response

    def endpoint(self):
        model = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                try:
                    assert self.path == "/v1/chat/completions"
                    body = json.loads(
                        self.rfile.read(int(self.headers["Content-Length"]))
                    )
                    assert "tools" not in body and body["model"] == MODEL
                    result = model.reply(json.loads(body["messages"][0]["content"]))
                except Exception as error:
                    model.report["generation_error"] = (
                        f"{type(error).__name__}: {str(error)[:240]}"
                    )
                    model.checkpoint()
                    self.send_error(
                        422, "Model output or campaign step failed validation"
                    )
                    return
                response = json.dumps(
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(result, ensure_ascii=False)
                                }
                            }
                        ]
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(response)))
                self.end_headers()
                self.wfile.write(response)

        return ThreadingHTTPServer(("127.0.0.1", 0), Handler)


class Campaign:
    def __init__(self, root, base, model, endpoint, report, checkpoint):
        self.model, self.report, self.checkpoint = model, report, checkpoint
        self.host = PlayerSession(base, "验收桌管理员")
        self.observer = PlayerSession(base, "旁观者")
        self.path = (
            "/api/rooms/" + self.host.request("/api/rooms", {"name": TITLE})["id"]
        )
        self.observer.request("/api/join", {"invite": self.view()["invite"]})
        self.host_action(
            "seat.update",
            seat=self.observer.request(self.path)["me"]["id"],
            role="observer",
        )
        self.host_action(
            "room.settings",
            listen="read",
            privateLimit=5,
            publicLimit=4,
            cardApproval=True,
        )
        self.seats = {}
        for role, name in (("kp", "潮汐主持"), ("pl", "陆巡")):
            seat = self.host_action(
                "seat.add", name=name, role=role, persona="fog-harbor-" + role
            )
            server = Server(base)
            identity = server.identify(seat["credential"])
            memory = Memory(root / role)
            memory.root.mkdir()
            memory.initialize(identity)
            server.connect(seat["credential"], memory.manifest())
            self.seats[role] = (seat["seat"], server, memory)
        kp, pl = [self.seats[role][0] for role in ("kp", "pl")]
        assert (
            kp != pl
            and self.seats["kp"][2].manifest()["persona"]
            != self.seats["pl"][2].manifest()["persona"]
        )
        self.report["seats"] = {
            role: {"seat_id": data[0], "persona": data[2].manifest()["persona"]}
            for role, data in self.seats.items()
        }
        self.adapter = HTTPAdapter(endpoint + "/v1/chat/completions", MODEL)
        self.policy = HostPolicy({})
        self.host_action("game.card_create", id=pl, seat=pl, name="陆巡")
        self.host_action(
            "game.card_create", id="guardian", seat=None, name="铜柜守卫", npc=True
        )
        for card, hp in ((pl, 12), ("guardian", 8)):
            for key in ("HP_MAX", "HP"):
                self.host_action(
                    "game.change",
                    card=card,
                    change={"kind": "core", "key": key, "value": hp},
                )
        self.host_action(
            "game.unit", id="investigator", seat=pl, card=pl, name="陆巡", score=0
        )
        self.host_action(
            "game.unit", id="guardian-turn", card="guardian", name="铜柜守卫", score=0
        )
        checkpoint()

    def view(self):
        return self.host.request(self.path)

    def host_action(self, op, **data):
        return self.host.action(self.path, op, data)

    def run_phase(self, phase, wake=False):
        sid, server, memory = self.seats[phase.role]
        if wake:
            assert phase.channel == "ic"
            self.host_action("ai.wake", seat=sid)
        jobs = server.state()["jobs"]
        (job,) = jobs
        assert job["channel"] == phase.channel, (phase.name, job["channel"])
        self.report["current_phase"] = phase.name
        self.checkpoint()
        self.model.phase, self.model.expected_seat = phase, sid
        before = len(self.report["trace"])
        for _ in range(2 if phase.followup else 1):
            process_once(
                server, memory, self.adapter, self.host.user["id"], self.policy
            )
            if self.report.get("generation_error"):
                raise RuntimeError(self.report["generation_error"])
        output = self.report["trace"][-1]
        assert len(self.report["trace"]) == before + (2 if phase.followup else 1), (
            phase.name
        )
        assert memory.completed("job:" + job["id"]), phase.name
        # The receipt is durable. Retry the exact already-accepted HTTP action and
        # verify it has neither duplicate narrative nor additional game effects.
        server.action(
            "bridge.reply",
            {"job": job["id"], "text": output["text"], "channel": phase.channel},
            "job:" + job["id"],
        )
        visible = server.state()["view"]
        own = [
            event
            for event in visible["events"]
            if event["seat"] == sid
            and event["channel"] == phase.channel
            and event["text"] == output["text"]
        ]
        assert len(own) == 1, (phase.name, len(own))
        output["published"] = True
        output["event_id"] = own[0]["id"]
        output["idempotent_replay"] = True
        self.checkpoint()
        return output

    def game(self):
        return self.view()["game"]

    def projected_roll(self, label):
        (roll,) = [roll for roll in self.game()["rolls"] if roll["label"] == label]
        return roll

    def hp(self, card):
        return next(
            row["core"]["HP"] for row in self.game()["cards"] if row["id"] == card
        )

    def export(self, mode, session=None):
        session = session or self.host
        req = Request(
            session.base + self.path + "/export?mode=" + mode,
            headers={"Cookie": session.cookie},
        )
        with session.opener.open(req, timeout=10) as response:
            assert response.headers.get_content_type() == "text/html"
            return response.read().decode("utf-8")


def play(table, out, report):
    kp, pl = [table.seats[role][0] for role in ("kp", "pl")]
    ic = "ic"
    table.run_phase(
        Phase(
            "开场",
            "kp",
            ic,
            "开场：雾港档案室的封条裂开，值夜员失踪，失踪前试图留下潮汐记录。描述潮声和空室，把调查交给陆巡；别揭露秘密。",
        ),
        wake=True,
    )
    opening = table.run_phase(
        Phase(
            "调查并发起私聊",
            "pl",
            ic,
            "选择检查旧档案柜（档案柜）或窗边潮痕（潮痕）。正文描述你的选择和观察方式，别编造发现；另给主持人发起秘密询问，私聊正文应提及选择。",
            {
                "档案柜": [action("thread.create", members=[kp], name="档案柜密谈")],
                "潮痕": [action("thread.create", members=[kp], name="潮痕密谈")],
            },
            opener=True,
        ),
        wake=True,
    )
    private_view = table.seats["pl"][1].state()["view"]
    (thread,) = private_view["threads"]
    assert set(thread["members"]) == {kp, pl}
    dm = "dm/" + thread["id"]
    private_events = private_view["events"]
    (opener_event,) = [
        e
        for e in private_events
        if e["seat"] == pl
        and e["channel"] == dm
        and e["text"] == opening["private_opener"]
    ]
    opening["private_opener_event_id"] = opener_event["id"]
    secret = table.run_phase(
        Phase(
            "秘密线索",
            "kp",
            dm,
            f"回应玩家选择的{opening['choice']}。给他一条切合这个调查位置的秘密线索：确切代号为「{SECRET}」，代号刻在柜门侧缘，只能在私聊发言中交代。",
        )
    )
    assert SECRET in secret["text"]
    check = table.run_phase(
        Phase(
            "权威调查检定",
            "pl",
            dm,
            "按刚获知的线索，选择搜索实体证据（检索，目标60）或辨认门后声响（聆听，目标45），叙述你要如何做，结果由服务器给出。",
            {
                choice: [
                    action(
                        "game.roll",
                        system="coc",
                        target=target,
                        visibility="self_gm",
                        label=CHECK,
                    )
                ]
                for choice, target in (("检索", 60), ("聆听", 45))
            },
            followup="读取服务器回执的骰点和判定，用你自己的话描述角色听完结果的反应。不要宣布额外检定。",
            roll_value=True,
        )
    )
    check_roll = table.projected_roll(CHECK)
    assert check["authoritative_roll"] == {
        k: check_roll[k] for k in ("total", "result")
    }
    public_observer = table.observer.request(table.path)
    assert public_observer["me"]["role"] == "observer"
    assert all(marker not in str(public_observer) for marker in (SECRET, CHECK, dm))
    ruling = table.run_phase(
        Phase(
            "暗检裁决",
            "kp",
            dm,
            "根据刚结束的暗检和私聊线索裁决。成功则陆巡看见柜后逃生路线，失败则听见守卫先迫近。说出实际判定，不改骰点；决定下一段处理是困住守卫（压制）还是迫使其撤退（驱离）。",
            {"压制": [], "驱离": []},
            ruling=True,
        )
    )
    branch = "逃生路线" if "成功" in check_roll["result"] else "守卫迫近"
    assert ruling["ruling_branch"] == branch
    table.run_phase(
        Phase(
            "确认战术",
            "pl",
            dm,
            f"回应主持的{ruling['choice']}方案。说明你准备站在哪、保护什么，以此完成私聊，不许行动结果先于战斗。",
        )
    )
    assert not table.seats["kp"][1].state()["jobs"], "私聊自动回合未在上限停止"
    transition = table.run_phase(
        Phase(
            "战斗先攻",
            "kp",
            ic,
            f"宣布铜柜守卫逼近，准备{ruling['choice']}。选择观察后按基础先攻（审慎）或抢先亮灯提高双方警觉（抢先）。先攻点由服务器产生。",
            {
                choice: [
                    action(
                        "game.initiative_auto",
                        ids=["investigator", "guardian-turn"],
                        expression=dice,
                    ),
                    action("game.mode", mode="combat"),
                ]
                for choice, dice in (("审慎", "1d20"), ("抢先", "1d20+2"))
            },
        ),
        wake=True,
    )
    game = table.game()
    assert game["mode"] == "combat" and len(game["initiative"]) == 2
    assert [u["score"] for u in game["initiative"]] == sorted(
        [u["score"] for u in game["initiative"]], reverse=True
    )
    for unit in game["initiative"]:
        assert table.projected_roll(unit["name"] + " 先攻")["total"] == unit["score"]
    report["initiative"] = [
        {"name": u["name"], "score": u["score"]} for u in game["initiative"]
    ]
    table.run_phase(
        Phase(
            "主持启动行动轮",
            "kp",
            ic,
            "根据服务器先攻陣列宣布最高先攻的单位先行动，不能发明骰点。choice 选择推进。",
            {"推进": [action("game.next")]},
        ),
        wake=True,
    )
    if table.game()["current"] == "guardian-turn":
        table.run_phase(
            Phase(
                "守卫行动",
                "kp",
                ic,
                "铜柜守卫抢到第一步，描述它撞门但没击中陆巡，随后叫陆巡行动。choice 选择轮转。",
                {"轮转": [action("game.next")]},
            ),
            wake=True,
        )
    assert table.game()["current"] == "investigator"
    strike = table.run_phase(
        Phase(
            "玩家战斗行动",
            "pl",
            ic,
            "现在轮到你。择一：用钩杆击打（击打，1d6）或夹住铜柜守卫机关使其失去平衡（卸力，1d4）。述行动，不提前声称伤害或击倒。choice 必须对应正文。",
            {
                choice: [
                    action("game.roll", expression=dice, label=DAMAGE),
                    action("game.end_turn"),
                ]
                for choice, dice in (("击打", "1d6"), ("卸力", "1d4"))
            },
        )
    )
    assert table.game()["ended"] is True
    roll = table.projected_roll(DAMAGE)
    hp_before = table.hp("guardian")
    after = hp_before - roll["total"]
    table.run_phase(
        Phase(
            "主持结算伤害",
            "kp",
            ic,
            f"确认陆巡的{strike['choice']}行动，使用服务器公开伤害骰 {roll['total']}。主持结算后，守卫剩余{after}点生命，受损并撤退，战斗结束。给玩家留出救援值夜员的机会。choice 选择结算。",
            {
                "结算": [
                    action(
                        "game.settle",
                        card="guardian",
                        roll=roll["id"],
                        direction="damage",
                    ),
                    action("game.mode", mode="free"),
                ]
            },
        ),
        wake=True,
    )
    assert (
        table.hp("guardian") == after
        and table.hp(pl) == 12
        and table.game()["mode"] == "free"
    )
    report["damage"] = {
        "choice": strike["choice"],
        "roll": roll["total"],
        "guardian_hp_before": hp_before,
        "guardian_hp_after": after,
        "player_hp_after": table.hp(pl),
    }
    rescue = table.run_phase(
        Phase(
            "玩家营救结局",
            "pl",
            ic,
            "守卫已撤，值夜员被你找到并能安全离开。以第一人称叙述营救和一个最重要的选择。为这次营救自由写一句场外感想，放在单独 aside 字段。不公开私聊。",
            aside=True,
        ),
        wake=True,
    )
    close = table.run_phase(
        Phase(
            "主持结团",
            "kp",
            ic,
            "给完整结尾：值夜员安全，潮汐记录交回港务处，最后一次潮声收住。明确说本次调查完成。choice 选择封存。",
            {"封存": [action("room.archive", archived=True)]},
        ),
        wake=True,
    )
    assert table.view()["archived"] is True
    report["archived"] = {"by": "kp", "event_id": close["event_id"]}
    table.host_action("chat.send", channel="ooc", text=ARCHIVE_NOTE)
    try:
        table.host_action("chat.send", channel=ic, text="封存后不得发布")
    except HTTPError as error:
        assert error.code in (400, 403)
    else:
        raise AssertionError("封存后仍能发布新场内发言")
    outsider = table.observer.request(table.path)
    assert all(part not in str(outsider) for part in (SECRET, CHECK, dm))
    assert table.projected_roll(CHECK)["total"] == check_roll["total"]
    private_rows = [
        e["text"]
        for e in table.seats["pl"][1].state()["view"]["events"]
        if e["channel"] == dm
    ]
    assert len(private_rows) == 5, len(private_rows)
    full, story = table.export("full"), table.export("story")
    assert "完整实录版" in full and "纯剧情沉浸版" in story
    assert ARCHIVE_NOTE in full and ARCHIVE_NOTE not in story
    actual_aside = html.escape(rescue["aside"])
    assert (
        html.escape(rescue["text"]) in full
        and actual_aside in full
        and actual_aside not in story
    )
    assert html.escape(prose_only(rescue["narrative"])) in story
    assert "SYSTEM" in full and "SYSTEM" not in story and "IC" in story
    assert all(
        html.escape(part) not in (full + story)
        for part in [SECRET, CHECK, *private_rows]
    )
    assert (
        html.escape(close["text"]) in full
        and html.escape(prose_only(close["text"])) in story
    )
    assert (
        table.export("full", table.observer) == full
        and table.export("story", table.observer) == story
    )
    (out / "full.html").write_text(full, encoding="utf-8")
    (out / "story.html").write_text(story, encoding="utf-8")
    published = {
        role: sum(
            1 for row in report["trace"] if row["role"] == role and row.get("published")
        )
        for role in ("kp", "pl")
    }
    published["pl"] += 1  # model-authored first message bundled with thread.create
    assert (
        all(count >= 5 for count in published.values())
        and sum(published.values()) >= 12
    )
    report.update(
        published=published,
        investigation={
            "location": opening["choice"],
            "result": check_roll["result"],
            "roll": check_roll["total"],
            "keeper_tactic": ruling["choice"],
            "narrative_branch": branch,
        },
        private_thread_verified=True,
        observer_isolation_verified=True,
        no_reroll_verified=True,
        full_export_verified=True,
        story_export_verified=True,
        submitted_aside_export_verified=True,
        status="complete",
    )


def main(model_dir, out):
    require_colab_for_gpu("cuda")
    out.mkdir(parents=True, exist_ok=True)
    report = {
        "status": "running",
        "scenario": TITLE,
        "model": MODEL,
        "revision": REVISION,
        "trace": [],
    }

    def checkpoint():
        write_json(out / "trace.json", report["trace"])
        write_json(
            out / "summary.json",
            {key: value for key, value in report.items() if key != "trace"},
        )

    checkpoint()
    try:
        if model_dir is None:
            from huggingface_hub import snapshot_download

            model_dir = snapshot_download(
                MODEL,
                revision=REVISION,
                token=False,
                allow_patterns=["*.safetensors", "*.json", "*.jinja", "*.txt"],
            )
        else:
            assert model_dir.name == REVISION, (
                "模型目录须为官方固定修订版的 HF snapshot"
            )
        os.environ["HF_HUB_OFFLINE"] = "1"
        os.environ["TRANSFORMERS_OFFLINE"] = "1"
        model = CampaignModel(model_dir, report, checkpoint)
        with tempfile.TemporaryDirectory(prefix="byoh-game-") as folder:
            root = Path(folder)
            with (
                running(make_server("127.0.0.1", 0, root / "campaign.sqlite")) as base,
                running(model.endpoint()) as inference,
            ):
                table = Campaign(root, base, model, inference, report, checkpoint)
                play(table, out, report)
    except Exception as error:
        report.update(
            status="failed", error=f"{type(error).__name__}: {str(error)[:240]}"
        )
        raise
    finally:
        checkpoint()
        summary = {k: v for k, v in report.items() if k != "trace"}
        print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--out", type=Path, default=Path("/content/byoh-campaign"))
    args = parser.parse_args()
    main(args.model_dir, args.out)
