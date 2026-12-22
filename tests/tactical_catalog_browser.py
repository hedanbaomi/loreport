"""Chrome acceptance for an existing four-action template and a longer original card."""

import argparse
import os
from pathlib import Path
from secrets import token_hex
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser, local_server
from tactical_browser import api, command, mode, on_field
from test_battle_catalog import sheet
from v3_browser_acceptance import choose_tool


def exercise(browser, base, out):
    kp = browser.new_page(viewport=dict(width=1366, height=820))
    pl = browser.new_page(
        viewport=dict(width=1440, height=900), has_touch=True, is_mobile=True
    )
    errors = []
    for page, name in [(kp, "主持"), (pl, "旅人")]:
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(7000)
        api(page, base, "register", {"name": name, "password": token_hex(16)})
    rid = api(kp, base, "rooms", {"name": "霜色庭院", "ruleset": "dnd"})["id"]
    path = "rooms/" + rid

    def act(op, **data):
        return api(
            kp, base, path + "/action", {"id": uuid4().hex, "op": op, "data": data}
        )

    def shot(page, name):
        if out:
            expect(page.locator("#toast-layer .toast")).to_have_count(0)
            page.mouse.move(0, 0)
            page.screenshot(path=out / (name + ".png"))

    api(pl, base, "join", {"invite": api(kp, base, path)["invite"]})
    player = api(pl, base, path)["me"]["id"]
    act("game.card_create", seat=player, id=player, name="青岚")
    act(
        "game.import",
        card=player,
        text="HP: 42\nHP_MAX: 50\n法术攻击: +8\n法术DC: 16\n三环法术位: 2",
    )
    archive = sheet()
    names = ["火焰箭", "火球术", "催眠图纹", "塔莎心灵鞭笞"]
    for old, new in zip(("星弓", "夜曲", "幻色", "低语"), names):
        archive["法术"] = archive["法术"].replace(old, new)
    for section in ("法术", "能力"):
        act(
            "game.change",
            card=player,
            change=dict(kind="archive", key=section, value=archive[section]),
        )
    actions = [
        dict(
            name=names[0],
            origin="spell",
            kind="damage",
            check="dnd",
            attribute="法术攻击",
            range=120,
            formula="2d10",
        ),
        dict(
            name=names[1],
            origin="spell",
            kind="damage",
            check="manual",
            range=150,
            formula="8d6",
            notes="敏捷豁免，成功伤害减半。",
            resource="三环法术位",
            cost=1,
        ),
        dict(
            name=names[2],
            origin="spell",
            kind="control",
            check="manual",
            range=120,
            notes="感知豁免，由主持判断影响范围。",
        ),
        dict(
            name=names[3],
            origin="spell",
            kind="damage",
            check="manual",
            range=90,
            formula="3d6",
            notes="智力豁免。",
        ),
    ]
    draft = act(
        "game.encounter_prepare",
        version=1,
        name="庭院遭遇",
        map=dict(
            version=1,
            name="霜色庭院",
            rows=["......", ".....#", "......", "....+.", "......"],
            theme="hall",
            scale=5,
            unit="尺",
            fog=False,
        ),
        units=[
            dict(
                card=player,
                at="B3",
                score=18,
                side="party",
                art="mage",
                actions=actions,
            ),
            dict(
                name="守卫",
                at="E3",
                score=10,
                side="hostile",
                art="warden",
                core={"HP": 46, "HP_MAX": 46, "AC": 14},
                actions=[],
            ),
        ],
    )
    act("game.encounter_confirm", id=draft["id"], revision=draft["revision"])
    act("game.mode", mode="combat")
    act("game.next")
    for page in (kp, pl):
        page.goto(base + "#room/" + rid)
        choose_tool(page, "战斗")
        page.get_by_test_id("tactical-open").click()
        expect(on_field(page, "B3", True)).to_be_visible()

    picker = pl.get_by_test_id("encounter-action")
    confirm = pl.get_by_test_id("tactical-confirm")
    hint = pl.locator(".tac-hint")
    expect(picker.locator("option")).to_have_count(28)
    expect(
        kp.locator(".tac-modal").get_by_test_id("encounter-action").locator("option")
    ).to_have_count(5)
    expect(pl.locator(".tac-quick-actions button")).to_have_text(names)
    expect(picker).not_to_contain_text("烈焰")
    expect(pl.locator(".tac-dice")).to_have_count(0)
    expect(pl.locator(".tac-source")).to_contain_text("烈焰")
    shot(pl, "actions-desktop")
    pl.locator('[data-skill="0"]').click()
    expect(hint).to_contain_text("法术攻击 +8")
    expect(hint).to_contain_text("2d10")
    on_field(pl, "E3", True).click()
    expect(confirm).to_be_enabled()
    expect(confirm).to_contain_text("使用")
    mode(pl, "custom")
    expect(pl.locator(".tac-dice")).to_be_visible()
    mode(pl, "inspect")
    first = api(kp, base, path)["game"]

    def cancel():
        command(
            kp,
            "game.encounter_rule",
            kp.locator(".tac-modal").get_by_test_id("encounter-cancel"),
        )
        expect(picker.locator('option[value="1"]')).to_be_enabled()

    for index, to in [(1, "D3"), (2, "D4"), (3, "E3")]:
        pl.locator(f'[data-skill="{index}"]').click()
        expect(pl.locator(".tac-dice")).to_have_count(0)
        expect(confirm).to_contain_text("交主持裁定")
        expect(hint).to_contain_text("豁免")
        on_field(pl, to, index == 3).click()
        expect(confirm).to_be_enabled()
        if index == 1:
            shot(pl, "spell-target")
        sent, reply = command(pl, "game.encounter_act")
        assert reply["status"] == "manual" and sent["action"] == index
        assert sent["to"] == to and ("target" in sent) == (index == 3)
        assert not set(sent) & {"formula", "attribute", "range", "dc"}
        expect(
            kp.locator(".tac-modal").get_by_test_id("encounter-rulings")
        ).to_contain_text(names[index])
        if index == 1:
            expect(kp.locator(".tac-rulings")).to_contain_text("8d6")
            shot(kp, "keeper-ruling")
        cancel()

    pl.set_viewport_size(dict(width=390, height=844))
    shot(pl, "actions-phone")
    picker.select_option(value="card:凝滞")
    on_field(pl, "E3", True).tap()
    expect(confirm).to_be_enabled()
    shot(pl, "feature-phone")
    sent, result = command(pl, "game.encounter_act")
    assert (
        result["status"] == "manual"
        and sent["cardAction"] == "凝滞"
        and "action" not in sent
    )
    expect(
        kp.locator(".tac-modal").get_by_test_id("encounter-rulings")
    ).to_contain_text("凝滞")
    cancel()
    picker.select_option(value="card:屏障")
    expect(confirm).to_be_disabled()
    expect(hint).to_contain_text("等待主持")
    act("game.reaction", seat=player, reason="受到攻击")
    expect(pl.locator(".tac-round")).to_contain_text("响应")
    picker.select_option(value="card:屏障")
    on_field(pl, "B3", True).tap()
    expect(confirm).to_be_enabled()
    shot(pl, "reaction-phone")
    sent, reply = command(pl, "game.encounter_act")
    assert reply["status"] == "manual" and sent["cardAction"] == "屏障"
    cancel()
    act("game.reaction", complete=True)
    final = api(kp, base, path)["game"]
    for key in ("cards", "rolls", "current", "ended"):
        assert first[key] == final[key], key
    assert not errors, errors
    for page in (kp, pl):
        page.close()
    print(
        "PASS tactical catalog: old template, 27 choices, GM saves, feature, guarded reaction, no early cost"
    )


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
            exercise(chrome, address, args.out)
        finally:
            chrome.close()
