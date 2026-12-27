"""AI host puzzle validation and room/bridge HTTP contracts."""

import json
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from unittest.mock import patch
from urllib.error import HTTPError

import puzzles
import scheduler
from bridge import client
from storage import load_room, uid
from test_auto_host import player


RIDDLE = dict(kind="riddle", title="石门", prompt="说出口令", hint="两词", answer=["Hidden Moon"])
ITEMS = ["日", "月", "星"]
SEQUENCE = dict(RIDDLE, kind="sequence", items=ITEMS, answer=[2, 0, 1])
DIALS = dict(SEQUENCE, kind="dials", start=[1, 0], answer=[2, 2])
SWITCHES = dict(SEQUENCE, kind="switches", linked=True, start=[False] * 3,
                answer=[True, True, False])


class PuzzleValidation(unittest.TestCase):
    def test_bounded_specs_and_public_fields(self):
        for spec in (RIDDLE, SEQUENCE, DIALS, SWITCHES):
            with self.subTest(kind=spec["kind"]):
                public = puzzles.public(puzzles.validate(spec))
                self.assertEqual(public, {k: v for k, v in spec.items() if k != "answer"})
        for spec, changes in (
            (RIDDLE, dict(kind="script")), (RIDDLE, dict(callback="run")),
            (RIDDLE, dict(title="@主持")), (RIDDLE, dict(title="a" * 41)),
            (RIDDLE, dict(prompt="a" * 301)), (RIDDLE, dict(hint="a" * 161)),
            (RIDDLE, dict(answer=[])), (RIDDLE, dict(answer=["a"] * 7)),
            (RIDDLE, dict(answer=["a" * 49])), (SEQUENCE, dict(items=["A", "Ａ", "b"])),
            (SEQUENCE, dict(answer=[1, 1, 2])), (SEQUENCE, dict(answer=[False, 1, 2])),
            (SEQUENCE, dict(items=list("12345678"), answer=list(range(8)))),
            (DIALS, dict(start=[0], answer=[1])), (DIALS, dict(answer=[0, 3])),
            (DIALS, dict(start=[0] * 6, answer=[1] * 6)),
            (DIALS, dict(answer=DIALS["start"])), (SWITCHES, dict(answer=[1, 1, 0])),
            (SWITCHES, dict(linked=1)), (SWITCHES, dict(start=[False])),
        ):
            with self.subTest(kind=spec["kind"], changes=changes), self.assertRaises(ValueError):
                puzzles.validate(dict(spec, **changes))

    def test_linked_switches_require_reachable_target(self):
        # With five linked levers, the leftmost light cannot change alone.
        spec = dict(SWITCHES, items=list("ABCDE"), start=[False] * 5,
                    answer=[True, False, False, False, False])
        with self.assertRaises(ValueError):
            puzzles.validate(spec)
        puzzles.validate(dict(spec, linked=False))
        puzzles.validate(dict(spec, answer=[True, True, False, True, True]))


