"""Settlement, recovery and private continuations through the real bridge pipeline."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import test_ai_diagnostics as fixtures
from bridge import client, diagnostics, turn_context
from bridge import wake_transports as wake
from integrations import mcp_stdio


def internal(*intents):
    return {"text": " ", "intents": list(intents), "continue": True}


def read_codex(reply):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "result"
        path.write_text(json.dumps({"text": json.dumps(reply)}), encoding="utf-8")
        return wake._read_reply(b'{"type":"turn.completed"}\n', path)


def prompt(step=0):
    return {
        "job": {"id": "job", "channel": "ic", "seat": "host", "step": step},
        "context": {"snapshot": {"me": {"role": "kp", "id": "host"}, "game": {}}},
    }


class ContinuationTests(unittest.TestCase):
    def test_valid_silent_save_preserves_the_action_without_inference_retry(self):
        data = dict(
            id="plan", request="one", decision="save", dc=15, attribute="敏捷豁免"
        )
        proposed = internal(dict(op="game.encounter_rule", data=data))
        response = wake._scope_reply(read_codex(proposed), prompt(1))
        self.assertTrue(response["continue"])
        self.assertTrue(client.valid_reply(response["text"]))
        self.assertEqual(response["intents"], proposed["intents"])
        self.assertNotIn("memory", response)
        self.assertNotIn("aside", response)

    def test_empty_speech_wrong_scope_and_mixed_actions_are_rejected(self):
        roll = dict(op="game.roll", data={"expression": "1d6"})
        for proposal in (
            {"text": ""},
            internal(),
            {**internal(roll), "continue": False},
            {**internal(roll), "continue": 1},
            {**internal(roll), "memory": {}},
            {**internal(roll), "aside": "漏出"},
            internal(roll, {"op": "card.query", "data": {}}),
            internal(roll, {"op": "chat.send", "data": {}}),
            internal({"op": "room.archive", "data": {"archived": True}}),
            internal({"op": "game.change", "data": None}),
            internal({"op": "game.roll", "data": {}}),
            internal({"op": "game.roll", "data": {"label": "no dice"}}),
            internal({"op": "game.other", "data": {}}),
            internal(*([roll] * 21)),
        ):
            with (
                self.subTest(proposal=proposal),
                self.assertRaises(wake.WakeTransportError),
            ):
                read_codex(proposal)
        response = read_codex(internal(roll))
        for job, snapshot in (
            (dict(channel="dm/private"), {}),
            (dict(channel="ooc"), {}),
            (dict(encounterRequest="request"), {}),
            (dict(step=2), {}),
            ({}, dict(archived=True)),
            ({}, dict(kind="lounge")),
        ):
            turn = prompt()
            turn["job"].update(job)
            turn["context"]["snapshot"].update(snapshot)
            with (
                self.subTest(job=job, snapshot=snapshot),
                self.assertRaises(wake.WakeTransportError),
            ):
                wake._scope_reply(response, turn)

    def test_staged_die_projection_only_exposes_staged_status(self):
        turn = prompt(1)
        turn["job"]["action_receipts"] = [
            dict(
                op="game.roll",
                index=0,
                ok=True,
                result={"staged": True, "total": 42, "target": "private"},
            )
        ]
        for view in (json.loads(wake._prompt(turn)), turn_context.project(turn, {})):
            self.assertEqual(
                view["job"]["action_receipts"][0].get("result"), {"staged": True}
            )
        self.assertNotIn(
            "result",
            json.loads(wake._prompt(turn, public_only=True))["job"]["action_receipts"][
                0
            ],
        )

    def test_previous_rolls_recheck_audience_and_never_reach_the_shared_prompt(self):
        turn = prompt(2)
        ctx = turn["context"]
        ctx["_previous_roll_ids"] = ["visible", "gone", "auto", "secret"]
        ctx["snapshot"]["game"]["rolls"] = [
            dict(
                id="visible", total=5, expression="1d6", audience=None, label="private"
            ),
            dict(id="auto", total=6, audience=None, autoSettled=True),
            dict(id="secret", total=9, audience=["other"]),
            dict(id="unrelated", total=20, audience=None),
        ]
        for view in (json.loads(wake._prompt(turn)), turn_context.project(turn, {})):
            self.assertEqual(
                view["context"]["previousRolls"],
                [dict(id="visible", total=5, expression="1d6")],
            )
            self.assertIn("game.settle", view["context"]["settlementGuide"])
        public = json.loads(wake._prompt(turn, public_only=True))
        self.assertNotIn("previousRolls", public["context"])
        self.assertNotIn("settlementGuide", public["context"])
        ctx["snapshot"]["me"]["role"] = "pl"
        self.assertNotIn("settlementGuide", json.loads(wake._prompt(turn))["context"])

    def test_both_validation_failures_explain_the_entire_delta(self):
        for code in ("card_missing", "card_change", None):
            feedback = diagnostics.describe(400, code, op="game.change")
            for term in (
                "data.card",
                "data.change",
                "key",
                "delta",
                "value",
                "负数",
                "勿重掷",
            ):
                self.assertIn(term, feedback["error"])
        self.assertNotIn("delta", diagnostics.describe(403, op="game.change")["error"])
        self.assertIn(
            "data.roll",
            diagnostics.describe(400, "card_missing", op="game.settle")["error"],
        )

    def test_terminal_receipt_is_authoritative_and_does_not_disclose_values(self):
        for op, answer, fragment in (
            ("game.change", dict(status="applied", after=9876), "角色卡已更新"),
            ("game.settle", dict(status="applied", targetName="隐身人"), "已结算"),
            ("game.settle", dict(pending=True, status="pending"), "尚未生效"),
            ("game.request", dict(pending=True, status="pending"), "尚未生效"),
            ("game.change", dict(staged=True), "尚未生效"),
            ("game.settle", dict(accepted=True), "未获确认"),
            ("game.change", {}, "未获确认"),
            ("game.encounter_rule", dict(status="resolved"), "已结算"),
            ("game.encounter_rule", dict(status="saved"), "仍需主持裁定"),
            ("game.encounter_rule", dict(status="miss"), "豁免"),
            ("game.encounter_rule", dict(omitted=True), "未获确认"),
        ):
            with self.subTest(op=op, answer=answer):
                data = dict(decision="save", change=dict(kind="core"))
                result = {
                    "text": "待核对",
                    "continue": True,
                    "memory": {"campaign": []},
                }
                client._settlement_feedback(
                    prompt(2)["job"],
                    result,
                    [dict(op=op, data=data)],
                    [dict(op=op, ok=True, result=answer)],
                )
                self.assertIn(fragment, result["text"])
                for sensitive in ("待核对", "隐身人", "9876"):
                    self.assertNotIn(sensitive, result["text"])
                self.assertNotIn("memory", result)

    def test_request_and_unverified_result_stop_even_with_a_second_refusal(self):
        for op, answer in (
            ("game.request", dict(status="pending", pending=True)),
            ("game.encounter_rule", dict(accepted=True)),
        ):
            result = dict(text="全都成功", memory={"campaign": []})
            result["continue"] = True
            data = dict(change=dict(kind="core"))
            client._settlement_feedback(
                prompt(1)["job"],
                result,
                [dict(data=data), dict(data={})],
                [dict(op=op, ok=True, result=answer), dict(op="game.settle", ok=False)],
            )
            self.assertFalse(result["continue"])
            self.assertIn("未获确认", result["text"])
            self.assertNotIn("memory", result)
            if op == "game.request":
                self.assertIn("审核", result["text"])

    def test_partial_failure_cannot_be_overwritten_by_later_success(self):
        result = dict(text="已完成")
        client._settlement_feedback(
            prompt(2)["job"],
            result,
            [dict(data={}), dict(data={})],
            [
                dict(op="game.settle", ok=False),
                dict(op="game.encounter_act", ok=True, result=dict(status="resolved")),
            ],
        )
        self.assertIn("未获确认", result["text"])


class SettlementHTTP(unittest.TestCase):
    setUp = fixtures.CampaignHTTP.setUp
    sync = fixtures.CampaignHTTP.sync
    submit = fixtures.CampaignHTTP.submit

    def act(self, op, data, key):
        return self.site.server.action(op, data, key, job=self.job["id"])

    def test_one_roll_can_damage_two_targets_but_not_the_same_one_twice(self):
        roll = self.act("game.roll", {"expression": "1d6"}, "roll")
        cards = self.site.view()["game"]["cards"]
        data = dict(roll=roll["id"], card=cards[0]["id"])
        first = self.act("game.settle", data, "first")
        self.assertEqual(first, self.act("game.settle", data, "first"))
        with self.assertRaises(client.HTTPFailure) as denied:
            self.act("game.settle", dict(data, key=" HP "), "new-step")
        self.assertEqual(denied.exception.code, "roll_duplicate")
        self.act("game.settle", dict(data, card=cards[1]["id"]), "other")
        g = self.site.view()["game"]
        self.assertEqual(len(g["rolls"]), 1)
        for before, after in zip(cards, g["cards"]):
            self.assertEqual(after["core"]["HP"], before["core"]["HP"] - roll["total"])
        self.assertFalse(g["ended"])

    def _request_and_settle(self, request_first):
        roll = self.act("game.roll", {"expression": "1d6"}, "die")
        card = self.site.pc
        hp = self.site.view()["game"]["cards"][0]["core"]["HP"]
        delta = dict(
            kind="core", key="HP", action="delta", value=-roll["total"], roll=roll["id"]
        )
        actions = [
            ("game.request", dict(card=card, change=delta)),
            ("game.settle", dict(card=card, roll=roll["id"])),
        ]
        if not request_first:
            actions.reverse()
        result = self.act(*actions[0], "first")
        self.assertEqual(result, self.act(*actions[0], "first"))
        with self.assertRaises(client.HTTPFailure) as denied:
            self.act(*actions[1], "second")
        self.assertEqual(denied.exception.code, "roll_duplicate")
        if request_first:
            self.assertTrue(result["pending"])
            self.assertEqual(self.site.view()["game"]["cards"][0]["core"]["HP"], hp)
            self.site.human("game.review", dict(id=result["requestId"], approve=True))
        game = self.site.view()["game"]
        self.assertEqual(game["cards"][0]["core"]["HP"], hp - roll["total"])
        self.assertFalse([r for r in game["requests"] if r["status"] == "pending"])
        self.assertEqual(len(game["rolls"]), 1)

    def test_wrong_roll_field_cannot_silently_become_an_unrelated_adjustment(self):
        roll = self.act("game.roll", {"expression": "1d6"}, "die")
        card = self.site.pc
        data = dict(card=card, roll=roll["id"])
        self.act("game.settle", data, "normal")
        before = self.site.view()["game"]
        delta = dict(kind="core", key="HP", action="delta", value=-roll["total"])
        for op in ("game.change", "game.request"):
            with self.assertRaises(client.HTTPFailure) as denied:
                self.act(op, dict(data, change=delta), "other-" + op)
            self.assertIn("change.roll", denied.exception.diagnostic(op)["error"])
        after = self.site.view()["game"]
        self.assertEqual(before["cards"], after["cards"])
        self.assertEqual(before["requests"], after["requests"])

    def test_request_then_settle_before_approval_counts_only_once(self):
        self._request_and_settle(True)

    def test_settle_then_request_cannot_create_a_second_charge(self):
        self._request_and_settle(False)

    def test_masked_replay_of_evicted_roll_stops_batch_and_response_generation(self):
        self.submit([dict(op="game.roll", data=dict(expression="1d6"))] * 2)
        with patch("game.MAX_ROLLS", 1):
            with fixtures.lose_first_reply("game.roll") as seen:
                with self.assertRaises(client.HTTPFailure):
                    self.sync()
            other = self.site.human("game.roll", dict(expression="1d8"))
            action = self.site.server.action
            with patch.object(self.site.server, "action", wraps=action) as requests:
                self.sync()
            self.assertEqual(
                [
                    c.args[2]
                    for c in requests.call_args_list
                    if c.args[0] == "game.roll"
                ],
                [seen[0]["id"]],
            )
            self.assertEqual(self.site.view()["game"]["rolls"][0]["id"], other["id"])
        # The human's intervening public die may wake a new, independent batch.
        self.assertNotIn(
            self.job["id"], [j["id"] for j in self.site.server.state()["jobs"]]
        )
        (text,) = [
            e["text"]
            for e in self.site.view()["events"]
            if e.get("seat") == self.site.seat and e["channel"] == "ic"
        ]
        self.assertIn("无法核实", text)

    def test_adjusted_damage_and_full_amount_share_the_roll_reservation(self):
        roll = self.act("game.roll", {"expression": "1d6"}, "roll")
        change = dict(
            kind="core",
            key="HP",
            action="delta",
            value=-2 * roll["total"],
            roll=roll["id"],
        )
        data = dict(card=self.site.pc, change=change)
        first = self.act("game.change", data, "double")
        self.assertEqual(first["status"], "applied")
        self.assertEqual(first, self.act("game.change", data, "double"))
        before = self.site.view()["game"]
        for op, payload in (
            ("game.change", data),
            ("game.settle", dict(card=self.site.pc, roll=roll["id"])),
        ):
            with self.assertRaises(client.HTTPFailure) as rejected:
                self.act(op, payload, "another-" + op)
            self.assertEqual(rejected.exception.code, "roll_duplicate")
        self.assertEqual(before["cards"], self.site.view()["game"]["cards"])

    def test_adjustment_cannot_reuse_an_auto_settled_or_missing_roll(self):
        self.act("game.encounter_rule", self.save, "save")
        before = self.site.view()["game"]
        for rid, code in (
            (before["rolls"][0]["id"], "roll_duplicate"),
            ("missing", "roll_hidden"),
        ):
            change = dict(kind="core", key="HP", action="delta", value=-2, roll=rid)
            with self.assertRaises(client.HTTPFailure) as denied:
                self.act("game.change", dict(card=self.site.pc, change=change), code)
            self.assertEqual(denied.exception.code, code)
        self.assertEqual(before["cards"], self.site.view()["game"]["cards"])

    def test_refused_settlement_does_not_consume_the_target(self):
        roll = self.act("game.roll", {"expression": "1d6"}, "roll")
        data = dict(roll=roll["id"], card=self.site.pc)
        with self.assertRaises(client.HTTPFailure):
            self.act("game.settle", dict(data, direction="invalid"), "refused")
        result = self.act("game.settle", dict(data, direction="heal"), "heal")
        self.assertEqual(result["delta"], roll["total"])
        self.assertEqual(result["status"], "applied")

    def _last_correction(self, op, invalid):
        card = self.site.pc
        initial = self.site.view()["game"]["cards"][0]["core"]["HP"]
        self.submit([dict(op="game.roll", data=dict(expression="1d6"))])
        with fixtures.lose_first_reply("game.roll") as seen:
            with self.assertRaises(client.HTTPFailure):
                self.sync()
            self.sync()
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0], seen[1])
        self.submit([dict(op=op, data=invalid)])
        self.sync()
        self.sync()
        turn = mcp_stdio.next_wake(self.adapter.root)
        (roll,) = self.site.view()["game"]["rolls"]
        for view in (json.loads(wake._prompt(turn)), turn_context.project(turn, {})):
            self.assertEqual(view["job"]["step"], 2)
            (row,) = view["job"]["action_receipts"]
            self.assertFalse(row["ok"])
            self.assertIn("data.card", row["error"])
            self.assertEqual(view["context"]["previousRolls"][0]["id"], roll["id"])
        if op == "game.change":
            data = dict(
                card=card,
                change=dict(
                    kind="core", key="HP", action="delta", value=-roll["total"]
                ),
            )
        else:
            data = dict(roll=roll["id"], card=card, direction="damage", key="HP")
        reply = wake._scope_reply(read_codex(internal(dict(op=op, data=data))), turn)
        client.atomic_json(self.adapter.root / (turn["key"] + ".response.json"), reply)
        with fixtures.lose_first_reply(op) as seen:
            with self.assertRaises(client.HTTPFailure):
                self.sync()
            before = self.site.view()["game"]
            self.sync()
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0], seen[1])
        view = self.site.view()
        self.assertEqual(view["game"]["cards"], before["cards"])
        self.assertEqual(view["game"]["rolls"], [roll])
        self.assertEqual(
            view["game"]["cards"][0]["core"]["HP"], initial - roll["total"]
        )
        self.assertFalse(view["game"]["ended"])
        self.assertEqual(
            [
                e["text"]
                for e in view["events"]
                if e.get("seat") == self.site.seat and e["channel"] == "ic"
            ],
            ["本次数值变更已结算，角色卡已更新。"],
        )

    def test_final_delta_after_incomplete_change_and_two_lost_replies(self):
        self._last_correction(
            "game.change", dict(card=self.site.pc, key="HP", delta=-3)
        )

    def test_final_settle_after_wrong_card_and_two_lost_replies(self):
        self._last_correction("game.settle", dict(card="old", roll="prior"))

    def test_lost_roll_then_inaccessible_receipt_stops_the_batch_and_model(self):
        # A fresh key after an ambiguous failure could produce a second roll.
        self.submit([dict(op="game.roll", data=dict(expression="1d6"))] * 2)
        with fixtures.lose_first_reply("game.roll") as seen:
            with self.assertRaises(client.HTTPFailure):
                self.sync()
        self.assertEqual(len(seen), 1)
        original = self.site.server.action
        attempted = []

        def deny_receipt(op, data, identifier, *args, **kwargs):
            if op == "game.roll":
                attempted.append(identifier)
                if identifier == seen[0]["id"]:
                    raise client.HTTPFailure(403, writing=True)
            return original(op, data, identifier, *args, **kwargs)

        with patch.object(self.site.server, "action", side_effect=deny_receipt):
            self.sync()
        self.assertEqual(attempted, [seen[0]["id"]])
        self.assertEqual(len(self.site.view()["game"]["rolls"]), 1)
        self.assertEqual(self.site.server.state()["jobs"], [])
        (text,) = [
            e["text"]
            for e in self.site.view()["events"]
            if e.get("seat") == self.site.seat and e["channel"] == "ic"
        ]
        self.assertIn("核实", text)
        self.assertNotIn("HTTP", text)

    def test_final_save_after_two_refusals_announces_only_the_verified_ruling(self):
        for _ in range(2):
            self.submit(
                [dict(op="game.encounter_rule", data=dict(self.save, damage=9))]
            )
            self.sync()
        self.submit([dict(op="game.encounter_rule", data=self.save)])
        with patch("game.secrets.randbelow", side_effect=[11, 4, 1]):
            self.sync()
        view = self.site.view()
        self.assertEqual([r["total"] for r in view["game"]["rolls"]], [15, 7])
        self.assertEqual(view["game"]["cards"][0]["core"]["魔力"], 2)
        self.assertEqual(view["game"]["cards"][1]["core"]["HP"], 27)
        self.assertEqual(
            [
                e["text"]
                for e in view["events"]
                if e.get("seat") == self.site.seat and e["channel"] == "ic"
            ],
            ["战棋行动已结算，请查看战斗记录。"],
        )


class ApprovalHTTP(unittest.TestCase):
    human = fixtures.live.LiveBridgeTests.human
    wake = fixtures.live.LiveBridgeTests.wake

    def setUp(self):
        fixtures.live.LiveBridgeTests.setUp(self)
        self.human(
            "game.card_create", dict(id=self.seat, seat=self.seat, name="审核演练")
        )
        self.human("game.import", dict(card=self.seat, text="HP: 25"))
        self.roll = self.human("game.roll", dict(expression="1d6"))

    def _reserve(self, expected):
        current = self.wake()
        payload = dict(card=self.seat, roll=self.roll["id"])
        result = self.server.action("game.settle", payload, "apply", job=current["id"])
        self.assertTrue(result.get(expected))
        self.assertEqual(
            result,
            self.server.action("game.settle", payload, "apply", job=current["id"]),
        )
        with self.assertRaises(client.HTTPFailure) as denied:
            self.server.action("game.settle", payload, "new-step", job=current["id"])
        self.assertEqual(denied.exception.code, "roll_duplicate")
        self.assertEqual(
            self.server.state()["view"]["game"]["cards"][0]["core"]["HP"], 25
        )

    def test_silent_draft_roll_finishes_once_without_another_model_step(self):
        self.human("seat.update", dict(seat=self.seat, role="kp", draft=True))
        self.wake()
        adapter = client.FileAdapter(self.root / "draft-roll", strict_access=True)

        def sync():
            client.process_once(
                self.server, self.memory, adapter, self.owner["id"], self.policy
            )

        sync()
        turn = mcp_stdio.next_wake(adapter.root)
        attempt = read_codex(internal(dict(op="game.roll", data={"expression": "1d6"})))
        reply = wake._scope_reply(attempt, turn)
        client.atomic_json(adapter.root / (turn["key"] + ".response.json"), reply)
        with fixtures.lose_first_reply("game.roll") as seen:
            with self.assertRaises(client.HTTPFailure):
                sync()
            sync()
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0], seen[1])
        self.assertFalse(self.server.state()["jobs"])
        before = self.browser.api("/api/rooms/" + self.room_id)
        self.assertEqual(len(before["game"]["rolls"]), 1)
        (draft,) = before["drafts"]
        self.assertIn("审核", draft["text"])
        self.assertNotIn("已结算", draft["text"])
        self.human("ai.draft", dict(id=draft["id"], approve=True))
        self.assertEqual(len(self.server.state()["view"]["game"]["rolls"]), 2)

    def test_draft_submission_reserves_once_without_changing_hp(self):
        self.human("seat.update", dict(seat=self.seat, draft=True))
        self._reserve("staged")

    def test_pending_card_review_reserves_once_without_changing_hp(self):
        self.human("room.settings", dict(cardApproval=True))
        self._reserve("pending")
        self.assertEqual(len(self.server.state()["view"]["game"]["requests"]), 1)
