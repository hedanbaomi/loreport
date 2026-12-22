"""Card declarations, owner-only options and ordered GM handoffs on localhost."""

import json
import unittest
from unittest.mock import patch

import battle_catalog
import scheduler
import test_encounters as fixtures
from bridge import client, deepseek_qq, turn_context, wake_transports

ACT = "game.encounter_act"
RULE = "game.encounter_rule"


def sheet():
    return {
        "法术": (
            "【戏法 6】\n学者：星弓、云针、光芒、霜线\n炼金师：修补、回响\n"
            "【今日准备 · 12】\n一环：晨雾、薄冰、屏障、云幕、晨露、骤雨\n"
            "二环：夜曲、繁星、余烬、低语、流沙、幻色◆\n"
            "【炼金师每日准备 5】\n一环：冰塔、换形、虫群、空泡、羽衣\n"
            "【仪式】\n准备仪式前确认，仪式甲、仪式乙\n"
            "【长休后可换入】\n一环：烈焰、冷霜\n【反应与专注】\n"
            "晨雾、屏障、云幕、骤雨、羽衣和烈焰争用同一个反应。"
        ),
        "能力": (
            "移形每日 2 次，附赠动作移动。不能在同轮再次使用。\n"
            "预兆每日 2 次，使用反应重投。\n"
            "凝滞每日 3 次，使用动作，命中后对方不能反应。\n"
            "余辉，最多维持三盏灯。\n"
            "歇息每日 1 次，完成短休后恢复使用次数。\n"
            "【被动】\n流水：使用动作时获得护甲。"
        ),
        "背景": "【反应】\n无关秘密",
        "战棋动作": '[{"name":"不能直接执行原始JSON"}]',
    }


class Catalog(unittest.TestCase):
    def test_old_template_supplements_timing_and_omissions(self):
        known = [{"name": x} for x in ["星弓", "夜曲", "幻色", "低语"]]
        extra = battle_catalog.card_actions({"archive": sheet()}, known)
        self.assertEqual(len(extra), 23, [a["name"] for a in extra])
        by_name = {a["name"]: a for a in extra}
        self.assertEqual(len(by_name), len(extra))
        self.assertEqual(
            {n for n, a in by_name.items() if a["slot"] == "reaction"},
            {"晨雾", "屏障", "云幕", "骤雨", "羽衣", "预兆"},
        )
        self.assertEqual(by_name["移形"]["slot"], "bonus")
        self.assertEqual(by_name["凝滞"]["slot"], "action")
        self.assertIn(
            "专注", battle_catalog.card_actions({"archive": sheet()}, [])[17]["notes"]
        )
        self.assertTrue(
            all(
                a["manual"] and a["check"] == "manual" and "formula" not in a
                for a in extra
            )
        )
        self.assertFalse(
            set(by_name) & {"烈焰", "冷霜", "流水", "歇息", "星弓", "无关秘密"}
        )

    def test_explicit_timing_overrides_generic_section_and_duplicates(self):
        archive = {
            "法术": "一环：屏障（反应）、飞弹、云行（附赠动作）、回闪",
            "动作": "格挡：反应，受到攻击时减伤。",
            "反应": "回闪",
        }
        self.assertEqual(
            {
                a["name"]: a["slot"]
                for a in battle_catalog.card_actions({"archive": archive}, [])
            },
            {
                "屏障": "reaction",
                "飞弹": "action",
                "云行": "bonus",
                "格挡": "reaction",
                "回闪": "reaction",
            },
        )

    def test_timing_row_and_nested_levels_preserve_availability(self):
        archive = {
            "法术": (
                "【已准备】\n一环：护盾术、魔法飞弹\n反应：护盾术、未准备术\n"
                "【长休后换入】\n【二环】隐形术\n【三环】飞行术、反制术\n"
                "【第二职业每日准备】\n【一环】治疗术"
            )
        }
        actions = battle_catalog.card_actions({"archive": archive}, [])
        self.assertEqual(
            {a["name"]: a["slot"] for a in actions},
            {"护盾术": "reaction", "魔法飞弹": "action", "治疗术": "action"},
        )

    def test_other_formats_and_limit(self):
        card = {
            "archive": {
                "Spells": "## Cantrips\nSilver Thread\n## Prepared\nSleet, FROST\n## Rituals\nAsh, Flame",
                "Reactions": "Parry: reaction to a melee hit",
                "武器": "旧式手枪｜近距离 1d10，弹药不足",
                "职业特性": "应急修补：使用一个动作修补目标。\n知识：擅长急救。",
                "法术书": "备选甲、备选乙",
            }
        }
        result = {
            a["name"]: a for a in battle_catalog.card_actions(card, [{"name": "Frost"}])
        }
        self.assertEqual(
            set(result), {"Silver Thread", "Sleet", "Parry", "旧式手枪", "应急修补"}
        )
        self.assertEqual(result["Parry"]["slot"], "reaction")
        self.assertEqual(result["旧式手枪"]["origin"], "weapon")
        self.assertNotIn("formula", result["旧式手枪"])
        large = {"archive": {"法术": "、".join(f"术{i}" for i in range(100))}}
        self.assertEqual(len(battle_catalog.card_actions(large, [])), 80)


