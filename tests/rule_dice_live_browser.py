"""Exercise all public check examples against HTTP with a touch viewport and a real card."""
import argparse
from pathlib import Path
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import local_server, launch_browser
from v3_browser_acceptance import button, register, choose_tool, snapshot
from rule_profile_browser import create
import rule_profiles


def exercise(page, base, out):
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(base)
    button(page, "D&D").click()
    button(page, "创建战役").click()
    register(page, "检定联调")
    dialog = page.get_by_role("dialog", name="创建战役")
    dialog.get_by_test_id("rule-profile-select").select_option("dnd3r")
    create(page, "海雾镇的来信")
    url = base + "api/rooms/" + page.url.rsplit("/", 1)[1] + "/action"
    el = page.get_by_test_id

    def act(op, **data):
        result = page.request.post(url, data={"id": str(uuid4()), "op": op, "data": data})
        assert result.ok, result.text()

    def roll():
        before = len(snapshot(page, base)["game"]["rolls"])
        with page.expect_response(
            lambda r: r.url.endswith("/action") and r.request.post_data_json["op"] == "game.roll"
        ) as info:
            el("dice-roll-submit").click()
        response = info.value
        assert response.ok, (response.request.post_data_json, response.text())
        rolls = snapshot(page, base)["game"]["rolls"]
        assert len(rolls) == before + 1
        return rolls[-1]

    act("game.card_create", name="菲奥娜")
    act("game.st", text=".st 力量12 敏捷11 侦查55 射击3 SAN60")
    choose_tool(page, "角色")
    page.locator(".stat-cell").filter(has_text="射击").click()
    expect(page.get_by_label("选择属性或技能", exact=True)).to_have_value("射击")
    total = 0
    profiles = ["dnd3r", "coc6", "dnd5r", "pf2e", "fate", "pbta", "dnd5e", "coc7", "custom"]
    for profile in profiles:
        if profile != "dnd3r":
            data = {"ruleset": rule_profiles.family(profile), "ruleProfile": profile}
            if profile == "custom":
                data["customRules"] = rule_profiles.CUSTOM_EXAMPLE
            act("room.settings", **data)
        guide = snapshot(page, base)["ruleGuide"]
        assert guide["profile"] == profile
        if not guide["configured"]:
            el("show-rule-checks").click()
        heading = guide["name"]
        if profile == "custom" and guide["rule"] != heading:
            heading = "桌规 · " + guide["rule"]
        section = el("dice-rule-section")
        expect(section.locator("h3")).to_have_text(heading)
        for check in guide["checks"]:
            el("rule-check").select_option(check["id"])
            if "attribute" in check["params"]:
                key = "射击"
                if profile in ("coc6", "coc7"):
                    key = "力量" if check["attributeMode"] == "stat" else "侦查"
                    if check["id"] == "san":
                        key = "SAN"
                page.get_by_label("选择属性或技能", exact=True).select_option(key)
            for name, default in dict(target=2, modifier=1, threat=19, bonus="1", advantage="advantage").items():
                node = el("rule-" + name)
                if node.is_visible():
                    if name in ("bonus", "advantage"):
                        node.select_option(default)
                    else:
                        node.fill(str(check["example"].get(name, default)))
            if out and (profile, check["id"]) in [("dnd3r", "attack"), ("coc6", "resist"), ("custom", "sneak")]:
                expect(page.get_by_text("掷骰结果", exact=False)).to_have_count(0, timeout=8000)
                page.screenshot(path=out / (profile + "-phone.png"))
            assert section.evaluate("e => e.scrollWidth <= e.clientWidth")
            assert section.locator("form").evaluate("e => e.checkValidity()"), (profile, check)
            result = roll()
            assert result["ruleCheck"] == check["id"] and result["ruleProfile"] == profile
            assert result["ruleRevision"] == guide["revision"]
            total += 1
        el("rule-check").select_option("")
        el("rule-expression").fill("2d6+3")
        result = roll()
        assert result["result"] is None and result["system"] == "generic"
    assert not errors, errors
    assert total + len(profiles) == len(snapshot(page, base)["game"]["rolls"])
    print(f"Touch HTTP room passed {total} checks and {len(profiles)} free rolls, one record per command.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", type=Path)
    output = parser.parse_args().screenshots
    if output:
        output.mkdir(exist_ok=True, parents=True)
    with local_server() as site, sync_playwright() as pw:
        chrome = launch_browser(pw)
        page = chrome.new_page(viewport=dict(width=390, height=870), has_touch=True, is_mobile=True)
        page.set_default_timeout(6000)
        try:
            exercise(page, site, output)
        finally:
            chrome.close()
