"""Public announcement reading on a temporary subscriber and a simulated official site."""
import argparse
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser
from tests.test_notices import Sites
from v3_browser_acceptance import create_game


def capture(page, out, stem):
    page.evaluate("document.fonts.ready")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), stem
    if out:
        page.screenshot(path=out / (stem + ".png"), animations="disabled")


def check_nav(page):
    key = page.get_by_role("link", name="公告", exact=True)
    expect(key).to_be_visible()
    expect(key).to_have_attribute("href", "#notices")
    assert key.inner_text().strip() == "公告"
    assert key.evaluate("""link => {
      const r = link.getBoundingClientRect();
      return r.height >= 40 && r.width >= 28 && r.top >= 0 && r.right <= innerWidth
        && link.contains(document.elementFromPoint(r.left + r.width/2, r.top + r.height/2));
    }""")
    assert page.evaluate("""() => {
      const rects = [...document.querySelectorAll('#bar a, #bar button')].map(e => e.getBoundingClientRect())
        .filter(r => r.width && r.height);
      return rects.every((r, i) => r.left >= 0 && r.right <= innerWidth &&
        !rects.slice(i + 1).some(s => Math.min(r.right,s.right) - Math.max(r.left,s.left) > 1
          && Math.min(r.bottom,s.bottom) - Math.max(r.top,s.top) > 1));
    }"""), page.viewport_size
    return key


def inspect_widths(browser, site, member, out):
    page = browser.new_page(locale="zh-CN")
    try:
        if member:
            assert page.request.post(site.origin + "/api/login", data={
                "name": "读者", "password": "local-test-only",
            }).ok
        page.goto(site.origin)
        expect(page.locator(".club-links" if member else ".welcoming")).to_be_visible()
        page.evaluate("document.fonts.ready")
        role = "member" if member else "guest"
        for width in (1440, 1180, 1141, 1101, 1051, 881, 781, 600, 541, 430, 390, 386, 360, 320):
            page.set_viewport_size({"width": width, "height": 900 if width >= 780 else 844})
            check_nav(page)
            if width in (320, 390, 1440):
                capture(page, out, f"{role}-home-{width}")
        check_nav(page).click()
        empty = page.locator(".notice-empty")
        expect(empty).to_be_visible()
        expect(empty).to_have_text("暂无公告。")
        expect(page.locator(".notice-tip, [data-deployment-update], [data-notice-form]")).to_have_count(0)
        capture(page, out, role + "-empty-320")
        page.get_by_role("link", name="返回大厅" if member else "返回首页").click()
        expect(page.locator(".club-links" if member else ".welcoming")).to_be_visible()
    finally:
        page.close()


def read(page, site, member, width, out):
    role = "member" if member else "guest"
    method = "click" if width > 540 else "tap"
    if member:
        assert page.request.post(site.origin + "/api/login", data={
            "name": "读者", "password": "local-test-only",
        }).ok
    calls = []
    page.on("request", lambda r: calls.append((r.method, r.url)))
    page.goto(site.origin + "/#notices")
    board = page.locator(".notice-board")
    expect(board.locator("details")).to_have_count(3)
    expect(board.get_by_role("heading", name="公告")).to_be_visible()
    expect(board).not_to_contain_text("仅在官方站显示")
    expect(page.locator(".notice-tip, [data-deployment-update], [data-notice-form], [name=scope]")).to_have_count(0)
    expect(board.locator("details[open]")).to_have_count(1)
    expect(board.locator(".notice-body img")).to_have_count(0)
    check_nav(page)
    capture(page, out, f"{role}-notices-{width}")

    def activate(locator):
        getattr(locator, method)()

    def select(label, number):
        tab = board.get_by_role("button", name=label, exact=True)
        activate(tab)
        expect(tab).to_have_attribute("aria-pressed", "true")
        expect(board.locator("details:visible")).to_have_count(number)

    select("本站公告", 2)
    select("项目公告", 1)
    project = board.locator("[data-scope=project]")
    if project.get_attribute("open") is None:
        activate(project.locator("summary"))
    expect(project).to_contain_text("可以与好友的 AI 私聊")
    capture(page, out, f"{role}-project-{width}")
    assert not any(m == "POST" and url.endswith("/api/notices/read") for m, url in calls)
    select("未读", 3)
    activate(project.locator("[data-notice-read]"))
    expect(board.locator("details:visible")).to_have_count(2)
    expect(project).to_be_hidden()
    page.reload()
    expect(board.locator(".notice-status")).to_contain_text("2 条未读")
    select("未读", 2)
    select("全部", 3)
    expect(project.locator(".notice-unread")).to_be_hidden()
    assert len([url for m, url in calls if m == "POST" and url.endswith("/api/notices/read")]) == int(member)
    assert not any("/api/admin/" in url for _, url in calls)
    page.route("**/api/notices*", lambda route: route.abort())
    page.reload()
    expect(board).to_contain_text("暂时无法更新公告")
    expect(board.locator(".notice-empty")).to_be_hidden()
    page.unroute("**/api/notices*")
    activate(board.get_by_role("button", name="重试", exact=True))
    expect(board.locator("details")).to_have_count(3)
    activate(board.get_by_role("link", name="返回大厅" if member else "返回首页"))
    expect(page.locator(".club-links" if member else ".welcoming")).to_be_visible()
    activate(check_nav(page))
    expect(board.locator(".notice-status")).to_contain_text("2 条未读")


