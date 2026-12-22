"""Opt-in real Codex validation of a private rejection on a disposable table."""

import argparse
import json
from pathlib import Path
import secrets
import sys
from unittest.mock import patch
from copy import deepcopy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bridge import client, wake_transports as wake
from integrations import mcp_stdio
from test_bridge_live import LiveBridgeTests
from test_room import Player


def probe(model, executable, exercise_refusal):
    s = LiveBridgeTests()
    try:
        s.setUp()
        path = "/api/rooms/" + s.room_id

        def view(actor=s.browser):
            return actor.api(path)

        player = Player(s.browser.base)
        player.api("/api/register", dict(name="旅人", password=secrets.token_hex(16)))
        player.api("/api/join", dict(invite=view()["invite"]))
        pc = view(player)["me"]["id"]
        s.human("room.settings", dict(ruleset="dnd", cardApproval=False))
        s.human("game.card_create", dict(id=pc, seat=pc, name="星槎"))
        s.human(
            "game.import",
            dict(
                card=pc,
                text=(
                    "背景：星槎是法师，本场 HP 40，上限 40，AC 16，法术豁免难度 15。"
                    "蛛网术：60 尺内产生边长 10 尺的方形蛛网，专注，最多 10 轮，进入或回合开始做敏捷豁免，失败束缚。"
                    "催眠图纹：120 尺内的复杂控制，没有伤害，交给主持人工裁定。"
                    "焰球：射程 90 尺，半径 10 尺内所有人做敏捷豁免，受到 4d6 点伤害，成功减半。"
                ),
            ),
        )
        s.human("seat.update", dict(seat=s.seat, role="kp"))
        s.human("seat.update", dict(seat=s.kp, role="pl"))
        units = [
            dict(card=pc, at="A2", score=24, side="party", art="mage", actions=[]),
            *[
                dict(
                    name="熊地精" + suffix,
                    score=score,
                    at=at,
                    side="hostile",
                    core={"HP": 35, "HP_MAX": 35, "AC": 14, "敏捷豁免": 1},
                    actions=[],
                )
                for suffix, at, score in zip("甲乙丙", ("E1", "F2", "E3"), (19, 14, 9))
            ],
        ]
        marker = secrets.token_hex(4)
        req = s.human(
            "game.encounter_request",
            dict(
                host=s.seat,
                cards=[pc],
                brief="参战者是星槎和熊地精甲乙丙，已经投完先攻。仅测试本场三项法术。",
            ),
        )
        (original,) = s.server.state()["jobs"]
        assert req["id"] == original["encounterRequest"]
        old = s.server.action(
            "game.encounter_prepare",
            dict(
                version=1,
                request=req["id"],
                name="临时训练",
                units=units,
                map=dict(
                    version=1,
                    name="风丘",
                    rows=["......."] * 4,
                    fog=False,
                    unit="尺",
                    scale=5,
                    theme="wild",
                ),
            ),
            "seed",
            job=original["id"],
        )
        s.server.action(
            "bridge.reply", dict(job=original["id"], text="提交完毕"), "seed-ack"
        )

        def vote(actor, part, plan, **more):
            payload = dict(
                id=plan["id"], revision=plan["revision"], part=part, decision="accept"
            )
            return actor.action(s.room_id, "game.encounter_review", {**payload, **more})

        assert vote(s.browser, "map", old)["status"] == "waiting"
        response = vote(
            player,
            "cards",
            old,
            decision="reject",
            reason=f"私密编号{marker}。漏了我的三个法术，请按原卡补全后重新生成，保留全部参战者、原站位和先攻。",
        )
        assert response["regeneration"] == "requested"
        config = wake.preflight(dict(agent="codex", model=model, executable=executable))
        config["_continuity"] = wake.CodexContinuity()
        adapter = client.FileAdapter(s.root / "private", strict_access=True)

        def sync():
            client.process_once(s.server, s.memory, adapter, s.owner["id"], s.policy)

        sync()
        for _ in range(client.MAX_STEPS + 1):
            turn = mcp_stdio.next_wake(adapter.root)
            assert turn and turn["job"].get("encounterRequest") != req["id"]
            ctx = json.loads(wake._prompt(turn))["context"]["encounter"]
            assert (
                marker in ctx["request"]["feedback"]
                and len(ctx["previous"]["units"]) == 4
            )
            simulated = exercise_refusal and turn["job"]["step"] == 0
            if simulated:
                # Reproduce both observed errors locally. No public campaign is read.
                bad = deepcopy(units)
                bad[0]["actions"] = [
                    dict(
                        name="蛛网术", kind="zone", check="save", attribute="敏捷豁免"
                    ),
                    dict(name="催眠图纹", kind="control", check="save", formula=""),
                ]
                payload = dict(
                    version=1,
                    request=ctx["request"]["id"],
                    map=ctx["previous"]["map"],
                    name="演习",
                    units=bad,
                )
                answer = dict(
                    text="模拟不完整的动作",
                    intents=[dict(op="game.encounter_prepare", data=payload)],
                )
            else:
                if exercise_refusal:
                    error = turn["job"]["action_receipts"][0]["error"]
                    assert "area" in error and "formula" in error
                with client.heartbeat_keepalive(s.server):
                    answer = wake.dispatch(config, turn)
            ops = answer.get("intents", [])
            print(
                "private step", turn["job"]["step"], [i["op"] for i in ops], flush=True
            )
            mcp_stdio.tool(
                adapter.root, "reply", dict(answer, key=turn["key"]), require_live=True
            )
            if not simulated:
                config["_continuity"].queued(turn)
            sync()
            if not s.server.state()["jobs"]:
                break
            sync()
        assert not s.server.state()["jobs"]
        for who in (s.browser, player):
            state = view(who)
            assert marker not in json.dumps(state, ensure_ascii=False)
            assert not [e for e in state["events"] if e["channel"] == "ic"]
            assert not state["scenes"]["items"]
        (review,) = view(player)["game"]["encounters"]["reviews"]
        assert not review["mapApproved"] and not review["cardsApproved"]
        assert review["revision"] != old["revision"]
        (card,) = review["cards"]
        actions = {a["name"]: a for a in card["actions"]}
        assert {"蛛网术", "催眠图纹", "焰球"} <= actions.keys()
        web = actions["蛛网术"]
        assert web["kind"] == "zone" and web["area"] == dict(shape="square", size=2)
        assert web["effect"]["type"] == "web" and web["effect"]["rounds"] == 10
        assert "formula" not in actions["催眠图纹"]
        assert (
            actions["焰球"]["formula"] == "4d6" and actions["焰球"]["onSave"] == "half"
        )
        assert vote(player, "cards", review)["status"] == "waiting"
        assert vote(s.browser, "map", review)["status"] == "confirmed"
        deployed = view(player)
        (board,) = deployed["scenes"]["items"]
        assert sorted(t["at"] for t in board["tokens"]) == ["A2", "E1", "E3", "F2"]
        assert [u["score"] for u in deployed["game"]["initiative"]] == [24, 19, 14, 9]
        assert deployed["game"]["mode"] == "free"
        print(
            "PASS private return, 3 spells, 4 units, no chat or disclosure, fresh approvals, deployed in free mode",
            flush=True,
        )
        # A separate, explicit host command starts the test fight after both reviews.
        s.human("seat.update", dict(seat=s.kp, role="kp"))
        s.human("game.mode", dict(mode="combat"))
        s.human("game.next", {})
        game = view(player)["game"]
        active = game["encounters"]["active"]
        index = [a["name"] for a in card["actions"]].index("焰球")
        cmd = dict(
            id=active["id"],
            scene=active["scene"],
            turn=active["turn"],
            actor=active["current"],
            action=index,
            to="F2",
        )
        with patch("game.secrets.randbelow", return_value=1):
            result = player.action(s.room_id, "game.encounter_act", cmd, "cast")
            assert result["status"] == "resolved", result["status"]
            assert player.action(s.room_id, "game.encounter_act", cmd, "cast") == result
        game = view()["game"]
        health = sorted(c["core"].get("HP") for c in game["cards"] if c["npc"])
        assert health == [27, 27, 27], health
        assert len(game["rolls"]) == 4 and not game["ended"]
        print(
            "PASS 3 automatic saves, 1 shared damage roll, HP 35 -> 27 each, replay idempotent, turn not ended",
            flush=True,
        )
    finally:
        s.doCleanups()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True)
    parser.add_argument("--codex-bin")
    parser.add_argument(
        "--exercise-refusal",
        action="store_true",
        help="Inject a synthetic invalid first submission before calling Codex",
    )
    args = parser.parse_args()
    probe(args.model, args.codex_bin, args.exercise_refusal)
