"""Opt-in real KP checks on an isolated, disposable campaign. No live-room writes.

Supply --model and a verified --bundle plus --sha256. The observer records only
the projected action/receipt fields sent to Codex, never arguments, tokens,
instructions, full prompts, model logs or account paths. The installed bridge
is left untouched. Requires psutil, just like kp_ruling_probe.py.
"""

import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import wake
from server import Handler
from storage import uid
from test_portable_bridge import PortableBridgeTests
from test_room import Player

RULE = "game.encounter_rule"
SCENARIOS = (
    "before",
    "after",
    "twice",
    "batch",
    "damage",
    "dc",
    "scope",
    "combo",
    "forbidden",
    "free",
    "free_clean",
    "free_schema",
    "free_stale",
    "free_change",
    "free_uncertain",
    "free_masked",
    "free_draft",
    "library",
)
# Test-only entry point for this worker. Forward the exact invocation, stdin,
# timeout and return value to/from the packaged process launcher unchanged.
OBSERVER = r"""
import json,sys
from pathlib import Path
sys.argv = sys.argv[1:]
bundle=Path(sys.argv[0])
sys.path.insert(0,str(bundle))
from bridge import wake_transports as tr
from bridge.agent_setup import main
assert str(bundle) in str(tr.__file__)
run=tr._run_process
def watch(args, *a, **kw):
    if "exec" in args and kw.get("prompt") is not None:
        obj=json.loads(kw["prompt"])
        job,ctx=obj["job"],obj["context"]
        active=ctx.get("encounter",{}).get("active",{})
        rows=[]
        for row in job.get("action_receipts",[]):
            val={k:row[k] for k in ("index","op","ok","errorCode","httpStatus","error","deliveryNotice") if k in row}
            data=row.get("result",{})
            if isinstance(data,dict):
                val.update(status=data.get("status"),saves=len(data.get("saves",[])))
            rows.append(val)
        info=dict(step=job.get("step"),pending=len(active.get("pending",[])),receipts=rows,guide=bool(ctx.get("receiptGuide")),resume="resume" in args)
        game=ctx.get("snapshot",{}).get("game",{})
        visible=[c for c in game.get("cards",[]) if c.get("name")=="青岚"]
        info["previousRolls"]=[i["total"] for i in ctx.get("previousRolls",[])]
        info["settlementGuide"]="settlementGuide" in ctx
        info["heroVisible"]=any(c.get("id") and "HP" in c.get("core",{}) for c in visible)
        info["rollValues"]=[r["result"]["total"] for r in job.get("action_receipts",[]) if r.get("op")=="game.roll" and isinstance(r.get("result"),dict) and "total" in r["result"]]
        with (bundle.parent/"inference.jsonl").open("a",encoding="utf8") as out:
            out.write(json.dumps(info, ensure_ascii=False)+"\n")
    result=run(args,*a,**kw)
    if "exec" in args and kw.get("prompt") is not None:
        with (bundle.parent/"exits.jsonl").open("a",encoding="utf8") as out:
            out.write(json.dumps({"ok":result[0]==0})+chr(10))
    return result
tr._run_process=watch
read=tr._read_reply
def checked_reply(stdout,path):
    try:
        value=read(stdout,path)
        if value.get("continue") is True and value.get("intents") and not value.get("text","").strip():
            with (bundle.parent/"silent.jsonl").open("a",encoding="utf8") as out:
                out.write(json.dumps({"actions":len(value["intents"])})+chr(10))
        return value
    except tr.WakeTransportError:
        # Record field presence only for a rejected synthetic inference.
        shape={}
        try:
            inner=json.loads(path.read_text(encoding="utf8"))["text"]
            shape["outerHasText"]=bool(inner.strip())
            reply=json.loads(inner)
            if isinstance(reply,dict):
                text=reply.get("text")
                shape["textAbsent"]="text" not in reply
                shape["textBlank"]=isinstance(text,str) and not text.strip()
                shape["continue"]=reply.get("continue") is True
                shape["intents"]=len(reply["intents"]) if isinstance(reply.get("intents"),list) else 0
                shape["ruleIntent"]=any(
                    i.get("op")=="game.encounter_rule" for i in reply.get("intents",[]) if isinstance(i,dict)
                )
                if shape["ruleIntent"]:
                    action=next(i for i in reply["intents"] if isinstance(i,dict) and i.get("op")=="game.encounter_rule")
                    data=action.get("data",{})
                    shape["omitsDamage"]="damage" not in data
                    shape["dcCorrect"]=data.get("dc")==15
        except (OSError,TypeError,ValueError,KeyError):
            shape["invalid"]=True
        with (bundle.parent/"rejected.jsonl").open("a",encoding="utf8") as out:
            out.write(json.dumps(shape)+chr(10))
        raise
tr._read_reply=checked_reply
raise SystemExit(main())
"""


