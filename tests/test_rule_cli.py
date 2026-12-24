"""CLI and downloaded helper against the disposable SQLite site in test_cli."""
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest import mock

from loreport_cli.context import Context
from loreport_cli.errors import CLIError
from loreport_cli.transport import Client, _http_error
from test_cli import CLITestCase


class RuleCLI(CLITestCase):
    def create(self, profile, *args):
        self.register_via_cli("主持")
        rid = self.ok("room", "create", "试验团", "--rule-profile", profile, *args, "--json").json["id"]
        self.ok("use", rid, "--json")
        return rid

    def guide(self):
        return self.ok("rules", "show", "--json").json

    def test_catalog_and_versioned_rolls(self):
        catalog = self.ok("rules", "list", "--json").json
        ids = {p["id"] for p in catalog["profiles"]}
        self.assertTrue({"dnd5r", "dnd3r", "coc6", "pf2e", "fate", "pbta", "custom"} <= ids)
        self.assertIn("dnd5r", self.ok("rules", "list").out)
        rid = self.create("dnd5r")
        self.assertIn("roll --check attack", self.ok("rules", "show", rid).out)
        guide = self.guide()
        self.assertEqual(guide["profile"], "dnd5r")
        args = ("roll", "--check", "attack", "--mod", "5", "--target", "15", "--adv",
                "--rule-revision", guide["revision"], "--action-id", "single-attack", "--json")
        first = self.ok(*args).json
        self.assertEqual(first["ruleCheck"], "attack")
        self.assertEqual(first, self.ok(*args).json)
        self.assertEqual(len(self.view()["game"]["rolls"]), 1)
        self.ok("room", "settings", "--rule-profile", "dnd3r", "--json")
        self.fails(2, *args)
        self.fails(2, "roll", "--check", "attack", "--target", "17", "--adv")
        self.fails(2, "roll", "--json")
        self.fails(2, "roll", "1d20", "--system", "dnd")
        result = self.ok("roll", "--check", "attack", "--target", "17", "--threat", "19", "--json").json
        self.assertEqual(result["ruleProfile"], "dnd3r")
        self.ok("room", "settings", "--ruleset", "coc6", "--json")
        self.fails(2, "roll", "--check", "skill", "--target", "60", "--bonus", "1")
        self.assertIn("主持", self.fails(2, "roll", "--check", "attack", "--json").error["error"])
        self.assertEqual(self.ok("roll", "--check", "stat", "--value", "12", "--json").json["target"], 60)
        self.ok("roll", "2d6", "--json")
        self.assertEqual(self.view()["game"]["rolls"][-1]["system"], "generic")

    def test_printed_examples_for_each_profile(self):
        self.create("dnd5e")
        catalog = self.ok("rules", "list", "--json").json
        path = self.root / "custom.json"
        path.write_text(json.dumps(catalog["customExample"]), encoding="utf-8")
        recorded = []
        for profile in catalog["profiles"]:
            with self.subTest(profile=profile["id"]):
                extra = ("--custom-rules", path) if profile["id"] == "custom" else ()
                self.ok("room", "settings", "--rule-profile", profile["id"], *extra, "--json")
                guide = self.guide()
                self.assertEqual(guide["profile"], profile["id"])
                lines = self.ok("rules", "show").out.splitlines()
                commands = [line.strip().split("  ·  ")[0].split()[1:] for line in lines
                            if line.startswith("    例  ")]
                self.assertEqual([args[2] for args in commands], [c["id"] for c in guide["checks"]])
                for args in commands:
                    result = self.ok(*args, "--json").json
                    self.assertEqual(result["ruleRevision"], guide["revision"])
                    self.assertEqual(result["ruleCheck"], args[2])
                    recorded.append(result["id"])
        self.assertEqual([r["id"] for r in self.view()["game"]["rolls"]], recorded)

    def test_documented_custom_file_all_five_methods_and_explicit_initiative(self):
        sample = Path(__file__).resolve().parents[1] / "docs/custom-rules.example.json"
        self.register_via_cli("领航员")
        self.ok("room", "create", "夜航测试", "--custom-rules", sample, "--json")
        self.ok("use", "夜航测试")
        guide = self.guide()
        self.assertEqual({c["method"] for c in guide["checks"]}, {"high", "low", "bands", "pool", "manual"})
        self.ok("roll", "--check", "sneak", "--mod", "2")
        pool = self.ok("roll", "--check", "observe", "--value", "5", "--target", "2", "--json").json
        self.assertEqual(pool["expression"], "5d6")
        self.assertEqual(len(pool["detail"][0]["values"]), 5)
        for name in ("climb", "balance", "tide"):
            res = self.ok("roll", "--check", name, "--json").json
            self.assertEqual(res["result"] is None, name == "tide")
        rolls = self.view()["game"]["rolls"]
        self.assertEqual(len(rolls), 5)
        self.fails(1, "combat", "contest", rolls[0]["id"], rolls[1]["id"])
        self.ok("combat", "add", "守卫", "--score", "4")
        self.fails(2, "combat", "initiative-auto")
        self.ok("combat", "initiative-auto", "--expression", "2d6")
        self.assertEqual(self.view()["game"]["rolls"][-1]["expression"], "2d6")

    def test_lost_receipt_keeps_id_and_rule_revision(self):
        self.create("coc6")
        real_post = Client.post
        sent = []

        def dropped(client, path, data, **kwargs):
            sent.append(data)
            real_post(client, path, data, **kwargs)
            raise CLIError("服务器响应不完整", retryable=True)

        args = ("roll", "--check", "resist", "--value", "13", "--target", "10", "--json")
        with mock.patch.object(Client, "post", dropped):
            message = self.fails(1, *args).error["error"]
        self.assertEqual(len(sent), 1)
        key = sent[0]["id"]
        revision = sent[0]["data"]["ruleRevision"]
        self.assertIn("--action-id " + key, message)
        self.assertIn("--rule-revision " + revision, message)
        result = self.ok(*args, "--action-id", key, "--rule-revision", revision).json
        self.assertEqual(result["target"], 65)
        self.assertEqual([r["id"] for r in self.view()["game"]["rolls"]], [result["id"]])

    def test_custom_notes_and_rejected_inputs(self):
        self.register_via_cli("房主")
        path = self.root / "说明.json"
        path.write_text('{"notes":"先请主持决定目标。"}', encoding="utf-8")
        self.fails(2, "room", "create", "冲突", "--rule-profile", "dnd5r", "--custom-rules", path)
        self.fails(2, "room", "create", "未知", "--rule-profile", "unknown")
        self.assertEqual(self.ok("room", "list", "--json").json, [])
        rid = self.ok("room", "create", "叙事桌", "--custom-rules", path, "--json").json["id"]
        self.ok("use", rid)
        self.assertEqual(self.guide()["checks"], [])
        self.assertIn("先请主持决定目标。", self.ok("rules", "show").out)
        self.fails(2, "roll", "--check", "ability", "--target", "15")
        self.fails(2, "roll")
        self.ok("room", "settings", "--rule-profile", "dnd3r")
        self.assertEqual(self.guide()["profile"], "dnd3r")
        self.ok("room", "settings", "--custom-rules", path)
        self.assertEqual(self.guide()["profile"], "custom")
        self.assertFalse(self.view()["game"]["rolls"])

    def test_file_card_and_visibility(self):
        example = self.ok("rules", "list", "--json").json["customExample"]
        path = self.root / "潜行.json"
        path.write_text(json.dumps(example), encoding="utf-8-sig")
        self.create("custom", "--custom-rules", path)
        self.assertEqual(self.guide()["notes"], example["notes"])
        self.ok("sheet", "create", "本人卡", "--json")
        self.ok("sheet", "st", ".st 身手3", "--json")
        self.ok("roll", "--check", "sneak", "--card", "本人卡", "--attribute", "身手",
                "--visibility", "self_gm", "--audience", "主持", "--json")
        roll = self.view()["game"]["rolls"][-1]
        self.assertEqual(roll["ruleCheck"], "sneak")
        self.assertIn(self.view()["me"]["id"], roll["audience"])
        self.fails(2, "roll", "--check", "sneak", "--attribute", "未知属性")
        self.fails(2, "roll", "--check", "sneak", "--target", "1")
        self.fails(2, "roll", "--check", "sneak", "1d20")
        self.fails(2, "roll", "--check", "sneak", "--visibility", "kp_only", "--audience", "主持")
        self.ok("room", "settings", "--public-limit", "2", "--json")
        self.assertEqual(self.guide()["notes"], example["notes"])
        path.write_text('{"notes":"A","notes":"B"}', encoding="utf-8")
        self.fails(2, "room", "settings", "--custom-rules", path)
        path.write_text('{"notes":"X","oops":true}', encoding="utf-8")
        self.fails(1, "room", "settings", "--custom-rules", path)
        self.assertEqual(len(self.view()["game"]["rolls"]), 1)
        self.ok("room", "settings", "--clear-custom-rules", "--json")
        self.assertFalse(self.guide()["checks"])
        self.assertIn("主持", self.fails(2, "roll").err)

    def test_old_site_no_silent_downgrade(self):
        old = {"id": "legacy", "ruleset": "dnd", "settings": {"rule": "D&D"}}
        with mock.patch.object(Context, "view", return_value=old), mock.patch.object(Client, "post") as post:
            with mock.patch.object(Client, "get", side_effect=_http_error(404, "/api/rules")):
                self.assertIn("主持", self.fails(1, "rules", "list").err)
                self.fails(1, "room", "create", "新桌", "--rule-profile", "dnd5r")
            self.fails(1, "rules", "show")
            self.fails(1, "roll", "--check", "attack")
            self.fails(1, "room", "settings", "--rule-profile", "coc6")
            post.assert_not_called()
            post.return_value = {}
            self.ok("roll", "--mod", "2", "--json")
            self.assertEqual(post.call_args.args[1]["data"], {"system": "dnd", "expression": "1d20", "modifier": 2})

    def test_helper_bundle_scoped_checks(self):
        host = self.player()
        self.register_http(host, "主持")
        rid = host.api("/api/rooms", {"name": "骰桌", "ruleProfile": "coc6"})["id"]
        sid = host.api("/api/rooms/" + rid)["me"]["id"]
        grant = {"name": "助手", "room": rid, "reads": {sid: ["table"]}, "actions": ["roll"]}
        issued = host.api("/api/helpers", grant)
        bundle = self.root / "loreport-helper.pyz"
        bundle.write_bytes(host.api("/agent/loreport-helper.pyz"))

        def invoke(*args, stdin="", code=0):
            result = subprocess.run(
                [sys.executable, "-I", str(bundle), *args], cwd=self.root, text=True, input=stdin,
                capture_output=True, encoding="utf-8", timeout=15,
                env=dict(os.environ, LOREPORT_HELPER_CONFIG_DIR=str(self.root / "helper")),
            )
            self.assertEqual(result.returncode, code, result.stderr)
            return json.loads(result.stderr if code else result.stdout)

        invoke("pair", "--server", self.base, stdin=issued["code"])
        guide = invoke("rules")
        self.assertEqual(guide["profile"], "coc6")
        self.assertTrue(guide["helper"]["canRoll"])
        self.assertNotIn("attribute", guide["helper"]["params"])
        args = ("roll", "--check", "stat", "--value", "10", "--rule-revision", guide["revision"],
                "--visibility", "self_gm", "--action-id", "one")
        first = invoke(*args)
        self.assertEqual(first["target"], 50)
        self.assertEqual(first, invoke(*args))
        host.api("/api/helpers/" + issued["id"] + "/update", dict(grant, actions=[]))
        self.assertFalse(invoke("rules")["helper"]["canRoll"])
        invoke(*args, code=2)
        agent = host.api("/api/agents", {"requestId": "new-guide", "name": "团员"})
        seat = host.api("/api/agents/" + agent["id"] + "/room", {"room": rid})["activeSeat"]
        host.api("/api/helpers/" + issued["id"] + "/update", dict(grant, reads={seat: ["table"]}))
        self.assertFalse(invoke("rules")["helper"]["canRoll"])
        invoke(*args, code=2)
        host.api("/api/helpers/" + issued["id"] + "/update", dict(grant, reads={}))
        invoke("rules", code=2)
        invoke(*args, code=2)
        self.assertEqual(len(host.api("/api/rooms/" + rid)["game"]["rolls"]), 1)
