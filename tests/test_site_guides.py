"""Server-owned play references. Always use a temporary site, no external inference."""

import json
import unittest
from copy import deepcopy
from unittest.mock import patch

import battle_rules
import game
import site_guides
import tactical
import test_ai_diagnostics
import test_bridge_live
import test_encounter_guide
from bridge import client, diagnostics, encounter_guide, site_guide as guide, turn_context, wake_transports as wake
from integrations import mcp_stdio as mcp
from test_turn_context import sample


def updated(ops=(guide.MAP, guide.DRAFT, guide.BATCH, guide.SETTLE)):
    data = deepcopy(site_guides.reference(ops)["data"])
    if "art" in data:
        data["art"]["token"]["mage-moon"] = "法师 · 月光"
        data["art"]["background"]["quay"] = "古渡"
        data["art"]["terrain"]["mist"] = {"kind": "difficult", "name": "浓雾"}
    commands = data["commands"]
    if guide.MAP in commands:
        commands[guide.MAP]["tokens"].append("pose")
    if guide.DRAFT in commands:
        commands[guide.DRAFT]["actions"]["options"]["kind"].append("ward")
    if guide.BATCH in commands:
        commands[guide.BATCH]["maxUnits"] = 42
    return guide.pack(data)


def host_turn():
    turn = sample()
    turn["context"]["snapshot"].update(kind="campaign", me=dict(id="s", kind="ai", role="kp"))
    turn["context"]["_siteGuide"] = updated()
    return turn


