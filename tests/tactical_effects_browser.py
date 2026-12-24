"""Rendered, server-confirmed effects in two real Chrome contexts, no provider."""
import argparse
import base64
from pathlib import Path
from secrets import token_hex

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import local_server
from tactical_browser import api, command, mode, on_field
from v3_browser_acceptance import choose_tool


def capture(page, out, name):
    if not out:
        return
    session = page.context.new_cdp_session(page)
    data = session.send("Page.captureScreenshot", {"format": "webp", "quality": 94})
    (out / (name + ".webp")).write_bytes(base64.b64decode(data["data"]))
    session.detach()


def impact(page, selector):
    # Capture the transient phase on the browser's animation clock. Polling with
    # progressively longer assertion intervals can miss a sub-second effect.
    page.evaluate("""selector => new Promise((ok, fail) => {
      const end = performance.now() + 4500;
      function frame() {
        if (document.querySelector(selector + "[data-stage=impact]")) return ok();
        if (performance.now() > end) return fail(new Error("Missing impact " + selector));
        requestAnimationFrame(frame);
      }
      frame();
    })""", selector)


def campaign(browser, base):
    gm = browser.new_page(viewport={"width": 1440, "height": 900})
    mobile = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True,
                              is_mobile=True, device_scale_factor=2)
    errors = []
    for page, name in [(gm, "守钟人"), (mobile, "提灯人")]:
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(6000)
        api(page, base, "register", dict(name=name, password=token_hex(16)))
    rid = api(gm, base, "rooms", dict(name="末班钟声", ruleset="dnd"))["id"]
    path = "rooms/" + rid

    def act(op, **data):
        return api(gm, base, path + "/action", dict(id=token_hex(16), op=op, data=data))

    api(mobile, base, "join", dict(invite=api(gm, base, path)["invite"]))
    owner = api(mobile, base, path)["me"]["id"]
    act("game.card_create", id=owner, seat=owner, name="玉灯法师")
    act("game.st", card=owner, text="HP16 HP_MAX20")
    act("room.settings", cardApproval=True)
    act("game.unit", id="hero", seat=owner, card=owner, name="玉灯法师", score=18)
    act("game.unit", id="enemy", name="执火者", score=13)
    sid = act("scene.tactical", version=1, name="月下圣堂 · 破晓前", theme="sanctuary", fog=False,
              legend={"F": dict(kind="hazard", name="火坑", art="firepit"),
                      "P": dict(kind="wall", name="石柱", art="column"),
                      "W": dict(kind="difficult", name="蛛网", art="web")},
              rows=[".........", ".P.....P.", "...W.....", ".........", ".........",
                    ".........", ".P.....F.", "........."],
              environment=dict(doors=[dict(at="E2", open=False)], windows=["A4"],
                               lights=[dict(at="C7", radius=3, on=True), dict(at="G3", radius=2, on=True)]),
              tokens=[dict(at="C6", initiative="hero", side="party", art="mage-jade", stride=6),
                      dict(at="G4", initiative="enemy", side="hostile", art="mage-ember", hp=23, max_hp=25),
                      dict(at="D7", name="晨辉祭司", side="party", art="cleric-dawn", hp=8, max_hp=16),
                      dict(at="H5", name="白面祭司", side="hostile", art="cultist-veiled", hp=21, max_hp=24),
                      dict(at="E5", name="守誓者", side="party", art="knight-lion", hp=18, max_hp=22)])["id"]
    act("game.mode", mode="combat")
    act("game.next")
    return gm, mobile, path, sid, act, errors


def open_board(page, base, path):
    page.goto(base + "#room/" + path.split("/")[1])
    choose_tool(page, "战斗")
    page.get_by_test_id("tactical-open").click()
    expect(page.locator(".tac-unit")).to_have_count(5)
    toggle = page.get_by_test_id("battle-chat-toggle")
    if toggle.get_attribute("aria-expanded") == "true":
        toggle.click()
    page.evaluate("document.fonts.ready")


