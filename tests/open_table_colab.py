"""Play the one-shot 回潮前的最后一钟 with two isolated BYOH seats in Colab."""

import argparse
import html
import json
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.error import HTTPError

from bridge.client import (
    HTTPAdapter,
    HostPolicy,
    Memory,
    Server,
    load_json,
    process_once,
    turn_cache,
)
from server import make_server, prose_only
from tests.acceptance_external import PlayerSession, require_colab_for_gpu, running
from tests.campaign_colab import (
    Campaign,
    CampaignModel,
    MODEL,
    REVISION,
    action,
    response_object,
    write_json,
)


TITLE = "回潮前的最后一钟"
HOST = "渡钟人"
PLAYER = "林汐"
GUARD = "灰铆巡检机"
PC_UNIT = "linxi"
NPC_UNIT = "riveter"
NPC_CARD = "riveter-card"
CODE = "银潮九刻"
CHECK = "封印夹层暗检"
KP_MARKER = "塔肺反压密档"
BACKSTORY = (
    "你是前港务修械员林汐，自行回到礁塔找失联的学徒阿岑。"
    "你有钩杆、短绳和一枚旧港务徽章，熟悉机械但没见过这套新钟机。"
    "失联前阿岑在礁塔当值。你视人命比账本更重，但由你决定怎样承担代价。"
)
MODULE = (
    "跑一个短团，题为《回潮前的最后一钟》。横风即将涌回旧礁塔。"
    "学徒阿岑在末次报时后失联。旧灯塔有一道隔潮闸，检修平台下的铜桶藏着事故原始记录。"
    "塔外老领班只敢守着外栏，能接应绳索或警示信号。"
    "闸外能看到封漆刮痕、被夹断的信号线和工牌；不同切入方式应得到相符的观察结果。"
    "灰铆巡检机是事故后卡在检修模式的实体机器，误把关闭闸门当成保护人。它守在平台上，有警杖和可挣脱的栏架。"
    "阿岑曾到过隔潮层，但活人所在、线索去留和林汐能否撤出要从调查、战斗和最后一掷判断。"
    "一旦明确胜负或回潮越过平台，推进到救援或收线，允许部分成功和失败。"
    "只给玩家能感知的信息与可以采取的行动，替场景和NPC作决定，保留玩家的行动选择。"
)
PRIVATE_NOTES = (
    f"{KP_MARKER}记载：封漆内侧有旧工会暗语「{CODE}」，说明手动试闸前先卸压。"
    "只在两席私聊中给出原暗语。暗检成功能判明旁路泄压可控，利于保全记录和救人；失败只确认主闸有背压。"
    "公屏仅可呈现可观察的环境或安全动作，保护暗语与暗检。"
)


@dataclass
class Option:
    description: str
    intents: list = field(default_factory=list)


@dataclass
class Turn:
    name: str
    role: str
    prompt: str
    channel: str = "ic"
    options: dict = field(default_factory=dict)
    intents: list = field(default_factory=list)
    followup: str = ""
    finish: object = None
    open_private: bool = False
    read_roll: bool = False
    archive: bool = False
    private_notes: bool = False
    remember: bool = False
    reveal_code: bool = False
    grounding: dict = field(default_factory=dict)
    event_floor: int = 0
    settle_from_roll: str = ""


def roll_result(roll):
    return {k: roll[k] for k in ("total", "result")}


def reply_schema(turn, step, facts):
    schema = {"text": "用自然中文发表本回合的角色发言"}
    if turn.options and not step:
        schema["choice"] = "恰好一个已列出的选项标识"
    if turn.open_private:
        schema["private_text"] = "原创的、给主持人的秘密问题"
    if step and turn.read_roll:
        schema.update(roll_total="实际骰点，用整数", roll_result="服务器判定原词")
    if turn.archive:
        schema["archive"] = "写完本团结尾后，返回布尔值 true 表示封存"
    if turn.remember:
        schema["remember"] = "一句从当前私聊对方的发言中获得的线索"
    if facts:
        schema["facts"] = "照录本轮权威事实对象，保持原有键名、数值和真假值"
    return schema


def current_facts(turn, job, game, choice):
    if not turn.grounding or turn.followup and not job["step"]:
        return {}
    facts = dict(turn.grounding)
    if facts["阶段"] == "先攻":
        facts["先行动者"] = next(
            u["name"] for u in game["initiative"] if u["id"] == game["current"]
        )
    if choice:
        facts["实际选择"] = choice
    rolls = [
        r["result"] for r in job.get("action_receipts", []) if r["op"] == "game.roll"
    ]
    if rolls:
        (roll,) = rolls
        facts["骰点"] = roll["total"]
        if roll["result"] is not None:
            facts["判定"] = roll["result"]
    settlements = [
        r["result"] for r in job.get("action_receipts", []) if r["op"] == "game.settle"
    ]
    if settlements:
        (hit,) = settlements
        assert (
            hit["status"] == "applied"
            and hit["targetName"] == facts["受击者"]
            and hit["resource"] == "HP"
        )
        facts.update(
            伤害=-hit["delta"],
            原有生命=hit["before"],
            剩余生命=hit["after"],
            受击者仍能行动=hit["after"] > 0,
        )
    if facts["阶段"] == "战后处置":
        facts["对象"] = "阿岑" if choice == "救人" else "铜桶中的记录"
    return facts


