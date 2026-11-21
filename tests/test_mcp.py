import io
import json
import tempfile
import time
import unittest
from pathlib import Path

from integrations.mcp_stdio import serve, tool


class SeatMCPTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.key = "a" * 64
        self.request = self.root / (self.key + ".request.json")
        self.request.write_text(
            '{"job":{"id":"test","text":"检定"},"context":{}}', encoding="utf-8"
        )

    def manifest(self, **fields):
        content = {"active": [self.key], **fields}
        (self.root / "active.json").write_text(json.dumps(content), encoding="utf-8")

    def test_packaged_agent_distinguishes_offline_from_idle(self):
        def read():
            return tool(self.root, "next_turn", {}, require_live=True)

        with self.assertRaisesRegex(ValueError, "offline"):
            read()
        self.manifest(active=[], expires=time.time() + 60)
        self.assertEqual(read(), {"waiting": True})
        self.manifest(active=[], expires=0)
        with self.assertRaisesRegex(ValueError, "offline"):
            read()

    def test_legacy_and_expired_active_manifests(self):
        self.manifest()
        self.assertEqual(tool(self.root, "next_turn", {})["job"]["text"], "检定")
        for expires in (time.time() - 1, None, "bad", float("nan")):
            with self.subTest(expires=expires):
                self.manifest(expires=expires)
                self.assertEqual(tool(self.root, "next_turn", {}), {"waiting": True})
                with self.assertRaisesRegex(ValueError, "turn not active"):
                    tool(self.root, "reply", {"key": self.key, "text": "回应"})

    def test_memory_payload_and_repeat_submission(self):
        self.manifest(expires=time.time() + 60)
        memory = {"campaign": [{"text": "记录线索", "event": 10}]}
        result = {"key": self.key, "text": "回应", "memory": memory, "continue": True}
        with self.assertRaisesRegex(ValueError, "continue must be a boolean"):
            tool(self.root, "reply", dict(result, **{"continue": 1}))
        self.assertEqual(tool(self.root, "reply", result), {"queued": True})
        self.assertEqual(tool(self.root, "reply", result), {"queued": True})
        self.assertEqual(tool(self.root, "next_turn", {}), {"waiting": True})
        written = json.loads(
            (self.root / (self.key + ".response.json")).read_text(encoding="utf-8")
        )
        self.assertEqual(
            written, {"text": "回应", "intents": [], "memory": memory, "continue": True}
        )
        with self.assertRaisesRegex(ValueError, "turn already answered"):
            tool(self.root, "reply", dict(result, text="不同回应"))

    def test_malformed_params_do_not_kill_stdio_session(self):
        source = io.StringIO(
            "\n".join(
                json.dumps(dict(message, jsonrpc="2.0"))
                for message in (
                    {"id": 1, "method": "initialize", "params": []},
                    {
                        "id": 2,
                        "method": "initialize",
                        "params": {"protocolVersion": "2025-11-25"},
                    },
                    {"method": "notifications/initialized"},
                    {
                        "id": 3,
                        "method": "tools/call",
                        "params": {"name": "next_turn", "arguments": []},
                    },
                    {"id": 4, "method": "tools/list"},
                )
            )
        )
        sink = io.StringIO()
        serve(self.root, source, sink)
        results = [json.loads(line) for line in sink.getvalue().splitlines()]
        self.assertEqual([r["id"] for r in results], [1, 2, 3, 4])
        self.assertEqual(results[0]["error"]["code"], -32600)
        self.assertEqual(results[1]["result"]["protocolVersion"], "2025-11-25")
        self.assertTrue(results[2]["result"]["isError"])
        self.assertEqual(
            {t["name"] for t in results[3]["result"]["tools"]}, {"next_turn", "reply"}
        )
