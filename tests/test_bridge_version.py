"""Package identity is captured by the running bridge, not its installation path."""

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import room
from bridge import client
from storage import uid


class BridgeVersionTests(unittest.TestCase):
    def test_update_memory_worker_preserves_local_data_and_identity(self):
        from test_device import DeviceTests

        device = DeviceTests()
        self.addCleanup(device.doCleanups)
        device.setUp()
        site = device.site
        original = Path(site.command[1])
        old = site.root / "previous.pyz"
        old.write_bytes(original.read_bytes() + b"previous build")
        site.command[1] = str(old)
        card = site.home / "cards" / "main.md"
        card.parent.mkdir()
        card.write_text("A retired sailor", encoding="utf-8")
        worker = device.start(extra=("--master-card", str(card)))
        site.eventually(lambda: device.item()["bridgeVersion"] == "different")
        identity = device.item()
        campaign, = site.home.rglob("campaign.json")
        persona, = (site.home / ".byoh-personas").rglob("persona.json")
        local = campaign.with_name("persona.json")
        client.atomic_json(campaign, {"notes": "the lighthouse", "facts": []})
        client.atomic_json(persona, {"notes": "afraid of the sea", "public_memories": []})
        client.atomic_json(local, {"notes": "a keeper of secrets"})
        before = {file: file.read_bytes() for file in (campaign, persona, local, card)}

        site.command[1] = str(original)
        located = device.cli("locate", "--server", site.origin, "--agent-id", identity["id"])
        self.assertEqual(located["action"], "reuse")
        self.assertEqual(Path(located["exchange"]), device.exchange)
        device.code = device.user.api(device.path + "/pair", {"requestId": uid()})["code"]
        self.assertEqual(device.item()["bridgeVersion"], "different")
        self.assertEqual(device.action("stop")["status"], "stopped")
        worker.wait(10)
        new = device.start()
        site.eventually(lambda: device.item()["bridgeVersion"] == "current")
        for key in ("id", "persona", "activeRoom", "activeSeat", "role"):
            self.assertEqual(device.item()[key], identity[key])
        self.assertTrue(device.action("persona", "--status")["masterCard"]["loaded"])
        self.assertEqual({file: file.read_bytes() for file in before}, before)
        device.action("stop")
        new.wait(10)

    def test_unreadable_bundle_is_unknown(self):
        with patch.object(client, "__loader__", SimpleNamespace(archive="unreadable.pyz")), \
                patch("builtins.open", side_effect=PermissionError):
            self.assertEqual(client._running_bundle_sha256(), "unknown")

    def test_cloud_stdio_reports_loaded_bundle_even_after_replacement(self):
        from test_cloud_stdio_live import CloudStdioLiveTests

        cloud = CloudStdioLiveTests()
        self.addCleanup(cloud.doCleanups)
        cloud.setUp()
        bundle = cloud.site.home / "agent.pyz"
        replacement = bundle.with_suffix(".new")
        replacement.write_bytes(bundle.read_bytes() + b"local change")
        replacement.replace(bundle)

        def check_version(expected):
            cloud.call("pair", code=cloud.code())
            cloud.ready(room.LOUNGE)
            cloud.site.eventually(
                lambda: cloud.owner.api("/api/agents")["agents"][0]["bridgeVersion"] == expected
            )
            cloud.shutdown()

        check_version("current")
        cloud.owner.api(cloud.path + "/disconnect", {})
        cloud.start()
        check_version("different")
