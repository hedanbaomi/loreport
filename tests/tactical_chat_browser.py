"""Real desktop and touch battle chat, using an isolated HTTP room and no provider."""

import argparse
import json
import os
import re
from pathlib import Path
from secrets import token_hex
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser, local_server
from tactical_browser import ASSETS, api, choose_tool, command, mode
from test_media import make_png


def chat(page):
    return page.get_by_test_id("battle-chat")


def editor(page):
    return page.get_by_test_id("composer-input")


def inside(page):
    page.wait_for_function("""() => {
      const box = document.querySelector('.battle-chat').getBoundingClientRect();
      const body = document.querySelector('.tac-modal .modal-body').getBoundingClientRect();
      return box.width > 60 && box.height > 25 && box.x >= body.x && box.y >= body.y
        && box.right <= Math.min(innerWidth, body.right) + 1
        && box.bottom <= Math.min(innerHeight, body.bottom) + 1;
    }""")


def drag(page, dx, dy, touch=False):
    handle = chat(page).get_by_test_id("battle-chat-grip").bounding_box()
    x, y = handle["x"] + 16, handle["y"] + handle["height"] / 2
    if touch:
        cdp = page.context.new_cdp_session(page)
        for kind, pts in [("touchStart", [{"x": x, "y": y}]),
                          ("touchMove", [{"x": x + dx, "y": y + dy}]), ("touchEnd", [])]:
            cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": pts})
        cdp.detach()
    else:
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + dx, y + dy, steps=6)
        page.mouse.up()
    inside(page)


