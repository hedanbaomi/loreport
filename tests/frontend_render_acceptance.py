"""Frontend incremental rendering, focus preservation, and map caching checks in Chrome."""

import sys
from pathlib import Path
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parent))
from browser_acceptance import local_server, register, scene, send


def verify_merge_events(page):
    result = page.evaluate("""async () => {
        const { mergeEvents } = await import("/lobby-events.js");
        const base = [{ id: 1, text: "a", version: 1 }, { id: 2, text: "b", version: 1 }];
        const sameRef = mergeEvents(base, { eventsDelta: true, events: [] });
        const appended = mergeEvents(base, { eventsDelta: true, events: [{ id: 3, text: "c", version: 1 }] });
        const revised = mergeEvents(appended, { eventsDelta: true, events: [{ id: 2, text: "b2", version: 2 }] });
        const replaced = mergeEvents(revised, { eventsDelta: false, events: [{ id: 1, text: "a", version: 1 }] });
        return {
            sameRef: sameRef === base,
            appendedIds: appended.map(e => e.id),
            revisedIds: revised.map(e => e.id),
            revisedText: revised[1].text,
            replacedIds: replaced.map(e => e.id),
        };
    }""")
    assert result["sameRef"], result
    assert result["appendedIds"] == [1, 2, 3], result
    assert result["revisedIds"] == [1, 2, 3] and result["revisedText"] == "b2", result
    assert result["replacedIds"] == [1], result


