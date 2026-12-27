"""Exercise the mounted room with stalled and malformed snapshot responses."""
import re

from browser_acceptance import expect, launch_browser, local_server, register, sync_playwright


def exercise(page, base):
    register(page, base, "回港")
    rid = page.request.post(base + "api/rooms", data={"name": "慢船"}).json()["id"]
    url = base + "api/rooms/" + rid
    snapshots = re.compile(re.escape(url) + r"(?:\?.*)?$")
    calls = []
    stalled = []

    def route_snapshot(route):
        calls.append(route.request.url)
        if len(calls) == 1:
            route.fulfill(content_type="text/html", body="<main>Service unavailable</main>")
        elif len(calls) == 3:
            # Neither headers nor a body. The next snapshot must have no cursor.
            stalled.append(route)
        else:
            route.continue_()

    page.route(snapshots, route_snapshot)
    page.clock.install()
    page.goto(base + "#room/" + rid)
    status = page.locator(".connection")
    expect(status).to_be_visible(timeout=1200)
    assert calls == [url], calls
    with page.expect_request(re.compile(re.escape(url) + r"\?after=")):
        page.evaluate("window.dispatchEvent(new Event('online'))")
    expect(status).to_be_hidden()
    assert calls[1] == url and "wait=15" in calls[2]
    editor = page.get_by_test_id("composer-input")
    editor.fill("暂时不要开门")
    response = page.request.post(url + "/action", data={
        "op": "chat.send", "id": "other-device", "data": {"text": "门外有敲击声"},
    })
    assert response.ok
    page.clock.fast_forward(31_000)
    expect(status).to_be_visible()
    stalled.pop().abort()
    with page.expect_request(url):
        page.clock.fast_forward(2000)
    expect(status).to_be_hidden()
    expect(page.get_by_test_id("main-timeline")).to_contain_text("门外有敲击声")
    expect(editor).to_have_value("暂时不要开门")
    assert calls[3] == url, calls

    # The long poll can observe a committed message before its POST receipt arrives.
    def late_reply(route):
        response = route.fetch()
        expect(page.get_by_test_id("main-timeline")).to_contain_text("暂时不要开门")
        route.fulfill(response=response)

    page.route(url + "/action", late_reply, times=1)
    immediate = re.compile(re.escape(url) + r"\?after=\d+$")
    with page.expect_request(lambda r: snapshots.match(r.url) and immediate.match(calls[-1])) as resumed:
        with page.expect_response(immediate) as check:
            page.get_by_test_id("composer-send").click()
        assert check.value.json() == {"unchanged": True}
    assert resumed.value.url == check.value.url + "&wait=15", calls
    expect(status).to_be_hidden()
    page.get_by_role("link", name="返回战役大厅").click()
    expect(page.get_by_role("heading", name="我的战役")).to_be_visible()
    count = len(calls)
    page.evaluate("window.dispatchEvent(new Event('online'))")
    page.clock.fast_forward(40_000)
    assert len(calls) == count


def stalled_denial(page):
    # A stalled error body must not turn a known access denial into an offline retry.
    page.evaluate("""async () => {
        const { RoomPoller } = await import('/v3/js/api.js');
        const fetch = window.fetch;
        window.denials = [];
        window.fetch = (url, init) => {
            if (!url.startsWith('/api/rooms/denied-')) return fetch(url, init);
            const status = Number(url.split('-').pop());
            const body = new ReadableStream({
                start(c) { init.signal.addEventListener('abort', () => c.error(init.signal.reason)); }
            });
            return Promise.resolve(new Response(body, {
                status, headers: {'Content-Type': status === 403 ? 'text/plain' : 'application/json'}
            }));
        };
        for (const code of [401, 403, 404]) {
            new RoomPoller('denied-' + code, {
                onFatal: error => denials.push(error.status),
                onConnectionChange: () => denials.push('retry')
            }).start();
        }
    }""")
    page.clock.fast_forward(16_000)
    outcomes = page.evaluate("denials.slice().sort()")
    assert outcomes == [401, 403, 404], outcomes


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as pw:
        browser = launch_browser(pw)
        try:
            page = browser.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            exercise(page, base)
            stalled_denial(page)
            assert not errors, errors
            print("PASS invalid snapshot, reconnect, timeout, draft retention and leaving the room")
        finally:
            browser.close()
