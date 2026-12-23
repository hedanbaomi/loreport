"""No real accounts or providers. Test the published views as well as the stored rules."""
import copy
import io
import json
import unittest
from urllib.error import HTTPError

from PIL import Image

import scenes
import tactical
import test_tactical
import test_tactical_assets
from bridge import wake_transports
from storage import uid


ENV = dict(vision=True, doors=[dict(at="C2", open=False)], lights=[dict(at="E2", radius=3, on=True)])
ROWS = ["..#...", "......", "..#..."]


class EnvironmentTests(unittest.TestCase):
    setUp = test_tactical.TacticalTests.setUp
    emit = test_tactical.TacticalTests.emit
    act = test_tactical.TacticalTests.act
    create = test_tactical.TacticalTests.create
    view = test_tactical.TacticalTests.view

    def settings(self, **data):
        return self.act(self.kp, "scene.settings", **self.map, **data)

    def test_private_memory_stores_no_later_edits_or_objects(self):
        sid = self.create(rows=ROWS, fog=True, environment=ENV, tokens=[
            dict(at="A2", name="甲", seat="p", sight=1000),
            dict(at="F2", name="乙", seat="q", sight=1000),
            dict(at="D2", name="密探", visibility=[]),
        ])
        left, right = self.view(self.pl), self.view(self.other)
        self.assertEqual(left["tactical"]["rows"][1], "..#???")
        self.assertEqual(right["tactical"]["rows"][1], "??#...")
        self.assertFalse(left["tactical"]["environment"]["lights"])
        self.assertEqual(len(right["tactical"]["environment"]["lights"]), 1)
        self.assertEqual([t["name"] for t in left["tokens"]], ["甲"])
        self.assertEqual(len(self.view()["tokens"]), 3)
        self.settings(door=dict(at="C2", open=True))
        self.assertEqual([t["name"] for t in self.view(self.pl)["tokens"]], ["甲", "乙"])
        self.settings(door=dict(at="C2", open=False))
        self.settings(terrain=dict(at="D2", name="密室陷阱", kind="hazard", art="trap"))
        board = self.view(self.pl)["tactical"]
        self.assertEqual(board["memory"][1][3], ".")
        self.assertNotIn("密室", json.dumps(board, ensure_ascii=False))
        self.assertEqual(board["rows"][1][3], "?")
        self.assertNotIn("trap", str(board))
        image = Image.open(io.BytesIO(scenes.image(self.room, self.pl, sid)))
        self.assertEqual(image.getpixel((750, 250)), (18, 21, 28))
        self.act(self.kp, "scene.fog", scene=sid, mode="cover", x=501, y=170, w=164, h=160)
        self.assertEqual(self.view(self.pl)["tactical"]["memory"][1][3], "?")
        self.act(self.kp, "scene.fog_reset", scene=sid, seat="p")
        self.assertEqual(set("".join(self.view(self.pl)["tactical"]["memory"])), {"?"})
        self.assertIn(".", "".join(self.view(self.other)["tactical"]["memory"]))

    def test_darkness_windows_reveal_and_corner(self):
        self.create(rows=ROWS, fog=True, environment={**ENV, "doors": [], "windows": ["C2"], "dark": True},
                    tokens=[dict(at="A2", seat="p", name="灯", sight=1000)])
        self.assertEqual(self.view(self.pl)["tactical"]["rows"][1], "..+...")
        with self.assertRaises(ValueError):
            self.act(self.pl, "scene.move", **self.map, id=self.view()["tokens"][0]["id"], to="D2")
        self.settings(light=dict(at="E2", on=False))
        self.assertEqual(self.view(self.pl)["tactical"]["rows"][1], "..????")
        self.act(self.kp, "scene.fog", **self.map, mode="reveal", x=840, y=170, w=159, h=149)
        self.assertEqual(self.view(self.pl)["tactical"]["rows"][1], "..???.")
        self.create(rows=[".#.", "#..", "..."], fog=True, environment={"vision": True},
                    tokens=[dict(at="A1", seat="p", name="角", sight=1000)])
        self.assertEqual(self.view(self.pl)["tactical"]["rows"], [".#?", "#??", "???"])

    def test_atomic_validation_permissions_and_legacy(self):
        self.create(rows=ROWS, environment=ENV, tokens=[dict(at="A2", seat="p", name="甲")])
        baseline = copy.deepcopy(self.room)
        with self.assertRaises(PermissionError):
            self.act(self.pl, "scene.settings", **self.map, door=dict(at="C2", open=True))
        for patch in [
            dict(environment={"doors": [{"at": "A2"}]}), dict(environment={"doors": [{"at": "X1"}]}),
            dict(environment={"windows": ["c2", "C2"]}), dict(environment={"lights": [{"at": "A1", "radius": True}]}),
            dict(environment={"vision": 1}), dict(door={"at": "C2", "open": 1}),
            dict(tiles={"E2": "#"}), dict(light={"at": "E2", "on": False}, mapRevision=1000),
        ]:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                self.settings(**patch)
            self.assertEqual(self.room, baseline)
        self.create(tokens=[dict(at="A1", name="旧图", seat="p")])
        self.assertNotIn("environment", self.view(self.pl)["tactical"])
        result = self.act(self.pl, "scene.move", **self.map, id=self.view()["tokens"][0]["id"], x=375, y=125)
        self.assertEqual(result["to"], "B1")

    def test_editor_preserves_terrain_beneath_barriers(self):
        self.create(rows=[".~T", "..."], legend={"T": dict(kind="hazard", name="火星", art="ashes")},
                    environment=dict(doors=[dict(at="B1")], windows=["C1"]))
        self.assertEqual(self.view()["editTiles"], {"B1": "~", "C1": "T"})
        self.assertIn("T", self.view()["tactical"]["legend"])
        self.assertNotIn("editTiles", self.view(self.pl))
        self.assertEqual(self.view(self.pl)["tactical"]["legend"], {})
        self.assertEqual(self.view(self.pl)["tactical"]["rows"][0], ".#+")
        self.settings(door={"at": "B1", "open": True})
        self.assertEqual(self.view(self.pl)["tactical"]["rows"][0], ".~+")
        self.assertEqual(self.view()["editTiles"], {"C1": "T"})

    def test_36_grid_roundtrip_move_and_edit(self):
        for y in range(36):
            for x in range(36):
                self.assertEqual(tactical.parse(tactical.label((x, y)).lower()), (x, y))
        for invalid in ["AK1", "A37", "BA1", "Z0", "AA01", "A1A"]:
            with self.assertRaises(ValueError):
                tactical.parse(invalid)
        self.create(rows=["." * 36] * 36, environment=dict(
            vision=True, doors=[dict(at="aa36", open=True)], lights=[dict(at="AJ36", radius=36)]),
            tokens=[dict(at="Z36", seat="p", sight=1000, name="斥候")])
        hero, = self.view(self.pl)["tokens"]
        self.assertEqual(self.view()["tactical"]["environment"]["doors"][0]["at"], "AA36")
        route = ["A" + c + "36" for c in "ABCDEFGHIJ"]
        result = self.act(self.pl, "scene.move", **self.map, id=hero["id"],
                          **{"from": "Z36", "route": route})
        self.assertEqual(result["cost"], 10)
        self.assertEqual(self.view(self.pl)["tokens"][0]["at"], "AJ36")
        self.act(self.pl, "scene.move", **self.map, id=hero["id"], to="Z36")
        self.assertEqual(self.view(self.pl)["tokens"][0]["motion"]["route"], [*reversed(route[:-1]), "Z36"])
        self.settings(tiles={tactical.label((x, y)): "." for x in range(36) for y in range(36)})
        self.settings(tiles={"ai36": "~"})
        self.assertEqual(self.view()["tactical"]["rows"][35][-2], "~")
        with self.assertRaises(ValueError):
            self.create(rows=["." * 37] * 36)
        with self.assertRaises(ValueError):
            self.act(self.kp, "scene.token", **self.map, name="界外", x=1000, y=0)

    def test_bridge_budget_keeps_rows_and_piece_first(self):
        self.create(rows=["." * 24] * 24, environment=ENV, tokens=[dict(at="A1", name="乙", seat="p")])
        maps = scenes.project(self.room, self.pl)
        maps["items"][0]["marks"] = [{"text": "线" * 100}] * 40
        for size in (2000, 6000):
            result = wake_transports._project_scene(maps, self.pl, budget=size)
            self.assertLessEqual(len(wake_transports._encode(result)), size)
            self.assertEqual(result["tokens"][0]["at"], "A1")
            self.assertEqual(result["tactical"]["rows"][1][2], "#")
            self.assertIn("environment", result["tactical"])

    def test_shared_helper_intersects_env_per_cell(self):
        import helpers

        self.create(rows=ROWS, environment=ENV, fog=True, tokens=[
            dict(at="A2", name="甲", seat="p", sight=1000),
            dict(at="F2", name="乙", seat="q", sight=1000)])
        shared = helpers._shared_scenes(self.room, self.pl, scenes.project(self.room, self.other))
        board = shared["items"][0]["tactical"]
        self.assertEqual(board["rows"][1], "??#???")
        self.assertEqual(board["environment"]["lights"], [])
        self.assertEqual(board["environment"]["doors"], ENV["doors"])
        self.assertEqual(board["lit"][1], "001000")
        self.assertEqual(board["memory"][1], "??????")

    def test_ray_reverses_and_never_looks_through_a_sealed_corner(self):
        for x in range(-4, 5):
            for y in range(-4, 5):
                self.assertEqual(set(tactical._ray(x, y)),
                                 {(x+i, y+j) for i, j in tactical._ray(-x, -y)})


