"""Loopback-only puzzle demonstration with the real server, bridge and MCP exchange.

Run: py -3.11 -B tests/puzzle_demo.py. The printed link registers a local guest
on an isolated temporary site. Ctrl+C closes it. No provider, real accounts or
production game data. The four replies below stand in for a model.
"""

import json
import sys
from contextlib import contextmanager
from pathlib import Path
from secrets import token_urlsafe
from tempfile import TemporaryDirectory
from threading import Thread
from time import sleep

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bridge import client
from integrations import mcp_stdio
from server import make_server, response
from tests.test_room import Player


CHAPTERS = [
    {
        "text": "雾里传来三声船笛。守灯人失踪了，最后一艘渡船还在礁湾外打转。你拂去引航台上的盐霜，露出三枚黄铜转盘。",
        "puzzle": {
            "kind": "dials", "title": "雾港引航仪",
            "prompt": "航海日志写着「启程迎朝阳，过礁辨北辰，归港望弯月」。从左到右，转出船长一路所见。",
            "items": ["月", "星", "日", "云"], "start": [0, 2, 3], "answer": [2, 1, 0],
            "hint": "先看日出。北辰是北极星的古称。",
        },
    },
    {
        "text": "咔哒一声，仪盘下沉。海图在灯光里显影，两道堤岸之间浮出一条窄窄的航路。",
        "puzzle": {
            "kind": "switches", "title": "双堤引灯闸",
            "prompt": "左右两座海岬和两条堤岸都要亮灯。主塔正对着船长的眼睛，唯独它要保持熄灭。",
            "items": ["西岬", "西堤", "主塔", "东堤", "东岬"], "linked": True,
            "start": [False] * 5, "answer": [True, True, False, True, True],
            "hint": "最外侧的把手只会同时改变两盏灯。",
        },
    },
    {
        "text": "海上有人举灯回应。四块铭牌从控制台下翻起，背面刻着守灯人当夜的值班记录。",
        "puzzle": {
            "kind": "sequence", "title": "守夜人的四刻",
            "prompt": "雾起之后才点灯。灯亮时，归帆还在天边。船一靠岸，水手才放下铁锚。按发生顺序按下铭牌。",
            "items": ["归帆", "落锚", "起雾", "点灯"], "answer": [2, 3, 0, 1],
            "hint": "从天气的变化开始，最后才是水手的动作。",
        },
    },
    {
        "text": "铭牌下藏着一枚海螺。你把它贴近耳边，听见了一个和自己一模一样的声音。",
        "puzzle": {
            "kind": "riddle", "title": "海螺里的访客",
            "prompt": "我借你的嗓子说话，住在空谷，回答总慢你半句。猜一件听得见的东西。",
            "answer": ["回声", "回音", "echo"], "hint": "朝山谷喊一声，等它回答。",
        },
    },
]
ENDING = "钟楼顶端的透镜转向大海。雾被灯光切开，一船人平安靠岸。最后走下舷梯的，正是失踪的守灯人。\n\n《雾港守夜》完。想再试一次，可以在场内发送“重玩”。"


