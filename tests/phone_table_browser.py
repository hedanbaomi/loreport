"""Compare phone layouts and exercise the live table UI against an isolated site."""

import argparse
import json
from pathlib import Path
from secrets import token_hex

from tactical_browser import (
    api,
    choose_tool,
    command,
    expect,
    launch_browser,
    local_server,
    sync_playwright,
)


def exercise(browser, base, out):
    host = browser.new_page()
    page = browser.new_page(
        viewport={"width": 390, "height": 844},
        is_mobile=True,
        has_touch=True,
        locale="zh-CN",
    )
    errors = []
    for p, name in [(host, "江河"), (page, "小夏")]:
        p.set_default_timeout(7000)
        p.on("pageerror", lambda e: errors.append(str(e)))
        api(p, base, "register", dict(name=name, password=token_hex(16)))
    rid = api(host, base, "rooms", dict(name="钟楼迷雾与西街的旅人", ruleset="dnd"))[
        "id"
    ]
    path = "rooms/" + rid

    def view(p=page):
        return api(p, base, path)

    def action(p, op, **data):
        return api(p, base, path + "/action", dict(id=token_hex(12), op=op, data=data))

    api(page, base, "join", dict(invite=view(host)["invite"]))
    action(page, "game.card_create", name="塞西莉亚")
    action(host, "seat.add", name="城门卫兵")
    lines = [
        "钟楼的灯熄灭了。",
        "我们绕去东门看看。",
        "门廊下，两个守夜人正低声争论。一人攥着一封皱巴巴的信。",
        "我把提灯藏到披风里，沿墙靠近。",
        "脚边的水洼映着微弱的光。",
        "我听听他们说什么。",
        "「钥匙没丢，」年长的那个说，「我看着他把它塞进了信封。」",
        "我示意同伴先别动。",
        "一阵急促的马蹄声从石桥方向传来。",
        "我看向桥头。",
        "马车停在拱门下，车夫掀开帘子，朝你们招了招手。",
        "我走近些，看看车里还有谁。",
    ]
    for i, line in enumerate(lines):
        action(host if i % 2 == 0 else page, "chat.send", channel="ic", text=line)
    page.goto(base + "#room/" + rid)
    log = page.get_by_test_id("main-timeline")
    expect(log).to_contain_text(lines[-1])
    page.evaluate("document.fonts.ready")

    def metrics(w, h):
        page.set_viewport_size(dict(width=w, height=h))
        page.wait_for_timeout(200)
        log.evaluate("e=>e.scrollTop=e.scrollHeight")
        page.wait_for_timeout(140)
        return page.evaluate("""() => {
          const box = k=> document.querySelector(k)?.getBoundingClientRect();
          const log=box('.stage-timeline');
          const visible=[...document.querySelectorAll('.stage-timeline .msg-card')].filter(el=>{
            const b=el.getBoundingClientRect(); return b.height>0 && b.top>=log.top-1 && b.bottom<=log.bottom+1;
          });
          return {width:innerWidth,height:innerHeight,
            log:Math.round(log.height), full:visible.length,
            page:document.documentElement.scrollWidth,above:Math.round(log.top),below:Math.round(innerHeight-log.bottom),
            bars:Object.fromEntries(['#bar','.stage-header','.chat-channels','.stage-composer','.tool-dock','.composer-toolbar','.composer-notice','.composer-textarea'].map(k=>[k,Math.round(box(k)?.height||0)])),
            font:getComputedStyle(document.querySelector('.msg-card.channel-ic .msg-body')).fontSize};
        }""")

    data = []
    for w, h in [
        (390, 844),
        (360, 740),
        (320, 568),
        (430, 932),
        (390, 430),
        (844, 390),
        (768, 1024),
        (1440, 900),
    ]:
        row = metrics(w, h)
        data.append(row)
        if out and w in (390, 320, 1440, 844):
            page.screenshot(path=out / f"table-{w}-{h}.png", animations="disabled")
    if out:
        (out / "metrics.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8"
        )
    assert all(row["width"] == row["page"] for row in data)
    assert data[0]["log"] >= 660 and data[0]["full"] >= 7 and data[2]["log"] >= 380
    assert (
        data[0]["bars"][".chat-channels"] == 0 and data[0]["bars"][".stage-header"] == 0
    )
    assert data[-1]["bars"][".chat-channels"] > 0
    for row in data:
        print(
            f"{row['width']}x{row['height']}: timeline={row['log']}px; complete={row['full']}",
            flush=True,
        )
    metrics(390, 844)
    menu = page.get_by_test_id("table-channel-toggle")
    channels = page.locator(".chat-channels")
    editor = page.get_by_test_id("composer-input")
    expect(menu).to_be_visible()
    expect(channels).to_be_hidden()
    expect(menu).to_contain_text("场内")
    expect(page.get_by_test_id("composer-image-btn")).to_be_visible()
    expect(page.get_by_test_id("composer-quick-dice")).to_be_visible()
    menu.click()
    channels.get_by_role("button", name="场内", exact=True).click()
    expect(channels).to_be_hidden()
    action(host, "chat.send", channel="ooc", text="已到门口")
    expect(menu.locator(".channel-badge")).to_have_text("1")
    editor.fill("场内草稿")
    menu.click()
    expect(channels).to_be_visible()
    expect(menu).to_have_attribute("aria-expanded", "true")
    for label in ("新建私聊", "桌面背景"):
        expect(channels.get_by_role("button", name=label)).to_be_visible()
    if out:
        page.screenshot(path=out / "channels.png", animations="disabled")
    channels.locator('button[title^="场外"]').click()
    expect(channels).to_be_hidden()
    expect(log).to_contain_text("已到门口")
    expect(menu).to_contain_text("场外")
    expect(editor).to_have_value("")
    expect(menu.locator(".channel-badge")).to_be_hidden()
    editor.fill("场外草稿")
    opened = action(
        host,
        "thread.create",
        name="只给同行的伙伴看的秘密频道",
        members=[view()["me"]["id"]],
    )
    private = opened["channel"]
    action(host, "chat.send", channel=private, text="检查门闩")
    expect(menu.locator(".channel-badge")).to_be_visible()
    menu.click()
    page.get_by_label("私聊和终端").select_option(private)
    expect(menu).to_contain_text("私聊")
    expect(channels).to_be_hidden()
    expect(log).to_contain_text("检查门闩")
    expect(editor).to_have_value("")
    editor.fill("已检查")
    sent, _ = command(page, "chat.send", page.get_by_test_id("composer-send"))
    assert sent["channel"] == private
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    menu.click()
    channels.get_by_role("button", name="场内", exact=True).click()
    expect(editor).to_have_value("场内草稿")
    select = page.get_by_test_id("composer-mention-select")
    seat = view(host)["me"]["id"]
    select.select_option(seat)
    expect(page.locator(".mention-chip")).to_contain_text("江河")
    sent, _ = command(page, "chat.send", page.get_by_test_id("composer-send"))
    assert sent["mentions"] == [seat] and sent["channel"] == "ic"
    expect(page.locator(".mention-chip")).to_have_count(0)
    search = page.get_by_role("button", name="搜索消息", exact=True)
    search.click()
    field = page.get_by_label("搜索当前频道")
    field.fill("脚边")
    expect(log.locator(".msg-card:visible")).to_have_count(1)
    search.click()
    expect(field).to_be_hidden()
    menu.click()
    menu.press("Escape")
    expect(channels).to_be_hidden()
    menu.click()
    page.get_by_test_id("v3-backdrop-btn").click()
    expect(page.get_by_test_id("backdrop-dialog")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.get_by_test_id("backdrop-dialog")).to_have_count(0)
    page.get_by_test_id("composer-quick-dice").click()
    expect(menu).to_be_hidden()
    choose_tool(page, "记录")
    expect(menu).to_be_visible()
    expect(channels).to_be_hidden()
    # Native control placement must survive rotation and layout transitions.
    page.set_viewport_size(dict(width=1100, height=740))
    expect(menu).to_be_hidden()
    expect(channels).to_be_visible()
    expect(
        page.locator(".stage-header").get_by_role("button", name="搜索消息")
    ).to_be_visible()
    metrics(320, 568)
    expect(menu).to_be_visible()
    expect(channels).to_be_hidden()
    menu.click()
    expect(channels).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    log.click()
    expect(channels).to_be_hidden()
    action(host, "npc.save", name="马车行的守夜人")
    host.set_viewport_size(dict(width=1366, height=768))
    host.goto(base + "#room/" + rid)
    draft = host.get_by_test_id("composer-input")
    draft.fill("开场白草稿")
    draft.press("ArrowLeft")
    host.set_viewport_size(dict(width=820, height=720))
    expect(host.get_by_test_id("table-channel-toggle")).to_be_visible()
    expect(draft).to_be_focused()
    expect(draft).to_have_value("开场白草稿")
    assert draft.evaluate("e => e.selectionStart") == 4
    host.set_viewport_size(dict(width=1100, height=740))
    choose_tool(host, "同桌")
    invite = host.locator(".party").get_by_role("button", name="邀请团友")
    draft.click()
    invite.focus()
    expect(invite).to_be_focused()
    host.set_viewport_size(dict(width=820, height=720))
    expect(draft).to_be_hidden()
    expect(invite).to_be_visible()
    expect(invite).to_be_focused()
    host.set_viewport_size(dict(width=1100, height=740))
    expect(draft).to_be_visible()
    expect(invite).to_be_focused()
    choose_tool(host, "掷骰")
    roll = host.get_by_test_id("dice-roll-submit")
    expect(roll).to_be_visible()
    host.set_viewport_size(dict(width=360, height=740))
    expect(draft).to_be_hidden()
    expect(roll).to_be_visible()
    choose_tool(host, "记录")
    expect(draft).to_have_value("开场白草稿")
    draft.fill("")
    print("PASS compact transition retains composer focus, caret, draft and explicit tool")
    ids = host.get_by_test_id("composer-portrayal-select")
    expect(ids).to_be_visible()
    ids.select_option(
        ids.locator("option", has_text="守夜人").first.get_attribute("value")
    )
    expect(host.get_by_test_id("composer-portrayal-banner")).to_contain_text("守夜人")
    assert host.evaluate("document.documentElement.scrollWidth<=innerWidth")
    if out:
        host.screenshot(path=out / "host-identity.png", animations="disabled")
    host.get_by_test_id("composer-portrayal-reset").click()
    ht = host.get_by_test_id("table-channel-toggle")
    ht.click()
    select = host.get_by_label("私聊和终端")
    terminal = select.locator("option", has_text="终端 · 城门卫兵").first.get_attribute(
        "value"
    )
    assert terminal.startswith("terminal/")
    select.select_option(terminal)
    expect(ht).to_contain_text("终端")
    expect(host.get_by_test_id("composer-mention-select")).to_be_hidden()
    expect(host.get_by_test_id("composer-portrayal")).to_be_hidden()
    expect(host.locator(".chat-channels")).to_be_hidden()
    assert not errors, errors
    print("PASS host NPC identity and terminal")
    print(
        "PASS mobile channels, unread, draft restore, recipient, mention, search, backdrop, dice and resizing"
    )


def empty_table(browser, base):
    page = browser.new_page(viewport={"width": 320, "height": 568}, is_mobile=True, has_touch=True)
    api(page, base, "register", dict(name="船长", password=token_hex(16)))
    rid = api(page, base, "rooms", dict(name="初次出港"))["id"]
    page.goto(base + "#room/" + rid)
    title = page.get_by_role("heading", name="初次出港")
    expect(title).to_be_visible()
    page.evaluate("document.fonts.ready")
    assert title.evaluate("e => e.scrollWidth <= e.clientWidth && e.scrollHeight <= e.clientHeight + 1")
    expect(page.get_by_role("link", name="GitHub 仓库")).to_be_in_viewport(ratio=1)
    page.set_viewport_size(dict(width=667, height=320))
    expect(page.locator(".first-line strong")).to_be_in_viewport(ratio=1)
    expect(page.get_by_role("button", name="写入剧本", exact=True)).to_be_in_viewport(ratio=1)
    page.close()
    print("PASS small-screen room title and landscape welcome")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with local_server() as site, sync_playwright() as pw:
        browser = launch_browser(pw)
        try:
            exercise(browser, site, args.out)
            empty_table(browser, site)
        finally:
            browser.close()