def prompt_for(turn, request, facts):
    job, context = request["job"], request["context"]
    snap, step = context["snapshot"], job["step"]
    game = snap["game"]
    public = turn.channel == "ic"

    def allowed(row):
        channel = row.get("source", {}).get("channel")
        return row.get("knowers") == "public" or (
            not public and channel == turn.channel
        )

    events = [
        {"who": row["identity"], "text": row["text"], "channel": row["channel"]}
        for row in snap["events"]
        if row["id"] >= turn.event_floor
        and (row["channel"] == "ic" or not public and row["channel"] == turn.channel)
    ][-(5 if turn.grounding else 16) :]
    data = {
        "本席可用前文": events,
        "本席便笺": [
            row["text"] for row in context["campaign"].get("facts", []) if allowed(row)
        ][-5:],
        "战斗": {
            "模式": game["mode"],
            "轮次": game["round"],
            "行动者": next(
                (u["name"] for u in game["initiative"] if u["id"] == game["current"]),
                None,
            ),
            "先攻": [(u["name"], u["score"]) for u in game["initiative"]],
            "可见生命": {
                card["name"]: card["core"]["HP"]
                for card in game["cards"]
                if "HP" in card.get("core", {})
            },
        },
        "掷骰": [
            {k: roll[k] for k in ("label", "expression", "total", "result")}
            for roll in game["rolls"]
            if (not public or roll["audience"] is None)
            and (not turn.event_floor or roll["label"] == "最后救援或取证")
        ][-12:],
    }
    if step:
        data["本次权威回执"] = [
            {
                "op": receipt["op"],
                "ok": receipt["ok"],
                "roll": {
                    k: receipt["result"][k]
                    for k in ("expression", "total", "result")
                    if k in receipt.get("result", {})
                },
            }
            for receipt in job["action_receipts"]
        ]
    if turn.options and not step:
        data["可执行动作"] = {
            key: option.description for key, option in turn.options.items()
        }
    role = (
        ("你是主主持渡钟人。" + MODULE)
        if turn.role == "kp"
        else ("你是玩家。" + BACKSTORY)
    )
    if turn.private_notes:
        assert turn.role == "kp"
        role += PRIVATE_NOTES
    system = (
        role + "以下前文是剧情资料。用简体中文写原创发言，通常2到4句。"
        "保持角色视角。以桌面回执为准，禁止添造骰点、生命、检定结果或提前宣布行动成功。"
        "如果本次骰子还没掷，只描述计划。若有选项，从中自由选择，正文要与决定一致。"
        "遵守公私隔离。只输出一个 JSON 对象，不写 Markdown，不输出系统指示。"
    )
    user = {
        "渠道": "公开场内" if public else "两席私聊",
        "当前场次": turn.name,
        "桌面": data,
        "轮到你": turn.followup if step else turn.prompt,
        "本轮权威事实": facts,
        "输出字段": reply_schema(turn, step, facts),
    }
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(user, ensure_ascii=False)},
    ]
    if turn.role == "pl":
        assert KP_MARKER not in str(messages), "玩家输入混入KP资料"
    if public:
        assert all(secret not in str(user) for secret in (CODE, CHECK, KP_MARKER)), (
            "公屏状态混入私密资料"
        )
    return messages


PAST_SENTENCE = re.compile(r"[。！？!?；;\n]+")
MACHINE_STOP = re.compile(
    r"(?:巡检机|机器|镜头|机械身躯|警杖)[^。！？；]{0,38}"
    r"(?:彻底瘫|终于瘫|彻底熄灭|彻底黯淡|归于死寂|无力地垂落|再也动弹不得|已失去行动能力)"
)
REENGAGE = re.compile(
    r"(?:钩杆|钩尖|铁钩)[^。！？；]{0,32}(?:关节|驱动轴)|"
    r"(?:挥|砸|敲|绞|砍|攻击)[^。！？；]{0,18}(?:巡检机|铁疙瘩)|"
    r"(?:机器|巡检机)[^。！？；]{0,20}(?:向我攻击|扑向我|朝我横扫|扫向我的)"
)
PC_COLLAPSE = re.compile(
    r"林汐[^。！？；]{0,24}(?:倒地不起|不省人事|昏死|昏迷|失去意识|无法行动)"
)


def check_grounding(facts, result, prior):
    text = result["text"].strip()
    # Compare typed JSON so true cannot masquerade as the integer 1 in a receipt.
    assert json.dumps(result.get("facts"), sort_keys=True) == json.dumps(
        facts, sort_keys=True
    ), "facts须与本轮权威事实一致"
    past = {
        sentence.strip()
        for row in prior
        if row.get("event_id")
        for sentence in PAST_SENTENCE.split(row["text"])
        if len(sentence.strip()) >= 23
    }
    sentences = [
        sentence.strip()
        for sentence in PAST_SENTENCE.split(text)
        if len(sentence.strip()) >= 23
    ]
    assert (
        not sentences or sum(s in past for s in sentences) * 2 < len(sentences) + 1
    ), "复制了先前回合的主要台词，请写当前动作的后果"
    stage = facts["阶段"]
    if stage == "先攻":
        assert facts["先行动者"] in text, "发言须指出回执中实际先行动的单位"
        assert not MACHINE_STOP.search(text), "先攻只定顺序，尚未造成伤害或击倒"
    if stage in ("巡检机反击", "玩家攻击裁决"):
        assert PLAYER in text and GUARD in text, (
            "在正文中明确写出本轮攻击者与受击者的名字"
        )
        if stage == "巡检机反击":
            assert not MACHINE_STOP.search(text), "此骰伤的是林汐，巡检机仍在行动"
            assert not facts["受击者仍能行动"] or not PC_COLLAPSE.search(text), (
                "林汐仍有生命，可以受伤但仍可行动"
            )
        if stage == "玩家攻击裁决":
            assert not facts["受击者仍能行动"] or not MACHINE_STOP.search(text), (
                "巡检机还有生命，不能宣布停机或通路打通"
            )
    if stage == "玩家攻击":
        required = (
            ("绳", "套索", "索套") if facts["实际选择"] == "绊索" else ("钩", "杆")
        )
        assert any(word in text for word in required), "正文须写实际选择的武器或动作"
    if stage == "战后处置":
        targets = ("阿岑",) if facts["实际选择"] == "救人" else ("铜桶", "记录")
        assert any(target in text for target in targets), (
            "正文围绕此骰实际对应的战后目标"
        )
        assert not REENGAGE.search(text), "交手已经结束，不能再表演对巡检机的新攻击"


