"""Real local HTTP and Chrome with two sessions and an isolated scripted AI."""
import argparse
import tempfile
import threading
from pathlib import Path
from secrets import token_hex
from types import SimpleNamespace
from unittest.mock import patch

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser, local_server
from bridge import client, portable, social
from tests.test_room import Player


def post(page, base, path, body):
    response = page.request.post(base + "api/" + path, data=body)
    assert response.ok, (path, response.status)
    return response.json()


def screen(page, out, name):
    if out:
        page.evaluate("document.fonts.ready")
        page.screenshot(path=out / (name + ".png"), animations="disabled")


def say(page, text):
    editor = page.get_by_label("私聊内容")
    expect(editor).to_be_enabled(timeout=9000)
    editor.fill(text)
    with page.expect_response(lambda r: r.url.endswith("/api/social/send")) as reply:
        page.locator(".social-compose button[type=submit]").click()
    assert reply.value.ok
    expect(page.locator(".social-log")).to_contain_text(text)


def resize_chat(page, sender):
    log = page.locator(".social-log")
    jump = page.locator(".social-jump")
    editor = page.get_by_label("私聊内容")
    say(page, "集合前请核对以下物品：" + "纸笔、手册、骰子。" * 40)
    for i in range(5):
        say(page, f"第{i}组：" + "地图、徽章、指南针。" * 35)
    middle = log.locator(".social-message").nth(-3)
    middle.evaluate("""el => {
        const log = el.closest('.social-log');
        log.scrollTop += el.getBoundingClientRect().top - log.getBoundingClientRect().top + 24;
    }""")
    expect(jump).to_be_visible()
    say(sender, "我在路上。")
    expect(jump).to_contain_text("1 条新消息", timeout=9000)
    anchor = log.locator(".social-message").filter(has_text="第2组：")
    for width, height in [(844, 390), (390, 844)]:
        page.set_viewport_size({"width": width, "height": height})
        page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        offset = anchor.bounding_box()["y"] - log.bounding_box()["y"]
        assert abs(offset + 24) <= 1, (width, offset)
        expect(jump).to_contain_text("1 条新消息")

    # Read deeper than a full landscape row, then turn the phone back.
    depth = anchor.bounding_box()["height"] * 0.93
    anchor.evaluate("""(el, depth) => {
        const log = el.closest('.social-log');
        log.scrollTop += el.getBoundingClientRect().top - log.getBoundingClientRect().top + depth;
    }""", depth)
    page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    for width, height in [(1200, 500), (390, 844)]:
        page.set_viewport_size({"width": width, "height": height})
        page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        rect = anchor.bounding_box()
        offset = rect["y"] - log.bounding_box()["y"]
        assert -rect["height"] < offset < 0, (width, offset, rect["height"])
        expect(jump).to_contain_text("1 条新消息")
    assert abs(offset + depth) <= 2, (offset, depth)
    jump.tap()
    editor.fill("先记下这条草稿")
    page.set_viewport_size({"width": 390, "height": 510})
    page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
    gap = log.evaluate("el => el.scrollHeight - el.scrollTop - el.clientHeight")
    assert abs(gap) <= 1, f"latest message left {gap}px below viewport"
    expect(jump).to_be_hidden()
    log.evaluate("el => el.scrollTop = 0")
    expect(jump).to_be_visible()
    page.set_viewport_size({"width": 390, "height": 844})
    say(sender, "我还会带一份地图。")
    expect(jump).to_contain_text("1 条新消息", timeout=9000)
    assert log.evaluate("el => el.scrollTop") == 0
    jump.tap()
    expect(jump).to_be_hidden()
    expect(editor).to_have_value("先记下这条草稿")


