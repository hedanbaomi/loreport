"""Create, paint and revisit a tactical scene in an isolated desktop and touch room."""

import argparse
import base64
import json
import re
from pathlib import Path
from secrets import token_hex

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import local_server
from tactical_browser import ASSETS, api, on_field
from test_media import make_png
from v3_browser_acceptance import choose_tool


def layout():
    spec = json.loads((ASSETS / "sanctuary.json").read_text("utf-8"))
    spec.update(
        diagonal=False,
        environment={
            "vision": True, "dark": False, "doors": [{"at": "E5", "open": False}],
            "lights": [{"at": "G6", "radius": 2, "on": True}], "windows": ["D3"],
        },
        rows=[
            "..........",
            ".C......C.",
            "...~...W..",
            "..I.......",
            "..........",
            ".C..F...C.",
            "......S...",
            "..........",
        ],
    )
    for token, at in zip(spec["tokens"], ["B4", "D7", "F2", "F4", "H5"], strict=True):
        token.update(at=at, hp=16, max_hp=20)
    spec["tokens"][0]["stride"] = 6
    return spec


def import_geometry(page, press):
    # Offset the crop by one column to verify conversion from source coordinates.
    doc = {
        "format": 0.2,
        "image": base64.b64encode(make_png(224, 192)).decode(),
        "resolution": {
            "map_origin": {"x": 1, "y": 1}, "map_size": {"x": 7, "y": 6}, "pixels_per_grid": 32,
        },
        "line_of_sight": [[{"x": 4, "y": 1}, {"x": 4, "y": 7}]],
        "portals": [{"position": {"x": 4.5, "y": 3.5}, "closed": True}],
        "lights": [{"position": {"x": 6, "y": 5}, "range": 3}],
    }
    control = page.get_by_test_id
    press(page.locator(".te-import summary"))
    control("edit-file").set_input_files({
        "name": "sanctuary.uvtt", "mimeType": "application/json", "buffer": json.dumps(doc).encode(),
    })
    expect(control("edit-crop")).to_be_visible()
    control("edit-cols").fill("6")
    control("edit-left").fill("32")
    # The adjusted crop must remain valid and show a different mark for a door than a wall.
    assert control("edit-crop").evaluate("""canvas => {
      const ctx = canvas.getContext("2d");
      const color = y => ctx.getImageData(canvas.width / 2, canvas.height * y / 6, 1, 1).data;
      const door = color(2.5), wall = color(1.5);
      return door[1] > door[0] && wall[0] > wall[1];
    }""")
    press(control("edit-import"))
    imported = json.loads(control("tactical-json").input_value())
    assert imported["rows"] == ["..#..."] * 2 + ["......"] + ["..#..."] * 3
    assert imported["environment"]["doors"] == [{"at": "C3", "open": False}]
    assert imported["environment"]["lights"] == [{"at": "E5", "radius": 3, "on": True}]
    assert not imported.get("aligned")
    press(page.locator(".te-import summary"))
    with page.expect_response(lambda r: r.request.method == "POST" and "/tactical-assets?" in r.url) as upload:
        press(control("edit-upload"))
    assert upload.value.ok, upload.value.status
    expect(page.locator(".te-import")).not_to_have_attribute("open", "")
    uploaded = json.loads(control("tactical-json").input_value())
    assert uploaded["aligned"] and uploaded["theme"].startswith("room:")
    assert uploaded["rows"] == imported["rows"] and uploaded["environment"] == imported["environment"]


def paint(page, mobile):
    start = page.locator('[data-edit-cell="D2"]')
    start.scroll_into_view_if_needed()

    def center(cell):
        return page.locator(f'[data-edit-cell="{cell}"]').evaluate("""el => {
          const r = el.getBoundingClientRect();
          return {x:r.x + r.width/2, y:r.y + r.height/2};
        }""")

    a, b = center("D2"), center("E2")
    if mobile:
        session = page.context.new_cdp_session(page)
        for event, points in [("touchStart", [a]), ("touchMove", [b]), ("touchEnd", [])]:
            session.send("Input.dispatchTouchEvent", {"type": event, "touchPoints": points})
        session.detach()
    else:
        page.mouse.move(**a)
        page.mouse.down()
        page.mouse.move(**b)
        page.mouse.up()


