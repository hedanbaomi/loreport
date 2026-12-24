"""Two real local sites, each with its own administrator. No live announcements."""
import argparse
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser
from tests.test_notices import Sites


def capture(page, out, stem):
    page.evaluate("document.fonts.ready")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if out:
        page.screenshot(path=out / (stem + ".png"), animations="disabled")


def operator(page, site):
    response = page.request.post(site.origin + "/api/login", data={"name": "站长", "password": "example-private"})
    assert response.ok
    page.goto(site.origin + "/admin")
    page.locator('[data-section="notices"]').click()
    expect(page.locator("[data-notice-form]")).to_be_visible()


def publish(page, title, text, scope=None):
    form = page.locator("[data-notice-form]")
    if scope:
        form.locator("[name=scope]").select_option(scope)
    form.locator("[name=title]").fill(title)
    form.locator("[name=body]").fill(text)
    form.locator("button[type=submit]").click()
    expect(page.locator(".admin-notice-preview")).to_contain_text(text)
    page.locator("[data-confirm]").click()
    expect(page.locator(".admin-notice-history")).to_contain_text(title)


def run(browser, main, sub, out):
    desktop = browser.new_page(viewport={"width": 1440, "height": 900})
    owner = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    guest = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    errors = []
    for tab in (desktop, owner, guest):
        tab.set_default_timeout(8000)
        tab.on("pageerror", lambda e: errors.append(str(e)))
    operator(desktop, main)
    operator(owner, sub)
    expect(owner.locator("[name=scope]")).to_have_count(0)
    publish(desktop, "本站团务", "只在第一站出现。", "site")
    publish(desktop, "幕间更新 · 私聊与好友", "现在可以找好友一起开团，也可以和提灯人聊聊。", "project")
    capture(desktop, out, "notices-publisher")
    publish(owner, "雾港周五开团", "八点在旧钟楼集合。带好角色卡。")
    capture(owner, out, "notices-site")
    sub.sync()
    guest.goto(sub.origin)
    guest.locator("[data-notice-open]").tap()
    dialog = guest.locator("dialog.notice-sheet")
    expect(dialog.locator("details")).to_have_count(2)
    expect(dialog).not_to_contain_text("本站团务")
    for scope in ("site", "project"):
        row = dialog.locator("[data-scope=" + scope + "]")
        if row.get_attribute("open") is None:
            row.locator("summary").tap()
    capture(guest, out, "notices-mobile")
    project = dialog.locator("[data-scope=project]")
    project.locator("[data-notice-read]").tap()
    expect(project.locator("[data-notice-read]")).to_be_hidden()
    dialog.get_by_role("link", name="全部公告").tap()
    board = guest.locator(".notice-board")
    expect(board).to_be_visible()
    guest.reload()
    project = board.locator("[data-scope=project]")
    expect(project).to_be_visible()
    expect(project.locator("[data-notice-read]")).to_be_hidden()
    owner.goto(sub.origin)
    owner.locator(".notice-key").tap()
    read = owner.locator(".notice-board [data-scope=project]")
    if read.get_attribute("open") is None:
        read.locator("summary").tap()
    with owner.expect_response(lambda r:r.url.endswith("/api/notices/read")) as marked:
        read.locator("[data-notice-read]").tap()
    assert marked.value.ok
    assert next(x for x in sub.admin.api("/api/notices")["items"] if x["scope"]=="project")["read"]
    assert not next(x for x in sub.guest.api("/api/notices")["items"] if x["scope"]=="project")["read"]
    desktop.locator(".admin-notice-history article").filter(has_text="私聊与好友").locator("[data-notice-revoke]").click()
    desktop.locator("[data-confirm]").click()
    expect(desktop.locator(".admin-notice-history")).to_contain_text("已撤下")
    sub.sync()
    guest.reload()
    expect(board.locator("details")).to_have_count(1)
    expect(board).to_contain_text("雾港周五开团")
    expect(board).not_to_contain_text("私聊与好友")
    assert not errors, errors
    print("PASS local site, built-in project feed, independent read state, publish and revoke")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as tmp, ExitStack() as stack, sync_playwright() as pw:
        primary = Sites(Path(tmp)/"primary.db")
        stack.callback(primary.close)
        secondary = Sites(Path(tmp)/"subscriber.db", primary)
        stack.callback(secondary.close)
        browser = launch_browser(pw)
        try:
            run(browser, primary, secondary, args.out)
        finally:
            browser.close()
