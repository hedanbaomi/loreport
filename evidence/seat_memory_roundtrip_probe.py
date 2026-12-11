"""Replay A -> B -> A using disposable rooms, a packaged bridge and two client entry points."""
import json
import subprocess
import sys
import unittest
from pathlib import Path
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT)]


def exercise(table):
    a, b = table.a, table.b
    clue_a, clue_b, habit = [uuid4().hex for _ in range(3)]
    seat_a, old_memory, _ = table.legacy_memory()
    agent = table.owner.api(
        "/api/agents", {"legacyRoom": a, "legacySeat": seat_a, "requestId": uuid4().hex}
    )
    table.start(agent)

    def place_clue(room, seat, marker):
        channel = table.owner.action(room, "thread.create", {"members": [seat], "name": "Clue"})["channel"]
        event = table.owner.action(room, "chat.send", {"channel": channel, "text": marker})["id"]
        return channel, event

    def cli(name, payload=None, *, stale=False):
        result = subprocess.run(
            [*table.command, name, "--exchange", str(table.exchange)],
            input=None if payload is None else json.dumps(payload),
            env=table.env, capture_output=True, text=True, encoding="utf-8",
            timeout=12,
        )
        if stale:
            table.assertIn("turn not active", result.stdout + result.stderr)
            return
        result.check_returncode()
        return json.loads(result.stdout)

    table.assertEqual(table.move(a), seat_a)
    first_target = table.ready(a)
    public = table.owner.action(
        a, "chat.send", {"channel": "ooc", "text": habit, "mentions": [seat_a]}
    )["id"]
    public_turn = table.next_turn(a)
    table.assertEqual(public_turn["job"]["channel"], "ooc")
    table.assertEqual(
        table.tool(
            "reply",
            key=public_turn["key"],
            text="Public note saved.",
            memory={"persona": [{"text": "habit", "event": public}]},
        ),
        {"queued": True},
    )
    table.eventually(
        lambda: any(
            e.get("text") == "Public note saved."
            for e in table.owner.api(f"/api/rooms/{a}")["events"]
        )
    )
    channel_a, source_a = place_clue(a, seat_a, clue_a)
    note = "A-private-note-" + clue_a
    first = table.next_turn(a)
    table.assertEqual(first["job"]["text"], clue_a)
    table.assertEqual(first["job"]["event"]["id"], source_a)
    table.assertEqual(json.dumps(first).count(clue_a), 1)
    label = "roundtrip-roll-" + uuid4().hex
    original_reply = dict(
        key=first["key"], text="Noted.",
        intents=[{"op": "game.roll", "data": {"expression": "1d20", "label": label}}],
        memory={
            "campaign": [{"text": note, "event": source_a}],
        },
    )
    table.assertEqual(table.tool("reply", **original_reply), {"queued": True})
    table.eventually(lambda: note in (old_memory / "campaign.json").read_text(encoding="utf-8"))
    def recorded_rolls():
        rolls = table.owner.api(f"/api/rooms/{a}")["game"]["rolls"]
        return [r for r in rolls if r["label"] == label]
    original_rolls = table.eventually(recorded_rolls)
    table.assertEqual(len(original_rolls), 1)

    seat_b = table.move(b)
    second_target = table.ready(b)
    place_clue(b, seat_b, clue_b)
    second = table.next_turn(b)
    view_b = json.dumps(second)
    table.assertIn(habit, json.dumps(second["context"]["shared_persona"]))
    table.assertEqual(second["job"]["text"], clue_b)
    table.assertEqual(view_b.count(clue_b), 1)
    table.assertNotIn(clue_a, view_b)
    table.assertNotIn(note, view_b)

    # Drop the stdio client with a B turn outstanding. A fresh CLI process will read A.
    table.stop(table.mcp)
    table.assertEqual(table.move(a), seat_a)
    def current_a():
        status = cli("status")
        if status.get("status") == "ready" and status["target"]["room"] == a:
            return status["target"]
    final_target = table.eventually(current_a)
    table.assertLess(first_target["generation"], second_target["generation"])
    table.assertLess(second_target["generation"], final_target["generation"])
    table.owner.action(a, "chat.send", {"channel": channel_a, "text": "Please confirm privately."})
    def cold_turn():
        result = cli("next-turn")
        if result.get("key") and result["target"]["room"] == a:
            return result
    final = table.eventually(cold_turn)
    table.assertEqual(final["target"]["seat"], seat_a)
    table.assertEqual(final["job"]["channel"], channel_a)
    table.assertIn(note, json.dumps(final["context"]["campaign"]))
    table.assertIn(clue_a, json.dumps(final["context"]["snapshot"]))
    table.assertIn(habit, json.dumps(final["context"]["shared_persona"]))
    table.assertNotIn(clue_b, json.dumps(final["context"]))
    cli("reply", original_reply, stale=True)
    answer = "Returned-to-A-" + uuid4().hex
    table.assertEqual(cli("reply", {"key": final["key"], "text": answer}), {"queued": True})
    def delivered():
        events = table.owner.api(f"/api/rooms/{a}")["events"]
        return any(e.get("channel") == channel_a and e.get("text") == answer for e in events)
    table.eventually(delivered)
    table.assertEqual(recorded_rolls(), original_rolls)


if __name__ == "__main__":
    from test_portable_bridge import PortableBridgeTests

    fixture = PortableBridgeTests()
    def probe():
        try:
            fixture.setUp()
            exercise(fixture)
        finally:
            fixture.doCleanups()
    result = unittest.TextTestRunner(verbosity=2).run(unittest.FunctionTestCase(probe))
    sys.exit(0 if result.wasSuccessful() else 1)
