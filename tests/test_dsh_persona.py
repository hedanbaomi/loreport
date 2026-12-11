"""Offline DSH persona protocol and package-layout checks."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bridge import client, dsh


def options():
    value = json.dumps(["p", "model"])
    return {
        "sessionId": "s",
        "configOptions": [
            {
                "id": "model",
                "category": "model",
                "currentValue": value,
                "options": [{"value": value}],
            }
        ],
    }


def start(call_id="one", title="mcp__byoh__read_document", args=None):
    return {
        "sessionUpdate": "tool_call",
        "toolCallId": call_id,
        "title": title,
        "kind": "other",
        "status": "in_progress",
        "rawInput": {"path": "notes.md"} if args is None else args,
    }


def finish(call_id="one", text="private document"):
    return {
        "sessionUpdate": "tool_call_update",
        "toolCallId": call_id,
        "status": "completed",
        "content": [{"type": "content", "content": {"type": "text", "text": text}}],
    }


class Protocol(unittest.TestCase):
    def peer(self, enabled=True):
        peer = dsh.ACP({}, Path.cwd())
        peer.sid = "s"
        peer.document_tool = enabled
        peer.send = Mock()
        return peer

    def run_frames(self, peer, items):
        for item in items:
            peer.frames.put(
                json.dumps(
                    {
                        "method": "session/update",
                        "params": {"sessionId": "s", "update": item},
                    }
                )
            )
        peer.frames.put(
            json.dumps(
                {
                    "method": "session/update",
                    "params": {
                        "sessionId": "s",
                        "update": {
                            "sessionUpdate": "agent_message_chunk",
                            "content": {"type": "text", "text": '{"text":"ok"}'},
                        },
                    },
                }
            )
        )
        peer.frames.put(json.dumps({"id": 1, "result": {"stopReason": "end_turn"}}))
        return peer.prompt("check")

    def test_only_correlated_document_calls_accepted(self):
        peer = self.peer()
        self.assertEqual(self.run_frames(peer, [start(), finish()]), '{"text":"ok"}')
        self.assertEqual(peer.document_material, ["notes.md", "private document"])
        for items, enabled in [
            ([start()], False),
            ([start(title="bash")], True),
            ([start(args={"path": "x", "extra": 1})], True),
            ([finish()], True),
            ([start(), finish("other")], True),
            ([start(), start()], True),
            ([start()], True),
            ([start(), dict(finish(), title="bash")], True),
        ]:
            with (
                self.subTest(items=items, enabled=enabled),
                self.assertRaises(dsh.Error),
            ):
                self.run_frames(self.peer(enabled), items)

    def test_mount_on_new_and_resume_and_never_by_default(self):
        cfg = {"workspace": str(Path.cwd()), "model": None}
        server = {"name": "byoh", "command": "example", "args": [], "env": []}
        for sid in (None, "old"):
            peer = dsh.ACP(cfg, Path.cwd())
            peer.route, peer.effort = {}, None
            peer.call = Mock(return_value=options())
            peer.open(sid, document_server=server)
            self.assertEqual(peer.call.call_args_list[0].kwargs["mcpServers"], [server])
        peer = dsh.ACP(cfg, Path.cwd())
        peer.route, peer.effort = {}, None
        peer.call = Mock(return_value=options())
        peer.open("old")
        self.assertEqual(peer.call.call_args.kwargs["mcpServers"], [])

    def test_read_prevents_memory_and_copy(self):
        class Peer:
            document_reads = 0
            document_material = []

            def prompt(self, _):
                self.document_reads += 1
                self.document_material.append("private document")
                return json.dumps(
                    {
                        "text": "hello",
                        "memory": {"persona": [{"text": "x", "event": 1}]},
                    }
                )

        peer = Peer()
        material = json.dumps(
            {
                "job": {"channel": "ooc", "event": {}},
                "context": {
                    "snapshot": {},
                    "master_card": {"text": "private card", "documents": True},
                },
            }
        )
        self.assertNotIn("memory", dsh._answer(peer, material, peer.document_material))
        with (
            patch(
                "bridge.persona.check_reply", side_effect=client.BridgeError("private")
            ),
            self.assertRaises(dsh.Error),
        ):
            dsh._answer(peer, material, peer.document_material)

    def test_revision_changes_session_scope(self):
        cfg = {"workspace": str(Path.cwd()), "session": None}
        turn = {
            "target": {"room": "one", "seat": "s", "generation": 1},
            "job": {"channel": "ic", "event": {}},
            "context": {"snapshot": {"accessRevision": 1}, "_card_revision": "a"},
        }
        first = dsh.bind_session(
            cfg, Path.cwd(), turn, card={"text": "same", "documents": True}
        )[2]
        turn["context"]["_card_revision"] = "b"
        self.assertNotEqual(
            first,
            dsh.bind_session(
                cfg, Path.cwd(), turn, card={"text": "same", "documents": True}
            )[2],
        )


class Layout(unittest.TestCase):
    def test_supported_versions_and_layouts_fail_closed(self):
        for version in ("0.2.2-rc.1", "0.2.2-rc.5"):
            for nested in (False, True):
                with (
                    self.subTest(version=version, nested=nested),
                    tempfile.TemporaryDirectory() as tmp,
                ):
                    root = Path(tmp)
                    packages = root / "node_modules" / "@deepseek-ai"
                    acp = (
                        packages
                        / "dsh-acp-app"
                        / "node_modules"
                        / "@deepseek-ai"
                        / "dsh-acp"
                        if nested
                        else packages / "dsh-acp"
                    )
                    for package in (
                        packages / "dsh",
                        packages / "dsh-base",
                        packages / "dsh-acp-app",
                        acp,
                    ):
                        package.mkdir(parents=True, exist_ok=True)
                        (package / "package.json").write_text(
                            json.dumps({"version": version}), encoding="utf8"
                        )
                    entry = packages / "dsh" / "lib" / "bin.js"
                    entry.parent.mkdir()
                    entry.write_text("", encoding="utf8")
                    for name in ("dsh-base", "dsh-acp-app"):
                        (packages / name / "cordis.patch.yml").write_bytes(
                            name.encode()
                        )
                    hashes = {
                        name: hashlib.sha256(name.encode()).hexdigest()
                        for name in ("dsh-base", "dsh-acp-app")
                    }
                    cfg = dict(
                        agent="dsh",
                        node=str(root / "node"),
                        entry=str(entry),
                        home=tmp,
                        workspace=tmp,
                        profile="acp",
                        model=None,
                        session=None,
                    )
                    with patch.object(dsh, "BUNDLES", hashes):
                        overlay, _, _ = dsh.settings(cfg)
                        self.assertTrue(
                            {"agent-team", "tool-agent-team"}
                            <= {x["id"] for x in overlay if x.get("disabled")}
                        )
                        (acp / "package.json").write_text(
                            '{"version":"bad"}', encoding="utf8"
                        )
                        with self.assertRaises(dsh.Error):
                            dsh.settings(cfg)


if __name__ == "__main__":
    unittest.main()
