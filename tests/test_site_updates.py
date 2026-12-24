"""Only temporary sites, accounts and local transport doubles. No calls to GitHub."""
import contextlib
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import admin
import release_info
import site_updates as updates
from tests.test_notices import Sites
from tests.test_room import Player

A, B, C = "a" * 40, "b" * 40, "c" * 40


class MonitorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "test.sqlite3"
        self.now = 120000
        self.download = Mock(return_value=([A], '"tag"'))

    def monitor(self, revision=A):
        return updates.Monitor(self.db, revision, download=self.download, clock=lambda: self.now)

    def packaged(self, tag="v1.9.0", asset=release_info.WINDOWS):
        return updates.Monitor(self.db, tag, asset=asset, download=self.download, clock=lambda: self.now)

    def test_install_marker_selects_only_the_matching_source(self):
        with patch.object(release_info, "read_install", return_value=None):
            self.assertEqual(updates.Monitor.for_install(self.db, B).local, B)
        with patch.object(release_info, "read_install", side_effect=ValueError("invalid marker")):
            with self.assertRaises(ValueError):
                updates.Monitor.for_install(self.db, B)
        package = dict(tag="v1.9.0", revision=A, asset=release_info.SERVER, format=1)
        with (patch.object(release_info, "read_install", return_value=package),
              patch.object(release_info, "fetch_latest", return_value=({"tag": "v1.10.0"}, '"tag"')) as latest,
              patch.object(updates, "fetch") as main):
            m = updates.Monitor.for_install(self.db, B)
            m._poll()
            latest.assert_called_once_with(release_info.SERVER, "")
            main.assert_not_called()
            self.assertEqual(m.view()["installed"], "v1.9.0")
            self.assertEqual(m.view()["downloadUrl"], release_info.asset_url("v1.10.0", release_info.SERVER))

    def test_release_comparison_ack_and_distinct_caches(self):
        self.monitor()._poll()
        m = self.packaged()
        self.assertEqual(m.view()["state"], "unknown")
        self.assertEqual(m.view()["releaseUrl"], "")
        for head, state in (("v1.8.10", "ahead"), ("v1.9.0", "current"), ("v1.10.0", "available")):
            self.download.return_value = {"tag": head}, '"release"'
            m._poll()
            view = m.view()
            self.assertEqual(view["channel"], "release")
            self.assertEqual(view["state"], state)
            self.assertEqual(view["notify"], state == "available")
            self.assertEqual(bool(view["downloadUrl"]), state == "available")
            self.assertEqual(view["releaseUrl"], release_info.page_url(head))
        m.handle(True, {"op": "acknowledge", "head": "v1.10.0"})
        restarted = self.packaged()
        self.assertFalse(restarted.view()["notify"])
        self.assertTrue(restarted.view()["downloadUrl"])
        self.assertEqual(self.monitor().view()["head"], A)
        self.assertEqual(self.packaged(asset=release_info.SERVER).view()["head"], "")
        self.assertEqual(self.packaged("v1.10.0").view()["state"], "current")
        self.assertFalse(self.packaged("v2.0.0").view()["notify"])
        self.download.return_value = {"tag": "v1.10.1"}, '"new"'
        restarted._poll()
        with self.assertRaises(ValueError):
            restarted.handle(True, {"op": "acknowledge", "head": "v1.10.0"})
        self.assertTrue(restarted.view()["notify"])

    def test_release_outage_etag_and_invalid_metadata(self):
        m = self.packaged()
        for tag in (A, "v1.10.0-rc.1", "v1.10.0/other", None):
            m._cache.write_text(json.dumps({"history": [tag], "checked": self.now}))
            self.assertEqual(self.packaged().view()["state"], "unknown")
            self.download.return_value = {"tag": tag}, ""
            m._poll()
            self.assertTrue(m.view()["error"])
            self.assertFalse(m.view()["downloadUrl"])
        self.download.return_value = {"tag": "v1.10.0"}, '"release"'
        m._poll()
        self.download.side_effect = OSError("offline")
        m._poll()
        self.assertTrue(m.view()["error"])
        self.assertTrue(m.view()["notify"])
        self.assertFalse(m.handle(True, {"op": "check"})["checking"])
        self.download.side_effect = None
        self.download.return_value = None, '"release"'
        m._poll()
        self.download.assert_called_with('"release"')
        self.assertEqual(m.view()["head"], "v1.10.0")
        self.assertFalse(m.view()["error"])

    def test_same_tip_history_and_private_acknowledgement(self):
        m = self.monitor()
        m._poll()
        self.assertEqual(m.view()["state"], "current")
        self.assertFalse(m.view()["notify"])
        self.assertEqual(m.view()["nextCheckAt"], self.now + 21600)
        self.download.return_value = [B, A], '"tag2"'
        self.now += 21600
        m._poll()
        self.download.assert_called_with('"tag"')
        self.assertEqual(m.view()["state"], "available")
        self.assertTrue(m.view()["notify"])
        with self.assertRaises(ValueError):
            m.handle(True, {"op": "acknowledge", "head": A})
        for _ in range(2):
            self.assertFalse(m.handle(True, {"op": "acknowledge", "head": B})["notify"])
        restarted = self.monitor()
        self.assertFalse(restarted.view()["notify"])
        self.assertEqual(restarted.view()["head"], B)
        self.assertEqual(self.monitor(B).view()["state"], "current")
        self.assertEqual(self.monitor(C).view()["state"], "different")
        self.download.return_value = [C, B, A], ""
        restarted._poll()
        self.assertTrue(restarted.view()["notify"])
        self.assertEqual(restarted.view()["head"], C)
        self.assertEqual(self.monitor(C).view()["state"], "current")

    def test_losing_build_marker_tracks_previous_head_without_false_alert(self):
        # A host can rebuild the same checkout without its revision build arg.
        self.monitor(A)._poll()
        unmarked = self.monitor("")
        self.assertEqual(unmarked.view()["state"], "tracking")
        self.assertFalse(unmarked.view()["notify"])
        unmarked._poll()
        self.assertFalse(self.monitor("").view()["notify"])
        self.download.return_value = [B, A], ""
        unmarked._poll()
        self.assertTrue(self.monitor("").view()["notify"])
        self.assertEqual(self.monitor("").view()["state"], "changed")
        self.assertEqual(self.monitor(A).view()["state"], "available")
        marked = self.monitor(A)
        marked._poll()
        self.assertTrue(self.monitor("").view()["notify"])
        marked.handle(True, {"op": "acknowledge", "head": B})
        self.assertFalse(self.monitor("").view()["notify"])

    def test_unmarked_archive_observes_changes_across_restarts(self):
        m = self.monitor("")
        self.assertEqual(m.view()["state"], "unknown")
        m._poll()
        self.assertEqual(m.view()["state"], "tracking")
        self.assertFalse(m.view()["notify"])
        later = self.monitor("")
        self.download.return_value = [B, A], ""
        later._poll()
        self.assertEqual(later.view()["state"], "changed")
        self.assertTrue(later.view()["notify"])
        self.assertTrue(self.monitor("").view()["notify"])
        later.handle(True, {"op": "acknowledge", "head": B})
        self.assertFalse(self.monitor("").view()["notify"])

    def test_network_failure_preserves_revision_and_backs_off(self):
        m = self.monitor()
        self.download.return_value = [B, A], '"v1"'
        m._poll()
        previous = m.view()
        self.now += 600
        self.download.side_effect = OSError("network unavailable")
        m._poll()
        self.assertEqual(m.view()["head"], B)
        self.assertTrue(m.view()["notify"])
        self.assertTrue(m.view()["error"])
        self.assertEqual(m.view()["nextCheckAt"], self.now + 900)
        self.assertEqual(m.view()["checkedAt"], previous["checkedAt"])
        self.assertNotIn("network unavailable", json.dumps(m.view()))
        m._poll()
        self.assertEqual(m.view()["nextCheckAt"], self.now + 1800)
        self.download.side_effect = None
        self.download.return_value = None, '"v1"'
        m._poll()
        self.assertFalse(m.view()["error"])
        self.assertEqual(m.view()["checkedAt"], self.now)
        self.assertEqual(m.view()["head"], B)

    def test_remote_rate_limit_delays_manual_and_scheduled_requests(self):
        m = self.monitor()
        for code, headers, delay in (
            (429, {"Retry-After": "3400"}, 3400),
            (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "125000"}, 5000),
        ):
            self.download.side_effect = HTTPError(updates.ORIGIN, code, "", headers, None)
            m._poll()
            self.assertEqual(m.view()["nextCheckAt"], self.now + delay)
            self.assertEqual(m.view()["canCheckAt"], self.now + delay)
            self.now += delay - 1
            self.assertFalse(m.handle(True, {"op": "check"})["checking"])
            self.now -= delay - 1
        self.download.side_effect = HTTPError(updates.ORIGIN, 429, "", {"Retry-After": "9" * 5000}, None)
        m._poll()
        self.assertTrue(m.view()["error"])
        self.assertLessEqual(m.view()["nextCheckAt"], self.now + updates.INTERVAL)

    def test_unusable_cache_and_empty_history_fail_closed(self):
        for content in ('{', '[]', '{"history":["bogus"],"checked":50}'):
            updates._file(self.db, "updates.json").write_text(content)
            m = self.monitor()
            self.assertEqual(m.view()["state"], "unknown")
        for response in [[], [A, A], ["<script>"], [3], None]:
            self.download.return_value = response, ""
            m._poll()
            self.assertTrue(m.view()["error"])
            self.assertFalse(m.view()["notify"])
            self.assertFalse(m.view()["head"])
        self.assertEqual(updates.installed_revision("", self.db.parent), "")
        self.assertEqual(updates.installed_revision(B.upper()), B)
        with self.assertRaises(ValueError):
            updates.installed_revision("a" * 7)

    def test_transport_has_one_source_no_redirects_and_no_site_data(self):
        with patch("site_updates.urllib.request.build_opener") as build:
            opener = build.return_value
            row = opener.open.return_value
            row.status = 200
            row.geturl.return_value = updates.ORIGIN
            row.headers.get_content_type.return_value = "application/json"
            row.headers.get.return_value = 'W/"server-tag"'
            row.read.return_value = json.dumps([{"sha": B, "author": "unused"}]).encode()
            self.assertEqual(updates.fetch(""), ([B], 'W/"server-tag"'))
            request = opener.open.call_args.args[0]
            self.assertEqual(request.full_url, "https://api.github.com/repos/hedanbaomi/loreport/commits?sha=main&per_page=50")
            self.assertEqual(request.get_method(), "GET")
            self.assertIsNone(request.data)
            self.assertEqual(set(k.lower() for k in request.headers), {"accept", "user-agent"})
            handler = build.call_args.args[0]
            self.assertIsNone(handler.redirect_request(None, None, 302, "", {}, "https://example.invalid"))
            row.geturl.return_value = "https://example.invalid"
            with self.assertRaises(ValueError):
                updates.fetch("")
            row.geturl.return_value = updates.ORIGIN
            for content in [b"{}", b"[]", b" " * (updates.MAX_BYTES + 1), b'[{"sha":"untrusted"}]']:
                row.read.return_value = content
                with self.assertRaises(ValueError):
                    updates.fetch("")
            opener.open.side_effect = HTTPError(updates.ORIGIN, 304, "", {}, None)
            self.assertEqual(updates.fetch('"v1"'), (None, '"v1"'))
            self.assertEqual(opener.open.call_args.args[0].get_header("If-none-match"), '"v1"')
            opener.open.side_effect = HTTPError(updates.ORIGIN, 304, "", {}, None)
            with self.assertRaises(HTTPError):
                updates.fetch("")

    def test_worker_runs_without_user_traffic_coalesces_and_stops(self):
        began, release, second = threading.Event(), threading.Event(), threading.Event()

        def download(_):
            if began.is_set():
                second.set()
                return [B, A], ""
            began.set()
            if not release.wait(4):
                raise OSError("test timed out")
            return [A], ""

        m = updates.Monitor(self.db, A, download=download)
        with patch.object(updates, "INTERVAL", 1), m:
            try:
                self.assertTrue(began.wait(2))
                self.assertTrue(m.view()["checking"])
                for _ in range(4):
                    m.handle(True, {"op": "check"})
                self.assertFalse(second.is_set())
            finally:
                release.set()
            self.assertTrue(second.wait(3))
        self.assertFalse(m._worker.is_alive())
        self.assertTrue(m.view()["notify"])


class OperatorVisibilityTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "subscriber.sqlite3"
        origin = Sites(Path(tmp.name) / "official.sqlite3")
        self.addCleanup(origin.close)
        self.site = Sites(self.path, origin)
        self.addCleanup(self.site.close)
        self.now = 120000
        self.monitor = updates.Monitor(self.path, A, download=lambda _: ([B, A], ""), clock=lambda: self.now)
        self.site.server.app.updates = self.monitor
        self.monitor._poll()
        self.operator = self.site.admin
        self.id = self.operator.api("/api/me")["user"]["id"]
        self.update = "/api/admin/updates?expectedUserId=" + self.id
        self.inbox = "/api/notices?expectedUserId="
        self.other, self.member = Player(self.site.origin), Player(self.site.origin)
        for client, name in ((self.other, "副站长"), (self.member, "玩家")):
            client.api("/api/register", dict(name=name, password="test-only-password"))
        self.cli("grant", "副站长")
        self.other.api("/api/login", dict(name="副站长", password="test-only-password"))

    def cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            admin.main(["--db", str(self.path), *args])

    def denied(self, code, client, path, body=None):
        with self.assertRaises(HTTPError) as caught:
            client.api(path, body)
        self.assertEqual(caught.exception.code, code)

    def test_release_details_are_only_for_the_bound_operator(self):
        monitor = updates.Monitor(self.path, "v1.0.0", asset=release_info.SERVER,
                                  download=lambda _: ({"tag": "v1.0.1"}, ""))
        self.site.server.app.updates = monitor
        monitor._poll()
        self.cli("deployer", "站长")
        view = self.operator.api(self.update)
        self.assertEqual(view["downloadUrl"], release_info.asset_url("v1.0.1", release_info.SERVER))
        self.assertEqual(self.operator.api(self.inbox + self.id), {"items": [], "deploymentUpdate": True})
        for client in (self.other, self.member):
            own = client.api("/api/me")["user"]["id"]
            self.denied(403, client, "/api/admin/updates?expectedUserId=" + own)
            self.assertEqual(client.api(self.inbox + own), {"items": []})
        self.denied(400, self.operator, self.update, {"op": "install"})
        self.denied(400, self.operator, self.update, {"op": "acknowledge", "head": B})
        self.operator.api(self.update, {"op": "acknowledge", "head": "v1.0.1"})
        self.assertEqual(self.operator.api(self.inbox + self.id), {"items": []})

    def test_binding_is_local_and_does_not_confer_project_publishing(self):
        self.denied(403, self.operator, self.update)
        with self.assertRaises(SystemExit):
            self.cli("deployer", "玩家")
        self.cli("deployer", "站长")
        self.assertTrue(self.operator.api("/api/admin/dashboard")["canCheckUpdates"])
        self.assertEqual(self.operator.api(self.update)["head"], B)
        self.assertTrue(self.operator.api(self.inbox + self.id)["deploymentUpdate"])
        self.assertFalse(self.operator.api("/api/admin/notices")["canPublishProject"])
        self.assertNotIn("deploymentUpdate", self.operator.api("/api/notices"))
        self.assertNotIn("deploymentUpdate", self.operator.api("/api/notices/project"))
        # A request carrying a device Authorization header is never a web operator.
        device = "fixture-device"
        self.assertNotIn("deploymentUpdate", self.operator.api(self.inbox + self.id, token=device))
        self.assertNotIn("canCheckUpdates", self.operator.api("/api/admin/dashboard", token=device))
        for endpoint in (self.update, "/api/admin/notices"):
            with self.assertRaises(HTTPError) as denied:
                self.operator.api(endpoint, token=device)
            self.assertEqual(denied.exception.code, 403)
        self.assertNotIn("canCheckUpdates", self.other.api("/api/admin/dashboard"))
        self.denied(401, self.site.guest, self.update)
        for client in (self.member, self.other):
            own = client.api("/api/me")["user"]["id"]
            own_route = "/api/admin/updates?expectedUserId=" + own
            self.assertEqual(client.api(self.inbox + own), {"items": []})
            self.denied(403, client, own_route)
            self.denied(403, client, self.update, {"op": "check"})
            self.denied(401, client, self.inbox + self.id)
        self.denied(401, self.operator, "/api/admin/updates?expectedUserId=old")
        self.denied(400, self.operator, self.update, {"op": "check", "url": "https://example.invalid/"})
        self.denied(400, self.operator, self.update, {"op": "acknowledge", "head": C})
        self.assertFalse(self.operator.api(self.update, {"op": "acknowledge", "head": B})["notify"])
        self.assertEqual(self.operator.api(self.inbox + self.id), {"items": []})
        with self.site.db.transaction() as con:
            self.assertEqual(con.execute("SELECT count(*) FROM notice_reads").fetchone()[0], 0)
        self.assertFalse(self.operator.api(self.update, {"op": "check"})["checking"])
        self.now += updates.COOLDOWN + 1
        self.assertTrue(self.operator.api(self.update, {"op": "check"})["checking"])
        self.cli("deployer", "副站长")
        self.denied(403, self.operator, self.update)
        self.assertTrue(self.other.api("/api/admin/dashboard")["canCheckUpdates"])
        self.cli("deployer", "--clear")
        self.assertNotIn("canCheckUpdates", self.other.api("/api/admin/dashboard"))

    def test_operator_access_does_not_revive_after_web_account_changes(self):
        path = "/api/admin/users/" + self.id
        for before, after in (
            ({"siteRole": "member"}, {"siteRole": "admin"}),
            ({"disabled": True}, {"disabled": False}),
        ):
            self.cli("deployer", "站长")
            self.assertEqual(self.operator.api(self.update)["head"], B)
            self.other.api(path, before)
            self.other.api(path, after)
            self.operator.api("/api/login", {"name": "站长", "password": "example-private"})
            self.denied(403, self.operator, self.update)
            self.assertNotIn("deploymentUpdate", self.operator.api(self.inbox + self.id))
        self.cli("deployer", "站长")
        self.assertTrue(self.operator.api("/api/admin/dashboard")["canCheckUpdates"])
        with patch("admin._interactive_password", return_value=admin.new_password("new-test-only")):
            self.cli("reset", "站长")
        self.operator.api("/api/login", {"name": "站长", "password": "new-test-only"})
        self.denied(403, self.operator, self.update)
        self.cli("deployer", "站长")
        self.assertTrue(self.operator.api("/api/admin/dashboard")["canCheckUpdates"])

    def test_subscriber_operator_can_only_manage_local_records(self):
        self.cli("deployer", "站长")
        self.assertTrue(self.operator.api(self.update)["notify"])
        nid = self.site.publish("本站维护")
        for op in ("publish", "revoke"):
            self.denied(403, self.operator, "/api/admin/notices", {
                "op": op, "scope": "project", "requestId": "another-host", "id": nid})
        self.assertEqual(self.operator.api("/api/notices/project")["items"], [])
        self.assertEqual(self.site.sync()[0]["id"], nid)
        self.site.revoke(nid)
        self.assertFalse(self.site.sync())