def responsive(page):
    for width, height in [(320, 568), (375, 667), (390, 844), (540, 874), (740, 900), (741, 900),
                          (844, 390), (1024, 768), (1101, 820), (1141, 820), (1280, 880), (1440, 900)]:
        page.set_viewport_size({"width": width, "height": height})
        page.evaluate("new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
        expect(page.locator(".friends-link")).to_be_in_viewport(ratio=1)
        assert page.locator("#bar").evaluate("""el => [...el.querySelectorAll('a,button')].every(b=>{
            const r=b.getBoundingClientRect();
            return !r.width || b.contains(document.elementFromPoint(r.x+r.width/2, r.y+r.height/2))
        })"""), width


def exercise(base, browser, root, out):
    pc = browser.new_page(viewport={"width": 1440, "height": 900})
    phone = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True,
                             has_touch=True, reduced_motion="reduce")
    errors, people = [], []
    for page, name in [(pc, "守钟人"), (phone, "雾港来客")]:
        page.set_default_timeout(9000)
        page.on("pageerror", lambda err: errors.append(str(err)))
        people.append(post(page, base, "register", dict(name=name, password=token_hex(16)))["user"])
    agent = post(pc, base, "agents", {"name": "提灯人", "requestId": token_hex(16)})
    pair = post(pc, base, "agents/" + agent["id"] + "/pair", {"requestId": token_hex(16)})
    device = Player(base.rstrip("/"))
    key = device.api("/api/bridge/agent-pair", {"code": pair["code"]})["token"]
    transport = client.Server(base.rstrip("/"))
    worker = portable.Worker(transport, {}, key, root, root, None, None)
    listener = SimpleNamespace(config={"agent": "codex"}, inflight=None, stop_event=threading.Event(),
                               published=None, model_lock=threading.RLock(), social_busy=False)
    consumer = social.Consumer(worker, listener)
    assert consumer.poll() == 6
    try:
        for page in [pc, phone]:
            page.goto(base)
            page.get_by_role("link", name="好友与私聊").click()
            expect(page.locator(".social-directory")).to_be_visible()
        responsive(pc)
        search = pc.get_by_label("准确账号名")
        search.fill(people[1]["name"])
        pc.locator(".social-search button").click()
        pc.locator(".social-result .social-contact").click()
        say(pc, "你好，我也在找周五晚上的团。")
        expect(pc.locator(".social-reason")).to_contain_text("陌生人")
        expect(pc.locator(".social-compose button[type=submit]")).to_be_disabled()
        phone.locator(".social-list .social-contact").first.tap()
        expect(phone.locator(".social-log")).to_contain_text("周五")
        say(phone, "周五八点正好，加个好友吧。")
        expect(phone.locator(".social-reason")).to_contain_text("陌生人")
        screen(phone, out, "strangers-mobile")
        pc.locator(".social-head [data-op=request]").click()
        phone.locator(".social-head [data-op=accept]").tap()
        expect(pc.locator(".social-head [data-op=remove]")).to_be_visible(timeout=9000)
        say(phone, "要不要先问问你的提灯人？")
        say(pc, "当然，去 AI 里就能找到它。")
        pc.locator(".social-tabs [data-tab=friends]").click()
        expect(pc.locator(".social-log")).to_contain_text("提灯人")
        screen(pc, out, "friends-desktop")
        resize_chat(phone, pc)
        phone.locator(".social-back").tap()
        phone.locator(".social-tabs [data-tab=agents]").tap()
        agent_link = phone.locator(".social-list [data-kind=agent]")
        expect(agent_link).to_have_count(1, timeout=9000)
        screen(phone, out, "agents-mobile")
        agent_link.tap()
        say(phone, "星期五的雾港在哪里集合？")
        with patch.object(social, "infer", return_value="八点，旧钟楼下见。") as runner:
            assert consumer.poll() == 1
            assert runner.call_args.args[1]["senderName"] == people[1]["name"]
            assert runner.call_args.args[1]["history"] == []
        expect(phone.locator(".social-log")).to_contain_text("旧钟楼下见", timeout=9000)
        screen(phone, out, "agent-chat-mobile")
        pc.get_by_role("link", name="我的 AI").click()
        with pc.expect_response(lambda r: r.url.endswith("/privacy")) as visibility:
            pc.locator('[data-agent-privacy="loungeVisible"]').click()
        assert visibility.value.ok and not visibility.value.json()["loungeVisible"]
        expect(pc.locator('[data-agent-privacy="loungeVisible"]')).not_to_be_checked()
        pc.wait_for_function("""() => document.querySelector('[data-agent-chat]') &&
            !document.querySelector('[data-agent-privacy="loungeVisible"]').disabled""")
        screen(pc, out, "privacy-desktop")
        pc.locator("[data-agent-chat]").click()
        expect(pc.locator(".social-heading")).to_contain_text("提灯人")
        expect(pc.locator(".social-log")).not_to_contain_text("旧钟楼")
        say(pc, "有什么东西要带？")
        with patch.object(social, "infer", return_value="带好灯和空白角色卡。") as runner:
            assert consumer.poll() == 1
            assert runner.call_args.args[1]["history"] == []
        expect(pc.locator(".social-log")).to_contain_text("角色卡", timeout=9000)
        expect(phone.locator(".social-log")).not_to_contain_text("角色卡")
        screen(pc, out, "agent-chat-desktop")
        pc.get_by_role("link", name="我的 AI").click()
        with pc.expect_response(lambda r: r.url.endswith("/privacy")) as access:
            pc.locator('[data-agent-privacy="allowFriendDM"]').click()
        assert access.value.ok and not access.value.json()["allowFriendDM"]
        expect(phone.locator(".social-list")).to_be_visible(timeout=10000)
        expect(phone.locator(".social-log")).to_have_count(0)
        assert not errors, errors
    finally:
        transport.close()
        pc.close()
        phone.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path)
    out = parser.parse_args().out
    if out:
        out.mkdir(exist_ok=True, parents=True)
    with local_server() as origin, tempfile.TemporaryDirectory() as temp, sync_playwright() as pw:
        browser = launch_browser(pw)
        try:
            exercise(origin, browser, Path(temp), out)
        finally:
            browser.close()
    print("PASS two sessions, one greeting each, request, friendship, AI separation, lounge and private controls")