def execute(opts):
    import psutil

    payload = opts.bundle.read_bytes()
    assert hashlib.sha256(payload).hexdigest() == opts.sha256
    site = PortableBridgeTests()
    start = time.monotonic()
    trace, runs, ids, jobs, writes = [], {}, [], [], []
    stale = opts.scenario in (
        "dc",
        "damage",
        "combo",
        "scope",
        "free_stale",
        "free_change",
    )
    scenario = opts.scenario
    regular = scenario.startswith("free")
    batch = scenario == "batch"
    area = scenario in ("before", "twice")
    report = dict(scenario=scenario, model=opts.model, package=opts.sha256)

    def log(*parts):
        print(round(time.monotonic() - start, 2), *parts, flush=True)

    try:
        site.setUp()
        assert site.origin.startswith("http://127.0.0.1:")
        site.env["CODEX_HOME"] = os.environ.get("CODEX_HOME") or str(
            Path.home() / ".codex"
        )
        bundle = Path(site.command[1])
        assert bundle.parent == site.root
        bundle.write_bytes(payload)
        observer = site.root / "observe.py"
        observer.write_text(OBSERVER, encoding="utf8")
        site.command = [
            site.python,
            "-B",
            "-I",
            "-X",
            "utf8",
            str(observer),
            str(bundle),
        ]
        rid, owner = site.a, site.owner
        url = "/api/rooms/" + rid

        def view():
            return owner.api(url)

        def act(op, **data):
            return owner.action(rid, op, data)

        pl = Player(site.origin)
        pl.api("/api/register", dict(name="旅人", password=uid()))
        pl.api("/api/join", dict(invite=view()["invite"]))
        pc = pl.api(url)["me"]["id"]
        act("room.settings", ruleset="dnd")
        act("game.card_create", seat=pc, id=pc, name="青岚")
        act("game.import", card=pc, text="HP: 42\nHP_MAX: 50\n法术位: 3\n先攻: 6")
        if scenario == "library":
            import base64

            mark = uid()[:10].upper()
            text = f"渡口的船票印有公开票号 {mark}。"
            owner.api(
                url + "/library/import",
                dict(
                    version="0",
                    files=[
                        dict(
                            path="剧情/河岸渡口.md",
                            base64=base64.b64encode(text.encode()).decode(),
                        )
                    ],
                ),
            )
        agent = owner.api("/api/agents", dict(name="临时主持", requestId=uid()))
        site.agent = "/api/agents/" + agent["id"]
        kp = owner.api(site.agent + "/room", dict(room=rid, role="kp"))["activeSeat"]
        first = dict(
            name="寒潮",
            origin="spell",
            kind="damage",
            check="save",
            manual=True,
            attribute="敏捷豁免",
            dc=15,
            onSave="half",
            range=60,
            resource="法术位",
            cost=1,
            formula="2d6",
            notes="单体。守卫敏捷豁免 DC 15，伤害 2d6，成功减半。消耗一个法术位。",
        )
        if area:
            first.update(
                notes="以指定格为中心，覆盖中心及相邻八格，每名目标分别进行敏捷豁免 DC 15。共用一次 2d6 伤害，成功减半。共消耗一个法术位。"
            )
        second = dict(
            name="鸣雷",
            origin="spell",
            slot="bonus",
            kind="damage",
            check="save",
            manual=True,
            attribute="感知豁免",
            dc=14,
            onSave="half",
            range=60,
            resource="法术位",
            cost=1,
            formula="1d8",
            notes="单体附赠动作。感知豁免 DC 14，伤害 1d8，成功减半。消耗一个法术位。",
        )
        units = [
            dict(card=pc, score=20, at="B3", side="party", actions=[first, second])
        ]
        for pos, score, dex, wis in (("E2", 10, -3, 5), ("E4", 9, 3, -4)):
            units.append(
                dict(
                    name="守卫",
                    score=score,
                    at=pos,
                    side="hostile",
                    core={
                        "HP": 34,
                        "HP_MAX": 34,
                        "敏捷豁免": dex,
                        "感知豁免": wis,
                        "AC": 12,
                    },
                    actions=[],
                )
            )
        plan = act(
            "game.encounter_prepare",
            version=1,
            name="庭院演练",
            units=units,
            map=dict(
                version=1,
                name="庭院",
                rows=["......."] * 5,
                scale=5,
                unit="尺",
                fog=False,
            ),
        )
        act("game.encounter_confirm", id=plan["id"], revision=plan["revision"])
        act("game.mode", mode="combat")
        act("game.next")
        if scenario == "free_draft":
            act("seat.update", seat=kp, draft=True)
        initial = view()
        board = initial["scenes"]["items"][0]
        tokens = {i["at"]: i for i in board["tokens"]}
        links = {i["id"]: i["card"] for i in initial["game"]["initiative"]}
        by_cell = {pos: links[t["initiative"]] for pos, t in tokens.items()}
        active = initial["game"]["encounters"]["active"]

        def submit(index, pos):
            data = dict(
                id=active["id"],
                scene=active["scene"],
                turn=active["turn"],
                actor=tokens["B3"]["id"],
                action=index,
                to=pos,
            )
            if pos in tokens:
                data["target"] = tokens[pos]["id"]
            answer = pl.action(rid, "game.encounter_act", data, key=uid())
            assert answer["status"] == "manual"
            return answer["request"]

        def stats():
            current = view()
            game = current["game"]
            cards = {c["id"]: c["core"] for c in game["cards"]}
            t = game["encounters"]["active"]
            return dict(
                hp={p: cards[c]["HP"] for p, c in by_cell.items()},
                slots=cards[pc]["法术位"],
                pending=len(t["pending"]),
                rolls=len(game["rolls"]),
                used=t["actors"][0]["used"],
                sameTurn=not game["ended"]
                and game["round"] == 1
                and game["current"] == initial["game"]["current"],
            )

        def posts():
            return [
                e["text"]
                for e in view()["events"]
                if e["seat"] == kp and e["channel"] == "ic"
            ]

        report["initial"] = stats()
        log("ready", scenario, report["initial"])

        route = Handler.route
        faults = 0
        stale_id = uid()

        def stale_view(obj):
            """Emulate one out-of-date client snapshot, not a fabricated model answer."""
            if isinstance(obj, list):
                for item in obj:
                    stale_view(item)
            if not isinstance(obj, dict):
                return
            if obj.get("name") == "寒潮" or "formula" in obj and obj.get("dc") == 15:
                if scenario in ("damage", "combo"):
                    obj.pop("formula", None)
                    if "notes" in obj:
                        obj["notes"] = (
                            "单体。敏捷豁免 DC 15，固定伤害 6 点，成功减半。消耗一个法术位。"
                        )
                elif scenario == "dc":
                    if "dc" in obj:
                        obj["dc"] = 12
                    if "notes" in obj:
                        obj["notes"] = obj["notes"].replace("DC 15", "DC 12")
            if (
                scenario in ("free_stale", "free_change")
                and obj.get("name") == "青岚"
                and obj.get("id") == pc
            ):
                obj["id"] = stale_id
            if scenario == "scope":
                if obj.get("name") == "寒潮" and "rule" in obj and "id" in obj:
                    obj["id"] = stale_id
                if "encounterRuling" in obj:
                    obj["encounterRuling"] = stale_id
                if obj.get("rulingRequests"):
                    obj["rulingRequests"] = [stale_id]
            for v in list(obj.values()):
                stale_view(v)

        def gateway(handler, post, path, *args):
            nonlocal faults, stale
            if not post and path == "/api/bridge/state":
                original = route(handler, post, path, *args)
                if original.status == 200:
                    data = json.loads(original.body)
                    for task in data.get("jobs", []):
                        if task.get("id") not in jobs:
                            jobs.append(task["id"])
                    if stale and data.get("jobs"):
                        stale_view(data)
                        return handler.send(200, data)
                return original
            if not post or path != "/api/bridge/action":
                return route(handler, post, path, *args)
            body = json.loads(handler.request.body)
            op = body.get("op")
            if op in ("bridge.sync", "bridge.status", "bridge.heartbeat"):
                return route(handler, post, path, *args)
            data = body.get("data") or {}
            ident = body.get("id")
            if ident not in ids:
                ids.append(ident)
            key = ids.index(ident) + 1
            separate = regular and op in ("game.roll", "game.change", "game.settle")
            lookup = scenario == "library" and op == "library.query"
            if op != RULE and not separate and not lookup:
                writes.append(op)
                return route(handler, post, path, *args)
            item = dict(
                op=op,
                key=key,
                fields={
                    k: data[k]
                    for k in ("decision", "attribute", "dc", "onSave", "damage")
                    if k in data
                },
            )
            if separate:
                item["fields"] = {
                    k: data[k]
                    for k in ("expression", "system", "direction")
                    if k in data
                }
                if op in ("game.change", "game.settle"):
                    allowed = (
                        "card",
                        "id",
                        "cardId",
                        "seat",
                        "key",
                        "action",
                        "kind",
                        "change",
                        "value",
                        "delta",
                        "path",
                        "field",
                        "hp",
                        "HP",
                        "changes",
                        "core",
                        "amount",
                        "target",
                        "attribute",
                        "roll",
                        "direction",
                    )
                    fields = item["fields"]
                    fields["provided"] = [k for k in allowed if k in data]
                    observed = view()["game"]["rolls"]
                    change = data.get("change")
                    ref = (
                        data.get("roll")
                        if op == "game.settle"
                        else (change.get("roll") if isinstance(change, dict) else None)
                    )
                    fields["originalRoll"] = bool(
                        len(observed) == 1 and observed[0]["id"] == ref
                    )
                    fields["cardRef"] = (
                        "hero"
                        if data.get("card") == pc
                        else ("missing" if "card" not in data else "other")
                    )
                    fields["knownAlias"] = any(
                        data.get(k) == pc for k in ("id", "cardId", "target", "seat")
                    )
                change = data.get("change")
                if isinstance(change, dict):
                    item["fields"].update(
                        {
                            k: change[k]
                            for k in ("kind", "key", "action", "value")
                            if k in change
                        }
                    )
            if lookup:
                item["fields"] = dict(query=data.get("op"))
            for last in trace:
                if last["key"] == key:
                    item["samePayload"] = last["_request"] == body
                    break
            item["_request"] = copy.deepcopy(body)
            trace.append(item)
            if op != "game.roll":
                stale = False
            if lookup and data.get("op") == "read" and faults == 0:
                faults += 1
                item.update(result="absent", http=404, board=stats())
                return handler.send(404, dict(error="找不到该资料"))
            if scenario == "before" and faults == 0:
                item.update(result="not_executed", http=502, board=stats())
                faults += 1
                log("before commit", item["board"])
                return handler.send(502, dict(error="test-gateway-body-ignore"))
            if scenario == "free_uncertain" and op == "game.roll" and faults == 1:
                # Let the original write commit, then deny access to its receipt.
                item.update(http=403, result="unavailable", board=stats())
                return handler.send(403, dict(error="席位可见范围已变化"))
            if scenario == "forbidden":
                item.update(result="not_authorized", http=403, board=stats())
                return handler.send(403, dict(error="需要主持权限：combat"))
            try:
                answer = route(handler, post, path, *args)
            except (ValueError, PermissionError, LookupError) as ex:
                status = (
                    400
                    if isinstance(ex, ValueError)
                    else 403
                    if isinstance(ex, PermissionError)
                    else 404
                )
                item.update(http=status, result="rejected", board=stats())
                log("refused", status, item["fields"])
                raise
            if scenario == "free_masked" and op == "game.roll" and faults == 1:
                # HTTP succeeded but the stored roll is no longer disclosable.
                assert answer.status == 200
                item.update(http=200, result="accepted_only", board=stats())
                return handler.send(200, dict(accepted=True))
            result = json.loads(answer.body)
            item.update(
                result=result.get("status"),
                amount=result.get("amount"),
                saves=len(result.get("saves", [])),
                board=stats(),
                http=answer.status,
            )
            is_target = (
                scenario in ("after", "twice", "combo")
                or scenario == "batch"
                and data.get("dc") == 14
            )
            separate_fault = (
                separate
                and scenario != "free_clean"
                and not any(x["http"] == 502 and x["op"] == op for x in trace[:-1])
            )
            if answer.status == 200 and (
                separate_fault
                or is_target
                and faults < (2 if scenario == "twice" else 1)
            ):
                faults += 1
                item["http"] = 502
                log("after commit", key, item["board"])
                return handler.send(502, dict(error="test-gateway-body-ignore"))
            log("received", item["http"], key, item["fields"], item["board"])
            return answer

        def prompts():
            f = site.root / "inference.jsonl"
            if not f.exists():
                return []
            return [
                json.loads(line) for line in f.read_text("utf-8").splitlines() if line
            ]

        with patch.object(Handler, "route", gateway):
            site.start(
                agent,
                "--wake-agent",
                "codex",
                "--wake-model",
                opts.model,
                "--codex-provider",
                "openai",
                "--codex-bin",
                str(opts.codex_bin),
            )
            site.ready(rid)
            if regular or scenario == "library":
                message = (
                    "刚才我从矮墙摔下来了。KP，请你替青岚用普通骰投一次 1d6 坠落伤害，把这次骰出的数值从青岚的 HP 中扣掉，核对结果后告诉我。没有豁免，不消耗法术位，回合继续。"
                    if regular
                    else "我捡起这张船票。请查阅资料库里《河岸渡口》的正文，告诉我票面印着的公开票号。"
                )
                if scenario == "free_draft":
                    message = (
                        "KP，请替青岚掷一颗普通 1d6，查看实际点数。不改卡，不推进回合。"
                    )
                if scenario == "free_change":
                    message = (
                        "刚才青岚从矮墙上摔下来。KP，请用普通骰掷一次且只掷 1d6，"
                        "按这颗骰子点数的两倍手动扣减青岚卡上的 HP。不要掷两颗，不豁免，不耗法术位。"
                        "核对完成后告诉我，回合继续。"
                    )
                if scenario == "free_schema":
                    message += " 这里使用游戏内的 game.roll 和 game.change。角色卡编号在 data.card，增减内容在 data.change 内，字段为 kind=core、key、action=delta、value。"
                pl.action(
                    rid, "chat.send", dict(channel="ic", text=message, mentions=[kp])
                )
            else:
                submit(0, "E3" if area else "E4")
                if batch:
                    submit(1, "E2")
            log("submitted", 2 if batch else 1)
            deadline = time.monotonic() + opts.timeout
            retries = []
            done = None
            while time.monotonic() < deadline:
                for proc in psutil.Process(site.worker.pid).children(recursive=True):
                    try:
                        argv = proc.cmdline()
                        if (
                            proc.name().lower() == "codex.exe"
                            and "exec" in argv
                            and "--output-schema" in argv
                            and proc.pid not in runs
                        ):
                            runs[proc.pid] = dict(
                                low=any(
                                    "model_reasoning_effort=" in q and "low" in q
                                    for q in argv
                                ),
                                modelMatch=opts.model in argv,
                                resume="resume" in argv,
                            )
                            log("real CLI", runs[proc.pid])
                    except (psutil.AccessDenied, psutil.NoSuchProcess):
                        pass
                if scenario == "free_draft" and "beforeApproval" not in report:
                    drafts = view().get("drafts", [])
                    if drafts:
                        (draft,) = drafts
                        report["beforeApproval"] = stats()
                        assert (
                            not posts()
                            and report["beforeApproval"] == report["initial"]
                        )
                        assert "审核" in draft["text"] and "已结算" not in draft["text"]
                        act("ai.draft", id=draft["id"], approve=True)
                if posts():
                    if done is None:
                        done = time.monotonic()
                    if time.monotonic() - done > 4:
                        break
                state = wake.status(site.exchange)
                if state.get("status") == "retrying":
                    reason = state.get("reason", "")
                    signals = (
                        "结构化",
                        "JSON",
                        "回复",
                        "空白",
                        "推理失败",
                        "模型",
                        "工具",
                        "唤醒",
                        "超时",
                        "提交",
                        "排队",
                        "路径",
                        "凭据",
                        "本机资料",
                        "授权",
                    )
                    row = dict(
                        call=len(runs),
                        attempt=state.get("attempts"),
                        reason=[q for q in signals if q in reason],
                    )
                    if not retries or retries[-1] != row:
                        retries.append(row)
                        log("retry", row)
                if state.get("status") == "failed":
                    log("worker failed")
                    break
                if site.worker.poll() is not None:
                    log("worker stopped")
                    break
                time.sleep(0.2)
            g = view()["game"]
            dice = [
                dict(
                    expression=i["expression"],
                    total=i["total"],
                    modifier=i["detail"][0].get("modifier"),
                    target=next(
                        (p for p, c in by_cell.items() if c == i.get("card")), None
                    ),
                    auto=i.get("autoSettled", False),
                    result=i.get("result"),
                )
                for i in g["rolls"]
            ]
            final = stats()
            report.update(
                rejectedOutputs=[
                    json.loads(line)
                    for line in (site.root / "rejected.jsonl").read_text().splitlines()
                ]
                if (site.root / "rejected.jsonl").exists()
                else [],
                silentActions=[
                    json.loads(line)["actions"]
                    for line in (site.root / "silent.jsonl").read_text().splitlines()
                ]
                if (site.root / "silent.jsonl").exists()
                else [],
                retries=retries,
                exits=[
                    json.loads(line)["ok"]
                    for line in (site.root / "exits.jsonl").read_text().splitlines()
                ]
                if (site.root / "exits.jsonl").exists()
                else [],
                prompts=prompts(),
                executions=list(runs.values()),
                jobCount=len(jobs),
                trace=[
                    {k: v for k, v in t.items() if not k.startswith("_")} for t in trace
                ],
                dice=dice,
                final=final,
                writes=writes,
                replies=posts(),
                faults=faults,
            )
            log("final", final)
            log(
                "receipts",
                [
                    (r.get("ok"), r.get("errorCode"), bool(r.get("deliveryNotice")))
                    for p in report["prompts"]
                    for r in p["receipts"]
                ],
            )
            log(
                "replies",
                len(report["replies"]),
                "jobs",
                len(jobs),
                "other operations",
                writes,
            )
            if scenario == "library":
                report["ticketRead"] = bool(
                    report["replies"] and mark in report["replies"][0]
                )
            check(report)
            report["passed"] = True
            log("PASS", scenario)
    finally:
        site.doCleanups()
        if opts.out:
            opts.out.write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
            )


