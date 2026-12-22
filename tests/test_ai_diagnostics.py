"""Private HTTP diagnostics with the real turn pipeline and a temporary campaign."""

from contextlib import contextmanager
import io
import json
import http.client
from pathlib import Path
import socket
import ssl
import unittest
from unittest.mock import patch

import test_bridge_live as live
import test_encounter_rulings as rulings
from bridge import client, diagnostics, dsh, player_cards, story, turn_context
from bridge import wake_transports as wake
from integrations import mcp_stdio
from server import Handler

SECRET = "NEVER_FORWARD_PRIVATE_RESPONSE"


def response(message, status=400, **extra):
    raw = json.dumps(dict(error=message, **extra), ensure_ascii=False).encode()
    return diagnostics.read_code(io.BytesIO(raw), status)


@contextmanager
def lose_first_reply(op):
    """Let the test application commit before replacing its reply with a 502."""
    route = Handler.route
    seen = []

    def lose_first_response(handler, post, path, *args):
        answer = route(handler, post, path, *args)
        if post and path == "/api/bridge/action":
            data = json.loads(handler.request.body)
            if data.get("op") == op:
                seen.append(data)
                if len(seen) == 1:
                    return handler.send(502, dict(error=SECRET))
        return answer

    with patch.object(Handler, "route", lose_first_response):
        yield seen


