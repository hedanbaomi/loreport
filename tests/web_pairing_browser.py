"""Web approval in Chrome, using isolated local identities and a disposable database."""

import hashlib
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
from unittest.mock import patch
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import isolate_clipboard, local_server, register, verify_width


def run(base, browser, screenshot_dir=None):
    owner = browser.new_context()
    device = browser.new_context()
    isolate_clipboard(owner)
    page = owner.new_page()
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    register(page, base, "网页配对验收")
    name = "临时旅伴"
    created = owner.request.post(base + "api/agents", data={"name": name, "requestId": str(uuid4())})
    assert created.ok
    agent_id = created.json()["id"]
    assert re.fullmatch("[a-f0-9]{24}", agent_id)
    path = base + "api/agents/" + agent_id
    requests = base + "api/agents/web-pairings"
    old_pairs = []
    page.on("request", lambda request: old_pairs.append(True) if request.url == path + "/pair" else None)
    page.goto(base + "#agents")
    page.locator("[data-agent-web]").click()
    dialog = page.get_by_role("dialog", name="网页确认配对 · " + name)
    expect(dialog.get_by_role("button", name="复制给 Agent")).to_be_focused()
    assert dialog.get_by_label("网页配对接入文字").evaluate("field => field.scrollTop") == 0
    for width in (1280, 320):
        verify_width(page, width)
        assert dialog.evaluate("el => el.scrollWidth <= el.clientWidth")
    dialog.get_by_role("button", name="复制给 Agent").click()
    text = page.evaluate("navigator.clipboard.readText()")
    assert "获得持续等待授权后再等下一轮" in text
    assert text == dialog.get_by_label("网页配对接入文字").input_value()
    for part in (base + "agent/setup.md", base + "#agents", "manifest.cloudStdio.version=1",
                 "manifest.webPairing.version=1", "manifest.networkProbe.version=1", "SHA-256",
                 "--network-diagnostics --pair-mode web", "doctor --server SITE --transport cloud-stdio --self-test --network-diagnostics",
                 "capabilities.liveVerified", "networkDiagnostics",
                 "--foreground --pair-mode web --agent-id " + agent_id + " --token-store memory",
                 "awaiting_approval.data.userCode", "verificationUri", "requestId", "paired", "leaseVerified", "ready",
                 '"method":"wait"', "reply", "queued", "published", "shutdown"):
        assert part in text, part
    assert not any(part in text for part in (name, "a1_", "Bearer ", "deviceCode", "stdin", "--wake-agent"))
    dialog.get_by_role("button", name="完成").click()
    assert not old_pairs
    panel = page.get_by_role("region", name="网页配对请求")

    def start():
        response = device.request.post(base + "api/bridge/web-pair/start",
                                       data={"agentId": agent_id, "platform": "linux"})
        assert response.ok, response.status
        grant = response.json()
        short = grant["userCode"]
        page.reload()
        expect(panel.get_by_placeholder("8 位短码，可带连字符")).to_be_visible()
        expect(panel).to_contain_text(grant["requestId"][-6:])
        assert short not in panel.inner_text()
        assert short not in owner.request.get(requests).text()
        verify_width(page, 320)
        return grant

    start()
    panel.get_by_role("button", name="拒绝").click()
    expect(panel).to_contain_text("已拒绝")
    short = start()["userCode"]
    field = panel.get_by_placeholder("8 位短码，可带连字符")
    field.fill(short[:3])
    with page.expect_response(requests, timeout=10000):
        pass
    expect(field).to_be_focused()
    expect(field).to_have_value(short[:3])
    approve = panel.get_by_role("button", name="确认授权")
    approve.click()
    expect(panel).to_contain_text("8 位")
    field.fill(short)
    field.press("Enter")
    expect(approve).to_be_visible()
    approve.click()
    expect(panel).to_contain_text("已授权，等待设备领取")
    panel.get_by_role("button", name="取消授权").click()
    expect(panel).to_contain_text("已取消")

    page.locator("[data-agent-pair]").click()
    legacy = page.get_by_label("发给 Agent 的接入文字")
    expect(legacy).to_be_visible()
    code = re.search(r"a1_[A-Za-z0-9_-]{43}", legacy.input_value()).group()
    def enter(token):
        headers = {"Authorization": "Bearer " + token}
        target = device.request.get(base + "api/bridge/agent-target", headers=headers).json()["target"]
        assert device.request.post(base + "api/bridge/agent-enter", headers=headers,
                                   data={**target, "manifest": target}).ok

    old = device.request.post(base + "api/bridge/agent-pair", data={"code": code})
    assert old.ok
    enter(old.json()["token"])
    assert old_pairs
    with patch("web_pairing.POLL_INTERVAL", 0):
        grant = start()
    expect(panel).to_contain_text("原设备在线。新设备尚未领取授权")
    expect(panel).to_contain_text("新设备领取后，原设备将失去访问权")
    if screenshot_dir:
        screenshot_dir.mkdir(parents=True, exist_ok=True)
        card = panel.get_by_role("article").filter(has=page.get_by_placeholder("8 位短码，可带连字符"))
        for width in (1280, 320):
            verify_width(page, width)
            assert field.input_value() == ""
            if width == 320:
                card.evaluate("el => el.scrollIntoView({block: 'center', behavior: 'instant'})")
            else:
                page.evaluate("window.scrollTo({top: 0, behavior: 'instant'})")
            page.screenshot(path=screenshot_dir / f"approval-{width}.png")
    field.fill(grant["userCode"])
    approve.click()
    expect(panel).to_contain_text("请先确认替换原授权")
    panel.get_by_role("checkbox").check()
    approve.click()
    expect(panel).to_contain_text("已授权，等待设备领取")
    expect(panel).to_contain_text("原设备在线。新设备尚未领取授权")
    headers = {"Authorization": "Bearer " + grant["deviceCode"]}
    bridge = base + "api/bridge/web-pair/"
    snapshot = device.request.post(bridge + "poll", headers=headers, data={}).json()["snapshot"]
    new = device.request.post(bridge + "claim", headers=headers, data={"expected": snapshot})
    assert new.ok, new.status
    page.reload()
    expect(panel).to_contain_text("设备尚未上线")
    enter(new.json()["token"])
    expect(panel).to_contain_text("当前设备已在线", timeout=10000)
    with patch("web_pairing.TTL_SECONDS", 2):
        start()
    expect(panel).to_contain_text("已过期", timeout=10000)
    expect(field).to_have_count(0)
    assert not errors, errors
    owner.close()
    device.close()