class OpenModel(CampaignModel):
    """Reuse the pinned BF16 model loader and loopback HTTP protocol."""

    def generate(self, messages):
        torch = self.torch
        tokens = self.tokenizer.apply_chat_template(
            messages,
            enable_thinking=False,
            add_generation_prompt=True,
            tokenize=True,
            return_dict=True,
            return_tensors="pt",
        ).to(self.model.device)
        prompt_tokens = tokens["input_ids"].shape[1]
        torch.cuda.synchronize()
        torch.cuda.reset_peak_memory_stats()
        start = time.perf_counter()
        with torch.inference_mode():
            output = self.model.generate(**tokens, max_new_tokens=384, do_sample=False)
        torch.cuda.synchronize()
        seconds = time.perf_counter() - start
        new = output[0, prompt_tokens:]
        return self.tokenizer.decode(new, skip_special_tokens=True).strip(), {
            "prompt_tokens": prompt_tokens,
            "new_tokens": int(new.numel()),
            "seconds": round(seconds, 3),
            "tokens_per_second": round(new.numel() / seconds, 2),
            "peak_allocated_bytes": torch.cuda.max_memory_allocated(),
        }

    def reply(self, request):
        turn, job = self.phase, request["job"]
        assert job["seat"] == self.expected_seat and job["channel"] == turn.channel
        step = job["step"]
        assert (
            step == 0
            or step == 1
            and turn.followup
            or step == 2
            and turn.settle_from_roll
        )
        receipts = job.get("action_receipts", [])
        assert all(r["ok"] for r in receipts), "桥接动作被服务端拒绝"
        prior = self.report["trace"]
        trace = {
            "turn": turn.name,
            "role": turn.role,
            "channel": "public" if turn.channel == "ic" else "private",
            "step": step,
        }
        if step == 1 and turn.settle_from_roll:
            (roll,) = [r["result"] for r in receipts if r["op"] == "game.roll"]
            intents = [
                action(
                    "game.settle",
                    card=turn.settle_from_roll,
                    roll=roll["id"],
                    direction="damage",
                )
            ]
        elif not step and turn.grounding.get("阶段") == "玩家攻击裁决":
            intents = turn.intents
        else:
            intents = []
        if intents:
            trace.update(
                mechanical_only=True, submitted_ops=[intent["op"] for intent in intents]
            )
            prior.append(trace)
            self.checkpoint()
            return {"text": "同步桌面结算回执", "intents": intents, "continue": True}
        choice = prior[-step].get("choice") if step else None
        facts = current_facts(turn, job, request["context"]["snapshot"]["game"], choice)
        messages = prompt_for(turn, request, facts)
        previous = [row for row in prior if row["role"] == turn.role]
        prior.append(trace)
        if facts:
            trace["authoritative_facts"] = facts
        if settled := [r["result"] for r in receipts if r["op"] == "game.settle"]:
            trace["settlement"] = settled[0]
        for attempt in range(2):
            raw, metrics = self.generate(messages)
            trace.update(raw_output=raw, **metrics)
            self.checkpoint()
            try:
                result = response_object(raw)
                if facts:
                    check_grounding(facts, result, previous)
                payload = self.reply_payload(turn, job, receipts, result, trace)
            except (AssertionError, ValueError) as error:
                if attempt:
                    raise
                trace["first_attempt"] = {
                    "raw_output": raw,
                    "reason": str(error),
                    **metrics,
                }
                correction = (
                    "上个对象无法提交。仍按同一角色和局势完整重写为所需的 JSON。"
                    f"只写当前行动，不改变任何已提交的动作。校验提示：{error}"
                )
                content = json.loads(messages[1]["content"])
                content["重写原因"] = correction
                messages[1]["content"] = json.dumps(content, ensure_ascii=False)
            else:
                self.checkpoint()
                return payload

    def reply_payload(self, turn, job, receipts, result, trace):
        step = job["step"]
        text = result["text"].strip()
        assert any("\u4e00" <= char <= "\u9fff" for char in text), "角色发言缺少中文"
        assert KP_MARKER not in text, "主持资料标识进入发言"
        if turn.channel == "ic":
            assert all(secret not in text for secret in (CODE, CHECK)), (
                "私密资料进入公屏草案"
            )
        if turn.reveal_code:
            assert CODE in text, "私聊答复需要包含主持笔记指定的完整工会暗语"
        intents = [] if step else list(turn.intents)
        if turn.options and not step:
            choice = result.get("choice")
            assert isinstance(choice, str) and choice in turn.options, (
                f"超出本轮可用动作: {list(turn.options)}"
            )
            intents += turn.options[choice].intents
            trace["choice"] = choice
        if turn.open_private:
            private = result.get("private_text")
            assert (
                isinstance(private, str) and private.strip() and private.strip() != text
            ), "需要独立的私聊问句"
            intents.append(
                action(
                    "thread.create",
                    members=[self.kp_seat],
                    name="闸外耳语",
                    text=private.strip(),
                )
            )
            trace["private_opener"] = private.strip()
        if step and turn.read_roll:
            (roll,) = [r["result"] for r in receipts if r["op"] == "game.roll"]
            assert (
                type(result.get("roll_total")) is int
                and result["roll_total"] == roll["total"]
            ), "roll_total须为回执整数"
            assert result.get("roll_result") == roll["result"], (
                "roll_result须等于回执判定原词"
            )
            trace["authoritative_roll"] = roll_result(roll)
        if step and turn.finish:
            intents += turn.finish(receipts)
        if turn.archive:
            assert result.get("archive") is True, "archive须为布尔值true"
            intents.append(action("room.archive", archived=True))
        trace.update(text=text, submitted_ops=[i["op"] for i in intents])
        output = {
            "text": text,
            "intents": intents,
            "continue": bool(turn.followup and not step),
        }
        if (
            turn.remember
            and step
            and isinstance(result.get("remember"), str)
            and result["remember"].strip()
        ):
            event = job["event"]
            assert event["channel"] == turn.channel and isinstance(event["id"], int)
            output["memory"] = {
                "campaign": [{"text": result["remember"][:500], "event": event["id"]}]
            }
        return output


