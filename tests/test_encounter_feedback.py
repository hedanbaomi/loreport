"""Local bridge validation feedback and private correction budget."""

import json
import unittest
from copy import deepcopy
from unittest.mock import Mock, patch

import test_encounters as fixtures
from bridge import client, wake_transports
from integrations import mcp_stdio


PREPARE = "game.encounter_prepare"


class EncounterFeedback(unittest.TestCase):
    def test_local_hints_only_on_validation_refusal(self):
        action = dict(name="SECRET", kind="zone", formula=None, notes="SECRET")
        data = dict(units=[dict(actions=[action])])
        original = deepcopy(data)
        for status in (400, 403):
            server = Mock()
            server.action.side_effect = client.HTTPFailure(
                status, review_reason="SECRET"
            )
            with patch.object(client, "_save_turn"):
                (receipt,) = client.deliver_intents(
                    server,
                    dict(id="j", step=0),
                    None,
                    {},
                    [dict(op=PREPARE, data=data)],
                )
            self.assertEqual(data, original)
            self.assertNotIn("SECRET", str(receipt))
            if status == 400:
                for field in (
                    "units[0].actions[0]",
                    "formula",
                    "area",
                    "effect",
                    "check=save",
                    "control",
                ):
                    self.assertIn(field, receipt["error"])
            else:
                self.assertIn("HTTP 403", receipt["error"])
                self.assertEqual(receipt["errorCode"], "forbidden")
                self.assertIn("权限", receipt["error"])
                self.assertNotIn("units[0]", receipt["error"])

    human = fixtures.Encounters.human
    view = fixtures.Encounters.view
    request = fixtures.Encounters.request

    def sync(self):
        client.process_once(
            self.server, self.memory, self.adapter, self.owner["id"], self.policy
        )

    def begin(self):
        fixtures.Encounters.setUp(self)
        self.cmd["request"] = self.request()["id"]
        self.adapter = client.FileAdapter(self.root / "feedback", strict_access=True)
        self.sync()

    def submit(self, op, data):
        turn = mcp_stdio.next_wake(self.adapter.root)
        client.atomic_json(
            self.adapter.root / (turn["key"] + ".response.json"),
            {"text": "SECRET", "intents": [dict(op=op, data=data)]},
        )
        self.sync()
        self.sync()

    def projected(self):
        turn = mcp_stdio.next_wake(self.adapter.root)
        prompt = json.loads(wake_transports._prompt(turn))
        self.assertNotIn("SECRET", str(prompt))
        self.assertEqual(
            prompt["job"]["action_receipts"],
            mcp_stdio.tool(self.adapter.root, "next_turn", {})["job"][
                "action_receipts"
            ],
        )
        return prompt

    def test_control_with_a_blank_formula_needs_no_retry(self):
        self.begin()
        self.cmd["units"][0]["actions"][2]["formula"] = ""
        self.submit(PREPARE, self.cmd)
        self.assertFalse(self.server.state()["jobs"])
        (draft,) = self.view()["game"]["encounters"]["drafts"]
        action = draft["units"][0]["actions"][2]
        self.assertEqual((action["kind"], action["check"]), ("control", "manual"))
        self.assertNotIn("formula", action)

    def test_private_correction_after_two_lookups(self):
        self.begin()
        self.submit("card.query", dict(op="list", card=self.pc))
        section = self.projected()["job"]["action_receipts"][0]["result"]["items"][0][
            "section"
        ]
        self.submit("card.query", dict(op="read", card=self.pc, section=section))
        self.assertEqual(self.projected()["job"]["step"], 2)
        action = self.cmd["units"][0]["actions"][2]
        action["formula"] = 123
        self.submit(PREPARE, self.cmd)
        prompt = self.projected()
        self.assertEqual(prompt["job"]["step"], 3)
        error, read = prompt["job"]["action_receipts"]
        self.assertIn("formula", error["error"])
        self.assertEqual(read["result"]["section"], section)
        self.assertEqual(
            prompt["context"]["previousPlayerReceipts"][0]["result"]["op"], "list"
        )
        self.assertFalse(self.view()["game"]["encounters"]["drafts"])
        del action["formula"]
        self.submit(PREPARE, self.cmd)
        self.assertFalse(self.server.state()["jobs"])
        self.assertEqual(len(self.view()["game"]["encounters"]["drafts"]), 1)
        self.assertNotIn("SECRET", str(self.view()["events"]))

    def test_invalid_zone_gets_one_correction_only(self):
        self.begin()
        self.cmd["units"][0]["actions"][2] = dict(
            name="蛛网", kind="zone", check="save"
        )
        self.submit(PREPARE, self.cmd)
        error = self.projected()["job"]["action_receipts"][0]["error"]
        self.assertIn("area", error)
        self.assertIn("effect", error)
        self.submit(PREPARE, self.cmd)
        self.assertFalse(self.server.state()["jobs"])
        self.assertFalse(self.view()["game"]["encounters"]["drafts"])
        self.assertNotIn("SECRET", str(self.view()["events"]))

    def test_correction_cannot_extend_lookup_budget(self):
        self.begin()
        self.cmd["units"][0]["actions"][0]["formula"] = "  "
        self.submit(PREPARE, self.cmd)
        with patch("bridge.player_cards.query") as query:
            self.submit("card.query", dict(op="list", card=self.pc))
            query.assert_not_called()
        self.assertFalse(self.server.state()["jobs"])
        self.assertFalse(self.view()["game"]["encounters"]["drafts"])

    def test_only_private_correction_can_reproject_authorized_library_reads(self):
        read = dict(room="r", version="v", op="read")
        context = dict(_previous_library_reads=[read, dict(read, version="old")])
        job = dict(step=3, channel="ic")
        snapshot = dict(id="r", me=dict(role="kp"), library=dict(version="v"))
        previous = wake_transports._previous_reads
        self.assertEqual(previous(context, job, snapshot), [])
        job["encounterRequest"] = "selected"
        self.assertEqual(previous(context, job, snapshot), [read])
        snapshot["me"]["role"] = "pl"
        self.assertEqual(previous(context, job, snapshot), [])
