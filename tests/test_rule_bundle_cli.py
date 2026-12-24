"""Downloaded byoh-agent.pyz speaks the live rules protocol through its real CLI."""
import json
from pathlib import Path
import subprocess
import unittest

from storage import uid
import test_portable_bridge as portable


class RuleBundleTests(unittest.TestCase):
    def setUp(self):
        self.worker = portable.PortableBridgeTests()
        self.addCleanup(self.worker.doCleanups)
        self.worker.setUp()

    def cli(self, command, *args, message=None):
        w = self.worker
        # Only the throwaway profile and its own worker are addressed.
        result = subprocess.run(
            [w.python, "-I", w.command[1], command, "--exchange", str(w.exchange), *args],
            input=json.dumps(message) if message is not None else "",
            env=w.env, cwd=w.root, capture_output=True, encoding="utf-8", timeout=20,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def turn(self, room):
        w = self.worker
        pending = w.next_turn(room)
        turn = self.cli("next-turn", "--key", pending["key"], "--detail")
        self.assertEqual(turn["job"]["id"], pending["job"]["id"])
        self.assertEqual(turn["context"]["snapshot"]["ruleGuide"], pending["context"]["snapshot"]["ruleGuide"])
        return turn

    def check(self, room, sid, profile, name, **options):
        w = self.worker
        path = "/api/rooms/" + room
        w.owner.action(room, "ai.wake", {"seat": sid})
        current = self.turn(room)
        human = w.owner.api(path)
        snapshot = current["context"]["snapshot"]
        guide = snapshot["ruleGuide"]
        self.assertEqual(guide["profile"], profile)
        self.assertEqual(guide["revision"], human["ruleGuide"]["revision"])
        self.assertEqual(guide["notes"], human["ruleGuide"]["notes"])
        self.assertNotIn("keeper-only-test", json.dumps(current))
        entry = next(c for c in guide["checks"] if c["id"] == name)
        request = dict(entry["example"], **options)
        self.assertEqual(request["ruleRevision"], guide["revision"])
        reply = {"key": current["key"], "text": "等待本次检定结果", "continue": True,
                 "intents": [{"op": "game.roll", "data": request}]}
        self.assertEqual(self.cli("reply", message=reply), {"queued": True})
        follow = self.turn(room)
        self.assertNotEqual(follow["key"], current["key"])
        receipt, = follow["job"]["action_receipts"]
        self.assertTrue(receipt["ok"])
        rolled = receipt["result"]
        self.assertEqual(rolled["ruleProfile"], profile)
        self.assertEqual(rolled["ruleCheck"], name)
        seen = w.owner.api(path)["game"]["rolls"]
        self.assertEqual(len(seen), len(human["game"]["rolls"]) + 1)
        self.assertEqual(rolled["id"], seen[-1]["id"])
        self.assertEqual(rolled["total"], seen[-1]["total"])
        self.assertEqual(rolled["result"], seen[-1]["result"])
        ack = dict(key=follow["key"], text="本次检定已记录")
        self.assertEqual(self.cli("reply", message=ack), {"queued": True})
        w.eventually(lambda: any(event.get("text") == ack["text"] for event in w.owner.api(path)["events"]))
        return rolled

    def test_one_bundle_two_roles_and_a_live_custom_pool(self):
        w = self.worker
        custom = json.loads((Path(__file__).resolve().parents[1] / "docs/custom-rules.example.json").read_text("utf8"))
        w.owner.action(w.a, "room.settings", dict(ruleProfile="custom", customRules=custom))
        w.owner.action(w.b, "room.settings", dict(ruleProfile="coc6"))
        w.owner.action(w.a, "game.roll", dict(system="generic", expression="1d4",
                                             visibility="kp_only", label="keeper-only-test"))
        agent = w.owner.api("/api/agents", {"name": "领航员", "requestId": uid()})
        w.start(agent)
        sid = w.owner.api(w.agent + "/room", dict(room=w.a, role="pl"))["activeSeat"]
        w.ready(w.a)
        result = self.check(w.a, sid, "custom", "observe", value=5, target=2)
        self.assertEqual(result["expression"], "5d6")
        self.assertEqual(len(result["detail"][0]["values"]), 5)
        sid = w.owner.api(w.agent + "/room", dict(room=w.b, role="kp"))["activeSeat"]
        w.ready(w.b)
        result = self.check(w.b, sid, "coc6", "resist", value=13, target=10)
        self.assertEqual(result["target"], 65)
        self.assertEqual(len(w.owner.api("/api/rooms/" + w.a)["game"]["rolls"]), 2)
        self.assertEqual(len(w.owner.api("/api/rooms/" + w.b)["game"]["rolls"]), 1)
