"""Actual zipapp document IPC and isolated local Codex/HTTP follow-up rounds."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bridge import agent_setup, client, persona, turn_context, wake_transports as wake
from integrations import mcp_stdio
from server import agent_download


class LocalPersonaTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1])
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name).resolve()
        self.home = self.root / "device"
        self.exchange = self.home / "exchange"
        self.exchange.mkdir(parents=True)
        self.folder = self.home / "Documents" / "traveler"
        self.folder.mkdir(parents=True)
        self.card = self.folder / "主卡.md"
        self.card.write_text(
            "说话很慢。详见 规则\\房规.md 和不存在的文件.txt。", encoding="utf-8"
        )
        self.relative = "规则\\房规.md"
        self.rule = self.folder / "规则" / "房规.md"
        self.rule.parent.mkdir()
        self.rule.write_text(
            "private document phrase\nsecond hidden line", encoding="utf-8"
        )
        self.bundle = self.root / "agent.pyz"
        self.bundle.write_bytes(agent_download()[0])
        env = patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.assertTrue(persona.configure(self.exchange, self.card)["documents"])
        self.job = {
            "id": "job",
            "seat": "s",
            "channel": "ic",
            "text": "what next?",
            "event": {"id": 5, "channel": "ic", "text": "what next?"},
        }
        self.context = {
            "snapshot": {
                "id": "room",
                "me": {"id": "s", "role": "pl"},
                "events": [self.job["event"]],
            }
        }
        self.turn = {
            "key": "a" * 64,
            "job": self.job,
            "context": persona.enrich(self.context, self.exchange),
        }

    def test_single_tool_real_stdio_source_and_zipapp_and_revocation(self):
        def message(i, method, **params):
            return (
                json.dumps(dict(jsonrpc="2.0", id=i, method=method, params=params))
                + "\n"
            )

        for packaged in (False, True):
            self.job["id"] = "packed" if packaged else "source"
            persona.configure(self.exchange, self.card)
            with patch.object(
                agent_setup,
                "bundle_path",
                return_value=str(self.bundle) if packaged else None,
            ):
                spec = persona.mcp_server(self.exchange, self.turn)
            self.assertNotIn(str(self.card), spec["args"])
            command = [spec["command"], *spec["args"]]
            messages = [
                message(1, "initialize", protocolVersion="2025-06-18"),
                message(2, "tools/list"),
                message(
                    3,
                    "tools/call",
                    name="read_document",
                    arguments={"path": self.relative},
                ),
                message(
                    4, "tools/call", name="other", arguments={"path": self.relative}
                ),
                message(
                    5,
                    "tools/call",
                    name="read_document",
                    arguments={"path": "../denied.md"},
                ),
                message(6, "resources/list"),
            ]
            run = subprocess.run(
                command,
                input="".join(messages),
                capture_output=True,
                cwd=self.root,
                encoding="utf-8",
                timeout=12,
                check=True,
            )
            frames = [json.loads(line) for line in run.stdout.splitlines()]
            tools = frames[1]["result"]["tools"]
            self.assertEqual([t["name"] for t in tools], ["read_document"])
            self.assertTrue(tools[0]["annotations"]["readOnlyHint"])
            self.assertEqual(
                frames[2]["result"]["content"][0]["text"],
                self.rule.read_bytes().decode("utf-8"),
            )
            self.assertTrue(all("error" in frame for frame in frames[3:]))
            self.assertEqual(run.stdout.count("private document phrase"), 1)
            self.assertEqual(run.stderr, "")
            # Reopening the MCP process cannot reset this job's read quota.
            again = subprocess.run(
                command,
                input=messages[2] * 3,
                capture_output=True,
                cwd=self.root,
                encoding="utf-8",
                timeout=12,
                check=True,
            )
            self.assertEqual(again.stdout.count("private document phrase"), 2)
            self.assertIn("error", json.loads(again.stdout.splitlines()[-1]))
            persona.configure(self.exchange, None)
            stale = subprocess.run(
                command,
                input=messages[2],
                capture_output=True,
                cwd=self.root,
                encoding="utf-8",
                timeout=12,
            )
            self.assertNotEqual(stale.returncode, 0)
            self.assertNotIn("private document phrase", stale.stdout + stale.stderr)

    def test_http_single_pass_or_two_followups_without_native_tools(self):
        adapter = client.HTTPAdapter("http://127.0.0.1:1/chat", "fixture")
        adapter.persona_exchange = self.exchange
        seen = []
        responses = iter(
            [
                {"text": "ordinary"},
                {"read_documents": [self.relative]},
                {"read_documents": ["second.txt"]},
                {
                    "text": "done",
                    "memory": {"campaign": [{"text": "copy", "event": 5}]},
                },
            ]
        )
        (self.folder / "second.txt").write_text(
            "extra document material", encoding="utf-8"
        )

        def model(url, body, **opts):
            self.assertEqual(set(body), {"messages", "model", "stream"})
            seen.append(json.loads(body["messages"][0]["content"]))
            return {"choices": [{"message": {"content": json.dumps(next(responses))}}]}

        with (
            patch.object(client, "request_json", side_effect=model),
            patch.object(
                persona.DocumentReader,
                "read",
                autospec=True,
                side_effect=persona.DocumentReader.read,
            ) as read,
        ):
            self.assertEqual(
                adapter.respond(self.job, self.context), {"text": "ordinary"}
            )
            read.assert_not_called()
            self.assertEqual(len(seen), 1)
            self.assertEqual(adapter.respond(self.job, self.context), {"text": "done"})
            self.assertEqual(read.call_count, 2)
        self.assertEqual(len(seen), 4)
        for body in seen[:2]:
            self.assertNotIn("local_documents", body)
            self.assertNotIn("private document phrase", json.dumps(body))
        self.assertEqual(
            seen[2]["local_documents"][0]["text"],
            self.rule.read_bytes().decode("utf-8"),
        )
        self.assertEqual(len(seen[3]["local_documents"]), 2)
        self.assertNotIn(str(self.home), json.dumps(seen, ensure_ascii=False))

    def test_codex_read_round_keeps_zero_native_tools_and_output_schema(self):
        calls = []

        def invoke(command, cwd, cancel, *, prompt, timeout):
            body = json.loads(prompt)
            calls.append(body)
            self.assertIn("mcp_servers={}", command)
            self.assertIn("--output-schema", command)
            for feature in ("code_mode_host", "shell_tool", "apply_patch_freeform"):
                self.assertEqual(command[command.index(feature) - 1], "--disable")
            self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
            self.assertEqual(list(Path(cwd).iterdir()), [])
            reply = (
                {"read_documents": [self.relative]}
                if len(calls) == 1
                else {
                    "text": "I continue.",
                    "memory": {"persona": [{"text": "copied", "event": 5}]},
                }
            )
            result = Path(command[command.index("--output-last-message") + 1])
            result.write_text(json.dumps({"text": json.dumps(reply)}), encoding="utf-8")
            return 0, b'{"type":"turn.completed"}\n', b""

        with (
            patch.object(wake, "_run_process", side_effect=invoke),
            patch.object(wake, "_find_codex", return_value="fake"),
        ):
            reply = wake.dispatch(
                {"agent": "codex", "_exchange": self.exchange}, self.turn
            )
        self.assertEqual(reply, {"text": "I continue."})
        self.assertEqual(len(calls), 2)
        self.assertNotIn("local_documents", calls[0])
        self.assertIn("private document phrase", calls[1]["local_documents"][0]["text"])
        self.assertNotIn("_card_revision", json.dumps(calls))

    def test_malformed_mixed_excess_or_unsafe_requests_never_become_speech(self):
        with self.assertRaises(client.BridgeError):
            persona.parse_request('prefix {"read_documents":["x"]}')
        for bad in (
            {"read_documents": [self.relative], "text": "send anyway"},
            {"read_documents": [self.relative] * 5},
            {"read_documents": []},
            {"read_documents": ["../other.txt"]},
        ):
            with self.assertRaises((client.BridgeError, persona.CardError)):
                persona.local_rounds(self.turn, self.exchange, lambda *_: bad)
        with self.assertRaisesRegex(client.BridgeError, "超过"):
            persona.local_rounds(
                self.turn, self.exchange, lambda *_: {"read_documents": [self.relative]}
            )
        with self.assertRaises(client.BridgeError):
            persona.check_reply(
                {"intents": [{"data": {"text": "private document phrase"}}]},
                [self.rule.read_bytes().decode("utf-8")],
            )

    def test_rebind_and_edit_invalidate_reader_but_not_published_view(self):
        before = self.turn["context"]["master_card"]["text"]
        self.card.write_text("later edited persona", encoding="utf-8")
        self.assertEqual(
            turn_context.project(self.turn, {})["context"]["master_card"]["text"],
            before,
        )
        with self.assertRaises(persona.CardError):
            persona.local_rounds(
                self.turn, self.exchange, lambda *_: {"read_documents": [self.relative]}
            )
        self.assertEqual(
            persona.enrich(self.context, self.exchange)["master_card"]["text"],
            "later edited persona",
        )
        self.card.unlink()
        self.assertFalse(persona.status(self.exchange)["loaded"])
        warning = persona.enrich(self.context, self.exchange)["master_card"]
        self.assertFalse(warning["documents"])
        self.assertNotIn("text", warning)
        self.assertIn("warning", warning)

    def test_continuations_share_physical_byte_budget_including_bom(self):
        (self.folder / "large.txt").write_bytes(
            b"\xef\xbb\xbf" + b"x" * (16 * 1024 - 3)
        )
        (self.folder / "small.txt").write_bytes(b"small")
        revision = self.turn["context"]["_card_revision"]
        for step in range(3):
            self.job["step"] = step
            reader = persona._TurnReader(
                self.exchange, revision, persona._job_id(self.turn)
            )
            self.assertEqual(len(reader.read("large.txt")), 16 * 1024 - 3)
        reader = persona._TurnReader(
            self.exchange, revision, persona._job_id(self.turn)
        )
        with self.assertRaises(persona.CardError):
            reader.read("small.txt")

    def test_binding_follows_identity_but_not_device_or_another_agent(self):
        server = client.Server("https://example.org")
        self.addCleanup(server.close)
        identity = {"owner": "a", "persona": "p"}
        other = self.home / "second"
        other.mkdir()
        persona.register(self.exchange, server, identity)
        persona.register(other, server, identity)
        self.assertTrue(persona.status(other)["loaded"])
        third = self.home / "third"
        third.mkdir()
        persona.register(third, server, dict(identity, persona="q"))
        self.assertFalse(persona.status(third)["bound"])
        with patch.object(Path, "home", return_value=self.root / "another-device"):
            self.assertFalse(persona.status(other)["bound"])
        self.assertFalse(persona.configure(other, None)["bound"])
        self.assertFalse(persona.status(self.exchange)["bound"])

    def test_master_never_read_as_instruction_or_shared_verbatim(self):
        with patch.object(
            persona.DocumentReader, "read", side_effect=AssertionError("eager read")
        ):
            adapter = client.FileAdapter(self.exchange)
            adapter.sync_active([self.job])
            adapter.respond(self.job, self.context)
            turn = mcp_stdio.tool(self.exchange, "next_turn", {})
        self.assertNotIn("private document phrase", json.dumps(turn))
        self.assertNotIn("_card_revision", json.dumps(turn))
        with self.assertRaises(ValueError):
            mcp_stdio.tool(
                self.exchange,
                "reply",
                {"key": turn["key"], "text": self.card.read_text(encoding="utf-8")},
            )
        self.assertEqual(
            mcp_stdio.tool(self.exchange, "next_turn", {})["key"], turn["key"]
        )
        response = self.exchange / (turn["key"] + ".response.json")
        client.atomic_json(response, {"text": self.card.read_text(encoding="utf-8")})
        with self.assertRaises(client.BridgeError):
            adapter.respond(self.job, self.context)

    def test_invalidated_public_source_cannot_return_in_another_room(self):
        shared = client.SharedPersona(self.home / "identity", "fixture")
        shared.initialize()
        memory = client.Memory(self.home / "seat")
        memory.root.mkdir()
        memory.initialize({"room": "first", "seat": "s", "owner": "a", "persona": "p"})
        memory.shared = shared

        def sync(events, full):
            memory.sync({"id": "first", "eventsComplete": full, "events": events}, 1)

        events = [{"id": i, "channel": "ic", "text": f"old clue {i}"} for i in range(4)]
        sync(events, True)
        client.append_model_memory(
            memory,
            {"id": "j", "channel": "ic"},
            {
                "memory": {
                    "persona": [{"event": i, "text": "model note"} for i in range(4)]
                }
            },
        )
        self.assertEqual(len(memory.context()["shared_persona"]["public_memories"]), 4)
        sync(
            [
                dict(events[0], hidden=True),
                dict(events[1], text="changed"),
                dict(events[2], knowers=["x"]),
            ],
            False,
        )
        other = client.Memory(self.home / "another")
        other.root.mkdir()
        other.initialize({"room": "other", "seat": "s2", "owner": "a", "persona": "p"})
        other.shared = shared
        other.sync({"id": "other", "eventsComplete": True, "events": []}, 1)
        carried = turn_context.project(
            {"job": self.job, "context": other.context()}, {}
        )
        self.assertEqual(
            [
                m["text"]
                for m in carried["context"]["shared_persona"]["public_memories"]
            ],
            ["old clue 3"],
        )
        sync([], True)
        self.assertEqual(other.context()["shared_persona"]["public_memories"], [])
