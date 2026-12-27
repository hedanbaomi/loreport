"""Isolated Chrome regression for stale lobby AI status and polling recovery."""

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser, local_server, register


def exercise(page, base):
    register(page, base, "刷新验收")
    page.clock.install()
    calls = []
    agent = {"id": "a" * 24, "name": "候鸟", "online": True, "paired": True}

    def respond(route):
        calls.append(route)
        if len(calls) in (2, 3):
            route.fulfill(status=503, json={"error": "暂时不可用"})
        elif len(calls) != 5:
            route.fulfill(json={"agents": [agent], "legacy": []})

    url = base + "api/agents"
    page.route(url, respond)
    with page.expect_response(url + "/web-pairings"):
        page.get_by_role("link", name="我的 AI").click()
    panel = page.get_by_role("region", name="我的 AI")
    status = panel.locator("[data-agent-status]")
    expect(status).to_contain_text("在线")
    field = panel.get_by_label("AI 名称", exact=True)
    field.fill("尚未提交")
    for _ in range(2):
        with page.expect_response(url):
            page.clock.fast_forward(4000)
    warning = panel.get_by_text("刷新失败", exact=False)
    expect(warning).to_contain_text("上次刷新")
    expect(field).to_be_focused()
    agent["online"] = False
    with page.expect_response(url + "/web-pairings"):
        page.clock.fast_forward(4000)
    expect(status).to_contain_text("离线")
    expect(warning).to_have_count(0)
    with page.expect_request(url):
        page.clock.fast_forward(4000)
    page.clock.fast_forward(10000)
    expect(warning).to_be_visible()
    agent["online"] = True
    with page.expect_response(url + "/web-pairings"):
        page.clock.fast_forward(4000)
    expect(status).to_contain_text("在线")
    expect(warning).to_have_count(0)
    expect(field).to_have_value("尚未提交")
    expect(field).to_be_focused()
    assert len(calls) == 6
    calls[4].abort()

    agent.update(online=False, directReady=False, bridge=None)
    with page.expect_response(url + "/web-pairings"):
        page.clock.fast_forward(4000)
    page.route(url, lambda route: route.fulfill(status=503, json={}), times=1)
    with page.expect_response(url):
        page.clock.fast_forward(4000)
    expect(warning).to_be_visible()
    pair_url = url + "/" + agent["id"] + "/pair"
    issued = []

    def issue(route):
        issued.append(route.request.method)
        route.fulfill(status=409, json={"error": "测试已拦截"})

    page.route(pair_url, issue)
    connect = panel.locator("[data-agent-pair]")
    connect.click()
    expect(panel.locator("[data-pair-status]")).to_contain_text("无法确认", timeout=1500)
    assert not issued
    with page.expect_response(pair_url):
        panel.locator("[data-pair-new]").click()
    assert issued == ["POST"]
    panel.locator("[data-pair-close]").click()
    with page.expect_response(url + "/web-pairings"):
        page.clock.fast_forward(4000)
    expect(warning).to_have_count(0)
    with page.expect_response(pair_url):
        connect.click()
    assert issued == ["POST", "POST"]
    panel.locator("[data-pair-close]").click()

    pending = []
    page.route(url + "/web-pairings", lambda route: pending.append(route), times=1)
    with page.expect_request(url + "/web-pairings"):
        page.clock.fast_forward(4000)
    page.clock.fast_forward(10000)
    pairing_warning = panel.get_by_text("网页配对请求刷新超时", exact=False)
    expect(pairing_warning).to_be_visible()
    expect(warning).to_have_count(0)
    pending.pop().abort()
    with page.expect_response(url + "/web-pairings"):
        page.clock.fast_forward(4000)
    expect(pairing_warning).to_have_count(0)
    expect(field).to_have_value("尚未提交")

    def expire(route):
        page.context.clear_cookies()
        route.fulfill(status=401, json={})

    page.route(url + "/web-pairings", expire, times=1)
    with page.expect_response(url + "/web-pairings"):
        page.clock.fast_forward(4000)
    expect(page.locator("#bar").get_by_role("button", name="登录")).to_be_visible()


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as playwright:
        browser = launch_browser(playwright)
        try:
            exercise(browser.new_page(), base)
        finally:
            browser.close()
