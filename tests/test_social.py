"""Site inbox over real HTTP and temporary SQLite, without a model or external service."""
import base64
import json
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError
from urllib.parse import urlencode

from storage import uid
from tests import test_agent_accounts as fixtures
from tests.test_room import Player


class SocialTests(unittest.TestCase):
    def setUp(self):
        self.site = s = fixtures.AgentAccountTests()
        self.addCleanup(s.doCleanups)
        s.setUp()
        self.a, self.aid = s.owner, s.owner_id
        self.b = Player(s.origin)
        self.bid = s.auth(self.b, "渡鸦")["id"]
        self.expect = s.expect_http

    def add(self, user, other, op="request", relation=None, rid=None):
        return user.api("/api/social/friend", {
            "op": op, "userId": other, "relationId": relation, "requestId": rid or uid(),
        })

    def connect(self):
        self.add(self.a, self.bid)
        request = self.b.api("/api/social")["incoming"][0]
        self.add(self.b, self.aid, "accept", request["relationId"])
        return request["relationId"]

    def message(self, user, other, text, kind="user", rid=None):
        return user.api("/api/social/send", dict(
            kind=kind, id=other, text=text, requestId=rid or uid(),
        ))["message"]

    def chat(self, user, other, kind="user", **params):
        return user.api("/api/social/chat?" + urlencode(dict(kind=kind, id=other, **params)))

    def mount(self):
        agent = self.site.make_agent()
        key = self.site.redeem(self.site.pair(agent)["code"])["token"]
        return agent, key

    def claim(self, token):
        return self.site.bridge.api("/api/bridge/agent-dm", {}, token=token)["job"]

    def answer(self, token, job, text="回答"):
        body = {"id": job["id"], "claim": job["claim"]}
        body.update({"text": text} if text else {"failed": True})
        return self.site.bridge.api("/api/bridge/agent-dm-reply", body, token=token)

    def test_exact_lookup_and_no_site_roles_or_account_confusion(self):
        self.expect(401, self.site.bridge.api, "/api/social")
        self.expect(401, self.a.api, "/api/social?expectedUserId=" + self.bid)
        self.expect(401, self.a.api, "/api/social/send", {
            "kind": "user", "id": self.bid, "expectedUserId": self.bid, "text": "换号后", "requestId": uid(),
        })
        self.expect(400, self.a.api, "/api/social/user?name=Owner")
        self.expect(404, self.b.api, "/api/social/user?name=Own")
        self.expect(400, self.b.api, "/api/social/user?name=Owner&name=Other")
        self.expect(400, self.b.api, "/api/social/user?name=Owner&list=true")
        me = self.b.api("/api/social/user?name=owner")["user"]
        self.assertEqual(me, {"kind": "user", "id": self.aid, "name": "Owner", "relation": "none",
                              "relationId": None, "avatar": None, "agents": []})
        self.assertEqual(self.a.api("/api/social")["chats"], [])

    def test_one_message_each_atomic_and_idempotent_before_and_after_removal(self):
        def attempt(i):
            try:
                return self.message(self.a, self.bid, f"问候 {i}", rid=f"send-{i}")
            except HTTPError as exc:
                return exc.code
        with ThreadPoolExecutor(6) as pool:
            results = list(pool.map(attempt, range(6)))
        self.assertEqual(results.count(403), 5)
        sent = next(m for m in results if isinstance(m, dict))
        first = results.index(sent)
        self.assertEqual(attempt(first), sent)
        self.expect(409, self.message, self.a, self.bid, "重复改写", "user", f"send-{first}")
        self.assertFalse(self.chat(self.a, self.bid)["canSend"])
        self.assertTrue(self.chat(self.b, self.aid)["canSend"])
        self.message(self.b, self.aid, "回信")
        self.expect(403, self.message, self.b, self.aid, "第二封")
        self.add(self.a, self.bid)
        self.expect(403, self.message, self.a, self.bid, "只有申请还不算好友")
        link = self.b.api("/api/social")["incoming"][0]["relationId"]
        self.add(self.b, self.aid, "accept", link)
        for _ in range(3):
            self.message(self.a, self.bid, "成为好友")
            self.message(self.b, self.aid, "回信")
        self.add(self.a, self.bid, "remove", link)
        self.expect(403, self.message, self.a, self.bid, "不能刷新额度")
        self.assertEqual(len(self.chat(self.b, self.aid)["messages"]), 8)
        self.assertEqual(self.a.api("/api/social/summary"), {"unread": 4, "pending": 0})

    def test_only_recipient_can_accept_or_decline_and_old_requests_stay_old(self):
        key = uid()
        self.add(self.a, self.bid, rid=key)
        self.add(self.a, self.bid, rid=key)
        incoming = self.b.api("/api/social")["incoming"]
        self.assertEqual(len(incoming), 1)
        old = incoming[0]["relationId"]
        self.assertEqual(self.b.api("/api/social/summary")["pending"], 1)
        self.expect(403, self.add, self.a, self.bid, "accept", old)
        self.expect(403, self.add, self.b, self.aid, "cancel", old)
        self.expect(409, self.add, self.b, self.aid)
        self.add(self.b, self.aid, "decline", old)
        self.add(self.a, self.bid, rid=key)
        self.assertFalse(self.b.api("/api/social")["incoming"])
        self.add(self.a, self.bid)
        current = self.a.api("/api/social")["outgoing"][0]["relationId"]
        self.expect(409, self.add, self.b, self.aid, "accept", old)
        self.add(self.a, self.bid, "cancel", current)
        link = self.connect()
        self.expect(409, self.add, self.b, self.aid, "remove", current)
        self.assertEqual(self.a.api("/api/social")["friends"][0]["relationId"], link)

    def test_history_cursor_read_watermark_and_same_key_retry(self):
        self.connect()
        key = uid()
        with ThreadPoolExecutor(4) as pool:
            sent = list(pool.map(lambda _: self.message(self.b, self.aid, "一次", rid=key), range(4)))
        self.assertEqual(len({m["id"] for m in sent}), 1)
        self.expect(400, self.message, self.b, self.aid, "  ")
        self.expect(400, self.message, self.b, self.aid, "字" * 4001)
        for i in range(52):
            self.message(self.b, self.aid, str(i))
        inbox = self.a.api("/api/social")
        self.assertEqual((inbox["unread"], inbox["chats"][0]["unread"]), (53, 53))
        latest = self.chat(self.a, self.bid)
        self.assertTrue(latest["more"])
        self.assertEqual(len(latest["messages"]), 50)
        old = self.chat(self.a, self.bid, before=latest["messages"][0]["id"])
        self.assertEqual([m["text"] for m in old["messages"]], ["一次", "0", "1"])
        self.assertFalse(old["more"])
        read = dict(kind="user", id=self.bid, through=old["messages"][-1]["id"])
        for _ in range(2):
            self.a.api("/api/social/read", read)
        self.assertEqual(self.a.api("/api/social/summary")["unread"], 50)
        self.assertFalse(self.b.api("/api/social/summary")["unread"])
        stranger = Player(self.site.origin)
        outsider = self.site.auth(stranger, "旁观")["id"]
        self.assertEqual(self.chat(stranger, self.bid)["messages"], [])
        self.expect(404, self.a.api, "/api/social/read", dict(read, id=outsider))
        self.expect(400, self.chat, self.a, self.bid, before="oops")


    def test_friend_avatar_access_follows_relation_and_ai_opt_in(self):
        from tests.test_media import make_png

        def upload(path):
            result = self.a.api(path, {"data": base64.b64encode(make_png()).decode()})
            return result["avatar"]

        human = upload("/api/me/avatar")
        agent, _ = self.mount()
        portrait = upload("/api/agents/" + agent["id"] + "/avatar")
        self.expect(404, self.b.api, human)
        self.expect(404, self.b.api, portrait)
        relation = self.connect()
        contact = self.b.api("/api/social")["friends"][0]
        self.assertEqual(contact["avatar"], human)
        self.assertEqual(contact["agents"][0]["avatar"], portrait)
        for url in (human, portrait):
            self.assertTrue(self.b.api(url))
        self.site.action(agent, "privacy", allowFriendDM=False, revision=0)
        self.expect(404, self.b.api, portrait)
        self.assertTrue(self.b.api(human))
        self.add(self.b, self.aid, "remove", relation)
        self.expect(404, self.b.api, human)

    def test_read_only_marks_the_page_that_was_loaded(self):
        self.connect()
        for i in range(55):
            self.message(self.b, self.aid, "递信" + str(i))
        latest = self.chat(self.a, self.bid)
        self.assertEqual(latest["unreadBefore"], 5)
        window = latest["messages"]
        self.a.api("/api/social/read", {
            "kind": "user", "id": self.bid, "from": window[0]["id"], "through": window[-1]["id"],
        })
        self.assertEqual(self.a.api("/api/social/summary")["unread"], 5)
        self.assertEqual(self.a.api("/api/social")["chats"][0]["unread"], 5)
        self.assertEqual(self.chat(self.a, self.bid, before=window[0]["id"])["unreadBefore"], 0)

    def test_private_device_scopes_and_exactly_once_replies(self):
        agent, token = self.mount()
        target = agent["id"]
        outsider = Player(self.site.origin)
        self.site.auth(outsider, "陌生访客")
        self.expect(404, self.message, self.b, target, "未授权", "agent")
        self.expect(403, self.site.bridge.api, "/api/social", token=token)
        self.expect(401, self.a.api, "/api/bridge/agent-dm", {})
        self.connect()
        self.assertIsNone(self.claim(token))
        peer = self.b.api("/api/social")["friends"][0]["agents"][0]
        self.assertEqual(set(peer), {"kind", "id", "name", "avatar", "ownerId", "ownerName",
                                    "own", "paired", "ready"})
        self.assertTrue(peer["ready"])
        self.assertFalse(peer["own"])
        self.assertTrue(self.a.api("/api/social")["mine"][0]["own"])
        self.assertNotIn(agent["persona"], json.dumps(peer))
        self.message(self.a, target, "主人机密", "agent")
        mine = self.claim(token)
        self.assertEqual(mine["history"], [])
        receipt = "/api/bridge/agent-dm-receipt"
        probe = {"id": mine["id"], "claim": mine["claim"], "text": "主人专属回复"}
        self.expect(401, self.site.bridge.api, receipt, probe)
        self.assertEqual(self.site.bridge.api(receipt, probe, token=token), {"ok": False, "status": "unconfirmed"})
        self.assertTrue(self.answer(token, mine, "主人专属回复")["ok"])
        self.assertEqual(self.site.bridge.api(receipt, probe, token=token), {"ok": True})
        self.assertEqual(self.site.bridge.api(receipt, dict(probe, claim="a" * 43), token=token),
                         {"ok": False, "status": "cancelled"})
        key = uid()
        with ThreadPoolExecutor(4) as pool:
            ids = list(pool.map(lambda _: self.message(self.b, target, "好友消息", "agent", key)["id"], range(4)))
        self.assertEqual(len(set(ids)), 1)
        with ThreadPoolExecutor(4) as pool:
            jobs = list(pool.map(lambda _: self.claim(token), range(4)))
        self.assertEqual(jobs.count(None), 3)
        job = next(j for j in jobs if j)
        self.assertEqual(job["history"], [])
        self.assertEqual(set(job), {"agentName", "id", "claim", "senderName", "history", "text"})
        self.assertEqual(job["senderName"], "渡鸦")
        self.assertNotIn("主人机密", json.dumps(job, ensure_ascii=False))
        self.assertEqual(self.chat(self.b, target, "agent")["messages"][0]["status"], "thinking")
        self.assertEqual(self.answer(token, dict(job, claim="a"*43)), {"ok": False, "status": "cancelled"})
        with ThreadPoolExecutor(3) as pool:
            outcomes = list(pool.map(lambda _: self.answer(token, job), range(3)))
        self.assertEqual(outcomes, [{"ok": True}]*3)
        self.expect(409, self.answer, token, job, "不同的回执")
        self.expect(404, self.chat, outsider, target, "agent")
        self.assertEqual([m["text"] for m in self.chat(self.b, target, "agent")["messages"]], ["好友消息", "回答"])
        self.assertEqual([m["text"] for m in self.chat(self.a, target, "agent")["messages"]], ["主人机密", "主人专属回复"])
        self.assertEqual(self.b.api("/api/social/summary")["unread"], 1)
        self.assertEqual(self.a.api("/api/social/summary")["unread"], 1)
        self.message(self.b, target, "再问", "agent")
        following = self.claim(token)
        self.assertEqual(following["history"], [{"role": "user", "text": "好友消息"},
                                                {"role": "assistant", "text": "回答"}])
        self.assertTrue(self.answer(token, following, None)["ok"])
        self.assertEqual(self.chat(self.b, target, "agent")["messages"][-1]["status"], "failed")

    def test_removing_a_device_identity_preserves_history_and_other_conversations(self):
        self.connect()
        agent, token = self.mount()
        target = agent["id"]
        survivor, other_token = self.mount()
        self.message(self.a, target, "owner message", "agent")
        self.answer(token, self.claim(token), "owner reply")
        self.message(self.b, target, "friend message", "agent")
        outstanding = self.claim(token)
        sent = self.message(self.b, survivor["id"], "different agent", "agent", rid="keep")
        self.message(self.b, self.aid, "human chat")
        preview = self.a.api(f"/api/agents/{target}/remove-preview")
        self.assertNotIn("friend message", json.dumps(preview))
        self.site.action(agent, "remove", confirmName=agent["name"], impact=preview["impact"])
        self.expect(401, self.answer, token, outstanding)
        for participant in (self.a, self.b):
            self.expect(404, self.chat, participant, target, "agent")
            self.assertNotIn(target, json.dumps(participant.api("/api/social")))
        self.assertEqual(self.a.api("/api/social/summary")["unread"], 1)
        self.assertEqual(self.chat(self.a, self.bid)["messages"][-1]["text"], "human chat")
        self.assertEqual(self.message(self.b, survivor["id"], "different agent", "agent", rid="keep")["id"], sent["id"])
        self.assertEqual(self.claim(other_token)["text"], "different agent")
        with self.site.db.transaction() as con:
            self.assertFalse(con.execute("SELECT 1 FROM social_jobs WHERE agent=?", (target,)).fetchone())
            history = con.execute(
                """SELECT m.body,m.status FROM social_messages m JOIN social_chats c ON c.id=m.chat
                   WHERE c.agent=? ORDER BY m.id""", (target,),
            ).fetchall()
            self.assertEqual([r["body"] for r in history], ["owner message", "owner reply", "friend message"])
            self.assertEqual(history[-1]["status"], "cancelled")
        replacement, new_token = self.mount()
        self.message(self.b, replacement["id"], "fresh", "agent")
        self.assertEqual(self.claim(new_token)["history"], [])

    def test_unfriend_reconnect_and_device_repair_discard_outstanding_jobs(self):
        link = self.connect()
        agent, token = self.mount()
        target = agent["id"]
        self.message(self.b, target, "旧关系", "agent")
        pending = self.claim(token)
        self.message(self.b, target, "另一条", "agent")
        self.add(self.b, self.aid, "remove", link)
        self.expect(404, self.chat, self.b, target, "agent")
        self.assertFalse(self.b.api("/api/social")["chats"])
        self.connect()
        self.assertFalse(self.answer(token, pending)["ok"])
        self.assertIsNone(self.claim(token))
        self.assertEqual({m["status"] for m in self.chat(self.b, target, "agent")["messages"]}, {"cancelled"})
        self.message(self.b, target, "新关系", "agent")
        live = self.claim(token)
        self.assertFalse(live["history"])
        self.site.action(agent, "disconnect")
        replacement = self.site.redeem(self.site.pair(agent)["code"])["token"]
        self.expect(401, self.answer, token, live)
        self.assertFalse(self.answer(replacement, live)["ok"])
        self.message(self.b, target, "重新挂载", "agent")
        self.assertFalse(self.claim(replacement)["history"])

    def test_timeout_does_not_requeue_inference(self):
        agent, token = self.mount()
        self.message(self.a, agent["id"], "测试", "agent")
        job = self.claim(token)
        with self.site.db.transaction(True) as con:
            con.execute("UPDATE social_jobs SET lease_until=1")
        self.assertIsNone(self.claim(token))
        self.assertFalse(self.answer(token, job)["ok"])
        self.message(self.a, agent["id"], "等候", "agent")
        with self.site.db.transaction(True) as con:
            con.execute("UPDATE social_messages SET at=? WHERE status='queued'", (int(time.time())-86401,))
        self.assertIsNone(self.claim(token))
        self.assertEqual([m["status"] for m in self.chat(self.a, agent["id"], "agent")["messages"]],
                         ["failed", "failed"])

    def test_disable_and_delete_invalidate_device_work_and_preview_without_text(self):
        root = self.site.site_admin()
        self.connect()
        agent, token = self.mount()
        self.message(self.b, agent["id"], "不会出现在后台的私信", "agent")
        job = self.claim(token)
        url = "/api/admin/users/" + self.bid
        root.api(url, {"disabled": True})
        self.assertFalse(self.answer(token, job)["ok"])
        self.assertFalse(self.a.api("/api/social")["friends"])
        root.api(url, {"disabled": False})
        self.assertFalse(self.answer(token, job)["ok"])
        path = "/api/admin/users/" + self.aid + "/delete"
        first = root.api(path)
        self.assertNotIn("不会出现在后台", json.dumps(first, ensure_ascii=False))
        self.message(self.a, self.bid, "删除预览后的消息")
        self.expect(409, root.api, path, {"impact": first["impact"], "confirmName": "Owner"})
        second = root.api(path)
        self.assertEqual(second["socialChats"], 2)
        result = root.api(path, {"impact": second["impact"], "confirmName": "Owner"})
        self.assertEqual(result["counts"]["socialLinks"], 1)
        with self.site.db.transaction() as con:
            for table in ("social_messages", "social_chats", "social_links", "social_jobs", "social_receipts"):
                self.assertEqual(con.execute("SELECT count(*) FROM " + table).fetchone()[0], 0, table)
        self.assertNotIn("不会出现在后台", json.dumps(root.api("/api/admin/audit"), ensure_ascii=False))
        self.expect(401, self.claim, token)


if __name__ == "__main__":
    unittest.main()
