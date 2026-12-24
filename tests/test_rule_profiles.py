"""Server contract, deterministic dice and legacy compatibility in isolated rooms."""
import copy
import unittest
from unittest.mock import patch

import game
import room
import rule_profiles as rules


class RuleProfiles(unittest.TestCase):
    def setUp(self):
        self.pl = dict(id="p", name="水手", kind="human", role="pl")
        self.kp = dict(id="k", name="船长", kind="ai", role="kp")
        self.events = []
        self.table("dnd5r")

    def table(self, profile, custom=None):
        config = room._select_rules(dict(ruleProfile=profile, customRules=custom))
        self.room = dict(settings=config, seats={"p": self.pl, "k": self.kp})
        self.g = game._state(self.room)
        self.g["cards"]["p"] = dict(id="p", seat="p", core={"STR": 15, "敏捷": 16, "侦查": 62, "潜行": 3})
        self.g["cards"]["n"] = dict(id="n", npc=True, core={"潜行": 5})

    def apply(self, op, data, seat=None):
        return game.apply(self.room, seat or self.pl, "game." + op, data,
                          lambda text, audience=None: self.events.append((text, audience)))

    def request(self, cid, **kwargs):
        guide = rules.guide(self.room)
        check = next(c for c in guide["checks"] if c["id"] == cid)
        return dict(ruleCheck=cid, system=check["system"], expression=check["expression"],
                    ruleRevision=guide["revision"], **kwargs)

    def roll(self, cid, values, **kwargs):
        # D20 / generic faces are one-based. CoC uses units then tens, both zero-based.
        def next_die(sides):
            value = next(dice)
            self.assertIn(value, range(sides))
            return value

        dice = iter(values)
        with patch.object(game.secrets, "randbelow", side_effect=next_die):
            result = self.apply("roll", self.request(cid, **kwargs))
        self.assertIsNone(next(dice, None))
        return result

    def test_aliases_and_legacy_tables_remain_stable(self):
        for alias, code, family in [("D&D 5R", "dnd5r", "dnd"), ("DND3.5E", "dnd3r", "dnd"),
                                    ("CoC 6版", "coc6", "coc"), ("PF2", "pf2e", "custom"),
                                    ("Fate Core", "fate", "custom"), ("Dungeon World", "pbta", "custom")]:
            with self.subTest(alias=alias):
                settings = room._select_rules({"ruleset": alias})
                self.assertEqual((settings["ruleset"], settings["ruleProfile"]), (family, code))
                self.assertEqual(room.resolve_ruleset(alias), family)
                self.assertEqual(room._select_rules({"ruleset": family}, dict(settings=settings)), settings)
        with self.assertRaises(rules.RuleError):
            room._select_rules(dict(ruleProfile="dnd5r", ruleset="coc"))
        with self.assertRaises(rules.RuleError):
            room._select_rules(dict(ruleProfile="dnd3r", ruleset="dnd5r"))
        for family, profile in rules.DEFAULT.items():
            self.room["settings"] = dict(ruleset=family, rule="旧桌存档")
            self.assertFalse(rules.guide(self.room)["configured"])
            self.assertEqual(rules.profile_id(self.room), profile)
            result = self.apply("roll", dict(expression="1d6+2"))
            self.assertEqual(set(result), {"id", "total", "expression", "result"})

    def test_dnd_5r_and_2014_are_different(self):
        for profile, dc in [("dnd5e", 50), ("dnd5r", 30)]:
            self.table(profile)
            self.assertEqual(self.roll("concentration", [9], target=101)["target"], dc)
            self.assertEqual(self.roll("concentration", [9], target=1)["target"], 10)
            self.assertEqual(self.roll("ability", [19], target=21)["result"], "失败")
            self.assertEqual(self.roll("ability", [0], target=1)["result"], "成功")
            self.assertEqual(self.roll("attack", [0], target=1, modifier=12)["result"], "未命中")
            self.assertEqual(self.roll("attack", [19], target=40)["result"], "重击")
            self.assertEqual(self.roll("save", [19], target=21)["result"], "失败")
            self.assertEqual(self.roll("death", [0])["result"], "两次失败")
            self.assertIn("恢复 1 HP", self.roll("death", [19])["result"])
            check = self.roll("ability", [3, 6], target=10, advantage="advantage",
                              card="p", attribute="敏捷", modifier=1)
            self.assertEqual(check["total"], 11)
            self.assertEqual(self.roll("ability", [4], target=10, card="p", attribute="敏捷",
                                       attributeMode="modifier")["total"], 21)

    def test_third_edition_confirmation_is_one_record(self):
        self.table("dnd3r")
        self.assertEqual(self.roll("attack", [18, 13], target=15, threat=19, modifier=1)["result"], "重击已确认")
        self.assertEqual(len(self.g["rolls"]), 1)
        self.assertTrue(self.g["rolls"][0]["detail"][1]["confirmation"])
        self.assertEqual(self.roll("attack", [19, 0], target=1, threat=19)["result"], "命中，未确认重击")
        self.assertEqual(self.roll("attack", [18], target=20, threat=19)["result"], "未命中")
        for face, dc, skill, save in [(19, 25, "失败", "成功"), (0, 1, "成功", "失败")]:
            self.assertEqual(self.roll("skill", [face], target=dc)["result"], skill)
            self.assertEqual(self.roll("save", [face], target=dc)["result"], save)

    def test_percentiles_extremes_and_san_are_edition_specific(self):
        self.table("coc6")
        self.assertEqual(self.roll("stat", [5, 7], card="p", attribute="STR")["target"], 75)
        self.assertEqual(self.roll("stat", [0, 6], value=12)["result"], "成功")
        self.assertEqual(self.roll("skill", [1, 0], card="p", attribute="侦查")["result"], "成功")
        self.assertEqual(self.roll("san", [0, 0], target=90)["result"], "失败")
        for active, passive, pct in [(13, 10, 65), (7, 10, 35), (1, 24, 0), (30, 2, 100)]:
            res = self.roll("resist", [5, 6], value=active, target=passive)
            self.assertEqual((res["target"], res["result"]), (pct, "成功" if pct >= 65 else "失败"))
        self.table("coc7")
        self.assertEqual(self.roll("skill", [1, 0], target=62)["result"], "大成功")
        self.assertEqual(self.roll("hard", [2, 3], target=62)["result"], "失败")
        self.assertEqual(self.roll("extreme", [2, 1], target=62)["result"], "极难成功")
        self.assertEqual(self.roll("extreme", [3, 1], target=62)["result"], "失败")
        self.assertEqual(self.roll("skill", [0, 0, 3], target=62, bonus=1)["total"], 30)
        self.assertEqual(self.roll("san", [2, 1], target=62)["result"], "成功")

    def test_other_systems_retain_their_own_degrees(self):
        self.table("pf2e")
        for face, dc, result in [(11, 11, "成功"), (10, 11, "失败"), (11, 1, "大成功"),
                                 (10, 20, "大失败"), (1, 1, "失败"), (20, 22, "成功"),
                                 (20, 31, "失败"), (1, 2, "大失败")]:
            self.assertEqual(self.roll("test", [face - 1], target=dc)["result"], result)
        self.table("fate")
        res = self.roll("test", [0, 1, 2, 0], modifier=3, target=2)
        self.assertEqual((res["result"], res["total"], res["detail"][0]["faces"]), ("平手", 2, [-1, 0, 1, -1]))
        self.assertEqual(self.roll("test", [2] * 4, target=1)["result"], "出色成功")
        self.table("pbta")
        for dice, label in [([2, 2], "未命中"), ([2, 3], "部分成功"), ([3, 4], "部分成功"), ([4, 4], "完全成功")]:
            self.assertIn(label, self.roll("move", dice)["result"])

    def test_custom_uses_the_actual_card_and_supplied_thresholds(self):
        custom = copy.deepcopy(rules.CUSTOM_EXAMPLE)
        custom["checks"] += [
            dict(id="high", name="越墙", method="high", expression="1d6+2", defaultTarget=7, attributeMode="add"),
            dict(id="low", name="隐匿", method="low", expression="1d10", attributeMode="target"),
            dict(id="manual", name="潮汐", method="manual", expression="1d8+2", attributeMode="add"),
        ]
        self.table("custom", custom)
        self.assertEqual(self.roll("sneak", [0, 2], attribute="潜行", card="p")["result"], "成功但有代价")
        self.assertEqual(self.roll("sneak", [0, 0])["result"], "局势恶化")
        pool = self.roll("observe", [5, 1, 4], attribute="潜行", card="p")
        self.assertEqual((pool["total"], pool["target"], pool["detail"][0]["hits"]), (2, 2, 2))
        larger = self.roll("observe", [4] * 6, value=6)
        self.assertEqual((larger["total"], larger["expression"]), (6, "6d6"))
        self.assertIn("6d6", self.events[-1][0])
        self.assertEqual(self.roll("high", [1], card="p", attribute="潜行")["result"], "成功")
        self.assertEqual(self.roll("low", [2], card="p", attribute="潜行")["result"], "成功")
        self.assertEqual(self.roll("low", [3], card="p", attribute="潜行")["result"], "失败")
        manual = self.roll("manual", [0], card="p", attribute="潜行", modifier=-3)
        self.assertEqual((manual["total"], manual["result"]), (3, None))
        self.assertEqual(self.events[-1][0].count("+2"), 1)
        self.assertIsNone(self.apply("roll", dict(expression="2d6", system="generic"))["result"])

    def test_non_declarative_or_invalid_custom_tables_are_rejected(self):
        sample = dict(id="observe", name="观察", expression="1d6", method="high")
        for invalid in (dict(checks=[sample] * 2), {"script": "any"}, dict(notes="字" * 2401),
                        dict(checks=[dict(sample, id="n" + str(n)) for n in range(13)])):
            with self.subTest(invalid=list(invalid)), self.assertRaises(ValueError):
                rules.validate_custom(invalid)
        for change in (dict(id="0bad"), dict(method="formula"), dict(expression="1d6**2"), dict(expression="101d6"),
                       dict(expression="3"), dict(method="pool", hitAt=7), dict(defaultTarget=True),
                       dict(method="bands", bands=[dict(min=3, label="中")] * 2, fallback="不中"),
                       dict(method="pool", hitAt=4, expression="1d6+2"), dict(unused=True)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                rules.validate_custom(dict(checks=[dict(sample, **change)]))
        self.assertEqual(rules.validate_custom(dict(notes="  先询问主持。  ")), dict(notes="先询问主持。", checks=[]))
        self.assertIsNone(rules.validate_custom({"checks": []}))

    def test_stale_or_inaccessible_commands_never_reach_dice(self):
        prior = self.request("attack", target=12)
        self.table("dnd3r")
        attack = self.request("attack", target=12)
        with patch.object(game.secrets, "randbelow", side_effect=AssertionError("unexpected roll")):
            for data in (prior, dict(attack, ruleRevision=None), dict(attack, advantage="advantage"),
                         dict(attack, threat=1), dict(attack, modifier=True), dict(attack, target=1.5),
                         dict(attack, expression="2d20"), dict(attack, ruleCheck="unknown"),
                         dict(attack, card="n", attribute="潜行"), dict(expression="1d20", system="dnd"), {}):
                with self.subTest(data=data), self.assertRaises((ValueError, PermissionError)):
                    self.apply("roll", data)
            with self.assertRaisesRegex(ValueError, "暗骰"):
                self.apply("roll", dict(attack, card="n", attribute="潜行"), self.kp)
            self.assertFalse(self.g["rolls"])
            self.table("coc6")
            for data in (self.request("skill", bonus=1, target=17), self.request("skill", card="p", attribute="STR"),
                         self.request("stat", value=9, card="p", attribute="STR"), self.request("resist", value=9),
                         self.request("skill", card="p", attribute="侦查", target=15)):
                with self.assertRaises(rules.RuleError):
                    self.apply("roll", data)
            self.table("custom", rules.CUSTOM_EXAMPLE)
            for extra in [dict(value=101), dict(value=0), dict(attribute="潜行", card="p", value=2)]:
                with self.assertRaises(ValueError):
                    self.apply("roll", self.request("observe", **extra))
            self.assertFalse(self.events)

    def test_custom_initiative_and_contest_never_assume_d20_or_high_wins(self):
        self.table("custom", dict(checks=[
            dict(id="low", name="隐匿", method="low", expression="1d10", defaultTarget=5)
        ]))
        self.apply("unit", dict(id="u", name="守卫", score=3), self.kp)
        first, second = self.roll("low", [1]), self.roll("low", [8])
        self.assertEqual((first["result"], second["result"]), ("成功", "失败"))
        contest = dict(first=first["id"], second=second["id"])
        auto = dict(ids=["u"], expression="1d6", ruleRevision=rules.revision(self.room))
        with patch.object(game.secrets, "randbelow", side_effect=AssertionError("unexpected roll")):
            for data in (dict(ids=["u"]), dict(auto, ruleRevision="stale"), dict(auto, expression="")):
                with self.assertRaises(rules.RuleError):
                    self.apply("initiative_auto", data, self.kp)
            with self.assertRaises(rules.RuleError):
                self.apply("contest", contest)
        self.assertEqual(self.g["initiative"][0]["score"], 3)
        with patch.object(game.secrets, "randbelow", return_value=4):
            self.apply("initiative_auto", auto, self.kp)
        self.g = self.room["game"]
        self.assertEqual(self.g["initiative"][0]["score"], 5)
        self.room["settings"] = room._select_rules(dict(ruleProfile="dnd5e"), self.room)
        with self.assertRaises(rules.RuleError):
            self.apply("contest", contest)
        with self.assertRaises(rules.RuleError):
            self.apply("initiative_roll", dict(id="u", roll=self.g["rolls"][-1]["id"]), self.kp)
        self.assertFalse(any("胜出" in text for text, _ in self.events))
        self.apply("initiative_auto", dict(ids=["u"]), self.kp)
        self.assertEqual(self.room["game"]["rolls"][-1]["expression"], "1d20")
