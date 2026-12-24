"""Exercise only synthetic local data, including the upstream notice and GitHub responses."""
import argparse
import contextlib
from pathlib import Path
from unittest.mock import patch
import sys
import tempfile
import threading
import time

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import admin
import release_info
import site_updates
from tests.test_notices import Sites

CURRENT = "3c40d51acf9e" + "0"*28
REMOTE = "bc76050e2e6b" + "1"*28
NEXT = "890c892d7a3b" + "2"*28


def credentials(page, site, name):
    assert site.origin.startswith("http://127.0.0.1:")
    reply = page.request.post(site.origin + "/api/login", data={
        "name": name, "password": "example-private",
    })
    assert reply.ok
    return reply.json()["user"]


def screen(page, out, label):
    page.evaluate("document.fonts.ready")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    if out:
        page.screenshot(path=out/(label+".png"), animations="disabled", full_page=True)


def exercise(browser, folder, out):
    with contextlib.ExitStack() as stack:
        official = Sites(folder/"origin.sqlite3")
        stack.callback(official.close)
        db = folder/"local.sqlite3"
        site = Sites(db, official)
        stack.callback(site.close)
        for name in ("另一位管理员", "普通团友"):
            site.db.authenticate(name, "example-private", True)
        with patch("admin.getpass.getuser", return_value="部署演示"):
            admin.main(["--db", str(db), "grant", "另一位管理员"])
        admin.main(["--db", str(db), "deployer", "站长"])
        records = [REMOTE, CURRENT]
        blocked = threading.Event()
        release = threading.Event()
        calls = []

        def download(tag):
            calls.append(tag)
            if len(calls) == 3:
                raise OSError("network unavailable")
            if len(calls) == 2:
                blocked.set()
                if not release.wait(8):
                    raise TimeoutError()
            return list(records), '"public-example"'

        current = [int(time.time()) - 1200]
        updates = site_updates.Monitor(db, CURRENT, download=download, clock=lambda: current[0])
        site.server.app.updates = updates
        updates._poll()
        current[0] += 1200
        stack.enter_context(updates)
        stack.callback(release.set)
        errors = []

        def page(width):
            phone = width < 600
            p = browser.new_page(viewport={"width": width, "height": 844 if phone else 980},
                                 has_touch=phone, is_mobile=phone, locale="zh-CN")
            p.set_default_timeout(9500)
            p.route("**/*", lambda r: r.continue_() if r.request.url.startswith(site.origin+"/") else r.abort())
            p.on("pageerror", lambda e: errors.append(str(e)))
            stack.callback(p.close)
            return p

        # No other administrator, player or guest sees the hint or requests the restricted API.
        for name in (None, "普通团友", "另一位管理员"):
            p = page(390)
            calls_by_page = []
            p.on("request", lambda r: calls_by_page.append(r.url))
            if name:
                credentials(p, site, name)
            p.goto(site.origin)
            expect(p.locator(".notice-key")).to_be_visible()
            p.evaluate("document.fonts.ready")
            expect(p.locator("[data-deployment-tip]")).to_have_count(0)
            p.locator(".notice-key").tap()
            expect(p.locator(".notice-board")).to_contain_text("暂无公告")
            expect(p.locator("[data-deployment-update]")).to_have_count(0)
            if name == "另一位管理员":
                p.goto(site.origin + "/admin")
                expect(p.locator(".admin-metrics")).to_be_visible()
                expect(p.locator("[data-software-update]")).to_have_count(0)
                screen(p, out, "other-admin")
            assert not any("/api/admin/updates" in url for url in calls_by_page)

        phone, desktop = page(390), page(1440)
        for p, width in ((phone, 390), (desktop, 1440)):
            credentials(p, site, "站长")
            held = []
            if width == 390:
                p.route("**/v3/club.js", lambda route: held.append(route))
            p.goto(site.origin, wait_until="domcontentloaded")
            bell = p.locator(".notice-key")
            expect(bell).to_have_attribute("title", "公告 · 部署版本有变化")
            tip = p.locator("[data-deployment-tip]")
            expect(tip).to_be_visible()
            expect(tip.get_by_role("link")).to_have_attribute("href", "/admin")
            if width == 1440:
                expect(p.locator(".club-links")).to_be_visible()
                screen(p, out, "tip-1440")
            tip.get_by_role("button", name="收起部署提醒").click()
            expect(tip).to_have_count(0)
            bell.click()
            hint = p.locator("[data-deployment-update]")
            expect(hint).to_be_visible()
            if width == 390:
                assert len(held) == 1
                held.pop().continue_()
                p.unroute("**/v3/club.js")
                p.wait_for_load_state("networkidle")
                expect(p.get_by_test_id("v3-nav-cards")).to_have_count(0)
                expect(hint).to_be_visible()
            screen(p, out, f"private-{width}")
            hint.click()
            version = p.locator("[data-software-update]")
            expect(version).to_contain_text("有新版本可用")
            expect(version).to_contain_text(REMOTE[:10])
            expect(version.locator("a")).to_have_attribute(
                "href", "https://github.com/hedanbaomi/loreport/compare/" + CURRENT + "..." + REMOTE)
            screen(p, out, f"overview-{width}")
            p.locator('[data-section="notices"]').click()
            expect(p.locator("[data-notice-form]")).to_contain_text("发布本站公告")
            expect(p.locator("[name=scope]")).to_have_count(0)
            screen(p, out, f"site-only-{width}")
            p.locator('[data-section="overview"]').click()
            expect(version).to_contain_text("有新版本可用")

        lobby = page(390)
        credentials(lobby, site, "站长")
        lobby.goto(site.origin)
        expect(lobby.locator(".club-links")).to_be_visible()
        expect(lobby.locator("[data-deployment-tip]")).to_be_visible()
        screen(lobby, out, "tip-390")
        lobby.locator("[data-deployment-tip] a").tap()
        expect(lobby.locator("[data-software-update]")).to_contain_text("有新版本可用")
        assert len(calls) == 1
        desktop.get_by_role("button", name="立即检查").click()
        assert blocked.wait(2)
        expect(desktop.locator("[data-software-update]")).to_contain_text("正在检查")
        # A stalled update check does not block a write or a new read.
        site.publish("不受联网检查影响")
        assert len(site.guest.api("/api/notices")["items"]) == 1
        lobby.goto(site.origin)
        expect(lobby.locator(".notice-tip")).to_contain_text("不受联网检查影响")
        expect(lobby.locator("[data-deployment-tip]")).to_have_count(0)
        records.insert(0, NEXT)
        release.set()
        expect(desktop.locator("[data-software-update]")).to_contain_text(NEXT[:10])
        expect(desktop.get_by_role("button", name="稍后可再检查")).to_be_disabled()
        # The other tab still has the old head. Its stale click cannot acknowledge the new one.
        ack = phone.get_by_role("button", name="已知晓此版本")
        ack.tap()
        expect(phone.locator("[data-software-update]")).to_contain_text(NEXT[:10])
        expect(phone.locator("[data-software-update]")).to_contain_text("远端版本已变化")
        assert updates.view()["notify"]
        ack.tap()
        expect(ack).to_be_hidden()
        assert not updates.view()["notify"]
        phone.goto(site.origin)
        expect(phone.locator(".notice-key")).to_have_attribute("title", "公告 · 1 条未读")
        phone.evaluate("document.fonts.ready")
        phone.locator(".notice-key").tap()
        expect(phone.locator(".notice-board")).to_contain_text("不受联网检查影响")
        expect(phone.locator("[data-deployment-update]")).to_have_count(0)
        current[0] += site_updates.COOLDOWN + 5
        desktop.reload()
        card = desktop.locator("[data-software-update]")
        desktop.get_by_role("button", name="立即检查").click()
        expect(card).to_contain_text("暂时无法检查")
        expect(card).to_contain_text("上次检查结果")
        expect(card).to_contain_text(NEXT[:10])
        expect(card).not_to_contain_text("network unavailable")
        screen(desktop, out, "outage")
        current[0] += site_updates.COOLDOWN + 5
        desktop.reload()
        desktop.get_by_role("button", name="立即检查").click()
        expect(card).to_contain_text("有新版本可用")
        expect(card).not_to_contain_text("暂时无法检查")
        expect(card).not_to_contain_text("上次检查结果")
        expect(card.get_by_role("button", name="已知晓此版本")).to_be_hidden()
        # The same private panel exposes the package matching this installation.
        for p, asset, width in ((phone, release_info.WINDOWS, 390), (desktop, release_info.SERVER, 1440)):
            tag = "v1.10.0"
            packaged = site_updates.Monitor(db, "v1.9.0", asset=asset, download=lambda _: ({"tag": tag}, ""))
            site.server.app.updates = packaged
            packaged._poll()
            p.goto(site.origin + "/admin")
            panel = p.locator("[data-software-update]")
            expect(panel).to_contain_text("本站 v1.9.0")
            expect(panel).to_contain_text("官方正式版 v1.10.0")
            expect(panel).not_to_contain_text("main")
            download_link = panel.get_by_role("link", name="下载 " + asset)
            expect(download_link).to_have_attribute("href", release_info.asset_url(tag, asset))
            expect(download_link).to_have_attribute("rel", "noreferrer noopener")
            expect(panel.get_by_role("link", name="查看版本说明")).to_have_attribute(
                "href", release_info.page_url(tag))
            screen(p, out, f"release-{width}")
            mark = panel.get_by_role("button", name="已知晓此版本")
            mark.click()
            expect(mark).to_be_hidden()
            expect(download_link).to_be_visible()
            tag = "v1.11.0"
            packaged._poll()
            p.reload()
            expect(mark).to_be_visible()
            expect(download_link).to_have_attribute("href", release_info.asset_url(tag, asset))
            tag = "v1.8.0"
            packaged._poll()
            p.reload()
            expect(panel).to_contain_text("本站版本高于官方正式版")
            expect(download_link).to_have_count(0)
            expect(mark).to_be_hidden()
        admin.main(["--db", str(db), "deployer", "--clear"])
        desktop.reload()
        expect(desktop.locator(".admin-metrics")).to_be_visible()
        expect(desktop.locator("[data-software-update]")).to_have_count(0)
        assert not errors, errors
        assert len(calls) == 4
        print("PASS Chrome operator hint, site-only controls, desktop/touch, roles, queued refresh, stale tab, outage, release downloads, recovery and unbind")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        try:
            exercise(browser, Path(tmp), args.out)
        finally:
            browser.close()
