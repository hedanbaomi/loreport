"""Chosen routes, approval and per-seat animation on synthetic boards."""

import unittest

import scenes


class MovementTests(unittest.TestCase):
    def setUp(self):
        self.gm = dict(id="gm", role="kp", kind="human")
        self.player = dict(id="p", role="pl", kind="human")
        self.viewer = dict(id="v", role="pl", kind="human", owner="first")
        self.ai = dict(id="ai", role="kp", kind="ai")
        self.room = dict(
            seats={s["id"]: s for s in (self.gm, self.player, self.viewer, self.ai)},
            settings={},
        )
        self.events = []

    def act(self, actor, op, **data):
        return scenes.apply(
            self.room,
            actor,
            "scene." + op,
            data,
            lambda text, **kwargs: self.events.append(text),
        )

    def create(self, rows=None, size=1, others=(), **options):
        self.act(
            self.gm,
            "tactical",
            version=1,
            name="路线",
            activate=True,
            rows=rows or ["...."] * 4,
            fog=False,
            tokens=[dict(name="甲", at="A1", seat="p", size=size), *others],
            **options,
        )
        self.board = self.room["scenes"]["items"][-1]
        self.token = self.board["tokens"][0]
        self.refs = dict(scene=self.board["id"], id=self.token["id"])

    def move(self, route, who=None):
        return self.act(
            who or self.player,
            "move",
            **self.refs,
            **{"from": self.token["at"], "route": route},
        )

    def view(self, seat, **options):
        return scenes.project(self.room, seat, **options)["items"][-1]["tokens"][0]

    def approve(self):
        return self.act(
            self.gm,
            "approve",
            scene=self.board["id"],
            id=self.board["proposals"][0]["id"],
            decision="accept",
        )

    def test_cost_and_real_steps(self):
        self.create(rows=[".~..", "...."])
        self.assertEqual(
            self.move(["b1", "C1"]), dict(ok=True, to="C1", cost=3, pending=False)
        )
        motion = self.view(self.viewer)["motion"]
        self.assertEqual(
            motion, {"id": motion["id"], "from": "A1", "route": ["B1", "C1"]}
        )
        self.assertEqual(self.act(self.player, "move", **self.refs, to="A1")["cost"], 2)
        new = self.view(self.player)["motion"]
        self.assertNotEqual(new["id"], motion["id"])
        self.assertEqual(new["route"], ["B2", "A1"])
        self.assertNotIn("motion", self.token)
        self.assertNotIn("B2", str(self.events))

    def test_proposals_recheck_exact_detour_and_cost(self):
        self.create(diagonal=False)
        self.room["settings"]["map_move_approval"] = True
        route = ["A2", "B2", "B1"]
        self.assertTrue(self.move(route)["pending"])
        for tile in ("#", "~"):
            self.act(self.gm, "settings", scene=self.board["id"], tiles={"B2": tile})
            with self.assertRaises(ValueError):
                self.approve()
            self.assertNotIn("motion", self.view(self.player))
        self.act(self.gm, "settings", scene=self.board["id"], tiles={"B2": "."})
        self.approve()
        self.assertEqual(self.view(self.viewer)["motion"]["route"], route)

    def test_old_request_after_return_or_controller_change(self):
        self.create()
        self.room["settings"]["map_move_approval"] = True
        self.move(["B1"])
        self.move(["A2"], self.gm)
        self.move(["A1"], self.gm)
        with self.assertRaises(ValueError):
            self.approve()
        self.act(self.gm, "token", **self.refs, seat="v")
        self.assertEqual(self.board["proposals"], [])
        self.assertNotIn("motion", self.view(self.viewer))
        with self.assertRaises(PermissionError):
            self.move(["B1"])

    def test_invalid_requests_never_move(self):
        self.create(diagonal=False)
        spec = {"from": "A1", "route": ["B1"]}
        for data in [
            {"route": ["B1"]},
            {"to": "B1", "from": "B2"},
            {**spec, "from": "B2"},
            *[{**spec, k: None} for k in ("to", "path", "x", "y")],
            *[
                {**spec, "route": r}
                for r in (
                    [],
                    "B1",
                    [None],
                    ["B2"],
                    ["C1"],
                    ["B1", "B1"],
                    ["B1", "C1", "D1", "E1"],
                    ["B1", "A1"] * 50 + ["B1"],
                )
            ],
        ]:
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.act(self.player, "move", **self.refs, **data)
        self.assertEqual(self.token["at"], "A1")
        self.assertNotIn("motion", self.view(self.gm))

    def test_corner_footprint_fog_and_secret_blocker(self):
        for kwargs, route in [
            (dict(rows=[".#", ".."]), ["B2"]),
            (dict(size=2, rows=["....", "..#.", "...."]), ["B1"]),
            (dict(others=[dict(name="乙", at="B1", visibility=[])]), ["B2"]),
            (dict(others=[dict(name="乙", at="B1")]), ["B1"]),
            ({}, ["B1"]),
        ]:
            self.create(**kwargs)
            self.board["fog"] = not kwargs
            with self.assertRaisesRegex(
                ValueError, "^无法到达目标格，请检查可见区域、地形和占格$"
            ):
                self.move(route)

    def test_motion_requires_both_original_and_present_sight(self):
        self.create()
        self.board.update(
            fog=True,
            reveals=[dict(x=0, y=0, w=1000, h=1000)],
            covers=[dict(x=300, y=0, w=150, h=250)],
        )
        self.move(["B1", "C1"], self.gm)
        self.board["covers"].clear()
        self.assertNotIn("motion", self.view(self.viewer))
        self.assertIn("motion", self.view(self.gm))
        self.move(["B1", "A1"])
        self.assertIn("motion", self.view(self.viewer))
        self.assertNotIn("motion", self.view(self.viewer, include_motion=False))
        self.assertNotIn("motion", self.view(self.ai))
        self.assertNotIn("motion", self.view(dict(self.viewer, owner="new")))
        late = dict(self.viewer, id="late")
        self.room["seats"]["late"] = late
        self.assertNotIn("motion", self.view(late))
        self.board["covers"].append(dict(x=300, y=0, w=150, h=250))
        self.assertNotIn("motion", self.view(self.viewer))

    def test_chosen_route_respects_control_and_zones(self):
        self.create()
        active = dict(
            scene=self.board["id"],
            bindings={self.token["id"]: dict(card="c", unit="u")},
            zones=[dict(cells=["B1"])],
            effects=[dict(name="网", type="immobile", target="c")],
        )
        self.room["game"] = dict(
            mode="combat",
            current="u",
            encounters=dict(active=active),
            initiative=[dict(id="u", seat="p")],
        )
        with self.assertRaisesRegex(ValueError, "控制"):
            self.move(["B1", "C1"])
        active["effects"].clear()
        with self.assertRaisesRegex(ValueError, "持续区域"):
            self.move(["B1", "C1"])
        self.room["settings"]["map_move_approval"] = True
        self.assertEqual(self.move(["B1"])["cost"], 2)
        self.assertEqual(self.room["game"]["current"], "u")
