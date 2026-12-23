"""Private review jobs on an isolated HTTP server. No provider or chat prompt."""
import json
import unittest
from urllib.error import HTTPError

from bridge import deepseek_qq, turn_context, wake_transports
from test_auto_host import player
import test_wake_mentions


class PrivateApprovalTests(unittest.TestCase):
    def setUp(self):
        self.site = t = test_wake_mentions.WakeMentionTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        t.act("room.settings", cardApproval=True, map_move_approval=True)
        self.bot = t.act("seat.add", name="引路人", role="kp")
        self.host = self.bot["seat"]
        self.lease = t.connect(self.bot)
        self.pl = player(t.user, t.rid)
        self.path = "/api/rooms/" + t.rid
        self.pid = self.pl.api(self.path)["me"]["id"]
        self.action("game.card_create", name="掌灯人")

    def action(self, op, **args):
        return self.pl.action(self.site.rid, op, args)

    def submit(self, value=7):
        return self.action("game.change", change=dict(kind="core", key="HP", value=value))["requestId"]

    def turn(self):
        state = self.site.user.api("/api/bridge/state", token=self.lease)
        job, = state["jobs"]
        return {"job": job, "context": {"snapshot": state["view"]}}

    def test_submit_alone_wakes_exactly_one_host_and_only_for_this_application(self):
        t = self.site
        other = t.connect(t.act("seat.add", name="第二主持", role="kp"))
        first = self.submit()
        second = self.submit(11)
        turn = self.turn()
        job = turn["job"]
        self.assertEqual(job["approval"], {"kind": "card", "id": first})
        self.assertFalse(t.jobs(other))
        self.assertNotIn("hostBatch", job)
        self.assertIsNone(deepseek_qq.public_material(turn))
        with self.assertRaises(wake_transports.WakeTransportError):
            wake_transports._prompt(turn, public_only=True)
        for prompt in (turn_context.project(turn, {}), json.loads(wake_transports._prompt(turn))):
            self.assertNotIn(second, str(prompt))
            self.assertEqual(prompt["context"]["snapshot"]["game"]["requests"][0]["change"]["value"], 7)
            self.assertIn("approvalGuide", prompt["context"])
            self.assertNotIn("events", prompt["context"])
        for op, body in [("game.review", {"id": second, "approve": True}),
                         ("game.review", {"all": True, "approve": True}),
                         ("game.next", {}), ("chat.send", {"text": "私有内容"}),
                         ("game.roll", {"expression": "1d20"})]:
            with self.subTest(op=op), self.assertRaises(HTTPError):
                t.bridge(self.lease, op, job["id"], **body)
        t.bridge(self.lease, "game.review", job["id"], id=first, approve=True)
        t.reply(self.lease, job["id"], "私下审核，不应出现在场内！")
        self.assertEqual(self.turn()["job"]["approval"]["id"], second)
        view = self.pl.api(self.path)
        self.assertEqual(view["game"]["cards"][0]["core"]["HP"], 7)
        self.assertFalse([e for e in view["events"] if e["channel"] == "ic"])
        self.assertFalse(view["game"]["rolls"])
        self.action("game.request_cancel", id=second)
        self.assertFalse(t.jobs(self.lease))

    def test_teleport_private_review_does_not_approve_without_a_decision(self):
        t = self.site
        sid = t.act("scene.tactical", name="旧港", version=1, rows=[".#..", ".#.."], fog=False,
                    tokens=[dict(name="行者", at="A1", seat=self.pid)])["id"]
        token = self.pl.api(self.path)["scenes"]["items"][0]["tokens"][0]["id"]
        move = {"scene": sid, "id": token, "from": "A1", "teleportTo": "D2", "source": "破碎镜片"}
        self.assertTrue(self.action("scene.move", **move)["pending"])
        turn = self.turn()
        job = turn["job"]
        view = turn_context.project(turn, {})["context"]["snapshot"]
        proposal, = view["scene"]["proposals"]
        self.assertEqual(proposal["id"], job["approval"]["id"])
        self.assertEqual(proposal["source"], "破碎镜片")
        self.assertNotIn("requests", view["game"])
        t.reply(self.lease, job["id"], "我不确定，请交真人处理。")
        self.assertFalse(t.jobs(self.lease))
        self.assertEqual(self.pl.api(self.path)["scenes"]["items"][0]["tokens"][0]["at"], "A1")
        t.act("scene.approve", scene=sid, id=proposal["id"], decision="reject")
        self.action("scene.move", **move)
        job = self.turn()["job"]
        t.bridge(self.lease, "scene.approve", job["id"], scene=sid,
                 id=job["approval"]["id"], decision="accept_teleport")
        t.reply(self.lease, job["id"])
        self.assertEqual(self.pl.api(self.path)["scenes"]["items"][0]["tokens"][0]["at"], "D2")
        self.assertFalse(t.jobs(self.lease))

    def test_busy_story_is_preserved_and_withdrawn_requests_are_skipped(self):
        t = self.site
        t.send("先读壁画", mentions=[self.host])
        story = self.turn()["job"]
        first, second = self.submit(), self.submit(9)
        self.action("game.request_cancel", id=first)
        self.assertEqual(self.turn()["job"]["id"], story["id"])
        t.reply(self.lease, story["id"])
        self.assertEqual(self.turn()["job"]["approval"]["id"], second)
        t.act("game.review", id=second, approve=False)
        self.assertFalse(t.jobs(self.lease))

    def test_draft_decision_stays_pending_until_a_human_confirms(self):
        t = self.site
        t.act("seat.update", seat=self.host, draft=True)
        req = self.submit()
        job = self.turn()["job"]
        answer = t.bridge(self.lease, "game.review", job["id"], id=req, approve=True)
        self.assertTrue(answer["staged"])
        t.reply(self.lease, job["id"], "敏感资料不外发")
        draft, = t.user.api(self.path)["drafts"]
        self.assertNotIn("敏感资料", str(draft))
        self.assertEqual(self.pl.api(self.path)["game"]["requests"][0]["status"], "pending")
        t.act("ai.draft", id=draft["id"], approve=True)
        view = self.pl.api(self.path)
        self.assertEqual(view["game"]["requests"][0]["status"], "approved")
        self.assertFalse([e for e in view["events"] if e["channel"] == "ic"])

    def test_fresh_heartbeat_takes_priority_over_stale_online_host(self):
        from unittest.mock import patch

        t = self.site
        runtime = t.db._runtime
        now = runtime.monotonic()
        with patch.object(runtime, "monotonic", return_value=now + 50):
            available = t.connect(t.act("seat.add", name="在席主持", role="kp"))
            req = self.submit()
            job, = t.jobs(available)
            self.assertEqual(job["approval"]["id"], req)
            self.assertEqual(t.jobs(self.lease), [])

    def test_stale_host_stays_queued_until_a_live_host_connects(self):
        from unittest.mock import patch
        from storage import load_room

        t = self.site
        runtime = t.db._runtime
        with patch.object(runtime, "monotonic", return_value=runtime.monotonic()+52):
            req = self.submit()
            with t.db.transaction() as con:
                scheduler = load_room(con,t.rid)["scheduler"]
                self.assertFalse(scheduler["jobs"])
                queued, = scheduler["encounterQueue"].values()
                self.assertEqual(queued["approval"]["id"], req)
            available = t.connect(t.act("seat.add", name="新主持", role="kp"))
            job, = t.jobs(available)
            self.assertEqual(job["approval"]["id"], req)

    def test_no_recent_or_cached_chat_media_in_review(self):
        from unittest.mock import patch
        from bridge import client, dsh, media
        from test_bridge_media import FakeMediaServer, att_meta, make_png

        self.submit()
        turn = self.turn()
        job, context = turn["job"], turn["context"]
        view = context["snapshot"]
        aid, png = "e" * 24, make_png()
        event = {"id":1000, "channel":"ic", "text":"UNRELATED", "identity":"Alice",
                 "seat":self.pid, "attachments":[att_meta(aid, png)]}
        view["events"] = [event]
        server = FakeMediaServer({aid:(png,"image/png")})
        self.assertEqual(media.prefetch_state_media(server, None, {"jobs":[job], "view":view}), {})
        self.assertFalse(media.select_turn_attachments(job, view)["selected"])
        self.assertEqual(media.prepare_turn_media(server,None,job,view)["requested"], 0)
        with self.assertRaises(media.MediaError):
            media.recall_turn_image(server, None, job, view, 1000, aid)
        stale = {"slots":[{"id":aid, "bytes":png, "eventId":1000, "text":"UNRELATED"}],
                 "omitted":[event], "failed":[]}
        self.assertFalse(media.has_recallable_images(stale, job, view))
        self.assertEqual(dsh._step_images(stale, job), [])
        adapter = client.HTTPAdapter("http://127.0.0.1:1", "fixture")
        adapter._media_env = (server, None, None)
        for extra in ({}, {"_media":stale}):
            with patch.object(adapter, "_infer", return_value={"text":"核对"}) as infer:
                adapter.respond(job, dict(context, **extra))
                self.assertFalse(infer.call_args.kwargs.get("inline_images"))
                self.assertNotIn("UNRELATED", str(infer.call_args))
        self.assertFalse(server.calls)

    def test_review_keeps_public_piece_keys_under_credential_filtering(self):
        t = self.site
        sid = t.act("scene.tactical", name="栈道", version=1, rows=["....","...."], fog=False,
                    tokens=[dict(name="旅人", at="A1", seat=self.pid, size=2, stride=3)])["id"]
        tok = self.pl.api(self.path)["scenes"]["items"][0]["tokens"][0]["id"]
        self.action("scene.move", scene=sid, id=tok, to="C1")
        turn = self.turn()
        for material in (turn_context.project(turn, {}), json.loads(wake_transports._prompt(turn))):
            board = material["context"]["snapshot"]["scene"]
            self.assertEqual(board["proposals"][0]["tokenId"], tok)
            piece = board["piece"]
            self.assertEqual((piece["id"],piece["at"],piece["size"],piece["remaining"]), (tok,"A1",2,3))
            self.assertNotIn("token", board)

    def test_reconnect_and_explicit_opt_out(self):
        t = self.site
        req = self.submit()
        job = self.turn()["job"]
        self.lease = t.connect(self.bot)
        self.assertEqual(self.turn()["job"]["id"], job["id"])
        t.act("seat.update", seat=self.host, wake="manual")
        self.assertFalse(t.jobs(self.lease))
        self.submit(9)
        self.assertFalse(t.jobs(self.lease))
        with self.assertRaises(HTTPError):
            t.bridge(self.lease, "game.review", job["id"], id=req, approve=True)

    def test_offline_delivery_and_withdrawal_before_reconnect(self):
        t = self.site
        t.bridge(self.lease, "bridge.status", None, status="offline")
        first, next_id = self.submit(), self.submit(19)
        self.action("game.request_cancel", id=first)
        self.lease = t.connect(self.bot)
        self.assertEqual(self.turn()["job"]["approval"]["id"], next_id)

    def test_normal_movement_uses_same_queue_and_no_duplicate_on_retry(self):
        t = self.site
        sid = t.act("scene.tactical", name="花园", version=1, rows=["....","...."], fog=False,
                    tokens=[dict(name="旅人", at="A1", seat=self.pid)])["id"]
        token = self.pl.api(self.path)["scenes"]["items"][0]["tokens"][0]["id"]
        data = dict(scene=sid, id=token, to="C1")
        command = {"op":"scene.move", "data":data, "id":"one-walk"}
        self.assertTrue(self.pl.api(self.path+"/action", command)["pending"])
        self.pl.api(self.path+"/action", command)
        turn = self.turn()
        self.assertEqual(len(turn["context"]["snapshot"]["scenes"]["items"][0]["proposals"]), 1)
        req = turn["job"]["approval"]
        self.assertEqual(req["kind"], "move")
        jid = turn["job"]["id"]
        t.bridge(self.lease, "scene.approve", jid, scene=sid, id=req["id"], decision="accept")
        with self.assertRaises(HTTPError):
            t.bridge(self.lease, "scene.approve", jid, scene=sid, id=req["id"], decision="accept")
        t.reply(self.lease, jid)
        self.assertFalse(t.jobs(self.lease))
        self.assertEqual(self.pl.api(self.path)["scenes"]["items"][0]["tokens"][0]["at"], "C1")

    def test_player_withdrawal_retires_an_active_move_job(self):
        t = self.site
        sid = t.act("scene.tactical", name="岔路", version=1, rows=["....","...."], fog=False,
                    tokens=[dict(name="旅人", at="A1", seat=self.pid)])["id"]
        tok = self.pl.api(self.path)["scenes"]["items"][0]["tokens"][0]["id"]
        self.action("scene.move", scene=sid, id=tok, to="D1")
        job = self.turn()["job"]
        req = job["approval"]["id"]
        with self.assertRaises(HTTPError):
            t.act("scene.approve", scene=sid, id=req, decision="withdraw")
        self.action("scene.approve", scene=sid, id=req, decision="withdraw")
        self.assertFalse(t.jobs(self.lease))
        with self.assertRaises(HTTPError):
            t.bridge(self.lease,"scene.approve",job["id"], scene=sid, id=req, decision="accept")
        self.assertEqual(self.pl.api(self.path)["scenes"]["items"][0]["tokens"][0]["at"], "A1")

    def test_draft_is_revoked_with_the_underlying_application(self):
        t = self.site
        t.act("seat.update", seat=self.host, draft=True)
        req = self.submit()
        job = self.turn()["job"]
        t.bridge(self.lease, "game.review", job["id"], id=req, approve=True)
        t.reply(self.lease, job["id"])
        draft, = t.user.api(self.path)["drafts"]
        self.action("game.request_cancel", id=req)
        self.assertFalse(t.user.api(self.path)["drafts"])
        with self.assertRaises(HTTPError):
            t.act("ai.draft", id=draft["id"], approve=True)