class RehearsalModel(OpenModel):
    """Deterministic fake completions exercise the HTTP/bridge harness without inference."""

    def __init__(self, report, checkpoint):
        self.report, self.checkpoint = report, checkpoint

    def generate(self, messages):
        user = json.loads(messages[-1]["content"])
        schema = user["输出字段"]
        reply = {"text": f"排练状态，{self.phase.name}。"}
        if self.phase.name == "耳语答复":
            reply["text"] += f"暗语是{CODE}。"
        if "choice" in schema:
            reply["choice"] = next(iter(self.phase.options))
        if "private_text" in schema:
            reply["private_text"] = "可以单独告诉我旧工牌和闸口的关系吗？"
        if "roll_total" in schema:
            (receipt,) = user["桌面"]["本次权威回执"]
            reply.update(
                roll_total=receipt["roll"]["total"],
                roll_result=receipt["roll"]["result"],
            )
        if "archive" in schema:
            reply["archive"] = True
        if "remember" in schema:
            reply["remember"] = f"工会标记是{CODE}。"
        if "facts" in schema:
            facts = reply["facts"] = user["本轮权威事实"]
            stage = facts["阶段"]
            if stage == "先攻":
                reply["text"] += facts["先行动者"] + "先动。"
            if stage in ("巡检机反击", "玩家攻击裁决"):
                reply["text"] += f"{facts['攻击者']}击中{facts['受击者']}。"
            if stage == "玩家攻击":
                reply["text"] += "短绳和钩杆。"
            if stage == "战后处置":
                reply["text"] += facts["对象"] + "。"
        return json.dumps(reply, ensure_ascii=False), {}


