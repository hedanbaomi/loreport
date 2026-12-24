import hashlib
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from tools import windows_runtime as runtime


class WindowsRuntimeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cache = Path(temp.name) / "cache"
        self.target = Path(temp.name) / "幕间 portable" / "runtime"
        archive = io.BytesIO()
        with ZipFile(archive, "w") as bundle:
            bundle.writestr("python314._pth", b"old")
            bundle.writestr("example.dist-info/licenses/LICENSE", b"notices")
        self.data = archive.getvalue()
        self.url = "https://example.invalid/runtime.zip"
        digest = hashlib.sha256(self.data).hexdigest()
        pins = patch.object(runtime, "ARTIFACTS", ((self.url, digest),))
        pins.start()
        self.addCleanup(pins.stop)

    @patch.object(runtime, "urlopen")
    def test_verified_download_then_offline(self, download):
        download.return_value = io.BytesIO(self.data)
        runtime.build_runtime(self.target, self.cache)
        offline = self.target.parent / "offline"
        runtime.build_runtime(offline, self.cache)
        download.assert_called_once_with(self.url, timeout=60)
        self.assertEqual((offline / "python314._pth").read_text().splitlines(),
                         ["python314.zip", ".", ".."])
        self.assertEqual((offline / "example.dist-info/licenses/LICENSE").read_bytes(), b"notices")
        self.assertIn(self.url, (offline / "SOURCES.txt").read_text())
        with self.assertRaises(FileExistsError):
            runtime.build_runtime(offline, self.cache)

    @patch.object(runtime, "urlopen")
    def test_bad_download_and_bad_cache_are_rejected_before_extraction(self, download):
        download.return_value = io.BytesIO(b"broken")
        with self.assertRaisesRegex(ValueError, "SHA-256.*download"):
            runtime.build_runtime(self.target, self.cache)
        self.assertFalse(list(self.cache.iterdir()))
        (self.cache / "runtime.zip").write_bytes(b"broken")
        with self.assertRaisesRegex(ValueError, "SHA-256.*cache"):
            runtime.build_runtime(self.target, self.cache)
        download.assert_called_once()
        self.assertFalse(self.target.exists())