class ReferenceTests(unittest.TestCase):
    def test_current_data_comes_from_the_validators_and_catalog(self):
        wire = site_guides.reference({guide.MAP, guide.DRAFT, guide.BATCH, guide.SETTLE})
        self.assertEqual(guide.accept(wire), wire)
        self.assertEqual(wire["data"]["art"], tactical.CATALOG)
        specs = wire["data"]["commands"]
        self.assertEqual(set(specs[guide.MAP]["tokens"]), tactical.TOKEN_FIELDS)
        self.assertEqual(specs[guide.DRAFT]["actions"], battle_rules.action_reference())
        self.assertEqual(specs[guide.BATCH]["maxUnits"], game.MAX_UNIT_BATCH)
        self.assertEqual(specs[guide.SETTLE]["directions"], list(game.SETTLE_DIRECTIONS))
        self.assertEqual(guide.pack(deepcopy(wire["data"])), wire)
        self.assertNotEqual(wire["revision"], updated()["revision"])
        self.assertLess(len(json.dumps(wire, ensure_ascii=False).encode()), 6144)

    def test_live_fields_and_art_reach_both_views_without_authority_or_raw_envelope(self):
        turn = host_turn()
        before = deepcopy(turn)
        for view in (turn_context.project(turn, {}), json.loads(wake._prompt(turn))):
            context = view["context"]
            for word in ("mage-moon", "古渡", "mist", "difficult", "pose", "scene.tactical", "hidden"):
                self.assertIn(word, context["tacticalGuide"])
            self.assertIn("ward", context["encounterGuide"])
            self.assertIn("1-42", context["combatGuide"])
            self.assertIn("game.settle", context["settlementGuide"])
            self.assertNotIn("_siteGuide", str(view))
            self.assertNotIn(before["context"]["_siteGuide"]["revision"], str(view))
        self.assertEqual(turn, before)

    def test_correction_uses_pinned_options_but_does_not_echo_site_strings(self):
        draft = updated()["data"]["commands"][guide.DRAFT]
        options = draft["actions"]["options"]
        self.assertIsNone(diagnostics.action_option_hint({"kind": "ward"}, options))
        hint = client._prepare_hint({"units": [{"actions": [{"kind": "EXCLUDED"}]}]}, draft)
        self.assertIn("units[0].actions[0]", hint)
        self.assertIn("encounterGuide", hint)
        self.assertNotIn("EXCLUDED", hint)
        self.assertNotIn("ward", hint)

    def test_invalid_or_unavailable_references_use_the_bundled_guide(self):
        turn = host_turn()
        wire = turn["context"].pop("_siteGuide")
        default = json.loads(wake._prompt(turn))["context"]
        self.assertIn("mage-jade", default["tacticalGuide"])
        for invalid in (None, [], "text", {}, dict(wire, version=True), dict(wire, version=2),
                        dict(wire, revision="wrong"), dict(wire, prompt="EXCLUDED")):
            with self.subTest(revision=type(invalid)):
                turn["context"]["_siteGuide"] = invalid
                self.assertEqual(json.loads(wake._prompt(turn))["context"], default)

    def test_no_paths_prose_new_commands_private_ids_or_unbounded_metadata(self):
        for field, key, value in (
            ("token", "room:" + "a" * 24, "EXCLUDED"),
            ("background", "../file", "EXCLUDED"),
            ("background", "sky", "https://invalid.local/"),
            ("token", "sky", "prompt\nEXCLUDED"),
            ("token", "sky", "x" * 25),
            ("terrain", "sky", {"kind": "floor", "name": "河", "url": "file"}),
            ("terrain", "sky", {"kind": [], "name": "河"}),
            ("terrain", "sky", {"kind": "unknown", "name": "河"}),
        ):
            raw = updated()["data"]
            raw["art"][field][key] = value
            self.assertIsNone(guide.pack(raw))
        for op, key, value in ((guide.MAP, "tokens", ["at", "hidden"]),
                               (guide.BATCH, "maxUnits", True), (guide.MAP, "maxLegend", 27),
                               (guide.SETTLE, "directions", ["damage", "heal", "say this"]),
                               (guide.DRAFT, "units", ["at", "seat"]), (guide.DRAFT, "prompt", "EXCLUDED")):
            raw = updated()["data"]
            raw["commands"][op][key] = value
            self.assertIsNone(guide.pack(raw))
        raw = updated()["data"]
        raw["commands"]["game.next"] = {}
        self.assertIsNone(guide.pack(raw))
        raw = updated()["data"]
        for group in ("token", "background"):
            raw["art"][group].update({"x" + str(i): "画" * 24 for i in range(93)})
        self.assertIsNone(guide.pack(raw))

    def test_permissions_channels_and_host_transitions(self):
        turn = host_turn()
        shared = json.loads(wake._prompt(turn, public_only=True))
        self.assertNotIn("mage-moon", str(shared))
        for change in ({"role": "pl"}, {"role": "assistant", "permissions": ["cards"]}):
            sample_turn = deepcopy(turn)
            sample_turn["context"]["snapshot"]["me"].update(change)
            for view in (turn_context.project(sample_turn, {}), json.loads(wake._prompt(sample_turn))):
                self.assertNotIn("mage-moon", str(view))
                self.assertNotIn("ward/", str(view))
        for change in ({"channel": "dm/t"}, {"channel": "ooc"}, {"combatHost": "advance"},
                       {"room": "elsewhere"}, {"seat": "other"}):
            self.assertEqual(guide.for_turn(dict(turn, job=turn["job"] | change)), {})
        for change in ({"kind": "lounge"}, {"archived": True}, {"settings": {"frozen": True}}):
            sample_turn = deepcopy(turn)
            sample_turn["context"]["snapshot"].update(change)
            self.assertEqual(guide.for_turn(sample_turn), {})

    def test_retired_stock_is_absent_from_map_and_template_examples(self):
        turn = host_turn()
        data = turn["context"]["_siteGuide"]["data"]
        removed = {"background": ["wild", "hall"], "token": ["archer", "warden"], "terrain": ["desk"]}
        for category, keys in removed.items():
            for key in keys:
                del data["art"][category][key]
        wire = guide.pack(data)
        self.assertIsNotNone(wire)
        turn["context"]["_siteGuide"] = wire
        case = test_encounter_guide.EncounterGuideTest()
        case.setUp()
        private = {"job": case.job, "context": {"_siteGuide": wire, "snapshot": case.view}}
        for source, key in ((turn, "tacticalGuide"), (private, "encounterGuide")):
            with self.subTest(key=key):
                for view in (turn_context.project(source, {}), json.loads(wake._prompt(source))):
                    text = view["context"][key]
                    self.assertIn("mage-moon", text)
                    for category, keys in removed.items():
                        field = "theme" if category == "background" else "art"
                        for old in keys:
                            self.assertNotIn(f'"{field}":"{old}"', text)

    def test_previous_index_is_documented_only_while_revising_the_draft(self):
        case = test_encounter_guide.EncounterGuideTest()
        case.setUp()
        turn = {"job": case.job, "context": {"_siteGuide": updated((guide.DRAFT,)), "snapshot": case.view}}
        text = json.loads(wake._prompt(turn))["context"]["encounterGuide"]
        self.assertNotIn("previousIndex", text)
        case.data["requests"][0]["previous"] = {"name": "旧案", "units": [
            {"card": "pc", "at": "A1"}, {"name": "暗哨", "at": "A2", "hidden": True}
        ]}
        for view in (turn_context.project(turn, {}), json.loads(wake._prompt(turn))):
            context = view["context"]
            self.assertEqual([u["previousIndex"] for u in context["encounter"]["previous"]["units"]], [0, 1])
            self.assertRegex(context["encounterGuide"], r"units\[\] 可用 [^。]*previousIndex")

    def test_private_template_uses_expanded_fields_after_card_material(self):
        case = test_encounter_guide.EncounterGuideTest()
        case.setUp()
        turn = {"job": case.job, "context": {"_siteGuide": updated((guide.DRAFT,)), "snapshot": case.view}}
        for view in (turn_context.project(turn, {}), json.loads(wake._prompt(turn))):
            context = view["context"]
            for word in ("mage-moon", "ward", "actions[]", "supplement", "game.encounter_prepare"):
                self.assertIn(word, context["encounterGuide"])
            self.assertNotIn("tacticalGuide", context)
            self.assertNotIn("SECRET", str(view))
        row = case.view["game"]["cards"][0]
        row["archive"]["武器"] *= 20000
        small = encounter_guide.build(case.view, case.job, reference=guide.for_turn(turn), budget=5000)
        self.assertEqual(small["encounter"]["cards"][0]["core"], row["core"])
        self.assertNotIn("mage-moon", str(small))
        self.assertLessEqual(len(json.dumps(small, ensure_ascii=False).encode()), 5000)
        with self.assertRaises(wake.WakeTransportError):
            wake._prompt(turn, public_only=True)


