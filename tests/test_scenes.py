import base64
import io
import unittest

from PIL import Image
import scenes


class ScenesTest(unittest.TestCase):
    def setUp(self):
        self.kp = {"id": "gm", "role": "kp", "kind": "human"}
        self.a = {"id": "a", "role": "pl", "kind": "human"}
        self.b = {"id": "b", "role": "pl", "kind": "human"}
        self.room = {
            "seats": {s["id"]: s for s in (self.kp, self.a, self.b)},
            "settings": {},
        }
        self.events = []

    def act(self, who, action, **kw):
        return scenes.apply(
            self.room,
            who,
            "scene." + action,
            kw,
            lambda text, audience=None: self.events.append((text, audience)),
        )

    def create(self, kind="map", **kw):
        return self.act(self.kp, "create", kind=kind, name="test", **kw)["id"]

    def projected(self, who):
        return scenes.project(self.room, who)["items"][0]

    def test_fog_actually_masks_pixels_and_hidden_entities(self):
        sid = self.create()
        image = Image.new("RGB", (100, 100), "white")
        out = io.BytesIO()
        image.save(out, "PNG")
        self.act(
            self.kp,
            "settings",
            scene=sid,
            image=base64.b64encode(out.getvalue()).decode(),
        )
        self.act(self.kp, "fog", scene=sid, mode="reveal", x=100, y=100, w=300, h=300)
        self.act(self.kp, "mark", scene=sid, x=200, y=200, text="secret", kind="secret")
        self.act(self.kp, "token", scene=sid, name="hidden enemy", x=800, y=800)
        projection = self.projected(self.a)
        self.assertNotIn("image", projection)
        self.assertEqual(projection["marks"], [])
        self.assertEqual(projection["tokens"], [])
        pixels = Image.open(io.BytesIO(scenes.image(self.room, self.a, sid)))
        self.assertEqual(pixels.getpixel((25, 25)), (255, 255, 255))
        self.assertEqual(pixels.getpixel((80, 80)), (18, 21, 28))
        self.assertEqual(
            Image.open(io.BytesIO(scenes.image(self.room, self.kp, sid))).getpixel(
                (80, 80)
            ),
            (255, 255, 255),
        )
        rev = projection["revision"]
        self.act(self.kp, "fog", scene=sid, mode="cover", x=700, y=700, w=100, h=100)
        self.assertGreater(self.projected(self.a)["revision"], rev)

    def test_sight_exploration_is_per_seat_and_manual_cover_wins(self):
        sid = self.create()
        self.act(
            self.kp, "token", scene=sid, name="A", seat="a", x=500, y=500, sight=100
        )
        token = self.room["scenes"]["items"][0]["tokens"][0]
        self.act(self.a, "move", scene=sid, id=token["id"], x=800, y=800)
        self.assertTrue(
            scenes._revealed(self.room["scenes"]["items"][0], self.a, 500, 500)
        )
        self.assertFalse(
            scenes._revealed(self.room["scenes"]["items"][0], self.b, 500, 500)
        )
        self.act(self.kp, "fog", scene=sid, mode="cover", x=450, y=450, w=100, h=100)
        self.assertFalse(
            scenes._revealed(self.room["scenes"]["items"][0], self.a, 500, 500)
        )
        pixels = Image.open(io.BytesIO(scenes.image(self.room, self.a, sid)))
        self.assertEqual(pixels.getpixel((500, 500)), (18, 21, 28))
        self.act(self.kp, "fog", scene=sid, mode="reveal", x=475, y=475, w=50, h=50)
        self.assertTrue(
            scenes._revealed(self.room["scenes"]["items"][0], self.a, 500, 500)
        )

    def test_move_approval_and_authorization(self):
        sid = self.create()
        self.room["settings"]["map_move_approval"] = True
        self.act(
            self.kp, "token", scene=sid, name="A", seat="a", x=200, y=200, sight=30
        )
        token = self.room["scenes"]["items"][0]["tokens"][0]
        with self.assertRaises(PermissionError):
            self.act(self.b, "move", scene=sid, id=token["id"], x=400, y=400)
        self.act(self.a, "move", scene=sid, id=token["id"], x=400, y=400)
        self.assertEqual((token["x"], token["y"]), (200, 200))
        self.assertEqual(self.projected(self.b)["proposals"], [])
        proposal = self.projected(self.kp)["proposals"][0]
        self.act(self.kp, "approve", scene=sid, id=proposal["id"], decision="accept")
        self.assertEqual((token["x"], token["y"]), (400, 400))
        self.assertTrue(
            scenes._revealed(self.room["scenes"]["items"][0], self.a, 400, 400)
        )
        self.assertTrue(
            scenes._revealed(self.room["scenes"]["items"][0], self.a, 300, 300)
        )

    def test_ai_local_image_and_invalid_image(self):
        sid = self.create()
        self.act(
            self.kp, "token", scene=sid, name="A", seat="a", x=500, y=500, sight=100
        )
        ai = {**self.a, "kind": "ai"}
        im = Image.open(io.BytesIO(scenes.image(self.room, ai, sid)))
        self.assertLess(im.width, 1000)
        self.assertLess(im.height, 1000)
        with self.assertRaises(ValueError):
            self.act(self.kp, "settings", scene=sid, image="not an image")

    def test_approved_path_cannot_start_from_a_stale_position(self):
        sid = self.create()
        self.room["settings"]["map_move_approval"] = True
        self.act(
            self.kp, "token", scene=sid, name="A", seat="a", x=200, y=200, sight=30
        )
        token = self.projected(self.a)["tokens"][0]
        self.act(self.a, "move", scene=sid, id=token["id"], x=400, y=400)
        proposal = self.projected(self.kp)["proposals"][0]
        self.act(self.kp, "move", scene=sid, id=token["id"], x=300, y=300)
        with self.assertRaises(ValueError):
            self.act(
                self.kp, "approve", scene=sid, id=proposal["id"], decision="accept"
            )
        self.assertEqual(self.projected(self.a)["tokens"][0]["x"], 300)
        self.act(self.kp, "approve", scene=sid, id=proposal["id"], decision="reject")
        self.assertEqual(self.projected(self.a)["proposals"], [])

    def test_board_visibility_edges_and_links(self):
        sid = self.create("board")
        target = self.create("map", visibility=["a"])
        self.act(
            self.kp,
            "node",
            scene=sid,
            kind="clue",
            title="public",
            visibility="all",
            link=target,
        )
        self.act(
            self.kp, "node", scene=sid, kind="clue", title="private", visibility=["a"]
        )
        board = self.room["scenes"]["items"][0]
        a, b = board["nodes"]
        self.act(
            self.kp,
            "edge",
            scene=sid,
            **{"from": a["id"], "to": b["id"], "text": "relation", "visibility": "all"},
        )
        self.assertEqual(len(self.projected(self.a)["edges"]), 1)
        self.assertEqual(self.projected(self.b)["edges"], [])
        self.assertIsNone(self.projected(self.b)["nodes"][0]["link"])
        self.act(self.a, "node", scene=sid, kind="note", title="idea")
        self.assertNotIn("idea", [n["title"] for n in self.projected(self.b)["nodes"]])
        with self.assertRaises(PermissionError):
            self.act(self.b, "node", scene=sid, id=b["id"], title="tamper")
        with self.assertRaises(ValueError):
            self.act(self.b, "edge", scene=sid, **{"from": a["id"], "to": b["id"]})

    def test_visibility_and_hidden_initiative(self):
        sid = self.create()
        self.act(
            self.kp, "token", scene=sid, name="A", seat="a", x=500, y=500, sight=200
        )
        self.room["game"] = {
            "mode": "combat",
            "current": "turn-a",
            "initiative": [{"id": "turn-a", "seat": "a", "hidden": False}],
        }
        token = self.room["scenes"]["items"][0]["tokens"][0]
        self.assertEqual(self.projected(self.a)["current"], token["id"])
        self.room["game"]["initiative"][0]["hidden"] = True
        self.assertIsNone(self.projected(self.a)["current"])
        with self.assertRaises(PermissionError):
            self.act(self.a, "settings", scene=sid, fog=False)

    def test_linked_npc_inherits_hidden_initiative_visibility(self):
        sid = self.create()
        self.act(self.kp, "settings", scene=sid, fog=False)
        unit = {"id": "npc-turn", "seat": None, "hidden": False}
        self.room["game"] = {
            "mode": "combat",
            "current": unit["id"],
            "initiative": [unit],
        }
        self.act(self.kp, "token", scene=sid, name="NPC", initiative=unit["id"])
        token = self.projected(self.a)["tokens"][0]
        self.assertEqual(self.projected(self.a)["current"], token["id"])

        unit["hidden"] = True
        self.assertEqual(self.projected(self.a)["tokens"], [])
        self.assertIsNone(self.projected(self.a)["current"])
        map_assistant = {"id": "helper", "role": "assistant", "permissions": ["map"]}
        self.assertEqual(self.projected(map_assistant)["tokens"], [])
        with self.assertRaises(PermissionError):
            self.act(map_assistant, "move", scene=sid, id=token["id"], x=100, y=100)
        self.assertEqual(self.projected(self.kp)["current"], token["id"])
        unit["hidden"] = False
        self.assertEqual(self.projected(self.a)["current"], token["id"])

    def test_drawings_are_rasterized_before_fog(self):
        sid = self.create()
        path = [{"x": 100, "y": 250}, {"x": 900, "y": 250}]
        self.act(self.kp, "fog", scene=sid, mode="reveal", x=100, y=100, w=300, h=300)
        self.act(self.kp, "draw", scene=sid, path=path)
        view = self.projected(self.a)
        self.assertNotIn("strokes", view)
        self.assertNotIn("can_undo_draw", view)
        pixels = Image.open(io.BytesIO(scenes.image(self.room, self.a, sid)))
        self.assertEqual(pixels.getpixel((250, 250)), (189, 73, 64))
        self.assertEqual(pixels.getpixel((800, 250)), (18, 21, 28))
        self.act(self.kp, "undo_draw", scene=sid)
        pixels = Image.open(io.BytesIO(scenes.image(self.room, self.a, sid)))
        self.assertEqual(pixels.getpixel((250, 250)), (238, 233, 220))

    def test_formalized_edge_cannot_be_edited_by_original_proposer(self):
        sid = self.create("board")
        for title in ("place", "clue"):
            self.act(self.kp, "node", scene=sid, kind="clue", title=title)
        a, b = self.projected(self.a)["nodes"]
        self.act(self.a, "edge", scene=sid, **{"from": a["id"], "to": b["id"]})
        edge = self.projected(self.a)["edges"][0]
        self.assertTrue(edge["proposed"])
        self.assertEqual(self.projected(self.b)["edges"], [])
        self.act(self.kp, "edge", scene=sid, id=edge["id"], visibility="all")
        self.assertFalse(self.projected(self.b)["edges"][0]["proposed"])
        with self.assertRaises(PermissionError):
            self.act(self.a, "edge", scene=sid, id=edge["id"], text="unauthorized edit")
        with self.assertRaises(PermissionError):
            self.act(self.a, "remove", scene=sid, collection="edges", id=edge["id"])


if __name__ == "__main__":
    unittest.main()
