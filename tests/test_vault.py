import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from bridge import vault
from bridge.client import BridgeError


def token():
    return "at1_" + secrets.token_urlsafe(32)


class VaultTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / ("a" * 64)
        self.root.mkdir()

    def test_validation_and_redaction(self):
        backend = mock.Mock()
        with (
            mock.patch.object(vault, "_Windows", return_value=backend),
            mock.patch.object(vault.sys, "platform", "win32"),
        ):
            store = vault.Store(self.root)
        for value in (None, "at1_" + "a" * 42, "at1_" + "!" * 43, token() + "x"):
            with self.assertRaisesRegex(
                BridgeError, "^secure credential storage unavailable$"
            ):
                store.save(value)
        backend.save.assert_not_called()
        secret = token()
        backend.save.side_effect = RuntimeError(secret)
        with self.assertRaises(BridgeError) as caught:
            store.save(secret)
        self.assertNotIn(secret, str(caught.exception))
        self.assertTrue(caught.exception.__suppress_context__)
        backend.load.return_value = "invalid"
        with self.assertRaises(BridgeError):
            store.load()
        with self.assertRaises(BridgeError):
            vault.Store(self.root.parent / "bad")

    def test_probe_is_independent_and_cleaned_on_failure(self):
        backend = mock.Mock()
        backend.load.side_effect = RuntimeError("sensitive")
        with (
            mock.patch.object(vault, "_Windows", return_value=backend),
            mock.patch.object(vault.sys, "platform", "win32"),
        ):
            store = vault.Store(self.root)
        with self.assertRaises(BridgeError):
            store.probe()
        name, value = backend.save.call_args.args
        self.assertNotEqual(name, "device")
        self.assertTrue(vault._valid(value))
        backend.delete.assert_called_once_with(name)

    def test_linux_contract_and_no_secrets_in_arguments(self):
        secret = token()
        completed = subprocess.CompletedProcess([], 0, b"", b"")
        with (
            mock.patch.object(
                vault.shutil, "which", return_value=str(self.root / "secret-tool")
            ),
            mock.patch.object(vault.subprocess, "run", return_value=completed) as run,
        ):
            backend = vault._Linux(self.root, "f" * 64)
            backend.save("device", secret)
            args, kwargs = run.call_args
            self.assertNotIn(secret, repr(args))
            self.assertEqual(kwargs["input"], secret.encode())
            run.return_value = subprocess.CompletedProcess(
                [], 0, (secret + "\n").encode(), b""
            )
            self.assertEqual(backend.load("device"), secret)
            run.return_value = subprocess.CompletedProcess([], 1, b"", b"")
            with self.assertRaises(OSError):
                backend.load("device")
            run.return_value = subprocess.CompletedProcess(
                [], 1, b"", b"service error " + secret.encode()
            )
            with self.assertRaises(OSError):
                backend.load("device")
        with mock.patch.object(vault.shutil, "which", return_value=None):
            with self.assertRaises(OSError):
                vault._Linux(self.root, "f" * 64)

    def test_linux_absence_checks_service_without_touching_device(self):
        entries = {}

        def run(args, input, **kwargs):
            operation, name = args[1], args[-1]
            if operation == "store":
                entries[name] = input
                return subprocess.CompletedProcess(args, 0, b"", b"")
            if operation == "clear":
                entries.pop(name, None)
                return subprocess.CompletedProcess(args, 0, b"", b"")
            return (
                subprocess.CompletedProcess(args, 0, entries[name] + b"\n", b"")
                if name in entries
                else subprocess.CompletedProcess(args, 1, b"", b"")
            )

        with (
            mock.patch.object(
                vault.shutil, "which", return_value=str(self.root / "secret-tool")
            ),
            mock.patch.object(vault.subprocess, "run", side_effect=run),
        ):
            backend = vault._Linux(self.root, "f" * 64)
            self.assertIsNone(backend.load("device"))
            self.assertEqual(entries, {})

    def test_macos_keychain_native_operations(self):
        backend = object.__new__(vault._Mac)
        backend.service = b"service"
        backend.lib, backend.core = mock.Mock(), mock.Mock()
        item = vault.ctypes.c_void_p(123)
        backend._find = mock.Mock(return_value=(item, token()))
        backend.lib.SecKeychainItemModifyAttributesAndData.return_value = 0
        backend.lib.SecKeychainItemDelete.return_value = 0
        value = token()
        backend.save("device", value)
        backend.lib.SecKeychainItemModifyAttributesAndData.assert_called_once_with(
            item, None, len(value), value.encode()
        )
        backend.delete("device")
        backend.lib.SecKeychainItemDelete.assert_called_once_with(item)
        backend._find.return_value = (None, None)
        backend.lib.SecKeychainAddGenericPassword.return_value = 0
        backend.save("device", value)
        backend.lib.SecKeychainAddGenericPassword.assert_called_once()
        self.assertIsNone(backend.load("device"))

    def test_platform_failure_is_redacted(self):
        secret = token()
        for platform, backend in (("darwin", "_Mac"), ("linux", "_Linux")):
            with (
                self.subTest(platform=platform),
                mock.patch.object(vault.sys, "platform", platform),
                mock.patch.object(vault, backend, side_effect=OSError(secret)),
            ):
                with self.assertRaises(BridgeError) as caught:
                    vault.Store(self.root)
                self.assertEqual(str(caught.exception), vault._ERROR)

    @unittest.skipUnless(sys.platform == "win32", "requires Windows DPAPI")
    def test_real_windows_roundtrip_isolation_and_no_plaintext(self):
        other = Path(self.temp.name) / ("b" * 64)
        other.mkdir()
        first, second = vault.Store(self.root), vault.Store(other)
        a, b = token(), token()
        try:
            self.assertIsNone(first.load())
            first.save(a)
            first.probe()
            self.assertEqual(first.load(), a)
            self.assertIsNone(second.load())
            second.save(b)
            self.assertEqual(second.load(), b)
            self.assertEqual(first.load(), a)
            for path in Path(self.temp.name).rglob("*"):
                if path.is_file():
                    data = path.read_bytes()
                    self.assertNotIn(a.encode(), data)
                    self.assertNotIn(b.encode(), data)
            # A copied ciphertext cannot be decrypted under another identity's entropy.
            (other / "credential").write_bytes((self.root / "credential").read_bytes())
            with self.assertRaises(BridgeError):
                second.load()
            (other / "credential").write_bytes(b"x" * 65537)
            with self.assertRaises(BridgeError):
                second.load()
            (other / "credential").unlink()
            os.link(self.root / "credential", other / "credential")
            with self.assertRaises(BridgeError):
                second.load()
            (other / "credential").unlink()
            first.delete()
            first.delete()
            self.assertIsNone(first.load())
        finally:
            first.delete()
            second.delete()


if __name__ == "__main__":
    unittest.main()