def acceptance(base, browser):
    host_ctx = browser.new_context(viewport={"width": 1440, "height": 950})
    player_ctx = browser.new_context(viewport={"width": 1440, "height": 950})
    late_ctx = browser.new_context(viewport={"width": 1440, "height": 950})
    host = host_ctx.new_page()
    player = player_ctx.new_page()
    late = late_ctx.new_page()
    errors = []
    map_requests = []
    for label, page in (("host", host), ("player", player), ("late", late)):
        page.set_default_timeout(10000)
        page.on("pageerror", lambda err, name=label: errors.append(f"{name}: {err}"))
        page.on(
            "console",
            lambda msg, name=label: (
                errors.append(f"{name}: {msg.text}") if msg.type == "error" else None
            ),
        )
    host.on(
        "request",
        lambda req: map_requests.append(req.url) if "/maps/" in req.url else None,
    )

    register(host, base, "增量主持")
    verify_merge_events(host)
    register(player, base, "增量玩家")
    register(late, base, '新团友<img src=x onerror="window.__xss=1">')

    host.get_by_label("房间名称").fill("前端增量渲染验收")
    host.get_by_label("规则系统").fill("CoC")
    host.locator("#create-form").get_by_role("button", name="创建房间").click()
    expect(host.locator("[data-room-name]")).to_have_text("前端增量渲染验收")

    host.get_by_role("button", name="邀请", exact=True).click()
    invite = host.locator(".room-credential").input_value()
    host.get_by_role("button", name="关闭", exact=True).click()
    room_id = host.url.rsplit("/", 1)[-1]
    room_action = f"{base}api/rooms/{room_id}/action"

    player.get_by_label("邀请信息").fill(invite)
    player.get_by_role("button", name="加入房间").click()
    expect(player.locator("[data-room-name]")).to_have_text("前端增量渲染验收")
    expect(host.locator("[data-members]")).to_contain_text("增量玩家")

    # 1. Keyed message reconciliation & XSS safety.
    send(host, "第一条公开消息")
    xss_payload = '<img src=x onerror="window.__xss=1"> 安全文本'
    send(player, xss_payload)
    expect(host.locator("[data-messages] article")).to_have_count(2)
    host.evaluate("""() => {
        const articles = document.querySelectorAll("[data-messages] article");
        window.__msg0 = articles[0];
        window.__msg1 = articles[1];
        window.__vol = document.querySelector("[data-audio-volume]");
        window.__member0 = document.querySelector("[data-members] [data-seat]");
    }""")

    send(player, "第三条增量消息")
    expect(host.locator("[data-messages] article")).to_have_count(3)
    preserved = host.evaluate("""() => {
        const articles = document.querySelectorAll("[data-messages] article");
        return {
            msg0: articles[0] === window.__msg0,
            msg1: articles[1] === window.__msg1,
            vol: document.querySelector("[data-audio-volume]") === window.__vol,
            member0: document.querySelector("[data-members] [data-seat]") === window.__member0,
            xss: window.__xss === undefined,
        };
    }""")
    assert all(preserved.values()), preserved

    # Edit first message in place without recreating sibling nodes.
    host.locator("[data-messages] article").first.get_by_role("button", name="修正").click()
    host.get_by_label("消息内容").fill("第一条已修订消息")
    host.get_by_role("button", name="保存修订").click()
    expect(host.locator("[data-messages] article").first).to_contain_text("第一条已修订消息")
    edited_preserved = host.evaluate("""() => {
        const articles = document.querySelectorAll("[data-messages] article");
        return {
            msg0: articles[0] === window.__msg0,
            msg1: articles[1] === window.__msg1,
        };
    }""")
    assert all(edited_preserved.values()), edited_preserved

    # 2. Persistent composer & audio controls when a new seat joins.
    composer_box = host.locator('[data-form="chat"] textarea')
    composer_box.focus()
    composer_box.fill("草稿输入中不被打断")
    host.evaluate("""() => {
        window.__composer = document.querySelector('[data-form="chat"] textarea');
    }""")
    late.get_by_label("邀请信息").fill(invite)
    late.get_by_role("button", name="加入房间").click()
    expect(host.locator("[data-members]")).to_contain_text("新团友")
    composer_ok = host.evaluate("""() => {
        const ta = document.querySelector('[data-form="chat"] textarea');
        return {
            sameNode: ta === window.__composer,
            focused: document.activeElement === ta,
            value: ta.value,
            xss: window.__xss === undefined,
        };
    }""")
    assert composer_ok["sameNode"] and composer_ok["focused"] and composer_ok["value"] == "草稿输入中不被打断" and composer_ok["xss"], composer_ok

    # 3. Persistent game panel inputs, caret focus, and keyed card <details> under live updates.
    host.locator("[data-game]").get_by_placeholder("角色名").fill("林汐")
    host.locator("[data-game]").get_by_role("button", name="创建我的角色卡").click()
    expect(host.locator(".game-card")).to_have_count(1)
    host.locator("[data-game]").get_by_placeholder("档案栏目，如背包、背景").fill("背包")
    host.locator("[data-game]").get_by_placeholder("栏目内容").fill("黄铜提灯")
    host.locator("[data-game]").get_by_role("button", name="更新栏目").click()
    detail = host.locator(".game-card details").first
    expect(detail).to_be_visible()
    detail.locator("summary").click()
    expect(detail).to_have_attribute("open", "")

    purpose_input = host.locator("[data-game]").get_by_placeholder("用途，如伤害、先攻")
    purpose_input.focus()
    purpose_input.fill("正在输入侦查用途")
    host.evaluate("""() => {
        const input = document.querySelector('[data-game] input[placeholder="用途，如伤害、先攻"]');
        input.setSelectionRange(2, 5);
        window.__purpose = input;
        window.__card = document.querySelector(".game-card");
    }""")

    # Trigger live chat + another player's roll while host is typing in the game panel.
    send(player, "游戏面板输入期间发来的消息")
    roll_resp = player_ctx.request.post(
        room_action,
        data={
            "op": "game.roll",
            "data": {"expression": "1d100", "label": "外部检定"},
            "id": str(uuid4()),
        },
    )
    assert roll_resp.ok
    expect(host.locator("[data-game] .game-list")).to_contain_text("外部检定")

    game_ok = host.evaluate("""() => {
        const input = document.querySelector('[data-game] input[placeholder="用途，如伤害、先攻"]');
        const card = document.querySelector(".game-card");
        const detail = card?.querySelector("details");
        return {
            sameInput: input === window.__purpose,
            focused: document.activeElement === input,
            value: input.value,
            start: input.selectionStart,
            end: input.selectionEnd,
            sameCard: card === window.__card,
            detailOpen: Boolean(detail?.open),
        };
    }""")
    assert game_ok == {
        "sameInput": True,
        "focused": True,
        "value": "正在输入侦查用途",
        "start": 2,
        "end": 5,
        "sameCard": True,
        "detailOpen": True,
    }, game_ok

    # 4. Lazy hidden scenes panel & deterministic map image caching.
    assert len(map_requests) == 0, map_requests
    host.get_by_role("button", name="地图与线索").click()
    scene(host, "map", "港口码头")
    expect(host.locator(".scene-map-image")).to_be_visible()
    expect(host.locator(".scene-map-image")).to_have_js_property("complete", True)
    initial_map_count = len(map_requests)
    assert initial_map_count == 1, map_requests
    host.evaluate("""() => {
        window.__mapImg = document.querySelector(".scene-map-image");
    }""")

    # Unrelated chat + initiative changes must NOT re-download the map PNG.
    send(player, "查看地图时的普通聊天")
    unit_resp = host_ctx.request.post(
        room_action,
        data={
            "op": "game.unit",
            "data": {"name": "巡检机", "score": 12},
            "id": str(uuid4()),
        },
    )
    assert unit_resp.ok
    expect(host.locator("[data-messages]")).to_contain_text("查看地图时的普通聊天")
    assert len(map_requests) == initial_map_count, map_requests
    assert host.evaluate("() => document.querySelector('.scene-map-image') === window.__mapImg")

    # Switch away to game tab, send more updates, switch back -> still no extra PNG download!
    host.get_by_role("button", name="战斗与角色").click()
    send(player, "隐藏地图期间的聊天")
    expect(host.locator("[data-messages]")).to_contain_text("隐藏地图期间的聊天")
    assert len(map_requests) == initial_map_count, map_requests
    host.get_by_role("button", name="地图与线索").click()
    expect(host.locator(".scene-map-image")).to_be_visible()
    assert len(map_requests) == initial_map_count, map_requests
    assert host.evaluate("() => document.querySelector('.scene-map-image') === window.__mapImg")

    # Now change fog on the map -> must fetch fresh PNG once with a new version key.
    room_state = host_ctx.request.get(f"{base}api/rooms/{room_id}").json()
    scene_id = room_state["scenes"]["items"][0]["id"]
    fog_resp = host_ctx.request.post(
        room_action,
        data={
            "op": "scene.fog",
            "data": {"scene": scene_id, "mode": "reveal", "x": 100, "y": 100, "w": 200, "h": 200},
            "id": str(uuid4()),
        },
    )
    assert fog_resp.ok
    expect(host.locator(".scene-map-image")).not_to_have_attribute(
        "src", map_requests[0].removeprefix(base.rstrip("/"))
    )
    assert len(map_requests) == initial_map_count + 1, map_requests

    assert not errors, errors
    host_ctx.close()
    player_ctx.close()
    late_ctx.close()


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        acceptance(base, browser)
        browser.close()
        print("Chrome frontend incremental render acceptance passed.")
