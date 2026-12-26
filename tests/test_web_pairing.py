"""Owner confirmation and atomic authorization against disposable HTTP identities."""

from concurrent.futures import ThreadPoolExecutor
import json
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

import agent_accounts
import web_pairing
from storage import digest
from tests import test_agent_accounts as fixtures
from tests.test_room import Player


class WebGrantTests(unittest.TestCase):
    auth = fixtures.AgentAccountTests.auth
    expect_http = fixtures.AgentAccountTests.expect_http
    make_agent = fixtures.AgentAccountTests.make_agent
    pair = fixtures.AgentAccountTests.pair
    action = fixtures.AgentAccountTests.action
    redeem = fixtures.AgentAccountTests.redeem
    target = fixtures.AgentAccountTests.target
    enter = fixtures.AgentAccountTests.enter
    state = fixtures.AgentAccountTests.state
    site_admin = fixtures.AgentAccountTests.site_admin

    def setUp(self):
        fixtures.AgentAccountTests.setUp(self)
        self.agent = self.make_agent(name="回声")
        self.aid = self.agent["id"]
        self.platform = {"agentId": self.aid, "platform": "linux"}
        self.clock = 1000.0
        self.enterContext(patch.object(self.db._runtime, "monotonic", side_effect=lambda: self.clock))

    def start(self):
        return self.bridge.api("/api/bridge/web-pair/start", self.platform)

    def owner_path(self, grant, action="approve"):
        return f"/api/agents/{self.aid}/web-pairings/{grant['requestId']}/{action}"

    def decision(self, grant, *, replace=False):
        return {"userCode": grant["userCode"], "replace": replace}

    def approve(self, grant, *, replace=False):
        return self.owner.api(self.owner_path(grant), self.decision(grant, replace=replace))

    def device(self, grant, action="poll", **data):
        return self.bridge.api("/api/bridge/web-pair/" + action, data, token=grant["deviceCode"])

    def snapshot(self, grant):
        self.clock += grant["interval"]
        return self.device(grant)["snapshot"]

    def test_confirmation_requires_owner_login_origin_and_code(self):
        grant = self.start()
        other = Player(self.origin)
        self.auth(other, "Another")
        self.assertEqual(other.api(web_pairing.LIST), {"requests": []})
        self.expect_http(401, self.bridge.api, web_pairing.LIST)
        for person, status in [(self.bridge, 401), (other, 404)]:
            self.expect_http(status, person.api, self.owner_path(grant), self.decision(grant))
            self.expect_http(status, person.api, self.owner_path(grant, "deny"), {})
        self.expect_http(404, self.owner.api, self.owner_path(grant))
        request = Request(self.origin + self.owner_path(grant), json.dumps(self.decision(grant)).encode(),
                          {"Content-Type": "application/json", "Origin": "https://unrelated.invalid"})
        self.expect_http(403, self.owner.client.open, request)
        self.expect_http(400, self.owner.api, self.owner_path(grant) + "?extra=1", self.decision(grant))
        items = self.owner.api(web_pairing.LIST)["requests"]
        self.assertEqual(items[0]["status"], "pending")
        self.assertEqual(items[0]["agentName"], self.agent["name"])
        self.assertFalse(any(s in json.dumps(items) for s in (grant["deviceCode"], grant["userCode"], "token_hash")))
        self.assertEqual(self.approve(grant)["status"], "approved")
        self.expect_http(409, self.approve, grant)
        self.assertFalse(self.owner.api("/api/agents")["agents"][0]["paired"])

    def test_grant_is_not_a_game_token_and_only_its_owner_process_can_claim(self):
        grant = self.start()
        self.expect_http(401, self.target, grant["deviceCode"])
        self.expect_http(401, self.redeem, grant["userCode"])
        self.expect_http(403, self.device, grant, "claim", expected={})
        self.approve(grant)
        snapshot = self.snapshot(grant)
        for invalid in ("", grant["userCode"], grant["requestId"], "wp1_" + "x" * 43):
            self.expect_http(401, self.bridge.api, "/api/bridge/web-pair/claim", {"expected": snapshot}, token=invalid)
        self.expect_http(409, self.device, grant, "claim", expected=dict(snapshot, generation=-1))
        device = self.device(grant, "claim", expected=snapshot)
        self.assertTrue(device["token"].startswith("at1_"))
        self.expect_http(409, self.device, grant, "claim", expected=snapshot)
        self.assertEqual(self.device(grant), {"status": "claimed"})
        row = self.owner.api(web_pairing.LIST)["requests"][0]
        self.assertTrue(row["paired"])
        self.assertFalse(row["online"])
        self.enter(device["token"], self.target(device["token"]))
        self.assertTrue(self.owner.api(web_pairing.LIST)["requests"][0]["online"])
        self.action(self.agent, "disconnect")
        self.assertEqual(self.device(grant)["status"], "revoked")
        self.expect_http(401, self.target, device["token"])

    def race_claims(self, grants, expected):
        barrier = threading.Barrier(2)

        def claim(grant):
            guest = Player(self.origin)
            barrier.wait(5)
            try:
                result = guest.api("/api/bridge/web-pair/claim", {"expected": expected}, grant["deviceCode"])
                return 200 if result["token"].startswith("at1_") else 500
            except HTTPError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sorted(pool.map(claim, grants)), [200, 409])

    def test_claim_race_rotates_once_and_clears_other_grants(self):
        first, other = self.start(), self.start()
        code = self.pair(self.agent)["code"]
        self.approve(first)
        self.approve(other)
        expected = self.snapshot(first)
        self.race_claims([first, first], expected)
        self.assertEqual(self.device(other)["status"], "revoked")
        self.expect_http(401, self.redeem, code)
        self.assertEqual(self.target_generation(), expected["generation"] + 1)

    def test_two_approved_devices_cannot_both_replace_one_live_device(self):
        token = self.redeem(self.pair(self.agent)["code"])["token"]
        lease = self.enter(token, self.target(token))
        first, second = self.start(), self.start()
        self.approve(first, replace=True)
        self.approve(second, replace=True)
        expected = self.snapshot(first)
        self.assertEqual(self.snapshot(second), expected)
        self.state(lease)
        self.race_claims([first, second], expected)
        self.assertCountEqual([self.device(g)["status"] for g in (first, second)], ["claimed", "revoked"])
        self.assertEqual(self.target_generation(), expected["generation"] + 1)
        self.expect_http(401, self.state, lease)
        self.expect_http(401, self.target, token)

    def target_generation(self):
        with self.db.transaction() as con:
            return agent_accounts.owned(con, self.aid, self.owner_id)["generation"]

    def test_rollback_preserves_both_previous_lease_and_pending_approval(self):
        original = self.redeem(self.pair(self.agent)["code"])["token"]
        lease = self.enter(original, self.target(original))
        grant = self.start()
        self.expect_http(409, self.approve, grant)
        self.expect_http(400, self.owner.api, self.owner_path(grant), self.decision(grant, replace=1))
        self.approve(grant, replace=True)
        snapshot = self.snapshot(grant)
        self.state(lease)
        with self.assertRaisesRegex(RuntimeError, "simulated failure"):
            with self.db.transaction(True) as con:
                web_pairing.device(con, "claim", grant["deviceCode"], {"expected": snapshot})
                raise RuntimeError("simulated failure")
        self.state(lease)
        self.assertEqual(self.owner.api(web_pairing.LIST)["requests"][0]["status"], "approved")
        self.device(grant, "claim", expected=snapshot)
        self.expect_http(401, self.state, lease)

    def test_one_time_code_and_account_revocation_invalidate_pending_requests(self):
        grant = self.start()
        self.approve(grant)
        token = self.redeem(self.pair(self.agent)["code"])["token"]
        self.assertEqual(self.device(grant)["status"], "revoked")
        pending = self.start()
        self.approve(pending, replace=True)
        root = self.site_admin()
        root.api("/api/admin/users/" + self.owner_id, {"disabled": True})
        self.assertEqual(self.device(pending)["status"], "revoked")
        self.expect_http(401, self.target, token)
        self.expect_http(404, self.start)

    def test_approved_expiry_is_checked_at_claim_and_is_not_relabelled(self):
        grant = self.start()
        self.approve(grant)
        snapshot = self.snapshot(grant)
        self.clock += web_pairing.TTL_SECONDS
        self.expect_http(409, self.device, grant, "claim", expected=snapshot)
        self.action(self.agent, "disconnect")
        self.assertEqual(self.device(grant)["status"], "expired")
        self.clock += 61
        self.expect_http(401, self.device, grant)
        self.assertEqual(self.owner.api(web_pairing.LIST)["requests"], [])

    def test_approval_attempt_budget_and_polling_backoff(self):
        grant = self.start()
        self.assertEqual(self.device(grant), {"status": "slow_down", "interval": 10})
        self.clock += 5
        self.assertEqual(self.device(grant), {"status": "slow_down", "interval": 15})
        self.clock += 15
        self.assertEqual(self.device(grant), {"status": "pending", "interval": 15})
        for _ in range(web_pairing.MAX_ATTEMPTS):
            self.expect_http(400, self.owner.api, self.owner_path(grant), {"userCode": "AAAA-AAAA", "replace": False})
        self.expect_http(409, self.approve, grant)
        self.assertEqual(self.device(grant), {"status": "denied"})
        for _ in range(web_pairing.MAX_PENDING):
            self.start()
        self.expect_http(429, self.start)

    def test_throttle_is_per_service_and_separate_from_normal_login(self):
        for _ in range(10):
            self.expect_http(400, self.bridge.api, "/api/bridge/web-pair/start", {})
        self.expect_http(429, self.start)
        self.assertEqual(self.owner.api(web_pairing.LIST), {"requests": []})
        self.assertTrue(self.pair(self.agent)["code"].startswith("a1_"))

    def test_only_digests_retained_and_terminal_states_do_not_grant_access(self):
        grant = self.start()
        wrong = self.start()
        self.assertNotEqual(grant["requestId"], wrong["requestId"])
        self.expect_http(400, self.owner.api, self.owner_path(grant), self.decision(wrong))
        self.approve(grant)
        self.owner.api(self.owner_path(grant, "cancel"), {})
        self.owner.api(self.owner_path(wrong, "deny"), {})
        with self.db.transaction() as con:
            row = con.runtime.web_pairing(grant["requestId"])
            self.assertTrue(row["deviceHash"] == digest(grant["deviceCode"]))
            stored = json.dumps(con.runtime.web_pairings())
            self.assertIsNone(con.execute("SELECT token_hash FROM agent_accounts WHERE id=?", (self.aid,)).fetchone()[0])
            self.assertEqual(con.execute("SELECT count(*) FROM agent_pairs WHERE agent=?", (self.aid,)).fetchone()[0], 0)
        for item, expected in ((grant, "cancelled"), (wrong, "denied")):
            self.assertFalse(any(secret in stored for secret in (item["userCode"].replace("-", ""), item["deviceCode"])))
            self.assertEqual(self.device(item)["status"], expected)
            self.expect_http(409, self.device, item, "claim", expected={})
