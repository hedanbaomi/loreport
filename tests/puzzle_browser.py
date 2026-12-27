"""Play all four puzzles through real room actions, real MCP and two browser sessions."""
import argparse
from pathlib import Path
from secrets import token_urlsafe
from time import monotonic, sleep

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser
from puzzle_demo import CHAPTERS, demo_entry, local_table


def run(browser, out):
    with local_table() as (table, site):
        table.publish(CHAPTERS[0])
        url = demo_entry(site, table)
        desktop = browser.new_page(viewport={"width": 1440, "height": 940}, locale="zh-CN")
        phone = browser.new_page(viewport={"width": 390, "height": 844}, locale="zh-CN",
                                 is_mobile=True, has_touch=True)
        pages = desktop, phone
        errors, attempts = [], []

        def observe(request):
            if request.method == "POST" and request.url.endswith("/action"):
                payload = request.post_data_json
                if payload["op"] == "puzzle.try":
                    attempts.append(payload)

        for page in pages:
            page.set_default_timeout(6500)
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("request", observe)
            page.goto(url)
            expect(page.locator('[data-puzzle="dials"]')).to_be_visible()
            expect(page.locator(".puz-index")).to_be_visible()

        def advance():
            end = monotonic() + 8
            while not table.bridge.state()["jobs"]:
                assert monotonic() < end, "automatic host did not receive the next IC event"
                sleep(.08)
            table.continue_story()

        def snapshot(page, name):
            page.evaluate("() => document.fonts.ready")
            page.wait_for_timeout(275)
            assert page.evaluate("""() =>
              document.documentElement.scrollWidth <= innerWidth &&
              Array.from(document.querySelectorAll('.puz-card, .puz-board, .puz-dial')).every(
                el => el.scrollWidth <= el.clientWidth + 1
              )"""), name
            if out:
                page.screenshot(path=out / (name + ".png"))

        def stage(kind, width=None):
            for page in pages:
                expect(page.locator('[data-puzzle="' + kind + '"][data-state=open]')).to_be_visible()
            if width:
                phone.set_viewport_size({"width": width, "height": 844})
            for page, size in [(desktop, "desktop"), (phone, "phone")]:
                snapshot(page, kind + "-" + size)

        def solved(kind):
            for page in pages:
                expect(page.locator('[data-puzzle="' + kind + '"][data-state=solved]')).to_contain_text("已解开")
            advance()

        stage("dials")
        desktop.locator(".puz-try").click()
        expect(desktop.locator(".puz-feedback")).to_contain_text("没有打开")
        expect(phone.locator(".puz-feedback")).to_be_empty()
        dial = desktop.locator(".puz-dial")
        dial.nth(0).hover()
        assert "radial-gradient" in dial.nth(0).evaluate("n => getComputedStyle(n).backgroundImage")
        dial.nth(0).click()
        expect(dial.nth(0)).to_have_text("星")
        expect(phone.locator(".puz-dial").first).to_have_text("月")
        desktop.get_by_role("button", name="查看提示").click()
        expect(desktop.locator(".puz-hint")).to_contain_text("北极星")
        desktop.get_by_role("button", name="重置", exact=True).first.click()
        expect(dial.nth(0)).to_have_text("月")
        dial.nth(0).press("ArrowRight")
        dial.nth(0).click()
        desktop.locator(".puz-wheel").nth(1).locator(".puz-step").first.click()
        dial.nth(2).click()
        desktop.locator("#table-channels").get_by_role("button", name="场外").click()
        expect(desktop.locator(".puz-card")).to_have_count(0)
        desktop.locator("#table-channels").get_by_role("button", name="场内").click()
        expect(dial).to_have_text(["日", "星", "月"])
        assert len(attempts) == 1
        desktop.locator(".puz-try").click()
        solved("dials")
        stage("switches", 320)
        levers = phone.get_by_role("switch")
        levers.nth(0).tap()
        expect(levers.nth(1)).to_be_checked()
        expect(levers.nth(2)).not_to_be_checked()
        levers.nth(4).tap()
        expect(levers.nth(3)).to_be_checked()
        snapshot(phone, "switches-set")
        phone.locator(".puz-try").tap()
        solved("switches")
        stage("sequence", 390)
        chips = desktop.locator(".puz-chip")
        expect(desktop.locator(".puz-try")).to_be_disabled()
        chips.nth(0).click()
        desktop.get_by_role("button", name="撤销一步").click()
        for index in [2, 3, 0, 1]:
            chips.nth(index).click()
        expect(desktop.locator(".puz-seq-line")).to_contain_text("起雾 → 点灯 → 归帆 → 落锚")
        snapshot(desktop, "sequence-set")
        desktop.locator(".puz-try").click()
        solved("sequence")
        stage("riddle")
        word = phone.get_by_label("谜底")
        word.fill("回声")
        word.dispatch_event("keydown", {"key": "Enter", "isComposing": True, "keyCode": 229})
        assert len(attempts) == 4
        # An unrelated delta must not replace an active input or reveal its text.
        table.act("chat.send", channel="ooc", text="试验场外更新")
        for page in pages:
            expect(page.locator('#table-channels button[title^="场外"][title*="未读"]')).to_have_count(1)
        expect(phone.locator(".puz-word")).to_have_value("回声")
        expect(desktop.get_by_label("谜底")).to_have_value("")
        word.press("Enter")
        solved("riddle")
        expect(desktop.get_by_test_id("main-timeline")).to_contain_text("一船人平安靠岸")
        expect(phone.locator(".puz-index")).to_be_hidden()
        snapshot(desktop, "complete")
        assert len(attempts) == 5 and len({a["id"] for a in attempts}) == 5
        assert all("answer" not in e.get("puzzle", {}) for e in table.view()["events"])
        assert not errors, errors
        for page in pages:
            page.close()


