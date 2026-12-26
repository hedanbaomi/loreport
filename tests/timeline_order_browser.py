"""A returning event belongs between its original neighbours, even without a reload."""
from secrets import token_hex

from tactical_browser import api, expect, launch_browser, local_server, sync_playwright


def exercise(browser, base):
    host, page = browser.new_page(), browser.new_page()
    for client, name in [(host, "主持人"), (page, "记录员")]:
        api(client, base, "register", dict(name=name, password=token_hex(16)))
    rid = api(host, base, "rooms", dict(name="旧案重查"))["id"]
    path = "rooms/" + rid
    api(page, base, "join", dict(invite=api(host, base, path)["invite"]))
    seat = api(page, base, path)["me"]["id"]

    def act(op, **data):
        return api(host, base, path + "/action", dict(id=token_hex(12), op=op, data=data))

    act("seat.update", seat=seat, role="assistant", permissions=["combat"])
    act("chat.send", text="风声渐起")
    act("game.roll", expression="1d6", visibility="self_gm")
    act("chat.send", text="窗边有人")
    page.goto(base + "#room/" + rid)
    log = page.get_by_test_id("main-timeline")
    expect(log).to_contain_text("窗边有人")
    rolls = log.get_by_test_id("timeline-message").filter(has_text="掷出")
    expect(rolls).to_have_count(1)
    last = log.get_by_test_id("timeline-message").filter(has_text="窗边有人")
    saved = last.element_handle()
    editor = page.get_by_test_id("composer-input")
    editor.fill("拉上窗帘")
    act("seat.update", seat=seat, permissions=[])
    expect(rolls).to_have_count(0)
    act("seat.update", seat=seat, permissions=["combat"])
    expect(rolls).to_have_count(1)
    ids = log.locator("[data-event-id]").evaluate_all("rows => rows.map(r => Number(r.dataset.eventId))")
    assert ids == sorted(set(ids)), ids
    assert last.evaluate("(node, original) => node === original", saved)
    expect(editor).to_have_value("拉上窗帘")


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as pw:
        browser = launch_browser(pw)
        try:
            exercise(browser, base)
            print("PASS chronological reinsertion, stable neighbours and draft")
        finally:
            browser.close()