def read_from_table(browser, site, out):
    page = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
    page.set_default_timeout(9000)
    try:
        assert page.request.post(site.origin + "/api/login", data={
            "name": "读者", "password": "local-test-only",
        }).ok
        page.goto(site.origin)
        page.get_by_role("button", name="创建战役", exact=True).first.tap()
        create_game(page, "雾港来信", "CoC")
        draft = page.get_by_test_id("composer-input")
        draft.fill("暂存的线索")
        before = page.url
        page.get_by_role("button", name="我的账号", exact=True).tap()
        page.get_by_role("button", name="公告", exact=True).tap()
        quick = page.locator("dialog.notice-sheet")
        expect(quick.locator("details")).to_have_count(3)
        capture(page, out, "table-quick-390")
        with page.context.expect_page() as popup:
            quick.get_by_role("link", name="全部公告").tap()
        reader = popup.value
        try:
            expect(reader.locator(".notice-board details")).to_have_count(3)
            assert reader.url == site.origin + "/#notices"
            assert reader.evaluate("window.opener === null")
        finally:
            reader.close()
        quick.get_by_role("button", name="关闭", exact=True).tap()
        assert page.url == before
        expect(draft).to_have_value("暂存的线索")
    finally:
        page.close()


def run(browser, site, origin, out):
    site.db.authenticate("读者", "local-test-only", True)
    for member in (False, True):
        inspect_widths(browser, site, member, out)
    origin.publish("仅在官方站显示")
    origin.publish("好友与私聊现已开放", "project", body="添加好友后，可以与好友的 AI 私聊。\n也可以在好友列表里找到自己挂载的 AI。")
    site.publish("角色卡提交提醒", body="第一次加入的团友，请在开团前把角色卡交给主持。")
    site.publish("周五晚八点，雾港见", body="本周继续《雾港来信》。\n主持会提前十五分钟开桌，大家可以先来试一下骰子。")
    site.sync()
    errors = []
    for width, member in ((320, False), (390, False), (1440, False), (390, True)):
        page = browser.new_page(viewport={"width": width, "height": 900 if width >= 780 else 844},
                                locale="zh-CN", has_touch=width < 600, is_mobile=width < 600)
        page.set_default_timeout(8000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        try:
            read(page, site, member, width, out)
        finally:
            page.close()
    assert not errors, errors
    read_from_table(browser, site, out)
    print("PASS guest and member reading, 14 nav widths for both, filters, retry, read state, table popup and preserved draft")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as tmp, ExitStack() as stack, sync_playwright() as pw:
        main = Sites(Path(tmp)/"main.db")
        stack.callback(main.close)
        sub = Sites(Path(tmp)/"sub.db", main)
        stack.callback(sub.close)
        browser = launch_browser(pw)
        try:
            run(browser, sub, main, args.out)
        finally:
            browser.close()