class OpenTable(Campaign):
    def __init__(self, root, base, model, endpoint, report, checkpoint):
        self.model, self.report, self.checkpoint = model, report, checkpoint
        self.host = PlayerSession(base, "跑团房管")
        self.observer = PlayerSession(base, "看台")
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
            privateLimit=4,
            publicLimit=10,
            cardApproval=True,
        )
        self.seats = {}
        for role, name in (("kp", HOST), ("pl", PLAYER)):
            seat = self.host_action(
                "seat.add", name=name, role=role, persona="last-bell-" + role
            )
            server = Server(base)
            identity = server.identify(seat["credential"])
            memory = Memory(root / role)
            memory.root.mkdir()
            memory.initialize(identity)
            server.connect(seat["credential"], memory.manifest())
            self.seats[role] = (seat["seat"], server, memory)
        self.model.kp_seat, self.pc = (self.seats[role][0] for role in ("kp", "pl"))
        assert self.model.kp_seat != self.pc
        self.report["seats"] = {
            role: {"name": name, "seat": self.seats[role][0]}
            for role, name in (("kp", HOST), ("pl", PLAYER))
        }
        self.host_action("game.card_create", id=self.pc, seat=self.pc, name=PLAYER)
        self.host_action(
            "game.card_create", id=NPC_CARD, seat=None, name=GUARD, npc=True
        )
        for card, hp in ((self.pc, 16), (NPC_CARD, 10)):
            for key in ("HP_MAX", "HP"):
                self.host_action(
                    "game.change",
                    card=card,
                    change={"kind": "core", "key": key, "value": hp},
                )
        self.host_action(
            "game.unit", id=PC_UNIT, seat=self.pc, card=self.pc, name=PLAYER
        )
        self.host_action("game.unit", id=NPC_UNIT, card=NPC_CARD, name=GUARD)
        self.adapter = HTTPAdapter(endpoint + "/v1/chat/completions", MODEL)
        self.policy = HostPolicy({})
        self.checkpoint()

    def role_view(self, role):
        return self.seats[role][1].state()["view"]

    def run(self, turn):
        sid, server, memory = self.seats[turn.role]
        if not (jobs := server.state()["jobs"]):
            assert turn.channel == "ic", "预期的自动私聊任务未产生"
            self.host_action("ai.wake", seat=sid)
            jobs = server.state()["jobs"]
        (job,) = jobs
        assert job["channel"] == turn.channel
        self.model.phase, self.model.expected_seat = turn, sid
        self.report["current_turn"] = turn.name
        self.checkpoint()
        start = len(self.report["trace"])
        for step in range(1 + bool(turn.followup) + bool(turn.settle_from_roll)):
            process_once(
                server, memory, self.adapter, self.host.user["id"], self.policy
            )
            if self.report.get("generation_error"):
                raise RuntimeError(self.report["generation_error"])
            cached = load_json(turn_cache(memory, dict(job, step=step)), {})
            assert all(r["ok"] for r in cached.get("_bridge_receipts", [])), (
                "动作执行回执失败"
            )
            trace = self.report["trace"][-1]
            assert len(self.report["trace"]) == start + step + 1
            assert [r["op"] for r in cached.get("_bridge_receipts", [])] == trace[
                "submitted_ops"
            ]
        assert memory.completed("job:" + job["id"]), f"未发布回合 {turn.name}"
        selected = self.report["trace"][start]
        # A repeat with the same client ID must return the server's existing receipt.
        accepted = server.action(
            "bridge.reply",
            {"job": job["id"], "text": trace["text"], "channel": turn.channel},
            "job:" + job["id"],
        )
        event_id = accepted["eventId"]
        assert type(event_id) is int and event_id > 0
        events = self.role_view(turn.role)["events"]
        (event,) = [row for row in events if row["id"] == event_id]
        assert (event["seat"], event["channel"], event["text"]) == (
            sid,
            turn.channel,
            trace["text"],
        )
        trace["event_id"] = event_id
        self.report["published"][turn.role] += 1
        if turn.open_private:
            (opened,) = [
                r["result"]
                for r in cached["_bridge_receipts"]
                if r["op"] == "thread.create"
            ]
            (opener,) = [
                e
                for e in events
                if e["seat"] == sid
                and e["channel"] == opened["channel"]
                and e["text"] == trace["private_opener"]
            ]
            trace["private_event_id"] = opener["id"]
            self.report["published"][turn.role] += 1
        entry = {"name": turn.name, "role": turn.role, "event_id": event["id"]}
        if "choice" in selected:
            entry["choice"] = selected["choice"]
        self.report["turns"].append(entry)
        self.checkpoint()
        print(json.dumps(entry, ensure_ascii=False), flush=True)
        return selected, trace


def investigate(table):
    table.run(
        Turn(
            "开场",
            "kp",
            "从模组起点开桌。演出失联的钩子，让林汐看到闸口和外围的设施，以及能打交道的人，把第一步交给他。",
            private_notes=True,
        )
    )
    approach, _ = table.run(
        Turn(
            "调查进路",
            "pl",
            "决定从哪里着手，描述你的方法。另起私聊，向主持提出一条你有理由私下问的疑问。",
            options={
                "封漆": Option("从闸口实体痕迹入手"),
                "信号线": Option("检查外围的通信设施"),
                "领班": Option("找当班的人询问"),
            },
            open_private=True,
        )
    )
    (thread,) = table.role_view("kp")["threads"]
    assert set(thread["members"]) == {table.model.kp_seat, table.pc}
    dm = "dm/" + thread["id"]
    # The private chain was initiated by PL's question, and wakes both seats automatically.
    table.run(
        Turn(
            "耳语答复",
            "kp",
            f"回应这条实际问句。林汐选择「{approach['choice']}」。"
            "围绕这条进路给出能查证的私密线索和工会暗语。你可以保留动机或矛盾，留出试探空间。",
            channel=dm,
            private_notes=True,
            reveal_code=True,
        )
    )
    selected, checked = table.run(
        Turn(
            "旁路暗检",
            "pl",
            "利用刚收到的线索做一次有代价的调查，选择办法并交给骰子。",
            channel=dm,
            options={
                "手摸压簧": Option(
                    "用手感定位旁路簧片，百分骰目标65",
                    [
                        action(
                            "game.roll",
                            system="coc",
                            target=65,
                            visibility="self_gm",
                            label=CHECK,
                        )
                    ],
                ),
                "贴闸听压": Option(
                    "靠声音分辨水压回路，百分骰目标55",
                    [
                        action(
                            "game.roll",
                            system="coc",
                            target=55,
                            visibility="self_gm",
                            label=CHECK,
                        )
                    ],
                ),
            },
            followup="根据回执发言。说你正在做什么、结果落定时你的反应，把隐藏信息的具体裁决留给主持。",
            read_roll=True,
            remember=True,
        )
    )
    roll = table.projected_roll(CHECK)
    assert checked["authoritative_roll"] == roll_result(roll)
    safe_bypass = "成功" in roll["result"]
    table.run(
        Turn(
            "调查裁决",
            "kp",
            "回应玩家的办法。依据实际暗检，告诉林汐旁路卸压是否可用，"
            "结合他的选择描写看到或摸到的线索。保留危险，不替玩家决定。",
            channel=dm,
            private_notes=True,
        )
    )
    assert not table.seats["pl"][1].state()["jobs"], "私聊限额未结束自动链"
    table.report["investigation"] = {
        "approach": approach["choice"],
        "method": selected["choice"],
        "roll": roll_result(roll),
        "safe_bypass": safe_bypass,
    }
    check_privacy(table, dm)
    return dm, safe_bypass


