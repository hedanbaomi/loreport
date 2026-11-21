"""Mention scheduling through the room and bridge HTTP APIs."""

import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError

import room
from server import make_server
from storage import load_room, save, uid
from tests.test_room import Player


class WakeMentionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        service = make_server("127.0.0.1", 0, Path(temp.name) / "wake.sqlite")
        worker = threading.Thread(target=service.serve_forever, daemon=True)
        worker.start()
        self.addCleanup(service.server_close)
        self.addCleanup(worker.join, 5)
        self.addCleanup(service.shutdown)
        self.db = service.app.db
        self.user = Player(f"http://127.0.0.1:{service.server_port}")
        self.user.api(
            "/api/register", {"name": "Host", "password": "fixture-wake-password"}
        )
        self.rid = self.user.api("/api/rooms", {"name": "Wake test"})["id"]

    def act(self, op, **data):
        return self.user.action(self.rid, op, data)

    def send(self, text, channel="ic", **data):
        return self.act("chat.send", channel=channel, text=text, **data)["id"]

    def seat(self, name, *, wake=None, draft=False):
        seat = self.act("seat.add", name=name)
        settings = {"draft": True} if draft else {}
        if wake:
            settings["wake"] = wake
        if settings:
            self.act("seat.update", seat=seat["seat"], **settings)
        return seat

    def connect(self, seat):
        credential = seat["credential"]
        manifest = self.user.api("/api/bridge/identify", {"credential": credential})
        return self.user.api(
            "/api/bridge/connect", {"credential": credential, "manifest": manifest}
        )["lease"]

    def jobs(self, lease):
        return self.user.api("/api/bridge/state", token=lease)["jobs"]

    def bridge(self, lease, op, job_id, **data):
        return self.user.api(
            "/api/bridge/action",
            {"id": uid(), "op": op, "job": job_id, "data": data},
            token=lease,
        )

    def reply(self, lease, job, text="checked"):
        return self.bridge(lease, "bridge.reply", job, job=job, text=text)

    def thread(self, *seats):
        return self.act("thread.create", members=[seat["seat"] for seat in seats])[
            "channel"
        ]

    def assert_wake(self, lease, reason, event, *, channel="ic", actor="human"):
        (job,) = self.jobs(lease)
        self.assertEqual(job["wakeReason"], reason)
        self.assertEqual(job["wakeBy"], actor)
        self.assertEqual(job["event"]["id"], event)
        self.assertEqual(job["channel"], channel)
        return job

    def test_exact_text_and_structured_mentions(self):
        short, long = self.seat("GPT"), self.seat("GPT2")
        han, han_long = self.seat("星"), self.seat("星月")
        gpt, gpt2, star, moon = map(self.connect, (short, long, han, han_long))
        self.send("GPT is here. abc@GPT is an address. @GPT23 @星月2")
        for lease in (gpt, gpt2, star, moon):
            self.assertEqual(self.jobs(lease), [])

        event = self.send("请＠星月来，也请 @GPT2来")
        self.assert_wake(gpt2, "mention", event)
        self.assert_wake(moon, "mention", event)
        self.assertEqual(self.jobs(gpt), [])
        self.assertEqual(self.jobs(star), [])

        event = self.send("请你回答", mentions=[short["seat"], short["seat"], {}])
        self.assert_wake(gpt, "mention", event)

    def test_human_mention_replaces_free_work_before_first_bridge_poll(self):
        bot = self.seat("Echo", wake="free")
        self.act("room.settings", publicLimit=1)
        self.send("ordinary chatter")
        with self.db.transaction() as con:
            state = load_room(con, self.rid)
            (old,) = state["scheduler"]["jobs"].values()
            self.assertEqual(old["wakeReason"], "free")

        event = self.send("@Echo 请回答这条")
        lease = self.connect(bot)
        job = self.assert_wake(lease, "mention", event)
        self.assertNotEqual(job["id"], old["id"])
        self.assertEqual(job["text"], "@Echo 请回答这条")
        with self.assertRaises(HTTPError) as rejected:
            self.reply(lease, old["id"])
        self.assertEqual(rejected.exception.code, 403)
        self.reply(lease, job["id"])
        self.assertEqual(self.jobs(lease), [])

    def test_human_mention_replaces_unconsumed_dm_in_another_thread(self):
        bot = self.seat("Echo")
        old_channel, new_channel = self.thread(bot), self.thread(bot)
        self.act("room.settings", privateLimit=1)
        self.send("ordinary private message", old_channel)
        with self.db.transaction() as con:
            state = load_room(con, self.rid)
            (old,) = state["scheduler"]["jobs"].values()
            self.assertEqual(old["wakeReason"], "direct")

        event = self.send("@Echo respond here", new_channel)
        lease = self.connect(bot)
        job = self.assert_wake(lease, "mention", event, channel=new_channel)
        self.assertEqual(job["text"], "@Echo respond here")
        with self.assertRaises(HTTPError) as rejected:
            self.reply(lease, old["id"])
        self.assertEqual(rejected.exception.code, 403)

    def test_human_mention_replaces_unconsumed_ai_mention(self):
        source, target = self.seat("Speaker"), self.seat("Echo")
        speaker, echo = self.connect(source), self.connect(target)
        self.act("ai.wake", seat=source["seat"])
        (manual,) = self.jobs(speaker)
        ai_event = self.bridge(
            speaker, "chat.send", manual["id"], channel="ic", text="@Echo go ahead"
        )["id"]
        ai_job = self.assert_wake(echo, "mention", ai_event, actor="ai")

        event = self.send("@Echo please answer me")
        job = self.assert_wake(echo, "mention", event)
        self.assertNotEqual(job["id"], ai_job["id"])

    def test_unstaged_work_marked_thinking_finishes_before_human_mention(self):
        bot = self.seat("Echo")
        lease = self.connect(bot)
        dm = self.thread(bot)
        seed = self.send("this started generating", dm)
        first = self.assert_wake(lease, "direct", seed, channel=dm)
        self.bridge(lease, "bridge.status", None, status="thinking")
        event = self.send("@Echo next question", dm)

        self.assertEqual(
            self.assert_wake(lease, "direct", seed, channel=dm)["id"], first["id"]
        )
        self.reply(lease, first["id"])
        self.assert_wake(lease, "mention", event, channel=dm)

    def test_committed_work_finishes_before_latest_mention_at_limit_one(self):
        bot = self.seat("Echo", wake="free")
        lease = self.connect(bot)
        self.act("room.settings", publicLimit=1)
        seed = self.send("free task")
        first = self.assert_wake(lease, "free", seed)["id"]
        self.bridge(lease, "game.roll", first, expression="1d6")
        self.send("@Echo first follow-up")
        latest = self.send("@Echo latest follow-up")
        self.send("ordinary conversation after the follow-up", "ooc")
        self.assertEqual(self.assert_wake(lease, "free", seed)["id"], first)
        self.reply(lease, first)
        queued = self.assert_wake(lease, "mention", latest)
        self.reply(lease, queued["id"])
        self.assertEqual(self.jobs(lease), [])
        view = self.user.api(f"/api/rooms/{self.rid}")
        self.assertEqual(len(view["game"]["rolls"]), 1)

    def test_private_mentions_wait_for_review_and_outsiders_get_no_work(self):
        bot, other = self.seat("Echo", draft=True), self.seat("Other")
        lease, other_lease = self.connect(bot), self.connect(other)
        first, second = self.thread(bot), self.thread(bot)
        self.act("room.settings", privateLimit=1)
        event = self.send("private draft seed", first)
        active = self.assert_wake(lease, "direct", event, channel=first)
        self.bridge(lease, "game.roll", active["id"], expression="1d6")
        self.reply(lease, active["id"], "draft awaits approval")

        self.send("@Echo first follow-up", first)
        latest = self.send("@Echo @Other latest private follow-up", second)
        self.assertEqual(self.jobs(lease), [])
        self.assertEqual(self.jobs(other_lease), [])
        view = self.user.api(f"/api/rooms/{self.rid}")
        self.assertEqual([draft["id"] for draft in view["drafts"]], [active["id"]])
        self.act("ai.draft", id=active["id"], approve=False)
        self.assert_wake(lease, "mention", latest, channel=second)
        outsider = self.user.api("/api/bridge/state", token=other_lease)
        self.assertFalse(
            any("latest private" in item["text"] for item in outsider["view"]["events"])
        )

    def test_staged_free_work_and_its_draft_are_retained(self):
        bot = self.seat("Echo", wake="free", draft=True)
        lease = self.connect(bot)
        seed = self.send("free task carrying a draft intent")
        first = self.assert_wake(lease, "free", seed)
        self.bridge(lease, "game.roll", first["id"], expression="1d6")
        latest = self.send("@Echo after the draft")
        self.assertEqual(self.assert_wake(lease, "free", seed)["id"], first["id"])

        self.reply(lease, first["id"])
        self.assertEqual(self.jobs(lease), [])
        view = self.user.api(f"/api/rooms/{self.rid}")
        (draft,) = view["drafts"]
        self.assertEqual(draft["intents"], ["game.roll"])
        self.assertEqual(view["game"]["rolls"], [])
        self.act("ai.draft", id=draft["id"], approve=True)
        self.assert_wake(lease, "mention", latest)
        view = self.user.api(f"/api/rooms/{self.rid}")
        self.assertEqual(len(view["game"]["rolls"]), 1)

    def test_timeline_revision_and_freeze_remove_pending_mentions(self):
        bot = self.seat("Echo")
        lease = self.connect(bot)
        self.act("ai.wake", seat=bot["seat"])
        (manual,) = self.jobs(lease)
        self.assertEqual(manual["wakeReason"], "manual")
        event = self.send("@Echo this will be revised", "ooc")
        self.act("timeline.edit", event=event, text="revised")
        self.reply(lease, manual["id"])
        self.assertEqual(self.jobs(lease), [])

        self.act("ai.wake", seat=bot["seat"])
        self.send("@Echo waiting while busy", "ooc")
        self.act("room.settings", frozen=True)
        self.act("room.settings", frozen=False)
        self.assertEqual(self.jobs(lease), [])

    def test_jobs_without_legacy_wake_metadata_can_still_finish(self):
        bot = self.seat("Echo")
        lease = self.connect(bot)
        dm = self.thread(bot)
        seed = self.send("legacy direct work", dm)
        job = self.assert_wake(lease, "direct", seed, channel=dm)
        with self.db.transaction(True) as con:
            state = load_room(con, self.rid)
            legacy = state["scheduler"]["jobs"][job["id"]]
            del legacy["wakeReason"], legacy["wakeBy"]
            save(con, state)

        event = self.send("@Echo follow-up", dm)
        (legacy,) = self.jobs(lease)
        self.assertNotIn("wakeReason", legacy)
        self.assertEqual(legacy["id"], job["id"])
        self.reply(lease, legacy["id"])
        self.assert_wake(lease, "mention", event, channel=dm)

    def test_agent_can_reenter_but_jobs_from_previous_assignment_stay_cleared(self):
        agent = self.user.api("/api/agents", {"requestId": uid(), "name": "Echo"})
        path = f"/api/agents/{agent['id']}"
        offer = self.user.api(path + "/pair", {"requestId": uid()})
        token = self.user.api("/api/bridge/agent-pair", {"code": offer["code"]})["token"]

        def enter():
            binding = self.user.api("/api/bridge/agent-target", token=token)["target"]
            payload = {
                **{key: binding[key] for key in ("room", "seat", "generation")},
                "manifest": binding,
            }
            lease = self.user.api("/api/bridge/agent-enter", payload, token)["lease"]
            return binding["seat"], lease

        self.user.api(path + "/room", {"room": self.rid})
        seat, lease = enter()
        self.act("ai.wake", seat=seat)
        self.send("@Echo old assignment")
        self.user.api(path + "/room", {"room": room.LOUNGE})
        self.send("@Echo currently absent")
        with self.assertRaises(HTTPError) as rejected:
            self.jobs(lease)
        self.assertEqual(rejected.exception.code, 401)

        self.user.api(path + "/room", {"room": self.rid})
        returned, lease = enter()
        self.assertEqual(returned, seat)
        self.assertEqual(self.jobs(lease), [])
        event = self.send("@Echo current assignment")
        self.assert_wake(lease, "mention", event)


if __name__ == "__main__":
    unittest.main()
