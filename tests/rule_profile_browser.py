"""Local Chrome acceptance for version selection and visual house rules."""

import json
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser, local_server
from v3_browser_acceptance import button, choose_tool, register, snapshot


def check_width(page, scope):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    assert scope.evaluate("e => e.scrollWidth <= e.clientWidth + 1")
    assert scope.locator(".rule-profile").evaluate(
        "e => getComputedStyle(e).display === 'grid' && e.scrollWidth <= e.clientWidth + 1"
    )


def save(page, card):
    with page.expect_response(
        lambda r: r.url.endswith("/action") and r.request.post_data_json["op"] == "room.settings"
    ) as saved:
        button(card, "保存团务设置").click()
    assert saved.value.ok, saved.value.text()
    return saved.value.request.post_data_json["data"]


def create(page, title):
    dialog = page.get_by_role("dialog", name="创建战役")
    dialog.get_by_label("战役名称").fill(title)
    with page.expect_response("**/api/rooms") as created:
        button(dialog, "创建并入桌").click()
    assert created.value.ok, created.value.text()
    expect(page.get_by_test_id("main-timeline")).to_be_visible()
    return created.value.request.post_data_json


def exercise(page, base, width):
    page.goto(base)
    choice = button(page, "D&D")
    pine = choice.evaluate("el => getComputedStyle(el).color")
    if width == 320:
        choice.tap()
    else:
        choice.click()
        choice.hover()
    expect(choice).to_have_attribute("aria-pressed", "true")
    expect(choice).to_have_css("background-color", pine)
    button(page, "创建战役").click()
    register(page, "版本测试" + str(width))
    dialog = page.get_by_role("dialog", name="创建战役")
    version = dialog.get_by_test_id("rule-profile-select")
    expect(version).to_have_value("dnd5e")
    version.select_option("dnd5r")
    check_width(page, dialog)
    assert create(page, "群山之巅")["ruleProfile"] == "dnd5r"
    assert snapshot(page, base)["ruleGuide"]["profile"] == "dnd5r"
    expect(page.locator(".rule-badge")).to_have_text("D&D 5R")
    page.get_by_role("link", name="返回战役大厅").click()
    expect(page.locator(".rule-slug")).to_have_text("D&D 5R")

    button(page, "创建战役").click()
    button(dialog, "自定义").click()
    for profile in ("pf2e", "fate", "pbta", "custom"):
        version.select_option(profile)
        expect(dialog.locator(".rp-custom")).to_have_count(int(profile == "custom"))
    button(dialog, "填入示例").click()
    dialog.get_by_label("桌规说明").fill("由主持解释代价。")
    checks = dialog.locator(".rp-check")
    checks.first.locator("summary").click()
    checks.first.get_by_label("结果", exact=True).first.fill("无声通过")
    check_width(page, dialog)
    checks.last.locator("summary").click()
    checks.last.get_by_label("单骰成功线").fill("4")
    button(dialog, "添加检定").click()
    checks.last.get_by_label("检定名称").fill("预感")
    checks.last.get_by_label("骰式").fill("1d100")
    checks.last.get_by_label("判定方式").select_option("low")
    checks.last.get_by_label("角色卡属性").select_option("target")
    checks.last.get_by_label("默认目标").fill("37")
    for method, name in (("manual", "天气"), ("high", "攀岩")):
        button(dialog, "添加检定").click()
        checks.last.get_by_label("检定名称").fill(name)
        checks.last.get_by_label("骰式").fill("2d6+1")
        checks.last.get_by_label("判定方式").select_option(method)
        checks.last.get_by_label("角色卡属性").select_option("add")
    expect(dialog.locator(".rp-preview")).to_contain_text("无声通过")
    dialog.locator(".rp-transfer summary").click()
    button(dialog, "导出到文本框").click()
    source = dialog.get_by_label("桌规 JSON")
    draft = json.loads(source.input_value())
    assert [c["method"] for c in draft["checks"]] == ["bands", "pool", "low", "manual", "high"]
    assert draft["checks"][1]["hitAt"] == 4
    assert draft["checks"][2]["defaultTarget"] == 37
    source.fill(json.dumps({**draft, "unknown": True}))
    button(dialog, "导入并替换表单").click()
    expect(dialog.locator(".rp-transfer")).to_contain_text("unknown")
    expect(checks).to_have_count(5)
    bad = json.loads(json.dumps(draft))
    bad["checks"][3]["defaultTarget"] = 3
    source.fill(json.dumps(bad))
    button(dialog, "导入并替换表单").click()
    expect(dialog.locator(".rp-transfer")).to_contain_text("defaultTarget")
    draft["notes"] = "主持解释代价，未经确认不重复掷骰。"
    source.fill(json.dumps(draft, ensure_ascii=False))
    button(dialog, "导入并替换表单").click()
    button(dialog, "CoC").click()
    version.select_option("coc6")
    button(dialog, "自定义").click()
    expect(dialog.get_by_label("桌规说明")).to_have_value(draft["notes"])
    dialog.get_by_label("规则名称").fill("山地追逐")
    assert create(page, "追风")["customRules"] == draft
    assert snapshot(page, base)["settings"]["customRules"] == draft

    choose_tool(page, "团务")
    card = page.get_by_test_id("studio-settings-card")
    notes = card.get_by_label("桌规说明")
    expect(notes).to_have_value(draft["notes"])
    check_width(page, card)
    notes.fill("这一段尚未保存")
    response = page.request.post(
        base + "api/rooms/" + page.url.rsplit("/", 1)[1] + "/action",
        data={"op": "room.settings", "data": {"publicLimit": 8}, "id": str(uuid4())},
    )
    assert response.ok, response.text()
    expect(button(card, "放弃并同步")).to_be_visible()
    expect(notes).to_have_value("这一段尚未保存")
    button(card, "放弃并同步").click()
    expect(notes).to_have_value(draft["notes"])
    card.get_by_label("私聊 AI 连发上限").fill("5")
    assert {"ruleProfile", "ruleset", "customRules"}.isdisjoint(save(page, card))
    assert snapshot(page, base)["settings"]["customRules"] == draft
    notes.fill("换一条约定")
    assert save(page, card)["customRules"]["notes"] == "换一条约定"
    assert snapshot(page, base)["ruleGuide"]["notes"] == "换一条约定"
    card.locator(".rp-transfer summary").click()
    card.get_by_label("桌规 JSON").fill('{"notes": "只保留叙事约定"}')
    button(card, "导入并替换表单").click()
    assert save(page, card)["customRules"]["checks"] == []
    assert snapshot(page, base)["ruleGuide"]["notes"] == "只保留叙事约定"
    notes.clear()
    assert save(page, card)["customRules"] is None
    assert not snapshot(page, base)["settings"].get("customRules")
    card.get_by_test_id("settings-ruleset-select").select_option("coc")
    card.get_by_test_id("rule-profile-select").select_option("coc6")
    assert save(page, card)["ruleProfile"] == "coc6"
    view = snapshot(page, base)
    assert view["ruleGuide"]["profile"] == "coc6" and view["settings"]["rule"] == "山地追逐"
    expect(page.locator(".rule-badge")).to_have_text("CoC 6版")


def legacy(page, base):
    page.route("**/api/rules", lambda r: r.fulfill(status=404, json={"error": "旧站"}))
    page.goto(base)
    button(page, "创建战役").click()
    register(page, "旧站兼容")
    expect(page.get_by_role("dialog")).to_contain_text("规则目录暂不可用")
    payload = create(page, "旧版规则")
    assert payload == {"name": "旧版规则", "ruleset": "coc", "rule": "CoC 7th"}


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as playwright:
        browser = launch_browser(playwright)
        errors = []
        for width in (1280, 320):
            page = browser.new_page(viewport={"width": width, "height": 800}, has_touch=width == 320)
            page.on("pageerror", lambda e: errors.append(str(e)))
            exercise(page, base, width)
            page.close()
            print(f"Rule profiles and custom settings passed at {width}px.")
        legacy(browser.new_page(), base)
        assert not errors, errors
        browser.close()
        print("Legacy catalog fallback passed.")
