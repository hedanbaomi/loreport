"""Hold room snapshots after creating a replacement for an existing tactical board."""
import json
from secrets import token_hex

from tactical_browser import api, choose_tool, expect, launch_browser, local_server, sync_playwright


def exercise(page, base):
    api(page, base, "register", dict(name="掌灯人", password=token_hex(16)))
    rid = api(page, base, "rooms", dict(name="换图", ruleset="dnd"))["id"]
    path = "rooms/" + rid
    layout = dict(version=1, name="旧码头", activate=True, rows=["........"] * 8, tokens=[], fog=False)
    api(page, base, path + "/action", dict(op="scene.tactical", data=layout, id=token_hex(12)))
    page.goto(base)
    expect(page.get_by_role("heading", name="我的战役")).to_be_visible()
    page.evaluate("""async rid => {
        const {api} = await import('/v3/js/api.js');
        const read = api.getRoomSnapshot;
        const held = new Promise(resolve => { window.release = resolve; });
        api.getRoomSnapshot = async (...args) => {
            const result = await read(...args);
            if (result.scenes?.items.some(s => s.name === "新灯塔")) await held;
            return result;
        };
        location.hash = "room/" + rid;
    }""", rid)
    choose_tool(page, "战斗")
    open_map = page.get_by_test_id("tactical-open")
    expect(open_map).to_contain_text("旧码头")
    page.get_by_test_id("tactical-design").click()
    editor = page.get_by_test_id("tactical-json")
    expect(editor).not_to_have_value("")
    editor.fill(json.dumps({**layout, "name": "新灯塔", "rows": [".........."] * 10}, ensure_ascii=False))
    page.get_by_test_id("tactical-create").click()
    expect(editor).to_have_count(0)
    expect(open_map).to_be_disabled(timeout=1200)
    expect(open_map).to_contain_text("同步")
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
