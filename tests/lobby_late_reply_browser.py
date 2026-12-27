"""A completed lobby write must remain discoverable after its dialog closes."""

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import join_room, launch_browser, local_server, register, verify_width


def close_before_reply(page, endpoint, submit):
    def reply_after_close(route):
        response = route.fetch()
        page.get_by_role("dialog").get_by_role("button", name="关闭").click()
        route.fulfill(response=response)

    page.route(endpoint, reply_after_close, times=1)
    with page.expect_response(endpoint) as reply:
        submit()
    response = reply.value
    assert response.ok
    expect(page.get_by_role("dialog")).to_have_count(0)
    return response.json()["id"]


def main():
    with local_server() as base, sync_playwright() as playwright:
        browser = launch_browser(playwright)
        host = browser.new_page()
        player = browser.new_page(viewport={"width": 320, "height": 850})
        register(host, base, "示例主持")
        register(player, base, "示例调查员")

        def create(name):
            host.get_by_role("button", name="创建战役").click()
            host.get_by_label("战役名称").fill(name)
            return close_before_reply(
                host, base + "api/rooms", host.get_by_role("button", name="创建并入桌").click
            )

        # Hold the first list until the newer one has been drawn.
        host.evaluate("""() => {
            const original = window.fetch;
            window.fetch = async (...args) => {
                const response = await original(...args);
                if (response.url.endsWith('/api/me') && !window.releaseRooms) {
                    await new Promise(resolve => { window.releaseRooms = resolve; });
                }
                return response;
            };
        }""")
        rid = create("雾港调查")
        host.wait_for_function("typeof window.releaseRooms === 'function'")
        create("群星归来")
        latest = host.get_by_role("link", name="打开战役 群星归来")
        expect(latest).to_be_visible()
        host.evaluate("releaseRooms()")
        host.evaluate("new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
        expect(latest).to_be_visible()
        expect(host.get_by_role("link", name="打开战役 雾港调查")).to_be_visible()
        verify_width(host, 1280)
        host.route(base + "api/me", lambda route: route.abort(), times=1)
        create("孤岛来信")
        expect(host.get_by_text("战役列表更新失败", exact=False)).to_be_visible()
        expect(latest).to_be_visible()
        invite = host.request.get(base + "api/rooms/" + rid).json()["invite"]
        assert (
            close_before_reply(
                player, base + "api/join", lambda: join_room(player, invite)
            )
            == rid
        )
        expect(player.get_by_role("link", name="打开战役 雾港调查")).to_be_visible()
        verify_width(player, 320)
        player.get_by_role("link", name="打开战役 雾港调查").click()
        expect(player.get_by_test_id("main-timeline")).to_be_visible()
        # A refresh from a different account must trigger a fresh session lookup.
        other = player.request.get(base + "api/me").json()
        host.route(base + "api/me", lambda route: route.fulfill(json=other), times=1)
        create("重新核对账号")
        expect(host.get_by_role("link", name="打开战役 重新核对账号")).to_be_visible()
        expect(host.get_by_text("示例主持 的跑团桌")).to_be_visible()

        def expire_session(route):
            host.context.clear_cookies()
            route.continue_()

        host.route(base + "api/me", expire_session, times=1)
        create("登录过期")
        expect(host.locator("#bar").get_by_role("button", name="登录")).to_be_visible()
        expect(host.get_by_text("示例主持 的跑团桌")).to_have_count(0)
        browser.close()


if __name__ == "__main__":
    main()
