"""Real local room, two browser sessions and a leased AI seat. No provider."""
import argparse
import base64
import json
from pathlib import Path
from secrets import token_hex

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import local_server
from bridge import wake_transports
from tactical_browser import api, on_field
from test_room import Player
from v3_browser_acceptance import choose_tool


def exercise(browser, base, out):
    gm = browser.new_page(viewport={"width": 1440, "height": 900})
    mobile = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    errors = []
    for page, name in [(gm, "守夜主持"), (mobile, "行者")]:
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(7000)
        api(page, base, "register", dict(name=name, password=token_hex(16)))
    rid = api(gm, base, "rooms", dict(name="夜探旧堡"))["id"]
    path = "rooms/" + rid

    def act(op, **data):
        return api(gm, base, path + "/action", dict(id=token_hex(16), op=op, data=data))

    api(mobile, base, "join", dict(invite=api(gm, base, path)["invite"]))
    owner = api(mobile, base, path)["me"]["id"]
    agent = Player(base.rstrip("/"))
    bot = act("seat.add", name="灯塔守卫")
    credential = dict(credential=bot["credential"])
    manifest = agent.api("/api/bridge/identify", credential)
    lease = agent.api("/api/bridge/connect", dict(**credential, manifest=manifest))["lease"]
    act("game.unit", id="hero", seat=owner, name="巡林者", score=18)
    act("game.unit", id="guard", seat=bot["seat"], name="灯塔守卫", score=10)
    act("game.unit", id="secret", name="未公开的守墓者", hidden=True, score=3)
    sid = act("scene.tactical", version=1, name="暮钟堡 · 隔门相望", theme="keep", fog=True,
              rows=["....#...."] * 3 + ["........."] + ["....#...."] * 3,
              environment=dict(vision=True, doors=[dict(at="E4", open=False)],
                               lights=[dict(at="H4", radius=3, on=True)]),
              tokens=[dict(at="B4", initiative="hero", side="party", art="archer", sight=1000, stride=6, hp=12, max_hp=12),
                      dict(at="H4", initiative="guard", side="party", art="knight", sight=1000),
                      dict(at="C3", initiative="secret", side="hostile", art="cultist")])["id"]
    act("game.mode", mode="combat")
    act("game.next")

    def open_board(page):
        page.goto(base + "#room/" + rid)
        choose_tool(page, "战斗")
        page.get_by_test_id("tactical-open").click()
        expect(on_field(page, "B4", True)).to_be_visible()
        toggle = page.get_by_test_id("battle-chat-toggle")
        if toggle.get_attribute("aria-expanded") == "true":
            toggle.click()
        page.get_by_role("button", name="查看全图").click()

    def capture(page, name):
        if out:
            expect(page.locator("#toast-layer .toast")).to_have_count(0)
            page.evaluate("document.fonts.ready")
            page.wait_for_timeout(350)
            session = page.context.new_cdp_session(page)
            data = session.send("Page.captureScreenshot", {"format": "webp", "quality": 92})
            (out / (name + ".webp")).write_bytes(base64.b64decode(data["data"]))
            session.detach()

    def check(opened):
        expect(mobile.locator(".tac-unit")).to_have_count(2 if opened else 1)
        expect(gm.locator(".tac-unit")).to_have_count(3)
        state = agent.api("/api/bridge/state", token=lease)["view"]
        compact = wake_transports._project_scene(state["scenes"], state["me"])
        human = api(mobile, base, path)
        for view in (state, compact, human):
            assert "未公开的守墓者" not in json.dumps(view, ensure_ascii=False)
        assert [t["at"] for t in compact["tokens"]] == (["B4", "H4"] if opened else ["H4"])
        assert compact["tactical"]["rows"][3] == ("........." if opened else "????#....")
        public = human["scenes"]["items"][0]
        assert public["tactical"]["rows"][3] == ("........." if opened else "....#????")
        assert bool(public["tactical"]["environment"]["lights"]) == opened
        assert human["game"]["current"] == state["game"]["current"] == "hero"
        assert public["id"] == compact["id"] == sid

    open_board(gm)
    open_board(mobile)
    check(False)
    expect(on_field(mobile, "H4")).to_have_attribute("data-memory", "")
    hero = api(gm, base, path)["scenes"]["items"][0]["tokens"][0]["id"]
    expect(mobile.locator(".tac-change")).to_have_count(0)
    for patch, text in [({"hp": 9}, "-3 HP"), ({"hp": 12}, "+3 HP"), ({"status": "警觉"}, "警觉")]:
        act("scene.token", scene=sid, id=hero, **patch)
        expect(mobile.locator(".tac-change")).to_have_text(text)
        expect(mobile.locator(".tac-change")).to_have_count(0)
    expect(mobile.locator(".tac-condition")).to_have_text("警觉")
    mobile.emulate_media(reduced_motion="reduce")
    act("scene.token", scene=sid, id=hero, status="")
    expect(mobile.locator(".tac-condition")).to_have_count(0)
    expect(mobile.locator(".tac-change")).to_have_count(0)
    mobile.emulate_media(reduced_motion="no-preference")
    capture(gm, "desktop-host")
    capture(mobile, "mobile-fog")
    for opened in (True, False):
        act("scene.settings", scene=sid, door=dict(at="E4", open=opened))
        check(opened)
        if opened:
            capture(mobile, "mobile-lit")
    expect(on_field(mobile, "H4")).to_have_attribute("data-memory", ".")
    capture(mobile, "mobile-memory")
    mobile.reload()
    open_board(mobile)
    check(False)
    expect(on_field(mobile, "H4")).to_have_attribute("data-memory", ".")
    assert not errors, errors
    print("PASS GM, mobile player and AI bridge visibility, door, light, memory and reload")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with local_server() as origin, sync_playwright() as pw:
        chrome = pw.chromium.launch(channel="chrome", headless=True)
        try:
            exercise(chrome, origin, args.out)
        finally:
            chrome.close()
