"""Exercise the redesigned campaign desk with a real server and isolated DB."""

import argparse
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import local_server
from v2_browser_acceptance import launch_browser


def acceptance(base, browser, screenshots=None):
    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
    guest = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    page, mobile = ctx.new_page(), guest.new_page()
    errors = []
    for tab in (page, mobile):
        tab.on("pageerror", lambda error: errors.append(str(error)))
        tab.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status >= 400 else None)

    def screenshot(tab, name):
        if screenshots:
            screenshots.mkdir(parents=True, exist_ok=True)
            tab.screenshot(path=screenshots / f"desk-{name}.png", animations="disabled")

    def register(tab, name):
        tab.get_by_role("button", name="登录入席").click()
        tab.get_by_role("button", name="注册", exact=True).click()
        tab.get_by_label("账号名").fill(name)
        tab.get_by_label("密码", exact=True).fill("journal-browser-fixture")
        tab.get_by_role("button", name="创建账号").click()
        expect(tab.get_by_role("heading", name="我的战役")).to_be_visible()

    try:
        redirect = ctx.request.get(base + "v3?from=table", max_redirects=0)
        assert redirect.status == 302 and redirect.headers["location"] == "/v3/?from=table"
        for tab in (page, mobile):
            tab.goto(base + "v3/")
            expect(tab.get_by_role("button", name="登录入席")).to_be_visible()
            expect(tab.locator(".masthead").get_by_test_id("ui-switcher")).to_be_visible()
            expect(tab.get_by_test_id("ui-switch-v3")).to_have_attribute("aria-current", "page")
            expect(tab.get_by_test_id("ui-switch-classic")).to_be_visible()
            expect(tab.get_by_test_id("ui-switch-v2")).to_be_visible()
            expect(tab.locator("#desk a[href^='/v3']")).to_have_count(0)
            tab.locator(".island-art").evaluate("img => img.decode()")
            tab.evaluate("document.fonts.ready")
            tab.get_by_role("button", name="查看系缆栈桥").click()
            expect(tab.get_by_label("当前地点")).to_have_text("系缆栈桥")
            tab.get_by_role("button", name="检查缆绳").click()
            expect(tab.locator(".roll-result")).to_contain_text(" + 2 = ")
            tab.locator(".site-tab").filter(has_text="潮线灯塔").click()
            expect(tab.locator(".roll-result")).to_be_empty()
            assert tab.evaluate("document.documentElement.scrollWidth <= innerWidth")
        screenshot(page, "landing")
        screenshot(mobile, "mobile")
        for width in (320, 768, 820, 1024, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        page.get_by_role("button", name="登录入席").click()
        expect(page.get_by_role("dialog", name="账号入口")).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.get_by_role("dialog")).to_have_count(0)

        register(page, "守夜人")
        page.get_by_role("link", name="我的 AI").click()
        expect(page.locator(".lobby-agent-feedback")).not_to_have_text("正在加载…")
        page.get_by_role("link", name="战役目录").click()
        page.get_by_role("button", name="创建战役", exact=True).click()
        dialog = page.get_by_role("dialog")
        dialog.get_by_label("战役名称").fill("潮汐档案")
        dialog.get_by_label("规则系统").select_option("coc")
        dialog.get_by_role("button", name="创建并入席").click()
        expect(page.get_by_role("heading", name="潮汐档案")).to_be_visible()
        expect(page.get_by_role("button", name="战斗", exact=True)).to_have_count(0)
        page.get_by_role("button", name="邀请码", exact=True).click()
        invite = page.get_by_role("dialog").locator("code").inner_text()
        page.get_by_role("button", name="关闭弹窗").click()
        room_hash = page.evaluate("location.hash")
        assert page.locator("#studio-link").get_attribute("href").endswith(room_hash)
        assert page.locator("#classic-link").get_attribute("href").endswith(room_hash)
        assert page.locator("#v3-link").get_attribute("href").endswith(room_hash)
        expect(page.get_by_test_id("ui-switch-v3")).to_have_attribute("aria-current", "page")
        expect(page.locator("#desk a[href^='/v3']")).to_have_count(0)

        register(mobile, "记录员")
        mobile.get_by_role("button", name="凭邀请入席").click()
        mobile.get_by_role("dialog").get_by_label("邀请码").fill(invite)
        mobile.get_by_role("button", name="加入房间").click()
        expect(mobile.get_by_role("heading", name="潮汐档案")).to_be_visible()
        input_box = mobile.get_by_test_id("composer-input")
        input_box.fill("我摊开海图，检查潮沟上的铅笔标记。")
        mobile.get_by_test_id("composer-send").click()
        expect(page.get_by_test_id("main-timeline")).to_contain_text("检查潮沟")
        page.get_by_test_id("composer-input").fill("港口的钟敲了三下，潮水开始回落。")
        page.get_by_test_id("composer-send").click()
        expect(mobile.get_by_test_id("main-timeline")).to_contain_text("潮水开始回落")
        assert mobile.evaluate("document.documentElement.scrollWidth <= innerWidth")
        screenshot(page, "room")
        screenshot(mobile, "room-mobile")

        page.get_by_role("button", name="骰盘", exact=True).click()
        dice_field = page.locator(".field input, .field select").first
        dice_field.focus()
        focus_style = dice_field.evaluate(
            """el => {
              const cs = getComputedStyle(el);
              return {
                action: getComputedStyle(document.documentElement).getPropertyValue("--action").trim(),
                borderColor: cs.borderColor,
                boxShadow: cs.boxShadow,
              };
            }"""
        )
        assert focus_style["action"], focus_style
        assert focus_style["boxShadow"] != "none", focus_style
        page.get_by_test_id("dice-roll-submit").click()
        expect(page.get_by_test_id("roll-entry").first).to_be_visible()
        page.get_by_role("button", name="角色卡册", exact=True).click()
        page.get_by_test_id("sheet-create-self").click()
        page.get_by_role("button", name="确认创建").click()
        expect(page.get_by_test_id("coc-vitals")).to_be_visible()
        page.get_by_role("button", name="地图与线索", exact=True).click()
        expect(page.get_by_test_id("panel-scenes")).to_be_visible()
        page.get_by_role("button", name="团务", exact=True).click()
        expect(page.get_by_test_id("studio-settings-card")).to_be_visible()
        page.get_by_role("button", name="桌面记录", exact=True).click()
        page.get_by_role("button", name="新建私聊").click()
        page.get_by_label("频道名称（选填）").fill("灯塔线索")
        page.get_by_label("记录员", exact=True).check()
        page.get_by_role("button", name="创建私聊", exact=True).click()
        expect(page.get_by_label("当前频道")).to_contain_text("灯塔线索")
        page.get_by_test_id("composer-input").fill("私聊记录")
        page.get_by_test_id("composer-send").click()
        expect(page.get_by_test_id("main-timeline")).to_contain_text("私聊记录")
        assert page.get_by_label("当前频道").input_value().startswith("dm/")
        for width in (320, 820, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), f"V3 room overflow at {width}px"
        # Exercise top-bar 3-way switcher V3 -> V2 -> Classic -> V3 preserving room hash
        page.get_by_test_id("ui-switch-v2").click()
        page.wait_for_function("() => location.pathname === '/v2/'")
        expect(page.get_by_test_id("room-shell")).to_be_visible()
        assert page.evaluate("location.hash") == room_hash
        expect(page.get_by_test_id("ui-switch-v2")).to_have_attribute("aria-current", "page")
        page.get_by_test_id("ui-switch-classic").click()
        page.wait_for_function("() => location.pathname === '/'")
        expect(page.locator("[data-room-name]")).to_have_text("潮汐档案")
        assert page.evaluate("location.hash") == room_hash
        expect(page.get_by_test_id("ui-switch-classic")).to_have_attribute("aria-current", "page")
        page.get_by_test_id("ui-switch-v3").click()
        page.wait_for_function("() => location.pathname === '/v3/'")
        expect(page.get_by_role("heading", name="潮汐档案")).to_be_visible()
        assert page.evaluate("location.hash") == room_hash
        expect(page.get_by_test_id("ui-switch-v3")).to_have_attribute("aria-current", "page")
        page.get_by_role("link", name="← 战役目录").click()
        expect(page.get_by_role("link", name="潮汐档案", exact=False)).to_be_visible()
        expect(page.locator("#desk a[href^='/v3']")).to_have_count(0)
        page.get_by_label("筛选战役状态").select_option("archived")
        expect(page.get_by_text("此筛选下没有战役。")).to_be_visible()
        page.get_by_label("筛选战役状态").select_option("active")
        expect(page.get_by_role("link", name="潮汐档案")).to_be_visible()
        screenshot(page, "directory")
        page.get_by_role("button", name="退出", exact=True).click()
        expect(page.get_by_role("button", name="登录入席")).to_be_visible()
        assert ctx.request.get(base + "api/me").json()["user"] is None
        assert not errors, errors
    finally:
        guest.close()
        ctx.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    with local_server() as base, sync_playwright() as p:
        browser = launch_browser(p)
        try:
            acceptance(base, browser, args.screenshots)
        finally:
            browser.close()
    print("Campaign desk desktop and mobile browser acceptance passed.")
