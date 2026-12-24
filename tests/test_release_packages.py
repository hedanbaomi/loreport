"""Local-only fixtures for public metadata, archives and version switching."""
import hashlib
import io
import json
import os
import sqlite3
import stat
import tarfile
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import release_info as info
from tools import linux_runtime, pack_release as pack
from tools.release import manager


def metadata(tag="v0.1.1", asset=info.SERVER):
    return {
        "tag_name": tag, "draft": False, "prerelease": False,
        "assets": [{"name": asset, "size": 120, "state": "uploaded",
                    "digest": "sha256:" + "b" * 64, "browser_download_url": info.asset_url(tag, asset)}],
    }


class Metadata(unittest.TestCase):
    def test_numeric_versions_and_fixed_download_address(self):
        self.assertGreater(info.version_key("v0.10.0"), info.version_key("v0.9.20"))
        for v in (None, True, 13, "dev", "1.2.3", "v1.2", "v1.0.0-rc1", "v01.2.3",
                  "v1.0.0/other", "v1.2.3?x=bad", "v1.0.9999999999", "v1.0.3\n"):
            with self.subTest(v=v), self.assertRaises(ValueError):
                info.asset_url(v, info.WINDOWS)
        for asset in info.ASSETS:
            data = metadata(asset=asset)
            actual = info._validated(data, asset)
            self.assertEqual(actual["tag"], "v0.1.1")
            self.assertEqual(actual["url"], f"https://github.com/hedanbaomi/loreport/releases/download/v0.1.1/{asset}")
            self.assertEqual(actual["sha256"], "b" * 64)

    def test_unpublished_duplicate_or_unverified_asset_rejected(self):
        data = metadata()
        file = data["assets"][0]
        for bad in (None, [], dict(data, draft=True), dict(data, prerelease=True),
                    dict(data, tag_name="latest"), dict(data, assets=[]), dict(data, assets=[file, file])):
            with self.assertRaises(ValueError):
                info._validated(bad, info.SERVER)
        for changes in ({"digest": None}, {"state": "starter"}, {"size": False}, {"size": -1},
                        {"size": info.MAX_ASSET + 1}, {"name": info.WINDOWS},
                        {"browser_download_url": "https://example.invalid/other.zip"}):
            with self.assertRaises(ValueError):
                info._validated(dict(data, assets=[{**file, **changes}]), info.SERVER)

    @patch("release_info.urllib.request.build_opener")
    def test_fixed_api_conditional_request_and_bounded_metadata(self, build):
        res = build.return_value.open.return_value
        res.geturl.return_value = info.LATEST
        res.headers.get_content_type.return_value = "application/json"
        res.status = 200
        res.headers.get.return_value = '"cache"'
        res.read.return_value = json.dumps(metadata()).encode()
        parsed, etag = info.fetch_latest(info.SERVER)
        self.assertEqual(parsed["size"], 120)
        self.assertEqual(etag, '"cache"')
        request = build.return_value.open.call_args.args[0]
        self.assertIsNone(request.data)
        self.assertEqual(request.full_url, "https://api.github.com/repos/hedanbaomi/loreport/releases/latest")
        self.assertEqual({h.lower() for h in request.headers}, {"accept", "user-agent"})
        res.read.return_value = b" " * (info.MAX_METADATA + 1)
        with self.assertRaises(ValueError):
            info.fetch_latest(info.SERVER)
        build.return_value.open.side_effect = HTTPError(info.LATEST, 304, "", {}, None)
        self.assertEqual(info.fetch_latest(info.SERVER, etag), (None, etag))
        self.assertEqual(build.return_value.open.call_args.args[0].get_header("If-none-match"), etag)
        build.return_value.open.side_effect = HTTPError(info.LATEST, 304, "", {}, None)
        with self.assertRaises(HTTPError):
            info.fetch_latest(info.SERVER)

    def test_marker_absence_is_source_and_corruption_is_not(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = root / info.MARKER
            self.assertIsNone(info.read_install(root))
            good = dict(format=1, tag="v0.1.0", revision="a" * 40, asset=info.SERVER)
            path.write_text(json.dumps(good), encoding="utf8")
            self.assertEqual(info.read_install(root), good)
            for value in (None, "bad", {}, dict(good, format=True), dict(good, tag="v02.0.0"),
                          dict(good, revision="abcd"), dict(good, asset="../other"), dict(good, url="other")):
                path.write_text(json.dumps(value), encoding="utf8")
                with self.assertRaises(ValueError):
                    info.read_install(root)
            path.write_bytes(b" " * 2049)
            with self.assertRaises(ValueError):
                info.read_install(root)


def sample(tag, asset):
    data = {
        "server.py": b"server", "admin.py": b"admin", "manager.py": b"manager",
        "release_info.py": b"metadata", "web/v3/index.html": b"<title>test</title>", "LICENSE": b"license",
        info.MARKER: pack.encoded(dict(tag=tag, asset=asset, revision="a"*40, format=1)),
    }
    if asset == info.WINDOWS:
        data["runtime/python.exe"] = b"windows"
    elif asset == info.LINUX:
        data["runtime/bin/python3"] = b"linux"
    else:
        data.update({"Dockerfile": b"docker", "compose.yaml": b"compose", "requirements.txt": b"req"})
    data[manager.MANIFEST] = pack.encoded({k: pack.digest(v) for k, v in data.items()})
    entries = {"Loreport/CURRENT": info.current_bytes(tag, asset)}
    entries.update({f"Loreport/versions/{tag}/{name}": raw for name, raw in data.items()})
    return entries


class Installer(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.path = Path(d.name)
        self.root = self.path / "安装 目录"
        self.active = self.root / "CURRENT"
        self.app = self.root / "versions/v0.1.0"
        self.next = self.root / "versions/v0.2.0"
        self.db = self.root / "data/byoh.sqlite3"
        self.db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("CREATE TABLE rooms (name TEXT)")
            db.execute("INSERT INTO rooms VALUES ('雾港')")
            db.commit()
        self.config = self.root / ".env"
        self.config.write_bytes(b"LOREPORT_PORT=18899")

    def prepare(self, asset):
        for name, data in sample("v0.1.0", asset).items():
            path = self.root / name.removeprefix("Loreport/")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        self.current = self.active.read_bytes()
        archive = self.path / asset
        pack.make_archive(sample("v0.2.0", asset), asset, archive)
        self.blob = archive.read_bytes()
        self.meta = dict(tag="v0.2.0", url=info.asset_url("v0.2.0",asset), size=len(self.blob),
                         sha256=hashlib.sha256(self.blob).hexdigest())

    def attempt(self, body, only=False):
        with patch("release_info.fetch_latest", return_value=(self.meta, "")), \
                patch("tools.release.manager.urllib.request.build_opener") as build:
            response = io.BytesIO(body)
            response.status = 200
            build.return_value.open.return_value = response
            manager.update(self.root, self.app, check_only=only)
            return build.return_value.open.call_count

    def verify_update(self):
        self.assertEqual(self.attempt(self.blob, True), 0)
        self.assertEqual(self.active.read_bytes(), self.current)
        self.assertEqual(self.attempt(self.blob), 1)
        self.assertEqual(manager.verify(self.next)["tag"], "v0.2.0")
        self.assertEqual(self.active.read_text("ascii").strip(), "v0.2.0")
        self.assertTrue(self.app.is_dir())
        self.assertEqual(self.config.read_bytes(), b"LOREPORT_PORT=18899")
        snap, = list((self.root / "data/backups").glob("*.sqlite3"))
        for file in (self.db, snap):
            with closing(sqlite3.connect(file)) as db:
                self.assertEqual(db.execute("SELECT name FROM rooms").fetchone()[0], "雾港")

    def test_native_upgrade_keeps_database_backup_config_and_previous_version(self):
        self.prepare(info.SERVER)
        self.verify_update()

    def test_windows_upgrade_uses_crlf_for_findstr(self):
        self.prepare(info.WINDOWS)
        self.verify_update()
        self.assertEqual(self.active.read_bytes(), b"v0.2.0\r\n")

    @unittest.skipUnless(os.name == "posix", "POSIX executable bit")
    def test_linux_upgrade_preserves_executable(self):
        self.prepare(info.LINUX)
        self.verify_update()
        self.assertTrue(os.access(self.next / "runtime/bin/python3", os.X_OK))

    def test_no_update_or_downgrade_and_fail_closed_on_unknown_origin(self):
        self.prepare(info.SERVER)
        for tag in ("v0.0.8", "v0.1.0"):
            self.meta["tag"] = tag
            self.assertEqual(self.attempt(self.blob), 0)
        (self.app / info.MARKER).unlink()
        with self.assertRaises(ValueError):
            self.attempt(self.blob)
        self.assertEqual(self.active.read_bytes(), self.current)

    def test_partial_download_digest_mismatch_and_custom_edits_preserve_old_install(self):
        self.prepare(info.SERVER)
        for body in (self.blob[:-1], self.blob + b"extra", bytes(len(self.blob))):
            with self.assertRaises(ValueError):
                self.attempt(body)
        (self.app / "server.py").write_bytes(b"local change")
        with self.assertRaisesRegex(ValueError, "定制内容"):
            self.attempt(self.blob)
        self.assertEqual(self.active.read_bytes(), self.current)
        self.assertFalse(self.next.exists())

    def test_wrong_version_or_missing_program_does_not_switch(self):
        self.prepare(info.SERVER)
        for entries in (sample("v0.2.1", info.SERVER), sample("v0.2.0", info.WINDOWS),
                        {"Loreport/CURRENT": b"v0.2.0"}):
            pkg = self.path / "fake"
            pack.make_archive(entries, info.SERVER, pkg)
            body = pkg.read_bytes()
            self.meta.update(size=len(body),sha256=pack.digest(body))
            with self.assertRaises(ValueError):
                self.attempt(body)
            self.assertEqual(self.active.read_bytes(), self.current)
            self.assertFalse(self.next.exists())

    def test_retry_after_interrupted_switch_reuses_only_the_verified_version(self):
        self.prepare(info.SERVER)
        with patch("tools.release.manager.backup", side_effect=OSError("unwritable")):
            with self.assertRaises(OSError):
                self.attempt(self.blob)
        self.assertTrue(self.next.exists())
        self.assertEqual(self.active.read_bytes(), self.current)
        self.verify_update()

    def test_backup_is_hidden_until_the_integrity_check_and_rename(self):
        dest = self.root / "data/backups"
        real_connect = sqlite3.connect
        seen = []

        def observe(path, *args, **kwargs):
            if isinstance(path, Path):
                seen.append(path.suffix)
                self.assertEqual(list(dest.glob("*.sqlite3")), [])
            return real_connect(path, *args, **kwargs)

        with patch.object(sqlite3, "connect", side_effect=observe):
            path = manager.backup(self.db, dest)
        self.assertEqual(seen, [".partial"])
        self.assertEqual(path.suffix, ".sqlite3")
        self.assertFalse(list(dest.glob("*.partial")))

    def test_admin_allowed_during_play_but_not_while_switching_version(self):
        self.prepare(info.WINDOWS)
        with (patch.object(manager, "ROOT", self.root), patch.object(manager, "APP", self.app),
              patch.object(manager.runpy, "run_module") as run, patch.object(manager.sys, "argv", [])):
            with manager.exclusive(self.root):
                manager.main(["admin", "--help"])
                run.assert_called_once()
            run.reset_mock()
            # Simulate a real updater after backup, before committing CURRENT.
            def during_switch(root, app):
                with self.assertRaises(RuntimeError):
                    manager.main(["admin", "--help"])
            with patch.object(manager, "update", side_effect=during_switch):
                manager.main(["update"])
            run.assert_not_called()

    def test_running_guard_and_recovery(self):
        with manager.exclusive(self.root):
            with self.assertRaises(RuntimeError):
                with manager.exclusive(self.root):
                    self.fail("two holders")
        with manager.exclusive(self.root):
            pass

    def test_invalid_names_duplicate_paths_and_links_are_not_installed(self):
        self.prepare(info.SERVER)
        for name in ("../data", "/abspath", "empty//part", "C:/path", "nul.txt", "dir/..",
                     "x" + chr(92) + "test"):
            with self.assertRaises(ValueError):
                manager._join(self.path, name)
        archive = self.path / "test.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            item = tarfile.TarInfo("Loreport/versions/v0.2.0/file")
            item.type = tarfile.SYMTYPE
            item.linkname = "../../../data"
            tar.addfile(item)
        with self.assertRaises(ValueError):
            manager.unpack(archive, self.next, "v0.2.0", info.SERVER)
        item = zipfile.ZipInfo("Loreport/versions/v0.2.0/test")
        item.external_attr = (stat.S_IFLNK | 0o777) << 16
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr(item, "target")
        with self.assertRaises(ValueError):
            manager.unpack(archive, self.next, "v0.2.0", info.WINDOWS)
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("Loreport/versions/v0.2.0/app.py", "a")
            z.writestr("Loreport/versions/v0.2.0/APP.py", "b")
        with self.assertRaisesRegex(ValueError, "重复文件"):
            manager.unpack(archive, self.next, "v0.2.0", info.WINDOWS)
        self.assertEqual(self.active.read_bytes(), self.current)

    def test_download_redirect_allowlist(self):
        for url in ("https://github.com.example.invalid/asset", "file:///tmp/fake", "http://github.com/file",
                    "https://example.invalid@github.com/"):
            with self.assertRaises(ValueError):
                manager._Downloads().redirect_request(None, None, 302, "redirect", {}, url)


class ReleaseBuilder(unittest.TestCase):
    def test_linux_stdlib_keeps_source_and_drops_distributor_caches(self):
        self.assertTrue(linux_runtime._runtime_file("lib/python3.14/encodings/utf_8.py"))
        self.assertFalse(linux_runtime._runtime_file("lib/python3.14/encodings/__pycache__/utf_8.cpython-314.pyc"))
        self.assertFalse(linux_runtime._runtime_file("lib/python3.14/site-packages/pip/__init__.py"))

    def test_runtime_allowlist_does_not_copy_the_repository(self):
        root = Path(__file__).resolve().parents[1]
        files = {"Dockerfile": (root / "Dockerfile").read_bytes(),
                 "LICENSE": b"license", "tools/release/manager.py": b"manager",
                 "web/v3/index.html": b"html", "data/private.sqlite3": b"private",
                 "tests/example.py": b"test", "docs/example.md": b"docs"}
        for line in files["Dockerfile"].decode().splitlines():
            if line.startswith("COPY ") and not line.startswith("COPY web "):
                files.update({name:b"runtime" for name in line.split()[1:-1]})
        packed = pack.runtime_files(files)
        self.assertIn("web/v3/index.html", packed)
        self.assertIn("release_info.py", packed)
        self.assertNotIn("data/private.sqlite3", packed)
        self.assertNotIn("docs/example.md", packed)
        self.assertNotIn("tests/example.py", packed)
        files["web/example.deployer"] = b"private"
        with self.assertRaises(ValueError):
            pack.runtime_files(files)
