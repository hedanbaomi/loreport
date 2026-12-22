"""Offline public art metadata and typed token references."""

from pathlib import Path
from urllib.parse import urlsplit
import json
import unittest

import server
import tactical
import test_tactical as maps


class MonsterArt(unittest.TestCase):
    setUp = maps.TacticalTests.setUp
    act = maps.TacticalTests.act
    create = maps.TacticalTests.create
    emit = maps.TacticalTests.emit
    view = maps.TacticalTests.view

    def test_catalog_names_sources_and_image_origins(self):
        root = Path(__file__).resolve().parents[1]
        catalog = json.loads((root / "web/v3/media/monsters.json").read_text("utf8"))
        schema = json.loads((root / "docs/tactical-map.schema.json").read_text("utf8"))
        self.assertEqual(
            set(schema["$defs"]["monsterArt"]["enum"]), tactical.MONSTER_IDS
        )
        self.assertEqual(len(tactical.MONSTER_IDS), len(catalog["monsters"]))
        self.assertFalse(any(r.startswith("room:") for r in tactical.MONSTER_IDS))
        for r in catalog["monsters"]:
            with self.subTest(id=r["id"]):
                self.assertRegex(r["id"], r"^monster:[a-z][a-z0-9-]*$")
                meta = {**catalog["groups"].get(r.get("group"), {}), **r}
                self.assertTrue(meta["author"] and meta["license"])
                self.assertTrue(meta["source"].startswith("https://"))
                self.assertTrue(r["games"] and set(r["games"]) <= {"dnd", "coc"})
                self.assertTrue(
                    r["url"].startswith(tuple(server._MONSTER_IMAGES.split()))
                )
                url = urlsplit(r["url"])
                self.assertFalse(url.query or url.fragment or ".." in url.path)
                self.assertRegex(url.path, r"\.(?:webp|jpg|png)$")
                for name in [r["name"], r["en"], *r["aliases"]]:
                    self.assertEqual(tactical.default_art(name), r["id"])
                    self.assertEqual(tactical.default_art(name + " 2"), r["id"])

    def test_default_and_explicit_art_for_unbound_and_initiative_units(self):
        self.act(self.kp, "game.unit", id="a", name="熊地精甲", score=18)
        self.create(
            tokens=[
                dict(initiative="a", at="A1", side="hostile"),
                dict(name="Bugbear #2", at="B2"),
                dict(name="熊地精C", at="C3", art="mage"),
                dict(name="深潜者", at="D4", side="party", seat=self.pl["id"]),
                dict(name="守卫", at="D1", art="monster:deep-one"),
                dict(name="亡灵之塔", at="A3"),
            ]
        )
        view = self.view(self.pl)
        arts = {x["at"]: x["art"] for x in view["tokens"]}
        self.assertEqual(
            arts,
            dict(
                A1="monster:bugbear",
                B2="monster:bugbear",
                C3="mage",
                D4="pin",
                D1="monster:deep-one",
                A3="pin",
            ),
        )
        self.assertNotIn("https://", json.dumps(view))

    def test_catalog_has_no_arbitrary_urls_or_cross_category_references(self):
        for art in (
            "monster:not-listed",
            "https://example.org/image.png",
            "room:abc",
            "monster:../bogus",
        ):
            with self.assertRaises(ValueError):
                self.create(tokens=[dict(at="A1", name="图", art=art)])
        for category in ("background", "terrain"):
            with self.assertRaises(ValueError):
                tactical.artwork("monster:bugbear", category, {})
        self.assertEqual(tactical.default_art("熊地精研究员"), "pin")

    def test_only_game_page_allows_curated_remote_images(self):
        for enabled in (False, True):
            headers = dict(
                server.response(200, b"", "text/html", public_art=enabled).headers
            )
            csp = headers["Content-Security-Policy"]
            self.assertEqual(headers["Referrer-Policy"], "no-referrer")
            self.assertEqual("https://cdn.jsdelivr.net/" in csp, enabled)
            self.assertEqual("https://upload.wikimedia.org/" in csp, enabled)
            self.assertNotIn("unsafe-eval", csp)
            self.assertIn("script-src 'self';", csp)