class Diagnostics(unittest.TestCase):
    def test_status_defaults_distinguish_ambiguous_writes(self):
        cases = {
            400: "参数",
            401: "失效",
            403: "权限",
            404: "不可见",
            405: "方法",
            408: "超时",
            409: "冲突",
            410: "失效",
            413: "过大",
            415: "格式",
            422: "字段",
            429: "频繁",
            500: "服务端",
            501: "支持",
            502: "网关",
            503: "不可用",
            504: "超时",
            524: "上游",
        }
        for status, text in cases.items():
            with self.subTest(status=status):
                denied = client.HTTPFailure(status, writing=True)
                self.assertIn(text, str(denied))
                self.assertIn(f"HTTP {status}", str(denied))
                self.assertEqual(denied.status, status)
                self.assertEqual(
                    "结果未确认" in str(denied), status >= 500 or status in (408, 429)
                )
                self.assertNotIn("相同操作 ID", str(client.HTTPFailure(status)))

    def test_model_provider_is_never_misdiagnosed_as_seat_access(self):
        peer = dsh.ACP({}, Path.cwd())
        for status, label in (
            (400, "参数"),
            (404, "模型名称"),
            (502, "网关"),
            (504, "超时"),
        ):
            fault = f"unexpected status {status} {SECRET}"
            for result in (
                wake._codex_error(1, b"", fault.encode()),
                peer._acp_error("session/prompt", {"message": fault}),
            ):
                self.assertIn(label, result)
                self.assertIn(str(status), result)
                self.assertNotIn("席位", result)
                self.assertNotIn(SECRET, result)
        result = wake._codex_error(1, b"", b"HTTP 403 denied")
        self.assertIn("模型使用权限", result)
        self.assertNotIn("战役", result)
        self.assertIn(
            "上下文", wake._codex_error(1, b"", b"status 400 context_length_exceeded")
        )
        self.assertIsNone(diagnostics.upstream_status("session id 4401502"))
        self.assertIn("监听路径", diagnostics.endpoint(404, webhook=True))

    def test_action_hints_follow_the_server_fields_and_keep_values_private(self):
        import battle_rules

        self.assertEqual(diagnostics._ACTION_TEXT, battle_rules._TEXT)
        self.assertEqual(set(diagnostics.FALLBACK_OPTIONS), set(battle_rules._OPTIONS))
        current = battle_rules.action_reference()["options"]
        for key, values in current.items():
            for value in values:
                self.assertIsNone(diagnostics.action_option_hint({key: value}, current))
        hint = client._prepare_hint(
            {"units": [{}, {"actions": [{}, {"slot": SECRET}]}]}
        )
        self.assertIn("units[1].actions[1]", hint)
        self.assertIn("reaction", hint)
        self.assertNotIn(SECRET, hint)
        self.assertEqual(response("动作字段 dc 超出整数范围"), "action_dc")
        self.assertEqual(response("动作字段 slot 无效"), "action_slot")

    def test_runtime_diagnostic_for_local_model_failure(self):
        adapter = client.HTTPAdapter(
            "http://127.0.0.1:10101/v1/chat/completions", "model"
        )
        job = dict(channel="ic", id="job", seat="pl", text="test", step=0)
        ctx = dict(snapshot=dict(me=dict(id="pl", role="pl"), game={}, events=[]))
        with patch.object(client, "request_json", side_effect=client.HTTPFailure(403)):
            with self.assertRaisesRegex(client.BridgeError, "本机推理端点") as raised:
                adapter.respond(job, ctx)
        self.assertNotIn("席位", str(raised.exception))

    def test_catalog_is_unambiguous_and_uses_bounded_local_text(self):
        seen = set()
        for code, (suggestion, *messages) in diagnostics._RULES.items():
            self.assertTrue(suggestion)
            self.assertLess(len(suggestion), 160)
            for message in messages:
                with self.subTest(message=message):
                    self.assertNotIn(message, seen)
                    seen.add(message)
                    self.assertEqual(response(message, detail=SECRET), code)
                    self.assertNotIn(SECRET, str(diagnostics.describe(400, code)))
        self.assertGreater(len(seen), 150)

    def test_no_raw_untrusted_text_in_any_diagnostic(self):
        for message in (
            SECRET,
            [SECRET],
            {"code": SECRET},
            "角色卡版本冲突 " + SECRET,
            "战棋 含未知字段 " + SECRET,
            "data " + SECRET + "必须是整数",
        ):
            for status in (400, 403, 404, 409, 422, 502):
                code = response(message, status, code=SECRET)
                item = diagnostics.describe(status, code, op=SECRET, writing=True)
                self.assertNotIn(SECRET, str(item))
        self.assertEqual(response("需要主持权限：combat", 403), "permission_combat")
        self.assertIsNone(response("需要主持权限：" + SECRET, 403))
        self.assertIsNone(response("角色卡不存在", 404))
        self.assertEqual(
            response("第 2 行宽度无效，请使用等宽的 2 至 24 列"), "map_grid"
        )
        self.assertEqual(response("H3 有未定义的地形符号"), "map_grid")

    def test_html_truncation_invalid_json_and_failed_body_read_keep_status(self):
        for source in (
            b"<html>not game data</html>",
            b"\xff",
            b'["bad"]',
            b'{"error":null}',
            b"[" * 1700 + b"]" * 1700,
            b"x" * 10000,
        ):
            stream = io.BytesIO(source)
            self.assertIsNone(diagnostics.read_code(stream, 400))
            self.assertLessEqual(stream.tell(), diagnostics.MAX_BODY + 1)
        source = io.BytesIO(json.dumps({"error": "缺少变更内容"}).encode())
        source.headers = http.client.HTTPMessage()
        source.headers["Content-Type"] = "text/html"
        self.assertIsNone(diagnostics.read_code(source, 400))
        self.assertEqual(source.tell(), 0)
        source.headers["Content-Type"] = "application/json"
        self.assertIsNone(diagnostics.read_code(source, 502))
        self.assertEqual(source.tell(), 0)
        with patch.object(
            source, "read", side_effect=http.client.IncompleteRead(b"bad")
        ):
            source.headers.replace_header("Content-Type", "application/json")
            self.assertIsNone(diagnostics.read_code(source, 400))

    def test_transport_types_never_include_details(self):
        for kind, code in (
            (ConnectionRefusedError, "refused"),
            (TimeoutError, "timeout"),
            (socket.gaierror, "dns"),
            (ssl.SSLCertVerificationError, "tls_certificate"),
            (ssl.SSLError, "tls"),
            (http.client.RemoteDisconnected, "interrupted"),
        ):
            item = diagnostics.network(kind(SECRET), writing=True)
            self.assertEqual(item["errorCode"], code)
            self.assertNotIn(SECRET, str(item))
            self.assertIn("原回执", item["error"])

    def test_private_and_shared_projection_separate_successes_from_failures(self):
        bad = dict(
            index=0,
            op="game.roll",
            ok=False,
            **diagnostics.describe(400, "roll_expression"),
        )
        good = dict(
            index=1,
            op="scene.move",
            ok=True,
            deliveryNotice=diagnostics.recovery(502, True),
        )
        source = dict(
            job=dict(
                id="job", channel="ic", seat="kp", step=1, action_receipts=[bad, good]
            ),
            context=dict(
                snapshot=dict(me=dict(id="kp", role="kp"), events=[], game={})
            ),
        )
        for view in (
            json.loads(wake._prompt(source)),
            turn_context.project(source, {}),
        ):
            self.assertEqual(view["job"]["action_receipts"], [bad, good])
            self.assertIn("receiptGuide", view["context"])
        public = json.loads(wake._prompt(source, public_only=True))
        self.assertEqual(
            public["job"]["action_receipts"],
            [
                dict(index=0, op="game.roll", ok=False),
                dict(index=1, op="scene.move", ok=True),
            ],
        )
        self.assertNotIn("receiptGuide", public["context"])
        for token in (
            "errorCode",
            "deliveryNotice",
            "httpStatus",
            "HTTP 400",
            "502",
            "roll_expression",
        ):
            self.assertNotIn(token, str(public))

    def test_private_recovery_notice_for_chat_never_includes_message_or_audience(self):
        expected = [
            dict(
                index=0,
                op="chat.send",
                ok=True,
                deliveryNotice=diagnostics.recovery(502, True),
            ),
            dict(
                index=1,
                op="chat.send",
                ok=False,
                **diagnostics.describe(403, op="chat.send"),
            ),
        ]
        raw = [dict(r, result={"text": SECRET, "audience": [SECRET]}) for r in expected]
        turn = dict(
            job=dict(id="job", channel="ic", seat="kp", step=1, action_receipts=raw),
            context=dict(
                snapshot=dict(me=dict(id="kp", role="kp"), game={}, events=[])
            ),
        )
        for projected in (
            json.loads(wake._prompt(turn)),
            turn_context.project(turn, {}),
        ):
            self.assertEqual(projected["job"]["action_receipts"], expected)
            self.assertNotIn(SECRET, str(projected))
        public = json.loads(wake._prompt(turn, public_only=True))
        self.assertFalse(public["job"]["action_receipts"])
        self.assertNotIn("receiptGuide", public["context"])
        self.assertNotIn(SECRET, str(public))

    def test_lookup_projection_recreates_only_safe_diagnostics(self):
        def refusal(op):
            return dict(
                index=0, op=op, ok=False, error=SECRET, errorCode="lookup_budget"
            )

        row = refusal("library.query")
        (library,) = wake._library_receipts([row], {}, {})
        (card,) = player_cards.receipts(
            {}, dict(action_receipts=[refusal("card.query")])
        )
        view = dict(
            id="room",
            kind="campaign",
            historyVersion="history:1",
            me=dict(id="kp", kind="ai", role="kp"),
        )
        projected = {}
        story.attach(
            dict(snapshot=view),
            dict(
                id="job",
                seat="kp",
                channel="ic",
                action_receipts=[refusal("story.query")],
            ),
            dict(snapshot={}),
            projected,
        )
        (item,) = projected["action_receipts"]
        for r in (library, card, item):
            self.assertEqual(r["errorCode"], "lookup_budget")
            self.assertIn("次数", r["error"])
            self.assertNotIn(SECRET, str(r))


