"""Restart a temporary site mid-job and keep the same downloaded worker and lease.

Run py -3.11 -B tests/site_guide_restart.py. No accounts, models or production services needed.
"""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from urllib.request import ProxyHandler, build_opener

from pack_colab import FILES

ROOT = Path(__file__).resolve().parents[1]
SERVER = """
from pathlib import Path
import sys
from threading import Thread
from server import make_server
with make_server('127.0.0.1', int(sys.argv[2]), Path(sys.argv[1])) as app:
    thread = Thread(target=app.serve_forever)
    thread.start()
    try:
        print(app.server_port, flush=True)
        sys.stdin.readline()
    finally:
        app.shutdown()
        thread.join()
"""


@contextmanager
def running(folder, port=0):
    with subprocess.Popen(
        [sys.executable, "-B", "-u", "-c", SERVER, folder / "site.sqlite3", str(port)],
        cwd=folder, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
        env=dict(os.environ, HOME=str(folder), USERPROFILE=str(folder), PYTHONUTF8="1"),
    ) as app:
        try:
            yield int(app.stdout.readline())
        finally:
            app.communicate("\n", timeout=15)
            assert app.returncode == 0


def upgrade(folder):
    """Only the local site's assets and one existing command limit change."""
    catalog = folder / "web/v3/media/tactical-art.json"
    data = json.loads(catalog.read_text("utf8"))
    data["token"]["mage-moon"] = "法师 · 月光"
    catalog.write_text(json.dumps(data, ensure_ascii=False), "utf8")
    image = catalog.parent / "tactical/mage-moon.webp"
    image.parent.mkdir()
    shutil.copyfile(ROOT / "web/v3/media/tactical/mage-jade.webp", image)
    rules = folder / "game.py"
    source = rules.read_text("utf8")
    assert source.count("MAX_UNIT_BATCH = 50") == 1
    rules.write_text(source.replace("MAX_UNIT_BATCH = 50", "MAX_UNIT_BATCH = 42"), "utf8")


def exercise(folder):
    for name in FILES:
        dest = folder / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, dest)

    def get(path):
        with build_opener(ProxyHandler({})).open(origin + path, timeout=12) as response:
            return response.read()

    def packages():
        return [hashlib.sha256(get("/agent/" + name)).digest() for name in ("byoh-agent.pyz", "loreport-helper.pyz")]

    with running(folder) as port:
        origin = f"http://127.0.0.1:{port}"
        archive = folder / "agent.pyz"
        archive.write_bytes(get("/agent/byoh-agent.pyz"))
        before = packages()
        sys.path[:0] = [str(archive), str(ROOT)]
        from bridge import client, site_guide, wake_transports
        from integrations import mcp_stdio as mcp
        from test_room import Player

        assert all(archive.name in mod.__file__ for mod in (client, site_guide, wake_transports, mcp))
        user = Player(origin)
        owner = user.api("/api/register", {"name": "主持", "password": "synthetic-test-password"})["user"]["id"]
        rid = user.api("/api/rooms", {"name": "临时站点", "ruleset": "dnd"})["id"]
        bot = user.action(rid, "seat.add", dict(name="AI", role="kp"))
        worker = client.Server(origin)
        memory = client.Memory(folder / "memory")
        memory.root.mkdir()
        memory.initialize(worker.identify(bot["credential"]))
        worker.connect(bot["credential"], memory.manifest())
        lease = worker.lease
        policy = client.HostPolicy({})
        adapter = client.FileAdapter(folder / "exchange", strict_access=True)

        def poll():
            client.process_once(worker, memory, adapter, owner, policy)

        def next_turn():
            poll()
            return mcp.tool(adapter.root, "next_turn", {})

        def reply(turn, **fields):
            mcp.tool(adapter.root, "reply", dict(key=turn["key"], **fields))
            poll()

        user.action(rid, "ai.wake", {"seat": bot["seat"]})
        original = next_turn()
        assert "1-50" in original["context"]["combatGuide"] and "mage-moon" not in str(original)
        reply(original, text="核对骰点", intents=[dict(op="game.roll", data={"expression": "1d20"})],
              **{"continue": True})
        assert len(worker.state()["view"]["game"]["rolls"]) == 1

    upgrade(folder)
    with running(folder, port) as restarted:
        assert restarted == port and packages() == before
        follow = next_turn()
        assert original["job"]["id"] == follow["job"]["id"] and follow["job"]["step"] == 1
        assert follow["context"]["combatGuide"] == original["context"]["combatGuide"]
        assert "mage-moon" not in str(follow) and follow["job"]["action_receipts"][0]["ok"]
        reply(follow, text="确认一次。")
        user.action(rid, "ai.wake", {"seat": bot["seat"]})
        current = next_turn()
        assert current["job"]["id"] != original["job"]["id"]
        assert "mage-moon" in current["context"]["tacticalGuide"] and "1-42" in current["context"]["combatGuide"]
        units = [dict(id=f"unit-{i}", name=f"守卫{i}", score=i) for i in range(43)]
        try:
            worker.action("game.unit_batch", {"units": units}, "over-limit", job=current["job"]["id"])
        except client.HTTPFailure as exc:
            assert exc.status == 400
        else:
            raise AssertionError("Site accepted a batch over the new limit")
        assert not worker.state()["view"]["game"]["initiative"]
        reply(current, text="月光照入。", intents=[
            dict(op="game.unit_batch", data={"units": units[:42]}),
            dict(op="scene.tactical", data=dict(
                version=1, name="月光小径", rows=["...", "..."], fog=False, activate=True,
                tokens=[dict(at="A2", name="术士", art="mage-moon")])),
        ])
        poll()
        results = worker.state()
        assert len(results["view"]["game"]["rolls"]) == 1 and not results["jobs"]
        assert results["view"]["scenes"]["items"][0]["tokens"][0]["art"] == "mage-moon"
        assert len(results["view"]["game"]["initiative"]) == 42
        assert worker.lease == lease
        worker.close()
    print("PASS same port, DB, zipapps and lease. One roll, pinned continuation, new art, 43 refused and 42 accepted.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="site-guides-") as tmp:
        exercise(Path(tmp))