class PackagedApprovalTests(unittest.TestCase):
    def test_packaged_worker_wakes_and_returns_private_receipts_without_chat(self):
        from bridge import wake
        from storage import uid
        from test_portable_bridge import PortableBridgeTests

        site = PortableBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        guest = player(site.owner, site.a)
        path = "/api/rooms/" + site.a
        agent = site.owner.api("/api/agents", {"name": "审卡主持", "requestId": uid()})
        site.start(agent)
        host = site.owner.api(site.agent + "/room", {"room": site.a, "role": "kp"})["activeSeat"]
        site.ready(site.a)
        exchange = wake.Exchange(site.exchange)
        site.owner.action(site.a, "room.settings", {"cardApproval": True, "map_move_approval": True})
        guest.action(site.a, "game.card_create", {"name": "提灯人"})
        rid = guest.action(site.a, "game.change", {
            "change": {"kind": "core", "key": "HP", "value": 11}
        })["requestId"]
        turn = site.eventually(exchange.poll)
        self.assertEqual(turn["job"]["seat"], host)
        self.assertEqual(turn["job"]["approval"], {"kind": "card", "id": rid})
        self.assertIsNone(deepseek_qq.public_material(turn))
        exchange.reply(turn, {"text":"私下核对卡片", "continue":True,
            "intents":[{"op":"game.review", "data":{"id":rid, "approve":True}}]})
        follow = site.eventually(lambda: exchange.poll(skip=[turn["key"]]))
        self.assertTrue(follow["job"]["action_receipts"][0]["ok"])
        exchange.reply(follow, {"text":"已检查"})
        site.eventually(lambda: guest.api(path)["game"]["requests"][0]["status"] == "approved")
        owner = guest.api(path)["me"]["id"]
        scene = site.owner.action(site.a, "scene.tactical", {
            "version":1,"name":"天桥","rows":[".#..",".#.."],"fog":False,
            "tokens":[{"at":"A1","seat":owner,"name":"提灯人"}],
        })["id"]
        tid = guest.api(path)["scenes"]["items"][0]["tokens"][0]["id"]
        guest.action(site.a,"scene.move",{"scene":scene,"id":tid,"from":"A1","teleportTo":"D1","source":"塔楼之钥"})
        move = site.eventually(lambda: exchange.poll(skip=[turn["key"], follow["key"]]))
        ref = move["job"]["approval"]
        self.assertEqual(ref["kind"], "move")
        self.assertEqual(turn_context.project(move, {})["context"]["snapshot"]["scene"]["proposals"][0]["source"], "塔楼之钥")
        exchange.reply(move, {"text":"私下确认传送",
            "intents":[{"op":"scene.approve", "data":{"id":ref["id"],"scene":scene,"decision":"accept_teleport"}}]})
        site.eventually(lambda: guest.api(path)["scenes"]["items"][0]["tokens"][0]["at"] == "D1")
        site.eventually(lambda: exchange.poll() is None)
        self.assertFalse([e for e in guest.api(path)["events"] if e["channel"] == "ic"])
