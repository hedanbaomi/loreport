"""Post-battle clearance against an isolated room and its real bridge API."""

import json
from unittest import TestCase
from urllib.error import HTTPError

from bridge import turn_context, wake_transports
from storage import uid
from test_auto_host import player


CLEAR = "game.initiative_clear"


class InitiativeCleanupTests(TestCase):
    def setUp(self):
        from test_wake_mentions import WakeMentionTests

        self.site = t = WakeMentionTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        self.url = "/api/rooms/" + t.rid
        self.kp = self.view()["me"]["id"]
        self.pl = player(t.user, t.rid)
        self.pc = self.view(self.pl)["me"]["id"]
        self.bot = t.act("seat.add", name="向导", role="kp")
        self.lease = t.connect(self.bot)
        t.act("game.unit_batch", units=[
            dict(id="hero", name="法师", score=20, seat=self.pc),
            dict(id="lurker", name="密探", score=17, hidden=True),
            dict(id="scout", name="斥候", score=12),
            dict(id="guard", name="守卫", score=8),
        ])
        t.act("game.mode", mode="combat")
        t.act("game.next")
        t.act("game.mode", mode="free")
        self.old = t.act("scene.tactical", version=1, name="旧营地", rows=["...."] * 3, fog=False,
                         tokens=[dict(at=at, initiative=k)
                                 for k, at in zip(("hero", "lurker", "scout", "guard"),
                                                  ("A1", "B1", "C1", "D1"))]
                         + [dict(at="B2", name="信鸽")])["id"]
        self.now = t.act("scene.tactical", version=1, name="新营地", activate=True, rows=["...."] * 3, fog=False,
                         tokens=[dict(at="D3", name="信使")])["id"]
        for unit in self.view()["game"]["initiative"]:
            t.act("game.unit", id=unit["id"], active=False)

    def view(self, who=None):
        return (who or self.site.user).api(self.url)

    def plan(self, who=None):
        return self.view(who)["game"]["initiativeClear"]

    def host(self):
        t = self.site
        t.send("请清空已经结束的先攻表", mentions=[self.bot["seat"]])
        state = t.user.api("/api/bridge/state", token=self.lease)
        job, = state["jobs"]
        return dict(job=job, context=dict(snapshot=state["view"]))

    def denied(self, code, f, *args, **kwargs):
        with self.assertRaises(HTTPError) as err:
            f(*args, **kwargs)
        self.assertEqual(err.exception.code, code)

    def cleared(self):
        view = self.view()
        self.assertEqual(view["game"]["initiative"], [])
        self.assertNotIn("initiativeClear", view["game"])
        self.assertEqual(view["scenes"]["active"], self.now)
        self.assertEqual([[t["name"] for t in board["tokens"]] for board in view["scenes"]["items"]],
                         [["信鸽"], ["信使"]])
        self.assertEqual(view["game"]["mode"], "free")

    def test_exact_confirmation_clears_old_and_current_bindings_once(self):
        t = self.site
        t.act("scene.token", scene=self.now, at="A1", initiative="hero", name="法师")
        t.act("game.roll", expression="1d6")
        before = self.view()
        action = dict(scope="all", confirm=True, revision=self.plan()["revision"])
        self.denied(400, t.act, CLEAR, scope="all", confirm=True)
        self.denied(400, t.act, CLEAR, **action, ids=["hero"])
        self.assertEqual(self.view()["scenes"], before["scenes"])
        key = uid()
        for _ in range(2):
            self.assertEqual(t.user.action(t.rid, CLEAR, action, key=key), {"status": "cleared", "scope": "all"})
        self.cleared()
        self.assertEqual(self.view()["game"]["rolls"], before["game"]["rolls"])
        self.denied(400, t.act, CLEAR, **action)
        messages = [e["text"] for e in self.view(self.pl)["events"] if "已清空" in e["text"]]
        self.assertEqual(len(messages), 1)
        self.assertNotIn("密探", repr(messages))

    def test_ai_host_clears_directly_including_old_maps_without_owner_approval(self):
        t = self.site
        t.act("seat.update", seat=self.kp, role="pl")
        self.assertNotIn("initiativeClear", self.view()["game"])
        turn = self.host()
        state = turn["context"]["snapshot"]
        rev = state["game"]["initiativeClear"]["revision"]
        for prompt in (json.loads(wake_transports._prompt(turn)), turn_context.project(turn, {})):
            guide = prompt["context"]["combatGuide"]
            self.assertIn(CLEAR, guide)
            context = prompt["context"]["battlefield"]
            self.assertEqual(context["clearRevision"], rev)
            self.assertIn("scene.deactivate", guide)
            self.assertIn("scene.delete", guide)
            self.assertIn("scene.activate", guide)
            self.assertEqual([(b["id"], b["active"]) for b in context["maps"]],
                             [(self.now, True), (self.old, False)])
        public = wake_transports._prompt(turn, public_only=True).decode()
        self.assertNotIn(rev, public)
        self.assertNotIn("密探", public)
        self.assertNotIn("initiativeClear", self.view(self.pl)["game"])
        self.denied(403, t.act, CLEAR, revision=rev, scope="all", confirm=True)
        job = turn["job"]["id"]
        self.denied(400, t.bridge, self.lease, CLEAR, job, revision=rev, scope="all", confirm=1)
        body = dict(scope="all", confirm=True, revision=rev)
        self.assertEqual(t.bridge(self.lease, CLEAR, job, **body), {"status": "cleared", "scope": "all"})
        t.reply(self.lease, job)
        self.cleared()
        self.assertNotIn("密探", json.dumps(self.view(), ensure_ascii=False))

    def test_editor_needs_both_permissions_and_the_latest_room_scope(self):
        t = self.site
        for permissions in (["map"], ["combat"]):
            t.act("seat.update", seat=self.pc, role="assistant", permissions=permissions)
            self.assertNotIn("initiativeClear", self.view(self.pl)["game"])
            self.denied(403, self.pl.action, t.rid, CLEAR,
                        dict(scope="all", confirm=True, revision=self.plan()["revision"]))
        old = self.plan()["revision"]
        t.act("seat.update", seat=self.pc, role="assistant", permissions=["map", "combat"])
        self.denied(400, self.pl.action, t.rid, CLEAR, dict(scope="all", confirm=True, revision=old))
        self.pl.action(t.rid, CLEAR, dict(scope="all", confirm=True, **self.plan(self.pl)))
        self.cleared()

    def test_board_change_rebinding_or_another_combat_invalidates_old_confirmation(self):
        t = self.site
        for op, data in [
            ("scene.token", dict(scene=self.now, at="C1", name="增援", initiative="hero")),
            ("game.unit", dict(id="hero", active=True)),
            ("game.collect", dict(enabled=True)),
            ("game.mode", dict(mode="combat")),
        ]:
            with self.subTest(op=op):
                before = self.plan()["revision"]
                t.act(op, **data)
                changed = self.view()
                self.denied(400, t.act, CLEAR, scope="all", confirm=True, revision=before)
                self.assertEqual(self.view()["scenes"], changed["scenes"])
                self.assertEqual(len(changed["game"]["initiative"]), 4)
                if op in ("game.mode", "game.collect"):
                    self.assertNotIn("initiativeClear", changed["game"])
                    t.act(op, **({"mode": "free"} if op == "game.mode" else {"enabled": False}))
                    self.denied(400, t.act, CLEAR, scope="all", confirm=True, revision=before)

    def test_ai_can_shelve_restore_replace_and_delete_only_the_selected_board(self):
        t = self.site
        job = self.host()["job"]["id"]
        roster = self.view()["game"]["initiative"]
        self.denied(403, self.pl.action, t.rid, "scene.deactivate", dict(scene=self.now))
        self.denied(400, t.act, "scene.deactivate", scene=self.old)
        t.bridge(self.lease, "scene.deactivate", job, scene=self.now)
        self.assertIsNone(self.view()["scenes"]["active"])
        self.assertEqual(len(self.view()["scenes"]["items"]), 2)
        t.bridge(self.lease, "scene.activate", job, scene=self.old)
        self.assertEqual(self.view()["scenes"]["active"], self.old)
        new = t.bridge(self.lease, "scene.tactical", job, name="第三处战场", version=1,
                       rows=["...."] * 2, activate=True)["id"]
        self.assertEqual(self.view()["scenes"]["active"], new)
        self.assertEqual(len(self.view()["scenes"]["items"]), 3)
        token = self.view()["scenes"]["items"][0]["deleteRevision"]
        t.bridge(self.lease, "scene.delete", job, scene=self.old, deleteRevision=token)
        t.reply(self.lease, job)
        state = self.view()
        self.assertEqual([b["id"] for b in state["scenes"]["items"]], [self.now, new])
        self.assertEqual(state["scenes"]["active"], new)
        self.assertEqual(state["game"]["initiative"], roster)

    def test_delete_must_match_the_board_not_just_its_fog_revision(self):
        t = self.site
        self.assertNotIn("deleteRevision", self.view(self.pl)["scenes"]["items"][0])
        before = self.view()["scenes"]["items"][0]
        t.act("scene.token", scene=self.old, name="增援", at="A3", sight=0)
        after = self.view()["scenes"]["items"][0]
        self.assertEqual(before["revision"], after["revision"])
        self.denied(400, t.act, "scene.delete", scene=self.old)
        self.denied(400, t.act, "scene.delete", scene=self.old, deleteRevision=before["deleteRevision"])
        self.assertNotEqual(before["deleteRevision"], after["deleteRevision"])
        t.act("scene.settings", scene=self.old, name="改名后的旧营地")
        self.denied(400, t.act, "scene.delete", scene=self.old, deleteRevision=after["deleteRevision"])
        boards = self.view()["scenes"]["items"]
        self.assertEqual(len(boards), 2)
        self.assertIn("增援", [piece["name"] for piece in boards[0]["tokens"]])
        self.denied(400, t.act, "scene.delete", scene=self.old, deleteRevision=boards[1]["deleteRevision"])
        t.act("scene.activate", scene=self.old)
        self.denied(400, t.act, "scene.delete", scene=self.old, deleteRevision=boards[0]["deleteRevision"])
        self.assertEqual(self.view()["scenes"]["active"], self.old)

    def test_new_inbound_scene_and_whiteboard_links_expire_a_delete_confirmation(self):
        t = self.site
        board = t.act("scene.create", kind="board", name="线索板")["id"]

        def deletion():
            return dict(scene=self.old, deleteRevision=self.view()["scenes"]["items"][0]["deleteRevision"])

        before = deletion()
        t.act("scene.settings", scene=self.now, link=self.old)
        self.denied(400, t.act, "scene.delete", **before)
        updated = deletion()
        t.act("scene.node", scene=board, title="地图入口", link=self.old)
        self.denied(400, t.act, "scene.delete", **updated)
        _, current, whiteboard = self.view()["scenes"]["items"]
        self.assertEqual((current["link"], whiteboard["nodes"][0]["link"]), (self.old, self.old))
        t.act("scene.delete", **deletion())
        current, whiteboard = self.view()["scenes"]["items"]
        self.assertIsNone(current["link"])
        self.assertIsNone(whiteboard["nodes"][0]["link"])

    def test_no_withdrawal_or_destruction_of_a_live_board(self):
        t = self.site
        t.act("game.mode", mode="combat")
        self.denied(400, t.act, "scene.deactivate", scene=self.now)
        self.denied(400, t.act, "scene.delete", scene=self.now)
        self.assertEqual(self.view()["scenes"]["active"], self.now)

    def test_mixed_roster_requires_explicit_scope_and_can_retain_next_eleven_units(self):
        t = self.site
        fresh = [dict(id=f"ready-{idx}", name=f"单位 {idx}", score=idx) for idx in range(11)]
        t.act("game.unit_batch", units=fresh)
        t.act("scene.token", scene=self.now, name="先锋", initiative="ready-0", at="A1")
        before = self.view()
        self.assertEqual(len(before["game"]["initiative"]), 15)
        job = self.host()
        context = turn_context.project(job, {})["context"]
        self.assertIn("inactive", context["combatGuide"])
        self.assertEqual(context["battlefield"]["inactive"], 4)
        self.assertEqual(context["battlefield"]["total"], 15)
        payload = dict(confirm=True, revision=context["battlefield"]["clearRevision"])
        for extra in ({}, {"scope": "guess"}, {"scope": ["inactive"]}):
            self.denied(400, t.bridge, self.lease, CLEAR, job["job"]["id"], **payload, **extra)
        self.assertEqual(self.view()["game"]["initiative"], before["game"]["initiative"])
        result = t.bridge(self.lease, CLEAR, job["job"]["id"], scope="inactive", **payload)
        self.assertEqual(result, {"status": "cleared", "scope": "inactive"})
        t.reply(self.lease, job["job"]["id"])
        after = self.view()
        self.assertEqual(after["game"]["initiative"], [u for u in before["game"]["initiative"] if u["active"]])
        self.assertEqual(after["scenes"]["items"][1]["tokens"], before["scenes"]["items"][1]["tokens"])
        self.assertEqual([p["name"] for p in after["scenes"]["items"][0]["tokens"]], ["信鸽"])
        self.denied(400, t.act, CLEAR, scope="all", **payload)
        self.denied(400, t.act, CLEAR, scope="inactive", confirm=True, **self.plan())
        self.assertEqual(len(self.view()["game"]["initiative"]), 11)

    def test_reused_card_stays_private_when_old_hidden_row_is_retired(self):
        t = self.site
        t.act("game.card_create", id="secret", npc=True, name="密令保管人", seat=None)
        t.act("game.unit", id="lurker", card="secret")
        t.act("game.unit", id="new", name="路人", card="secret", active=True, hidden=False)
        t.act("scene.token", scene=self.now, name="路人", initiative="new", at="A1")
        self.assertNotIn("密令保管人", json.dumps(self.view(self.pl), ensure_ascii=False))
        t.act(CLEAR, scope="inactive", confirm=True, **self.plan())
        visible = self.view(self.pl)
        self.assertEqual([u["name"] for u in visible["game"]["initiative"]], ["路人"])
        self.assertNotIn("密令保管人", json.dumps(visible, ensure_ascii=False))
        t.act("seat.update", seat=self.pc, role="assistant", permissions=["combat", "map"])
        self.denied(403, self.pl.action, t.rid, "game.card_visibility", dict(card="secret", public=True))
        self.assertNotIn("密令保管人", json.dumps(self.view(self.pl), ensure_ascii=False))
        self.denied(400, t.act, "game.card_visibility", card="secret", public="false")
        self.assertNotIn("密令保管人", json.dumps(self.view(self.pl), ensure_ascii=False))
        t.act("game.card_visibility", card="secret", public=True)
        self.assertEqual(self.view(self.pl)["game"]["cards"][0]["name"], "密令保管人")

    def test_full_clear_then_rebinding_by_an_assistant_cannot_publish_a_hidden_card(self):
        t = self.site
        from test_room import Player

        other = Player(t.user.base)
        other.api("/api/register", {"name": "向导学徒", "password": "only-for-isolated-tests"})
        other.api("/api/join", {"invite": self.view()["invite"]})
        t.act("game.card_create", id="vault", npc=True, name="未揭露真名", seat=None)
        t.act("game.unit", id="lurker", card="vault")
        t.act("seat.update", seat=self.pc, role="assistant", permissions=["map", "combat"])
        self.pl.action(t.rid, CLEAR, dict(scope="all", confirm=True, **self.plan(self.pl)))
        self.pl.action(t.rid, "game.unit", dict(id="reused", name="新过客", card="vault", hidden=False))
        for viewer in (self.pl, other):
            projected = self.view(viewer)
            self.assertEqual(projected["game"]["initiative"][0]["name"], "新过客")
            self.assertNotIn("vault", [c["id"] for c in projected["game"]["cards"]])
            self.assertNotIn("未揭露真名", json.dumps(projected, ensure_ascii=False))
        t.act("game.card_visibility", card="vault", public=True)
        for viewer in (self.pl, other):
            self.assertEqual(self.view(viewer)["game"]["cards"][0]["name"], "未揭露真名")

    def test_single_retirement_also_preserves_a_reused_hidden_card(self):
        t = self.site
        t.act("game.card_create", id="mask", npc=True, name="隐秘身份", seat=None)
        t.act("game.unit", id="lurker", card="mask")
        t.act("game.unit", id="public", name="过客", card="mask")
        old = self.view()["scenes"]["items"][0]
        piece = next(t for t in old["tokens"] if t.get("initiative") == "lurker")
        t.act("game.unit_remove", id="lurker", scene=self.old, token=piece["id"],
              cleanupRevision=self.plan()["revision"])
        self.assertNotIn("隐秘身份", json.dumps(self.view(self.pl), ensure_ascii=False))

    def test_hidden_npc_is_not_published_by_clearance(self):
        t = self.site
        t.act("game.card_create", id="spy-card", npc=True, name="秘密档案", seat=None)
        t.act("game.card_visibility", card="spy-card", public=True)
        t.act("game.unit", id="lurker", card="spy-card")
        self.assertNotIn("秘密档案", json.dumps(self.view(self.pl)["game"], ensure_ascii=False))
        t.act(CLEAR, scope="all", confirm=True, **self.plan())
        self.assertIn("spy-card", [c["id"] for c in self.view()["game"]["cards"]])
        self.assertNotIn("秘密档案", json.dumps(self.view(self.pl)["game"], ensure_ascii=False))

    def test_revision_cannot_clear_another_campaign_or_recreated_roster(self):
        t = self.site
        other = t.user.api("/api/rooms", {"name": "相同名单"})["id"]
        before = self.view()["game"]
        t.user.action(other, "game.unit_batch", {"units": [
            {key: row[key] for key in ("id", "name", "active", "hidden", "score")}
            for row in before["initiative"]
        ]})
        payload = dict(scope="all", confirm=True, **before["initiativeClear"])
        self.denied(400, t.user.action, other, CLEAR, payload)
        self.assertEqual(len(t.user.api("/api/rooms/" + other)["game"]["initiative"]), 4)
        t.act("game.unit", id="guard", active=True)
        t.act("game.unit", id="guard", active=False)
        self.assertEqual(before["initiative"], self.view()["game"]["initiative"])
        self.denied(400, t.act, CLEAR, **payload)

    def test_single_old_board_removal_needs_exact_revision_and_binding(self):
        t = self.site
        old = self.view()["scenes"]["items"][0]
        token = next(x for x in old["tokens"] if x.get("initiative") == "hero")
        item = dict(id="hero", scene=old["id"], token=token["id"])
        self.denied(400, t.act, "game.unit_remove", **item)
        rev = self.plan()["revision"]
        self.denied(400, t.act, "game.unit_remove", **item, cleanupRevision="wrong")
        t.act("game.unit_remove", **item, cleanupRevision=rev)
        state = self.view()
        self.assertEqual(len(state["game"]["initiative"]), 3)
        self.assertEqual(len(state["scenes"]["items"][0]["tokens"]), 4)
        self.assertEqual(state["scenes"]["active"], self.now)


