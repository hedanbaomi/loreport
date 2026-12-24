"""Edition-aware encounter editing and cross-edition drafts on a disposable HTTP table."""
import argparse
import json
from pathlib import Path
from secrets import token_hex

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser, local_server
from tactical_browser import api, command
from v3_browser_acceptance import choose_tool


def verify(page, base, out):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    api(page, base, "register", dict(name="领航员" + str(page.viewport_size["width"]), password=token_hex(16)))
    rid = api(page, base, "rooms", dict(name="盐雾码头", ruleProfile="dnd3r"))["id"]
    path = "rooms/" + rid
    el = page.get_by_test_id

    def view():
        return api(page, base, path)

    def act(op, **data):
        return api(page, base, path + "/action", dict(op=op, data=data, id=token_hex(16)))

    sid = view()["me"]["id"]
    act("game.card_create", name="提灯人")
    act("game.st", card=sid, text=".st HP18 先攻3 攻击6")
    action = dict(name="刺剑", check="dnd", kind="damage", formula="1d6+3", range=5, attribute="攻击")
    act("game.change", card=sid, change=dict(kind="archive", key="战棋动作", value=json.dumps([action])))
    page.goto(base + "#room/" + rid)
    choose_tool(page, "战斗")
    el("encounter-new").click()
    el("encounter-name").fill("码头遇袭")
    page.get_by_label("选择参战角色").select_option(sid)
    el("encounter-add").click()
    form = page.locator(".enc-form")
    expect(form.get_by_text("卡上旧动作", exact=False)).to_be_visible()
    expect(form.get_by_label("先攻优劣势")).not_to_be_visible()
    expect(form.get_by_label("D&D 优劣势")).not_to_be_visible()
    expect(form.get_by_label("总是交 KP")).to_be_checked()
    form.get_by_label("总是交 KP").uncheck()
    form.get_by_label("重击威胁下界").fill("19")
    if out:
        page.screenshot(path=out / "3r-draft.png")
    sent, _ = command(page, "game.encounter_prepare", el("encounter-prepare"))
    assert sent["ruleRevision"] == view()["ruleGuide"]["revision"]
    saved = view()["game"]["encounters"]["drafts"][0]
    assert saved["ruleProfile"] == "dnd3r"
    stored = saved["units"][0]["actions"][0]
    assert stored["threat"] == 19 and not stored.get("manual")
    el("encounter-preview").click()
    expect(form).to_contain_text("重击威胁 19–20")
    expect(el("encounter-confirm")).to_be_enabled()

    act("room.settings", ruleProfile="dnd5r")
    expect(el("encounter-confirm")).to_have_count(0)
    el("encounter-preview").click()
    expect(el("encounter-confirm")).to_be_disabled()
    expect(el("encounter-edit")).to_be_disabled()
    expect(form).to_contain_text("属于其他规则版本")
    assert view()["game"]["encounters"]["drafts"][0]["id"] == saved["id"]

    act("room.settings", ruleProfile="coc6")
    expect(el("encounter-confirm")).to_have_count(0)
    el("encounter-new").click()
    el("encounter-add").click()
    form.get_by_text("＋ 添加动作").click()
    expect(form.get_by_label("CoC 奖惩骰")).not_to_be_visible()
    expect(form.get_by_label("重击威胁下界")).not_to_be_visible()
    expect(form).to_contain_text("6 版不使用奖惩骰")
    assert not errors, errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", type=Path)
    output = parser.parse_args().screenshots
    if output:
        output.mkdir(exist_ok=True, parents=True)
    with local_server() as site, sync_playwright() as pw:
        browser = launch_browser(pw)
        try:
            for width in [1350, 390]:
                page = browser.new_page(viewport=dict(width=width, height=880), has_touch=width == 390)
                page.set_default_timeout(5000)
                verify(page, site, output if width > 400 else None)
                page.close()
                print(f"Old card, 3R threat, stale draft and CoC6 controls passed at {width}px.")
        finally:
            browser.close()
