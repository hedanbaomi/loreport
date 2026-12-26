"""Owner-only removal of one lobby identity on a disposable HTTP service."""
from concurrent.futures import ThreadPoolExecutor
import json
import unittest
from urllib.error import HTTPError
from urllib.request import Request

import agent_accounts
import media
import room
from storage import load_room, uid
from tests import test_agent_accounts as fixtures
from tests.test_media import make_png
from tests.test_room import Player


class AgentRemovalTests(unittest.TestCase):
    def setUp(self):
        site = self.site = fixtures.AgentAccountTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        self.owner = site.owner
        self.creation = {"name": "Echo", "requestId": uid()}
        self.agent = self.owner.api("/api/agents", self.creation)
        self.aid = self.agent["id"]
        self.path = "/api/agents/" + self.aid
        self.expect = site.expect_http

    def confirm(self):
        plan = self.owner.api(self.path + "/remove-preview")
        return {"confirmName": plan["name"], "impact": plan["impact"]}

    def remove(self, body):
        return self.owner.api(self.path + "/remove", body)

    def connect(self, agent):
        token = self.site.redeem(self.site.pair(agent)["code"])["token"]
        return token, self.site.enter(token, self.site.target(token))

    def test_owner_login_origin_confirmation_and_one_removal(self):
        other = self.site.site_admin()
        body = self.confirm()
        for person, status in ((other, 404), (self.site.bridge, 401)):
            self.expect(status, person.api, self.path + "/remove-preview")
            self.expect(status, person.api, self.path + "/remove", body)
        request = Request(self.site.origin + self.path + "/remove", json.dumps(body).encode(),
                          {"Content-Type": "application/json", "Origin": "https://unrelated.invalid"})
        self.expect(403, self.owner.client.open, request)
        self.expect(404, self.owner.api, self.path + "/remove")
        self.expect(404, self.owner.api, self.path + "/remove-preview", {"room": "lounge"})
        for invalid in ({}, dict(body, confirmName="Wrong"), dict(body, impact=None), dict(body, actor="other")):
            self.expect(400, self.remove, invalid)
        self.expect(409, self.remove, dict(body, impact="wrong"))
        self.assertEqual(self.owner.api("/api/agents")["agents"], [self.agent])

        def submit(_):
            try:
                return self.remove(body)["id"]
            except HTTPError as exc:
                return exc.code

        with ThreadPoolExecutor(2) as pool:
            self.assertCountEqual(pool.map(submit, range(2)), [self.aid, 404])
        self.expect(404, self.owner.api, "/api/agents", self.creation)
        self.assertEqual(self.owner.api("/api/agents"), {"agents": [], "legacy": []})
        audit = other.api("/api/admin/audit")["items"][0]
        self.assertEqual((audit["action"], audit["actorId"], audit["targetId"], audit["details"]),
                         ("agent.remove", self.site.owner_id, self.aid, {"seats": 1}))

    def test_confirmations_are_for_one_identity_and_assignment_only(self):
        other = self.site.make_agent(name=self.agent["name"])
        first = self.confirm()
        self.expect(409, self.site.action, other, "remove", **first)
        token, lease = self.connect(self.agent)
        self.expect(409, self.remove, first)
        self.site.state(lease)
        prior = self.confirm()
        self.site.action(self.agent, "room", room=self.site.make_room())
        self.expect(409, self.remove, prior)
        self.assertNotEqual(self.site.target(token)["room"], room.LOUNGE)
        self.site.action(self.agent, "disconnect")
        self.site.action(self.agent, "privacy", loungeVisible=False, revision=0)
        self.assertEqual(self.remove(self.confirm()), {"removed": True, "id": self.aid})
        self.assertEqual(self.owner.api("/api/agents"), {"agents": [other], "legacy": []})

    def test_last_host_requires_handoff_even_if_preview_was_valid(self):
        rid = self.site.make_room()
        self.site.action(self.agent, "room", room=rid, role="kp")
        token, lease = self.connect(self.agent)
        human = self.site.room_view(rid)["me"]["id"]
        prior = self.confirm()
        self.owner.action(rid, "seat.update", {"seat": human, "role": "pl"})
        plan = self.owner.api(self.path + "/remove-preview")
        self.assertTrue(any(item["active"] and item["blocked"] for item in plan["rooms"]))
        self.expect(409, self.remove, prior)
        self.expect(409, self.remove, self.confirm())
        self.site.state(lease)
        self.owner.action(rid, "seat.update", {"seat": human, "role": "kp"})
        self.assertTrue(self.remove(self.confirm())["removed"])
        self.expect(401, self.site.target, token)
        self.assertEqual(self.site.room_view(rid)["me"]["role"], "kp")

    def test_archive_history_card_and_another_devices_job_survive(self):
        admin = self.site.site_admin()
        archived = self.site.make_room("Private archive")
        old = self.site.action(self.agent, "room", room=archived)["activeSeat"]
        self.owner.action(archived, "game.card_create", {"id": old, "seat": old, "name": "Keep this card"})
        self.owner.action(archived, "chat.send", {"text": "Keep this event"})
        self.owner.action(archived, "room.archive", {"archived": True})
        admin.api(f"/api/admin/rooms/{archived}", {"archived": True})
        rid = self.site.make_room()
        active = self.site.action(self.agent, "room", room=rid)["activeSeat"]
        other = self.site.make_agent(name="Other AI")
        keep = self.site.action(other, "room", room=rid)["activeSeat"]
        token, lease = self.connect(self.agent)
        kept_token, kept_lease = self.connect(other)
        self.owner.action(rid, "chat.send", {"text": "two turns", "mentions": [active, keep]})
        job = self.site.state(lease)["jobs"][0]["id"]
        kept_job = self.site.state(kept_lease)["jobs"][0]["id"]
        access = self.site.target(kept_token)["accessRevision"]
        plan = self.owner.api(self.path + "/remove-preview")
        self.assertEqual(len(plan["rooms"]), 3)
        self.assertNotIn("Private archive", json.dumps(plan))
        self.assertNotIn(archived, json.dumps(plan))
        self.assertNotIn("two turns", json.dumps(plan))
        self.assertNotIn("Keep this card", json.dumps(plan))
        self.assertTrue(self.remove(self.confirm())["removed"])
        self.expect(401, self.site.target, token)
        self.expect(401, self.site.reply, lease, job)
        self.assertEqual(self.site.target(kept_token)["accessRevision"], access)
        self.assertEqual(self.site.state(kept_lease)["jobs"][0]["id"], kept_job)
        self.site.reply(kept_lease, kept_job, "Other turn succeeds")
        self.assertIn("Other turn succeeds", json.dumps(self.site.room_view(rid)))
        with self.site.db.transaction() as con:
            for table, column in (("agent_seats", "agent"), ("agent_pairs", "agent"), ("room_seats", "agent_id")):
                self.assertFalse(con.execute(f"SELECT 1 FROM {table} WHERE {column}=?", (self.aid,)).fetchone())
            for rid, seat in ((archived, old), (rid, active), (room.LOUNGE, self.agent["activeSeat"])):
                self.assertNotIn(seat, load_room(con, rid)["seats"])
                self.assertFalse(con.execute("SELECT 1 FROM keys WHERE room=? AND seat=?", (rid, seat)).fetchone())
            saved = load_room(con, archived)["game"]["cards"][old]
            self.assertIsNone(saved["seat"])
            self.assertEqual(saved["name"], "Keep this card")
            self.assertTrue(any("Keep this event" in row["body"] for row in con.event_rows(archived)))

    def test_without_any_seat_and_without_a_device(self):
        self.site.action(self.agent, "privacy", loungeVisible=False, revision=0)
        self.assertFalse(self.owner.api(self.path + "/remove-preview")["rooms"])
        with self.site.db.transaction(True) as con:
            avatar = media.set_agent_avatar(con, agent_accounts.owned(con, self.aid, self.site.owner_id), make_png())
        self.remove(self.confirm())
        self.assertFalse(self.owner.api("/api/agents")["agents"])
        with self.site.db.transaction() as con:
            self.assertFalse(con.execute("SELECT 1 FROM avatar_assets WHERE id=?", (avatar["avatarId"],)).fetchone())

    def test_room_private_messages_and_their_historical_avatar_remain_scoped(self):
        rid = self.site.make_room()
        seat = self.site.action(self.agent, "room", room=rid)["activeSeat"]
        guest = self.site.site_admin()
        self.site.join(rid, guest)
        with self.site.db.transaction(True) as con:
            avatar = media.set_agent_avatar(con, agent_accounts.owned(con, self.aid, self.site.owner_id), make_png())
        outsider = Player(self.site.origin)
        self.site.auth(outsider, "Outside")
        _, lease = self.connect(self.agent)
        # A roster avatar is visible to fellow room members, unlike the thread.
        member_avatar = guest.api(avatar["avatar"])
        self.expect(404, outsider.api, avatar["avatar"])
        channel = self.owner.action(rid, "thread.create", {"members": [seat]})["channel"]
        self.owner.action(rid, "chat.send", {"channel": channel, "text": "private question"})
        self.site.reply(lease, self.site.state(lease)["jobs"][0]["id"], "private answer")
        self.remove(self.confirm())
        answer = next(e for e in self.site.room_view(rid)["events"] if e.get("text") == "private answer")
        self.assertEqual(answer["avatar"], avatar["avatar"])
        self.assertTrue(self.owner.api(avatar["avatar"]))
        self.assertNotIn("private answer", json.dumps(self.site.room_view(rid, guest)))
        self.assertEqual(guest.api(avatar["avatar"]), member_avatar)
        self.expect(404, outsider.api, avatar["avatar"])

    def test_removal_after_leaving_does_not_expose_the_room_or_reclaim_the_seat(self):
        host = self.site.site_admin()
        rid = self.site.make_room("No ongoing access", player=host)
        self.site.join(rid, self.owner, host)
        sid = self.site.action(self.agent, "room", room=rid)["activeSeat"]
        self.owner.action(rid, "room.leave", {})
        plan = self.owner.api(self.path + "/remove-preview")
        self.assertNotIn("No ongoing access", json.dumps(plan))
        self.assertTrue(any(item["name"] is None for item in plan["rooms"]))
        self.remove(self.confirm())
        self.assertNotIn(sid, [s["id"] for s in self.site.room_view(rid, host)["seats"]])
        self.assertEqual(self.owner.api("/api/agents"), {"agents": [], "legacy": []})

    def test_removal_keeps_other_pending_terminal_requests_by_the_same_human(self):
        rid = self.site.make_room()
        other = self.site.make_agent(name="Another")
        controls = []
        for agent in (self.agent, other):
            sid = self.site.action(agent, "room", room=rid)["activeSeat"]
            self.connect(agent)
            control = self.owner.action(rid, "control.request", {
                "seat": sid, "operation": "host.read", "path": "fixture.txt",
            })
            controls.append(control["id"])
        self.remove(self.confirm())
        with self.site.db.transaction() as con:
            self.assertIsNone(con.runtime.record(rid, controls[0]))
            self.assertEqual(con.runtime.record(rid, controls[1])["status"], "pending")

    def test_inconsistent_binding_prevents_partial_cleanup(self):
        rid = self.site.make_room()
        self.site.action(self.agent, "room", room=rid)
        body = self.confirm()
        with self.site.db.transaction(True) as con:
            con.execute("DELETE FROM agent_seats WHERE agent=? AND room=?", (self.aid, room.LOUNGE))
        self.expect(409, self.remove, body)
        self.expect(409, self.owner.api, self.path + "/remove-preview")
        self.assertEqual(self.owner.api("/api/agents")["agents"][0]["activeRoom"], rid)

    def test_rollback_preserves_authority_then_commit_clears_only_this_ai(self):
        token, lease = self.connect(self.agent)
        code = self.site.pair(self.agent)["code"]
        other = self.site.make_agent(name="Other AI")
        start = "/api/bridge/web-pair/start"
        grant, survivor = [
            self.site.bridge.api(start, {"agentId": a["id"], "platform": "linux"}) for a in (self.agent, other)
        ]
        self.owner.api(self.path + "/web-pairings/" + grant["requestId"] + "/approve",
                       {"userCode": grant["userCode"], "replace": True})
        body = self.confirm()
        with self.assertRaisesRegex(RuntimeError, "abort"):
            with self.site.db.transaction(True) as con:
                self.assertTrue(agent_accounts.remove(con, agent_accounts.owned(con, self.aid, self.site.owner_id),
                                {"id": self.site.owner_id, "name": "Owner"}, body)["removed"])
                raise RuntimeError("abort")
        self.site.state(lease)
        self.assertEqual(self.site.target(token)["room"], room.LOUNGE)
        listing = "/api/agents/web-pairings"
        self.assertEqual(len(self.owner.api(listing)["requests"]), 2)
        self.assertTrue(self.remove(body)["removed"])
        self.expect(401, self.site.redeem, code)
        self.expect(401, self.site.state, lease)
        self.expect(401, self.site.bridge.api, "/api/bridge/web-pair/claim",
                    {"expected": {}}, token=grant["deviceCode"])
        self.assertEqual([r["id"] for r in self.owner.api(listing)["requests"]], [survivor["requestId"]])
        self.assertEqual(self.owner.api("/api/agents")["agents"], [other])
