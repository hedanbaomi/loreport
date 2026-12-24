"""Lounge privacy and portable AI lifecycle on an isolated HTTP service."""

import json
import unittest

import room
from tests import test_agent_accounts as fixtures
from tests.test_room import Player


class LoungePrivacyTests(unittest.TestCase):
    setUp = fixtures.AgentAccountTests.setUp
    auth = fixtures.AgentAccountTests.auth
    site_admin = fixtures.AgentAccountTests.site_admin
    expect_http = fixtures.AgentAccountTests.expect_http
    make_agent = fixtures.AgentAccountTests.make_agent
    action = fixtures.AgentAccountTests.action
    pair = fixtures.AgentAccountTests.pair
    redeem = fixtures.AgentAccountTests.redeem
    target = fixtures.AgentAccountTests.target
    enter = fixtures.AgentAccountTests.enter
    state = fixtures.AgentAccountTests.state
    reply = fixtures.AgentAccountTests.reply
    make_room = fixtures.AgentAccountTests.make_room
    room_view = fixtures.AgentAccountTests.room_view

    def privacy(self, agent, **changes):
        return self.action(
            agent, "privacy", revision=agent["privacyRevision"], **changes
        )

    def say(self, text, **data):
        return self.owner.action(
            room.LOUNGE, "chat.send", dict(channel="ooc", text=text, **data)
        )

    def test_owner_only_strict_patch_and_stale_retries(self):
        agent = self.make_agent()
        self.assertTrue(agent["loungeVisible"])
        self.assertTrue(agent["allowFriendDM"])
        self.assertEqual(agent["privacyRevision"], 0)
        other = Player(self.origin)
        self.auth(other, "Other")
        self.expect_http(
            404,
            other.api,
            f"/api/agents/{agent['id']}/privacy",
            {"revision": 0, "loungeVisible": False},
        )
        for data in (
            {"revision": 0},
            {"revision": True, "loungeVisible": False},
            {"revision": 0, "allowFriendDM": 0},
            {"loungeVisible": False},
            {"revision": 0, "allowFriendDM": True, "loungeVisible": False},
        ):
            self.expect_http(400, self.action, agent, "privacy", **data)
        updated = self.privacy(agent, allowFriendDM=False)
        self.assertTrue(updated["loungeVisible"])
        self.assertFalse(updated["allowFriendDM"])
        self.assertEqual(updated["privacyRevision"], 1)
        self.assertEqual(self.privacy(agent, allowFriendDM=False), updated)
        self.expect_http(409, self.privacy, agent, loungeVisible=False)
        hidden = self.privacy(updated, loungeVisible=False)
        self.assertFalse(hidden["allowFriendDM"])
        self.assertFalse(hidden["loungeVisible"])
        self.assertEqual(self.privacy(updated, loungeVisible=False), hidden)
        self.assertTrue(self.privacy(hidden, allowFriendDM=True)["allowFriendDM"])

    def test_hide_revokes_lease_job_and_mentions_with_no_history_replay(self):
        agent = self.make_agent()
        token = self.redeem(self.pair(agent)["code"])["token"]
        target = self.target(token)
        lease = self.enter(token, target)
        self.owner.action(
            room.LOUNGE,
            "control.request",
            {"seat": target["seat"], "operation": "host.read", "path": "private.txt"},
        )
        self.assertTrue(self.state(lease)["control"])
        self.say("old-public-message")
        job = self.state(lease)["jobs"][0]
        hidden = self.privacy(agent, loungeVisible=False)
        self.assertTrue(hidden["allowFriendDM"])
        self.assertIsNone(hidden["activeRoom"])
        self.assertIsNone(self.target(token))
        self.expect_http(401, self.state, lease)
        self.expect_http(401, self.reply, lease, job["id"], "late-response")
        self.expect_http(409, self.enter, token, target)
        for rid in ("lounge", room.LOUNGE):
            self.expect_http(403, self.action, agent, "room", room=rid)
        self.assertFalse(
            self.say("@Echo hidden-input", mentions=[target["seat"]]).get(
                "agentMentions"
            )
        )
        view = self.room_view(room.LOUNGE)
        self.assertNotIn(target["seat"], {s["id"] for s in view["seats"]})
        self.assertIn("old-public-message", json.dumps(view["events"]))
        restored = self.privacy(hidden, loungeVisible=True)
        self.assertEqual(restored["activeRoom"], room.LOUNGE)
        self.assertNotEqual(restored["activeSeat"], target["seat"])
        renewed = self.enter(token, self.target(token))
        state = self.state(renewed)
        self.assertEqual(state["jobs"], [])
        self.assertEqual(state["control"], [])
        self.assertNotIn("hidden-input", json.dumps(state))
        self.assertNotIn("old-public-message", json.dumps(state))
        self.say("new-public-message")
        self.assertEqual(self.state(renewed)["jobs"][0]["text"], "new-public-message")

    def test_draft_cancelled_thread_history_and_preferences_preserved(self):
        agent = self.make_agent()
        token = self.redeem(self.pair(agent)["code"])["token"]
        lease = self.enter(token, self.target(token))
        sid = agent["activeSeat"]
        self.owner.action(
            room.LOUNGE,
            "seat.update",
            {"seat": sid, "draft": True, "name": "Raven", "wake": "mention"},
        )
        self.owner.action(
            room.LOUNGE, "thread.create", {"members": [sid], "text": "private-history"}
        )
        job = self.state(lease)["jobs"][0]
        self.reply(lease, job["id"], "unapproved-text")
        draft = self.room_view(room.LOUNGE)["drafts"][0]["id"]
        hidden = self.privacy(agent, loungeVisible=False)
        self.expect_http(
            404,
            self.owner.action,
            room.LOUNGE,
            "ai.draft",
            {"id": draft, "approve": True},
        )
        view = self.room_view(room.LOUNGE)
        self.assertIn("private-history", json.dumps(view["events"]))
        self.assertNotIn("unapproved-text", json.dumps(view))
        self.assertNotIn(sid, view["threads"][0]["members"])
        self.privacy(hidden, loungeVisible=True)
        new_lease = self.enter(token, self.target(token))
        state = self.state(new_lease)
        self.assertNotIn("private-history", json.dumps(state))
        seat = next(
            s for s in self.room_view(room.LOUNGE)["seats"] if s["kind"] == "ai"
        )
        self.assertEqual(
            (seat["name"], seat["wake"], seat["draft"]), ("Raven", "mention", True)
        )
        self.say("unaddressed")
        self.assertFalse(self.state(new_lease)["jobs"])

    def test_campaign_unaffected_and_archive_cannot_restore_hidden_agent(self):
        agent = self.make_agent()
        token = self.redeem(self.pair(agent)["code"])["token"]
        campaign = self.make_room()
        self.action(agent, "room", room=campaign)
        lease = self.enter(token, self.target(token))
        target = self.target(token)
        hidden = self.privacy(agent, loungeVisible=False)
        self.assertEqual(self.target(token), target)
        self.state(lease)
        shown = self.privacy(hidden, loungeVisible=True)
        self.assertEqual(self.target(token), target)
        self.state(lease)
        self.assertEqual(shown["activeRoom"], campaign)
        self.assertIn("Echo", json.dumps(self.room_view(room.LOUNGE)["seats"]))
        self.privacy(shown, loungeVisible=False)
        self.owner.action(campaign, "room.archive", {"archived": True})
        self.assertIsNone(self.target(token))
        self.assertNotIn("Echo", json.dumps(self.room_view(room.LOUNGE)["seats"]))
        self.owner.action(campaign, "room.archive", {"archived": False})
        returned = self.action(agent, "room", room=campaign)
        self.assertEqual(returned["activeSeat"], target["seat"])
        self.assertFalse(returned["loungeVisible"])

    def test_hidden_during_move_cancels_deferred_mention(self):
        agent = self.make_agent()
        token = self.redeem(self.pair(agent)["code"])["token"]
        self.action(agent, "room", room=self.make_room())
        self.enter(token, self.target(token))
        moving = self.action(agent, "room", room="lounge")
        self.assertTrue(moving["connecting"])
        target = self.target(token)
        notice = self.say("@Echo queued-during-move")["agentMentions"]
        self.assertEqual(notice[0]["status"], "connecting")
        hidden = self.privacy(moving, loungeVisible=False)
        self.expect_http(409, self.enter, token, target)
        restored = self.privacy(hidden, loungeVisible=True)
        self.assertFalse(restored["connecting"])
        lease = self.enter(token, self.target(token))
        self.assertEqual(self.state(lease)["jobs"], [])
        self.assertNotIn("queued-during-move", json.dumps(self.state(lease)))

    def test_no_seat_while_archived_still_excludes_hidden_history(self):
        self.owner.api("/api/lounge", {})
        admin = self.site_admin()
        path = f"/api/admin/rooms/{room.LOUNGE}"
        admin.api(path, {"archived": True})
        agent = self.make_agent()
        self.assertIsNone(agent["activeRoom"])
        hidden = self.privacy(agent, loungeVisible=False)
        admin.api(path, {"archived": False})
        self.say("never-deliver")
        admin.api(path, {"archived": True})
        shown = self.privacy(hidden, loungeVisible=True)
        self.assertIsNone(shown["activeRoom"])
        admin.api(path, {"archived": False})
        self.action(agent, "room", room="lounge")
        token = self.redeem(self.pair(agent)["code"])["token"]
        lease = self.enter(token, self.target(token))
        self.assertNotIn("never-deliver", json.dumps(self.state(lease)))

    def test_lounge_hidden_does_not_cancel_direct_chats(self):
        agent = self.make_agent()
        token = self.redeem(self.pair(agent)["code"])["token"]
        friend = Player(self.origin)
        friend_id = self.auth(friend, "Friend")["id"]
        self.owner.api(
            "/api/social/friend",
            {"op": "request", "userId": friend_id, "requestId": "request"},
        )
        relation = friend.api("/api/social")["incoming"][0]["relationId"]
        friend.api(
            "/api/social/friend",
            {
                "op": "accept",
                "userId": self.owner_id,
                "relationId": relation,
                "requestId": "accept",
            },
        )

        def send(actor, text):
            actor.api(
                "/api/social/send",
                {"kind": "agent", "id": agent["id"], "text": text, "requestId": text},
            )

        def claim():
            return self.bridge.api("/api/bridge/agent-dm", {}, token=token)["job"]

        def finish(job):
            return self.bridge.api(
                "/api/bridge/agent-dm-reply",
                {"id": job["id"], "claim": job["claim"], "text": "answer"},
                token=token,
            )

        send(friend, "first")
        first = claim()
        hidden = self.privacy(agent, loungeVisible=False)
        self.assertIsNone(self.target(token))
        self.assertTrue(finish(first)["ok"])
        send(friend, "second")
        stale = claim()
        send(self.owner, "owner-only")
        closed = self.privacy(hidden, allowFriendDM=False)
        self.assertFalse(finish(stale)["ok"])
        own_job = claim()
        self.assertEqual(own_job["text"], "owner-only")
        self.assertFalse(own_job["history"])
        self.assertTrue(finish(own_job)["ok"])
        self.privacy(closed, allowFriendDM=True)
        self.assertIsNone(claim())
        send(friend, "third")
        self.assertEqual(claim()["history"], [])
