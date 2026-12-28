"""Device status privacy, assignment boundaries, and server-owned reply outcomes."""

import copy
import http.client
import json
import unittest
from unittest.mock import patch

import room
from bridge import client
from room_runtime import AGENT_REPORT_TTL, AGENT_REPLY_TTL, RoomRuntime
from tests import test_agent_accounts as fixtures
from tests.test_room import Player


class AgentReportTests(unittest.TestCase):
    setUp = fixtures.AgentAccountTests.setUp
    auth = fixtures.AgentAccountTests.auth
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
    join = fixtures.AgentAccountTests.join

    def setup_agent(self):
        agent = self.make_agent()
        token = self.redeem(self.pair(agent)["code"])["token"]
        return agent, token, self.target(token)

    def payload(self, target):
        return {
            "generation": target["generation"],
            "target": {k: target[k] for k in ("room", "seat", "accessRevision")},
            "bridge": {"state": "ready", "recovery": "memory"},
            "wake": {
                "host": "dsh",
                "capability": "cold",
                "verification": "probed",
                "state": "waiting",
            },
        }

    def send_report(self, token, payload):
        return self.bridge.api("/api/bridge/agent-report", payload, token=token)

    def status(self, token):
        return self.bridge.api("/api/bridge/agent-status", token=token)

    def assert_device_reply(self, token, job):
        self.assertEqual(self.status(token)["lastReply"], {**self.item()["lastReply"], "job": job["id"]})

    def item(self):
        return self.owner.api("/api/agents")["agents"][0]

    def test_strict_allowlist_auth_and_private_projection(self):
        agent, token, target = self.setup_agent()
        payload = self.payload(target)
        self.assertEqual(self.send_report(token, payload), {"ok": True})
        item = self.item()
        self.assertEqual(item["bridge"]["state"], "ready")
        self.assertIsInstance(item["bridge"]["lastSeenAt"], int)
        self.assertEqual(item["bridgeVersion"], "legacy")
        self.assertEqual(item["wake"], payload["wake"])
        self.assertIsNone(item["lastReply"])
        other = Player(self.origin)
        self.auth(other, "Other")
        self.assertEqual(other.api("/api/agents")["agents"], [])
        self.expect_http(401, self.send_report, "invalid", payload)
        lease = self.enter(token, target)
        self.expect_http(401, self.send_report, lease, payload)
        variants = []
        for path, value in [
            ((), {"text": "private marker"}),
            (("bridge",), {"text": "private marker"}),
            (("bridge",), {"versionStatus": "current"}),
            (("wake",), {"eventId": 123}),
            (("target",), {"owner": "secret"}),
        ]:
            bad = copy.deepcopy(payload)
            dst = bad
            for part in path:
                dst = dst[part]
            dst.update(value)
            variants.append(bad)
        for section, field, value in [
            (None, "generation", True),
            ("target", "accessRevision", True),
            ("bridge", "state", "published"),
            ("bridge", "recovery", "disk"),
            ("wake", "verification", "verified"),
            ("wake", "host", []),
            ("wake", "capability", "verified"),
            ("wake", "state", "published"),
        ]:
            bad = copy.deepcopy(payload)
            (bad if section is None else bad[section])[field] = value
            variants.append(bad)
        for host in ("antigravity", "webhook", "qq", "other"):
            bad = copy.deepcopy(payload)
            bad["wake"]["host"] = host
            variants.append(bad)
        for bad in variants:
            with self.subTest(bad=bad):
                self.expect_http(400, self.send_report, token, bad)
        self.assertNotIn("private marker", json.dumps(self.item()))
        with self.db.transaction() as con:
            self.assertNotIn("private marker", "\n".join(con.iterdump()))

    def test_version_header_is_advisory_private_and_validated(self):
        agent, token, target = self.setup_agent()
        payload = self.payload(target)
        self.assertIsNone(self.item()["bridge"])
        self.assertEqual(self.item()["bridgeVersion"], "unknown")
        digest = self.bridge.api("/agent/manifest.json")["sha256"]
        other = "0" * 64
        wire = http.client.HTTPConnection(self.origin.removeprefix("http://"), timeout=5)
        self.addCleanup(wire.close)
        body = json.dumps(payload).encode()
        with patch("server.agent_download", side_effect=AssertionError("packaging during report")):
            for values, status in [
                ([digest], "current"), (["unknown"], "unknown"),
                ([""], "unknown"), (["A" * 64], "unknown"), (["a" * 63], "unknown"),
                (["private-marker"], "unknown"), ([digest, digest], "unknown"),
                ([digest + "," + other], "unknown"), ([other], "different"),
                (["unknown"], "different"), ([], "legacy"), ([digest, digest], "legacy"),
            ]:
                with self.subTest(status=status, count=len(values)):
                    wire.putrequest("POST", "/api/bridge/agent-report")
                    wire.putheader("Authorization", "Bearer " + token)
                    wire.putheader("Content-Type", "application/json")
                    wire.putheader("Content-Length", str(len(body)))
                    for value in values:
                        wire.putheader("X-BYOH-Bridge-SHA256", value)
                    wire.endheaders(body)
                    with wire.getresponse() as response:
                        self.assertEqual(response.status, 200)
                        self.assertEqual(json.load(response), {"ok": True})
                    item = self.item()
                    self.assertEqual(item["bridgeVersion"], status)
                    self.assertEqual(item["bridge"], {**payload["bridge"], "lastSeenAt": item["bridge"]["lastSeenAt"]})
                    self.assertNotIn(digest, json.dumps(item))
                    with self.db.transaction() as con:
                        stored = con.execute("SELECT bridge_build FROM agent_accounts WHERE id=?", (agent["id"],)).fetchone()[0]
                        self.assertEqual(stored, {"current": digest, "unknown": None}.get(status, status))
        source = client.Server(self.origin)
        self.addCleanup(source.close)
        source.agent_report(token, payload)
        self.assertEqual(self.item()["bridgeVersion"], "legacy")
        self.expect_http(401, self.send_report, "invalid", payload)
        self.expect_http(409, self.send_report, token, dict(payload, generation=target["generation"] + 1))
        self.assertEqual(self.item()["bridgeVersion"], "legacy")
        with self.db.transaction() as con:
            persisted = "\n".join(con.iterdump())
            for value in (digest, other, "private-marker", "versionStatus"):
                self.assertNotIn(value, persisted)

    def test_update_count_is_only_visible_to_the_owner(self):
        self.assertNotIn("bridgeUpdates", self.owner.api("/api/me"))
        for number in (1, 2):
            agent = self.make_agent(name=f"Companion {number}")
            token = self.redeem(self.pair(agent)["code"])["token"]
            self.send_report(token, self.payload(self.target(token)))
            self.assertEqual(self.owner.api("/api/me")["bridgeUpdates"], number)
        self.assertNotIn("bridgeUpdates", self.bridge.api("/api/me"))
        other = Player(self.origin)
        self.auth(other, "Other")
        self.assertNotIn("bridgeUpdates", other.api("/api/me"))
        self.action(agent, "disconnect")
        self.assertEqual(self.owner.api("/api/me")["bridgeUpdates"], 1)

    def test_pending_update_requires_a_positive_match(self):
        _, token, first = self.setup_agent()
        self.send_report(token, self.payload(first))
        server = client.Server(self.origin)
        self.addCleanup(server.close)
        digest = self.bridge.api("/agent/manifest.json")["sha256"]
        with patch.object(client, "_BRIDGE_SHA256", digest):
            with patch.object(self.db._runtime, "bridge_sha256", None):
                server.agent_report(token, self.payload(first))
                self.assertEqual(self.owner.api("/api/me")["bridgeUpdates"], 1)
            server.agent_report(token, self.payload(first))
        self.assertEqual(self.item()["bridgeVersion"], "current")
        self.assertNotIn("bridgeUpdates", self.owner.api("/api/me"))

    def test_build_follows_the_device_across_expiry_and_moves_but_not_replacement(self):
        agent, token, first = self.setup_agent()
        server = client.Server(self.origin)
        self.addCleanup(server.close)
        digest = self.bridge.api("/agent/manifest.json")["sha256"]
        runtime = self.db._runtime
        with patch.object(client, "_BRIDGE_SHA256", digest):
            server.agent_report(token, self.payload(first))
        with patch.object(runtime, "monotonic", return_value=runtime.monotonic() + AGENT_REPORT_TTL):
            self.assertIsNone(self.item()["bridge"])
            self.assertEqual(self.item()["bridgeVersion"], "current")
            self.assertNotIn("bridgeUpdates", self.owner.api("/api/me"))
            with patch.object(runtime, "bridge_sha256", "b" * 64):
                self.assertEqual(self.item()["bridgeVersion"], "different")
                self.assertEqual(self.owner.api("/api/me")["bridgeUpdates"], 1)
        campaign = self.make_room()
        self.action(agent, "room", room=campaign)
        self.expect_http(409, self.send_report, token, self.payload(first))
        self.assertEqual(self.item()["bridgeVersion"], "current")
        code = self.pair(agent)["code"]
        self.assertEqual(self.item()["bridgeVersion"], "current")
        replacement = self.redeem(code)["token"]
        self.assertEqual(self.item()["bridgeVersion"], "unknown")
        self.expect_http(401, self.send_report, token, self.payload(first))
        self.send_report(replacement, self.payload(self.target(replacement)))
        self.assertEqual(self.item()["bridgeVersion"], "legacy")
        self.action(agent, "disconnect")
        self.assertIsNone(self.item()["bridgeVersion"])

    def test_move_return_revision_and_revocation_isolate_reports(self):
        agent, token, first = self.setup_agent()
        self.send_report(token, self.payload(first))
        campaign = self.make_room()
        self.action(agent, "room", room=campaign)
        self.assertIsNone(self.item()["bridge"])
        self.expect_http(409, self.send_report, token, self.payload(first))
        current = self.target(token)
        self.send_report(token, self.payload(current))
        self.owner.action(
            campaign, "seat.update", {"seat": current["seat"], "draft": True}
        )
        self.assertIsNotNone(self.item()["wake"])
        self.assertEqual(self.send_report(token, self.payload(current)), {"ok": True})
        self.action(agent, "room", room="lounge")
        self.assertIsNone(self.item()["bridge"])
        self.expect_http(409, self.send_report, token, self.payload(first))
        self.action(agent, "disconnect")
        self.expect_http(401, self.send_report, token, self.payload(first))
        self.assertIsNone(self.item()["lastReply"])
        self.assertIsNone(self.item()["bridge"])

    def test_live_lease_status_is_authoritative_and_bound_to_current_access(self):
        agent, token, target = self.setup_agent()
        self.send_report(token, self.payload(target))
        self.expect_http(401, self.status, token)
        self.expect_http(401, self.owner.api, "/api/bridge/agent-status")
        old = self.enter(token, target)
        self.expect_http(400, self.bridge.api, "/api/bridge/agent-status?room=other", token=old)
        self.assertEqual(self.status(old), {
            "agentId": agent["id"], "generation": target["generation"],
            "target": self.payload(target)["target"], "online": True, "lastReply": None,
        })
        campaign = self.make_room()
        self.action(agent, "room", room=campaign)
        self.expect_http(401, self.status, old)
        target = self.target(token)
        lease = self.enter(token, target)
        replaced, lease = lease, self.enter(token, self.target(token))
        self.expect_http(401, self.status, replaced)
        self.assertTrue(self.status(lease)["online"])
        self.owner.action(campaign, "ai.wake", {"seat": target["seat"]})
        job, = self.state(lease)["jobs"]
        self.reply(lease, job["id"])
        self.assert_device_reply(lease, job)
        other = self.make_agent(name="Second")
        other_token = self.redeem(self.pair(other)["code"])["token"]
        other_lease = self.enter(other_token, self.target(other_token))
        self.assertIsNone(self.status(other_lease)["lastReply"])
        self.owner.action(campaign, "room.settings", {"listen": "off"})
        changed = self.status(lease)
        self.assertEqual(changed["target"]["seat"], target["seat"])
        self.assertNotEqual(changed["target"]["accessRevision"], target["accessRevision"])
        self.assertIsNone(changed["lastReply"])
        self.owner.action(campaign, "ai.wake", {"seat": target["seat"]})
        job, = self.state(lease)["jobs"]
        self.reply(lease, job["id"])
        self.assertEqual(self.status(lease)["lastReply"]["job"], job["id"])
        with self.db.transaction(True) as con:
            con.execute("UPDATE keys SET expires=0 WHERE room=? AND seat=?", (campaign, target["seat"]))
        self.expect_http(401, self.status, lease)
        self.action(agent, "disconnect")
        replacement = self.redeem(self.pair(agent)["code"])["token"]
        fresh = self.enter(replacement, self.target(replacement))
        self.assertIsNone(self.status(fresh)["lastReply"])

    def test_unassigned_target_has_generation(self):
        agent, token, _ = self.setup_agent()
        with self.db.transaction(True) as con:
            con.execute(
                "UPDATE agent_accounts SET active_room=NULL, generation=generation+1 WHERE id=?",
                (agent["id"],),
            )
        snapshot = self.bridge.api("/api/bridge/agent-target", token=token)
        self.assertIsNone(snapshot["target"])
        self.expect_http(401, self.status, token)
        payload = {
            "generation": snapshot["generation"],
            "target": None,
            "bridge": {"state": "waiting", "recovery": "secure"},
            "wake": {
                "host": "other",
                "capability": "manual",
                "verification": "unknown",
                "state": "disabled",
            },
        }
        self.assertEqual(self.send_report(token, payload), {"ok": True})
        self.assertEqual(self.item()["bridge"]["state"], "waiting")

    def test_owner_loses_and_regains_room_access(self):
        agent, token, _ = self.setup_agent()
        host = Player(self.origin)
        self.auth(host, "Host")
        campaign = self.make_room(player=host)
        self.join(campaign, self.owner, host)
        self.action(agent, "room", room=campaign)
        target = self.target(token)
        self.send_report(token, self.payload(target))
        member = self.room_view(campaign)["me"]["id"]
        host.action(campaign, "seat.update", {"seat": member, "role": "observer"})
        self.assertEqual(self.item()["activeRoom"], room.LOUNGE)
        self.assertIsNone(self.item()["bridge"])
        self.expect_http(409, self.send_report, token, self.payload(target))
        host.action(campaign, "seat.update", {"seat": member, "role": "pl"})
        self.action(agent, "room", room=campaign)
        self.assertIsNone(self.item()["bridge"])
        self.expect_http(409, self.send_report, token, self.payload(target))

    def test_private_application_drafts_never_update_chat_last_reply(self):
        from storage import uid
        from test_auto_host import player

        agent, token, _ = self.setup_agent()
        campaign = self.make_room()
        self.action(agent, "room", room=campaign, role="kp")
        target = self.target(token)
        lease = self.enter(token, target)
        self.owner.action(campaign, "seat.update", {"seat": target["seat"], "draft": True})
        self.owner.action(campaign, "room.settings", {"cardApproval": True})
        pl = player(self.owner, campaign)
        pl.action(campaign, "game.card_create", {"name":"旅人"})
        previous = self.item()["lastReply"]
        for withdraw in (False, True):
            req = pl.action(campaign, "game.change", {"change":{"kind":"core", "key":"HP", "value":8}})
            job, = self.state(lease)["jobs"]
            self.bridge.api("/api/bridge/action", {
                "id": uid(), "op": "game.review", "job": job["id"],
                "data":{"id": req["requestId"], "approve": True},
            }, token=lease)
            self.assertEqual(self.reply(lease, job["id"]), {"draftPending": True})
            self.assertEqual(self.item()["lastReply"], previous)
            if withdraw:
                pl.action(campaign, "game.request_cancel", {"id":req["requestId"]})
            else:
                self.owner.action(campaign, "ai.draft", {"id":job["id"], "approve":True})
            self.assertEqual(self.item()["lastReply"], previous)
            self.assertFalse([e for e in self.room_view(campaign)["events"] if e["channel"] == "ic"])

    def test_actual_reply_and_draft_review(self):
        agent, token, target = self.setup_agent()
        lease = self.enter(token, target)
        self.owner.action(
            room.LOUNGE, "chat.send", {"channel": "ooc", "text": "trigger"}
        )
        job = self.state(lease)["jobs"][0]
        result = self.reply(lease, job["id"], "server published")
        self.assertIn("eventId", result)
        self.assertEqual(self.item()["lastReply"]["result"], "published")
        self.assertEqual(set(self.item()["lastReply"]), {"result", "at"})
        self.assert_device_reply(lease, job)
        campaign = self.make_room()
        self.action(agent, "room", room=campaign, role="assistant")
        self.expect_http(401, self.status, lease)
        target = self.target(token)
        lease = self.enter(token, target)
        self.owner.action(
            campaign, "seat.update", {"seat": target["seat"], "draft": True}
        )
        for approve in (True, False):
            self.owner.action(campaign, "ai.wake", {"seat": target["seat"]})
            job = self.state(lease)["jobs"][0]
            self.assertEqual(
                self.reply(lease, job["id"], "draft text"), {"draftPending": True}
            )
            self.assertEqual(self.item()["lastReply"]["result"], "draft_pending")
            self.assert_device_reply(lease, job)
            self.owner.action(
                campaign, "ai.draft", {"id": job["id"], "approve": approve}
            )
            self.assertEqual(
                self.item()["lastReply"]["result"],
                "published" if approve else "rejected",
            )
            self.assert_device_reply(lease, job)

    def test_private_draft_without_visible_reviewer_has_no_publication(self):
        agent, token, _ = self.setup_agent()
        campaign = self.make_room()
        self.action(agent, "room", room=campaign)
        target = self.target(token)
        lease = self.enter(token, target)
        self.owner.action(
            campaign, "seat.update", {"seat": target["seat"], "draft": True}
        )
        other = Player(self.origin)
        self.owner.action(campaign, "room.settings", {"listen": "off"})
        self.auth(other, "Second participant")
        self.join(campaign, other)
        channel = other.action(
            campaign, "thread.create", {"members": [target["seat"]]}
        )["channel"]
        other.action(
            campaign, "chat.send", {"channel": channel, "text": "@Echo private request"}
        )
        job = self.state(lease)["jobs"][0]
        response = self.reply(lease, job["id"], "private draft")
        self.assertEqual(response, {"discarded": True, "reason": "no_reviewer"})
        self.assertEqual(self.item()["lastReply"]["result"], "discarded")
        self.assert_device_reply(lease, job)
        self.assertNotIn("private", json.dumps(self.item()["lastReply"]))

    def test_runtime_expiry_and_rollback(self):
        now = [100.0]
        runtime = RoomRuntime(clock=lambda: now[0], monotonic=lambda: now[0])
        key = ("test",)
        tx = runtime.transaction(write=True)
        tx.save_agent_report(key, {"state": "ready"}, {"state": "waiting"})
        tx.save_agent_reply(key, "published")
        tx.close()
        read = runtime.transaction()
        self.assertIsNone(read.agent_report(key))
        self.assertIsNone(read.agent_reply(key))
        tx = runtime.transaction(write=True)
        tx.save_agent_report(key, {"state": "ready"}, {"state": "waiting"})
        tx.save_agent_reply(key, "published")
        tx.commit()
        tx.close()
        now[0] += AGENT_REPORT_TTL
        self.assertIsNone(read.agent_report(key))
        self.assertEqual(read.agent_reply(key)["result"], "published")
        now[0] += AGENT_REPLY_TTL
        self.assertIsNone(read.agent_reply(key))
