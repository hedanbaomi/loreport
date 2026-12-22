"""Exercise character portraits on a temporary local campaign."""

import argparse
from pathlib import Path
from secrets import token_hex

from tactical_browser import (
    ASSETS,
    api,
    choose_tool,
    command,
    expect,
    launch_browser,
    local_server,
    sync_playwright,
)


def exercise(browser, base, out):
    kp = browser.new_page()
    player = browser.new_page(
        viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True
    )
    errors = []
    for page, name in [(kp, "主持"), (player, "船长")]:
        page.set_default_timeout(5000)
        page.on("pageerror", lambda e: errors.append(str(e)))
        api(page, base, "register", dict(name=name, password=token_hex(16)))
    rid = api(kp, base, "rooms", dict(name="小岛"))["id"]
    path = "rooms/" + rid
    api(player, base, "join", dict(invite=api(kp, base, path)["invite"]))
    api(
        player,
        base,
        path + "/action",
        dict(id=token_hex(12), op="game.card_create", data={"name": "船长"}),
    )
    seat = api(player, base, path)["me"]["id"]
    spec = dict(
        name="渡口",
        version=1,
        rows=["...."] * 4,
        fog=False,
        activate=True,
        tokens=[dict(name="船长", seat=seat, at="A1", art="nurse")],
    )
    api(
        kp,
        base,
        path + "/action",
        dict(id=token_hex(12), op="scene.tactical", data=spec),
    )
    kp.goto(base + "#room/" + rid)
    choose_tool(kp, "战斗")
    kp.get_by_test_id("tactical-open").click()
    board_img = kp.locator(".tac-unit .tac-uploaded img")
    expect(kp.locator(".tac-unit .tac-nurse")).to_have_count(1)
    player.goto(base + "#room/" + rid)
    choose_tool(player, "角色")
    entry = player.get_by_test_id("sheet-portrait")
    if out:
        expect(entry).to_be_visible()
        player.screenshot(path=out / "portrait-entry.png", animations="disabled")
    entry.click()
    picker = player.get_by_test_id("portrait-file")
    picker.set_input_files(
        dict(
            name="oversize.png",
            mimeType="image/png",
            buffer=b"x" * (4 * 1024 * 1024 + 1),
        )
    )
    expect(player.get_by_text("请选择不超过 4 MB 的 PNG、JPEG 或 WebP 立绘")).to_be_visible()
    expect(picker).to_have_value("")
    expect(player.get_by_text("使用所选立绘", exact=True)).to_be_disabled()
    expect(player.get_by_alt_text("立绘预览")).to_be_hidden()
    picker.set_input_files(ASSETS / "nurse.webp")
    if out:
        expect(player.get_by_alt_text("立绘预览")).to_be_visible()
        expect(player.locator("#toast-layer .toast")).to_have_count(0, timeout=7000)
        player.screenshot(path=out / "portrait-upload.png", animations="disabled")
    sent, _ = command(
        player, "game.card_portrait", player.get_by_text("上传并使用", exact=True)
    )
    ref = sent["art"]
    assert ref.startswith("room:")
    expect(board_img).to_have_attribute(
        "src", "/api/" + path + "/tactical-assets/" + ref[5:]
    )
    kp.wait_for_function(
        "document.querySelector('.tac-unit .tac-uploaded img')?.naturalWidth > 0"
    )
    expect(entry).to_have_text("更换战棋立绘")
    entry.click()
    img = player.get_by_alt_text("立绘预览")
    expect(img).to_have_attribute("src", "/api/" + path + "/tactical-assets/" + ref[5:])
    player.wait_for_function(
        "document.querySelector('img[alt=立绘预览]')?.naturalWidth > 0"
    )
    command(player, "game.card_portrait", player.get_by_text("恢复默认", exact=True))
    expect(entry).to_have_text("设置战棋立绘")
    expect(kp.locator(".tac-unit .tac-nurse")).to_have_count(1)
    entry.click()
    player.get_by_label("本团棋子素材").select_option(ref)
    command(
        player, "game.card_portrait", player.get_by_text("使用所选立绘", exact=True)
    )
    expect(entry).to_have_text("更换战棋立绘")
    assert api(player, base, path)["game"]["cards"][0]["portrait"] == ref
    expect(board_img).to_have_count(1)
    assert not errors, errors
    print("PASS phone upload, image read, reset and reuse")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    with local_server() as url, sync_playwright() as pw:
        browser = launch_browser(pw)
        try:
            exercise(browser, url, args.out)
        finally:
            browser.close()
