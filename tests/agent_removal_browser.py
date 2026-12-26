"""Owner removal of a paired AI in Chrome, with two same-name identities."""

import argparse
from pathlib import Path
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import local_server, register, verify_width


def exercise_removal(base, browser, screenshots):
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.set_default_timeout(10000)
    errors = []
    page.on("pageerror", lambda error: errors.append(error))
    register(page, base, "移除验收")
    api = context.request
    agents = f"{base}api/agents"
    pairing = f"{base}api/bridge/agent-pair"
    target = f"{base}api/bridge/agent-target"
    name = "候鸟"

    def create():
        return api.post(agents, data={"requestId": str(uuid4()), "name": name}).json()["id"]

    def offer(agent_id):
        return api.post(f"{agents}/{agent_id}/pair", data={"requestId": str(uuid4())}).json()["code"]

    removed, kept = create(), create()
    token = api.post(pairing, data={"code": offer(removed)}).json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    pending = offer(kept)

    def enter():
        snapshot = api.get(target, headers=headers).json()["target"]
        entered = api.post(base + "api/bridge/agent-enter", headers=headers, data={
            **{key: snapshot[key] for key in ("room", "seat", "generation")}, "manifest": snapshot,
        })
        assert entered.ok
        return {"Authorization": "Bearer " + entered.json()["lease"]}

    enter()
    for aid in (removed, kept):
        assert api.post(base + "api/bridge/web-pair/start", data={"agentId": aid, "platform": "linux"}).ok
    page.get_by_role("link", name="我的 AI").click()
    panel = page.get_by_role("region", name="我的 AI")
    row = panel.locator(f"[data-agent='{removed}']")
    other = panel.locator(f"[data-agent='{kept}']")
    remove = row.locator("[data-agent-remove]")
    expect(other.locator("[data-agent-remove]")).to_be_visible()
    expect(row).to_contain_text(removed[-6:])
    expect(row.locator("[data-agent-status]")).to_contain_text("在线")
    expect(other).to_contain_text(kept[-6:])
    expect(panel.locator("[data-web-agent]")).to_have_count(2)
    dialog = page.locator("dialog[data-agent-removal]")
    field = dialog.locator("[data-remove-name]")
    confirm = dialog.locator("[data-remove-confirm]")
    requests = []
    page.on("request", lambda req: requests.append(req.url) if req.url.endswith("/remove") else None)

    # A closed in-flight preview must release the shared panel lock immediately.
    preview = f"{agents}/{removed}/remove-preview"
    held = []
    page.route(preview, lambda route: held.append(route), times=1)
    with page.expect_request(preview):
        remove.click()
    dialog.locator("[data-remove-cancel]").click()
    expect(dialog).to_be_hidden()
    expect(remove).to_be_enabled(timeout=3000)
    assert not requests and held
    held[0].abort()  # Release Playwright's intercepted route after the browser has cancelled it.

    for width in (1440, 320):
        verify_width(page, width)
        if screenshots and width == 1440:
            row.screenshot(path=screenshots / "agent-removal-entry.png", animations="disabled")
        remove.click()
        expect(dialog).to_contain_text(name)
        expect(field).to_have_value("")
        expect(confirm).to_have_text("确认移除")
        expect(confirm).to_be_disabled()
        assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
        field.fill(name + "甲")
        expect(confirm).to_be_disabled()
        field.fill(name)
        expect(confirm).to_be_enabled()
        if screenshots:
            page.screenshot(path=screenshots / f"agent-removal-{width}.png", animations="disabled")
        if width == 1440:
            dialog.locator("[data-remove-cancel]").click()
        else:
            page.keyboard.press("Escape")
        expect(dialog).to_be_hidden()
        expect(remove).to_be_visible()
        assert not requests
        assert api.get(target, headers=headers).ok

    # A preview from before a reassignment cannot confirm the changed scope.
    remove.click()
    expect(field).to_have_value("")
    room = api.post(base + "api/rooms", data={"name": "向晚"}).json()["id"]
    move = api.post(f"{agents}/{removed}/room", data={"room": room, "role": "kp"})
    assert move.ok
    field.fill(name)
    confirm.click()
    expect(dialog.locator("[data-remove-error]")).to_contain_text("重新查看")
    expect(confirm).to_be_disabled()
    dialog.locator("[data-remove-cancel]").click()
    expect(dialog).to_be_hidden()
    room_path = f"{base}api/rooms/{room}"
    member = api.get(room_path).json()["me"]["id"]

    def role(value):
        assert api.post(room_path + "/action", data={
            "id": str(uuid4()), "op": "seat.update", "data": {"seat": member, "role": value},
        }).ok

    role("pl")
    remove.click()
    expect(dialog.locator("[data-remove-error]")).to_contain_text("主持")
    expect(dialog).to_contain_text("向晚")
    expect(confirm).to_have_count(0)
    if screenshots:
        page.screenshot(path=screenshots / "agent-handoff.png", animations="disabled")
    dialog.locator("[data-remove-cancel]").click()
    role("kp")
    active_lease = enter()
    state = base + "api/bridge/state"
    assert api.get(state, headers=active_lease).ok

    # A generic 2xx without the removal receipt must not hide a live AI or retry the POST.
    destination = f"{agents}/{removed}/remove"
    page.route(destination, lambda route: route.fulfill(status=200, json={"removed": True, "id": kept}), times=1)
    remove.click()
    field.fill(name)
    confirm.click()
    expect(dialog.locator("[data-remove-error]")).to_contain_text("尚未确认")
    expect(row).to_be_visible()
    assert api.get(target, headers=headers).ok
    dialog.locator("[data-remove-cancel]").click()
    assert requests == [destination, destination]
    requests.clear()
    remove.click()
    expect(field).to_have_value("")
    field.fill(name)
    expect(dialog).to_contain_text("向晚")
    confirm.click()
    expect(dialog).to_be_hidden()
    expect(row).to_have_count(0)
    expect(panel.locator(f"[data-web-agent='{removed}']")).to_have_count(0)
    expect(panel.locator(f"[data-web-agent='{kept}']")).to_have_count(1)
    expect(other).to_be_visible()
    assert requests == [f"{agents}/{removed}/remove"]
    page.reload()
    expect(other).to_be_visible()
    expect(row).to_have_count(0)
    assert [agent["id"] for agent in api.get(agents).json()["agents"]] == [kept]
    assert api.get(target, headers=headers).status == 401
    assert api.get(state, headers=active_lease).status == 401
    assert api.post(pairing, data={"code": pending}).ok
    special = api.post(agents, data={"requestId": str(uuid4()), "name": "line\nname"}).json()["id"]
    page.reload()
    special_row = panel.locator(f"[data-agent='{special}']")
    special_row.locator("[data-agent-remove]").click()
    expect(dialog).to_contain_text("输入 AI ID 尾号")

    def lose_response(route):
        result = route.fetch()
        assert result.ok and result.json()["removed"]
        route.abort("failed")

    # The server committed but the browser never received the acknowledgement.
    lost = f"{agents}/{special}/remove"
    page.route(lost, lose_response, times=1)
    field.fill(special[-6:])
    confirm.click()
    expect(dialog).to_be_hidden()
    expect(special_row).to_have_count(0)
    assert requests.count(lost) == 1
    assert not errors
    context.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)
    with local_server() as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        try:
            exercise_removal(base, browser, args.screenshots)
        finally:
            browser.close()
    print("Agent removal Chrome acceptance passed.")
