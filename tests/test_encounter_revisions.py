"""Private encounter revisions on the room HTTP and portable bridge paths."""

import json
import unittest
from copy import deepcopy
from unittest.mock import patch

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
        leaked = deepcopy(draft)
        leaked["units"][1]["at"] = "C3"
        leaked["units"].append(dict(name="哨兵", at="C2", score=10, side="hostile"))
        self.submit_revision(job, leaked, "copy-card", rejected=True)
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
        (restored,) = self.plans(self.pl)["reviews"]
        self.assertNotEqual(restored["revision"], self.vote["revision"])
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

    def submit_revision(self, job, data, key, *, rejected=False):
        payload = dict(data, request=job["encounterRequest"])
        if rejected:
            with self.assertRaises(client.HTTPFailure) as error:
                self.server.action(
                    "game.encounter_prepare", payload, key, job=job["id"]
                )
            self.assertEqual(error.exception.status, 400)
            self.assertFalse(self.plans()["reviews"])
            return
        result = self.server.action(
            "game.encounter_prepare", payload, key, job=job["id"]
        )
        self.server.action(
            "bridge.reply", dict(job=job["id"], text="提交"), "end-" + key
        )
        return result

    def test_hidden_temp_cannot_gain_public_copies_during_revision(self):
        hidden = self.cmd["units"][1]
        self.cmd["units"].append(dict(hidden, at="E2", score=10))
        self.prepare()
        self.send_back(self.pl)
        job, _ = self.fetch()
        for i, name in enumerate(("暗哨", " 暗 哨 ", "暗\u200b哨")):
            # Moving the hidden row elsewhere must not make a public copy legal.
            data = deepcopy(self.cmd)
            data["units"][1]["at"] = "D1"
            data["units"].append(dict(hidden, name=name, hidden=False))
            self.submit_revision(job, data, f"public-{i}", rejected=True)
        self.submit_revision(
            job, dict(self.cmd, units=self.cmd["units"][:-1]), "lost", rejected=True
        )
        updated = list(reversed(self.cmd["units"]))
        updated.append(dict(hidden, hidden=False, name="援军", at="C1"))
        self.submit_revision(job, dict(self.cmd, units=updated), "renew")
        (owner,) = self.plans()["reviews"]
        self.assertEqual({t["at"] for t in owner["map"]["tokens"]}, {"A2", "B1", "C1"})
        for viewer in (self.pl, self.browser):
            self.assertNotIn("暗哨", json.dumps(self.view(viewer), ensure_ascii=False))

    def test_mixed_visibility_names_cannot_exchange_hidden_positions(self):
        self.cmd["units"].append(dict(self.cmd["units"][1], hidden=False, at="E3"))
        self.prepare()
        self.send_back(self.pl)
        job, _ = self.fetch()
        changed = deepcopy(self.cmd)
        changed["units"][1]["hidden"] = False
        changed["units"][-1]["hidden"] = True
        self.submit_revision(job, changed, "swap", rejected=True)
        self.submit_revision(
            job, dict(self.cmd, units=list(reversed(self.cmd["units"]))), "reordered"
        )
        (owner,) = self.plans()["reviews"]
        self.assertEqual(
            [t["at"] for t in owner["map"]["tokens"] if t["name"] == "暗哨"], ["E3"]
        )

    def test_timeout_restores_review_and_invalidates_old_job(self):
        self.prepare()
        self.decide(self.browser, part="map")
        self.send_back(self.pl)
        (job,) = self.server.state()["jobs"]
        with patch("scheduler.time.time", return_value=job["expires"] + 1):
            self.assertFalse(self.server.state()["jobs"])
        (restored,) = self.plans()["reviews"]
        self.assertFalse(restored["mapApproved"])
        self.assertNotEqual(restored["revision"], self.vote["revision"])
        self.assertFalse(self.plans(self.pl).get("requests"))
        with self.assertRaises(client.HTTPFailure) as error:
            self.server.action(
                "game.encounter_prepare",
                dict(self.cmd, request=job["encounterRequest"]),
                "stale",
                job=job["id"],
            )
        self.assertEqual(403, error.exception.status)

    def test_replacement_needs_no_extra_draft_slot(self):
        with patch("encounters.MAX_PLANS", 1):
            self.prepare()
            self.send_back(self.pl)
            job, _ = self.fetch()
            self.submit_revision(job, self.cmd, "replace")
            (replacement,) = self.plans()["reviews"]
            self.assertNotEqual(replacement["id"], self.vote["id"])

    def test_large_revision_reuses_all_units_and_restores_full_core(self):
        self.request["cards"] = []
        self.cmd["units"] = [
            dict(
                name="哨" + str(i),
                at="ABCDE"[i % 5] + str(1 + i // 5),
                score=i,
                core={"属性" + "特" * 11 + str(k): k % 10 for k in range(184)},
            )
            for i in range(15)
        ]
        self.prepare()
        self.send_back(self.browser, "map")
        job, ctx = self.fetch()
        self.assertTrue(ctx["truncated"])
        before = ctx["previous"]["units"]
        self.assertEqual([u["previousIndex"] for u in before], list(range(15)))
        self.assertEqual(
            [u["name"] for u in before], [u["name"] for u in self.cmd["units"]]
        )
        omitted = next(i for i, row in enumerate(before) if "core" not in row)
        self.assertFalse(self.plans()["reviews"])
        rows = [dict(previousIndex=i) for i in reversed(range(15))]
        data = dict(self.cmd, units=rows)
        data["map"] = dict(self.cmd["map"], name="新地形")
        self.submit_revision(job, data, "large")
        (next_plan,) = self.plans()["reviews"]
        self.assertEqual(next_plan["title"], "新地形")
        self.vote.update(id=next_plan["id"], revision=next_plan["revision"])
        self.decide(self.browser, "confirmed", part="map")
        cards = {
            c["name"]: c["core"]
            for c in self.server.state()["view"]["game"]["cards"]
            if c["npc"]
        }
        self.assertEqual(len(cards), 15)
        self.assertEqual(
            cards[before[omitted]["name"]], self.cmd["units"][omitted]["core"]
        )
        self.assertEqual(cards, {row["name"]: row["core"] for row in self.cmd["units"]})

    def test_failed_replacement_preserves_draft_but_not_votes_or_stale_revision(self):
        self.prepare()
        self.decide(self.browser, part="map")
        self.decide(self.browser)
        self.send_back(self.pl)
        job, _ = self.fetch()
        self.assertFalse(self.plans()["reviews"])
        self.rejected(400, self.pl, fixtures.REVIEW, self.vote)
        self.server.action("bridge.reply", dict(job=job["id"], text="不完整"), "failed")
        (again,) = self.plans()["reviews"]
        self.assertEqual(again["id"], self.vote["id"])
        self.assertNotEqual(again["revision"], self.vote["revision"])
        self.assertFalse(again["mapApproved"])
        self.assertEqual(again["playersApproved"], 0)
        self.assertFalse(self.plans(self.pl).get("requests"))
        self.rejected(400, self.pl, fixtures.REVIEW, self.vote)
        self.assertNotIn("暗哨", json.dumps(self.view(), ensure_ascii=False))
        self.vote.update(revision=again["revision"])
        self.send_back(self.pl, key="again")
        (pending,) = self.plans(self.pl)["requests"]
        self.pl.action(self.room_id, "game.encounter_cancel", dict(id=pending["id"]))
        (restored,) = self.plans()["reviews"]
        self.assertNotEqual(again["revision"], restored["revision"])
        self.assertFalse(self.view()["scenes"]["items"])

    def test_reuse_references_are_single_use_and_only_for_this_return(self):
        self.prepare()
        self.send_back(self.pl)
        job, _ = self.fetch()
        rows = [dict(previousIndex=n) for n in (2, 1, 0)]
        for i, altered in enumerate(
            (
                dict(previousIndex=-1),
                dict(previousIndex=True),
                dict(previousIndex=5),
                dict(previousIndex=1, hidden=False),
                dict(previousIndex=1, name="新守卫"),
                dict(previousIndex=1, card=self.kp),
                dict(previousIndex=2, card=self.pc),
            )
        ):
            items = deepcopy(rows)
            items[0 if altered["previousIndex"] == 2 else 1] = altered
            self.submit_revision(
                job,
                dict(self.cmd, units=items),
                "bad" + str(i),
                rejected=True,
            )
        bad = dict(self.cmd, units=[*rows, dict(previousIndex=1, at="E1")])
        self.submit_revision(job, bad, "dup-ref", rejected=True)
        rows[1]["at"] = "D3"
        self.submit_revision(job, dict(self.cmd, units=rows), "moved")
        (again,) = self.plans()["reviews"]
        self.assertNotIn("previousIndex", json.dumps(again))
        self.assertNotIn("暗哨", json.dumps(again, ensure_ascii=False))
        self.assertEqual(again["cards"][0]["actions"][0]["name"], "雾针")
        # Ordinary requests never gain access to a prior draft by index.
        req = self.browser.action(self.room_id, "game.encounter_request", self.request)
        (other,) = self.server.state()["jobs"]
        with self.assertRaises(client.HTTPFailure) as error:
            self.server.action(
                "game.encounter_prepare",
                dict(self.cmd, units=rows, request=req["id"]),
                "unscoped",
                job=other["id"],
            )
        self.assertEqual(error.exception.status, 400)

    def test_private_notes_survive_repeated_reuse_until_explicitly_cleared(self):
        self.prepare()
        original = self.cmd["notes"]
        for i, expected in enumerate((original, original, "")):
            self.send_back(self.pl, key=f"return-notes-{i}")
            job, ctx = self.fetch()
            self.assertEqual(ctx["previous"]["notes"], expected)
            data = dict(self.cmd, units=[dict(previousIndex=n) for n in range(3)])
            if i == 1:
                data["notes"] = ""
            else:
                data.pop("notes")
            current = self.submit_revision(job, data, f"submit-notes-{i}")
            self.vote.update(id=current["id"], revision=current["revision"])
            for actor in (self.browser, self.pl):
                self.assertNotIn(
                    original, json.dumps(self.view(actor), ensure_ascii=False)
                )