def exercise(browser, base, out):
    errors = []
    kp = browser.new_page(viewport={"width": 1440, "height": 900})
    pl = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    observer = browser.new_page(viewport={"width": 1230, "height": 850})
    for page, name in [(kp, "雾港主持"), (pl, "星灯"), (observer, "海鸥")]:
        page.set_default_timeout(7500)
        page.on("pageerror", lambda error: errors.append(str(error)))
        api(page, base, "register", {"name": name, "password": token_hex(16)})
    rid = api(kp, base, "rooms", {"name": "雾港夜巡", "ruleset": "dnd"})["id"]
    path = "rooms/" + rid

    def view(page=kp):
        return api(page, base, path)

    def act(op, **data):
        return api(kp, base, path + "/action", {"id": uuid4().hex, "op": op, "data": data})

    def shot(page, name):
        if out:
            expect(page.locator("#toast-layer .toast")).to_have_count(0, timeout=9000)
            page.wait_for_timeout(300)
            page.screenshot(path=out / f"battle-chat-{name}.png")

    for guest in (pl, observer):
        api(guest, base, "join", {"invite": view()["invite"]})
    act("seat.update", seat=view(observer)["me"]["id"], role="observer")
    owner = view(pl)["me"]["id"]
    channel = act("thread.create", members=[owner], name="只给星灯")["channel"]
    act("chat.send", channel=channel, text="私聊暗号不要公开")
    act("chat.send", channel="ooc", text="场外休息几分钟")
    act("game.card_create", seat=owner, id=owner, name="巡林客")
    spec = json.loads((ASSETS / "harbor.json").read_text("utf-8"))
    units = []
    for i, token in enumerate(spec["tokens"]):
        token["initiative"] = f"actor-{i}"
        if i == 0:
            token["name"] = "巡林客"
        if i == 1:
            token["name"] = "守夜人"
        units.append(dict(id=token["initiative"], name=token["name"], score=21 if i == 1 else 20 - i))
    units[0].update(seat=owner, card=owner)
    act("game.unit_batch", units=units)
    sid = act("scene.tactical", **spec)["id"]
    act("game.mode", mode="combat")
    act("game.next")
    for page in (kp, pl, observer):
        page.goto(base + "#room/" + rid)
        expect(editor(page)).to_be_attached()
        if page == kp:
            page.get_by_label("私聊和终端").select_option(channel)
            expect(page.get_by_test_id("main-timeline")).to_contain_text("私聊暗号")
            editor(page).fill("只发给星灯的草稿")
            page.get_by_test_id("composer-mention-select").select_option(owner)
            page.get_by_test_id("composer-image-input").set_input_files(
                {"name": "private-draft.png", "mimeType": "image/png", "buffer": make_png()})
            expect(page.get_by_test_id("composer-attach-item")).to_have_count(1)
            expect(page.get_by_test_id("composer-send")).to_be_enabled()
        elif page == pl:
            editor(page).fill("场内未写完")
            page.get_by_test_id("table-channel-toggle").tap()
            page.get_by_role("button", name="场外", exact=True).click()
            editor(page).fill("场外未写完")
        choose_tool(page, "战斗")
        page.get_by_test_id("tactical-open").click()
        inside(page)
        expect(chat(page)).to_be_visible()
        expect(chat(page)).not_to_contain_text("私聊暗号")
        expect(chat(page)).not_to_contain_text("场外休息")
        assert chat(page).bounding_box()["x"] < 60
        assert chat(page).bounding_box()["y"] > page.viewport_size["height"] * .42
        expect(page.get_by_test_id("main-timeline")).to_have_count(1)
        expect(editor(page)).to_have_count(1)
        expect(chat(page).get_by_test_id("composer-input")).to_be_attached()
        expect(chat(page).get_by_test_id("composer-mode-ooc")).to_be_hidden()
    expect(editor(observer)).to_be_disabled()
    expect(observer.get_by_test_id("composer-send")).to_be_hidden()
    expect(chat(pl).locator(".battle-chat-proxy")).to_be_hidden()
    expect(chat(observer).locator(".battle-chat-proxy")).to_be_hidden()
    expect(editor(pl)).to_have_value("场内未写完")
    expect(editor(kp)).to_have_value("")
    expect(chat(kp).get_by_test_id("composer-attach-item")).to_have_count(0)
    expect(chat(kp).locator(".mention-chip")).to_have_count(0)
    npc = chat(kp).get_by_role("button", name="代演 守夜人")
    sent, _ = command(kp, "game.proxy", npc)
    assert sent == {"id": "actor-1"}
    undo = chat(kp).get_by_role("button", name="退出代演")
    expect(undo).to_be_visible()
    expect(chat(kp).get_by_test_id("composer-portrayal-select")).to_be_disabled()
    editor(kp).fill("桥下有人！把灯往左照。")
    sent, _ = command(kp, "chat.send", kp.get_by_test_id("composer-send"))
    assert sent == {"text": "桥下有人！把灯往左照。", "channel": "ic", "as": "守夜人"}
    for page in (pl, observer):
        line = chat(page).locator(".msg-card").filter(has_text="桥下有人")
        expect(line.locator(".msg-identity")).to_have_text("守夜人")
        expect(line).to_contain_text("NPC")
    editor(pl).fill("看见了，我来掩护你。")
    editor(pl).dispatch_event("compositionstart")
    editor(pl).press("Enter")
    editor(pl).dispatch_event("compositionend")
    expect(editor(pl)).to_have_value(re.compile("^看见了，我来掩护你。"))
    assert not [e for e in view()["events"] if "我来掩护" in e["text"]]
    editor(pl).fill("看见了，我来掩护你。")
    with pl.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/action")) as sending:
        editor(pl).press("Enter")
    assert sending.value.ok and sending.value.request.post_data_json["data"]["channel"] == "ic"
    expect(editor(pl)).to_have_value("")
    expect(chat(kp).locator(".msg-card").filter(has_text="我来掩护").locator(".msg-identity")).to_have_text("巡林客")
    messages = [e for e in view()["events"] if e["channel"] == "ic"]
    assert [(e["portrayal"], e["identity"]) for e in messages] == [("npc", "守夜人"), ("character", "巡林客")]
    assert view()["game"]["current"] == "actor-1"
    shot(kp, "desktop")
    shot(pl, "phone")
    print("PASS in-character chat, NPC, observer, DM/OOC isolation and IME", flush=True)

    zoom = pl.locator(".tac-zoom").get_by_text("格号")
    zoom.tap()
    expect(pl.locator(".tac-plane.is-labelled")).to_have_count(1)
    zoom.tap()
    mode(pl, "move")
    fold = pl.get_by_test_id("battle-chat-toggle")
    expect(fold).to_have_attribute("aria-expanded", "false")
    mode(pl, "inspect")
    expect(fold).to_have_attribute("aria-expanded", "true")
    editor(pl).fill("守住栈桥")
    fold.tap()
    expect(editor(pl)).to_be_hidden()
    act("chat.send", channel="ooc", text="场外补充")
    act("chat.send", channel=channel, text="私信补充")
    act("chat.send", channel="ic", text="小心礁石！", mentions=[owner])
    count = chat(pl).locator(".battle-chat-count")
    expect(count).to_be_visible()
    expect(count).to_have_text("1")
    shot(pl, "minimized")
    fold.tap()
    expect(count).to_be_hidden()
    expect(chat(pl)).to_contain_text("小心礁石")
    expect(chat(pl)).not_to_contain_text("私信补充")
    expect(editor(pl)).to_have_value("守住栈桥")
    initial = chat(pl).bounding_box()
    drag(pl, 62, -180, touch=True)
    pl.wait_for_function("y => document.querySelector('.battle-chat').getBoundingClientRect().top < y - 100", arg=initial["y"])
    assert chat(pl).bounding_box()["x"] > initial["x"] + 30
    mode(pl, "move")
    expect(fold).to_have_attribute("aria-expanded", "true")
    mode(pl, "inspect")
    for w, h in ((320, 568), (844, 390), (390, 844)):
        pl.set_viewport_size({"width": w, "height": h})
        inside(pl)
    initial = chat(kp).bounding_box()
    drag(kp, 560, -400)
    moved = chat(kp).bounding_box()
    assert moved["x"] > initial["x"] + 500 and moved["y"] < initial["y"] - 300
    command(kp, "game.proxy", undo)
    expect(npc).to_be_visible()
    act("chat.send", channel="ic", text="火把熄灭，海面归于平静。")
    expect(chat(kp)).to_contain_text("火把熄灭")
    assert chat(kp).bounding_box() == moved
    assert view()["game"]["current"] == "actor-1"
    drag(kp, 660, -145)
    grip = kp.get_by_test_id("battle-chat-grip")
    grip.press("Home")
    assert chat(kp).bounding_box() == initial
    grip.press("ArrowRight")
    assert chat(kp).bounding_box()["x"] > initial["x"]
    kp.keyboard.press("Escape")
    expect(chat(kp)).to_have_count(0)
    expect(kp.get_by_label("私聊和终端")).to_have_value(channel)
    expect(editor(kp)).to_have_value("只发给星灯的草稿")
    expect(kp.get_by_test_id("composer-attach-item")).to_have_count(1)
    expect(kp.locator(".mention-chip")).to_contain_text("星灯")
    expect(kp.get_by_test_id("main-timeline")).to_contain_text("私信补充")
    expect(kp.get_by_test_id("main-timeline")).not_to_contain_text("火把熄灭")
    kp.get_by_test_id("tactical-open").click()
    expect(editor(kp)).to_have_value("")
    act("game.next")
    expect(chat(kp).locator(".battle-chat-proxy")).to_be_hidden()
    # Lose only the acknowledgement. The retry must reuse the main composer's
    # action ID even as the first copy arrives via the long poll.
    attempts = []

    def lose_first_receipt(route):
        payload = route.request.post_data_json
        if payload["op"] == "chat.send":
            attempts.append(payload)
            if len(attempts) == 1:
                assert route.fetch().ok
                route.abort("failed")
                return
        route.continue_()

    url = f"**/api/{path}/action"
    pl.route(url, lose_first_receipt)
    editor(pl).fill("看这张布防图。")
    chat(pl).get_by_test_id("composer-mention-select").select_option(view()["me"]["id"])
    chat(pl).get_by_test_id("composer-image-input").set_input_files(
        {"name": "harbor-plan.png", "mimeType": "image/png", "buffer": make_png(42, 24)})
    expect(chat(pl).get_by_test_id("composer-attach-item")).to_have_count(1)
    chat(pl).get_by_test_id("composer-send").click()
    expect(editor(pl)).to_have_value("")
    pl.unroute(url, lose_first_receipt)
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert attempts[0]["id"] and attempts[0]["data"]["mentions"] == [view()["me"]["id"]]
    line = chat(kp).locator(".msg-card").filter(has_text="看这张布防图")
    expect(line.get_by_test_id("msg-attachments").locator("img")).to_have_count(1)
    sent, = [e for e in view()["events"] if "看这张布防图" in e["text"]]
    assert sent["channel"] == "ic" and sent["attachments"][0]["name"] == "harbor-plan.png"
    assert not any("private-draft" in str(e) for e in view()["events"])
    editor(pl).fill("守住栈桥")
    print("PASS private drafts with mentions and attachments, retry after a lost message receipt", flush=True)
    act("game.mode", mode="free")
    act("scene.deactivate", scene=sid)
    for page in (kp, pl, observer):
        expect(chat(page)).to_have_count(0)
        expect(page.get_by_test_id("main-timeline")).to_have_count(1)
        expect(editor(page)).to_have_count(1)
    choose_tool(pl, "记录")
    expect(editor(pl)).to_have_value("场外未写完")
    expect(editor(pl)).to_be_visible()
    switcher = pl.get_by_test_id("table-channel-toggle")
    switcher.click()
    expect(switcher).to_have_attribute("aria-expanded", "true")
    pl.get_by_role("button", name="场内", exact=True).click()
    expect(editor(pl)).to_have_value("守住栈桥")
    expect(editor(kp)).to_have_value("只发给星灯的草稿")
    assert not errors, errors
    for page in (kp, pl, observer):
        page.close()
    print("PASS minimize, new messages, mouse + touch, rotation, player protection and draft restoration", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with local_server() as address, sync_playwright() as pw:
        chromium = (pw.chromium.launch(executable_path=os.environ["CHROMIUM"], headless=True)
                    if os.environ.get("CHROMIUM") else launch_browser(pw))
        try:
            exercise(chromium, address, args.out)
        finally:
            chromium.close()
