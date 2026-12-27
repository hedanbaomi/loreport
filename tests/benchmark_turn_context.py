"""Offline, deterministic model-facing size comparison. Requires the pinned Git base."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BASE = "7e380f335253657ef98d61c806aa6d95d9ac45ee"
sys.path.insert(0, str(ROOT))


def baseline(folder, name):
    path = folder / Path(name).name
    path.write_bytes(
        subprocess.check_output(["git", "show", f"{BASE}:{name}"], cwd=ROOT)
    )
    spec = importlib.util.spec_from_file_location("baseline_" + path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fixture(index, *, private=False, long=False, step=0):
    channel = "dm/t" if private else "ic"
    members = ["s", "kp"]
    text = f"本轮点名〈{index}〉" + ("雨" * 7550 if long else "请检查窗外的足迹。")
    prior = [
        {
            "id": i,
            "name": "主持",
            "seat": "kp",
            "channel": "ic",
            "text": f"场景记录 {i}。" + "晨雾中能看到一行脚印。" * 12,
        }
        for i in range(index - 499, index)
    ]
    trigger = {
        "id": index,
        "channel": channel,
        "text": text,
        "seat": "kp",
        "name": "主持",
    }
    if private:
        trigger["knowers"] = members
        for item in prior[-3:]:
            item.update(channel=channel, knowers=members)
    job = {
        "id": f"job-{index}",
        "seat": "s",
        "channel": channel,
        "step": step,
        "event": trigger,
        "text": text,
        "wakeReason": "mention",
        "wakeBy": "human",
        "expires": 2000000000,
    }
    game = {"mode": "free", "round": 2, "rolls": [], "cards": [], "initiative": []}
    if step:
        roll = {"id": "r", "total": 26, "expression": "1d100", "result": "成功"}
        job["action_receipts"] = [
            {"index": 0, "op": "game.roll", "ok": True, "result": roll}
        ]
        game["rolls"] = [dict(roll, audience=None)]
    snapshot = {
        "id": "room",
        "name": "沿河小镇",
        "kind": "campaign",
        "accessRevision": 1,
        "me": {"id": "s", "name": "调查员", "role": "pl"},
        "settings": {"rule": "通用"},
        "events": prior + [trigger],
        "game": game,
        "threads": [{"id": "t", "members": members}] if private else [],
    }
    entries = [
        {
            "source": {"event": item["id"], "channel": "ic", "room": "room"},
            "text": item["text"],
            "knowers": "public",
        }
        for item in prior[-50:-30]
    ]
    context = {
        "snapshot": snapshot,
        "persona": {"notes": "谨慎调查，善于观察。" * 120, "growth": entries},
        "campaign": {"notes": "沿河记录。" * 300, "facts": entries},
        "shared_persona": {"notes": "用第一人称。" * 160, "public_memories": entries},
    }
    return {"job": job, "context": context}


def count(body, trigger, instructions=""):
    record = json.loads(body)
    text = instructions + body
    return (
        len(text),
        len(text.encode("utf-8")),
        len(record["context"]["snapshot"].get("events", [])),
        text.count(trigger),
        len(instructions),
    )


def totals(rows):
    return tuple(sum(column) for column in zip(*rows))


def compare(folder):
    from bridge import client, wake_transports
    from integrations import mcp_stdio

    old_wake = baseline(folder, "bridge/wake_transports.py")
    old_mcp = baseline(folder, "integrations/mcp_stdio.py")
    legacy = folder / "old"
    legacy.mkdir()
    adapter = client.FileAdapter(folder / "new")

    def measure(turn, options):
        job = turn["job"]
        key = adapter.exchange_key(job)
        client.atomic_json(legacy / "active.json", {"active": [key]})
        client.atomic_json(legacy / (key + ".request.json"), turn)
        # Different scenarios may intentionally reuse an ID. End the previous
        # publication first, just as a real worker would after delivery.
        adapter.sync_active([])
        adapter.sync_active([job])
        adapter.respond(**turn)
        results = []
        for module, directory, args in (
            (old_mcp, legacy, {}),
            (mcp_stdio, adapter.root, options),
        ):
            answer = module.tool(directory, "next_turn", args)
            assert answer["job"]["text"] == job["text"]
            assert answer["job"]["channel"] == job["channel"]
            assert answer["job"].get("action_receipts") == job.get("action_receipts")
            # The stdio content[].text JSON, without the surrounding RPC envelope.
            results.append(count(json.dumps(answer, ensure_ascii=False), job["text"]))
        assert results[1][3] == 1
        return results

    print(
        "path/case | characters | UTF-8 bytes | history events | trigger copies | instruction characters"
    )

    def emit(label, before, after):
        print(label, *(f"{a} -> {b}" for a, b in zip(before, after)), sep=" | ")

    for label, options in (
        ("public", {}),
        ("long", {"long": True}),
        ("dm", {"private": True}),
        ("continue step 1", {"step": 1}),
    ):
        turn = fixture(1000, **options)
        trigger = turn["job"]["text"]
        emit("MCP " + label, *measure(turn, {}))
        old = old_wake._prompt(turn).decode("utf-8")
        new = wake_transports._prompt(turn, omit_trigger=True).decode("utf-8")
        instructions = wake_transports._codex_instructions(json.loads(new))
        emit(
            "Codex " + label,
            count(old, trigger, old_wake.INSTRUCTIONS),
            count(new, trigger, instructions),
        )
    for history in (12, 0):
        pairs = []
        conversations = []
        for i in range(1100, 1116):
            turn = fixture(i)
            events = turn["context"]["snapshot"]["events"]
            events[499 - len(conversations) : 499] = conversations
            pairs.append(measure(turn, {"history": history}))
            conversations.append(turn["job"]["event"])
        emit(f"MCP x16 history={history}", *(totals(group) for group in zip(*pairs)))


def player_prefix():
    """Compare only JSON order on identical turns, before any host wraps the request."""
    from bridge import turn_context
    from test_player_prompt_prefix import model_inputs, player_turn

    turns = [player_turn(i) for i in range(1, 6)]
    with patch.object(turn_context, "order_player_prompt", lambda prompt: prompt):
        before = [model_inputs(turn) for turn in turns]
    after = [model_inputs(turn) for turn in turns]

    def measure(host, rows):
        payloads = [row[host].encode() for row in rows]
        return sum(len(os.path.commonprefix(pair)) for pair in zip(payloads, payloads[1:]))

    print("Player | matching UTF-8 prefix bytes across four pairs | input bytes excluding first turn")
    for host in after[0]:
        total = sum(len(row[host].encode()) for row in after[1:])
        print(f"{host} | {measure(host, before)} -> {measure(host, after)} | {total}")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="turn-size-") as temp:
        compare(Path(temp))
    player_prefix()