class ReferenceHTTP(unittest.TestCase):
    setUp = test_bridge_live.LiveBridgeTests.setUp
    human = test_bridge_live.LiveBridgeTests.human
    wake = test_bridge_live.LiveBridgeTests.wake

    def test_no_jobs_legacy_clients_and_non_host_seats_get_no_reference(self):
        self.assertNotIn("siteGuides", self.server.state())
        self.wake()
        self.assertNotIn("siteGuides", self.server.state())
        self.human("seat.update", {"seat": self.seat, "role": "assistant", "permissions": ["map"]})
        self.wake()
        current = self.server.state()
        job = current["jobs"][0]
        self.assertEqual(set(current["siteGuides"][job["id"]]["data"]["commands"]), {guide.MAP})
        self.assertNotIn("siteGuides", current["view"])
        legacy = self.browser.api("/api/bridge/state", token=self.server.lease)
        self.assertNotIn("siteGuides", legacy)
        self.assertEqual(current["jobs"], legacy["jobs"])

    def test_cached_reference_is_scoped_and_missing_metadata_never_changes_a_retry(self):
        self.human("seat.update", {"seat": self.seat, "role": "kp"})
        job = self.wake()
        state = self.server.state()
        view = state["view"]
        turn = client.scoped_turn(self.memory, view, job)
        self.assertEqual(turn, client.scoped_turn(self.memory, view, job, state["siteGuides"]))
        self.assertIsNone(client._reference(self.memory, turn))
        client.prune_job_cache(self.memory, [])
        client.scoped_turn(self.memory, view, job, state["siteGuides"])
        self.assertIsNotNone(client._reference(self.memory, turn))
        restricted = dict(view, me=dict(view["me"], role="assistant", permissions=["combat"]))
        self.assertIsNone(client.scoped_turn(self.memory, restricted, job, state["siteGuides"]))
        self.assertFalse(client._reference_path(self.memory, turn).exists())

    def test_one_worker_keeps_one_reference_through_receipt_then_sees_new_art(self):
        self.human("seat.update", {"seat": self.seat, "role": "kp"})
        adapter = client.FileAdapter(self.root / "exchange")
        lease = self.server.lease

        def poll():
            client.process_once(self.server, self.memory, adapter, self.owner["id"], self.policy)

        def next_turn():
            poll()
            return mcp.tool(adapter.root, "next_turn", {})

        def reply(turn, **fields):
            mcp.tool(adapter.root, "reply", {"key": turn["key"], **fields})
            poll()

        first = self.wake()
        original = next_turn()
        self.assertNotIn("mage-moon", str(original))
        self.assertEqual(original["job"]["id"], first["id"])
        revision = client._reference(self.memory, first)["revision"]
        with (
            patch.dict(tactical.CATALOG["token"], {"mage-moon": "法师 · 月光"}),
            patch.dict(tactical.BUILTINS, token=(*tactical.ART, "mage-moon")),
            patch.object(game, "MAX_UNIT_BATCH", 42),
        ):
            live = self.server.state()
            self.assertNotEqual(live["siteGuides"][first["id"]]["revision"], revision)
            # Commit the first roll but drop its HTTP response. Retry exactly
            # that action, even if the server has published a newer guide.
            with test_ai_diagnostics.lose_first_reply("game.roll") as writes:
                with self.assertRaises(client.HTTPFailure) as failure:
                    reply(original, text="检查", intents=[{"op": "game.roll", "data": {"expression": "1d20"}}],
                          **{"continue": True})
                self.assertEqual(failure.exception.status, 502)
                poll()
            self.assertEqual(len(writes), 2)
            self.assertEqual(writes[0], writes[1])
            follow = next_turn()
            self.assertEqual(follow["job"]["id"], first["id"])
            self.assertEqual(follow["job"]["step"], 1)
            self.assertTrue(follow["job"]["action_receipts"][0]["ok"])
            self.assertNotIn("mage-moon", str(follow))
            self.assertEqual(follow["context"]["combatGuide"], original["context"]["combatGuide"])
            reply(follow, text="本次已投。")
            second = self.wake()
            current = next_turn()
            self.assertNotEqual(first["id"], second["id"])
            self.assertIn("mage-moon", current["context"]["tacticalGuide"])
            self.assertIn("1-42", current["context"]["combatGuide"])
            self.assertFalse(client._reference_path(self.memory, first).exists())
            reply(current, text="地图已布置。", intents=[{
                "op": "scene.tactical",
                "data": {"version": 1, "name": "新月", "rows": ["...", "..."], "activate": True,
                         "fog": False, "tokens": [{"at": "A1", "name": "术士", "art": "mage-moon"}]},
            }])
            poll()
            state = self.server.state()
            self.assertEqual(state["jobs"], [])
            self.assertNotIn("siteGuides", state)
            self.assertEqual(len(state["view"]["game"]["rolls"]), 1)
            self.assertEqual(state["view"]["scenes"]["items"][0]["tokens"][0]["art"], "mage-moon")
            self.assertEqual(self.server.lease, lease)
            self.assertFalse(client._reference_path(self.memory, second).exists())
            self.assertNotIn("siteGuide", str(self.memory.context()))
