"""Two independent, local HTTP sites. No access to the public announcement service."""
import contextlib
import json
import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import admin
import notices
from server import make_server
from storage import new_password, uid
from tests.test_room import Player


class Sites:
    def __init__(self, path, upstream=None, *, restored=False):
        self.server = make_server("127.0.0.1", 0, path)
        self.source = self.server.app.projects
        self.db = self.server.app.db
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.admin, self.guest = Player(self.origin), Player(self.origin)
        if not restored:
            with self.db.transaction(True) as con:
                admin._local_create(con, {"name": "setup"}, "站长", new_password("example-private"))
        self.admin.api("/api/login", dict(name="站长", password="example-private"))
        self.source._probe = lambda: (upstream or self).guest.api("/api/notices/project?probe=1")
        self.source._download = lambda: (upstream or self).guest.api("/api/notices/project")
        self.sync()

    def sync(self):
        self.source._next = 0
        return self.guest.api("/api/notices")["items"]

    def publish(self, title, scope="site", **changes):
        payload = dict(op="publish", scope=scope, title=title, body="公告正文", expiresAt=0, requestId=uid())
        return self.admin.api("/api/admin/notices", {**payload, **changes})["id"]

    def revoke(self, nid, scope="site"):
        return self.admin.api("/api/admin/notices", dict(op="revoke", scope=scope, id=nid, requestId=uid()))

    def close(self):
        self.server.shutdown()
        self.thread.join(5)
        self.server.server_close()


class AnnouncementTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.folder = Path(d.name)
        self.origin = Sites(self.folder / "main.db")
        self.addCleanup(self.origin.close)
        self.sub = Sites(self.folder / "second.db", self.origin)
        self.addCleanup(self.sub.close)

    def status(self, code, function, *args, **kwargs):
        with self.assertRaises(HTTPError) as err:
            function(*args, **kwargs)
        self.assertEqual(err.exception.code, code)

    def test_site_and_project_scopes_authority_plain_text_and_recall(self):
        a, b = self.origin, self.sub
        self.assertTrue(a.admin.api("/api/admin/notices")["canPublishProject"])
        self.assertFalse(b.admin.api("/api/admin/notices")["canPublishProject"])
        self.status(403, b.publish, "不能跨站发布", "project")
        self.status(401, a.guest.api, "/api/admin/notices")
        user = Player(b.origin)
        user.api("/api/register", {"name": "读者", "password": "test-only-acct"})
        self.status(403, user.api, "/api/admin/notices", {"op": "publish"})
        html = "<img src=x onerror=alert(1)>"
        local = a.publish("仅限本站的通知")
        global_id = a.publish("发行说明", "project", body=html)
        other = b.publish("另一站")
        self.assertEqual({i["id"] for i in a.sync()}, {local, global_id})
        self.assertEqual({i["id"] for i in b.sync()}, {other, global_id})
        public = a.guest.api("/api/notices/project")
        self.assertEqual(len(public["items"]), 1)
        self.assertEqual(public["items"][0]["body"], html)
        self.assertFalse(b.guest.api("/api/notices/project")["items"])
        self.assertNotIn("站长", json.dumps(public, ensure_ascii=False))
        self.assertNotIn("read", public["items"][0])
        self.assertEqual([i["id"] for i in b.admin.api("/api/admin/notices")["items"]], [other])
        self.status(403, b.revoke, global_id, "project")
        self.status(404, b.revoke, global_id, "site")
        a.revoke(global_id, "project")
        self.assertEqual([i["id"] for i in b.sync()], [other])
        self.assertEqual([i["id"] for i in a.sync()], [local])
        b.revoke(other)
        self.assertEqual(b.sync(), [])

    def test_approval_retry_audit_and_per_account_reads(self):
        site = self.sub
        key = uid()
        with ThreadPoolExecutor(4) as pool:
            ids = list(pool.map(lambda _: site.publish("稳定标题", requestId=key), range(4)))
        self.assertEqual(len(set(ids)), 1)
        self.status(400, site.publish, "被改变的标题", requestId=key)
        self.status(400, site.publish, "   ")
        self.status(400, site.publish, "已经到期", expiresAt=1)
        self.status(400, site.publish, "不收脚本字段", url="https://example.invalid/")
        reader = Player(site.origin)
        person = reader.api("/api/register", {"name": "测试读者", "password": "random-password"})["user"]
        data = dict(scope="site", id=ids[0], expectedUserId=person["id"])
        self.status(401, site.guest.api, "/api/notices/read", data)
        self.status(401, site.admin.api, "/api/notices/read", data)
        self.status(401, site.admin.api, "/api/notices?expectedUserId=" + person["id"])
        self.status(404, reader.api, "/api/notices/read", {**data, "scope": "project"})
        for _ in range(2):
            reader.api("/api/notices/read", data)
        self.assertTrue(reader.api("/api/notices")["items"][0]["read"])
        self.assertFalse(site.admin.api("/api/notices")["items"][0]["read"])
        site.revoke(ids[0])
        self.status(404, reader.api, "/api/notices/read", data)
        with site.db.transaction() as con:
            rows = con.execute("SELECT action,details FROM admin_audit WHERE target_type='notice' ORDER BY id")
            self.assertEqual([(r["action"], json.loads(r["details"])) for r in rows], [
                ("notice.publish", {"scope": "site"}), ("notice.revoke", {"scope": "site"}),
            ])

    def test_copy_of_publisher_database_is_still_a_subscriber(self):
        a = self.origin
        a.publish("第一条", "project")
        snapshot = self.folder / "restored.db"
        with contextlib.closing(sqlite3.connect(self.folder / "main.db")) as db:
            with contextlib.closing(sqlite3.connect(snapshot)) as target:
                db.backup(target)
        replica = Sites(snapshot, a, restored=True)
        self.addCleanup(replica.close)
        self.assertFalse(replica.admin.api("/api/admin/notices")["canPublishProject"])
        self.status(403, replica.publish, "不能伪装发布", "project")
        self.assertEqual(replica.admin.api("/api/admin/notices")["items"], [])
        self.assertEqual(replica.guest.api("/api/notices/project")["items"], [])
        self.status(403, replica.revoke, a.sync()[0]["id"], "project")
        a.publish("第二条", "project")
        self.assertEqual({i["title"] for i in replica.sync()}, {"第一条", "第二条"})

    def test_cached_project_expires_gracefully_and_site_remains_available(self):
        a, b = self.origin, self.sub
        visible = a.publish("项目", "project")
        local = b.publish("本地")
        b.sync()
        b.source._download = Mock(side_effect=OSError("offline"))
        self.assertEqual({n["id"] for n in b.sync()}, {local, visible})
        self.assertEqual({n["id"] for n in b.guest.api("/api/notices")["items"]}, {local, visible})
        self.assertEqual(b.source._download.call_count, 1)
        with b.db.transaction(True) as con:
            con.execute("UPDATE notice_source SET received=1")
        self.assertEqual([n["id"] for n in b.sync()], [local])
        a.source._download = Mock(side_effect=OSError("offline"))
        with a.db.transaction(True) as con:
            con.execute("UPDATE notice_source SET received=1")
        self.assertEqual([n["id"] for n in a.sync()], [visible])
        # The content endpoint is unavailable. The independent live identity
        # response still allows the verified origin to withdraw a bad notice.
        a.source._probe = Mock(wraps=a.source._probe)
        a.revoke(visible, "project")
        a.source._probe.assert_called_once_with()
        self.assertFalse(a.sync())

    def test_cold_project_reader_and_busy_origin_do_not_lose_notices(self):
        site = self.origin
        nid = site.publish("开服提醒", "project")
        self.sub.sync()
        src = site.source
        src._origin, src._verified_until, src._probe_next = None, 0, 0
        probe = src._probe
        src._probe = Mock(side_effect=OSError("temporary"))
        # A transient verification failure is not a successful empty list.
        self.assertEqual(self.sub.sync()[0]["id"], nid)
        self.assertEqual(site.guest.api("/api/notices/project?probe=1")["items"], [])
        src._probe = probe
        src._probe_next = 0
        self.assertEqual(site.guest.api("/api/notices/project")["items"][0]["id"], nid)
        self.assertEqual(self.sub.sync()[0]["id"], nid)
        site.sync()
        with src._lock:
            self.status(503, site.publish, "稍后发布", "project")
        self.assertTrue(site.publish("可重试", "project"))

    def test_unverified_refresh_in_progress_is_busy_not_a_denial(self):
        site = self.origin
        nid = site.publish("待核对", "project")
        site.source._verified_until = 0
        self.assertFalse(site.source.publisher)
        with site.source._lock:
            self.status(503, site.publish, "正在核对", "project")
            self.status(503, site.revoke, nid, "project")
        self.assertEqual(site.sync()[0]["id"], nid)
        site.revoke(nid, "project")

    def test_revocation_needs_live_proof_even_during_a_cached_lease(self):
        site = self.origin
        nid = site.publish("官方记录", "project")
        source = site.source
        download = source._download
        source._download = lambda: self.sub.guest.api("/api/notices/project")
        self.status(403, site.revoke, nid, "project")
        self.assertFalse(source.publisher)
        source._download = download
        site.sync()
        self.assertTrue(source.publisher)
        source._download = Mock(side_effect=OSError("feed offline"))
        source._probe = Mock(side_effect=OSError("identity offline"))
        self.status(403, site.revoke, nid, "project")
        self.assertFalse(source.publisher)
        with site.db.transaction() as con:
            self.assertEqual(con.execute("SELECT revoked FROM notices WHERE id=?", (nid,)).fetchone()[0], 0)

    def test_publishing_rechecks_the_live_origin_before_mutation_or_retry(self):
        s = self.origin
        key = uid()
        nid = s.publish("已发布", "project", requestId=key)
        s.source._download = Mock(side_effect=OSError("offline"))
        self.status(403, s.publish, "已发布", "project", requestId=key)
        self.assertFalse(s.source.publisher)
        self.assertEqual(s.source._download.call_count, 1)
        self.status(403, s.publish, "断网后", "project")
        self.status(403, s.revoke, nid, "project")
        self.assertFalse(s.admin.api("/api/admin/notices")["canPublishProject"])
        s.publish("本站仍然可用")
        self.assertEqual({n["title"] for n in s.guest.api("/api/notices")["items"]},
                         {"已发布", "本站仍然可用"})
        with s.db.transaction() as con:
            self.assertEqual(con.execute("SELECT count(*) FROM notices").fetchone()[0], 2)
        s.source._download = lambda: s.guest.api("/api/notices/project")
        s.sync()
        self.assertTrue(s.source.publisher)
        self.assertEqual(nid, s.publish("已发布", "project", requestId=key))

    def test_origin_change_immediately_removes_publishing_and_local_project_feed(self):
        s = self.origin
        nid = s.publish("原站记录", "project")
        s.source._download = lambda: self.sub.guest.api("/api/notices/project")
        self.status(403, s.publish, "不能发布", "project")
        self.assertFalse(s.source.publisher)
        self.assertEqual(s.guest.api("/api/notices/project")["items"], [])
        self.status(403, s.revoke, nid, "project")

    def test_malformed_or_untrusted_fields_and_expiry(self):
        a, b = self.origin, self.sub
        now = int(time.time())
        a.publish("有效", "project", expiresAt=now + 60)
        b.sync()
        raw = a.guest.api("/api/notices/project")
        item = raw["items"][0]
        b.source._download = lambda: dict(raw, items=[dict(item, title="不接收", scope="site")])
        self.assertEqual([n["title"] for n in b.sync()], ["有效"])
        self.assertNotIn("url", notices._validated(dict(raw, items=[dict(item, url="x")]))["items"][0])
        with self.assertRaises(ValueError):
            notices._validated(dict(raw, items=[item, item]))
        with patch("notices.time.time", return_value=now+61):
            self.assertFalse(b.guest.api("/api/notices")["items"])

    def test_fetch_is_fixed_json_without_credentials_or_redirects(self):
        with patch("notices.urllib.request.build_opener") as build:
            response = build.return_value.open.return_value.__enter__.return_value
            response.status = 200
            response.geturl.return_value = notices.PROJECT_FEED
            response.headers.get_content_type.return_value = "application/json"
            response.read.return_value = b"{}"
            notices._download()
            req = build.return_value.open.call_args.args[0]
            self.assertEqual(req.full_url, "https://loreport.luotianyi.fun/api/notices/project")
            self.assertEqual(req.get_method(), "GET")
            self.assertFalse(set(map(str.lower, req.headers)) & {"cookie", "authorization", "referer"})
            self.assertIsNone(build.call_args.args[0].redirect_request(None, None, 302, "", {}, "https://example.invalid"))
            response.geturl.return_value = "https://example.invalid"
            with self.assertRaises(ValueError):
                notices._download()
            response.geturl.return_value = notices.PROJECT_FEED
            response.read.return_value = b" " * (notices.MAX_BYTES + 1)
            with self.assertRaises(ValueError):
                notices._download()


if __name__ == "__main__":
    unittest.main()