class Table:
    def __init__(self, base, root):
        self.base = base
        self.owner = Player(base)
        self.login = {"name": "林舟", "password": token_urlsafe(18)}
        self.owner.api("/api/register", self.login)
        self.rid = self.owner.api("/api/rooms", {"name": "雾港守夜"})["id"]
        self.invite = self.view()["invite"]
        seat = self.act("seat.add", name="潮汐档案馆", role="kp")
        self.sid = seat["seat"]
        self.bridge = client.Server(base)
        identity = self.bridge.identify(seat["credential"])
        self.admin = identity["admin"]
        self.memory = client.Memory(root / "memory")
        self.memory.root.mkdir()
        self.memory.initialize(identity)
        client.connect_seat(self.bridge, seat["credential"], self.memory, identity)
        self.adapter = client.FileAdapter(root / "exchange", strict_access=True)
        self.policy = client.HostPolicy({})
        self.cursor = None

    def view(self):
        return self.owner.api("/api/rooms/" + self.rid)

    def act(self, op, **data):
        return self.owner.action(self.rid, op, data)

    def step(self):
        client.process_once(self.bridge, self.memory, self.adapter, self.admin, self.policy)

    def publish(self, message):
        if not self.bridge.state()["jobs"]:
            wake = self.act("ai.wake", seat=self.sid, channel="ic")
            assert wake.get("woken"), wake.get("reason")
        self.step()
        turn = mcp_stdio.tool(self.adapter.root, "next_turn", {})
        if "puzzle" in message:
            assert "puzzleGuide" in turn["context"]
        result = mcp_stdio.tool(self.adapter.root, "reply", dict(message, key=turn["key"]))
        assert result.get("queued")
        self.step()

    def continue_story(self, wait=0):
        state = self.bridge.state(self.cursor, wait=wait)
        self.cursor = state["cursor"]
        jobs = state["jobs"]
        if not jobs:
            return
        if jobs[0].get("puzzleVersion") != 1:
            self.publish({"text": "本次演示只回应场内的灯塔机关。"})
            return
        cards = [e["puzzle"] for e in self.view()["events"] if e.get("puzzle")]
        latest = cards[-1] if cards else None
        if latest and latest["status"] == "open":
            reply = {"text": "试试面板上的“查看提示”。只有解开机关，灯塔才能继续转动。"}
        elif len(cards) % len(CHAPTERS) or jobs[0]["text"].strip() == "重玩":
            reply = CHAPTERS[len(cards) % len(CHAPTERS)]
        else:
            reply = {"text": ENDING}
        self.publish(reply)


@contextmanager
def local_table():
    with TemporaryDirectory(prefix="loreport-puzzle-") as tmp:
        root = Path(tmp)
        with make_server("127.0.0.1", 0, root / "game.sqlite3") as site:
            site.app.projects._download = lambda: {"version": 1, "issuer": "a" * 24, "items": []}
            worker = Thread(target=site.serve_forever, daemon=True)
            worker.start()
            table = None
            try:
                table = Table(f"http://127.0.0.1:{site.server_port}", root)
                yield table, site
            finally:
                if table:
                    table.bridge.close()
                site.shutdown()
                worker.join(5)


def demo_entry(site, table):
    # Only this isolated runner exposes the invitation, never the application.
    regular = site.handler
    host = f"puzzles.localhost:{site.server_port}"
    script = """
        import { api } from '/v3/js/api.js';
        const [room, invite] = __ROOM__;
        try {
          let {user, rooms} = await api.getMe();
          if (!user) {
            const key = () => crypto.randomUUID();
            const names = ['雁', '岚', '潮', '舟', '帆', '星', '屿', '松', '鹿', '桥', '川', '月', '亭', '灯', '霜', '汀'];
            const alias = key().slice(0, 3).split('').map(ch => names[parseInt(ch, 16)]).join('');
            await api.register('巡灯人·' + alias, key());
          }
          if (!rooms?.some(r => r.id === room)) await api.joinRoom(invite);
          location.replace('/#room/' + room);
        } catch {
          document.body.textContent = '无法进入临时演示，请检查本地服务后刷新。';
        }
    """.replace("__ROOM__", json.dumps([table.rid, table.invite]))

    async def entry(server, request):
        if request.method == "GET" and request.headers.get("Host") == host:
            if request.path == "/demo":
                page = ('<!doctype html><meta charset=utf-8><title>雾港守夜</title>'
                        '<link rel="icon" href="/v3/media/token.svg">'
                        '<script type=module src="/demo.js"></script>正在进入本机演示…')
                return response(200, page.encode(), "text/html; charset=utf-8")
            if request.path == "/demo.js":
                return response(200, script.encode(), "text/javascript; charset=utf-8")
        return await regular(server, request)

    site.handler = entry
    return "http://" + host + "/demo"


def main():
    with local_table() as (table, site):
        table.publish(CHAPTERS[0])
        print(demo_entry(site, table), flush=True)
        while True:
            table.continue_story(wait=8)
            sleep(0.25)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