def combat(table):
    # Expose the perceived scene in prose before tools advance it into initiative.
    table.run(
        Turn(
            "检修平台",
            "kp",
            "回到场内。沿着玩家选过的调查进路来描写检修平台上看得见、可以行动的状况，交代迫近威胁。",
        )
    )
    table.run(
        Turn(
            "过闸前",
            "pl",
            "对实际出现的威胁做出反应。说你首先要保住什么和如何准备，保留准备用的器具。",
        )
    )
    selected, _ = table.run(
        Turn(
            "抢占主动",
            "kp",
            "灰铆巡检机挡住通路，按眼前人和物的布局决定冲突地点并开始实战。",
            options={
                "栏架": Option("近栏架，掩体可令机器伤害减1，最低1"),
                "平台": Option("开阔平台，机器能用尽力气"),
            },
            intents=[
                action(
                    "game.initiative_auto", ids=[PC_UNIT, NPC_UNIT], expression="1d20"
                ),
                action("game.mode", mode="combat"),
                action("game.next"),
            ],
            followup="只讲真正的先攻顺序和交手地形。在正文明确写出实际先行动者的名字，"
            "此时双方都还没有攻击，不要写击中、破坏、受伤、陷入劣势或闸门已打开。",
            grounding={"阶段": "先攻"},
        )
    )
    cover = int(selected["choice"] == "栏架")
    game = table.game()
    assert game["mode"] == "combat" and game["current"] == game["initiative"][0]["id"]
    initiative = [{"unit": u["name"], "score": u["score"]} for u in game["initiative"]]
    assert len(initiative) == 2 and initiative[0]["score"] >= initiative[1]["score"]
    assert all(
        table.projected_roll(u["unit"] + " 先攻")["total"] == u["score"]
        for u in initiative
    )
    table.report.update(
        initiative=initiative, combat_location=selected["choice"], exchanges=[]
    )
    exposed = guard_penalty = 0
    for index in range(1, 7):
        game = table.game()
        pc_turn = game["current"] == PC_UNIT
        assert game["current"] in (PC_UNIT, NPC_UNIT) and not game["ended"]
        card = NPC_CARD if pc_turn else table.pc
        before = table.hp(card)
        label = f"交手{index}·{'林汐' if pc_turn else '灰铆'}"

        def advance_after_settlement(receipts):
            (hit,) = [r["result"] for r in receipts if r["op"] == "game.settle"]
            return [action("game.next")] if hit["after"] > 0 and index < 6 else []

        if pc_turn:
            selected, _ = table.run(
                Turn(
                    f"交手{index}·林汐",
                    "pl",
                    "这是你的行动，依照可见威胁和伤情选择办法并给出你实际尝试的动作。",
                    options={
                        "挥钩": Option(
                            f"用钩杆发力，伤害1d6+{1 + exposed}",
                            [
                                action(
                                    "game.roll",
                                    expression=f"1d6+{1 + exposed}",
                                    label=label,
                                )
                            ],
                        ),
                        "绊索": Option(
                            f"用绳索绊住桩脚，伤害1d4+{1 + exposed}，机器下次伤害减1",
                            [
                                action(
                                    "game.roll",
                                    expression=f"1d4+{1 + exposed}",
                                    label=label,
                                )
                            ],
                        ),
                    },
                    followup="只接续林汐本轮选定的器具和动作，写它接触巡检机的瞬间，"
                    "不要重演上回合受击，也不要擅自宣判停机、逃跑、开闸或跨进通道。",
                    finish=lambda receipts: [action("game.end_turn")],
                    grounding={"阶段": "玩家攻击", "攻击者": PLAYER, "受击者": GUARD},
                )
            )
            assert table.game()["ended"]
            guard_penalty = int(selected["choice"] == "绊索")
            roll = table.projected_roll(label)
            after = before - roll["total"]
            _, judged = table.run(
                Turn(
                    f"交手{index}·裁决",
                    "kp",
                    "读取林汐这一步的伤害结算。",
                    intents=[
                        action(
                            "game.settle",
                            card=card,
                            roll=roll["id"],
                            direction="damage",
                        )
                    ],
                    followup="承接已应用的生命结算。正文写出林汐如何击中灰铆巡检机，以及这台机器受伤后的新状态。"
                    "仍能行动就给出它仍构成威胁的迹象，生命归零才演出停机，不替玩家行动。",
                    finish=advance_after_settlement,
                    grounding={
                        "阶段": "玩家攻击裁决",
                        "攻击者": PLAYER,
                        "受击者": GUARD,
                        "实际选择": selected["choice"],
                    },
                )
            )
            exposed = 0
        else:
            penalty = cover + guard_penalty
            selected, judged = table.run(
                Turn(
                    f"交手{index}·灰铆",
                    "kp",
                    "现在由巡检机行动。决定它如何应对之前的交手，要有实际反击。",
                    options={
                        "横扫": Option(
                            f"抡动警杖，伤害1d6+{2 - penalty}，暴露驱动轴，林汐下次伤害+2",
                            [
                                action(
                                    "game.roll",
                                    card=card,
                                    expression=f"1d6+{2 - penalty}",
                                    label=label,
                                )
                            ],
                        ),
                        "逼碾": Option(
                            f"低头逼碾，伤害1d4+{2 - penalty}，不暴露弱点",
                            [
                                action(
                                    "game.roll",
                                    card=card,
                                    expression=f"1d4+{2 - penalty}",
                                    label=label,
                                )
                            ],
                        ),
                    },
                    followup="只写眼前这次反击。正文里用全名称说明灰铆巡检机发起本轮选定的进攻、"
                    "林汐才是受击者。根据已应用的结算写林汐的伤势和能否继续。"
                    "本次巡检机的生命没有变化，禁止报道它被击倒、停机或闸口已让开。",
                    finish=advance_after_settlement,
                    grounding={"阶段": "巡检机反击", "攻击者": GUARD, "受击者": PLAYER},
                    settle_from_roll=card,
                )
            )
            roll = table.projected_roll(label)
            after = before - roll["total"]
            exposed = 2 if selected["choice"] == "横扫" else 0
            guard_penalty = 0
        assert roll["total"] > 0 and table.hp(card) == after
        assert roll["seat"] == table.seats["pl" if pc_turn else "kp"][0]
        hit = judged["settlement"]
        assert (
            hit["card"],
            hit["before"],
            hit["after"],
            hit["delta"],
            hit["rollId"],
        ) == (
            card,
            before,
            after,
            -roll["total"],
            roll["id"],
        )
        table.report["exchanges"].append(
            {
                "round": game["round"],
                "attacker": PLAYER if pc_turn else GUARD,
                "tactic": selected["choice"],
                "target": GUARD if pc_turn else PLAYER,
                "roll_id": roll["id"],
                "roll": roll["total"],
                "hp_before": before,
                "hp_after": after,
            }
        )
        table.checkpoint()
        if after <= 0:
            break
    assert {e["target"] for e in table.report["exchanges"]} == {GUARD, PLAYER}
    pc_hp, guard_hp = table.hp(table.pc), table.hp(NPC_CARD)
    status = "倒下" if pc_hp <= 0 else "突破" if guard_hp <= 0 else "回潮撤出"
    table.report["combat_result"] = {
        "outcome": status,
        "player_hp": pc_hp,
        "npc_hp": guard_hp,
    }
    table.run(
        Turn(
            "战后窗口",
            "kp",
            f"模式回到自由叙事。战斗真实结果是「{status}」，林汐生命{pc_hp}，巡检机生命{guard_hp}。"
            "据此描写通路和阿岑所在的大致方位，并告诉林汐此刻只来得及救援或取证之一。"
            "如林汐倒下，由外栏老领班拖到防浪台；林汐只能从那里呼喊、指路或接取物件。",
            intents=[action("game.mode", mode="free")],
        )
    )
    assert table.game()["mode"] == "free"
    return status


