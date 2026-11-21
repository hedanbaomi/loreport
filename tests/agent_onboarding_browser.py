"""Agent pairing UX with a temporary service and installed Chrome."""

import re
from time import time
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import local_server, register, verify_width


def create_room(page, name):
    page.get_by_label("房间名称").fill(name)
    page.locator("#create-form").get_by_role("button", name="创建房间").click()
    expect(page.locator("[data-room-name]")).to_have_text(name)


def add_ai(page, name):
    page.get_by_role("button", name="挂载 AI 席位").click()
    page.get_by_label("席位名称").fill(name)
    page.get_by_role("button", name="创建 AI 席位", exact=True).click()


def step_through_pairing(base, browser):
    origin = base.rstrip("/")
    localhost = base.replace("127.0.0.1", "localhost")
    host_context = browser.new_context(
        permissions=["clipboard-read", "clipboard-write"]
    )
    host = host_context.new_page()
    player = browser.new_page()
    errors = []
    host.on("pageerror", lambda error: errors.append(str(error)))
    register(host, localhost, "配对主持")
    register(player, localhost, "配对玩家")
    create_room(host, "配对验收")
    room_path = f"{localhost}api/rooms/{host.url.rsplit('/', 1)[-1]}"
    host.get_by_role("button", name="邀请", exact=True).click()
    invite = host.locator(".room-credential").input_value()
    host.get_by_role("button", name="关闭", exact=True).click()
    player.get_by_label("邀请信息").fill(invite)
    player.get_by_role("button", name="加入房间").click()
    expect(player.locator("[data-room-name]")).to_have_text("配对验收")

    creation_ids = []
    pairing_ids = []

    def lose_responses(route):
        body = route.request.post_data_json
        response = route.fetch()
        if body.get("op") == "seat.add":
            creation_ids.append(body["id"])
            assert response.ok
            if len(creation_ids) <= 2:
                route.abort()
                return
            assert "credential" not in response.json()
        elif body.get("op") == "seat.pair":
            pairing_ids.append(body["id"])
            assert response.ok
            if len(pairing_ids) == 1:
                route.abort()
                return
            if len(pairing_ids) == 2:
                assert "code" not in response.json()
        route.fulfill(response=response)

    host.route(f"{room_path}/action", lose_responses)
    add_ai(host, "独立席位")
    expect(host.get_by_text("暂未确认创建结果", exact=False)).to_be_visible()
    expect(host.get_by_label("席位名称")).to_be_disabled()
    host.get_by_role("button", name="继续创建 AI 席位").click()
    pairing = host.get_by_role("dialog", name="连接 Agent")
    expect(pairing.get_by_role("status")).to_contain_text("本次未取得有效配对码")
    expect(pairing.get_by_role("button", name="查看接入凭证")).to_have_count(0)
    assert len(creation_ids) == 3 and len(set(creation_ids)) == 1
    assert len(pairing_ids) == 2 and len(set(pairing_ids)) == 1
    seats = host_context.request.get(room_path).json()["seats"]
    assert sum(seat["name"] == "独立席位" for seat in seats) == 1

    pairing.get_by_role("button", name="生成新配对码").click()
    instructions = pairing.get_by_role("textbox", name="发给 Agent 的接入文字")
    message = instructions.input_value()
    assert pairing_ids[2] != pairing_ids[1]
    guide = f"{origin}/agent/setup.md"
    assert f"接入指南：{guide}\n站点地址：{origin}\n" in message
    assert "同一台机器" in message
    match = re.search(r"^一次性配对码：([A-Za-z0-9_-]{43})$", message, re.M)
    assert match
    code = match[1]
    assert not urlsplit(guide).query and message.count(code) == 1
    assert host_context.request.get(guide).ok
    verify_width(host, 320)
    copy = pairing.get_by_role("button", name="复制给 Agent")
    assert pairing.evaluate("dialog => dialog.scrollWidth === dialog.clientWidth")
    copy.click()
    expect(host.locator("#notices")).to_have_text("已复制接入文字，可以粘贴给 Agent。")
    clipboard = host.evaluate("navigator.clipboard.readText()")
    assert clipboard.splitlines() == message.splitlines()
    host.evaluate("Object.defineProperty(navigator, 'clipboard', {value: undefined})")
    copy.click()
    assert instructions.evaluate(
        "field => field.selectionStart === 0 && field.selectionEnd === field.value.length"
    )

    player.locator("[data-members]").get_by_role("button", name="独立席位").click()
    other_seat = player.get_by_role("dialog", name="独立席位")
    expect(other_seat.get_by_role("button", name="连接 Agent")).to_have_count(0)
    expect(other_seat.get_by_role("button", name="重置接入凭证")).to_have_count(0)
    player.close()

    redeem = f"{origin}/api/bridge/redeem"
    response = host_context.request.post(redeem, data={"code": code})
    assert response.ok and len(response.json()["credential"]) > 30
    assert not host_context.request.post(redeem, data={"code": code}).ok
    pairing.get_by_role("button", name="完成").click()
    host.unroute(f"{room_path}/action")

    def shorten_window(route):
        response = route.fetch()
        result = response.json()
        assert 590 < result["expiresAt"] / 1000 - time() <= 600
        result["expiresAt"] = round(time() * 1000) + 1000
        route.fulfill(response=response, json=result)

    host.route(f"{room_path}/action", shorten_window, times=1)
    host.locator("[data-members]").get_by_role("button", name="独立席位").click()
    host.get_by_role("dialog", name="独立席位").get_by_role(
        "button", name="连接 Agent"
    ).click()
    expect(copy).to_be_visible()
    expect(pairing.get_by_role("status")).to_contain_text("配对码已过期")
    expect(copy).to_have_count(0)
    expect(instructions).to_have_count(0)
    pairing.get_by_role("button", name="生成新配对码").click()
    expect(copy).to_be_visible()
    assert code not in instructions.input_value()
    assert not errors, errors
    host_context.close()


def remote_http(base, browser):
    # Chrome maps this hostname to the local fixture.
    remote = base.replace("127.0.0.1", "loreport.test")
    page = browser.new_page()
    register(page, remote, "HTTP 验收")
    create_room(page, "HTTP 限制")
    add_ai(page, "手动席位")
    pairing = page.get_by_role("dialog", name="连接 Agent")
    expect(pairing.get_by_role("status")).to_contain_text("HTTPS")
    expect(pairing.get_by_role("button", name="复制给 Agent")).to_have_count(0)
    expect(pairing.get_by_role("button", name="生成配对码")).to_have_count(0)
    pairing.get_by_role("button", name="查看接入凭证").click()
    manual = page.get_by_role("dialog", name="AI 接入凭证").locator("textarea")
    assert len(manual.input_value()) > 30
    page.close()


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            channel="chrome",
            args=[
                "--host-resolver-rules=MAP loreport.test 127.0.0.1",
                "--no-proxy-server",
            ],
        )
        step_through_pairing(base, browser)
        remote_http(base, browser)
        browser.close()
        print("Chrome Agent onboarding acceptance passed")