class CampaignHTTP(unittest.TestCase):
    def setUp(self):
        site = self.site = rulings.RefereeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        site.auto_kp()
        self.request = site.play(site.command(4))
        self.job, _ = site.prompt()
        self.job["step"] = 0
        self.save = site.save(self.request)
        self.adapter = client.FileAdapter(site.root / "feedback", strict_access=True)

    def sync(self):
        t = self.site
        return client.process_once(
            t.server, t.memory, self.adapter, t.owner["id"], t.policy
        )

    def submit(self, intents):
        self.sync()
        turn = mcp_stdio.next_wake(self.adapter.root)
        client.atomic_json(
            self.adapter.root / (turn["key"] + ".response.json"),
            {"text": "尚未核实的宣告", "continue": True, "intents": intents},
        )

    def test_specific_rejections_with_identical_statuses_and_no_side_effects(self):
        t = self.site
        attempts = [
            (
                "game.encounter_rule",
                dict(self.save, attribute="未知字段"),
                400,
                "save_attribute",
                "attribute",
            ),
            (
                "game.encounter_rule",
                dict(self.save, damage=10),
                400,
                "damage_conflict",
                "formula",
            ),
            (
                "game.encounter_rule",
                dict(self.save, request="another"),
                403,
                "not_in_batch",
                "rulingRequests",
            ),
            ("game.next", {}, 403, "rulings_pending", "active.pending"),
            (
                "game.change",
                dict(card=t.view()["game"]["cards"][1]["id"]),
                400,
                "card_change",
                "data.change",
            ),
            (
                "game.roll",
                dict(expression="xx", system="dnd"),
                400,
                "roll_expression",
                "expression",
            ),
            (
                "scene.move",
                dict(scene="missing", id="missing", to="C1"),
                400,
                "map_missing",
                "scene",
            ),
        ]
        rows = client.deliver_intents(
            t.server,
            self.job,
            t.memory,
            {},
            [dict(op=op, data=data) for op, data, *_ in attempts],
        )
        self.assertEqual(len(rows), len(attempts))
        for i, (_, _, status, code, hint) in enumerate(attempts):
            with self.subTest(code=code):
                self.assertFalse(rows[i]["ok"])
                self.assertEqual(rows[i]["httpStatus"], status)
                self.assertEqual(rows[i]["errorCode"], code)
                self.assertIn(hint, rows[i]["error"])
        self.assertFalse(t.view()["game"]["rolls"])
        self.assertEqual(len(t.active()["pending"]), 1)
        self.assertFalse(t.view()["game"]["ended"])

    def test_refusal_without_continuation_does_not_publish_success_or_private_details(
        self,
    ):
        self._reject_unconfirmed(
            dict(op="game.encounter_rule", data=dict(self.save, damage=99))
        )

    def test_local_refusal_does_not_publish_success_or_private_details(self):
        self._reject_unconfirmed(dict(op="game.combat.start", data={}))

    def _reject_unconfirmed(self, intent):
        self.sync()
        turn = mcp_stdio.next_wake(self.adapter.root)
        client.atomic_json(
            self.adapter.root / (turn["key"] + ".response.json"),
            {
                "text": SECRET,
                "intents": [intent],
            },
        )
        self.sync()
        messages = [
            e["text"]
            for e in self.site.view()["events"]
            if e.get("seat") == self.site.seat and e["channel"] == "ic"
        ]
        self.assertEqual(len(messages), 1)
        self.assertIn("未获确认", messages[0])
        for term in (SECRET, "HTTP", "damage", "formula"):
            self.assertNotIn(term, messages[0])
        self.assertEqual(len(self.site.active()["pending"]), 1)
        self.assertFalse(self.site.view()["game"]["rolls"])

    def test_mcp_and_private_model_can_correct_only_the_rejected_action(self):
        self.submit([dict(op="game.encounter_rule", data=dict(self.save, damage=10))])
        self.sync()
        self.sync()
        turn = mcp_stdio.next_wake(self.adapter.root)
        projected = mcp_stdio.tool(self.adapter.root, "next_turn", {})
        for view in (json.loads(wake._prompt(turn)), projected):
            (receipt,) = view["job"]["action_receipts"]
            self.assertEqual(receipt["errorCode"], "damage_conflict")
            self.assertIn("damage", receipt["error"])
            self.assertIn("receiptGuide", view["context"])
        self.assertFalse(self.site.view()["game"]["rolls"])
        client.atomic_json(
            self.adapter.root / (turn["key"] + ".response.json"),
            {
                "text": "核查",
                "continue": True,
                "intents": [dict(op="game.encounter_rule", data=self.save)],
            },
        )
        self.sync()
        self.sync()
        last = mcp_stdio.next_wake(self.adapter.root)
        (row,) = last["job"]["action_receipts"]
        self.assertTrue(row["ok"])
        self.assertFalse(self.site.active()["pending"])
        self.assertEqual(len(self.site.view()["game"]["rolls"]), 2)
        client.atomic_json(
            self.adapter.root / (last["key"] + ".response.json"), {"text": "处理完成。"}
        )
        self.sync()
        texts = [
            e["text"]
            for e in self.site.view()["events"]
            if e.get("seat") == self.site.seat and e["channel"] == "ic"
        ]
        self.assertEqual(texts, ["处理完成。"])

    def test_gateway_after_commit_reuses_exact_id_without_extra_roll_or_charge(self):
        self.submit([dict(op="game.encounter_rule", data=self.save)])
        with lose_first_reply("game.encounter_rule") as seen:
            with self.assertRaises(client.HTTPFailure) as raised:
                self.sync()
            self.assertIn("未确认", str(raised.exception))
            self.assertNotIn(SECRET, str(raised.exception))
            before = self.site.view()["game"]
            self.assertEqual(len(before["rolls"]), 2)
            self.assertEqual(before["cards"][0]["core"]["魔力"], 2)
            self.sync()
            self.sync()
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0], seen[1])
        follow = mcp_stdio.next_wake(self.adapter.root)
        for view in (
            json.loads(wake._prompt(follow)),
            turn_context.project(follow, {}),
        ):
            (row,) = view["job"]["action_receipts"]
            self.assertTrue(row["ok"])
            self.assertIn("502", row["deliveryNotice"])
            self.assertIn("勿重复", row["deliveryNotice"])
            self.assertNotIn(SECRET, str(view))
        after = self.site.view()["game"]
        self.assertEqual(after["rolls"], before["rolls"])
        self.assertEqual(after["cards"], before["cards"])
        self.assertFalse(after["ended"])

    def test_bad_gateway_before_commit_is_not_a_permanent_refusal(self):
        t = self.site
        action = t.server.action
        intents = [dict(op="game.encounter_rule", data=self.save)]
        result = dict(intents=intents)
        with patch.object(
            t.server, "action", side_effect=client.HTTPFailure(503, writing=True)
        ) as stub:
            with self.assertRaises(client.HTTPFailure):
                client.deliver_intents(t.server, self.job, t.memory, result, intents)
        cached = client._read_turn(t.memory, self.job)
        self.assertFalse(cached["_bridge_receipts"])
        self.assertFalse(t.view()["game"]["rolls"])
        with patch.object(t.server, "action", wraps=action) as resumed:
            (row,) = client.deliver_intents(
                t.server, self.job, t.memory, cached, intents
            )
        self.assertEqual(stub.call_args, resumed.call_args)
        self.assertIn("503", row["deliveryNotice"])
        self.assertTrue(row["ok"])
        self.assertEqual(len(t.view()["game"]["rolls"]), 2)


