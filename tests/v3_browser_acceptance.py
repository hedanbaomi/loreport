"""Exercise the redesigned campaign desk with a real server and isolated DB."""

import argparse
import re
from pathlib import Path
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import local_server
from v2_browser_acceptance import launch_browser


def acceptance(base, browser, screenshots=None):
    ctx = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=1)
    guest = browser.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    page, mobile = ctx.new_page(), guest.new_page()
    errors = []
    writes = []
    for tab in (page, mobile):
        tab.on("pageerror", lambda error: errors.append(str(error)))
        tab.on("response", lambda r: errors.append(f"{r.status} {r.url}") if r.status >= 400 else None)
        tab.on("request", lambda r: writes.append(r.method) if r.method != "GET" else None)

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

    def create(tab, name, ruleset):
        tab.get_by_role("button", name="创建战役", exact=True).click()
        dialog = tab.get_by_role("dialog")
        expect(dialog.get_by_label("规则系统")).to_have_value("coc")
        dialog.get_by_label("战役名称").fill(name)
        dialog.get_by_label("规则系统").select_option(ruleset)
        dialog.get_by_role("button", name="创建并入席").click()
        expect(tab.get_by_role("heading", name=name)).to_be_visible()

    def chapter(tab, title):
        return tab.get_by_role("navigation", name="房间工具").get_by_role(
            "button", name=title, exact=True
        )

    try:
        redirect = ctx.request.get(base + "v3?from=table", max_redirects=0)
        assert redirect.status == 302 and redirect.headers["location"] == "/v3/?from=table"
        for tab in (page, mobile):
            tab.goto(base + "v3/")
            expect(tab.get_by_role("button", name="登录入席")).to_be_visible()
            expect(tab.locator(".opening-rules")).to_contain_text("CoC")
            expect(tab.locator(".masthead").get_by_test_id("ui-switcher")).to_be_visible()
            expect(tab.get_by_test_id("ui-switch-v3")).to_have_attribute("aria-current", "page")
            expect(tab.get_by_test_id("ui-switch-classic")).to_be_visible()
            expect(tab.get_by_test_id("ui-switch-v2")).to_be_visible()
            expect(tab.locator("#desk a[href^='/v3']")).to_have_count(0)
            tab.get_by_role("img", name=re.compile("红斗篷")).evaluate("img => img.decode()")
            tab.evaluate("document.fonts.ready")
            assert tab.evaluate("""performance.getEntriesByType('resource').filter(
                r => r.name.endsWith('.webp')).map(r => r.name.split('/').pop())""") == ["citadel.webp"]
            screenshot(tab, "landing" if tab == page else "mobile")
            expect(tab.get_by_role("button", name="背景音乐")).to_have_attribute("aria-pressed", "false")
            if tab == page:
                tab.route("**/grove.webp", lambda route: route.abort(), times=1)
                tab.get_by_role("button", name="下一场景").click()
                expect(tab.get_by_role("button", name="查看暮星城")).to_have_attribute("aria-pressed", "true")
                expect(tab.get_by_text("场景插画加载失败，请重新选择。")).to_be_visible()
            for scene, paths in (
                ("暮星城", ("侧身穿过城门", "辨认信上的印章")),
                ("月隐之森", ("向白鹿伸出手", "追溯溪水的源头")),
                ("流沙星环", ("解读星环刻度", "沿着影子挖掘")),
            ):
                dot = tab.get_by_role("button", name="查看" + scene)
                dot.click()
                expect(dot).to_have_attribute("aria-pressed", "true")
                tab.get_by_role("button", name="场景试玩").click()
                trial = tab.get_by_role("dialog", name="场景试玩")
                expect(trial.get_by_role("heading", name=scene)).to_be_visible()
                if scene == "月隐之森" and tab == mobile:
                    screenshot(tab, "trial")
                for path in paths:
                    choice = trial.get_by_role("button", name=re.compile(path))
                    dc = int(choice.inner_text().split("难度 ")[1])
                    choice.click()
                    result = trial.get_by_role("status").inner_text()
                    roll = re.search(r"(\d+) \+ 2 = (\d+) · (成功|失败)", result)
                    assert roll, result
                    die, total = map(int, roll.groups()[:2])
                    assert 1 <= die <= 20 and die + 2 == total
                    assert (roll[3] == "成功") == (total >= dc)
                    trial.get_by_role("button", name="重新选择").click()
                    expect(trial.get_by_role("status")).to_be_empty()
                trial.get_by_role("button", name="关闭试玩").click()
            tab.get_by_role("button", name="下一场景").click()
            expect(tab.get_by_role("button", name="查看暮星城")).to_have_attribute("aria-pressed", "true")
            assert tab.evaluate("document.documentElement.scrollWidth <= innerWidth")
        assert not writes, "The guest encounter must stay local"
        for width in (320, 768, 820, 1024, 1440):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        music = page.get_by_role("button", name="背景音乐")
        music.click()
        expect(music).to_have_attribute("aria-pressed", "true")
        music.click()
        expect(music).to_have_attribute("aria-pressed", "false")
        page.reload()
        page.get_by_role("heading", name="幕间在线跑团桌").wait_for()
        page.keyboard.press("Tab")
        expect(page.get_by_role("link", name="跳至主内容")).to_be_focused()
        page.keyboard.press("Enter")
        expect(page.get_by_role("main")).to_be_focused()
        page.keyboard.press("Tab")
        expect(page.get_by_role("button", name="登录入席")).to_be_focused()
        page.keyboard.press("Enter")
        auth = page.get_by_role("dialog", name="账号入口")
        expect(auth).to_be_visible()
        expect(auth.get_by_label("账号名")).to_be_focused()
        auth.get_by_label("密码", exact=True).fill("cancelled-login")
        page.keyboard.press("Escape")
        expect(page.get_by_role("dialog")).to_have_count(0)
        page.get_by_role("button", name="登录入席").click()
        expect(auth.get_by_label("密码", exact=True)).to_be_empty()
        page.keyboard.press("Escape")

        register(page, "守夜人")
        screenshot(page, "lobby")
        page.get_by_role("link", name="我的 AI").click()
        expect(page.locator(".lobby-agent-feedback")).not_to_have_text("正在加载…")
        screenshot(page, "agents")
        page.get_by_role("link", name="战役目录").click()
        create(page, "潮汐档案", "coc")
        room_url = base + "api/rooms/" + page.url.rsplit("/", 1)[1]
        initial = ctx.request.get(room_url).json()
        assert not initial["events"] and not initial["modules"] and len(initial["seats"]) == 1
        page.get_by_role("button", name="录入剧本").click()
        script = page.get_by_role("dialog", name="新建模组 / 模板")
        script.get_by_label("名称", exact=True).fill("夜航")
        script.get_by_label("正文内容").fill("灯塔下有一间暗室")
        script.get_by_role("button", name="保存").click()
        expect(script).to_have_count(0)
        assert ctx.request.get(room_url).json()["modules"][0]["name"] == "夜航"
        expect(page.get_by_role("button", name="战斗", exact=True)).to_have_count(0)
        page.get_by_role("button", name="邀请码", exact=True).click()
        invitation = page.get_by_role("dialog", name="房间邀请码")
        invite = invitation.locator("code").inner_text()
        expect(invitation.get_by_role("button", name="关闭弹窗")).to_be_focused()
        page.keyboard.press("Tab")
        expect(invitation.get_by_role("button", name="复制")).to_be_focused()
        page.keyboard.press("Escape")
        expect(page.get_by_role("button", name="邀请码", exact=True)).to_be_focused()
        room_hash = page.evaluate("location.hash")
        assert page.locator("#studio-link").get_attribute("href").endswith(room_hash)
        assert page.locator("#classic-link").get_attribute("href").endswith(room_hash)
        assert page.locator("#v3-link").get_attribute("href").endswith(room_hash)
        expect(page.get_by_test_id("ui-switch-v3")).to_have_attribute("aria-current", "page")
        expect(page.locator("#desk a[href^='/v3']")).to_have_count(0)

        register(mobile, "记录员")
        screenshot(mobile, "lobby-mobile")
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
        assert not guest.request.get(room_url).json()["modules"]
        response = ctx.request.post(
            base + "api/agents", data={"name": "星罗", "requestId": str(uuid4())}
        )
        assert response.ok
        page.get_by_role("button", name="带 AI 入席").click()
        assignment = page.get_by_role("dialog", name="带 AI 入席")
        expect(assignment).to_contain_text("星罗")
        expect(assignment).to_contain_text("团友闲聊")
        assignment.get_by_label("新席位职能").select_option("pl")
        assignment.get_by_role("button", name="确认入席").click()
        expect(page.locator(".seat-register li")).to_have_count(3)
        [ai] = [s for s in ctx.request.get(room_url).json()["seats"] if s["kind"] == "ai"]
        assert ai["role"] == "pl" and ai["name"] == "星罗"
        expect(page.get_by_label("当前频道")).to_contain_text("终端 · 星罗")
        expect(mobile.get_by_label("当前频道")).not_to_contain_text("终端 · 星罗")
        page.get_by_role("button", name="点名 星罗").click()
        expect(page.locator(".mention-chip")).to_contain_text("@星罗")
        page.get_by_test_id("composer-input").fill("你认得这张星图吗？")
        with page.expect_response(lambda res: res.url == room_url + "/action") as sent:
            page.get_by_test_id("composer-send").click()
        assert sent.value.ok and sent.value.request.post_data_json["data"]["mentions"] == [ai["id"]]
        expect(mobile.get_by_test_id("main-timeline")).to_contain_text("这张星图")

        # A compact tool must not reset the active channel or discard its draft.
        input_box.fill("仍在整理场内线索")
        mobile.get_by_label("当前频道").select_option("ooc")
        expect(input_box).to_be_empty()
        input_box.fill("场外讨论草稿")
        chapter(mobile, "骰盘").click()
        expect(mobile.get_by_test_id("main-timeline")).to_be_hidden()
        expect(mobile.get_by_test_id("coc-bonus-bar")).to_be_visible()
        screenshot(mobile, "mobile-dice")
        chapter(mobile, "桌面记录").click()
        expect(input_box).to_have_value("场外讨论草稿")
        mobile.get_by_label("当前频道").select_option("ic")
        expect(input_box).to_have_value("仍在整理场内线索")
        mobile.get_by_role("button", name="席位", exact=True).click()
        expect(mobile.get_by_role("dialog")).to_contain_text("守夜人")
        mobile.keyboard.press("Escape")

        chapter(page, "骰盘").click()
        expect(page.get_by_test_id("main-timeline")).to_be_visible()
        expect(page.get_by_test_id("dnd-adv-bar")).to_have_count(0)
        screenshot(page, "dice")
        dice_field = page.locator(".field input, .field select").first
        dice_field.focus()
        input_box.fill("我回头确认门口的足迹。")
        mobile.get_by_test_id("composer-send").click()
        expect(page.get_by_test_id("main-timeline")).to_contain_text("门口的足迹")
        expect(dice_field).to_be_focused()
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
        chapter(page, "角色卡册").click()
        page.get_by_test_id("sheet-create-self").click()
        page.get_by_role("button", name="确认创建").click()
        expect(page.get_by_test_id("coc-vitals")).to_be_visible()
        screenshot(page, "sheet")
        chapter(page, "地图与线索").click()
        expect(page.get_by_test_id("panel-scenes")).to_be_visible()
        expect(page.get_by_test_id("main-timeline")).to_be_hidden()
        screenshot(page, "scenes")
        chapter(page, "团务").click()
        expect(page.get_by_test_id("studio-settings-card")).to_be_visible()
        screenshot(page, "studio")

        # Read history on the phone. New turns must not yank the reader to the
        # bottom, even when the journal is underneath a full-width tool.
        timeline = mobile.get_by_test_id("main-timeline")
        for i in range(12):
            result = ctx.request.post(
                base + "api/rooms/" + room_hash.split("/")[-1] + "/action",
                data={"id": f"history-{i}", "op": "chat.send",
                      "data": {"channel": "ic", "text": f"守灯日志第 {i} 页"}},
            )
            assert result.ok, result.text()
        expect(timeline).to_contain_text("守灯日志第 11 页")
        timeline.evaluate("node => { node.scrollTop = 0; }")
        jump = mobile.get_by_test_id("jump-to-bottom")
        expect(jump).to_be_visible()
        input_box.fill("重新检查灯塔的入口")
        chapter(mobile, "地图与线索").click()
        page.get_by_test_id("composer-input").fill("岛上有人发来两道灯光信号。")
        page.get_by_test_id("composer-send").click()
        expect(timeline).to_contain_text("两道灯光信号")
        chapter(mobile, "桌面记录").click()
        expect(mobile.get_by_test_id("jump-unread-badge")).to_contain_text("1 条新消息")
        assert timeline.evaluate("node => node.scrollTop") < 30
        expect(input_box).to_have_value("重新检查灯塔的入口")
        jump.click()
        expect(jump).to_be_hidden()
        mobile.get_by_role("button", name="搜索消息").click()
        mobile.get_by_label("筛选频道消息").fill("两道灯光信号")
        expect(timeline.get_by_test_id("timeline-message").filter(visible=True)).to_have_count(1)
        mobile.get_by_role("button", name="搜索消息").click()

        chapter(page, "桌面记录").click()
        page.get_by_role("button", name="新建私聊").click()
        page.get_by_label("频道名称（选填）").fill("灯塔线索")
        page.get_by_label("记录员", exact=True).check()
        page.get_by_role("button", name="创建私聊", exact=True).click()
        expect(page.get_by_label("当前频道")).to_contain_text("灯塔线索")
        page.get_by_test_id("composer-input").fill("私聊记录")
        page.get_by_test_id("composer-send").click()
        expect(page.get_by_test_id("main-timeline")).to_contain_text("私聊记录")
        assert page.get_by_label("当前频道").input_value().startswith("dm/")
        expect(mobile.get_by_test_id("main-timeline")).not_to_contain_text("私聊记录")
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
        search = page.get_by_label("搜索战役")
        search.fill("未命中的标题")
        expect(page.get_by_text("没找到符合条件的战役。")).to_be_visible()
        search.fill("潮汐")
        expect(page.get_by_role("link", name="潮汐档案")).to_be_visible()
        page.get_by_role("link", name="继续战役").click()
        expect(page.get_by_role("heading", name="潮汐档案")).to_be_visible()
        assert page.evaluate("location.hash") == room_hash
        page.get_by_role("link", name="← 战役目录").click()
        create(page, "群星坠落之夜", "dnd")
        page.set_viewport_size({"width": 320, "height": 700})
        for title in ("桌面记录", "骰盘", "角色卡册", "战斗", "地图与线索", "团务"):
            expect(chapter(page, title)).to_be_in_viewport(ratio=1)
        chapter(page, "骰盘").click()
        expect(page.get_by_test_id("dnd-adv-bar")).to_be_visible()
        expect(page.get_by_test_id("coc-bonus-bar")).to_have_count(0)
        chapter(page, "战斗").click()
        expect(page.get_by_test_id("panel-combat")).not_to_contain_text("null")
        page.get_by_test_id("combat-toggle-mode").click()
        expect(page.get_by_test_id("panel-combat")).to_contain_text("战斗轮")
        page.get_by_role("link", name="← 战役目录").click()
        create(page, "浮空港", "custom")
        chapter(page, "骰盘").click()
        for rules in ("coc", "dnd"):
            expect(page.get_by_test_id("custom-dice-mode-" + rules)).to_be_visible()
        page.get_by_role("link", name="← 战役目录").click()
        page.get_by_role("button", name="团友闲聊").click()
        expect(page.get_by_label("当前频道")).to_have_value("ooc")
        expect(chapter(page, "骰盘")).to_have_count(0)
        expect(page.get_by_role("button", name="检定", exact=True)).to_be_hidden()
        page.get_by_role("link", name="← 战役目录").click()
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