class AlignedTests(unittest.TestCase):
    setUp = test_tactical_assets.TacticalAssetTests.setUp
    upload = test_tactical_assets.TacticalAssetTests.upload
    read_image = test_tactical_assets.TacticalAssetTests.read_image
    create = test_tactical_assets.TacticalAssetTests.create

    def test_subpixel_cells_do_not_disclose_mixed_pixels(self):
        import tactical_assets

        raw = io.BytesIO()
        Image.new("RGB", (8, 8), "white").save(raw, "PNG")
        for extent in (1, 4, 5, 36):
            rows = ["." * extent + "?" * (36 - extent)] * extent + ["?" * 36] * (36 - extent)
            data, _ = tactical_assets._masked_background(raw.getvalue(), dict(aligned=True, rows=rows, legend={}))
            with Image.open(io.BytesIO(data)) as image:
                for x in range(8):
                    for y in range(8):
                        allowed = (max(x, y) + 1) * 36 <= extent * 8
                        self.assertEqual(image.getpixel((x, y)), (255, 255, 255) if allowed else (13, 23, 30))

    def test_aligned_image_and_original_authorization(self):
        asset = self.upload(self.kp, "background")
        sid = self.create(theme=asset, aligned=True, fog=True, rows=ROWS, environment=ENV,
                          tokens=[dict(at="A2", seat=self.view(self.pl)["me"]["id"], name="甲", sight=1000)])
        path = self.path + "/tactical-backgrounds/" + sid
        closed = self.read_image(self.pl, path)
        self.assertGreater(min(closed.getpixel((8, 48))), 225)
        self.assertLess(max(closed.getpixel((72, 48))), 50)
        self.assertLess(max(self.read_image(self.other, path).getpixel((8, 48))), 50)
        self.kp.action(self.room, "scene.settings", dict(scene=sid, door=dict(at="C2", open=True)))
        self.assertGreater(min(self.read_image(self.pl, path).getpixel((72, 48))), 225)
        with self.assertRaises(HTTPError):
            self.pl.api(self.path + "/tactical-assets/" + asset[5:])