class PuzzleHTTP(unittest.TestCase):
    def setUp(self):
        from test_wake_mentions import WakeMentionTests

        self.site = t = WakeMentionTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.guest = player(t.user, t.rid)
        self.path = "/api/rooms/" + t.rid
        bot = t.act("seat.add", name="引路人", role="kp")
        self.sid, self.lease = bot["seat"], t.connect(bot)
        self.enterContext(patch.object(scheduler, "HOST_PAUSE", 0))

    @contextmanager
    def denied(self, status=403):
        with self.assertRaises(HTTPError) as err:
            yield
        self.assertEqual(err.exception.code, status)

    def view(self):
        return self.site.user.api(self.path)

    def event(self, eid):
        return next(e for e in self.view()["events"] if e["id"] == eid)

    def reply(self, job, spec=RIDDLE):
        return self.site.bridge(self.lease, "bridge.reply", job, job=job, text="石门紧闭。", puzzle=spec)

    def offer(self, spec=RIDDLE):
        self.site.send("查看机关")
        job, = self.site.jobs(self.lease)
        self.assertEqual(job["puzzleVersion"], 1)
        return job["id"], self.reply(job["id"], spec)

    def publish(self, spec=RIDDLE):
        _, result = self.offer(spec)
        e = self.event(result["eventId"])
        self.assertEqual(e["puzzle"], dict(puzzles.public(spec), status="open"))
        return dict(event=e["id"], version=e["version"])

    def test_private_attempt_public_completion_and_automatic_followup(self):
        t = self.site
        ref = self.publish()
        before = self.guest.api(self.path)
        self.assertEqual(before["events"][-1]["puzzle"], dict(puzzles.public(RIDDLE), status="open"))
        self.assertNotIn("hidden moon", json.dumps(before).lower())
        self.assertNotIn("hidden moon", json.dumps(self.view()).lower())
        miss = uid()
        for _ in range(2):
            self.assertEqual(self.guest.action(t.rid, "puzzle.try", dict(ref, answer="wrong"), miss),
                             {"solved": False})
        after_wrong = self.view()
        self.assertEqual(before["revision"], after_wrong["revision"])
        self.assertEqual(after_wrong["events"], before["events"])
        self.assertNotIn("wrong", json.dumps(after_wrong))
        self.assertFalse(t.jobs(self.lease))
        key = uid()
        for _ in range(2):
            result = self.guest.action(t.rid, "puzzle.try", dict(ref, answer=" Ｈidden   MOON "), key)
            self.assertTrue(result["solved"])
        delta = t.user.api(self.path + "?after=" + str(before["revision"]))
        self.assertTrue(delta["eventsDelta"])
        card, message = delta["events"]
        self.assertEqual(card["id"], ref["event"])
        self.assertEqual(card["puzzle"]["status"], "solved")
        self.assertEqual(card["puzzle"]["solver"], before["me"]["name"])
        self.assertEqual(message["id"], result["eventId"])
        self.assertEqual(message["seat"], before["me"]["id"])
        self.assertEqual(message["text"], "解开了「石门」。")
        state = t.user.api("/api/bridge/state", token=self.lease)
        job, = state["jobs"]
        self.assertEqual(job["event"]["id"], message["id"])
        self.assertFalse(any("puzzle" in e for e in state["view"]["events"]))
        self.assertNotIn("hidden moon", json.dumps(state).lower())
        self.assertNotIn("wrong", json.dumps(state))
        t.reply(self.lease, job["id"], "门开了。")
        self.assertFalse(t.jobs(self.lease))

    def test_competing_answers_and_stale_versions(self):
        t = self.site
        for spec in (SEQUENCE, DIALS, SWITCHES):
            with self.subTest(kind=spec["kind"]):
                ref = self.publish(spec)
                data = dict(ref, answer=spec["answer"])
                with self.denied(400):
                    t.act("puzzle.try", **dict(data, version=ref["version"] + 1))

                def attempt(user):
                    try:
                        return user.action(t.rid, "puzzle.try", data)["solved"]
                    except HTTPError as error:
                        return error.code

                with ThreadPoolExecutor(2) as pool:
                    self.assertCountEqual(pool.map(attempt, (t.user, self.guest)), [True, 400])
                job, = t.jobs(self.lease)
                t.reply(self.lease, job["id"])

    def test_draft_requires_explicit_inclusion(self):
        t = self.site
        t.act("seat.update", seat=self.sid, draft=True)
        for include in (False, None, True):
            job, result = self.offer()
            self.assertEqual(result, {"draftPending": True})
            draft, = self.view()["drafts"]
            self.assertEqual(draft["puzzle"], puzzles.public(RIDDLE))
            self.assertNotIn("hidden moon", json.dumps(draft).lower())
            self.assertFalse(self.guest.api(self.path)["drafts"])
            self.assertFalse(any("puzzle" in e for e in self.view()["events"]))
            options = {} if include is None else {"includePuzzle": include}
            t.act("ai.draft", id=job, approve=True, **options)
            event = self.view()["events"][-1]
            self.assertEqual(event["text"], "石门紧闭。")
            self.assertEqual("puzzle" in event, bool(include))

    def test_access_reissues_only_the_input_not_the_solution(self):
        t = self.site
        t.act("seat.update", seat=self.sid, draft=True)
        old, _ = self.offer()
        guest_id = self.guest.api(self.path)["me"]["id"]
        t.act("seat.update", seat=guest_id, role="observer")
        self.assertFalse(self.view()["drafts"])
        job, = t.jobs(self.lease)
        self.assertNotEqual(old, job["id"])
        with t.db.transaction() as con:
            state = load_room(con, t.rid)
            self.assertNotIn("_puzzle", state["scheduler"]["jobs"][job["id"]])

    def test_roll_does_not_offer_inapplicable_attachment_and_plain_reply_works(self):
        t = self.site
        self.guest.action(t.rid, "game.roll", {"expression": "1d20", "visibility": "public"})
        job, = t.jobs(self.lease)
        self.assertNotIn("puzzleVersion", job)
        self.assertIn("eventId", t.reply(self.lease, job["id"], "骰点已收到。"))

    def test_retiring_an_open_card_frees_the_limit(self):
        t = self.site
        with patch.object(puzzles, "MAX_OPEN", 1):
            for op in ("puzzle.close", "timeline.edit"):
                ref = self.publish()
                t.send("还要继续")
                job, = t.jobs(self.lease)
                self.assertNotIn("puzzleVersion", job)
                t.reply(self.lease, job["id"])
                if op == "puzzle.close":
                    t.act(op, **ref)
                else:
                    t.act(op, event=ref["event"], text="这扇门已经拆掉。")
                with t.db.transaction() as con:
                    self.assertFalse(load_room(con, t.rid).get("_puzzleAnswers"))

    def test_unusable_card_keeps_narrative_without_publishing_payload(self):
        t = self.site
        t.send("查看石门")
        job, = t.jobs(self.lease)
        result = self.reply(job["id"], dict(RIDDLE, answer=[], onClick="not a control"))
        self.assertTrue(result["puzzleOmitted"])
        event = self.event(result["eventId"])
        self.assertEqual(event["text"], "石门紧闭。")
        self.assertNotIn("puzzle", event)
        self.assertFalse(t.jobs(self.lease))

    def test_revisions_permanently_remove_card(self):
        for edits in ((dict(text="改写"),), (dict(hide=True), dict(restore=True))):
            ref = self.publish()
            for edit in edits:
                self.site.act("timeline.edit", event=ref["event"], **edit)
                self.assertNotIn("puzzle", self.event(ref["event"]))
                with self.denied(404):
                    self.site.act("puzzle.try", **ref, answer="Hidden Moon")

    def test_authority_room_and_lifecycle(self):
        t = self.site
        with self.denied():
            t.send("伪造", puzzle=RIDDLE)
        ref = self.publish()
        data = dict(ref, answer="Hidden Moon")
        other = t.user.api("/api/rooms", {"name": "另一团"})["id"]
        with self.denied(404):
            t.user.action(other, "puzzle.try", data)
        with self.denied():
            self.guest.action(t.rid, "puzzle.close", ref)
        seat = self.guest.api(self.path)["me"]["id"]
        t.act("seat.update", seat=seat, role="observer")
        with self.denied():
            self.guest.action(t.rid, "puzzle.try", data)
        for op, field in (("room.settings", "frozen"), ("room.archive", "archived")):
            t.act(op, **{field: True})
            with self.denied():
                t.act("puzzle.try", **data)
            t.act(op, **{field: False})
        t.act("seat.update", seat=seat, role="assistant", permissions=["chat"])
        self.assertTrue(self.guest.action(t.rid, "puzzle.close", ref)["closed"])
        self.assertEqual(self.event(ref["event"])["puzzle"]["status"], "closed")
        with self.denied(400):
            t.act("puzzle.try", **data)
        self.assertTrue(t.act("puzzle.close", **self.publish())["closed"])

    def test_restricted_jobs_and_ai_cannot_attempt(self):
        t = self.site
        ref = self.publish()
        t.send("私下查看", channel=t.thread({"seat": self.sid}), mentions=[self.sid])
        job, = t.jobs(self.lease)
        self.assertNotIn("puzzleVersion", job)
        peer = client.Server(t.user.base)
        self.addCleanup(peer.close)
        peer.lease = self.lease
        with self.assertRaises(client.HTTPFailure) as denied:
            peer.action("bridge.reply", dict(job=job["id"], text="石门紧闭。", puzzle=RIDDLE), uid())
        self.assertEqual(denied.exception.status, 403)
        self.assertEqual(denied.exception.code, "puzzle_unavailable")
        self.assertIn("勿把谜底写进正文", str(denied.exception))
        self.assertNotIn("Hidden Moon", str(denied.exception))
        t.reply(self.lease, job["id"])
        t.send("继续")
        job, = t.jobs(self.lease)
        with self.denied():
            t.bridge(self.lease, "puzzle.try", job["id"], **ref, answer="Hidden Moon")
        t.reply(self.lease, job["id"])

        bot = t.seat("调查员")
        lease = t.connect(bot)
        t.send("查看石门", mentions=[bot["seat"]])
        work, = t.jobs(lease)
        self.assertNotIn("puzzleVersion", work)
        with self.denied():
            t.bridge(lease, "bridge.reply", work["id"], job=work["id"], text="发现机关", puzzle=RIDDLE)
        t.reply(lease, work["id"])
