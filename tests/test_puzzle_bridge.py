"""Exercise structured puzzle delivery without a live model or account."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bridge import client, deepseek_qq, dsh, turn_context, wake_transports as wake
from integrations import mcp_stdio


class PuzzleBridge(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.view = dict(id="room", kind="campaign", accessRevision=1, events=[],
                         me=dict(id="gm", role="kp", kind="ai"), game=dict(mode="free"))
        self.job = dict(id="job", channel="ic", seat="gm", text="开门", puzzleVersion=1,
                        event=dict(id=1, channel="ic", seat="human"))
        self.turn = dict(job=self.job, context=dict(snapshot=self.view))
        self.reply = dict(text="请看石门。", puzzle=dict(
            kind="riddle", title="石门", prompt="谁在那里？", answer=["SecretSentry"]))

    def test_exchange_recovery(self):
        memory = client.Memory(self.root / "memory")
        memory.root.mkdir()
        memory.initialize(dict(room="room", seat="gm", persona="p", owner="u"))
        adapter = client.FileAdapter(self.root / "exchange", strict_access=True)
        server = Mock(spec=["state", "action"])
        state = dict(cursor=1, view=self.view, jobs=[self.job], control=[])
        server.state.return_value = state
        server.action.side_effect = [client.TransportError("lost"), client.TransportError("lost"), {}]

        def step():
            client.process_once(server, memory, adapter, "admin", client.HostPolicy({}))

        step()
        request = mcp_stdio.tool(adapter.root, "next_turn", {})
        self.assertIn("puzzleGuide", request["context"])
        args = dict(self.reply, key=request["key"])
        self.assertEqual(mcp_stdio.tool(adapter.root, "reply", args), {"queued": True})
        with self.assertRaises(client.TransportError):
            step()
        state["jobs"] = []
        step()
        self.assertEqual(server.action.call_count, 3)
        for call in server.action.call_args_list:
            self.assertEqual(call.args, ("bridge.reply", dict(self.reply, job="job", channel="ic"), "job:job"))
        self.assertNotIn("SecretSentry", str(adapter.receipts))
        self.assertNotIn("SecretSentry", str(memory._load_snapshot()))

    def test_closing_scene_keeps_narration_but_drops_optional_card(self):
        from tests.puzzle_demo import local_table

        for op, data in (("room.archive", {"archived": True}), ("game.mode", {"mode": "combat"})):
            with self.subTest(op=op), local_table() as (table, _):
                table.publish(dict(self.reply, intents=[{"op": op, "data": data}]))
                view = table.view()
                narration = [e for e in view["events"] if e.get("seat") == table.sid and e["channel"] == "ic"]
                self.assertEqual([e["text"] for e in narration], [self.reply["text"]])
                self.assertNotIn("puzzle", narration[0])
                self.assertNotIn("SecretSentry", json.dumps(view))
                if op == "room.archive":
                    self.assertTrue(view["archived"])
                else:
                    self.assertEqual(view["game"]["mode"], "combat")

    def test_lost_archive_receipt_preserves_pending_narration(self):
        from tests.puzzle_demo import local_table

        with local_table() as (table, _):
            action = table.bridge.action
            attempts = []

            def lose_first_receipt(op, data, identifier, **kwargs):
                result = action(op, data, identifier, **kwargs)
                if op == "room.archive":
                    attempts.append((identifier, data))
                    if len(attempts) == 1:
                        raise client.TransportError("lost archive receipt")
                return result

            with patch.object(table.bridge, "action", side_effect=lose_first_receipt):
                intent = {"op": "room.archive", "data": {"archived": True}}
                with self.assertRaises(client.TransportError):
                    table.publish(dict(self.reply, intents=[intent]))
                job, = table.bridge.state()["jobs"]
                self.assertNotIn("puzzleVersion", job)
                table.step()
            self.assertEqual(attempts, [attempts[0]] * 2)
            view = table.view()
            self.assertTrue(view["archived"])
            message, = [e for e in view["events"] if e.get("seat") == table.sid and e["channel"] == "ic"]
            self.assertEqual(message["text"], self.reply["text"])
            self.assertNotIn("puzzle", message)

    def test_card_capacity_change_before_send_keeps_text(self):
        import puzzles
        from tests.puzzle_demo import local_table

        with local_table() as (table, _):
            table.act("ai.wake", seat=table.sid, channel="ic")
            table.step()
            turn = mcp_stdio.tool(table.adapter.root, "next_turn", {})
            mcp_stdio.tool(table.adapter.root, "reply", dict(self.reply, key=turn["key"]))
            state = table.bridge.state()
            self.assertEqual(state["jobs"][0]["puzzleVersion"], 1)
            # Capacity changes between generation and the final server refresh.
            with patch.object(puzzles, "MAX_OPEN", 0):
                client.process_once(table.bridge, table.memory, table.adapter, table.admin, table.policy, state=state)
            message, = [e for e in table.view()["events"] if e.get("seat") == table.sid and e["channel"] == "ic"]
            self.assertEqual(message["text"], self.reply["text"])
            self.assertNotIn("puzzle", message)

    def test_model_transports(self):
        material = wake._prompt(self.turn)
        prompt = json.loads(material)
        self.assertIn("puzzleGuide", prompt["context"])
        self.assertIn("puzzleGuide", wake._codex_instructions(prompt))
        self.assertIn("puzzle inside the JSON string", wake._codex_instructions(prompt))
        raw = json.dumps(self.reply)
        result = self.root / "result.json"
        client.atomic_json(result, dict(text=raw))
        parsed = wake._read_reply('{"type":"turn.completed"}', result)
        self.assertEqual(wake._scope_reply(parsed, prompt), self.reply)
        peer = Mock()
        peer.prompt.return_value = raw
        self.assertEqual(dsh._answer(peer, material), self.reply)
        self.assertIn("puzzle alongside text", peer.prompt.call_args.args[0])
        adapter = client.HTTPAdapter("http://127.0.0.1:9999", "fake")
        with patch.object(client, "request_json", return_value={
            "choices": [{"message": {"content": "正文\n```json\n" + raw + "\n```"}}]
        }) as http:
            self.assertEqual(adapter.respond(**self.turn), self.reply)
            sent = json.loads(http.call_args.args[1]["messages"][0]["content"])
            self.assertIn("puzzleGuide", sent["context"])
            self.assertIn("puzzle alongside text", sent["instruction"])

    def test_capability_and_visibility(self):
        public = json.loads(wake._prompt(self.turn, public_only=True))
        self.assertNotIn("puzzleGuide", public["context"])
        self.assertNotIn("puzzleVersion", public["job"])
        self.assertNotIn("puzzle", deepseek_qq.table_reply(self.reply))
        for changes in (dict(puzzleVersion=None), dict(puzzleVersion=True), dict(puzzleVersion=2),
                        dict(seat="other"), dict(approval={"id": "a"}), dict(encounterRequest="r"),
                        dict(channel="dm/private"), dict(channel="terminal/gm"), dict(decision="combat")):
            response = dict(self.reply)
            client.scope_puzzle(response, dict(self.job, **changes), self.view)
            self.assertEqual(response, {"text": self.reply["text"]})
        for extras in ({"continue": True}, {"intents": [{"op": "library.query", "data": {}}]}):
            response = dict(self.reply, **extras)
            client.scope_puzzle(response, self.job, self.view)
            self.assertEqual(response, dict(text=self.reply["text"], **extras))
        for changes in (dict(game=dict(mode="combat")), dict(archived=True),
                        dict(me=dict(id="gm", role="pl", kind="ai"))):
            self.assertFalse(client.puzzle_enabled(self.job, dict(self.view, **changes)))
        self.job.pop("puzzleVersion")
        for view in (turn_context.project(self.turn, {}), json.loads(wake._prompt(self.turn))):
            self.assertNotIn("puzzleGuide", view["context"])
            self.assertNotIn("puzzle", wake._scope_reply(dict(self.reply), view))

    def test_malformed_envelope_never_falls_back_to_public_text(self):
        raw = json.dumps(self.reply)[:-1]
        result = self.root / "result.json"
        client.atomic_json(result, dict(text=raw))
        with self.assertRaisesRegex(wake.WakeTransportError, "^invalid puzzle response$"):
            wake._read_reply('{"type":"turn.completed"}', result)
        js_like = '{text: "请解谜", puzzle: {kind: "riddle", answer: ["SecretSentry"]}}'
        for value in (raw, json.dumps(raw), json.dumps(self.reply["puzzle"]), js_like):
            with self.assertRaisesRegex(client.BridgeError, "^invalid puzzle response$"):
                client.parse_model_response(value)
        result.write_text(json.dumps({"text": js_like}), encoding="utf-8")
        with self.assertRaisesRegex(wake.WakeTransportError, "^invalid puzzle response$"):
            wake._read_reply('{"type":"turn.completed"}', result)
        with self.assertRaises(client.BridgeError):
            client.scope_puzzle({"text": raw}, self.job, self.view)
        for prose in ('He wrote "answer": the last word.', '他展示了 {"answer":"是"} 这个例子。',
                      'Puzzle: what grows wetter while it dries?'):
            response = client.parse_model_response(prose)
            client.scope_puzzle(response, {"channel": "ooc"}, self.view)
            self.assertEqual(response["text"], prose)

    def test_packaged_exchange(self):
        import server

        bundle = self.root / "agent.pyz"
        bundle.write_bytes(server.agent_download()[0])
        script = """
import sys, unittest
sys.path[:0] = sys.argv[1:]
from test_puzzle_bridge import PuzzleBridge
from bridge import client
assert client.__file__.startswith(sys.argv[1])
unittest.main(argv=['check', 'PuzzleBridge.test_exchange_recovery', 'PuzzleBridge.test_model_transports'])
"""
        subprocess.run([sys.executable, "-IB", "-c", script, str(bundle), str(Path(__file__).resolve().parent)],
                       check=True, cwd=self.root, timeout=30)
