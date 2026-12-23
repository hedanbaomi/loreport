"""Teleportation is a separate, deliberate ruling. Regular movement is unchanged."""
import unittest

import scenes
import test_tactical
from bridge import wake_transports


class TeleportTests(unittest.TestCase):
    setUp = test_tactical.TacticalTests.setUp
    emit = test_tactical.TacticalTests.emit
    act = test_tactical.TacticalTests.act
    create = test_tactical.TacticalTests.create
    view = test_tactical.TacticalTests.view

    def board(self, *, extra=(), size=1, **overrides):
        self.pl["owner"] = "owner"
        data = dict(rows=["..#....."] * 4, tokens=[
            dict(name="甲", seat="p", at="A1", stride=3, sight=50, size=size), *extra])
        self.create(**{**data, **overrides})
        self.piece = self.view()["tokens"][0]["id"]
        self.move = {**self.map, "id": self.piece, "from": "A1", "teleportTo": "H1"}

    def request(self):
        result = self.act(self.pl, "scene.move", **self.move)
        self.assertEqual(result, dict(ok=True, to="H1", pending=True, cost=0))
        p = self.view()["proposals"][-1]
        self.assertEqual((p["travel"], len(p["path"])), ("teleport", 1))
        return dict(**self.map, id=p["id"], decision="accept_teleport")

    def test_requires_a_deliberate_ruling_and_preserves_stride(self):
        self.board()
        with self.assertRaises(ValueError):
            self.act(self.pl, "scene.move", **self.map, id=self.piece, to="H1")
        accept = self.request()
        self.assertEqual(self.view()["tokens"][0]["at"], "A1")
        self.assertNotIn("motion", self.view()["tokens"][0])
        self.assertFalse(self.view(self.other)["proposals"])
        with self.assertRaises(PermissionError):
            self.act(self.pl, "scene.approve", **accept)
        with self.assertRaises(ValueError):
            self.act(self.kp, "scene.approve", **{**accept, "decision": "accept"})
        self.act(self.kp, "scene.approve", **accept)
        for who in (self.kp, self.pl, self.other):
            token = self.view(who)["tokens"][0]
            self.assertEqual((token["at"], token["remaining"]), ("H1", 3))
            self.assertEqual(token["motion"]["travel"], "teleport")
            self.assertEqual(token["motion"]["route"], ["H1"])
        with self.assertRaises(ValueError):
            self.act(self.kp, "scene.approve", **accept)
        self.act(self.pl, "scene.move", **self.map, id=self.piece, to="G1")
        self.assertNotIn("travel", self.view()["tokens"][0]["motion"])

    def test_only_landing_explored_no_sight_or_motion_while_rejected(self):
        self.board(fog=True)
        with self.assertRaises(ValueError):
            self.request()
        self.act(self.kp, "scene.fog", **self.map, x=875, y=0, w=125, h=125, mode="reveal")
        reject = self.request()
        self.act(self.kp, "scene.approve", **{**reject, "decision": "reject"})
        self.assertNotIn("motion", self.view()["tokens"][0])
        self.act(self.kp, "scene.approve", **self.request())
        self.assertEqual(self.view(self.pl)["tactical"]["rows"][0], ".??????.")
        # An observer of only the arrival does not learn the origin.
        self.assertNotIn("motion", self.view(self.other)["tokens"][0])
        self.act(self.kp, "scene.fog", **self.map, x=0, y=0, w=125, h=125, mode="reveal")
        self.assertNotIn("motion", self.view(self.other)["tokens"][0])

    def test_hidden_occupation_is_not_a_player_oracle(self):
        self.board(extra=[dict(name="乙", at="H1", visibility=[])])
        accept = self.request()
        self.assertEqual(len(self.view(self.pl)["tokens"]), 1)
        with self.assertRaisesRegex(ValueError, "无法传送"):
            self.act(self.kp, "scene.approve", **accept)
        self.assertEqual(self.view()["tokens"][0]["at"], "A1")
        with self.assertRaises(ValueError):
            self.act(self.kp, "scene.move", **self.move)

    def test_footprints_and_input_guards(self):
        self.board(size=2, extra=[dict(name="乙", at="G2")])
        for dest in ["A1", "B1", "F1", "H1", "B99", "X", None]:
            with self.subTest(dest=dest), self.assertRaises(ValueError):
                self.act(self.pl, "scene.move", **{**self.move, "teleportTo": dest})
        for mix in [{"from": "B1"}, {"route": ["G1"]}, {"to": "B1"}, {"x": 1}, {"path": []}]:
            with self.assertRaises(ValueError):
                self.act(self.kp, "scene.move", **{**self.move, "teleportTo": "D1", **mix})
        self.act(self.kp, "scene.move", **{**self.move, "teleportTo": "D1"})
        self.assertEqual(self.view()["tokens"][0]["at"], "D1")

    def test_approval_rechecks_permissions_and_terrain(self):
        self.board()
        with self.assertRaises(PermissionError):
            self.act(self.other, "scene.move", **self.move)
        accept = self.request()
        self.pl["owner"] = "replacement"
        with self.assertRaises(ValueError):
            self.act(self.kp, "scene.approve", **accept)
        self.pl["owner"] = "owner"
        self.act(self.kp, "scene.settings", **self.map, tiles={"H1": "#"})
        with self.assertRaises(ValueError):
            self.act(self.kp, "scene.approve", **accept)
        self.assertEqual(self.view()["tokens"][0]["at"], "A1")

    def test_ai_gets_the_decision_and_position_but_not_the_animation(self):
        self.board()
        accept = self.request()
        ai = {**self.kp, "kind": "ai"}
        world = wake_transports._project_scene(scenes.project(self.room, ai), ai)
        self.assertEqual(world["proposals"][0]["travel"], "teleport")
        guide = wake_transports.tactical_instructions(dict(
            job={"channel": "ic"}, context={"snapshot": {"me": ai, "scene": world}}))
        self.assertIn("accept_teleport", guide)
        self.act(self.kp, "scene.approve", **accept)
        token = self.view(ai)["tokens"][0]
        self.assertEqual(token["at"], "H1")
        self.assertNotIn("motion", token)

    def test_free_teleport_uses_no_feature_name_allowlist_and_room_approval_wins(self):
        self.board()
        with self.assertRaises(PermissionError):
            self.act(self.pl, "scene.settings", **self.map, mapRevision=self.view()["revision"], freeTeleport=True)
        self.act(self.kp, "scene.settings", **self.map, mapRevision=self.view()["revision"], freeTeleport=True)
        self.assertTrue(self.view(self.pl)["freeTeleport"])
        accepted = self.act(self.pl, "scene.move", **self.move, appearance="shadow", source="私密原创道具")
        self.assertFalse(accepted["pending"])
        public = self.view(self.other)
        self.assertNotIn("私密原创道具", str(public))
        self.assertEqual(public["tokens"][0]["motion"]["appearance"], "shadow")
        self.room["settings"]["map_move_approval"] = True
        req = self.act(self.pl, "scene.move", **{**self.move, "from": "H1", "teleportTo": "A1"},
                       source="任意传送能力", appearance="star")
        self.assertTrue(req["pending"])
        self.assertEqual(self.view()["proposals"][0]["source"], "任意传送能力")
        self.assertNotIn("任意传送能力", str(self.view(self.other)))

    def test_dynamic_vision_rechecked_on_approval(self):
        self.board(fog=True, environment={"vision": True})
        self.act(self.kp, "scene.fog", **self.map, x=875, y=0, w=125, h=125, mode="reveal")
        accept = self.request()
        self.act(self.kp, "scene.fog", **self.map, x=875, y=0, w=125, h=125, mode="cover")
        with self.assertRaises(ValueError):
            self.act(self.kp, "scene.approve", **accept)
        self.assertFalse(self.view(self.pl)["proposals"])
        self.assertNotIn("motion", self.view(self.pl)["tokens"][0])
