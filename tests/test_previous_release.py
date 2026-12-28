"""Optional live upgrade check. Point BYOH_PREVIOUS_SOURCE at a trusted prior checkout."""

from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread
import unittest

import rule_profiles
from test_room import Player
from server import make_server
from storage import uid


PREVIOUS = os.environ.get("BYOH_PREVIOUS_SOURCE")
PREVIOUS_SERVER = """
from pathlib import Path
import sys
from threading import Thread
from server import agent_download, make_server

db, bundle = map(Path, sys.argv[1:])
bundle.write_bytes(agent_download()[0])
with make_server("127.0.0.1", 0, db) as site:
    listener = Thread(target=site.serve_forever)
    listener.start()
    print(site.server_port, flush=True)
    try:
        sys.stdin.readline()
    finally:
        site.shutdown()
        listener.join()
"""


@unittest.skipUnless(PREVIOUS, "set BYOH_PREVIOUS_SOURCE to a trusted previous release")
class PreviousReleaseTests(unittest.TestCase):
    def test_actual_database_and_downloaded_bridge_across_upgrade(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "old.sqlite3"
            bundle = Path(tmp) / "previous.pyz"
            # The previous server, DB and profile are completely isolated from existing rooms.
            with subprocess.Popen(
                [sys.executable, "-c", PREVIOUS_SERVER, str(db), str(bundle)],
                cwd=PREVIOUS,
                env=dict(os.environ, HOME=tmp, USERPROFILE=tmp),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            ) as process:
                try:
                    port = int(process.stdout.readline())
                    old = f"http://127.0.0.1:{port}"
                    keeper, player = Player(old), Player(old)
                    for client, name in [
                        (keeper, "Old keeper"),
                        (player, "Old player"),
                    ]:
                        client.api(
                            "/api/register",
                            {"name": name, "password": "synthetic-password-123"},
                        )
                    rid = keeper.api("/api/rooms", {"name": "Previous release"})["id"]
                    path = f"/api/rooms/{rid}"
                    player.api("/api/join", {"invite": keeper.api(path)["invite"]})
                    player.action(
                        rid, "game.card_create", {"name": "Original investigator"}
                    )
                    # Verify a pre-edition public roll, its old receipt, and the KP-only audience.
                    old_roll_key = uid()
                    old_roll_data = {"system": "generic", "expression": "2d6+3"}
                    old_roll = player.action(rid, "game.roll", old_roll_data, old_roll_key)
                    keeper.action(rid, "game.roll", {"expression": "1d6", "visibility": "kp_only"})
                    keeper.action(
                        rid,
                        "module.save",
                        {"kind": "module", "name": "Envelope", "text": "GM only"},
                    )
                    scene = keeper.action(
                        rid, "scene.create", {"name": "Noticeboard", "kind": "board"}
                    )["id"]
                    keeper.action(
                        rid,
                        "scene.node",
                        {
                            "scene": scene,
                            "kind": "clue",
                            "title": "Red door",
                            "visibility": "all",
                        },
                    )
                    # Some releases predate tactical maps. Exercise a real v1
                    # character-grid save whenever the selected baseline has them.
                    if (Path(PREVIOUS) / "tactical.py").is_file():
                        keeper.action(rid, "scene.tactical", {
                            "version": 1, "name": "Old crossing", "activate": True,
                            "rows": [".~#", "..A"], "legend": {"A": {"name": "Pit", "kind": "hazard"}},
                            "tokens": [{"at": "A1", "seat": player.api(path)["me"]["id"],
                                        "name": "Scout", "sight": 350}],
                        })
                    request = uid()
                    payload = {"channel": "ic", "text": "Original clue"}
                    event = player.action(rid, "chat.send", payload, request)
                    keeper.action(
                        rid,
                        "timeline.edit",
                        {"event": event["id"], "text": "Corrected clue"},
                    )
                    old_view = [client.api(path) for client in (keeper, player)]
                    exports = [
                        player.api(path + "/export?mode=" + mode)
                        for mode in ("full", "story")
                    ]
                    old_agent = None
                    if (Path(PREVIOUS) / "agent_accounts.py").is_file():
                        actor = keeper.api("/api/agents", {"name": "Harbor", "requestId": uid()})
                        code = keeper.api(f"/api/agents/{actor['id']}/pair", {"requestId": uid()})["code"]
                        keeper.api("/api/bridge/agent-pair", {"code": code})
                        old_agent = keeper.api("/api/agents")["agents"][0]
                finally:
                    process.communicate("\n", timeout=15)
                self.assertEqual(process.returncode, 0)
            with make_server("127.0.0.1", 0, db) as site:
                loop = Thread(target=site.serve_forever)
                loop.start()
                try:
                    keeper.base = player.base = f"http://127.0.0.1:{site.server_port}"
                    if old_agent and "bridgeVersion" not in old_agent:
                        migrated = keeper.api("/api/agents")["agents"][0]
                        self.assertIsNone(migrated["bridge"])
                        self.assertEqual(migrated["bridgeVersion"], "legacy")
                        for key in ("id", "persona", "paired", "activeRoom", "activeSeat", "role"):
                            self.assertEqual(migrated[key], old_agent[key])
                        self.assertEqual(keeper.api("/api/me")["bridgeUpdates"], 1)
                        self.assertNotIn("bridgeUpdates", player.api("/api/me"))
                    # The v3 media projection is additive. Check the exact defaults
                    # as well as every field returned by the previous release.
                    for view in old_view:
                        # The fixture creates a label-only custom table. No check, note,
                        # role or card is inferred from its old display name.
                        self.assertEqual(view["ruleset"], "custom")
                        view["settings"].setdefault("ruleProfile", "custom")
                        guide = view.setdefault("ruleGuide", rule_profiles.guide(view))
                        self.assertEqual((guide["profile"], guide["family"]), ("custom", "custom"))
                        self.assertEqual((guide["configured"], guide["notes"], guide["checks"]), (False, "", []))
                        self.assertRegex(guide["revision"], "^[0-9a-f]{16}$")
                        for member in [view["me"], *view["seats"]]:
                            member.setdefault("avatar", None)
                            member.setdefault("avatarId", None)
                        view.setdefault("npcIdentities", [])
                        view.setdefault("desktopBackground", {
                            "effective": {"url": None, "source": "default", "assetId": None},
                            "personal": {"mode": "inherit", "url": None, "assetId": None},
                            "shared": {"url": None, "assetId": None},
                            "canManageShared": view["me"]["role"] == "kp",
                        })
                    self.assertEqual(
                        [client.api(path) for client in (keeper, player)], old_view
                    )
                    self.assertEqual(
                        [
                            player.api(path + "/export?mode=" + mode)
                            for mode in ("full", "story")
                        ],
                        exports,
                    )
                    self.assertEqual([len(v["game"]["rolls"]) for v in old_view], [2, 1])
                    self.assertEqual(player.action(rid, "game.roll", old_roll_data, old_roll_key), old_roll)
                    self.assertEqual(
                        player.action(rid, "chat.send", payload, request), event
                    )
                    self.assertEqual(
                        player.api(path)["revision"], old_view[1]["revision"]
                    )
                    player.action(
                        rid,
                        "chat.send",
                        {"channel": "ic", "text": "Post-upgrade event"},
                    )
                    newest = player.api(path)["events"][-1]
                    self.assertGreater(newest["id"], event["id"])
                    self.assertEqual(newest["text"], "Post-upgrade event")
                finally:
                    site.shutdown()
                    loop.join()
            with closing(sqlite3.connect(db)) as con:
                self.assertEqual(
                    con.execute("PRAGMA integrity_check").fetchall(), [("ok",)]
                )
                self.assertEqual(con.execute("PRAGMA foreign_key_check").fetchall(), [])

            # Exercise the actual previous bundle against this release. This scenario pairs a
            # real worker, moves rooms, sends replies, reloads memory, and drops stale work.
            from test_portable_bridge import PortableBridgeTests

            case = PortableBridgeTests()
            self.addCleanup(case.doCleanups)
            case.setUp()
            Path(case.command[1]).write_bytes(bundle.read_bytes())
            case.test_downloaded_worker_one_stdio_session_for_legacy_room_second_room_and_lounge()