class Declarations(unittest.TestCase):
    human = fixtures.Encounters.human
    view = fixtures.Encounters.view
    start = fixtures.Encounters.start
    rejected = fixtures.Encounters.rejected
    command = fixtures.Encounters.command
    play = fixtures.Encounters.play

    def setUp(self):
        fixtures.Encounters.setUp(self)
        for key in ("法术", "能力"):
            self.field(key, sheet()[key])
        self.cmd["units"][0]["actions"].extend(
            [
                dict(
                    name="寒潮",
                    kind="damage",
                    check="manual",
                    formula="8d6",
                    range=15,
                    resource="魔力",
                    cost=1,
                    notes="敏捷豁免，成功减半",
                ),
                dict(name="卸力", kind="control", check="manual", slot="reaction"),
            ]
        )

    def field(self, key, value):
        self.human(
            "game.change",
            dict(card=self.pc, change=dict(kind="archive", key=key, value=value)),
        )

    def option(self, name):
        data = self.command()
        data.pop("action")
        return dict(data, cardAction=name, to="D2")

    def active(self, player=None):
        return self.view(player)["game"]["encounters"]["active"]

    def resolve(self, reply, decision="cancel"):
        self.human(
            RULE,
            dict(id=self.active()["id"], request=reply["request"], decision=decision),
        )

    def test_private_manual_target_costs_no_stats_and_undo(self):
        self.start()
        (own,) = self.active(self.pl)["actors"]
        self.assertIn("繁星", {a["name"] for a in own["cardActions"]})
        self.assertNotIn("cardActions", self.active()["actors"][0])
        self.assertNotIn("pending", self.active(self.pl))
        self.assertFalse(
            self.server.state()["view"]["game"]
            .get("encounters", {})
            .get("active", {})
            .get("actors")
        )
        data = self.option("繁星")
        self.rejected(403, self.browser, ACT, data)
        for change in [
            dict(action=0),
            dict(formula="8d6"),
            dict(cardAction="星弓"),
            dict(cardAction="烈焰"),
            dict(cardAction="不存在"),
            dict(to="A3"),
        ]:
            self.rejected(400, self.pl, ACT, dict(data, **change))
        before = self.view()["game"]
        reply = self.play(data, "declare-one")
        self.assertEqual(self.play(data, "declare-one"), reply)
        self.assertEqual(reply["status"], "manual")
        self.rejected(400, self.pl, ACT, data)
        (ruling,) = self.active()["pending"]
        self.assertEqual((ruling["name"], ruling["target"]), ("繁星", data["target"]))
        self.assertEqual(self.active(self.pl)["actors"][0]["used"], ["action"])
        self.resolve(reply)
        self.assertFalse(self.active(self.pl)["actors"][0]["used"])
        for key in ("cards", "rolls", "current", "ended"):
            self.assertEqual(before[key], self.view()["game"][key])
        self.field("能力", "【动作】\n其他选项")
        self.assertNotIn("cardActions", self.active(self.pl)["actors"][0])
        self.rejected(400, self.pl, ACT, data)

    def test_spells_and_features_may_use_a_legal_square(self):
        self.start()
        before = self.view()["game"]
        data = self.command(4)
        data.pop("target")
        for spot in ("Q23", "E2"):
            self.rejected(400, self.pl, ACT, dict(data, to=spot))
        self.rejected(400, self.pl, ACT, dict(data, to="B2", action=0))
        reply = self.play(dict(data, to="B2"))
        (pending,) = self.active()["pending"]
        self.assertEqual((pending["to"], pending["name"]), ("B2", "寒潮"))
        self.assertNotIn("target", pending)
        self.assertIn("豁免", pending["notes"])
        self.assertEqual(pending["rule"]["formula"], "8d6")
        bonus = self.option("移形")
        bonus.pop("target")
        self.assertEqual(self.play(dict(bonus, to="C2"))["status"], "manual")
        self.assertEqual(self.active(self.pl)["actors"][0]["used"], ["action", "bonus"])
        self.resolve(reply)
        for field in ("cards", "rolls", "current", "ended"):
            self.assertEqual(before[field], self.view()["game"][field])

    def test_reactions_require_a_live_response_window(self):
        self.start()
        for data in [self.command(5), self.option("屏障")]:
            self.rejected(400, self.pl, ACT, data)
        self.human("game.reaction", dict(seat=self.pc, reason="受击"))
        response = self.option("屏障")
        self.resolve(self.play(response))
        self.assertEqual(self.play(self.command(5))["status"], "manual")
        self.rejected(400, self.pl, ACT, response)
        self.human("game.reaction", {"complete": True})
        self.rejected(400, self.pl, ACT, response)
        self.assertFalse(self.view()["game"]["rolls"])

    def auto_kp(self):
        self.human("seat.update", dict(seat=self.seat, role="kp", wake="host"))
        self.start()
        self.assertFalse(self.server.state()["jobs"])

    def test_one_private_cue_per_action_with_no_duplicate_roll(self):
        self.auto_kp()
        with patch.object(scheduler, "HOST_PAUSE", 0):
            data = self.command(4)
            result = self.play(data, "cold-burst")
            self.assertEqual(self.play(data, "cold-burst"), result)
        state = self.server.state()
        (job,) = state["jobs"]
        self.assertEqual(job["combatHost"], "ruling")
        self.assertEqual(job["event"]["encounterRuling"], result["request"])
        self.assertNotIn("combatRoll", job["event"])
        self.assertNotIn("knowers", job["event"])
        self.assertNotIn("寒潮", job["text"])
        self.assertNotIn("encounterRuling", str(self.view(self.pl)["events"]))
        ctx = {"job": job, "context": {"snapshot": state["view"]}}
        self.assertIsNone(deepseek_qq.public_material(ctx))
        without_history = {"snapshot": {**state["view"], "events": []}}
        with self.assertRaises(ValueError):
            turn_context.validate_memory(
                job, without_history, {"facts": [{"event": job["event"]["id"]}]}
            )
        prompt = json.loads(wake_transports._prompt(ctx))
        self.assertEqual(prompt["job"]["event"]["encounterRuling"], result["request"])
        (pending,) = prompt["context"]["encounter"]["active"]["pending"]
        self.assertEqual(pending["name"], "寒潮")
        self.assertEqual(pending["target"], data["target"])
        self.assertIn("NPC", prompt["context"]["combatGuide"])
        with self.assertRaises(client.HTTPFailure):
            self.server.action("game.next", {}, "deny-advance", job=job["id"])
        self.server.action(
            "game.roll", {"expression": "1d20+3"}, "save-one", job=job["id"]
        )
        self.server.action(
            RULE,
            dict(id=data["id"], request=result["request"], decision="resolved"),
            "done-one",
            job=job["id"],
        )
        self.server.action(
            "bridge.reply", dict(job=job["id"], text="豁免已核对"), "say-one"
        )
        self.assertFalse(self.server.state()["jobs"])
        self.assertFalse(self.active()["pending"])
        game = self.view()["game"]
        self.assertEqual(len(game["rolls"]), 1)
        self.assertFalse(game["ended"])

    def test_kp_uses_the_target_npc_card_for_the_save_with_duplicate_names(self):
        first = self.cmd["units"][1]
        first["core"]["敏捷豁免"] = -3
        self.cmd["units"].append(
            dict(first, at="D3", score=9, core={**first["core"], "敏捷豁免": 3})
        )
        self.auto_kp()
        hero, _, target = self.view()["scenes"]["items"][0]["tokens"]
        self.assertEqual(target["at"], "D3")
        active = self.active()
        with patch.object(scheduler, "HOST_PAUSE", 0):
            self.play(
                dict(
                    id=active["id"],
                    scene=active["scene"],
                    turn=active["turn"],
                    actor=hero["id"],
                    target=target["id"],
                    to="D3",
                    action=4,
                )
            )
        state = self.server.state()
        (job,) = state["jobs"]
        ctx = {"job": job, "context": {"snapshot": state["view"]}}
        for prompt in (
            json.loads(wake_transports._prompt(ctx)),
            turn_context.project(ctx, {"history": 0}),
        ):
            board = prompt["context"]["encounter"]["active"]
            self.assertEqual(len(set(board["npcCards"].values())), 2)
            card = board["npcCards"][board["pending"][0]["target"]]
            self.assertEqual(
                next(
                    c["core"]["敏捷豁免"]
                    for c in state["view"]["game"]["cards"]
                    if c["id"] == card
                ),
                3,
            )
        with patch("game.secrets.randbelow", return_value=9):
            roll = self.server.action(
                "game.roll",
                dict(
                    system="dnd",
                    expression="1d20",
                    card=card,
                    attribute="敏捷豁免",
                    attributeMode="modifier",
                    target=15,
                ),
                "npc-save",
                job=job["id"],
            )
        (public,) = self.view()["game"]["rolls"]
        self.assertEqual((roll["total"], public["detail"][0]["modifier"]), (13, 3))
        self.assertFalse(self.view()["game"]["ended"])

    def test_new_message_and_cancel_preserve_surviving_input(self):
        self.auto_kp()
        with patch.object(scheduler, "HOST_PAUSE", 30):
            result = self.play(self.option("繁星"))
            self.pl.action(
                self.room_id,
                "chat.send",
                dict(channel="ic", text="只选北边", mentions=[self.seat]),
            )
        (job,) = self.server.state()["jobs"]
        self.assertEqual(job["text"], "只选北边")
        self.assertEqual(job["hostBatch"][0]["encounterRuling"], result["request"])
        self.resolve(result)
        (new,) = self.server.state()["jobs"]
        self.assertNotEqual(job["id"], new["id"])
        self.assertEqual(new["text"], "只选北边")
        self.assertFalse(new["hostBatch"])
        self.assertFalse(self.active()["pending"])
        with self.assertRaises(client.HTTPFailure):
            self.server.action(
                "game.roll", {"expression": "1d20"}, "old", job=job["id"]
            )

    def test_private_dice_and_canceled_requests_do_not_wake(self):
        self.auto_kp()
        with patch.object(scheduler, "HOST_PAUSE", 30):
            result = self.play(self.option("繁星"))
            self.resolve(result)
        self.pl.action(
            self.room_id, "game.roll", dict(expression="1d20", visibility="self_gm")
        )
        self.assertFalse(self.server.state()["jobs"])

    def test_later_ruling_waits_for_its_own_batch(self):
        self.auto_kp()
        with patch.object(scheduler, "HOST_PAUSE", 0):
            first = self.play(self.option("繁星"))
            (job,) = self.server.state()["jobs"]
            second = self.play(self.option("移形"))
        state = self.server.state()
        self.assertEqual([j["id"] for j in state["jobs"]], [job["id"]])
        ctx = {"job": job, "context": {"snapshot": state["view"]}}
        for prompt in (
            json.loads(wake_transports._prompt(ctx)),
            turn_context.project(ctx, {"history": 0}),
        ):
            (pending,) = prompt["context"]["encounter"]["active"]["pending"]
            self.assertEqual(pending["id"], first["request"])
        wrong = dict(
            id=self.active()["id"], request=second["request"], decision="resolved"
        )
        with self.assertRaises(client.HTTPFailure) as failure:
            self.server.action(RULE, wrong, "too-early", job=job["id"])
        self.assertEqual(failure.exception.status, 403)
        self.server.action(
            RULE, dict(wrong, request=first["request"]), "one", job=job["id"]
        )
        self.server.action(
            "bridge.reply", dict(job=job["id"], text="第一项已确认"), "finish"
        )
        (nxt,) = self.server.state()["jobs"]
        self.assertEqual(nxt["event"]["encounterRuling"], second["request"])

    def test_canceled_after_roll_does_not_repeat_or_lose_the_batch(self):
        self.auto_kp()
        with patch.object(scheduler, "HOST_PAUSE", 30):
            first = self.play(self.option("繁星"))
            second = self.play(self.option("移形"))
            self.pl.action(
                self.room_id,
                "chat.send",
                dict(channel="ic", text="只选北边", mentions=[self.seat]),
            )
        state = self.server.state()
        (job,) = state["jobs"]
        ctx = {"job": job, "context": {"snapshot": state["view"]}}
        public = deepseek_qq.public_material(ctx)
        self.assertFalse(public["job"]["hostBatch"])
        self.assertEqual(public["job"]["text"], "只选北边")
        for request in (first, second):
            self.assertNotIn(request["request"], str(public))
        self.server.action(
            "game.roll", {"expression": "1d20+3"}, "save-first", job=job["id"]
        )
        self.resolve(first)
        state = self.server.state()
        (live,) = state["jobs"]
        self.assertEqual((live["id"], live["text"]), (job["id"], "只选北边"))
        turn = {"job": live, "context": {"snapshot": state["view"]}}
        (pending,) = json.loads(wake_transports._prompt(turn))["context"]["encounter"][
            "active"
        ]["pending"]
        self.assertEqual(pending["id"], second["request"])
        self.assertEqual(len(self.view()["game"]["rolls"]), 1)
        self.server.action(
            RULE,
            dict(
                id=self.active()["id"], request=second["request"], decision="resolved"
            ),
            "done-other",
            job=live["id"],
        )
        self.server.action(
            "bridge.reply", dict(job=live["id"], text="其余已确认"), "finish"
        )
        self.assertFalse(self.server.state()["jobs"])
