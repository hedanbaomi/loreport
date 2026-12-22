"""Private encounter revisions on the room HTTP and portable bridge paths."""

import json
import unittest
from copy import deepcopy

import encounter_reviews as reviews
import test_encounter_reviews as fixtures
from bridge import client, wake_transports
from integrations import mcp_stdio


class Revisions(unittest.TestCase):
    human = fixtures.EncounterReviews.human
    view = fixtures.EncounterReviews.view
    rejected = fixtures.EncounterReviews.rejected
    setUp = fixtures.EncounterReviews.setUp
    plans = fixtures.EncounterReviews.plans
    prepare = fixtures.EncounterReviews.prepare
    decide = fixtures.EncounterReviews.decide

    def send_back(self, actor, part="cards", key="redo", **changes):
        vote = dict(
            self.vote, decision="reject", part=part, reason="需要保密的建议，请重新生成"
        )
        vote.update(changes)
        return actor.action(self.room_id, fixtures.REVIEW, vote, key)

    def fetch(self):
        adapter = client.FileAdapter(self.root / "redo-exchange", strict_access=True)
        client.process_once(
            self.server, self.memory, adapter, self.owner["id"], self.policy
        )
        turn = mcp_stdio.next_wake(adapter.root)
        self.assertTrue(turn)
        prompt = json.loads(wake_transports._prompt(turn))
        mcp = mcp_stdio.tool(adapter.root, "next_turn", {})
        self.assertEqual(prompt["context"]["encounter"], mcp["context"]["encounter"])
        return turn["job"], prompt["context"]["encounter"]

    def test_participant_rejects_privately_and_fresh_votes_are_required(self):
        self.prepare()
        self.decide(self.browser, part="map")
        before = self.view()["events"]
        result = self.send_back(self.pl)
        self.assertEqual(result, {"status": "rejected", "regeneration": "requested"})
        self.assertEqual(result, self.send_back(self.pl))
        self.assertEqual(self.view()["events"], before)
        private_receipts = [
            e for e in self.view(self.pl)["events"] if "模板已打回" in e["text"]
        ]
        self.assertEqual(len(private_receipts), 1)
        self.assertFalse(self.plans()["reviews"])
        (pending,) = self.plans(self.pl)["requests"]
        self.assertEqual(set(pending), {"regeneration", "id"})
        self.assertFalse(self.plans()["requests"])
        self.rejected(403, self.browser, "game.encounter_cancel", {"id": pending["id"]})
        self.rejected(403, self.pl, "game.encounter_request", self.request)
        self.rejected(400, self.pl, fixtures.REVIEW, dict(self.vote, decision="reject"))
        job, prompt = self.fetch()
        self.assertEqual(pending["id"], job["encounterRequest"])
        self.assertEqual(prompt["request"]["reviewPart"], "cards")
        self.assertIn("需要保密的建议", prompt["request"]["feedback"])
        self.assertEqual(prompt["request"]["brief"], "秘密委托")
        self.assertEqual(len(prompt["previous"]["units"]), 3)
        self.assertEqual(prompt["previous"]["map"]["rows"], self.cmd["map"]["rows"])
        self.assertTrue(prompt["previous"]["units"][1]["hidden"])
        self.assertEqual(len(self.server.state()["jobs"]), 1)
        for who in (self.browser, self.pl):
            text = json.dumps(self.view(who), ensure_ascii=False)
            for secret in ("需要保密的建议", "私密备注", "秘密委托", "暗哨"):
                self.assertNotIn(secret, text)
        for op, data in [
            ("chat.send", dict(channel="ic", text="不准发言")),
            ("game.next", {}),
            ("game.encounter_prepare", self.cmd),
        ]:
            with self.assertRaises(client.HTTPFailure) as denied:
                self.server.action(op, data, "not-" + op, job=job["id"])
            self.assertEqual(403, denied.exception.status)
        data = dict(self.cmd, request=pending["id"])
        for n, variant in enumerate(("drop", "reveal")):
            bad = deepcopy(data)
            if variant == "drop":
                del bad["units"][1]
            else:
                bad["units"][1]["hidden"] = False
            with self.assertRaises(client.HTTPFailure) as denied:
                self.server.action(
                    "game.encounter_prepare", bad, "bad-" + str(n), job=job["id"]
                )
            self.assertEqual(400, denied.exception.status)
        result = self.server.action(
            "game.encounter_prepare", data, "correct", job=job["id"]
        )
        self.server.action(
            "bridge.reply", dict(job=job["id"], text="需要保密的建议"), "finish"
        )
        self.assertFalse(self.server.state()["jobs"])
        (review,) = self.plans()["reviews"]
        self.assertNotEqual(self.vote["revision"], review["revision"])
        self.assertEqual(review["revision"], result["revision"])
        self.assertFalse(review["mapApproved"])
        self.assertFalse(review["playersApproved"])
        self.assertFalse(self.view()["scenes"]["items"])
        self.assertEqual(
            [e for e in before if e["channel"] == "ic"],
            [e for e in self.view()["events"] if e["channel"] == "ic"],
        )
        self.assertNotIn(
            "需要保密的建议", json.dumps(self.view(self.pl), ensure_ascii=False)
        )

    def test_original_map_reviewer_can_request_or_cancel_without_a_chat_turn(self):
        self.prepare()
        self.assertEqual(
            self.send_back(self.browser, "map", reason="", regenerate=True)[
                "regeneration"
            ],
            "requested",
        )
        (pending,) = self.plans()["requests"]
        self.assertEqual(set(pending), {"id", "regeneration"})
        self.browser.action(
            self.room_id, "game.encounter_cancel", dict(id=pending["id"])
        )
        self.assertFalse(self.server.state()["jobs"])
        self.assertFalse(self.plans()["requests"])

    def test_previously_hidden_card_stays_hidden_on_replacement(self):
        self.human("seat.update", dict(seat=self.kp, role="kp"))
        self.human("game.card_create", dict(id="sentry", name="哨兵", npc=True))
        self.human("game.card_visibility", dict(card="sentry", public=True))
        self.assertIn("sentry", [c["id"] for c in self.view(self.pl)["game"]["cards"]])
        self.human("seat.update", dict(seat=self.kp, role="pl"))
        self.human("ai.wake", dict(seat=self.seat))
        (job,) = self.server.state()["jobs"]
        draft = deepcopy(self.cmd)
        draft["map"]["fog"] = False
        draft["units"][1] = dict(card="sentry", at="C2", hidden=True, score=10)
        initial = self.server.action(
            "game.encounter_prepare", draft, "original", job=job["id"]
        )
        self.server.action(
            "bridge.reply", dict(job=job["id"], text="待复查"), "initial-done"
        )
        self.vote = dict(id=initial["id"], revision=initial["revision"])
        self.send_back(self.pl)
        job, prompt = self.fetch()
        draft["request"] = prompt["request"]["id"]
        draft["units"][1].pop("hidden")
        self.server.action("game.encounter_prepare", draft, "redo", job=job["id"])
        self.server.action(
            "bridge.reply", dict(job=job["id"], text="待复查"), "redo-done"
        )
        (view,) = self.plans()["reviews"]
        self.assertNotIn("哨兵", str(view["map"]))
        self.assertEqual(len(view["map"]["tokens"]), 2)

    def test_no_return_without_intent(self):
        for msg in (
            "",
            "不要重新生成",
            "暂时不用重做",
            "请核对",
            "如何重新生成？",
            "暂不重新生成",
            "先不重做",
            "没让你重新生成",
            "重新生成就不必了",
            "需要重新生成吗",
        ):
            self.assertFalse(reviews.wants_revision(msg))
        for msg in (
            "请重新生成",
            "麻烦重做一下",
            "请重新制作",
            "请再生成一份",
            "请重新生成，不要改地图",
            "不用回复，请重新生成",
            "先别动地图，请重新生成角色动作",
            "请重新生成时别漏掉熊地精",
            "请重新生成不要改地图",
        ):
            self.assertTrue(reviews.wants_revision(msg))
        self.prepare()
        result = self.send_back(self.pl, regenerate=False)
        self.assertEqual(result, {"status": "rejected"})
        self.assertFalse(self.server.state()["jobs"])

    def test_waits_for_existing_preparation_and_does_not_replace_it(self):
        self.prepare()
        first = self.browser.action(
            self.room_id, "game.encounter_request", self.request
        )
        (previous,) = self.server.state()["jobs"]
        self.assertEqual(first["id"], previous["encounterRequest"])
        result = self.send_back(self.pl)
        self.assertEqual(result["regeneration"], "queued")
        self.assertEqual(
            [previous["id"]], [j["id"] for j in self.server.state()["jobs"]]
        )
        self.server.action(
            "bridge.reply", dict(job=previous["id"], text="不应发布"), "finish"
        )
        job, prompt = self.fetch()
        self.assertNotEqual(first["id"], job["encounterRequest"])
        self.assertIn("需要保密", prompt["request"]["feedback"])
        self.assertEqual(len(self.server.state()["jobs"]), 1)

    def test_cancel_queued_revision_preserves_current_job(self):
        self.prepare()
        first = self.browser.action(
            self.room_id, "game.encounter_request", self.request
        )
        (current,) = self.server.state()["jobs"]
        self.assertEqual(first["id"], current["encounterRequest"])
        self.assertEqual(self.send_back(self.pl)["regeneration"], "queued")
        (queued,) = self.plans(self.pl)["requests"]
        self.pl.action(self.room_id, "game.encounter_cancel", dict(id=queued["id"]))
        self.assertFalse(self.plans(self.pl).get("requests"))
        self.assertEqual(
            [current["id"]], [j["id"] for j in self.server.state()["jobs"]]
        )
        self.server.action(
            "bridge.reply", dict(job=current["id"], text="完成"), "finish"
        )
        self.assertFalse(self.server.state()["jobs"])

    def test_revoked_reviewer_cannot_leave_a_live_request(self):
        self.prepare()
        self.send_back(self.pl)
        self.human("seat.update", dict(seat=self.pc, role="observer"))
        self.assertFalse(self.server.state()["jobs"])
        self.assertFalse(self.plans(self.pl).get("requests"))