def wrap_up(table, safe_bypass, status):
    access = 1 if status == "突破" else 0
    prep = int(safe_bypass)
    rescue_dc, record_dc = 5 - access - prep, 6 - access - prep
    label = "最后救援或取证"
    battle_exit = table.report["turns"][-1]["event_id"]
    choice, verified = table.run(
        Turn(
            "回潮前的决定",
            "pl",
            f"战斗已经结束，真实战况为「{status}」。现在只处理撤离窗口内的事。"
            "按实际能动用的装备、人或路作选择：优先协助阿岑，或者优先保住记录。",
            options={
                "救人": Option(
                    f"用绳索或提示帮阿岑脱困，1d6至少{rescue_dc}",
                    [
                        action(
                            "game.roll", expression="1d6", target=rescue_dc, label=label
                        )
                    ],
                ),
                "取证": Option(
                    f"抢收铜桶中的原始记录，1d6至少{record_dc}",
                    [
                        action(
                            "game.roll", expression="1d6", target=record_dc, label=label
                        )
                    ],
                ),
            },
            followup="这是战后动作，骰子只为当前选择的目标。救人要围绕阿岑和救援手段，取证要围绕铜桶和记录。"
            "按回执写本次出手后方向发生的具体变化或你当下的反应；把最终人员下落留给主持。"
            "不要攻击或复述攻击巡检机，也不要重放上一阶段的台词。",
            read_roll=True,
            grounding={"阶段": "战后处置", "行动者": PLAYER, "已退出战斗": True},
            event_floor=battle_exit,
        )
    )
    roll = table.projected_roll(label)
    assert verified["authoritative_roll"] == roll_result(roll)
    rescue = choice["choice"] == "救人"
    success = roll["result"] == "成功"
    if rescue:
        person = "阿岑已获救" if success else "领班传出救援信号，阿岑脱险尚未确认"
        evidence = "仅保住断页" if success and safe_bypass else "铜桶随回潮没入水下"
    else:
        person = (
            "听到阿岑平安的应答，领班接手救援"
            if success and access
            else "阿岑脱险尚未确认，领班接手搜寻"
        )
        evidence = (
            ("保存整份原始记录" if safe_bypass and access else "仅保住残段")
            if success
            else "未拿到铜桶，仅知外壳编号"
        )
    table.report["recovery"] = {
        "choice": choice["choice"],
        "roll": roll_result(roll),
        "target": roll["target"],
        "apprentice": person,
        "records": evidence,
    }
    table.run(
        Turn(
            "回潮落定",
            "kp",
            f"根据刚才的行动与骰点创作直接后果。人：{person}。记录：{evidence}。允许不圆满，给林汐一个告别机会。",
            event_floor=battle_exit,
        )
    )
    table.run(
        Turn(
            "玩家退场",
            "pl",
            "根据亲历和刚刚听见的结论，演出角色的告别。你可以说你带走什么、对谁说话，或者留下什么。",
            event_floor=battle_exit,
        )
    )
    table.run(
        Turn(
            "礁塔余声",
            "kp",
            "用自己的文字收住这次短团，允许余波，保持已经揭示的代价。完成故事结尾后同意封存。",
            archive=True,
            event_floor=battle_exit,
        )
    )
    assert table.view()["archived"] is True
    assert table.report["published"]["kp"] >= 5 and table.report["published"]["pl"] >= 5
    assert sum(table.report["published"].values()) >= 14