class OtherHTTP(unittest.TestCase):
    def test_chat_recovery_confirms_once_and_only_shares_private_status(self):
        t = live.LiveBridgeTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        job = dict(t.wake(), step=0)
        intents = [dict(op="chat.send", data=dict(channel="ooc", text="回环代发一次"))]
        with lose_first_reply("chat.send") as seen:
            with self.assertRaises(client.HTTPFailure):
                client.deliver_intents(
                    t.server, job, t.memory, dict(intents=intents), intents
                )
            restart = client._read_turn(t.memory, job)
            rows = client.deliver_intents(t.server, job, t.memory, restart, intents)
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0], seen[1])
        snapshot = t.server.state()["view"]
        self.assertEqual(
            sum(e["text"] == "回环代发一次" for e in snapshot["events"]), 1
        )
        turn = dict(
            job=dict(job, step=1, action_receipts=rows), context=dict(snapshot=snapshot)
        )
        for view in (json.loads(wake._prompt(turn)), turn_context.project(turn, {})):
            (row,) = view["job"]["action_receipts"]
            self.assertEqual(set(row), {"index", "op", "ok", "deliveryNotice"})
            self.assertTrue(row["ok"])
            self.assertIn("勿重复", row["deliveryNotice"])

    def test_missing_file_bad_offset_and_page_size_with_real_library(self):
        t = live.LiveBridgeTests()
        self.addCleanup(t.doCleanups)
        t.setUp()
        _, _, fid = t.library_fixture()
        job = t.wake()
        job["step"] = 0
        state = t.server.state()
        t.memory.sync(state["view"], state.get("cursor"))
        intents = [
            dict(op="library.query", data=d)
            for d in [
                dict(op="read", id="0" * 24),
                dict(op="read", id=fid, offset=999999),
                dict(op="read", id=fid, limit=0),
            ]
        ]
        rows = client.deliver_intents(t.server, job, t.memory, {}, intents)
        self.assertEqual([r["httpStatus"] for r in rows], [404, 400, 400])
        self.assertEqual(
            [r["errorCode"] for r in rows],
            ["library_file", "library_page", "library_page"],
        )
        turn = dict(
            job=dict(job, step=1, action_receipts=rows),
            context=dict(snapshot=state["view"]),
        )
        for view in (json.loads(wake._prompt(turn)), turn_context.project(turn, {})):
            projected = view["job"]["action_receipts"]
            self.assertEqual(projected, rows)
            self.assertNotIn(fid, str(projected))
        self.assertNotIn("library_file", str(wake._prompt(turn, public_only=True)))
