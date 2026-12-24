"""Edition-bound encounter templates exercised through isolated room transactions."""

import json
import unittest
from unittest.mock import patch

import battle_rules
import encounters
import test_encounter_reviews as reviews
import test_encounter_runtime as runtime
import test_encounters as fixtures
from storage import load_room, save


class EditionEncounters(unittest.TestCase):
    setUp = fixtures.Encounters.setUp
    human = fixtures.Encounters.human
    view = fixtures.Encounters.view
    command = fixtures.Encounters.command
    play = fixtures.Encounters.play
    rejected = fixtures.Encounters.rejected
    plans = runtime.RuntimeTests.plans
    active = runtime.RuntimeTests.active
    core = runtime.RuntimeTests.core
    tokens = runtime.RuntimeTests.tokens
    player = runtime.RuntimeTests.player
    request = runtime.RuntimeTests.request
    setup_board = runtime.RuntimeTests.setup_board
    next = runtime.RuntimeTests.next
    action = runtime.RuntimeTests.action

    def profile(self, name):
        self.human("room.settings", dict(ruleProfile=name))

    def test_unsubmitted_draft_pins_the_live_revision_even_after_switching_back(self):
        self.profile("dnd3r")
        self.cmd["ruleRevision"] = self.view()["ruleGuide"]["revision"]
        self.profile("dnd5r")
        self.profile("dnd3r")
        self.rejected(400, self.browser, "game.encounter_prepare", self.cmd)
        self.assertFalse(self.view()["game"]["encounters"].get("drafts"))
        self.cmd["ruleRevision"] = self.view()["ruleGuide"]["revision"]
        self.assertIn("id", self.human("game.encounter_prepare", self.cmd))

    def test_legacy_draft_is_5e_and_active_command_expires_on_switch_back(self):
        draft = self.setup_board(deploy=False)
        with self.app.db.transaction(True) as con:
            room = load_room(con, self.room_id)
            item = room["game"]["encounters"]["drafts"][draft["id"]]
            item.pop("_ruleProfile")
            save(con, room)
        self.profile("dnd5r")
        self.rejected(400, self.browser, "game.encounter_confirm", fixtures.pair(draft))
        self.assertFalse(self.view()["scenes"]["items"])
        self.profile("dnd5e")
        self.human("game.encounter_confirm", fixtures.pair(draft))
        self.human("game.mode", dict(mode="combat"))
        self.next()
        stale = self.command()
        self.profile("dnd3r")
        self.assertFalse(self.active(self.pl)["actors"])
        self.rejected(400, self.pl, "game.encounter_act", self.command())
        self.profile("dnd5e")
        self.rejected(400, self.pl, "game.encounter_act", stale)
        self.assertFalse(self.view()["game"]["rolls"])

    def test_3r_manual_click_and_critical_threat_preserve_one_attack(self):
        self.profile("dnd3r")
        self.player("auto", enabled=False)
        self.cmd["units"][0]["actions"][0]["threat"] = 19
        self.setup_board()
        self.assertEqual(self.action()["status"], "waiting")
        nonce = self.request("attack")["id"]
        self.rejected(400, self.browser, "room.settings", dict(ruleProfile="dnd5r"))
        self.rejected(403, self.browser, "game.encounter_roll", dict(id=nonce))
        with patch("game.secrets.randbelow", return_value=18) as dice:
            outcome = self.player("roll", id=nonce)
        dice.assert_called_once_with(20)
        self.assertEqual(outcome["status"], "manual")
        self.rejected(400, self.pl, "game.encounter_roll", dict(id=nonce))
        (attack,) = self.view(self.pl)["game"]["rolls"]
        self.assertEqual(attack["ruleProfile"], "dnd3r")
        self.assertIsNone(attack["target"])
        (pending,) = self.active()["pending"]
        self.assertIn("重击", pending["reason"])
        self.assertEqual(pending["priorRolls"][0]["id"], attack["id"])
        self.assertNotIn("pending", self.active(self.pl))
        self.assertEqual((self.core()["魔力"], self.core(1)["HP"]), (3, 30))
        decision = dict(id=self.active()["id"], request=pending["id"], decision="cancel")
        self.rejected(403, self.pl, "game.encounter_rule", decision)
        self.human("game.encounter_rule", decision)
        self.rejected(400, self.pl, "game.encounter_act", self.command())

    def test_3r_hit_and_natural_save_results(self):
        self.profile("dnd3r")
        save_action = dict(name="伏击", kind="damage", check="save", range=30,
                           formula="4", dc=99, attribute="反射豁免", onSave="negate")
        self.setup_board(actions=[self.cmd["units"][0]["actions"][0], save_action,
                                  dict(save_action, dc=1)], npc={"反射豁免": 10})
        with patch("game.secrets.randbelow", side_effect=[9, 1, 2]):
            self.assertEqual(self.action()["amount"], 8)
        self.next(2)
        with patch("game.secrets.randbelow", return_value=19):
            self.assertEqual(self.action(1)["status"], "miss")
        self.next(2)
        with patch("game.secrets.randbelow", return_value=0):
            self.assertEqual(self.action(2)["amount"], 4)
        self.assertEqual((self.core()["魔力"], self.core(1)["HP"]), (2, 18))

    def test_3r_negative_hp_preserves_damage_and_resources_for_host(self):
        self.profile("dnd3r")
        self.setup_board(npc={"HP": 2})
        with patch("game.secrets.randbelow", side_effect=[9, 1, 2]):
            self.assertEqual(self.action()["status"], "manual")
        (pending,) = self.active()["pending"]
        self.assertEqual([r["total"] for r in pending["priorRolls"]], [18, 8])
        self.assertEqual((self.core()["魔力"], self.core(1)["HP"]), (3, 2))

    def test_3r_unsupported_actions_and_initiative(self):
        self.profile("dnd3r")
        hero = self.cmd["units"][0]
        hero.pop("score")
        hero.update(initiativeRoll=dict(advantage="advantage"), supplement=fixtures.original())
        self.rejected(400, self.browser, "game.encounter_prepare", self.cmd)
        hero.pop("initiativeRoll")
        hero.update(score=18)
        hero["actions"][0]["advantage"] = "advantage"
        hero["actions"].append(runtime.web())
        self.setup_board()
        self.assertEqual(self.action()["status"], "manual")
        self.next(2)
        self.assertEqual(self.action(4, to="C1")["status"], "manual")
        self.assertFalse(self.active()["zones"])
        self.assertFalse(self.view()["game"]["rolls"])
        self.assertEqual(self.core()["魔力"], 3)

    def test_new_edition_does_not_silently_execute_unversioned_card_actions(self):
        self.profile("dnd5r")
        actions = self.cmd["units"][0].pop("actions")
        self.human("game.change", dict(card=self.pc, change=dict(
            kind="archive", key=encounters.ACTION_SECTION, value=json.dumps(actions))))
        self.setup_board()
        self.assertEqual(self.action()["status"], "manual")
        self.assertFalse(self.view()["game"]["rolls"])

    def test_coc6_percentile_has_no_seventh_edition_grades_or_bonus(self):
        self.profile("coc6")
        skill = dict(name="搜索", kind="check", check="coc", attribute="侦查", range=0)
        self.setup_board(actions=[skill, dict(skill, bonus=1),
                                  dict(name="击打", kind="damage", check="coc",
                                       attribute="格斗", formula="1d6", range=20),
                                  dict(skill, attribute="INT")],
                         hero={"侦查": 80, "格斗": 60, "INT": 12})
        with patch("game.secrets.randbelow", side_effect=[1, 0]):
            self.assertEqual(self.action(target=0)["status"], "resolved")
        self.next(2)
        self.assertEqual(self.action(1, target=0)["status"], "manual")
        self.next(2)
        self.assertEqual(self.action(2)["status"], "manual")
        self.next(2)
        self.assertEqual(self.action(3, target=0)["status"], "manual")
        (roll,) = self.view(self.pl)["game"]["rolls"]
        self.assertEqual((roll["total"], roll["result"], roll["ruleProfile"]), (1, "成功", "coc6"))
        self.assertEqual(self.core(1)["HP"], 30)

    def test_active_zone_blocks_switch_until_combat_ends(self):
        self.setup_board(actions=[runtime.web()])
        self.action(to="B1")
        self.rejected(400, self.browser, "room.settings", dict(ruleProfile="dnd3r"))
        self.human("game.mode", dict(mode="free"))
        self.profile("dnd3r")
        self.assertFalse(self.active()["zones"])

    def test_manual_save_stays_bound_to_template_edition_and_permissions(self):
        self.profile("dnd3r")
        self.setup_board(actions=[dict(name="扑击", kind="damage", check="manual", range=30)],
                         npc={"反射豁免": 4})
        request = self.action()["request"]
        decision = dict(id=self.active()["id"], request=request, decision="save",
                        attribute="反射豁免", damage=9, dc=40, onSave="negate")
        self.rejected(403, self.pl, "game.encounter_rule", decision)
        self.profile("dnd5r")
        self.rejected(400, self.browser, "game.encounter_rule", decision)
        self.assertFalse(self.view()["game"]["rolls"])
        self.profile("dnd3r")
        with patch("game.secrets.randbelow", return_value=19):
            result = self.human("game.encounter_rule", decision)
        self.assertTrue(result["saves"][0]["success"])
        self.assertEqual(self.core(1)["HP"], 30)

    def test_manual_save_below_zero_keeps_original_dice_and_cannot_retry(self):
        self.profile("dnd3r")
        self.setup_board(actions=[dict(name="扑击", kind="damage", check="manual", range=30)],
                         npc={"反射豁免": 4})
        request = self.action()["request"]
        decision = dict(id=self.active()["id"], request=request, decision="save",
                        attribute="反射豁免", damage=36, dc=40, onSave="negate")
        with patch("game.secrets.randbelow", return_value=0):
            self.assertEqual(self.human("game.encounter_rule", decision)["status"], "manual")
        self.rejected(400, self.browser, "game.encounter_rule", decision)
        self.assertEqual(self.core(1)["HP"], 30)
        self.assertEqual(len(self.view()["game"]["rolls"]), 1)
        (pending,) = self.active()["pending"]
        self.assertIn("36", pending["reason"])
        self.assertEqual(pending["saves"], [
            dict(target=self.tokens()[1]["id"], total=5, success=False)
        ])

    def test_5r_keeps_normal_critical_dice(self):
        self.profile("dnd5r")
        self.setup_board()
        with patch("game.secrets.randbelow", side_effect=[19, 0, 1, 2, 3]):
            self.assertEqual(self.action()["amount"], 13)
        self.assertEqual(self.core(1)["HP"], 17)

    def test_threat_only_accepted_for_3r_weapon_attacks(self):
        attack = self.cmd["units"][0]["actions"][0]
        for profile, threshold in (("dnd5r", 19), ("dnd3r", 1), ("dnd3r", True), ("dnd3r", 21)):
            with self.subTest(profile=profile, threshold=threshold), self.assertRaises(ValueError):
                battle_rules.normalize_actions([dict(attack, threat=threshold)], "dnd", profile=profile)


class EditionReviews(unittest.TestCase):
    setUp = reviews.EncounterReviews.setUp
    human = reviews.EncounterReviews.human
    view = reviews.EncounterReviews.view
    rejected = reviews.EncounterReviews.rejected
    plans = reviews.EncounterReviews.plans
    prepare = reviews.EncounterReviews.prepare
    decide = reviews.EncounterReviews.decide

    def test_same_family_change_blocks_review_and_regeneration(self):
        self.prepare()
        self.decide(self.pl)
        self.human("seat.update", dict(seat=self.kp, role="kp"))
        self.human("room.settings", dict(ruleProfile="dnd3r"))
        self.human("seat.update", dict(seat=self.kp, role="pl"))
        self.assertTrue(self.plans()["reviews"][0]["blocked"])
        self.rejected(400, self.browser, reviews.REVIEW, self.vote)
        self.rejected(400, self.browser, reviews.REVIEW,
                      dict(self.vote, decision="reject", regenerate=True))
        self.decide(self.browser, "rejected", decision="reject")
        self.assertFalse(self.view()["scenes"]["items"])
