"""Cross-turn regressions at the model-facing boundary, without a provider."""

import copy
import json
import os
import unittest
from unittest.mock import Mock, patch

from bridge import client, dsh, turn_context, wake_transports as wake
from integrations import mcp_stdio
from rule_profiles import guide
from test_player_cards import make_turn


def player_turn(index):
    turn = make_turn({"背景": "旧港的守夜人。" * 260 + "灯塔暗号"})
    turn["key"] = client.archive_hash(["turn", index])
    context = turn["context"]
    context["master_card"] = {"text": "用第一人称记录航程。", "documents": False}
    context["persona"] = {"notes": "在雾中仔细听。", "growth": []}
    view = context["snapshot"]
    view["revision"] = index
    view["settings"].update(ruleProfile="coc7", ruleset="coc")
    view["ruleGuide"] = guide(view)
    view["game"]["round"] = index
    view["game"]["cards"][0].update(hp=10 - index, resources={"光油": 5 - index})
    # Both default history windows slide, even on a turn without new rolls.
    view["events"] = [
        dict(id=i, seat="kp", channel="ic", text=f"钟响第 {i} 次")
        for i in range(index, index + 30)
    ]
    event = view["events"][-1]
    turn["job"].update(
        id=f"job-{index}", event=event, text=event["text"], expires=2000000000 + index
    )
    return turn


def model_inputs(turn):
    material = wake._prompt(turn, omit_trigger=True)
    peer = Mock()
    peer.prompt.return_value = '{"text":"点灯。"}'
    dsh._answer(peer, material)
    adapter = client.HTTPAdapter("http://127.0.0.1:1", "offline")
    result = {"choices": [{"message": {"content": "点灯。"}}]}
    with patch.object(client, "request_json", return_value=result) as post:
        adapter.respond(turn["job"], turn["context"])
    mcp = mcp_stdio._mcp_content("next_turn", turn_context.project(turn, {}), None)
    return {
        "Codex": wake._codex_instructions(json.loads(material)) + material.decode(),
        "DSH": peer.prompt.call_args.args[0],
        "HTTP": post.call_args.args[1]["messages"][0]["content"],
        "MCP": mcp[0]["text"],
    }


def prompt_data(text):
    # The CLI and ACP instructions precede the final JSON line.
    return json.loads(text.rsplit("\n", 1)[-1])


class PlayerPromptPrefixTests(unittest.TestCase):
    def test_sliding_history_new_job_and_spent_resources_keep_the_sheet_prefix(self):
        a, b = player_turn(1), player_turn(2)
        before = copy.deepcopy((a, b))
        first, second = model_inputs(a), model_inputs(b)
        self.assertEqual((a, b), before)
        for host, current in second.items():
            with self.subTest(host=host):
                prefix = os.path.commonprefix([first[host], current])
                for marker in ("用第一人称记录航程。", "在雾中仔细听。", '"ruleGuide"', "灯塔暗号"):
                    self.assertIn(marker, prefix)
                self.assertEqual(current.count(b["job"]["text"]), 1)
                data = prompt_data(current)
                self.assertEqual(data["job"]["id"], b["job"]["id"])
                sheet = data["context"]["snapshot"]["game"]["cards"][0]
                self.assertEqual((sheet["hp"], sheet["resources"]), (8, {"光油": 3}))

    def test_rolling_memories_follow_the_sheet_and_keep_the_same_projected_data(self):
        turns = [player_turn(i) for i in (1, 2)]
        for turn in turns:
            event = turn["context"]["snapshot"]["events"][0]
            fact = {
                "text": event["text"],
                "knowers": "public",
                "source": {"room": "r", "channel": "ic", "event": event["id"]},
            }
            turn["context"]["campaign"] = {"notes": "", "facts": [fact]}
        first, second = map(model_inputs, turns)
        empty = player_turn(3)
        empty["context"]["campaign"] = {"notes": "", "facts": []}
        cleared = model_inputs(empty)
        with patch.object(turn_context, "order_player_prompt", lambda prompt: prompt):
            unordered = model_inputs(turns[1])
        for host, current in second.items():
            with self.subTest(host=host):
                prefix = os.path.commonprefix([first[host], current, cleared[host]])
                self.assertIn("灯塔暗号", prefix)
                self.assertNotIn("钟响第 2 次", cleared[host])
                self.assertIn("钟响第 2 次", current)
                self.assertEqual(prompt_data(current), prompt_data(unordered[host]))
                self.assertEqual(len(current.encode()), len(unordered[host].encode()))

    def test_persona_change_and_withdrawals_are_visible_immediately(self):
        turn = player_turn(1)
        original = model_inputs(turn)
        context = turn["context"]
        card = context["snapshot"]["game"]["cards"][0]
        card["archive"] = {"背景": "新履历"}
        card["archiveVersion"] = client.archive_hash(card["archive"])
        revised = model_inputs(turn)
        context["master_card"]["text"] = "只用短句。"
        context["snapshot"]["game"]["cards"].clear()
        context["snapshot"]["events"][25]["hidden"] = True
        for host, text in model_inputs(turn).items():
            with self.subTest(host=host):
                self.assertIn("灯塔暗号", original[host])
                self.assertIn("钟响第 26 次", original[host])
                self.assertIn("新履历", revised[host])
                self.assertNotIn("灯塔暗号", revised[host])
                self.assertNotIn("新履历", text)
                self.assertIn("只用短句。", text)
                self.assertNotIn("用第一人称记录航程。", text)
                self.assertNotIn("灯塔暗号", text)
                self.assertNotIn("钟响第 26 次", text)
