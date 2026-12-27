"""Hold room snapshots after creating a replacement for an existing tactical board."""
import json
from secrets import token_hex

from tactical_browser import api, choose_tool, expect, launch_browser, local_server, sync_playwright


def exercise(page, base):
    api(page, base, "register", dict(name="掌灯人", password=token_hex(16)))
    rid = api(page, base, "rooms", dict(name="换图", ruleset="dnd"))["id"]
    path = "rooms/" + rid
    layout = dict(version=1, name="旧码头", activate=True, rows=["........"] * 8, tokens=[], fog=False)
    old = api(page, base, path + "/action", dict(op="scene.tactical", data=layout, id=token_hex(12)))["id"]
    page.goto(base)
    expect(page.get_by_role("heading", name="我的战役")).to_be_visible()
    page.evaluate("""async rid => {
        const {api} = await import('/v3/js/api.js');
        const read = api.getRoomSnapshot;
        const held = new Promise(resolve => { window.release = resolve; });
        const stale = new Promise(resolve => { window.releaseStale = resolve; });
        api.getRoomSnapshot = async (...args) => {
            const result = await read(...args);
            if (result.scenes?.items.some(s => s.name === "新灯塔")) await held;
            if (result.scenes?.items.some(s => s.name === "备用图") && result.scenes.items.length === 2) {
                document.documentElement.dataset.heldSnapshot = "captured";
                await stale;
                document.documentElement.dataset.heldSnapshot = "delivered";
            }
            return result;
        };
        location.hash = "room/" + rid;
    }""", rid)
    choose_tool(page, "战斗")
    open_map = page.get_by_test_id("tactical-open")
    expect(open_map).to_contain_text("旧码头")
    # Capture a newer room snapshot that still shows the original board.
    api(page, base, path + "/action", dict(op="scene.tactical", id=token_hex(12),
        data={**layout, "name": "备用图", "activate": False}))
    expect(page.locator("html")).to_have_attribute("data-held-snapshot", "captured")
    page.get_by_test_id("tactical-design").click()
    editor = page.get_by_test_id("tactical-json")
    expect(editor).not_to_have_value("")
    editor.fill(json.dumps({**layout, "name": "新灯塔", "rows": [".........."] * 10}, ensure_ascii=False))
    page.get_by_test_id("tactical-create").click()
    expect(editor).to_have_count(0)
    expect(open_map).to_be_disabled(timeout=1200)
    expect(open_map).to_contain_text("同步")
    page.evaluate("window.releaseStale()")
    expect(page.locator("html")).to_have_attribute("data-held-snapshot", "delivered")
    expect(open_map).to_be_disabled()
    page.evaluate("window.release()")
    expect(open_map).to_contain_text("新灯塔")
    expect(open_map).to_be_enabled()
    open_map.click()
    expect(page.locator(".tac-tile")).to_have_count(100)
    page.get_by_label("关闭弹窗").click()

    # Reverse the order for a switch back to the first board.
    def hold_reply(route):
        result = route.fetch()
        assert result.ok
        expect(open_map).to_contain_text("旧码头")
        route.fulfill(response=result)

    page.route(base + "api/" + path + "/action", hold_reply, times=1)
    page.get_by_test_id("battlefield-manage").click()
    previous = page.locator(".battle-map-line").filter(has_text="旧码头")
    previous.get_by_role("button", name="替换当前地图").click()
    expect(previous).to_have_count(0)
    expect(open_map).to_be_enabled()
    open_map.click()
    expect(page.locator(".tac-tile")).to_have_count(64)
    page.get_by_label("关闭弹窗").click()

    # A concurrent writer restores the original board before our receipt arrives.
    def restore_before_reply(route):
        result = route.fetch()
        assert result.ok
        expect(open_map).to_contain_text("新灯塔")
        api(page, base, path + "/action", dict(op="scene.activate", data={"scene": old}, id=token_hex(12)))
        expect(open_map).to_contain_text("旧码头")
        route.fulfill(response=result)

    page.route(base + "api/" + path + "/action", restore_before_reply, times=1)
    page.get_by_test_id("battlefield-manage").click()
    replacement = page.locator(".battle-map-line").filter(has_text="新灯塔")
    replacement.get_by_role("button", name="替换当前地图").click()
    expect(replacement).to_have_count(0)
    expect(open_map).to_be_enabled()
    expect(open_map).to_contain_text("旧码头")
    open_map.click()
    expect(page.locator(".tac-tile")).to_have_count(64)

    page.get_by_label("关闭弹窗").click()

    # A late receipt must not restart the room poller after leaving the table.
    page.evaluate("""async () => {
        const {api} = await import('/v3/js/api.js');
        const send = api.sendRoomAction;
        const held = new Promise(resolve => { window.finishAction = resolve; });
        api.sendRoomAction = async (...args) => {
            const result = await send(...args);
            document.documentElement.dataset.receipt = "held";
            await held;
            return result;
        };
    }""")
    page.get_by_test_id("battlefield-manage").click()
    replacement.get_by_role("button", name="替换当前地图").click()
    expect(page.locator("html")).to_have_attribute("data-receipt", "held")
    page.evaluate("location.hash = ''")
    expect(page.get_by_role("heading", name="我的战役")).to_be_visible()
    assert not page.evaluate("""async () => {
        const {api} = await import('/v3/js/api.js');
        let restarted = false;
        api.getRoomSnapshot = () => { restarted = true; };
        window.finishAction();
        await new Promise(resolve => requestAnimationFrame(resolve));
        return restarted;
    }""")


if __name__ == "__main__":
    with local_server() as address, sync_playwright() as pw:
        browser = launch_browser(pw)
        try:
            page = browser.new_page()
            page.set_default_timeout(5500)
            exercise(page, address)
            print("PASS board replacement waits for the new projection")
        finally:
            browser.close()