def exercise(browser, base, out):
    gm, mobile, path, sid, act, errors = campaign(browser, base)
    board = lambda: api(gm, base, path)["scenes"]["items"][0]
    token, enemy = (t["id"] for t in board()["tokens"][:2])
    for page in (gm, mobile):
        open_board(page, base, path)
        expect(page.locator(".tac-fx")).to_have_count(0)
        expect(page.locator("canvas.tac-visuals")).to_have_count(0)

    def wait_clear():
        for page in (gm, mobile):
            expect(page.locator(".tac-fx, .tac-visuals")).to_have_count(0)

    def roll(look, kind, to="G4", **opts):
        cue = dict(scene=sid, actor=token, mode=kind, to=to, visual=look, **opts)
        if kind != "area":
            cue["target"] = next(t["id"] for t in board()["tokens"] if t["at"] == to)
        return act("game.roll", expression="1d8", system="generic", tactical=cue)

    sound = gm.get_by_role("button", name="战棋音效")
    expect(sound).to_have_attribute("aria-pressed", "false")
    sound.click()
    expect(sound).to_have_attribute("aria-pressed", "true")
    mode(mobile, "area")
    mobile.get_by_test_id("action-visual").select_option("fire")
    expect(mobile.get_by_test_id("tactical-shape")).to_have_value("circle")
    mobile.get_by_label("骰种", exact=True).select_option("effect")
    mobile.get_by_label("骰式", exact=True).fill("8d6")
    on_field(mobile, "G4", True).tap()
    expect(mobile.locator(".tac-fx, .tac-visuals")).to_have_count(0)
    assert not api(gm, base, path)["game"]["rolls"]
    sent, result = command(mobile, "game.roll")
    assert sent["tactical"]["visual"] == "fire"
    for page in (gm, mobile):
        expect(page.locator('.tac-fx[data-look=fire]')).to_have_count(1)
    capture(gm, out, "desktop-cast")
    impact(gm, ".tac-fx")
    gm.wait_for_timeout(80)
    capture(mobile, out, "mobile-fire")
    capture(gm, out, "desktop-fire")
    wait_clear()
    assert len(api(gm, base, path)["game"]["rolls"]) == 1
    assert board()["effects"][-1]["roll"] == result["id"]
    assert board()["tokens"][1]["hp"] == 23

    for style, kind in [("silver","buff"), ("arrow","ranged"), ("shot","ranged"), ("ice","ranged"),
                        ("flame","ranged"), ("ward","buff"), ("mend","heal"), ("cut","melee"),
                        ("strike","melee"), ("lightning","area"), ("breath","area")]:
        shape = "line" if style == "lightning" else "cone"
        opts = dict(shape=shape, radius=4) if kind == "area" else {}
        target = "D7" if style in ("ward", "mend") else "G4"
        roll(style, kind, target, **opts)
        key = ".tac-fx[data-look=" + style + "]"
        expect(mobile.locator(key)).to_have_count(1)
        impact(gm, key)
        gm.wait_for_timeout(65 if style != "breath" else 275)
        assert gm.locator(".tac-visuals").evaluate("""canvas => {
            const c = canvas.getContext("2d");
            return c.getImageData(0,0,canvas.width,canvas.height).data.some((x,i) => i%4===3 && x>30);
        }"""), style
        if out and style in ("cut","silver","ward","mend","lightning","breath","ice"):
            capture(gm, out, "desktop-" + style)
        wait_clear()

    sound.click()
    expect(sound).to_have_attribute("aria-pressed", "false")
    mobile.emulate_media(reduced_motion="reduce")
    roll("fire", "area", radius=2)
    expect(gm.locator(".tac-fx")).to_have_count(1)
    expect(mobile.locator(".tac-fx, .tac-visuals")).to_have_count(0)
    mobile.emulate_media(reduced_motion="no-preference")
    wait_clear()
    roll("fire", "area", radius=2)
    expect(mobile.locator(".tac-fx")).to_have_count(1)
    mobile.get_by_role("button", name="俯视", exact=True).tap()
    expect(mobile.locator(".tac-fx, .tac-visuals")).to_have_count(0)
    wait_clear()
    roll("silver", "buff")
    expect(mobile.locator(".tac-fx")).to_have_count(1)
    act("scene.token", scene=sid, id=enemy, visibility=[])
    expect(mobile.locator(".tac-unit")).to_have_count(4)
    expect(mobile.locator(".tac-fx, .tac-visuals")).to_have_count(0)
    act("scene.token", scene=sid, id=enemy, visibility="all")
    expect(mobile.locator(".tac-unit")).to_have_count(5)
    expect(mobile.locator(".tac-fx")).to_have_count(0)
    mobile.reload()
    open_board(mobile, base, path)
    expect(mobile.locator(".tac-fx, .tac-visuals")).to_have_count(0)
    mode(mobile, "move")
    mobile.get_by_test_id("route-teleport").tap()
    mobile.get_by_label("传送来源").fill("流星指环")
    mobile.get_by_label("传送外观").select_option("mist")
    on_field(mobile, "F3").tap()
    expect(mobile.get_by_test_id("tactical-confirm")).to_have_text("申请传送")
    capture(mobile, out, "mobile-choice")
    sent, reply = command(mobile, "scene.move")
    assert reply["pending"] and sent["teleportTo"] == "F3" and board()["tokens"][0]["at"] == "C6"
    expect(gm.locator(".tac-queue")).to_contain_text("流星指环")
    expect(mobile.locator(".tac-queue")).to_contain_text("撤回申请")
    capture(gm, out, "desktop-approval")
    expect(mobile.locator(".tac-visuals")).to_have_count(0)
    command(gm, "scene.approve", gm.locator(".tac-queue").get_by_text("批准传送"))
    expect(mobile.locator(".tac-visuals")).to_have_count(1)
    gm.wait_for_timeout(318)
    capture(gm, out, "desktop-teleport")
    wait_clear()
    expect(on_field(mobile,"F3",True)).to_be_visible()
    assert board()["tokens"][0]["remaining"] == 6
    act("scene.move", scene=sid, id=token, to="F4")
    expect(on_field(mobile, "F4", True)).to_be_visible()
    expect(mobile.locator(".tac-visuals")).to_have_count(0)
    gm.wait_for_timeout(450)
    api(mobile, base, path + "/action", dict(op="game.change", id=token_hex(16),
        data={"change":{"kind":"core", "key":"HP", "action":"delta", "value":-2}}))
    expect(gm.locator(".tac-inbox > summary")).to_have_text("改卡待审 1")
    gm.locator(".tac-inbox > summary").click()
    capture(gm, out, "desktop-card")
    command(gm, "game.review", gm.locator(".tac-inbox .review-approve"))
    expect(gm.locator(".tac-inbox")).to_be_hidden()
    expect(mobile.locator(".tac-bio")).to_contain_text("14 / 20")
    act("scene.settings", scene=sid, light={"at":"C7", "on":False})
    expect(gm.locator(".tac-prop[data-fixture=off]")).to_have_count(1)
    act("scene.settings", scene=sid, door={"at":"E2", "open":True})
    expect(mobile.locator(".tac-prop[data-fixture=open]")).to_have_count(1)
    env = board()["tactical"]["environment"]
    act("scene.settings", scene=sid, environment={**env, "dark": True})
    expect(gm.locator(".tac-field.is-night")).to_have_count(1)
    expect(gm.locator("#toast-layer .toast")).to_have_count(0)
    capture(gm, out, "desktop-night")
    mode(mobile, "move")
    mobile.get_by_test_id("route-teleport").tap()
    on_field(mobile, "D4").tap()
    command(mobile, "scene.move")
    command(mobile, "scene.approve", mobile.locator(".tac-queue").get_by_text("撤回申请"))
    expect(gm.locator(".tac-proposal")).to_have_count(0)
    assert board()["tokens"][0]["at"] == "F4"
    gm.locator(".tac-environment summary").click()
    command(gm, "scene.settings", gm.get_by_test_id("toggle-teleport"))
    mode(mobile, "move")
    mobile.get_by_test_id("route-teleport").tap()
    mobile.get_by_label("传送外观").select_option("star")
    on_field(mobile, "D4").tap()
    expect(mobile.get_by_test_id("tactical-confirm")).to_have_text("确认传送")
    _, reply = command(mobile, "scene.move")
    assert not reply["pending"]
    expect(on_field(gm,"D4",True)).to_be_visible()
    wait_clear()
    gm.keyboard.press("Escape")
    expect(gm.locator(".tac-modal")).to_have_count(0)
    submitted = api(mobile, base, path + "/action", dict(op="game.change", id=token_hex(16),
        data={"change":{"kind":"core", "key":"HP", "action":"delta", "value":-1}}))
    review = gm.locator(".table-reviews").get_by_text("改卡待审 1")
    expect(review).to_be_visible()
    gm.set_viewport_size({"width": 320, "height": 568})
    expect(gm.get_by_role("link", name="GitHub 仓库")).to_be_in_viewport(ratio=1)
    expect(review).to_be_in_viewport(ratio=1)
    review.click()
    expect(gm.locator(".work-pane .game-pending-item")).to_be_visible()
    api(mobile, base, path + "/action", dict(op="game.request_cancel", id=token_hex(16),
        data={"id":submitted["requestId"]}))
    expect(gm.locator(".table-reviews")).to_be_hidden()
    assert not errors, errors
    print("PASS 12 presentations, actual roll, projection, visibility change, reduced motion, "
          "refresh, approved teleport, no ordinary trail and in-battle review")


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
