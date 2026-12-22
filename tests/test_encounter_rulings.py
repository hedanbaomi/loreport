"""Run host adjudication through HTTP, not a fabricated successful model reply."""

import json
import unittest
from unittest.mock import patch

import scheduler
import test_battle_catalog as fixtures
from bridge import client, turn_context, wake_transports

RULE = "game.encounter_rule"


class RefereeTests(unittest.TestCase):
    human = fixtures.Declarations.human
    view = fixtures.Declarations.view
    rejected = fixtures.Declarations.rejected
    start = fixtures.Declarations.start
    active = fixtures.Declarations.active
    command = fixtures.Declarations.command
    play = fixtures.Declarations.play
    auto_kp = fixtures.Declarations.auto_kp
    field = fixtures.Declarations.field

    def setUp(self):
        fixtures.Declarations.setUp(self)
        self.cmd["units"][1]["core"].update({"敏捷豁免": 3, "感知豁免": -4})
        self.cmd["units"][0]["actions"][4].update(formula="2d6")
        pause = patch.object(scheduler, "HOST_PAUSE", 0)
        pause.start()
        self.addCleanup(pause.stop)

    def save(self, request, **changes):
        return dict(
            dict(
                id=self.active()["id"],
                request=request["request"],
                decision="save",
                attribute="敏捷豁免",
                dc=15,
                onSave="half",
            ),
            **changes,
        )

    def prompt(self):
        state = self.server.state()
        (job,) = state["jobs"]
        turn = dict(job=job, context=dict(snapshot=state["view"]))
        for prompt in (
            json.loads(wake_transports._prompt(turn)),
            turn_context.project(turn, {"history": 0}),
        ):
            items = prompt["context"]["encounter"]["active"]["pending"]
            self.assertEqual(
                [x["id"] for x in items], [x["id"] for x in self.active()["pending"]]
            )
        return job, items

    def ask(self, job, key="query"):
        self.server.action("bridge.reply", dict(job=job["id"], text="请补充 DC。"), key)

    def test_clarification_carries_the_original_pending_item_and_allows_resolution(
        self,
    ):
        self.auto_kp()
        request = self.play(self.command(4))
        first, _ = self.prompt()
        self.ask(first)
        self.assertFalse(self.server.state()["jobs"])
        self.pl.action(
            self.room_id,
            "chat.send",
            dict(channel="ic", text="DC 是 15", mentions=[self.seat]),
        )
        later, _ = self.prompt()
        self.assertNotEqual(first["id"], later["id"])
        data = self.save(request)
        with patch("game.secrets.randbelow", side_effect=[11, 4, 1]):
            outcome = self.server.action(RULE, data, "one-save", job=later["id"])
        self.assertEqual(outcome["status"], "resolved")
        self.assertEqual(outcome["saves"][0]["damage"], 3)
        self.assertEqual(
            self.server.action(RULE, data, "one-save", job=later["id"]), outcome
        )
        with self.assertRaises(client.HTTPFailure):
            self.server.action(RULE, data, "different-id", job=later["id"])
        g = self.view()["game"]
        self.assertFalse(g["encounters"]["active"]["pending"])
        self.assertEqual([r["total"] for r in g["rolls"]], [15, 7])
        self.assertTrue(all(r["autoSettled"] for r in g["rolls"]))
        self.assertEqual(g["cards"][0]["core"]["魔力"], 2)
        self.assertEqual(g["cards"][1]["core"]["HP"], 27)
        self.assertFalse(g["ended"])

    def test_card_roll_from_older_host_is_carried_and_never_repeated(self):
        self.auto_kp()
        req = self.play(self.command(4))
        job, _ = self.prompt()
        data = dict(
            system="dnd",
            expression="1d20",
            card=self.view()["game"]["cards"][1]["id"],
            attribute="敏捷豁免",
            attributeMode="modifier",
        )
        prior = self.server.action("game.roll", data, "legacy-save", job=job["id"])
        self.ask(job)
        self.pl.action(
            self.room_id,
            "chat.send",
            dict(channel="ic", text="刚才 DC 是 15", mentions=[self.seat]),
        )
        next_job, items = self.prompt()
        self.assertEqual(items[0]["priorRolls"][0]["total"], prior["total"])
        for op, payload in (("game.roll", data), (RULE, self.save(req))):
            with self.assertRaises(client.HTTPFailure):
                self.server.action(op, payload, "no-replay-" + op, job=next_job["id"])
        self.assertEqual(len(self.view()["game"]["rolls"]), 1)

    def test_advance_must_not_pass_an_unfinished_player_request(self):
        self.auto_kp()
        request = self.play(self.command(4))
        first, _ = self.prompt()
        self.ask(first)
        self.pl.action(self.room_id, "game.end_turn", {})
        end, _ = self.prompt()
        self.assertEqual(end["combatHost"], "advance")
        with self.assertRaises(client.HTTPFailure) as denied:
            self.server.action("game.next", {}, "early", job=end["id"])
        self.assertEqual(denied.exception.status, 403)
        self.server.action(RULE, self.save(request), "save-end", job=end["id"])
        self.server.action("game.next", {}, "after", job=end["id"])
        self.assertFalse(self.active()["pending"])
        self.assertEqual(len(self.view()["game"]["rolls"]), 2)

    def test_manual_damage_waits_for_the_player_after_npc_save(self):
        self.pl.action(self.room_id, "game.encounter_auto", dict(enabled=False))
        self.start()
        request = self.play(self.command(4))
        data = self.save(request)
        with patch("game.secrets.randbelow", return_value=5):
            result = self.human(RULE, data)
        self.assertEqual(result["status"], "waiting")
        self.assertEqual(len(self.view()["game"]["rolls"]), 1)
        self.assertEqual(self.view()["game"]["cards"][0]["core"]["魔力"], 3)
        self.assertEqual(self.view()["game"]["cards"][1]["core"]["HP"], 30)
        self.rejected(400, self.browser, RULE, data)
        (pending,) = self.view(self.pl)["game"]["encounters"]["rollRequests"]
        self.assertEqual(pending["kind"], "damage")
        self.assertNotIn("saves", str(pending))
        with patch("game.secrets.randbelow", return_value=2):
            self.pl.action(self.room_id, "game.encounter_roll", dict(id=pending["id"]))
        g = self.view()["game"]
        self.assertEqual([t["total"] for t in g["rolls"]], [9, 6])
        self.assertEqual(g["cards"][1]["core"]["HP"], 24)
        self.assertEqual(g["cards"][0]["core"]["魔力"], 2)
        self.assertFalse(self.active()["pending"])

    def test_control_save_is_preserved_without_double_rolling_or_early_closure(self):
        self.start()
        req = self.play(self.command(2))
        data = self.save(req)
        del data["onSave"]
        answer = self.human(RULE, data)
        self.assertEqual(answer["status"], "saved")
        self.assertEqual(answer["saves"], self.active()["pending"][0]["saves"])
        self.rejected(400, self.browser, RULE, data)
        self.human(
            RULE, dict(id=data["id"], request=req["request"], decision="resolved")
        )
        self.assertEqual(len(self.view()["game"]["rolls"]), 1)
        self.assertEqual(self.view()["game"]["cards"][1]["core"]["HP"], 30)

    def test_only_qualified_referee_and_bound_npc_before_any_roll(self):
        self.start()
        req = self.play(self.command(4))
        data = self.save(req)
        self.rejected(403, self.pl, RULE, data)
        for fields in [
            dict(dc=True),
            dict(attribute="敏捷"),
            dict(attribute="未定义"),
            dict(attribute="HP"),
            dict(targets=[self.command()["actor"]]),
            dict(damage=9),
            dict(formula="99d6"),
        ]:
            self.rejected(400, self.browser, RULE, dict(data, **fields))
        self.assertFalse(self.view()["game"]["rolls"])
        self.assertEqual(len(self.active()["pending"]), 1)
        self.human("game.next", {})
        self.rejected(400, self.browser, RULE, data)

    def test_gm_ruling_keeps_signed_bonus_advantage_and_extra_die(self):
        self.cmd["units"][0]["actions"][4].update(
            check="save",
            manual=True,
            attribute="敏捷豁免",
            dc=15,
            onSave="half",
            advantage="advantage",
            adjustment="1d4",
        )
        self.start()
        req = self.play(self.command(4))
        with patch("game.secrets.randbelow", side_effect=[1, 8, 2, 2, 2]):
            result = self.human(RULE, self.save(req))
        first, second = self.view()["game"]["rolls"]
        self.assertEqual(first["detail"][0]["values"], [2, 9])
        self.assertEqual(first["total"], 15)
        self.assertEqual(second["total"], 6)
        self.assertEqual(result["saves"][0]["damage"], 3)
        self.assertEqual(self.view()["game"]["cards"][1]["core"]["HP"], 27)

    def _pending_damage_on_end(self, click_first):
        self.pl.action(self.room_id, "game.encounter_auto", dict(enabled=False))
        self.auto_kp()
        req = self.play(self.command(4))
        first, _ = self.prompt()
        self.ask(first)
        self.pl.action(self.room_id, "game.end_turn", {})
        end, _ = self.prompt()
        waiting = self.server.action(RULE, self.save(req), "save-wait", job=end["id"])
        self.assertEqual(waiting["status"], "waiting")
        if not click_first:
            self.ask(end, "manual")
        (pending,) = self.view(self.pl)["game"]["encounters"]["rollRequests"]
        response = self.pl.action(
            self.room_id, "game.encounter_roll", dict(id=pending["id"]), "click"
        )
        self.assertEqual(response["status"], "resolved")
        if click_first:
            self.assertEqual(
                [j["id"] for j in self.server.state()["jobs"]], [end["id"]]
            )
            self.ask(end, "manual")
        (after,) = self.server.state()["jobs"]
        self.assertNotEqual(after["id"], end["id"])
        self.assertEqual(after["combatHost"], "advance")
        self.assertFalse(self.active()["pending"])
        self.assertTrue(self.view()["game"]["ended"])
        self.assertEqual(
            response,
            self.pl.action(
                self.room_id, "game.encounter_roll", dict(id=pending["id"]), "click"
            ),
        )
        self.server.action("game.next", {}, "advance", job=after["id"])
        self.server.action(
            "bridge.reply", dict(job=after["id"], text="下一位"), "closed"
        )
        self.assertFalse(self.server.state()["jobs"])
        self.assertEqual(len(self.view()["game"]["rolls"]), 2)

    def test_resume_once_when_damage_arrives_after_host_reply(self):
        self._pending_damage_on_end(click_first=False)

    def test_resume_once_when_damage_arrives_before_host_reply(self):
        self._pending_damage_on_end(click_first=True)

    def test_manual_damage_must_not_lose_the_second_action_in_the_same_batch(self):
        self._continue_pending_damage(clarify=False)

    def test_manual_damage_resumes_inherited_ruling_after_clarification(self):
        self._continue_pending_damage(clarify=True)

    def _continue_pending_damage(self, *, clarify):
        self.cmd["units"][0]["actions"].append(
            dict(name="短鸣", kind="control", check="manual", slot="bonus")
        )
        self.pl.action(self.room_id, "game.encounter_auto", dict(enabled=False))
        self.auto_kp()
        with patch.object(scheduler, "HOST_PAUSE", 30):
            first = self.play(self.command(4))
            second = self.play(self.command(6))
            self.human("ai.wake", {"seat": self.seat})
        job, items = self.prompt()
        self.assertEqual(
            [r["id"] for r in items], [first["request"], second["request"]]
        )
        if clarify:
            self.ask(job)
            answer = self.pl.action(
                self.room_id,
                "chat.send",
                dict(channel="ic", text="两项都是 DC 15", mentions=[self.seat]),
            )
            job, items = self.prompt()
            self.assertFalse(job["hostBatch"])
            self.assertNotIn("encounterRuling", job["event"])
            self.assertEqual(
                job["rulingRequests"], [first["request"], second["request"]]
            )
        reply = self.server.action(RULE, self.save(first), "save-first", job=job["id"])
        self.assertEqual(reply["status"], "waiting")
        self.ask(job, "wait-for-player")
        (die,) = self.view(self.pl)["game"]["encounters"]["rollRequests"]
        self.pl.action(self.room_id, "game.encounter_roll", {"id": die["id"]})
        follow, rest = self.prompt()
        self.assertNotEqual(job["id"], follow["id"])
        self.assertEqual([r["id"] for r in rest], [second["request"]])
        self.assertEqual(follow["combatHost"], "ruling")
        self.assertEqual(follow["event"]["encounterRuling"], second["request"])
        self.assertFalse(follow["hostBatch"])
        self.assertNotIn("两项都是 DC", json.dumps(follow, ensure_ascii=False))
        if clarify:
            self.assertEqual(follow["event"]["through"], answer["id"])
            later = dict(id=answer["id"] + 1, kind="human", channel="ic", text="下一批")
            events = client._turn_events(
                follow, [answer, later, dict(later, channel="system")]
            )
            self.assertEqual(events, [answer])
        self.assertFalse(any(k.startswith("_") for k in rest[0]))
        self.server.action(
            RULE,
            dict(
                id=self.active()["id"], request=second["request"], decision="resolved"
            ),
            "finish-second",
            job=follow["id"],
        )
        self.ask(follow, "done")
        self.assertFalse(self.active()["pending"])
        self.assertFalse(self.server.state()["jobs"])
        self.assertFalse(self.view()["game"]["ended"])
        self.assertEqual(len(self.view()["game"]["rolls"]), 2)

    def test_same_name_npcs_share_one_damage_roll_for_the_area(self):
        first = self.cmd["units"][1]
        self.cmd["units"].append(
            dict(first, at="D3", score=6, core={**first["core"], "敏捷豁免": -3})
        )
        self.start()
        hero, a, b = self.view()["scenes"]["items"][0]["tokens"]
        active = self.active()
        req = self.play(
            dict(
                id=active["id"],
                actor=hero["id"],
                scene=active["scene"],
                turn=active["turn"],
                action=4,
                to="C2",
            )
        )
        for targets in [[], [a["id"], a["id"]], [hero["id"]]]:
            self.rejected(400, self.browser, RULE, self.save(req, targets=targets))
        self.assertFalse(self.view()["game"]["rolls"])
        data = self.save(req, targets=[a["id"], b["id"]])
        with patch("game.secrets.randbelow", side_effect=[12, 12, 2, 5]):
            outcome = self.human(RULE, data)
        self.assertEqual([s["damage"] for s in outcome["saves"]], [4, 9])
        game = self.view()["game"]
        self.assertEqual([r["total"] for r in game["rolls"]], [16, 10, 9])
        self.assertEqual([c["core"]["HP"] for c in game["cards"]], [12, 26, 21])
        self.assertEqual(game["cards"][0]["core"]["魔力"], 2)
        self.assertFalse(self.active()["pending"])
