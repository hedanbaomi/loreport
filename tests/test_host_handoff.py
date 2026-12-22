"""Host turn authority and access refresh using disposable HTTP rooms."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from urllib.error import HTTPError

from bridge import client, turn_context, wake, wake_transports
from storage import uid
from test_auto_host import player


class CombatHostHandoffTests(TestCase):
    def setUp(self):
        from test_wake_mentions import WakeMentionTests

        self.site = t = WakeMentionTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.bot = t.act("seat.add", name="主持", role="kp")
        self.sid = self.bot["seat"]
        self.lease = t.connect(self.bot)
        self.server = client.Server(t.user.base)
        self.server.lease = self.lease
        self.addCleanup(self.server.close)
        self.url = "/api/rooms/" + t.rid
        self.owner = t.user.api(self.url)["me"]["id"]
        self.pl = player(t.user, t.rid)
        self.pc = self.pl.api(self.url)["me"]["id"]
        t.act("game.unit_batch", units=[
            dict(id="pc", seat=self.pc, name="冒险者", score=25),
            dict(id="next", name="一号守卫", score=19),
            dict(id="last", name="二号守卫", score=17),
        ])
        t.act("game.mode", mode="combat")
        t.act("game.next")

    def view(self):
        return self.site.user.api(self.url)["game"]

    def jobs(self):
        return self.site.jobs(self.lease)

    def say(self, text):
        return self.pl.action(self.site.rid, "chat.send", dict(channel="ic", text=text, mentions=[self.sid]))

    def act(self, job, op="game.next", data=None, key=None):
        return self.server.action(op, data or {}, key or uid(), job["id"])

    def blocked(self, job, op="game.next", *, code=None, data=None):
        with self.assertRaises(client.HTTPFailure) as err:
            self.act(job, op, data)
        self.assertEqual(err.exception.status, 403)
        if code:
            self.assertEqual(err.exception.diagnostic(op)["errorCode"], code)

    def finish(self, job):
        return self.site.reply(self.lease, job["id"], "裁定完成")

    def to_npc(self):
        self.pl.action(self.site.rid, "game.end_turn", {})
        ref, = self.jobs()
        self.assertEqual(ref["combatHost"], "advance")
        self.act(ref)
        self.finish(ref)
        self.assertEqual(self.view()["current"], "next")

    def test_unassigned_npc_advances_once_after_actual_player_end(self):
        self.to_npc()
        self.say("请裁定守卫的突袭回合")
        state = self.server.state()
        job, = state["jobs"]
        self.assertEqual(job["combatHost"], "npc")
        turn = {"job": job, "context": {"snapshot": state["view"]}}
        for prompt in (json.loads(wake_transports._prompt(turn)), turn_context.project(turn, {})):
            self.assertEqual(prompt["job"]["combatHost"], "npc")
            guide = prompt["context"]["combatGuide"]
            self.assertIn("game.next", guide)
            self.assertIn("NPC", guide)
            self.assertNotIn("Wait for explicit End Turn", guide)
        key = uid()
        self.act(job, key=key)
        self.act(job, key=key)
        self.blocked(job)
        self.assertEqual(self.view()["current"], "last")
        self.finish(job)
        self.assertFalse(self.jobs())
        self.assertFalse(self.view()["ended"])

    def test_player_proxy_card_and_response_are_protected(self):
        self.say("继续")
        pc_job, = self.jobs()
        self.assertEqual(pc_job["combatHost"], "ruling")
        self.blocked(pc_job, code="player_turn")
        self.finish(pc_job)
        self.to_npc()
        t = self.site
        t.act("game.card_create", seat=self.pc, id=self.pc, name="冒险者")
        for data in ({"controller": self.pc}, {"seat": self.pc}, {"card": self.pc}):
            with self.subTest(binding=data):
                t.act("game.unit", id="next", **data)
                self.say("玩家仍有行动")
                job, = self.jobs()
                self.assertEqual(job["combatHost"], "ruling")
                self.blocked(job)
                self.finish(job)
                self.assertEqual(self.view()["current"], "next")
                t.act("game.unit", id="next", **{key: None for key in data})
        self.say("开启临时响应")
        job, = self.jobs()
        t.act("game.reaction", seat=self.pc, reason="闪避")
        self.blocked(job, code="player_response")
        self.pl.action(t.rid, "game.end_turn", {})
        self.blocked(job)
        self.finish(job)
        self.assertEqual(self.view()["current"], "next")

    def test_npc_authority_never_survives_reassignment_or_late_inputs(self):
        self.to_npc()
        t = self.site
        self.say("请先裁定守卫")
        job, = self.jobs()
        t.act("game.unit", id="next", controller=self.pc)
        self.blocked(job, code="player_turn")
        t.act("game.unit", id="next", controller=None)
        self.blocked(job)
        self.finish(job)
        self.say("守卫继续")
        first, = self.jobs()
        self.say("补充一条")
        self.blocked(first, code="host_followup")
        self.finish(first)
        last, = self.jobs()
        self.assertEqual(last["text"], "补充一条")
        self.act(last)
        self.finish(last)
        self.assertEqual(self.view()["current"], "last")
        self.assertFalse(self.jobs())

    def test_staged_npc_next_rechecks_authority_and_accepts_only_one_step(self):
        self.to_npc()
        t = self.site
        t.act("seat.update", seat=self.sid, draft=True)
        self.say("一号守卫结束")
        job, = self.jobs()
        self.assertTrue(self.act(job)["staged"])
        self.blocked(job)
        self.finish(job)
        t.act("game.unit", id="next", controller=self.pc)
        with self.assertRaises(HTTPError):
            t.act("ai.draft", id=job["id"], approve=True)
        self.assertEqual(self.view()["current"], "next")
        t.act("ai.draft", id=job["id"], approve=False)
        t.act("game.unit", id="next", controller=None)
        self.say("核实之后继续")
        job, = self.jobs()
        self.assertTrue(self.act(job)["staged"])
        self.finish(job)
        t.act("ai.draft", id=job["id"], approve=True)
        self.assertEqual(self.view()["current"], "last")
        self.assertFalse(self.jobs())

    def test_actual_proxy_session_cannot_revive_an_old_npc_authorization(self):
        t = self.site
        self.to_npc()
        self.say("安排守卫的行动")
        job, = self.jobs()
        self.assertEqual(job["combatHost"], "npc")
        t.act("game.proxy", id="next")
        self.blocked(job, code="ruling_only")
        t.act("game.proxy", id=None)
        self.blocked(job, code="ruling_only")
        self.finish(job)
        self.say("重新核对回合")
        fresh, = self.jobs()
        self.assertEqual(fresh["combatHost"], "npc")
        self.act(fresh)
        self.finish(fresh)
        self.assertEqual(self.view()["current"], "last")

    def test_staged_advance_is_terminal_even_for_a_legacy_malformed_draft(self):
        from storage import load_room, save

        t = self.site
        self.to_npc()
        t.act("seat.update", seat=self.sid, draft=True)
        self.say("守卫已经行动完毕")
        job, = self.jobs()
        self.assertTrue(self.act(job)["staged"])
        self.blocked(job, "game.roll", data={"expression": "1d6"})
        self.finish(job)
        with t.db.transaction(True) as con:
            room = load_room(con, t.rid)
            room["scheduler"]["drafts"][job["id"]]["intents"].append(
                {"op": "game.roll", "data": {"expression": "1d6"}})
            save(con, room)
        with self.assertRaises(HTTPError) as err:
            t.act("ai.draft", id=job["id"], approve=True)
        self.assertEqual(err.exception.code, 403)
        self.assertEqual((self.view()["current"], self.view()["rolls"]), ("next", []))

    def test_access_refresh_drops_unevaluated_intents_but_preserves_original_input(self):
        t = self.site
        self.to_npc()
        t.act("seat.update", seat=self.sid, draft=True)
        self.say("请处理守卫动作")
        old, = self.jobs()
        self.assertTrue(self.act(old, "game.roll", {"expression": "1d6"})["staged"])
        self.assertTrue(self.act(old)["staged"])
        t.act("seat.update", seat=self.owner, role="assistant", permissions=["combat", "map"])
        fresh, = self.jobs()
        self.assertNotEqual(old["id"], fresh["id"])
        self.assertEqual(old["event"], fresh["event"])
        self.finish(fresh)
        draft, = t.user.api(self.url)["drafts"]
        self.assertEqual(draft["intents"], [])
        t.act("ai.draft", id=draft["id"], approve=True)
        self.assertEqual((self.view()["current"], self.view()["rolls"]), ("next", []))

    def test_access_change_expires_an_already_submitted_npc_draft(self):
        t = self.site
        self.to_npc()
        t.act("seat.update", seat=self.sid, draft=True)
        self.say("核实后继续")
        job, = self.jobs()
        self.act(job)
        self.finish(job)
        t.act("seat.update", seat=self.owner, role="assistant", permissions=["combat", "map"])
        with self.assertRaises(HTTPError):
            t.act("ai.draft", id=job["id"], approve=True)
        fresh, = self.jobs()
        self.assertEqual(fresh["event"], job["event"])
        self.assertEqual(self.view()["current"], "next")
        self.assertTrue(self.act(fresh)["staged"])
        self.finish(fresh)
        t.act("ai.draft", id=fresh["id"], approve=True)
        self.assertEqual(self.view()["current"], "last")
        self.assertFalse(self.jobs())

    def player_turn(self, *, draft):
        t = self.site
        ai = t.seat("守卫玩家", draft=draft)
        lease = t.connect(ai)
        t.act("game.unit", id="next", seat=ai["seat"])
        self.to_npc()
        job, = t.jobs(lease)
        self.assertEqual(job["decision"], "combat")
        return lease, job

    def test_player_draft_reissued_without_applying_the_old_end_intent(self):
        t = self.site
        lease, previous = self.player_turn(draft=True)
        t.bridge(lease, "game.end_turn", previous["id"])
        t.reply(lease, previous["id"], "第一次草稿")
        t.act("seat.update", seat=self.owner, role="assistant", permissions=["map", "combat"])
        with self.assertRaises(HTTPError):
            t.act("ai.draft", id=previous["id"], approve=True)
        fresh, = t.jobs(lease)
        self.assertEqual((fresh["wakeReason"], fresh["decision"]), ("turn", "combat"))
        self.assertNotIn("第一次草稿", json.dumps(fresh, ensure_ascii=False))
        self.assertNotEqual(fresh["id"], previous["id"])
        self.assertFalse(self.view()["ended"])
        t.bridge(lease, "game.end_turn", fresh["id"])
        t.reply(lease, fresh["id"], "再次确认结束")
        self.assertFalse(self.view()["ended"])
        t.act("ai.draft", id=fresh["id"], approve=True)
        self.assertTrue(self.view()["ended"])
        advance, = self.jobs()
        self.assertEqual(advance["combatHost"], "advance")

    def test_committed_player_die_can_only_be_followed_by_a_new_explicit_end(self):
        t = self.site
        lease, previous = self.player_turn(draft=False)
        t.bridge(lease, "game.roll", previous["id"], expression="1d6")
        t.bridge(lease, "game.end_turn", previous["id"])
        t.act("seat.update", seat=self.owner, role="assistant", permissions=["map", "combat"])
        with self.assertRaises(HTTPError):
            t.reply(lease, previous["id"])
        fresh, = t.jobs(lease)
        self.assertTrue(fresh["finishOnly"])
        self.assertEqual(fresh["decision"], "combat")
        self.assertFalse(self.view()["ended"])
        state = t.user.api("/api/bridge/state", token=lease)
        turn = dict(job=fresh, context=dict(snapshot=state["view"]))
        for prompt in (json.loads(wake_transports._prompt(turn)), turn_context.project(turn, {})):
            self.assertTrue(prompt["job"]["finishOnly"])
            self.assertIn("game.end_turn", prompt["job"]["text"])
        for op, data in [("game.roll", {"expression": "1d6"}), ("game.next", {}),
                         ("chat.send", {"channel": "ic", "text": "不能代发"})]:
            with self.assertRaises(HTTPError) as err:
                t.bridge(lease, op, fresh["id"], **data)
            self.assertEqual(err.exception.code, 403)
        self.assertEqual(len(self.view()["rolls"]), 1)
        self.assertFalse(self.jobs())
        t.bridge(lease, "game.end_turn", fresh["id"])
        self.assertFalse(self.view()["ended"])
        t.reply(lease, fresh["id"], "已核对并结束")
        self.assertTrue(self.view()["ended"])
        advance, = self.jobs()
        self.assertEqual(advance["combatHost"], "advance")
        self.act(advance)
        self.finish(advance)
        self.assertEqual(self.view()["current"], "last")
        self.assertFalse(t.jobs(lease))

    def test_free_host_draft_is_reissued_without_old_roll_after_access_change(self):
        t = self.site
        t.act("game.mode", mode="free")
        t.act("seat.update", seat=self.sid, draft=True)
        self.pl.action(t.rid, "game.roll", {"expression": "1d20"})
        self.say("请核对之前的结果")
        old, = self.jobs()
        self.assertTrue(old["hostBatch"][0]["combatRoll"])
        self.assertTrue(self.act(old, "game.roll", {"expression": "1d6"})["staged"])
        self.finish(old)
        t.act("seat.update", seat=self.owner, role="assistant", permissions=["combat", "map"])
        with self.assertRaises(HTTPError) as err:
            t.act("ai.draft", id=old["id"], approve=True)
        self.assertEqual(err.exception.code, 404)
        self.assertEqual(len(self.view()["rolls"]), 1)
        fresh, = self.jobs()
        self.assertNotEqual(fresh["id"], old["id"])
        for field in ("event", "hostBatch", "wakeReason", "wakeBy"):
            self.assertEqual(fresh[field], old[field])
        self.assertNotIn("combatHost", fresh)
        self.finish(fresh)
        draft, = t.user.api(self.url)["drafts"]
        self.assertFalse(draft["intents"])
        self.assertEqual(draft["id"], fresh["id"])
        t.act("ai.draft", id=fresh["id"], approve=True)
        self.assertEqual(len(self.view()["rolls"]), 1)
        self.assertFalse(self.jobs())

    def test_manual_wake_protects_player_card_even_without_seat_or_controller(self):
        self.to_npc()
        t = self.site
        t.act("game.card_create", seat=self.pc, id=self.pc, name="冒险者")
        t.act("game.unit", id="next", card=self.pc)
        for draft in (False, True):
            t.act("seat.update", seat=self.sid, draft=draft)
            task = t.act("ai.wake", seat=self.sid)
            self.assertTrue(task["woken"])
            job, = self.jobs()
            self.assertEqual(job["wakeReason"], "manual")
            for op, data in (("game.next", {}), ("game.end_turn", {}), ("game.focus", {"id": "last"}),
                             ("game.mode", {"mode": "free"}), ("game.unit", {"id": "next", "card": None})):
                with self.subTest(op=op, draft=draft):
                    self.blocked(job, op, data=data)
            self.finish(job)
            if draft:
                t.act("ai.draft", id=job["id"], approve=True)
            self.assertEqual(self.view()["current"], "next")
            self.assertFalse(self.view()["ended"])

    def refreshed_reaction(self):
        t = self.site
        lease, first = self.player_turn(draft=False)
        sid = first["seat"]
        t.act("game.reaction", seat=sid, reason="使用自己的反应")
        reaction, = t.jobs(lease)
        t.bridge(lease, "game.roll", reaction["id"], expression="1d6")
        t.act("seat.update", seat=sid, draft=True)
        t.act("seat.update", seat=self.owner, role="assistant", permissions=["combat", "map"])
        fresh, = t.jobs(lease)
        self.assertTrue(fresh["finishOnly"])
        self.assertEqual(self.view()["reaction"]["seat"], sid)
        self.assertTrue(t.bridge(lease, "game.end_turn", fresh["id"])["staged"])
        return lease, fresh["id"]

    def test_reaction_finish_may_only_be_staged_once_after_access_change(self):
        t = self.site
        lease, key = self.refreshed_reaction()
        api = client.Server(t.user.base)
        self.addCleanup(api.close)
        api.lease = lease
        with self.assertRaises(client.HTTPFailure) as err:
            api.action("game.end_turn", {}, uid(), key)
        self.assertEqual(err.exception.status, 403)
        self.assertEqual(err.exception.diagnostic("game.end_turn")["errorCode"], "end_already_staged")
        t.reply(lease, key, "仅结束临时响应")
        t.act("ai.draft", id=key, approve=True)
        self.assertFalse(self.view()["reaction"])
        self.assertFalse(self.view()["ended"])
        self.assertEqual(self.view()["current"], "next")
        self.assertEqual(len(self.view()["rolls"]), 1)
        self.assertFalse(self.jobs())

    def test_approval_rejects_duplicate_end_in_an_old_reaction_draft(self):
        from storage import load_room, save

        t = self.site
        lease, key = self.refreshed_reaction()
        t.reply(lease, key, "仅结束临时响应")
        with t.db.transaction(True) as con:
            room = load_room(con, t.rid)
            room["scheduler"]["drafts"][key]["intents"].append({"op": "game.end_turn", "data": {}})
            save(con, room)
        with self.assertRaises(HTTPError) as err:
            t.act("ai.draft", id=key, approve=True)
        self.assertEqual(err.exception.code, 403)
        self.assertTrue(self.view()["reaction"])
        self.assertFalse(self.view()["ended"])
        self.assertEqual(len(self.view()["rolls"]), 1)

    def test_manual_wake_does_not_follow_an_ai_into_a_different_role(self):
        t = self.site
        t.act("game.mode", mode="free")
        old = t.act("ai.wake", seat=self.sid)
        self.assertTrue(old["woken"])
        self.say("请主持补充裁定")
        t.act("seat.update", seat=self.sid, role="pl")
        self.assertFalse(self.jobs())
        with self.assertRaises(HTTPError) as err:
            t.reply(self.lease, old["job"], "不能投递的旧回复")
        self.assertEqual(err.exception.code, 403)
        fresh = t.act("ai.wake", seat=self.sid)
        self.assertTrue(fresh["woken"])
        job, = self.jobs()
        self.assertEqual(job["id"], fresh["job"])
        self.assertNotIn("combatHost", job)
        t.reply(self.lease, job["id"], "新身份的新回复")
        self.assertFalse(self.jobs())

    def test_new_authority_reissues_uncommitted_work_and_releases_the_real_handoff(self):
        self.to_npc()
        t = self.site
        self.say("有一件事请裁定")
        with TemporaryDirectory() as temp:
            adapter = client.FileAdapter(Path(temp) / "exchange", strict_access=True)
            listener = wake.Listener(SimpleNamespace(session="same-worker"), {"agent": "webhook"}, Path(temp))

            def receive():
                state = self.server.state()
                job, = state["jobs"]
                job["step"] = 0
                adapter.access_revision = state["view"]["accessRevision"]
                return dict(job=job, target={"room": t.rid, "seat": self.sid, "generation": 1},
                            key=adapter.exchange_key(job), context={"snapshot": state["view"]})

            old = receive()
            self.assertEqual(listener.prepare_turn(old)[0], 1)
            listener.mark(old, "dispatching", 1)
            t.act("seat.update", seat=self.owner, role="assistant", permissions=["combat", "map"])
            updated = receive()
            self.assertNotEqual(wake.scope(old), wake.scope(updated))
            listener.mark(old, "cancelled", 1)
            self.assertEqual(old["job"]["event"], updated["job"]["event"])
            self.assertNotEqual(wake.job_identity(old), wake.job_identity(updated))
            self.assertEqual(listener.prepare_turn(updated)[0], 1)
            with self.assertRaises(HTTPError):
                self.finish(old["job"])
            self.blocked(old["job"])
            t.act("game.end_turn")
            self.say("最后还有补充")
            t.act("seat.update", seat=self.owner, permissions=["map", "combat", "cards"])
            refreshed = receive()
            self.assertEqual(listener.prepare_turn(refreshed)[0], 1)
            self.assertNotEqual(refreshed["job"]["id"], updated["job"]["id"])
            self.blocked(refreshed["job"])
            self.finish(refreshed["job"])
        follow, = self.jobs()
        self.assertEqual((follow["combatHost"], follow["text"]), ("referee", "最后还有补充"))
        self.act(follow)
        self.finish(follow)
        self.assertEqual(self.view()["current"], "last")
        self.assertFalse(self.jobs())

    def test_no_replay_after_committed_roll_or_successful_next_during_access_change(self):
        t = self.site
        self.say("这次攻击请主持掷骰")
        first, = self.jobs()
        self.act(first, "game.roll", {"expression": "1d6"})
        self.pl.action(t.rid, "game.end_turn", {})
        t.act("seat.update", seat=self.owner, role="assistant", permissions=["combat", "map"])
        after, = self.jobs()
        self.assertEqual(after["combatHost"], "advance")
        self.assertNotEqual(first["id"], after["id"])
        self.blocked(first, "game.roll", data={"expression": "1d6"})
        self.act(after)
        t.act("seat.update", seat=self.owner, role="kp")
        self.assertFalse(self.jobs())
        self.blocked(after)
        self.assertEqual(len(self.view()["rolls"]), 1)
        self.assertEqual(self.view()["current"], "next")
        self.say("轮到守卫")
        fresh, = self.jobs()
        self.assertEqual(fresh["text"], "轮到守卫")
        self.finish(fresh)

    def test_referee_refreshes_without_double_releasing_late_input(self):
        t = self.site
        self.pl.action(t.rid, "game.end_turn", {})
        ref, = self.jobs()
        self.say("有人补充目标")
        t.act("seat.update", seat=self.owner, role="assistant", permissions=["combat"])
        refreshed, = self.jobs()
        self.assertNotEqual(ref["id"], refreshed["id"])
        self.blocked(ref)
        self.blocked(refreshed, code="host_followup")
        self.finish(refreshed)
        follow, = self.jobs()
        self.assertEqual((follow["text"], follow["combatHost"]), ("有人补充目标", "referee"))
        self.act(follow)
        self.finish(follow)
        self.assertFalse(self.jobs())


class PackagedHandoffTests(TestCase):
    def test_downloaded_worker_reissues_during_npc_thinking_without_restarting(self):
        from test_portable_bridge import PortableBridgeTests

        site = PortableBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        pl = player(site.owner, site.a)
        bot = site.owner.api("/api/agents", {"name": "主持", "requestId": uid()})
        site.start(bot)
        sid = site.owner.api(site.agent + "/room", {"room": site.a, "role": "kp"})["activeSeat"]
        site.ready(site.a)
        exchange = wake.Exchange(site.exchange)
        listener = wake.Listener(exchange, {"agent": "webhook"}, site.root)
        url = "/api/rooms/" + site.a
        owner = site.owner.api(url)["me"]["id"]
        pc = pl.api(url)["me"]["id"]

        def act(op, **data):
            return site.owner.action(site.a, op, data)

        def text(message):
            pl.action(site.a, "chat.send", {"channel": "ic", "text": message, "mentions": [sid]})

        def current(unit):
            return pl.api(url)["game"]["current"] == unit

        def respond(turn, message, intents=None):
            payload = {"text": message, "intents": intents or []}
            self.assertEqual(exchange.reply(turn, payload), {"queued": True})

        act("game.unit_batch", units=[
            dict(id="pc", seat=pc, name="旅人", score=25),
            dict(id="guard", name="守卫", score=19),
            dict(id="watch", name="哨兵", score=17),
        ])
        act("game.mode", mode="combat")
        act("game.next")
        pl.action(site.a, "game.end_turn", {})
        end = site.eventually(exchange.poll)
        self.assertEqual(end["job"]["combatHost"], "advance")
        advance = [dict(op="game.next", data={})]
        respond(end, "玩家回合结束", advance)
        site.eventually(lambda: current("guard"))
        text("请继续主持")
        old = site.eventually(lambda: exchange.poll(skip=[end["key"]]))
        self.assertEqual(old["job"]["combatHost"], "npc")
        self.assertEqual(listener.prepare_turn(old)[0], 1)
        listener.mark(old, "dispatching", 1)
        session = exchange.session
        act("seat.update", seat=owner, role="assistant", permissions=["combat", "map"])
        fresh = site.eventually(lambda: exchange.poll(skip=[end["key"], old["key"]]))
        listener.mark(old, "cancelled", 1)
        self.assertEqual(exchange.session, session)
        self.assertNotEqual(old["job"]["id"], fresh["job"]["id"])
        self.assertEqual(old["job"]["event"], fresh["job"]["event"])
        self.assertEqual(listener.prepare_turn(fresh)[0], 1)
        self.assertIn("error", site.tool("reply", key=old["key"], text="不得重复"))
        self.assertEqual(fresh["job"]["combatHost"], "npc")
        respond(fresh, "守卫受突袭，轮到哨兵", advance)
        site.eventually(lambda: current("watch"))
        text("请核对哨兵的行动")
        skip = [end["key"], old["key"], fresh["key"]]
        in_flight = site.eventually(lambda: exchange.poll(skip=skip))
        act("game.end_turn")
        text("补充最后一个细节")
        respond(in_flight, "已核对哨兵")
        last = site.eventually(lambda: exchange.poll(skip=skip + [in_flight["key"]]))
        self.assertEqual((last["job"]["text"], last["job"]["combatHost"]), ("补充最后一个细节", "referee"))
        respond(last, "进入第二轮", advance)
        site.eventually(lambda: current("pc"))
        final = pl.api(url)
        self.assertEqual((final["game"]["round"], final["game"]["ended"]), (2, False))
        self.assertEqual([e["text"] for e in final["events"] if e["seat"] == sid and e["channel"] == "ic"],
                         ["玩家回合结束", "守卫受突袭，轮到哨兵", "已核对哨兵", "进入第二轮"])
        self.assertIsNone(exchange.poll())