def exercise(browser, base, mobile, out):
    device = "mobile" if mobile else "desktop"
    page = browser.new_page(
        is_mobile=mobile, has_touch=mobile,
        viewport=dict(width=390, height=844) if mobile else dict(width=1440, height=900),
    )
    page.set_default_timeout(7500)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    control = page.get_by_test_id

    def press(locator):
        locator.tap() if mobile else locator.click()

    def shot(kind):
        expect(page.locator("#toast-layer .toast")).to_have_count(0, timeout=9000)
        page.evaluate("document.fonts.ready")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        dialog = page.get_by_role("dialog")
        assert dialog.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
        if out:
            page.wait_for_timeout(300)
            session = page.context.new_cdp_session(page)
            image = session.send("Page.captureScreenshot", {"format": "webp", "quality": 92})
            session.detach()
            (out / f"{device}-{kind}.webp").write_bytes(base64.b64decode(image["data"]))

    api(page, base, "register", {"name": "月下主持" + str(int(mobile)), "password": token_hex(16)})
    rid = api(page, base, "rooms", {"name": "圣堂余烬", "ruleset": "dnd"})["id"]
    path = "rooms/" + rid
    page.goto(base + "#room/" + rid)
    choose_tool(page, "战斗")
    press(control("tactical-assets"))
    query = page.get_by_label("搜索战棋素材")
    query.fill("sanctuary")
    expect(page.locator(".art-gallery [data-art]")).to_have_count(1)
    expect(page.locator(".art-gallery [data-art=sanctuary]")).to_be_visible()
    press(page.get_by_label("关闭弹窗"))
    press(control("tactical-design"))
    cell = page.locator('[data-edit-cell="D2"]')
    expect(cell).to_be_visible()
    expect(page.locator(".tac-form")).not_to_contain_text("null")
    import_geometry(page, press)
    editor = control("tactical-json")
    editor.fill(json.dumps(layout(), ensure_ascii=False, indent=2))
    control("edit-terrain").select_option("#")
    press(control("edit-brush"))
    paint(page, mobile)
    expect(cell).to_have_attribute("data-symbol", "#")
    press(control("edit-undo"))
    assert json.loads(editor.input_value()) == layout()
    press(control("edit-redo"))
    expect(cell).to_have_attribute("data-symbol", "#")
    assert json.loads(editor.input_value())["rows"][1] == ".C.##...C."
    assert not api(page, base, path)["scenes"]["items"]
    shot("editor")
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/action")) as reply:
        press(control("tactical-create"))
    assert reply.value.ok and reply.value.request.post_data_json["op"] == "scene.tactical"

    def open_board():
        press(control("tactical-open"))
        expect(page.locator(".tac-unit")).to_have_count(5)
        expect(page.locator(".tac-unit").filter(has_text="null")).to_have_count(0)
        expect(on_field(page, "D2")).to_have_attribute("data-kind", "wall")

    open_board()
    if control("battle-chat-toggle").get_attribute("aria-expanded") == "true":
        press(control("battle-chat-toggle"))
    press(on_field(page, "F4", True))
    expect(page.locator(".tac-bio")).to_contain_text("执火者")
    press(on_field(page, "B4", True))
    expect(page.locator(".tac-bio")).to_contain_text("玉灯法师")
    press(page.locator('[data-mode="move"]'))
    press(on_field(page, "E4"))
    expect(control("route-readout")).to_have_text("B4 → C4 → D4 → E4")
    expect(page.locator(".tac-hint")).to_contain_text("3 步 · 消耗 4 格 · 20 尺")
    expect(page.locator(".tac-hint")).to_contain_text("剩余 2 / 6 格 · 10 尺")
    expect(control("tactical-confirm")).to_be_enabled()
    shot("path")
    press(page.locator('[data-mode="area"]'))
    press(on_field(page, "F4", True))
    shape = control("tactical-shape")
    radius = page.get_by_label("半径", exact=True)
    zones = page.locator(".tac-tile.is-zone")
    radius.fill("2")
    shape.select_option("square")
    expect(zones).to_have_count(25)
    shape.select_option("circle")
    expect(zones).to_have_count(13)
    expect(page.locator(".tac-hint")).to_contain_text("执火者")
    settings = page.locator(".tac-compact summary")
    press(settings)
    shot("area")
    for label, flat in [("俯视", True), ("等距", False)]:
        press(page.locator(".tac-zoom").get_by_text(label, exact=True))
        expect(page.locator(".tac-field.is-flat")).to_have_count(int(flat))
        expect(page.locator(".tac-unit.is-selected")).to_have_attribute("data-cell", "B4")
        expect(page.locator(".tac-tile.is-target")).to_have_attribute("data-cell", "F4")
        expect(zones).to_have_count(13)
        if flat:
            shot("top")
    press(settings)
    radius.fill("4")
    shape.select_option("line")
    expect(zones).to_have_count(4)
    assert set(zones.evaluate_all("els => els.map(e => e.dataset.cell)")) == {"C4", "D4", "E4", "F4"}
    shape.select_option("cone")
    assert zones.count() > 4
    expect(on_field(page, "F4")).to_have_class(re.compile(r"\bis-zone\b"))
    press(page.locator('[data-mode="inspect"]'))
    door = on_field(page, "E5")
    expect(door).to_have_attribute("data-kind", "wall")
    press(door)
    panel = page.locator("details.tac-environment")
    if not panel.evaluate("e => e.open"):
        press(panel.locator("summary"))
    press(control("toggle-door"))
    expect(door).to_have_attribute("data-kind", "floor")
    press(on_field(page, "G6"))
    if not panel.evaluate("e => e.open"):
        press(panel.locator("summary"))
    with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/action")) as change:
        press(control("toggle-light"))
    assert change.value.ok
    page.reload()
    choose_tool(page, "战斗")
    open_board()
    expect(on_field(page, "B4", True)).to_be_visible()
    expect(zones).to_have_count(0)
    expect(door).to_have_attribute("data-kind", "floor")
    env = api(page, base, path)["scenes"]["items"][0]["tactical"]["environment"]
    assert env["doors"][0]["open"] and not env["lights"][0]["on"]
    press(page.get_by_label("关闭弹窗"))
    press(control("tactical-design"))
    expect(cell).to_be_visible()
    expect(page.locator(".tac-form")).to_contain_text("复用本团地图")
    page.get_by_label("地图示例").select_option(index=7)
    press(page.get_by_role("button", name="载入示例"))
    copied = json.loads(control("tactical-json").input_value())
    assert copied["environment"] == env and not copied["tokens"]
    assert copied["rows"][2][3] == "~" and copied["rows"][1][3] == "#"
    assert len(api(page, base, path)["scenes"]["items"]) == 1
    control("edit-width").fill("36")
    control("edit-height").fill("36")
    press(control("edit-blank"))
    expect(page.locator("[data-edit-cell]")).to_have_count(1296)
    press(control("edit-zoom"))
    edge = page.locator('[data-edit-cell="AJ36"]')
    edge.scroll_into_view_if_needed()
    press(edge)
    expect(edge).to_have_attribute("data-symbol", "#")
    press(control("edit-undo"))
    expect(edge).to_have_attribute("data-symbol", ".")
    if not mobile:
        edge.focus()
        page.keyboard.press("Enter")
        expect(edge).to_be_focused()
        page.keyboard.press("Shift+Tab")
        adjacent = page.locator('[data-edit-cell="AI36"]')
        expect(adjacent).to_be_focused()
        page.keyboard.press("Space")
        expect(adjacent).to_have_attribute("data-symbol", "#")
        expect(adjacent).to_be_focused()
        press(control("edit-undo"))
        expect(adjacent).to_have_attribute("data-symbol", ".")
        expect(edge).to_have_attribute("data-symbol", "#")
        press(control("edit-undo"))
        expect(edge).to_have_attribute("data-symbol", ".")
    large = json.loads(editor.input_value())
    large["tokens"] = [{"at": "Z36", "art": "knight", "name": "守卫", "stride": 12}]
    large["environment"] = {"doors": [{"at": "AA36", "open": True}]}
    editor.fill(json.dumps(large, ensure_ascii=False))
    press(control("tactical-create"))
    press(control("tactical-open"))
    expect(page.locator(".tac-tile")).to_have_count(1296)
    press(page.locator(".tac-zoom").get_by_text("俯视", exact=True))
    press(page.get_by_role("button", name="聚焦"))
    press(page.locator('[data-mode="move"]'))
    dest = on_field(page, "AJ36")
    dest.scroll_into_view_if_needed()
    press(dest)
    expect(control("route-readout")).to_contain_text("Z36 → AA36 → AB36")
    expect(page.locator(".tac-hint")).to_contain_text("消耗 10 格")
    press(control("tactical-confirm"))
    expect(on_field(page, "AJ36", True)).to_have_count(1)
    page.close()
    assert not errors, errors
    print("PASS workshop", device, flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with local_server() as address, sync_playwright() as pw:
        chrome = pw.chromium.launch(channel="chrome", headless=True)
        try:
            for touch in (False, True):
                exercise(chrome, address, touch, args.out)
        finally:
            chrome.close()