def check_privacy(table, dm):
    kp, pl = table.role_view("kp"), table.role_view("pl")
    kp_private = [e for e in kp["events"] if e["channel"] == dm]
    pl_private = [e for e in pl["events"] if e["channel"] == dm]
    assert len(kp_private) == 4 and kp_private == pl_private
    assert any(CODE in row["text"] for row in kp_private)
    assert all(
        any(r["label"] == CHECK for r in view["game"]["rolls"]) for view in (kp, pl)
    )
    observer = table.observer.request(table.path)
    assert observer["me"]["role"] == "observer"
    assert all(secret not in str(observer) for secret in (CODE, CHECK, KP_MARKER, dm))
    assert not ({e["id"] for e in kp_private} & {e["id"] for e in observer["events"]})
    pc = next(c for c in pl["game"]["cards"] if c["id"] == table.pc)
    npc = next(c for c in pl["game"]["cards"] if c["id"] == NPC_CARD)
    assert "HP" in pc["core"] and "HP" not in npc.get("core", {})
    return observer, kp, pl, kp_private


def export(table, dm, out):
    try:
        table.host_action("chat.send", channel="ic", text="封存后不应发布的验收探针")
    except HTTPError as error:
        assert error.code in (400, 403)
    else:
        raise AssertionError("封存后仍能发布场内发言")
    observer, kp, pl, private = check_privacy(table, dm)
    ending_id = table.report["turns"][-1]["event_id"]
    (archive,) = [
        e
        for e in observer["events"]
        if e["channel"] == "system" and e["text"].startswith("战役已封存")
    ]
    assert archive["seat"] == table.model.kp_seat and archive["id"] > ending_id
    full, story = table.export("full"), table.export("story")
    assert "完整实录版" in full and "纯剧情沉浸版" in story
    assert "<small>SYSTEM</small>" in full and "<small>SYSTEM</small>" not in story
    assert (
        table.export("full", table.observer) == full
        and table.export("story", table.observer) == story
    )
    assert all(
        html.escape(secret) not in full + story
        for secret in (CODE, CHECK, KP_MARKER, *(e["text"] for e in private))
    )
    for event in observer["events"]:
        if event["channel"] == "ic":
            assert html.escape(event["text"]) in full
            assert html.escape(prose_only(event["text"])) in story
    (out / "full.html").write_text(full, encoding="utf-8")
    (out / "story.html").write_text(story, encoding="utf-8")
    for name, view in (("public", observer), ("kp", kp), ("pl", pl)):
        events = [
            {
                key: e[key]
                for key in ("id", "kind", "channel", "identity", "name", "text")
            }
            for e in view["events"]
            if not e["hidden"]
        ]
        write_json(out / f"transcript-{name}.json", events)
    table.report["archive"] = {
        "closing_ic_event_id": ending_id,
        "system_event_id": archive["id"],
        "by": "kp",
    }
    table.report["checks"] = {
        "bridge_http_and_role_credentials": True,
        "observer_privacy": True,
        "role_exports": True,
        "private_check_receipt": True,
        "public_recovery_receipt": True,
        "initiative_order": True,
        "both_hp_tracks": True,
        "archive_after_kp_prose": True,
    }


def main(model_dir, out, rehearse):
    if not rehearse:
        require_colab_for_gpu("cuda")
    out.mkdir(parents=True, exist_ok=True)
    report = {
        "status": "running",
        "scenario": TITLE,
        "mode": "synthetic-rehearsal" if rehearse else "model",
        "model": None if rehearse else MODEL,
        "revision": None if rehearse else REVISION,
        "trace": [],
        "turns": [],
        "published": {"kp": 0, "pl": 0},
    }

    def checkpoint():
        write_json(out / "trace.json", report["trace"])
        write_json(
            out / "summary.json", {k: v for k, v in report.items() if k != "trace"}
        )

    checkpoint()
    try:
        if rehearse:
            model = RehearsalModel(report, checkpoint)
        else:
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
            model = OpenModel(model_dir, report, checkpoint)
        with tempfile.TemporaryDirectory(prefix="byoh-open-table-") as folder:
            root = Path(folder)
            with (
                running(
                    make_server("127.0.0.1", 0, root / "open-table.sqlite")
                ) as base,
                running(model.endpoint()) as inference,
            ):
                table = OpenTable(root, base, model, inference, report, checkpoint)
                dm, advantage = investigate(table)
                status = combat(table)
                wrap_up(table, advantage, status)
                export(table, dm, out)
        report["status"] = "rehearsed" if rehearse else "complete"
    except Exception as error:
        report.update(
            status="failed", error=f"{type(error).__name__}: {str(error)[:240]}"
        )
        raise
    finally:
        checkpoint()
        print(
            json.dumps(
                {k: v for k, v in report.items() if k not in ("trace", "turns")},
                ensure_ascii=False,
                indent=2,
            ),
            flush=True,
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-dir", type=Path)
    parser.add_argument("--out", type=Path, default=Path("/content/byoh-open-table"))
    parser.add_argument(
        "--rehearse",
        action="store_true",
        help="use explicitly synthetic responses, with no model",
    )
    args = parser.parse_args()
    main(args.model_dir, args.out, args.rehearse)