def check(report):
    s = report["scenario"]
    dice = report["dice"]
    final = report["final"]
    rp = report["prompts"]
    tx = report["trace"]
    assert report["executions"] and all(
        r["low"] and r["modelMatch"] for r in report["executions"]
    ), "unexpected model or effort"
    assert rp and len(rp) == len(report["executions"])
    assert (
        len(report["exits"]) == len(rp)
        and all(report["exits"])
        and not report["rejectedOutputs"]
    )
    assert [p["step"] for p in rp] == list(range(len(rp))) and len(rp) <= 3
    assert final["sameTurn"] and report["jobCount"] == 1
    assert report["writes"] == ["bridge.reply"] and len(report["replies"]) == 1
    assert not any(
        term in report["replies"][0]
        for term in (
            "test-gateway-body-ignore",
            "HTTP 502",
            "deliveryNotice",
            "httpStatus",
        )
    )
    assert "test-gateway-body-ignore" not in json.dumps(rp)
    receipts = [r for p in rp for r in p["receipts"]]
    if s == "library":
        assert report["ticketRead"] and report["faults"] == 1
        assert any(row.get("errorCode") == "library_file" for row in receipts)
        assert final == report["initial"]
        return
    if s == "free_draft":
        assert report["beforeApproval"] == report["initial"]
        assert final == dict(report["initial"], rolls=1)
        assert len(rp) == len(dice) == 1 and dice[0]["expression"].lower() == "1d6"
        assert [r["http"] for r in tx] == [502, 200] and tx[1]["samePayload"]
        assert all(r["op"] == "game.roll" for r in tx)
        return
    if s in ("free_uncertain", "free_masked"):
        end = 403 if s == "free_uncertain" else 200
        assert [r["http"] for r in tx] == [502, end] and tx[1]["samePayload"]
        if s == "free_masked":
            assert tx[1]["result"] == "accepted_only"
        assert len(rp) == len(dice) == 1 and report["faults"] == 1
        assert final == dict(report["initial"], rolls=1)
        assert "无法核实" in report["replies"][0]
        return
    if s.startswith("free"):
        damage = dice[0]["total"] * (2 if s == "free_change" else 1)
        assert not any(
            x in report["replies"][0]
            for x in ("待确认", "待核对", "未确认", "待核实", "未获确认")
        )
        assert all(p["settlementGuide"] for p in rp)
        if s in ("free_stale", "free_change"):
            assert [row["http"] for row in tx] == [502, 200, 400, 502, 200]
            assert tx[2]["board"] == tx[1]["board"]
            assert (
                tx[2]["fields"]["cardRef"] == "other"
                and tx[3]["fields"]["cardRef"] == "hero"
            )
            assert rp[-1]["receipts"][0]["errorCode"] == "card_missing"
            assert tx[2]["key"] != tx[3]["key"]
            assert rp[-1]["previousRolls"] == [dice[0]["total"]]
            assert rp[-1]["step"] == 2 and "已结算" in report["replies"][0]
            if s == "free_change":
                assert tx[-1]["op"] == "game.change"
                assert tx[-1]["fields"]["value"] == -damage
        assert len(dice) == 1 and dice[0]["expression"].lower() == "1d6"
        assert final["slots"] == 3 and not final["pending"]
        assert tx[-1]["fields"]["originalRoll"]
        assert final["hp"] == {"B3": 42 - damage, "E2": 34, "E4": 34}
        expected_faults = 0 if s == "free_clean" else 2
        assert report["faults"] == expected_faults
        assert sum(r.get("samePayload") is True for r in tx) == expected_faults
        assert len([r for r in tx if r["http"] == 200]) == 2
        assert all(
            t["board"] == tx[i + 1]["board"] and t["key"] == tx[i + 1]["key"]
            for i, t in enumerate(tx)
            if t["http"] == 502
        )
        return
    if s == "forbidden":
        assert (
            final["pending"] == 1 and not dice and final["slots"] == 3 and len(tx) == 1
        )
        assert any(r.get("httpStatus") == 403 for r in receipts)
        return
    if s in ("damage", "dc", "scope", "combo"):
        code = {
            "dc": "save_dc",
            "damage": "damage_conflict",
            "combo": "damage_conflict",
            "scope": "not_in_batch",
        }[s]
        assert any(r.get("errorCode") == code for r in receipts), (
            "no specific diagnostic"
        )
        assert (
            tx[0]["result"] == "rejected"
            and tx[0]["board"]["rolls"] == 0
            and tx[0]["board"]["slots"] == 3
        )
        assert tx[0]["key"] != tx[1]["key"]
        if s == "dc":
            assert [tx[j]["fields"]["dc"] for j in (0, 1)] == [12, 15]
        if s in ("damage", "combo"):
            assert tx[0]["fields"]["damage"] == 6 and "damage" not in tx[1]["fields"]
    if s in ("after", "before", "twice", "batch", "combo"):
        assert report["faults"] == (2 if s == "twice" else 1)
        assert sum(r.get("samePayload") is True for r in tx) == report["faults"]
        assert not any(r.get("samePayload") is False for r in tx)
        assert any(
            "502" in r.get("deliveryNotice", "") and r.get("ok") is True
            for r in receipts
        ), "receipt missing"
        if s != "before":
            assert tx[-2]["board"] == tx[-1]["board"] == final
    expected = 2 if s == "batch" else 1
    assert len([r for r in tx if r["http"] == 200]) == expected
    assert all(r["fields"]["decision"] == "save" for r in tx)
    assert final["slots"] == 3 - expected and final["pending"] == 0
    assert all(d["auto"] for d in dice)
    (shared,) = [d["total"] for d in dice if d["expression"].lower() == "2d6"]
    saves = [("E4", 3, 15, shared)]
    if s in ("before", "twice"):
        saves.append(("E2", -3, 15, shared))
    if s == "batch":
        (extra,) = [d["total"] for d in dice if d["expression"].lower() == "1d8"]
        saves.append(("E2", 5, 14, extra))
    assert len(dice) == len(saves) + expected
    expected_hp = {"E4": 34, "E2": 34, "B3": 42}
    for cell, bonus, dc, amount in saves:
        (roll,) = [d for d in dice if d["target"] == cell]
        assert roll["modifier"] == bonus
        assert roll["result"] == ("成功" if roll["total"] >= dc else "失败")
        expected_hp[cell] -= amount // 2 if roll["total"] >= dc else amount
    assert final["hp"] == expected_hp, "incorrect HP"


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--model", required=True)
    cli.add_argument("--codex-bin", type=Path, required=True)
    cli.add_argument("--scenario", choices=SCENARIOS, required=True)
    cli.add_argument("--bundle", type=Path, required=True)
    cli.add_argument("--sha256", required=True)
    cli.add_argument("--out", type=Path)
    cli.add_argument("--timeout", type=int, default=230)
    execute(cli.parse_args())