class MixedRoomTests(unittest.TestCase):
    setUp = test_tactical.TacticalBridgeTests.setUp

    def test_live_seats_approval_retry_reaction_lease_and_reload(self):
        from test_auto_host import player

        site = self.site
        url = "/api/rooms/" + site.rid
        guest = player(site.user, site.rid)
        human = guest.api(url)["me"]["id"]
        bot = site.seat("巡夜人")
        lease = site.connect(bot)
        site.act("game.unit", id="scout", name="探路者", score=20, seat=human)
        site.act("game.unit", id="guard", name="巡夜人", score=10, seat=bot["seat"])
        site.act("game.unit", id="secret", name="主持暗哨", score=1, hidden=True)
        site.act("room.settings", map_move_approval=True)
        sid = site.act("scene.tactical", version=1, name="测试", rows=ROWS, fog=True, environment=ENV, tokens=[
            dict(at="A2", initiative="scout", sight=1000, stride=5),
            dict(at="F2", initiative="guard", sight=1000),
            dict(at="B1", initiative="secret"),
        ])["id"]
        site.act("game.mode", mode="combat")
        site.act("game.next")

        def ai():
            return site.user.api("/api/bridge/state", token=lease)["view"]

        def board(client):
            return client.api(url)["scenes"]["items"][0]

        def compact():
            view = ai()
            return wake_transports._project_scene(view["scenes"], view["me"])

        self.assertEqual(compact()["tactical"]["rows"][1], "??#...")
        self.assertEqual(board(guest)["tactical"]["rows"][1], "..#???")
        self.assertEqual(len(board(site.user)["tokens"]), 3)
        request = uid()
        data = dict(scene=sid, door=dict(at="C2", open=True), mapRevision=board(site.user)["revision"])
        for _ in range(2):
            site.user.action(site.rid, "scene.settings", data, request)
        self.assertEqual(board(site.user)["revision"], data["mapRevision"] + 1)
        self.assertEqual(compact()["tactical"]["rows"][1], board(guest)["tactical"]["rows"][1])
        self.assertNotIn("主持暗哨", json.dumps(ai(), ensure_ascii=False))
        self.assertNotIn("主持暗哨", json.dumps(guest.api(url), ensure_ascii=False))
        self.assertEqual([t["at"] for t in compact()["tokens"]], ["A2", "F2"])
        actor = board(guest)["tokens"][0]
        move = dict(scene=sid, id=actor["id"], to="D2")
        key = uid()
        for _ in range(2):
            self.assertTrue(guest.action(site.rid, "scene.move", move, key)["pending"])
        proposal, = board(site.user)["proposals"]
        self.assertEqual(board(guest)["tokens"][0]["remaining"], 5)
        site.act("scene.settings", scene=sid, door=dict(at="C2", open=False))
        approval = dict(scene=sid, id=proposal["id"], decision="accept")
        with self.assertRaises(HTTPError):
            site.act("scene.approve", **approval)
        self.assertEqual(board(guest)["tokens"][0]["at"], "A2")
        site.act("scene.settings", scene=sid, door=dict(at="C2", open=True))
        key = uid()
        for _ in range(2):
            site.user.action(site.rid, "scene.approve", approval, key)
        for scene in (board(guest), board(site.user), compact()):
            token = next(t for t in scene["tokens"] if t["id"] == actor["id"])
            self.assertEqual((token["at"], token["remaining"]), ("D2", 2))
        site.act("game.reaction", seat=human, reason="应对")
        guest.action(site.rid, "game.end_turn", {})
        self.assertEqual(board(guest)["tokens"][0]["remaining"], 2)
        cue = dict(scene=sid, actor=actor["id"], mode="area", to="F2", radius=2, shape="circle")
        key = uid()
        for _ in range(2):
            guest.action(site.rid, "game.roll", dict(expression="1d6", tactical=cue), key)
        self.assertEqual(len(guest.api(url)["game"]["rolls"]), 1)
        effect, = board(guest)["effects"]
        self.assertEqual(effect["shape"], "circle")
        site.act("game.next")
        self.assertEqual(board(guest)["tokens"][0]["remaining"], 5)
        lease = site.connect(bot)
        self.assertEqual(compact()["current"], board(guest)["current"])
        reach = compact()["tactical"]["reach"]
        self.assertEqual(reach["actor"], compact()["current"])
        self.assertEqual(reach["rows"][1], "....+.")
        self.assertEqual(compact()["distances"], [[actor["id"], 2.0]])
        self.assertEqual(compact()["tactical"]["rows"][1], board(guest)["tactical"]["rows"][1])


class TemplateTests(unittest.TestCase):
    def test_template_carries_environment_sight_and_stride(self):
        import test_encounters

        case = test_encounters.Encounters()
        self.addCleanup(case.doCleanups)
        case.setUp()
        case.cmd["map"].update(fog=True, environment=ENV)
        case.cmd["units"][0].update(sight=800, stride=6)
        case.start()
        scene, = case.view(case.pl)["scenes"]["items"]
        self.assertEqual(scene["tactical"]["rows"][1], "..#??")
        hero, = scene["tokens"]
        self.assertEqual((hero["sight"], hero["remaining"]), (800, 6))
        case.human("scene.settings", {"scene": scene["id"], "door": {"at": "C2", "open": True}})
        self.assertEqual(len(case.view(case.pl)["scenes"]["items"][0]["tokens"]), 2)
