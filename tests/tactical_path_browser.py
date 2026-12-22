"""Real-room route selection, approval and animation checks on desktop and touch."""

import argparse
import os
from pathlib import Path
from secrets import token_hex
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser, local_server
from tactical_browser import api, command, mode, on_field
from v3_browser_acceptance import choose_tool


def draw(page, cells, session):
    points = []
    for cell in cells:
        box = on_field(page, cell).bounding_box()
        points.append(
            dict(x=box["x"] + box["width"] / 2, y=box["y"] + box["height"] / 2)
        )
    if session:
        # Tap Undo immediately after a fast drag to catch a swallowed tap.
        for i, point in enumerate(points):
            session.send(
                "Input.dispatchTouchEvent",
                {"type": "touchMove" if i else "touchStart", "touchPoints": [point]},
            )
        session.send(
            "Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []}
        )
    else:
        page.mouse.move(**points[0])
        page.mouse.down()
        for point in points[1:]:
            page.mouse.move(**point)
        page.mouse.up()


def exercise(browser, base, mobile, out):
    device = "phone" if mobile else "desktop"
    errors = []
    kp = browser.new_page()
    pl = browser.new_page(
        is_mobile=mobile,
        has_touch=mobile,
        viewport=dict(width=390, height=844)
        if mobile
        else dict(width=1440, height=900),
    )
    for page, name in [(kp, "主持"), (pl, "弓手")]:
        page.set_default_timeout(6500)
        page.on("pageerror", lambda e: errors.append(str(e)))
        api(page, base, "register", {"name": name + device, "password": token_hex(16)})
        page.add_init_script("""
          window.walks = [];
          const animate = Element.prototype.animate;
          Element.prototype.animate = function(...args) {
            const a = animate.apply(this, args);
            if (this.matches(".tac-unit")) walks.push(a.effect.getKeyframes().map(k => [k.left,k.top]));
            return a;
          };
        """)
    rid = api(kp, base, "rooms", {"name": "绕行", "ruleset": "dnd"})["id"]
    path = "rooms/" + rid

    def act(op, **data):
        return api(
            kp, base, path + "/action", {"id": uuid4().hex, "op": op, "data": data}
        )

    def token():
        return api(pl, base, path)["scenes"]["items"][0]["tokens"][0]

    api(pl, base, "join", {"invite": api(kp, base, path)["invite"]})
    seat = api(pl, base, path)["me"]["id"]
    act("game.unit", id="hero", name="弓手", score=20, seat=seat)
    act("room.settings", map_move_approval=True)
    act(
        "scene.tactical",
        version=1,
        name="绕行",
        theme="harbor",
        fog=False,
        rows=["......", ".#...."] + ["......"] * 4,
        tokens=[{"at": "B3", "initiative": "hero", "side": "party", "art": "archer"}],
    )
    act("game.mode", mode="combat")
    act("game.next")

    def open_board(page, cell):
        choose_tool(page, "战斗")
        page.get_by_test_id("tactical-open").click()
        expect(on_field(page, cell, True)).to_be_visible()

    for page in (kp, pl):
        page.goto(base + "#room/" + rid)
        open_board(page, "B3")

    session = pl.context.new_cdp_session(pl) if mobile else None

    def press(locator):
        locator.tap() if mobile else locator.click()

    control = pl.get_by_test_id
    readout = control("route-readout")
    confirm = control("tactical-confirm")
    mode(pl, "move")
    press(control("route-auto"))
    press(on_field(pl, "D3"))
    expect(readout).to_have_text("B3 → C3 → D3")
    expect(confirm).to_be_enabled()
    press(control("route-draw"))
    draw(pl, ["B2"], session)
    expect(confirm).to_be_disabled()
    expect(readout).to_be_empty()
    assert token()["at"] == "B3"
    draw(pl, ["B3", "B4", "C4"], session)
    expect(readout).to_have_text("B3 → B4 → C4")
    press(control("route-undo"))
    expect(readout).to_have_text("B3 → B4")
    press(control("route-clear"))
    expect(readout).to_be_empty()
    expect(confirm).to_be_disabled()
    cells = ["B3", "B4", "C4", "D4", "D3"]
    draw(pl, cells, session)
    expect(readout).to_have_text(" → ".join(cells))
    frames = [
        on_field(pl, cell).evaluate("el => [el.style.left,el.style.top]")
        for cell in cells
    ]
    if out:
        pl.screenshot(path=out / f"{device}-route.png")
    sent, receipt = command(pl, "scene.move")
    assert receipt["pending"] and sent["route"] == cells[1:] and "to" not in sent
    assert token()["at"] == "B3"
    expect(kp.locator(".tac-queue")).to_contain_text(" → ".join(cells))
    command(kp, "scene.approve", kp.locator(".tac-queue").get_by_text("批准"))
    moved = token()
    assert moved["at"] == "D3" and moved["motion"]["route"] == cells[1:]
    for page in (kp, pl):
        expect(on_field(page, "D3", True)).to_be_visible()
        assert page.evaluate("walks") == [frames], (page.evaluate("walks"), frames)
    pl.reload()
    open_board(pl, "D3")
    assert pl.evaluate("walks") == []
    if out:
        pl.screenshot(path=out / f"{device}-restored.png")
    for page in (kp, pl):
        page.close()
    assert not errors, errors
    print("PASS route", device, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with local_server() as address, sync_playwright() as pw:
        chrome = (
            pw.chromium.launch(executable_path=os.environ["CHROMIUM"], headless=True)
            if os.environ.get("CHROMIUM")
            else launch_browser(pw)
        )
        try:
            for touch in (False, True):
                exercise(chrome, address, touch, args.out)
        finally:
            chrome.close()