def packaged_mobile_flow(base, browser):
    """Open the verification address in a signed-out phone context and confirm there."""
    desktop = browser.new_context()
    isolate_clipboard(desktop)
    page = desktop.new_page()
    register(page, base, "网页配对手机验收")
    agent = desktop.request.post(base + "api/agents", data={"name": "同行", "requestId": str(uuid4())}).json()
    page.goto(base + "#agents")
    page.locator("[data-agent-web]").click()
    dialog = page.get_by_role("dialog", name="网页确认配对 · 同行")
    dialog.get_by_role("button", name="复制给 Agent").click()
    prompt = page.evaluate("navigator.clipboard.readText()")
    assert "--agent-id " + agent["id"] in prompt and "--pair-mode web" in prompt
    desktop.close()
    mobile = browser.new_context(viewport={"width": 320, "height": 780}, is_mobile=True, has_touch=True)
    mobile_page = mobile.new_page()
    manifest = mobile.request.get(base + "agent/manifest.json").json()
    package = mobile.request.get(base + "agent/byoh-agent.pyz").body()
    assert manifest["webPairing"]["version"] == manifest["cloudStdio"]["version"] == 1
    assert hashlib.sha256(package).hexdigest() == manifest["sha256"]
    with TemporaryDirectory() as directory:
        path = Path(directory) / "byoh-agent.pyz"
        path.write_bytes(package)
        env = {k: os.environ[k] for k in ("WINDIR", "SYSTEMROOT", "PATH") if k in os.environ}
        env.update(HOME=directory, USERPROFILE=directory, PYTHONUTF8="1", NO_PROXY="*")
        args = ["--server", base.rstrip("/"), "--transport", "cloud-stdio"]
        bootstrap = [sys.executable, "-B", str(path)]
        check = subprocess.run([*bootstrap, "doctor", *args, "--self-test"], cwd=directory, env=env,
                               input=b"", capture_output=True, timeout=20, check=True)
        assert json.loads(check.stdout)["capabilities"]["webPairing"]
        command = [*bootstrap, *args, "--foreground", "--pair-mode", "web", "--agent-id", agent["id"],
                   "--token-store", "memory"]
        with subprocess.Popen(command, cwd=directory, env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            packets = queue.Queue()

            def drain():
                for line in proc.stdout:
                    packets.put(line)

            def read():
                line = packets.get(timeout=18)
                assert not any(secret in line for secret in (b"wp1_", b"at1_", b"deviceCode"))
                return json.loads(line)

            def send(identifier, method):
                proc.stdin.write(json.dumps({"id": identifier, "method": method}).encode() + b"\n")
                proc.stdin.flush()
                answer = read()
                assert answer["id"] == identifier and answer["ok"]
                return answer["result"]

            threading.Thread(target=drain, daemon=True).start()
            try:
                challenge = read()
                assert challenge["event"] == "awaiting_approval"
                data = challenge["data"]
                assert data["verificationUri"] == base + "#agents"
                mobile_page.goto(data["verificationUri"])
                login = mobile_page.get_by_role("dialog", name="登录幕间")
                expect(login).to_be_visible()
                expect(mobile_page.get_by_role("button", name="确认授权")).to_have_count(0)
                login.get_by_label("账号名").fill("网页配对手机验收")
                login.get_by_label("密码", exact=True).fill("browser-fixture-password")
                login.get_by_role("button", name="进入大厅").tap()
                panel = mobile_page.get_by_role("region", name="网页配对请求")
                expect(panel).to_contain_text(data["requestId"][-6:])
                assert not send("before", "status")["paired"]
                panel.get_by_placeholder("8 位短码，可带连字符").fill(data["userCode"].lower().replace("-", ""))
                panel.get_by_role("button", name="确认授权").tap()
                for event in ("approved", "connecting", "paired"):
                    assert read()["event"] == event
                expect(panel).to_contain_text("当前设备已在线", timeout=14000)
                state = send("live", "status")
                assert state["paired"] and state["ready"] and state["leaseVerified"] and state["inLobby"]
                assert state["agentId"] == agent["id"] and not state["wake"]["enabled"]
                mobile_page.once("dialog", lambda prompt: prompt.accept())
                mobile_page.get_by_role("button", name="断开设备").tap()
                expect(panel).to_contain_text("已撤销", timeout=10000)
                assert send("revoked", "status")["state"] == "revoked"
                assert send("end", "shutdown")["stopping"]
                assert proc.wait(timeout=10) == 0 and not proc.stderr.read()
            finally:
                if proc.poll() is None:
                    proc.kill()
    mobile.close()


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", args=["--no-proxy-server"])
        run(base, browser)
        packaged_mobile_flow(base, browser)
        browser.close()
        print("Chrome web pairing acceptance passed")
