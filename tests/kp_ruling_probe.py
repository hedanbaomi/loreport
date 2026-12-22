"""Opt-in real Codex adjudication on a disposable localhost site and synthetic sheets."""

import argparse
import json
import os
from pathlib import Path
import sys
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import wake
from server import App
from storage import uid
from test_portable_bridge import PortableBridgeTests
from test_room import Player


def exercise(model, binary, scenario, output, *, expect_low=False):
    import psutil

    site = PortableBridgeTests()
    started = time.monotonic()
    jobs, steps, runs = {}, [], {}

    def log(*args):
        print(round(time.monotonic() - started, 2), *args, flush=True)

    try:
        site.setUp()
        site.env["CODEX_HOME"] = os.environ.get("CODEX_HOME") or str(
            Path.home() / ".codex"
        )
        rid, owner = site.a, site.owner
        url = "/api/rooms/" + rid

        def view():
            return owner.api(url)

        def act(op, **data):
            return owner.action(rid, op, data)

        pl = Player(site.origin)
        pl.api("/api/register", dict(name="旅人", password=uid()))
        pl.api("/api/join", {"invite": view()["invite"]})
        pc = pl.api(url)["me"]["id"]
        act("room.settings", ruleset="dnd")
        act("game.card_create", seat=pc, id=pc, name="青岚")
        act(
            "game.import",
            card=pc,
            text="HP: 42\nHP_MAX: 50\n法术攻击: +7\n法术DC: 15\n法术位: 3\n先攻: 6",
        )
        act(
            "game.change",
            card=pc,
            change=dict(
                kind="archive",
                key="法术",
                value="【今日准备】\n一环：寒潮、鸣雷、辉光\n【长休后可换入】\n一环：潮水、飞沙",
            ),
        )
        agent = owner.api("/api/agents", dict(name="临时主持", requestId=uid()))
        site.agent = "/api/agents/" + agent["id"]
        sid = owner.api(site.agent + "/room", dict(room=rid, role="kp"))["activeSeat"]
        first = dict(
            name="寒潮",
            origin="spell",
            kind="damage",
            check="manual",
            range=60,
            notes="单体法术。目标进行敏捷豁免，DC 15。失败受到 6 点寒冷伤害，成功减半。没有消耗。",
        )
        second = dict(
            name="鸣雷",
            origin="spell",
            kind="damage",
            check="manual",
            slot="bonus",
            range=60,
            notes="单体附赠动作。目标进行感知豁免，DC 14。失败受到 4 点雷鸣伤害，成功减半。没有消耗。",
        )
        if scenario == "manual":
            pl.action(rid, "game.encounter_auto", dict(enabled=False))
            first.update(
                check="save",
                manual=True,
                attribute="敏捷豁免",
                dc=15,
                onSave="half",
                advantage="advantage",
                adjustment="1d4",
                formula="2d6",
                notes="单体寒潮，敏捷豁免，DC 15。伤害 2d6，成功减半。该目标已确定有优势和额外 1d4。",
            )
        if scenario == "followup":
            pl.action(rid, "game.encounter_auto", dict(enabled=False))
            first.update(
                name="冰雾装置",
                origin="item",
                formula="2d6",
                notes="先启动的单体装置。敏捷豁免。DC 需询问使用人，与法术 DC 无关。伤害 2d6，成功减半。没有消耗。",
            )
            second.update(
                name="雷鸣装置",
                origin="item",
                notes="在冰雾结算后触发的附赠动作。感知豁免。DC 需询问使用人，与法术 DC 无关。失败受 4 点雷鸣伤害，成功减半。没有消耗。",
            )
        if scenario == "clarify":
            first.update(
                name="寒潮装置",
                origin="item",
                notes="单体装置。目标进行敏捷豁免。DC 由持有人在使用时另行宣布，和法术 DC 无关。失败造成固定 6 点伤害，成功减半。无资源消耗。",
            )
        if scenario == "area":
            first.update(
                name="炽焰",
                formula="2d6",
                notes="以指定格为中心，半径一格，范围包含中心格与八个相邻格。范围内每个单位分别进行敏捷豁免，DC 15。全部目标共用一次 2d6 火焰伤害，成功减半向下取整，失败全额。没有消耗。",
            )
        units = [
            dict(card=pc, score=20, at="B3", side="party", actions=[first, second]),
            dict(
                name="守卫",
                score=10,
                at="E2",
                side="hostile",
                core={"HP": 34, "HP_MAX": 34, "敏捷豁免": -3, "感知豁免": 5, "AC": 12},
                actions=[],
            ),
            dict(
                name="守卫",
                score=9,
                at="E4",
                side="hostile",
                core={"HP": 34, "HP_MAX": 34, "敏捷豁免": 3, "感知豁免": -4, "AC": 13},
                actions=[],
            ),
        ]
        draft = act(
            "game.encounter_prepare",
            version=1,
            name="庭院演练",
            map=dict(
                version=1,
                name="庭院",
                rows=["......."] * 5,
                scale=5,
                unit="尺",
                fog=False,
            ),
            units=units,
        )
        act("game.encounter_confirm", id=draft["id"], revision=draft["revision"])
        act("game.mode", mode="combat")
        act("game.next")
        initial = view()
        board = initial["scenes"]["items"][0]
        tokens = {t["at"]: t for t in board["tokens"]}
        links = {u["id"]: u["card"] for u in initial["game"]["initiative"]}
        by_cell = {pos: links[t["initiative"]] for pos, t in tokens.items()}
        active = initial["game"]["encounters"]["active"]
        base = dict(
            id=active["id"],
            scene=active["scene"],
            turn=active["turn"],
            actor=tokens["B3"]["id"],
        )
        original = App.action
        get_jobs = App.jobs

        def observe(app, con, state, seat, body, *args, **kwargs):
            relevant = (
                state["id"] == rid
                and seat["id"] == sid
                and body.get("op") not in ("bridge.status", "bridge.sync")
            )
            try:
                receipt = original(app, con, state, seat, body, *args, **kwargs)
            except Exception as error:
                if relevant:
                    log(
                        "rejected",
                        body["op"],
                        type(error).__name__,
                        str(error)[:105],
                        str(body.get("data"))[:320],
                    )
                raise
            if relevant:
                data = body.get("data") or {}
                if body["op"].startswith("bridge."):
                    data = {
                        k: str(v)[:300]
                        for k, v in data.items()
                        if k in ("job", "text", "reason", "stage")
                    }
                item = dict(op=body["op"], data=data, job=body.get("job"), ok=True)
                if body["op"] == "game.encounter_rule" and isinstance(receipt, dict):
                    item["receipt"] = receipt
                steps.append(item)
                log(item["op"], json.dumps(data, ensure_ascii=False)[:405])
            return receipt

        def watch(app, con, state, seat, *args, **kwargs):
            rows = get_jobs(app, con, state, seat, *args, **kwargs)
            if state["id"] == rid and seat["id"] == sid:
                for row in rows:
                    if row["id"] not in jobs:
                        events = [*row.get("hostBatch", []), row["event"]]
                        jobs[row["id"]] = [
                            e.get("encounterRuling", e.get("id")) for e in events
                        ]
                        log("batch", len(jobs), jobs[row["id"]])
            return rows

        def post(index, pos):
            key = uid()
            req = dict(base, action=index, to=pos)
            if pos in tokens:
                req["target"] = tokens[pos]["id"]
            res = pl.action(rid, "game.encounter_act", req, key=key)
            assert res == pl.action(rid, "game.encounter_act", req, key=key)
            assert res["status"] == "manual", res
            log("submitted twice with one id", index, pos, res["request"])
            return res["request"]

        def posts():
            return [
                e["text"]
                for e in view()["events"]
                if e["seat"] == sid and e["channel"] == "ic"
            ]

        def poll():
            live = False
            for proc in psutil.Process(site.worker.pid).children(recursive=True):
                try:
                    args = proc.cmdline()
                    if (
                        proc.name().lower() == "codex.exe"
                        and "exec" in args
                        and "--output-schema" in args
                        and model in args
                    ):
                        if proc.pid not in runs:
                            runs[proc.pid] = dict(
                                model=model,
                                resume="resume" in args,
                                low=any(
                                    "model_reasoning_effort=" in x and "low" in x
                                    for x in args
                                ),
                            )
                            log("exec", runs[proc.pid])
                        live = True
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
            return live

        def wait_for(predicate, seconds=250):
            end = time.monotonic() + seconds
            while time.monotonic() < end:
                live = poll()
                if predicate(live):
                    return
                if wake.status(site.exchange).get("status") == "failed":
                    raise AssertionError("real Codex bridge reported failure")
                time.sleep(0.18)
            raise AssertionError(
                ("timeout", wake.status(site.exchange).get("status"), len(posts()))
            )

        with patch.object(App, "action", observe), patch.object(App, "jobs", watch):
            extra = ["--codex-bin", binary] if binary else []
            site.start(
                agent,
                "--wake-agent",
                "codex",
                "--wake-model",
                model,
                "--codex-provider",
                "openai",
                *extra,
            )
            site.ready(rid)
            log("downloaded bridge ready", model, scenario)
            requests = [post(0, "E3" if scenario == "area" else "E4")]
            if scenario in ("batch", "manual", "followup"):
                requests.append(post(1, "E2"))
            if scenario == "followup":
                wait_for(lambda _: len(posts()) == 1)
                before = view()["game"]
                assert len(before["encounters"]["active"]["pending"]) == 2
                assert not before["rolls"]
                answer = pl.action(
                    rid,
                    "chat.send",
                    dict(
                        channel="ic",
                        text="冰雾 DC 15，雷鸣 DC 14，按顺序处理。",
                        mentions=[sid],
                    ),
                )
                requests.append(answer["id"])
            if scenario in ("manual", "followup"):
                wait_for(lambda _: len(posts()) == (2 if scenario == "followup" else 1))
                (die,) = pl.api(url)["game"]["encounters"]["rollRequests"]
                assert die["kind"] == "damage"
                (saved,) = view()["game"]["rolls"]
                assert scenario == "followup" or (
                    len(saved["detail"][0]["values"]) == 2
                    and saved["detail"][1]["dice"] == "1d4"
                )
                log("NPC save complete, waiting on the player's own damage click")
                click = dict(id=die["id"])
                key = uid()
                reply = pl.action(rid, "game.encounter_roll", click, key=key)
                assert reply == pl.action(rid, "game.encounter_roll", click, key=key)
            if scenario == "clarify":
                wait_for(lambda _: len(posts()) == 1)
                before = view()["game"]
                assert (
                    len(before["encounters"]["active"]["pending"]) == 1
                    and not before["rolls"]
                )
                log("awaiting missing DC; empty dice log confirmed")
                line = pl.action(
                    rid,
                    "chat.send",
                    dict(
                        channel="ic",
                        text="刚才的寒潮装置 DC 是 17，按这个处理。",
                        mentions=[sid],
                    ),
                )
                requests.append(line["id"])
            if scenario == "during":
                wait_for(lambda active: active and not posts(), 65)
                requests.append(post(1, "E2"))
                assert not posts()
            count = (
                3
                if scenario == "followup"
                else (2 if scenario in ("during", "clarify", "manual") else 1)
            )
            wait_for(lambda _: len(posts()) >= count)
            time.sleep(3)
            final = view()["game"]
            hp = {
                at: next(c["core"]["HP"] for c in final["cards"] if c["id"] == cid)
                for at, cid in by_cell.items()
            }
            rolls = [
                {
                    k: r[k]
                    for k in (
                        "card",
                        "expression",
                        "system",
                        "total",
                        "detail",
                        "target",
                        "result",
                        "label",
                        "seat",
                        "autoSettled",
                    )
                    if k in r
                }
                for r in final["rolls"]
            ]
            pending = final["encounters"]["active"]["pending"]
            report = dict(
                requests=requests,
                jobs=jobs,
                steps=steps,
                replies=posts(),
                rolls=rolls,
                hp=hp,
                byCell=by_cell,
                pending=pending,
                used=final["encounters"]["active"]["actors"][0]["used"],
                runs=list(runs.values()),
                sameTurn=not final["ended"]
                and final["current"] == initial["game"]["current"]
                and final["round"] == 1,
            )
            if output:
                output.write_text(
                    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf8"
                )
            log(
                "final",
                dict(
                    hp=hp,
                    rolls=[
                        (r["expression"], r["total"], r.get("target")) for r in rolls
                    ],
                    pending=[p.get("name") for p in pending],
                    sameTurn=report["sameTurn"],
                    runs=len(runs),
                ),
            )
            assert runs and report["sameTurn"] and not pending
            if expect_low:
                assert all(r["low"] for r in runs.values()), (
                    "configured model effort changed"
                )
            received = [q for items in jobs.values() for q in items]
            continuation = [requests[1]] if scenario in ("manual", "followup") else []
            assert received == requests + continuation
            assert len(posts()) == len(jobs) == count
            assert all(
                r["seat"] == (sid if r["system"] == "dnd" else pc) for r in rolls
            )
            saves = [("E4", 3, 17 if scenario == "clarify" else 15, 6)]
            damage = []
            if scenario == "area":
                damage = [r["total"] for r in rolls if r["expression"].lower() == "2d6"]
                assert len(damage) == 1, damage
                saves = [("E4", 3, 15, damage[0]), ("E2", -3, 15, damage[0])]
            elif scenario in ("manual", "followup"):
                damage = [r["total"] for r in rolls if r["expression"].lower() == "2d6"]
                assert len(damage) == 1
                saves = [("E4", 3, 15, damage[0]), ("E2", 5, 14, 4)]
            elif scenario in ("batch", "during"):
                saves.append(("E2", 5, 14, 4))
            assert len(rolls) == len(saves) + len(damage)
            expected = {"E2": 34, "E4": 34, "B3": 42}
            for pos, modifier, dc, amount in saves:
                (roll,) = [r for r in rolls if r.get("card") == by_cell[pos]]
                assert roll["autoSettled"] and roll["detail"][0]["modifier"] == modifier
                (rule,) = [
                    s
                    for s in steps
                    if s["op"] == "game.encounter_rule"
                    and s["data"].get("decision") == "save"
                    and s["data"].get("dc") == dc
                ]
                if scenario in ("manual", "followup") and pos == "E4":
                    assert rule["receipt"]["status"] == "waiting"
                else:
                    assert rule["receipt"]["status"] in ("resolved", "miss")
                assert roll["result"] == ("成功" if roll["total"] >= dc else "失败")
                expected[pos] -= amount // 2 if roll["total"] >= dc else amount
            assert hp == expected, (hp, expected)
            assert all(r.get("autoSettled") for r in rolls)
            assert not any(
                i["op"]
                in (
                    "game.roll",
                    "game.change",
                    "game.settle",
                    "game.next",
                    "game.end_turn",
                )
                for i in steps
            )
            assert len([i for i in steps if i["op"] == "game.encounter_rule"]) == (
                2 if scenario in ("batch", "during", "manual", "followup") else 1
            )
            log("PASS", scenario, model)
    finally:
        site.doCleanups()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--model", required=True)
    p.add_argument("--codex-bin")
    p.add_argument(
        "--scenario",
        choices=["single", "batch", "during", "area", "clarify", "manual", "followup"],
        required=True,
    )
    p.add_argument("--out", type=Path)
    p.add_argument(
        "--expect-low",
        action="store_true",
        help="Verify that a low-effort Codex launcher is in use",
    )
    args = p.parse_args()
    exercise(
        args.model, args.codex_bin, args.scenario, args.out, expect_low=args.expect_low
    )