class PackagedBattlefieldTests(TestCase):
    def test_downloaded_kp_can_clear_then_refresh_before_deleting_a_shelved_map(self):
        from test_portable_bridge import PortableBridgeTests

        site = PortableBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()

        def act(op, **data):
            return site.owner.action(site.a, op, data)

        def view():
            return site.owner.api("/api/rooms/" + site.a)

        act("game.unit", id="foe", name="前哨", active=False, score=11)
        old = act("scene.tactical", name="旧堡", version=1, rows=["..."] * 2,
                  tokens=[dict(at="A1", initiative="foe")])["id"]
        new = act("scene.tactical", name="长桥", version=1, rows=["..."] * 2, activate=True)["id"]
        bot = site.owner.api("/api/agents", {"name": "主持", "requestId": uid()})
        site.start(bot)
        sid = site.owner.api(site.agent + "/room", {"room": site.a, "role": "kp"})["activeSeat"]
        site.ready(site.a)
        act("seat.update", seat=view()["me"]["id"], role="pl")
        act("chat.send", channel="ic", text="清空先攻，再删掉旧堡地图", mentions=[sid])
        first = site.next_turn(site.a)
        scope = first["context"]["battlefield"]
        self.assertEqual([m["id"] for m in scope["maps"]], [new, old])
        self.assertEqual(site.tool("reply", key=first["key"], text="正在核对", **{
            "continue": True, "intents": [
                dict(op=CLEAR, data=dict(revision=scope["clearRevision"], scope="all", confirm=True))
            ]}), {"queued": True})

        def followup():
            turn = site.tool("next_turn")
            return turn if turn.get("key") and turn["key"] != first["key"] else None

        second = site.eventually(followup)
        receipt, = second["job"]["action_receipts"]
        self.assertEqual((receipt["op"], receipt["ok"]), (CLEAR, True))
        self.assertNotIn("clearRevision", second["context"]["battlefield"])
        target = next(m for m in second["context"]["battlefield"]["maps"] if m["id"] == old)
        self.assertNotEqual(target["deleteRevision"], scope["maps"][1]["deleteRevision"])
        self.assertEqual(site.tool("reply", key=second["key"], text="已清空并移除旧图", intents=[
            dict(op="scene.delete", data=dict(scene=old, deleteRevision=target["deleteRevision"]))
        ]), {"queued": True})
        site.eventually(lambda: any(e["seat"] == sid and e["channel"] == "ic" for e in view()["events"]))
        final = view()
        self.assertFalse(final["game"]["initiative"])
        self.assertEqual([b["id"] for b in final["scenes"]["items"]], [new])
        self.assertEqual(final["scenes"]["active"], new)
        self.assertEqual([e["text"] for e in final["events"] if e["seat"] == sid and e["channel"] == "ic"],
                         ["已清空并移除旧图"])
