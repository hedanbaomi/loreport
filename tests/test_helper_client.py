import http.client
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from loreport_cli import helper


class HelperClientTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.directory = root / "helper"
        self.human = root / "human"
        self.enterContext(
            patch.dict(
                os.environ,
                LOREPORT_HELPER_CONFIG_DIR=str(self.directory),
                LOREPORT_CONFIG_DIR=str(self.human),
                LOREPORT_SERVER="https://ignored.invalid",
            )
        )
        self.connect = self.enterContext(patch.object(helper.http.client, "HTTPConnection"))
        self.client = self.connect.return_value
        self.response = self.client.getresponse.return_value.__enter__.return_value
        self.response.status = 200
        self.response.read.return_value = b'{"token":"private_token","expiresAt":4102444800000}'
        self.invoke("pair", "--server", "http://127.0.0.1:1234", stdin="private_code\n")
        self.response.read.return_value = b'{"accepted":true}'

    def invoke(self, *args, stdin="", expected=0):
        with (
            patch("sys.stdin", io.StringIO(stdin)),
            patch("sys.stdout", io.StringIO()) as out,
            patch("sys.stderr", io.StringIO()) as err,
        ):
            result = helper.main(["--profile", "pl", *args])
        body = out.getvalue() + err.getvalue()
        self.assertNotIn("private_token", body)
        self.assertNotIn("private_code", body)
        self.assertEqual(result, expected, body)
        return json.loads(body)

    def test_pair_and_read(self):
        method, path, body, headers = self.client.request.call_args.args
        self.assertEqual(
            (method, path, json.loads(body)), ("POST", "/api/helper/pair", {"code": "private_code"})
        )
        self.assertEqual(headers["Origin"], "http://127.0.0.1:1234")
        self.assertNotIn("Authorization", headers)
        self.invoke("read")
        self.connect.assert_called_with("127.0.0.1", 1234, timeout=20)
        method, path, body, headers = self.client.request.call_args.args
        self.assertEqual((method, path, body), ("GET", "/api/helper/read", None))
        self.assertEqual(headers["Authorization"], "Bearer private_token")
        self.assertNotIn("Cookie", headers)
        self.assertFalse(self.human.exists())

    def test_redirect_and_echo(self):
        self.response.status = 307
        self.invoke("read", expected=1)
        self.assertEqual(self.connect.call_count, 2)
        self.response.status = 200
        self.response.read.return_value = b'{"name":"private_token"}'
        self.invoke("read", expected=1)

    def test_helper_diagnostics_do_not_echo_server_errors(self):
        for status, message, code, hint in [
            (400, "骰式格式应为 2d6+3 或 1d20-1", "roll_expression", "expression"),
            (403, "当前身份无权执行此操作", "helper_scope", "roll"),
            (404, "private_token", "unavailable", "不可见"),
            (409, "private_token", "state_changed", "版本"),
            (429, "private_token", "rate_limited", "频繁"),
            (502, "private_token", "bad_gateway", "未确认"),
        ]:
            with self.subTest(status=status):
                self.response.status = status
                self.response.headers = http.client.HTTPMessage()
                self.response.headers["Content-Type"] = "application/json"
                self.response.read.return_value = json.dumps(
                    dict(error=message, trace="private_token")
                ).encode()
                result = self.invoke("roll", "1d20", "--action-id", "stable", expected=1)
                self.assertEqual(result["httpStatus"], status)
                self.assertEqual(result["errorCode"], code)
                self.assertEqual(result["actionId"], "stable")
                self.assertIn(hint, result["error"])
                if status == 502:
                    self.assertIn("--action-id", result["retry"])

    def test_network_advice_distinguishes_reads_and_writes(self):
        self.client.request.side_effect = TimeoutError("private_token")
        read = self.invoke("read", expected=1)
        self.assertEqual(read["errorCode"], "timeout")
        self.assertNotIn("原回执", read["error"])
        write = self.invoke("say", "确认", "--action-id", "stable", expected=1)
        self.assertIn("原回执", write["error"])
        self.assertEqual(write["actionId"], "stable")

    def test_actions(self):
        for args, op, data in [
            (["say", "话"], "chat.send", {"channel": "ic", "text": "话"}),
            (["ooc", "--stdin"], "chat.send", {"channel": "ooc", "text": "正文"}),
            (["dm", "ab", "--stdin"], "chat.send", {"channel": "dm/ab", "text": "正文"}),
            (["roll", "d20", "--modifier", "-2"], "game.roll", {"expression": "d20", "modifier": -2}),
            (["end-turn"], "game.end_turn", {}),
            (["action", "--json"], "game.end_turn", {}),
        ]:
            stdin = json.dumps({"op": op, "data": data}) if args[0] == "action" else "正文"
            result = self.invoke(*args, "--action-id", "test123", stdin=stdin)
            method, path, body, headers = self.client.request.call_args.args
            self.assertEqual((method, path), ("POST", "/api/helper/action"))
            self.assertEqual(json.loads(body), {"id": "test123", "op": op, "data": data})
            self.assertEqual(result["actionId"], "test123")
            self.assertEqual(headers["Origin"], "http://127.0.0.1:1234")

    def test_no_unscoped_actions(self):
        for op, data in [
            ("room.kick", {}),
            ("game.roll", {"expression": "macro"}),
            ("game.roll", {"expression": "d6", "initiative": True}),
            ("chat.send", {"channel": "ic", "text": "hi", "attachments": []}),
        ]:
            self.invoke("action", "--json", stdin=json.dumps({"op": op, "data": data}), expected=2)
        self.invoke("pair", "--server", "http://remote.invalid", expected=2)
        self.connect.assert_called_once()

    def test_retry_id(self):
        self.client.getresponse.side_effect = TimeoutError("private_token")
        result = self.invoke("say", "hi", expected=1)
        self.assertEqual(result["actionId"], json.loads(self.client.request.call_args.args[2])["id"])
