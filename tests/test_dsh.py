"""Offline ACP protocol and disposable-site integration checks. No user account."""

import json
import secrets
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bridge import client, dsh, wake
from storage import uid
from test_bridge import FakeServer


def options(model, *others):
    return {
        "configOptions": [
            {
                "id": "model",
                "category": "model",
                "currentValue": json.dumps(["p", model]),
                "options": [
                    {
                        "options": [
                            {"value": json.dumps(["p", name])}
                            for name in (model, *others)
                        ]
                    }
                ],
            }
        ]
    }


class NativeProtocolTests(unittest.TestCase):
    def test_existing_model_preserved_and_explicit_switch_verified(self):
        cfg = {"workspace": str(Path.cwd()), "model": None}
        peer = dsh.ACP(cfg, Path.cwd())
        peer.call = Mock(return_value=options("current", "alternate"))
        self.assertEqual(peer.open("existing")[0], "p/current")
        peer.call.assert_called_once_with(
            "session/resume", sessionId="existing", cwd=cfg["workspace"], mcpServers=[]
        )
        cfg["model"] = "p/alternate"
        peer.call.side_effect = [options("current", "alternate"), options("alternate")]
        self.assertEqual(peer.open("existing")[0], "p/alternate")
        self.assertEqual(peer.call.call_args.args, ("session/set_config_option",))
        for results in (
            [options("current")],
            [options("current", "alternate"), options("current")],
        ):
            peer.call.side_effect = results
            with self.assertRaises(dsh.Error):
                peer.open("existing")

    def test_end_turn_without_answer_foreign_frames_and_tool_requests_rejected(self):
        for update in (
            None,
            "agent_thought_chunk",
            "tool_call",
            "foreign",
            "permission",
        ):
            peer = dsh.ACP({}, Path.cwd())
            peer.sid = "target"
            peer.send = Mock()
            if update == "permission":
                frame = {"id": 7, "method": "session/request_permission"}
            else:
                frame = {
                    "method": "session/update",
                    "params": {
                        "sessionId": "other" if update == "foreign" else "target",
                        "update": {
                            "sessionUpdate": update,
                            "content": {"type": "text", "text": "secret"},
                        },
                    },
                }
            if update:
                peer.frames.put(json.dumps(frame))
            peer.frames.put(json.dumps({"id": 1, "result": {"stopReason": "end_turn"}}))
            with self.assertRaises(dsh.Error) as error:
                peer.prompt("check")
            self.assertNotIn("secret", str(error.exception))
            if update == "permission":
                self.assertEqual(
                    peer.send.call_args.args[0]["result"]["outcome"]["outcome"],
                    "cancelled",
                )

    def test_preflight_fails_closed_on_invalid_auth_or_different_resumed_model(self):
        with patch.object(dsh, "ACP") as cls:
            peer = cls.return_value.__enter__.return_value
            peer.open.return_value = ("p/one", ["p/one"])
            peer.prompt.return_value = "not authenticated"
            with self.assertRaises(dsh.Error):
                dsh.preflight({"session": None})
            peer.prompt.side_effect = lambda text: text.split()[-1]
            peer.open.side_effect = [("p/one", []), ("p/two", [])]
            with self.assertRaises(dsh.Error):
                dsh.preflight({"session": None})

    def test_scope_isolates_dms_and_generation_even_at_same_workspace(self):
        turn = {
            "target": {"room": "one", "seat": "agent", "generation": 1},
            "context": {"snapshot": {"accessRevision": 2}},
            "job": {"channel": "ic", "event": {"knowers": ["one", "two"]}},
        }
        cfg = {"workspace": str(Path.cwd()), "session": None}

        def scope():
            return dsh.bind_session(cfg, Path.cwd(), turn)[2]

        values = {scope()}
        turn["job"]["channel"] = "dm/one"
        values.add(scope())
        turn["job"]["event"]["knowers"].append("third")
        values.add(scope())
        turn["context"]["snapshot"]["accessRevision"] += 1
        values.add(scope())
        turn["target"]["generation"] += 1
        values.add(scope())
        self.assertEqual(len(values), 5)

    def test_disabled_tools_and_no_embedded_transport_credentials(self):
        self.assertEqual(len(dsh.DISABLED), len(set(dsh.DISABLED)))
        self.assertTrue(
            {
                "tool-pwsh",
                "tool-bash",
                "tool-fs",
                "tool-plugin-manager",
                "tool-jobs",
                "tool-web",
                "tool-subagent",
                "tool-workflow",
                "tool-skill",
                "mcp-resources",
            }
            <= set(dsh.DISABLED)
        )
        with patch.dict(
            "os.environ",
            {
                "NODE_OPTIONS": "unsafe",
                "DEEPSEEK_API_KEY": "secret",
                "BYOH_TOKEN": "private",
            },
        ):
            self.assertTrue(
                set(dsh.environment()).isdisjoint(
                    {"NODE_OPTIONS", "DEEPSEEK_API_KEY", "BYOH_TOKEN"}
                )
            )

    def test_unbound_or_private_session_is_never_adopted(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(dsh, "ACP") as cls:
            root = Path(tmp)
            cfg = {"session": "unrelated", "model": "p/alternate"}
            for directory in (None, root):
                with self.assertRaises(dsh.Error):
                    dsh.preflight(cfg, directory)
            client.atomic_json(
                root / "dsh" / "scope" / "session.json",
                {"id": "unrelated", "public": False},
            )
            with self.assertRaises(dsh.Error):
                dsh.preflight(cfg, root)
            cls.assert_not_called()

    def test_lost_commit_reconciles_same_identity_and_never_guesses_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            adapter = client.FileAdapter(Path(tmp), strict_access=True)
            job = {"id": "example", "step": 1}
            data = {"job": job["id"], "text": "answer", "channel": "ic"}
            key = adapter.exchange_key(job)
            adapter.pending_replies[key] = (job, data)
            server = Mock()
            server.action.side_effect = [client.TransportError("lost"), {"eventId": 4}]
            with self.assertRaises(client.TransportError):
                adapter.reconcile(server, [])
            self.assertNotIn(key, adapter.receipts)
            adapter.reconcile(server, [])
            self.assertEqual(
                adapter.receipts[key], {"result": "published", "eventId": 4}
            )
            self.assertFalse(adapter.pending_replies)
            self.assertEqual(*server.action.call_args_list)
            server.action.assert_called_with("bridge.reply", data, "job:example")

    def test_missing_followup_or_unconfirmed_publication_only_aborts(self):
        import time

        turn = {
            "key": "a" * 64,
            "target": {"room": "one", "seat": "s", "generation": 1},
            "job": {
                "seat": "s",
                "channel": "ic",
                "id": "id",
                "expires": time.time() + 60,
                "event": {"channel": "ic", "knowers": "public"},
            },
            "context": {"snapshot": {"id": "one", "accessRevision": 2}},
        }
        for receipt in (
            {"result": "continued"},
            {"result": "published", "eventId": 0},
            {"result": "unknown"},
        ):
            with (
                self.subTest(receipt=receipt),
                tempfile.TemporaryDirectory() as tmp,
                patch.object(dsh, "ACP") as cls,
            ):
                listener = Mock()
                listener.stopped.return_value = False
                listener.config = {"workspace": tmp, "session": None}
                listener.directory = Path(tmp)
                listener.exchange.poll.side_effect = [turn, turn, None]
                listener.exchange.receipt.return_value = receipt
                peer = cls.return_value.__enter__.return_value
                peer.sid = "temporary"
                peer.prompt.return_value = '{"text":"one"}'
                if receipt["result"] == "continued":
                    listener.exchange.poll.side_effect = [
                        turn,
                        turn,
                        wake.BridgeStopped("offline"),
                    ]
                    with self.assertRaises(wake.BridgeStopped):
                        dsh.play(listener, turn)
                else:
                    self.assertEqual(dsh.play(listener, turn), "unknown")
                self.assertIs(peer.awaiting_receipt, True)
                self.assertEqual(listener.exchange.reply.call_count, 1)

    def test_unknown_bundle_fails_before_boot(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg = dict(
                agent="dsh",
                node=str(root / "node"),
                entry=str(root / "dsh/lib/bin.js"),
                home=tmp,
                workspace=tmp,
                profile="acp",
                model=None,
                session=None,
            )
            with patch("subprocess.Popen") as spawn, self.assertRaises(dsh.Error):
                with dsh.ACP(cfg, root):
                    self.fail()
            spawn.assert_not_called()

    def test_receipts_and_response_loss_do_not_repeat_inference(self):
        for raw, kind in (
            ({"eventId": 41}, "published"),
            ({"draftPending": True}, "draft_pending"),
            ({"discarded": True}, "discarded"),
            ({}, "unknown"),
            ({"eventId": True}, "unknown"),
        ):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as tmp:
                memory = client.Memory(Path(tmp) / "memory")
                memory.root.mkdir()
                memory.initialize(
                    {"room": "r", "owner": "o", "persona": "p", "seat": "s"}
                )
                adapter = client.FileAdapter(Path(tmp) / "exchange")
                server = FakeServer()
                server.action = Mock(side_effect=[client.TransportError("lost"), raw])
                adapter.respond = Mock(return_value={"text": "one"})
                job = server.state()["jobs"][0]
                for _ in range(2):
                    client.process_once(
                        server, memory, adapter, "admin", client.HostPolicy({})
                    )
                adapter.respond.assert_called_once()
                self.assertEqual(server.action.call_count, 2)
                self.assertEqual(*server.action.call_args_list)
                self.assertEqual(
                    adapter.receipts[adapter.exchange_key(job)]["result"], kind
                )

    def test_answer_strips_think_and_fences_sanitizes_nulls_and_rejects_plain_errors(
        self,
    ):
        material = json.dumps(
            {
                "job": {"channel": "ic", "event": {"id": 7}},
                "context": {"snapshot": {"events": [{"id": 7, "channel": "ic"}]}},
            }
        ).encode("utf-8")
        peer = Mock()
        peer.prompt.return_value = (
            "<think>check door</think>\n"
            "```json\n"
            '{"text": "我推开木门。", "aside": null, "intents": null, "memory": null}\n'
            "```"
        )
        self.assertEqual(dsh._answer(peer, material), {"text": "我推开木门。"})

        peer.prompt.return_value = (
            "~~~\n"
            '{"text": "先听动静。", "aside": "小心陷阱", "intents": "bad"}\n'
            "~~~"
        )
        self.assertEqual(dsh._answer(peer, material), {"text": "先听动静。"})

        peer.prompt.return_value = "Error: 401 unauthorized"
        with self.assertRaises(dsh.Error):
            dsh._answer(peer, material)

    def test_listen_retries_precommit_failures_and_never_retries_unknown(self):
        import time

        turn = {
            "key": "b" * 64,
            "target": {"room": "one", "seat": "s", "generation": 1},
            "job": {
                "seat": "s",
                "channel": "ic",
                "id": "job-retry",
                "step": 0,
                "expires": time.time() + 60,
                "event": {"channel": "ic", "knowers": "public"},
            },
            "context": {"snapshot": {"id": "one", "accessRevision": 2}},
        }
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            cfg = {"agent": "dsh", "workspace": tmp, "session": None}
            ex = Mock()
            polls = []

            def poll(*, skip=(), require_verified=False):
                polls.append(list(skip))
                if turn["key"] in skip:
                    raise wake.BridgeStopped("done")
                return turn

            ex.poll.side_effect = poll
            listener = wake.Listener(ex, cfg, directory)
            # First run fails pre-commit -> marked retrying (not permanently skipped).
            with (
                patch.object(dsh, "play", side_effect=dsh.Error("transient")),
                patch.object(wake, "POLL_INTERVAL", 0),
            ):
                dsh.listen(listener)
            rec = listener.records[turn["key"]]
            self.assertEqual(rec["status"], "retrying")
            self.assertEqual(rec["attempts"], 1)
            self.assertEqual(listener.last_reply["result"], "retrying")

            # Simulate restart after terminal failure -> retry_previous_failures works without self-cancel.
            listener.mark(turn, "failed", 3)
            restarted = wake.Listener(ex, cfg, directory)
            restarted.retry_previous_failures()
            with (
                patch.object(dsh, "play", return_value="published") as play_mock,
                patch.object(wake, "POLL_INTERVAL", 0),
            ):
                dsh.listen(restarted)
            play_mock.assert_called_once()
            self.assertEqual(restarted.records[turn["key"]]["status"], "published")
            self.assertEqual(restarted.last_reply["result"], "published")

            # Post-commit error (committed=True) must become unknown and never retry.
            ex2 = Mock()
            ex2.poll.side_effect = poll
            listener2 = wake.Listener(ex2, cfg, Path(tmp) / "u")
            listener2.directory.mkdir()

            def post_commit_fail(_listener, _turn, *, attempts=1, state=None):
                if state is not None:
                    state["committed"] = True
                raise dsh.Error("late error")

            with (
                patch.object(dsh, "play", side_effect=post_commit_fail),
                patch.object(wake, "POLL_INTERVAL", 0),
            ):
                dsh.listen(listener2)
            self.assertEqual(listener2.records[turn["key"]]["status"], "unknown")
            # Restarting must still skip unknown.
            restarted2 = wake.Listener(ex2, cfg, listener2.directory)
            restarted2.retry_previous_failures()
            self.assertEqual(restarted2.records[turn["key"]]["status"], "unknown")


class DSHBridgeTests(unittest.TestCase):
    def setUp(self):
        from test_portable_bridge import PortableBridgeTests

        self.site = site = PortableBridgeTests()
        self.addCleanup(site.doCleanups)
        site.setUp()
        self.agent = site.owner.api(
            "/api/agents", {"name": "Azure", "requestId": uid()}
        )
        self.path = "/api/agents/" + self.agent["id"]

    def test_no_surviving_doctor_leaves_code_usable(self):
        site = self.site
        code = site.owner.api(self.path + "/pair", {"requestId": uid()})["code"]
        entry = site.root / "bin.js"
        entry.touch()
        result = subprocess.run(
            [
                *site.command,
                "--server",
                site.origin,
                "--wake-agent",
                "dsh",
                "--dsh-bin",
                str(entry),
                "--dsh-home",
                str(site.home),
                "--workspace",
                str(site.root),
            ],
            input=code + "\n",
            text=True,
            capture_output=True,
            env=site.env,
            cwd=site.root,
            timeout=15,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn(code, result.stdout + result.stderr)
        self.assertEqual(
            site.owner.api("/api/bridge/agent-pair-info", {"code": code})["agentId"],
            self.agent["id"],
        )

    def launch(self, private=False, draft=False):
        site = self.site
        site.start(self.agent)
        self.seat = site.move(site.a)
        if draft:
            site.owner.action(site.a, "seat.update", {"seat": self.seat, "draft": True})
        site.ready(site.a)
        channel = "ic"
        if private:
            channel = (
                "dm/"
                + site.owner.action(site.a, "thread.create", {"members": [self.seat]})[
                    "id"
                ]
            )
        site.owner.action(
            site.a,
            "chat.send",
            {"channel": channel, "text": "@Azure probe " + secrets.token_hex(6)},
        )
        ex = wake.Exchange(site.exchange)
        value = site.eventually(lambda: ex.poll())
        directory = site.root / "wake"
        directory.mkdir()
        cfg = dict(agent="dsh", workspace=str(site.root), session=None)
        listener = wake.Listener(ex, cfg, directory)
        return listener, value

    def test_multistep_one_session_receipt_before_close_duplicate_suppressed(self):
        listener, turn = self.launch()
        order = []
        original = listener.exchange.receipt

        def receipt(t):
            result = original(t)
            order.append(result["result"])
            return result

        listener.exchange.receipt = receipt
        with patch.object(dsh, "ACP") as cls:
            peer = cls.return_value.__enter__.return_value
            peer.sid = "temporary-session"
            peer.prompt.side_effect = [
                json.dumps(
                    {
                        "text": "checking",
                        "intents": [{"op": "game.roll", "data": {"expression": "1d6"}}],
                        "continue": True,
                    }
                ),
                '{"text":"only-once"}',
            ]
            cls.return_value.__exit__.side_effect = lambda *args: order.append("closed")
            self.assertEqual(dsh.play(listener, turn), "published")
            self.assertEqual(order[-2:], ["published", "closed"])
            self.assertIn("continued", order)
            self.assertIn("action_receipts", peer.prompt.call_args.args[0])
            self.assertEqual(cls.call_count, 1)
            self.assertEqual(peer.prompt.call_count, 2)
            with self.assertRaises(ValueError):
                listener.exchange.reply(turn, {"text": "second"})
        view = self.site.owner.api("/api/rooms/" + self.site.a)
        self.assertEqual(
            sum(
                e.get("seat") == self.seat and e["channel"] == "ic"
                for e in view["events"]
            ),
            1,
        )
        self.assertEqual(len(view["game"]["rolls"]), 1)

    def test_draft_waits_for_approval(self):
        listener, turn = self.launch(draft=True)
        with patch.object(dsh, "ACP") as cls:
            peer = cls.return_value.__enter__.return_value
            peer.sid = "temporary-session"
            peer.prompt.return_value = '{"text":"await approval"}'
            self.assertEqual(dsh.play(listener, turn), "draft_pending")
        site = self.site
        view = site.owner.api("/api/rooms/" + site.a)
        self.assertFalse(any(e.get("text") == "await approval" for e in view["events"]))
        site.owner.action(
            site.a, "ai.draft", {"id": view["drafts"][0]["id"], "approve": True}
        )
        view = site.owner.api("/api/rooms/" + site.a)
        self.assertEqual(
            sum(e.get("text") == "await approval" for e in view["events"]), 1
        )

    def invalidate(self, operation, private=False):
        listener, turn = self.launch(private=private)
        with patch.object(dsh, "ACP") as cls:
            peer = cls.return_value.__enter__.return_value
            peer.sid = "temporary-session"

            def answer(_):
                operation()
                return '{"text":"stale reply"}'

            peer.prompt.side_effect = answer
            with self.assertRaises(
                (
                    InterruptedError,
                    wake.BridgeUnverified,
                    wake.BridgeStopped,
                    ValueError,
                )
            ):
                dsh.play(listener, turn)
        for rid in (self.site.a, self.site.b):
            view = self.site.owner.api("/api/rooms/" + rid)
            self.assertFalse(
                any(e.get("text") == "stale reply" for e in view["events"])
            )

    def test_move_cancels_inflight(self):
        self.invalidate(lambda: self.site.move(self.site.b))

    def test_revocation_cancels_inflight(self):
        self.invalidate(lambda: self.site.owner.api(self.path + "/disconnect", {}))

    def test_new_private_audience_cancels_inflight(self):
        self.invalidate(
            lambda: self.site.owner.action(
                self.site.a, "room.settings", {"listen": "read"}
            ),
            True,
        )