def lifecycle(browser):
    """Keep a second isolated table for moderation, retries and old messages."""
    with local_table() as (table, _):
        host = browser.new_page(viewport={"width": 1366, "height": 900})
        guest = browser.new_page(viewport={"width": 390, "height": 844}, has_touch=True, is_mobile=True)
        errors = []
        for page in (host, guest):
            page.set_default_timeout(7000)
            page.on("pageerror", lambda e: errors.append(str(e)))
        assert host.request.post(table.base + "/api/login", data=table.login).ok
        host.goto(table.base + "/#room/" + table.rid)
        assert guest.request.post(table.base + "/api/register",
                                  data={"name": "渡客", "password": token_urlsafe(18)}).ok
        assert guest.request.post(table.base + "/api/join", data={"invite": table.invite}).ok
        guest.goto(table.base + "/#room/" + table.rid)
        expect(guest.get_by_test_id("main-timeline")).to_be_visible()
        table.act("seat.update", seat=table.sid, draft=True)
        table.publish(CHAPTERS[1])
        pending = host.locator(".puz-draft")
        expect(pending).to_contain_text("双堤引灯闸")
        expect(guest.locator(".puz-draft,.puz-card")).to_have_count(0)
        pending.get_by_role("checkbox").uncheck()
        host.get_by_role("button", name="批准发送").click()
        expect(guest.get_by_test_id("main-timeline")).to_contain_text(CHAPTERS[1]["text"])
        expect(guest.locator(".puz-card")).to_have_count(0)
        table.publish(CHAPTERS[3])
        expect(pending.get_by_role("checkbox")).to_be_checked()
        host.get_by_role("button", name="批准发送").click()
        word = guest.get_by_label("谜底")
        expect(word).to_be_visible()
        word.fill("猜错了")
        # Drop the response after commit, including the API client's own first retry.
        sent = []

        def drop_twice(route):
            body = route.request.post_data_json
            sent.append(body["id"])
            if len(sent) <= 2:
                response = route.fetch()
                assert response.ok and response.json() == {"solved": False}
                route.abort()
            else:
                route.continue_()

        guest.route("**/action", drop_twice)
        attempt = guest.locator(".puz-try")
        attempt.tap()
        expect(attempt).to_have_text("重试上次提交")
        expect(word).to_be_disabled()
        attempt.tap()
        expect(guest.locator(".puz-feedback")).to_contain_text("还没猜中")
        assert len(sent) == 3 and len(set(sent)) == 1
        guest.unroute("**/action", drop_twice)
        word.fill("🌊" * 48)
        expect(attempt).to_be_enabled()
        word.fill("浪" * 49)
        expect(attempt).to_be_disabled()
        expect(guest.locator(".puz-feedback")).to_contain_text("48")
        member = next(s for s in table.view()["seats"] if s["role"] == "pl")
        table.act("seat.update", seat=member["id"], role="observer")
        expect(word).to_be_disabled()
        expect(word).to_have_value("")
        expect(guest.locator(".puz-policy")).to_contain_text("旁观")
        expect(guest.locator(".puz-end")).not_to_be_visible()
        table.act("seat.update", seat=member["id"], role="pl")
        expect(word).to_be_enabled()
        table.act("room.settings", frozen=True)
        expect(word).to_be_disabled()
        table.act("room.settings", frozen=False)
        expect(word).to_be_enabled()
        table.act("seat.update", seat=table.sid, draft=False)
        table.publish(CHAPTERS[0])
        expect(guest.locator(".puz-index")).to_have_value("")
        expect(guest.locator(".puz-index option")).to_have_count(3)
        guest.locator(".puz-index").select_option(label="海螺里的访客")
        expect(guest.locator('[data-puzzle="riddle"]')).to_be_in_viewport()
        host.once("dialog", lambda d: d.dismiss())
        host.locator('[data-puzzle="riddle"] .puz-end').click()
        expect(word).to_be_enabled()
        # While answers are paused, a moderator must still be able to retry
        # a withdrawal that never reached the server.
        table.act("room.settings", frozen=True)
        card = host.locator('[data-puzzle="riddle"]')
        expect(card.locator(".puz-policy")).to_contain_text("暂停")
        withdrawals = []

        def interrupt_close(route):
            body = route.request.post_data_json
            assert body["op"] == "puzzle.close"
            withdrawals.append(body)
            if len(withdrawals) <= 2:
                route.abort()
            else:
                route.continue_()

        host.route("**/action", interrupt_close)
        host.once("dialog", lambda d: d.accept())
        card.locator(".puz-end").click()
        expect(card.locator(".puz-end")).to_have_text("重试撤下")
        expect(card.locator(".puz-try")).to_be_disabled()
        card.locator(".puz-end").click()
        expect(guest.locator('[data-puzzle="riddle"]')).to_contain_text("已撤下")
        assert len(withdrawals) == 3 and withdrawals[0] == withdrawals[1] == withdrawals[2]
        host.unroute("**/action", interrupt_close)
        table.act("room.settings", frozen=False)
        expect(word).to_have_count(0)
        event = next(e for e in table.view()["events"] if e.get("puzzle", {}).get("kind") == "dials")
        table.act("timeline.edit", event=event["id"], hide=True)
        expect(guest.locator('[data-puzzle="dials"]')).to_have_count(0)
        table.act("timeline.edit", event=event["id"], restore=True)
        expect(guest.get_by_test_id("main-timeline")).to_contain_text(CHAPTERS[0]["text"])
        expect(guest.locator(".puz-index")).to_be_hidden()
        expect(guest.locator('[data-puzzle="dials"]')).to_have_count(0)
        for mode in ("story", "full"):
            export = host.request.get(f"{table.base}/api/rooms/{table.rid}/export?mode={mode}")
            assert export.ok
            assert "三枚黄铜转盘" in export.text() and "回声" not in export.text() and "猜错了" not in export.text()
        assert not errors, errors
        host.close()
        guest.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as p:
        browser = launch_browser(p)
        try:
            run(browser, args.out)
            lifecycle(browser)
        finally:
            browser.close()
    print("PASS: four puzzle kinds, two players, automatic IC continuation, drafts, retries and moderation")
