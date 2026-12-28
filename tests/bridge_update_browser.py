"""Check update prompts against real local pairings without touching the OS clipboard."""

import argparse
from pathlib import Path
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import (
    create_room, isolate_clipboard, launch_browser, local_server, register, verify_width,
)


def exercise(browser, base, out):
    context = browser.new_context(viewport={"width": 1360, "height": 900})
    isolate_clipboard(context)
    page = context.new_page()
    errors, writes = [], []
    page.on("pageerror", lambda error: errors.append(str(error)))
    register(page, base, "桥接验收")
    create_room(page, "苍鹭湾")
    room = page.url.rsplit("/", 1)[-1]
    page.get_by_role("link", name="返回战役大厅").click()
    api = context.request
    agents = base + "api/agents"
    bridge = base + "api/bridge/"

    def create(name):
        result = api.post(agents, data={"requestId": str(uuid4()), "name": name})
        assert result.ok
        return result.json()["id"]

    def pair(agent):
        response = api.post(f"{agents}/{agent}/pair", data={"requestId": str(uuid4())})
        code = response.json()["code"]
        token = api.post(bridge + "agent-pair", data={"code": code}).json()["token"]
        return {"Authorization": f"Bearer {token}"}

    def report(headers, digest=None):
        target = api.get(bridge + "agent-target", headers=headers).json()["target"]
        payload = {
            "generation": target["generation"],
            "target": {k: target[k] for k in ("room", "seat", "accessRevision")},
            "bridge": {"state": "waiting", "recovery": "memory"},
            "wake": {"host": "other", "capability": "manual", "verification": "unknown", "state": "disabled"},
        }
        extra = {"X-BYOH-Bridge-SHA256": digest} if digest else {}
        assert api.post(bridge + "agent-report", headers={**headers, **extra}, data=payload).ok

    first, second, third = create("云帆"), create("归舟"), create("秋水")
    original = pair(first)
    another = pair(second)
    report(original)
    current = api.get(base + "agent/manifest.json").json()["sha256"]
    page.reload()
    reminder = page.locator(".bridge-reminder")
    expect(reminder).to_contain_text("1 个 AI")
    verify_width(page, 320)
    if out:
        page.screenshot(path=out / "lobby-mobile.png")
    verify_width(page, 1360)
    page.clock.install()
    page.on("request", lambda req: writes.append(req.method) if req.method != "GET" and "/agents" in req.url else None)
    with page.expect_response(agents + "/web-pairings"):
        reminder.click()
    row = page.locator(f'[data-agent="{first}"]')
    pending = page.locator(f'[data-agent="{second}"]')
    expect(row.locator(".bridge-version")).to_contain_text("桥接需要更新")
    expect(pending.locator(".bridge-version")).to_contain_text("尚未确认")
    expect(page.locator(f'[data-agent="{third}"] .bridge-version')).to_be_hidden()
    button = row.get_by_role("button", name="复制更新指令")
    for width in (1360, 390, 320):
        verify_width(page, width)
        expect(button).to_be_visible()
        if out:
            row.screenshot(path=out / f"update-{width}.png")
    button.click()
    copied = page.evaluate("navigator.clipboard.readText()")
    for phrase in [base + "agent/setup.md", "--agent-id " + first, "SHA-256", "主人格卡",
                   "战役记忆", "原配置", "仅内存", "云端", "安全存储", "resume", "本轮"]:
        assert phrase in copied, phrase
    for value in ["a1_", original["Authorization"].split()[1], "云帆", second, "--reset-memory", "forget"]:
        assert value not in copied
    page.evaluate("() => { navigator.clipboard.writeText = async () => { throw Error('denied'); }; }")
    button.click()
    manual = row.get_by_label("桥接更新指令")
    expect(manual).to_be_focused()
    expect(manual).to_have_value(copied)
    assert manual.evaluate("f => f.readOnly && f.selectionStart === 0 && f.selectionEnd === f.value.length")

    def refresh():
        with page.expect_response(agents + "/web-pairings"):
            page.clock.fast_forward(4000)

    refresh()
    expect(manual).to_be_focused()
    verify_width(page, 1360)
    row.get_by_label("目标房间").select_option(room)
    role = row.get_by_label("新席位的跑团职能")
    role.select_option("assistant")
    role.focus()
    report(original, current)
    report(another, "d" * 64)
    refresh()
    expect(row.locator(".bridge-version")).to_contain_text("最新版本")
    expect(button).to_have_count(0)
    expect(manual).to_have_count(0)
    expect(role).to_have_value("assistant")
    expect(role).to_be_focused()
    expect(pending.locator(".bridge-version")).to_contain_text("与本站不同")
    assert not writes, writes
    assert not any(agent["pairingPending"] for agent in api.get(agents).json()["agents"])
    pending.locator("[data-agent-pair]").click()
    dialog = page.get_by_role("dialog")
    with page.expect_response(f"{agents}/{second}/pair"):
        dialog.get_by_role("button", name="生成新配对码").click()
    private = dialog.get_by_label("仅供私密输入的一次性配对码")
    expect(private).to_be_hidden()
    dialog.get_by_text("查看一次性配对码").click()
    expect(private).to_be_visible()
    assert private.input_value().startswith("a1_")
    dialog.locator("[data-pair-close]").click()
    assert api.get(bridge + "agent-target", headers=another).ok
    assert api.post(f"{agents}/{second}/disconnect", data={}).ok
    refresh()
    expect(pending.locator(".bridge-version")).to_be_hidden()
    page.get_by_role("link", name="战役大厅").click()
    expect(page.get_by_role("heading", name="我的战役")).to_be_visible()
    expect(reminder).to_be_hidden()
    assert not errors, errors
    context.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path)
    output = parser.parse_args().out
    if output:
        output.mkdir(parents=True, exist_ok=True)
    with local_server() as origin, sync_playwright() as p:
        chrome = launch_browser(p)
        try:
            exercise(chrome, origin, output)
        finally:
            chrome.close()
