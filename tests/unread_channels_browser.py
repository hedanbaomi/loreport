"""Check per-thread, grouped and dock counts on a two-person table."""
from secrets import token_hex

from tactical_browser import api, expect, launch_browser, local_server, sync_playwright


def exercise(browser, base):
    host, reader = browser.new_page(), browser.new_page()
    for page, name in [(host, "守灯人"), (reader, "水手")]:
        api(page, base, "register", dict(name=name, password=token_hex(16)))
    rid = api(host, base, "rooms", {"name": "两封信"})["id"]
    room = "rooms/" + rid
    api(reader, base, "join", {"invite": api(host, base, room)["invite"]})
    seat = api(reader, base, room)["me"]["id"]

    def act(page, op, **data):
        return api(page, base, room + "/action", dict(id=token_hex(12), op=op, data=data))

    first, second = [
        act(host, "thread.create", members=[seat], name=name, text="旧信")["channel"]
        for name in ("港口", "小岛")
    ]
    reader.goto(base + "#room/" + rid)
    selector = reader.get_by_label("私聊和终端")
    group = reader.locator(".channel-select-wrap .channel-badge")
    dock = reader.locator('[data-tool="messages"] > .dock-badge')
    expect(selector).to_contain_text("小岛")
    expect(group).to_be_hidden()
    act(host, "chat.send", channel=first, text="今日有雾")
    act(reader, "chat.send", channel=first, text="另一页已回信")
    act(host, "chat.send", channel=second, text="船到了")
    act(host, "chat.send", channel="ooc", text="等一等")
    expect(group).to_have_text("2")
    expect(dock).to_have_text("3")
    selector.select_option(first)
    expect(group).to_have_text("1")
    expect(dock).to_have_text("2")
    act(host, "game.roll", expression="1d6")
    act(host, "chat.send", channel="ic", text="潮水退了")
    expect(reader.locator('.chat-channels button[title^="场内"] .channel-badge')).to_have_text("2")
    expect(dock).to_have_text("4")
    selector.select_option(second)
    expect(group).to_be_hidden()
    expect(dock).to_have_text("3")
    for name in ("场内", "场外"):
        reader.locator(f'.chat-channels button[title^="{name}"]').click()
    expect(dock).to_be_hidden()


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as pw:
        browser = launch_browser(pw)
        try:
            exercise(browser, base)
            print("PASS initial history, own sends, separate threads, system events and unread totals")
        finally:
            browser.close()
