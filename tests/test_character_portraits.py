"""Room-local character art with current visibility and ownership checks."""

import json
import unittest

import test_tactical_assets as art
import tactical_assets


class Portraits(unittest.TestCase):
    fixture = art.TacticalAssetTests
    setUp = fixture.setUp
    upload = fixture.upload
    create = fixture.create
    rejected = fixture.rejected
    read_image = fixture.read_image
    raw = fixture.raw

    def bind(self, user, card, ref):
        user.action(self.room, "game.card_portrait", {"card": card, "art": ref})

    def test_owner_projection_reset_and_delete(self):
        sid = self.view(self.pl)["me"]["id"]
        self.pl.action(self.room, "game.card_create", {"name": "水手"})
        ref = self.upload(self.pl)
        self.bind(self.pl, sid, ref)
        self.assertEqual(self.view(self.pl)["game"]["cards"][0]["portrait"], ref)
        self.assertNotIn(ref, json.dumps(self.view(self.other)))
        with self.rejected():
            self.other.api(self.raw(ref))
        with self.rejected():
            self.pl.api(self.raw(ref) + "/delete", {})
        self.create(tokens=[dict(at="A1", seat=sid, name="水手")])
        self.assertEqual(
            self.view(self.other)["scenes"]["items"][0]["tokens"][0]["portrait"], ref
        )
        self.read_image(self.other, self.raw(ref))
        self.bind(self.pl, sid, "")
        self.assertNotIn(ref, json.dumps(self.view(self.other)))
        with self.rejected():
            self.other.api(self.raw(ref))
        self.bind(self.kp, sid, ref)
        self.pl.action(self.room, "game.card_delete", {"card": sid})
        with self.rejected():
            self.pl.api(self.raw(ref) + "/delete", {})
        self.kp.action(self.room, "game.card_delete", {"card": sid})
        self.pl.api(self.raw(ref) + "/delete", {})

    def test_scope_and_hidden_unit(self):
        self.kp.action(
            self.room, "game.card_create", dict(id="npc", name="水怪", npc=True)
        )
        ref = self.upload(self.kp)
        self.bind(self.kp, "npc", ref)
        self.kp.action(
            self.room,
            "game.unit",
            dict(id="monster", name="水怪", card="npc", hidden=True),
        )
        self.create(tokens=[dict(at="A1", initiative="monster")])
        self.assertNotIn(ref, json.dumps(self.view(self.other)))
        with self.rejected():
            self.other.api(self.raw(ref))
        self.kp.action(self.room, "game.unit", dict(id="monster", hidden=False))
        self.read_image(self.other, self.raw(ref))
        self.kp.action(self.room, "game.unit", dict(id="monster", hidden=True))
        with self.rejected():
            self.other.api(self.raw(ref))

    def test_assistant_permissions_and_revoke(self):
        sid = self.view(self.pl)["me"]["id"]
        assistant = self.view(self.other)["me"]["id"]
        self.pl.action(self.room, "game.card_create", {})
        ref = self.upload(self.other)

        def role(permissions):
            self.kp.action(
                self.room,
                "seat.update",
                dict(seat=assistant, role="assistant", permissions=permissions),
            )

        role(["map"])
        with self.rejected():
            self.bind(self.other, sid, ref)
        role(["cards"])
        self.bind(self.other, sid, ref)
        self.read_image(self.pl, self.raw(ref))
        role([])
        with self.rejected():
            self.bind(self.other, sid, "")
        self.bind(self.pl, sid, "")
        with self.rejected():
            self.pl.api(self.raw(ref))

    def test_invalid_bindings(self):
        sid = self.view(self.pl)["me"]["id"]
        self.pl.action(self.room, "game.card_create", {})
        other = self.kp.api("/api/rooms", {"name": "别团"})["id"]
        for user, ref in [
            (self.other, self.upload(self.other)),
            (self.pl, self.upload(self.kp)),
            (self.kp, self.upload(self.kp, room=other)),
            (self.pl, self.upload(self.pl, "terrain")),
            (self.pl, None),
            (self.pl, "beast"),
        ]:
            with self.subTest(ref=ref), self.rejected():
                self.bind(user, sid, ref)
        for seat in [
            dict(id=sid, kind="ai", role="kp"),
            dict(id=sid, kind="human", role="observer"),
        ]:
            with self.assertRaises(PermissionError):
                tactical_assets.bind_portrait(
                    {"game": {"cards": {sid: {"seat": sid, "npc": False}}}},
                    seat,
                    {"card": sid, "art": ""},
                )
