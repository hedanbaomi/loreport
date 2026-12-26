"""Exercise the real stage with a synthetic, deliberately mixed event projection."""

from browser_acceptance import expect, launch_browser, local_server, sync_playwright


def exercise(page, base):
    page.route("**/*", lambda route: (
        route.continue_() if route.request.url.startswith(base) else route.abort()
    ))
    page.goto(base)
    page.evaluate("""async () => {
        const {createStageTimeline} = await import('/v3/js/timeline.js');
        const stage = createStageTimeline({
            roomId: 'demo',
            act: () => { throw Error('Review must not issue actions'); },
        });
        document.body.append(stage.el);
        const me = {id: 'p1', role: 'pl', owner: 'local', name: '林'};
        const view = {
            id: 'demo', me, kind: 'campaign', seats: [me], accessRevision: 1,
            game: {rolls: [
                {eventId: 11, audience: null, label: 'private orphan'},
                {eventId: 20, audience: ['p1']},
                {eventId: 30, audience: null},
            ]},
            events: [
                {id: 1, channel: 'ic', text: '<em>literal</em>'},
                {id: 2, channel: 'system', text: 'legacy'},
                {id: 3, channel: 'dm/1', text: 'private dm'},
                {id: 4, channel: 'ooc', text: 'private ooc'},
                {id: 5, channel: 'terminal/x', text: 'private terminal'},
                {id: 6, channel: 'ic', text: 'private hidden', hidden: true},
                {id: 7, channel: 'ic', text: 'private restricted', knowers: []},
                {id: 8, channel: 'system', text: 'private filtered', audience: []},
                {id: 20, channel: 'system', text: 'private roll', knowers: ['p1']},
                {id: 25, channel: 'ic', name: '林', identity: '守夜人', text: '雪'.repeat(239) + '🌙 [a+b]'},
                {id: 30, channel: 'system', text: 'public roll'},
            ],
        };
        stage.update(view);
        stage.recapButton.click();
        window.fixture = {stage, view};
    }""")
    panel = page.locator(".recap-list")
    expect(panel.locator(".recap-entry")).to_have_count(4)
    expect(panel).not_to_contain_text("private")
    expect(panel).to_contain_text("<em>literal</em>")
    expect(panel.locator("em")).to_have_count(0)
    expect(panel).to_contain_text("日期未知")
    expect(panel.locator('[data-event-id="25"] .recap-preview')).to_have_text("雪" * 239)
    public_roll = panel.locator('[data-kind="roll"]')
    expect(public_roll).to_have_count(1)
    expect(public_roll).to_contain_text("public roll")
    query = page.get_by_label("搜索回顾")
    query.fill("private")
    expect(panel.locator(".recap-entry")).to_have_count(0)
    query.fill("林")
    expect(panel).to_contain_text("林 · 守夜人")
    query.fill("守夜人")
    expect(panel.locator(".recap-entry")).to_have_count(1)
    query.fill(" [A+B] ")
    expect(panel.locator("mark")).to_have_text("[a+b]")
    expect(panel).to_contain_text("🌙")
    kind = page.get_by_label("记录类型", exact=True)
    kind.select_option("roll")
    expect(panel.locator(".recap-entry")).to_have_count(0)
    kind.select_option("")
    query.fill("<em>")
    expect(panel.locator("mark")).to_have_text("<em>")
    expect(panel.locator("em")).to_have_count(0)
    query.clear()
    # A detached record must not be able to navigate after a refresh.
    page.evaluate("""() => {
        const {stage, view} = window.fixture;
        const stale = document.querySelector('.recap-entry[data-kind="roll"]');
        stage.update({...view, events: view.events.slice(0, 2)});
        stale.click();
    }""")
    expect(panel.locator(".recap-entry")).to_have_count(2)
    expect(public_roll).to_have_count(0)
    expect(panel.locator('[data-kind="system"]')).to_contain_text("legacy")
    for change in (
        {"me": {"role": "assistant"}}, {"me": {"id": "p2"}},
        {"accessRevision": 2}, {"id": "another-room"},
    ):
        page.evaluate("""change => {
            const {stage, view} = window.fixture;
            stage.update({...view, ...change, me: {...view.me, ...change.me}, events: []});
        }""", change)
        expect(panel).to_have_count(0)
        page.evaluate("() => { fixture.stage.update(fixture.view); fixture.stage.recapButton.click() }")
        expect(panel).to_be_visible()
    page.evaluate("() => fixture.stage.setChannel('ooc')")
    expect(panel).to_have_count(0)
    page.evaluate("""() => {
        fixture.stage.setChannel('ic');
        fixture.stage.recapButton.click();
        fixture.stage.destroy();
    }""")
    expect(panel).to_have_count(0)


def long_message(page, base):
    from tactical_browser import api

    api(page, base, "register", dict(name="远帆", password="temporary-browser-password"))
    rid = api(page, base, "rooms", dict(name="河口灯塔"))["id"]
    needle = "第九块石板"
    text = "沿堤来到海边。\n" * 32 + needle + "上有一小块铜锈。\n" + "一行脚印通往尽头。\n" * 60
    api(page, base, f"rooms/{rid}/action", dict(id="first", op="chat.send", data={"text": text}))
    page.goto(base + "?room=" + rid)
    expect(page.get_by_role("heading", name="河口灯塔")).to_be_visible()
    editor = page.get_by_test_id("composer-input")
    editor.fill("尚未发送的线索")
    for width in (1366, 320):
        page.set_viewport_size(dict(width=width, height=740))
        if width == 320:
            page.get_by_role("button", name="记录", exact=True).click()
        page.get_by_role("button", name="回顾", exact=True).click()
        page.get_by_label("搜索回顾").fill(needle)
        hit = page.locator(".recap-preview mark")
        expect(hit).to_be_in_viewport()
        hit.click()
        row = page.get_by_test_id("timeline-message")
        expect(row).to_be_focused()
        assert row.evaluate("""(row, needle) => {
            const text = row.querySelector(".msg-body").firstChild;
            const range = document.createRange();
            const index = text.data.indexOf(needle);
            range.setStart(text, index);
            range.setEnd(text, index + needle.length);
            const match = range.getBoundingClientRect(), list = row.parentElement.getBoundingClientRect();
            return match.top >= list.top && match.bottom <= list.bottom;
        }""", needle)
        expect(editor).to_have_value("尚未发送的线索")


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as pw:
        browser = launch_browser(pw)
        try:
            errors = []
            page = browser.new_page()
            page.set_default_timeout(5000)
            page.on("pageerror", lambda error: errors.append(str(error)))
            exercise(page, base)
            long_message(page, base)
            assert not errors, errors
            print("PASS recap visibility, event links, invalidation and teardown")
        finally:
            browser.close()
