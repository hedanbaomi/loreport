"""Local tactical catalog UI. Use --live-art to include real public CDN images."""

import argparse
from pathlib import Path
from secrets import token_hex
from urllib.parse import urlsplit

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


def exercise(browser, base, game, out, live):
    phone = game == "coc"
    page = browser.new_page(
        viewport={"width": 390, "height": 844}
        if phone
        else {"width": 1440, "height": 960},
        is_mobile=phone,
        has_touch=phone,
    )
    page.set_default_timeout(14000)
    failed, remote = [], []
    page.on("pageerror", lambda error: failed.append(str(error)))

    def check(route):
        req = route.request
        if req.url.startswith(base):
            route.continue_()
            return
        url = urlsplit(req.url)
        if (
            url.hostname not in {"upload.wikimedia.org", "cdn.jsdelivr.net"}
            or req.resource_type != "image"
            or req.method != "GET"
            or "referer" in req.headers
            or "cookie" in req.all_headers()
            or "authorization" in req.all_headers()
            or url.query
        ):
            failed.append("unexpected outbound request")
            route.abort()
            return
        remote.append(url.path)
        if "red-dragon.webp" in url.path:
            route.abort()
        elif live:
            route.continue_()
        else:
            route.fulfill(
                path=ASSETS / "nurse.webp",
                content_type="image/webp",
                headers={"Access-Control-Allow-Origin": "*"},
            )

    page.route("**/*", check)
    api(page, base, "register", dict(name="主持" + game, password=token_hex(16)))
    rid = api(page, base, "rooms", dict(name="训练场", ruleset=game))["id"]
    url = "rooms/" + rid
    spec = dict(
        version=1,
        name="遭遇",
        fog=False,
        rows=["......"] * 4,
        scale=5,
        unit="尺",
        theme="wild",
        tokens=[
            dict(at="A2", name="法师", side="party", art="mage"),
            dict(at="C2", name="熊地精甲", side="hostile"),
            dict(at="E3", name="红龙", side="hostile"),
        ],
    )
    api(
        page,
        base,
        url + "/action",
        dict(id=token_hex(12), op="scene.tactical", data=spec),
    )
    page.goto(base + "#room/" + rid)
    choose_tool(page, "战斗")
    page.get_by_test_id("tactical-assets").click()
    expect(page.locator(".tac-library")).to_be_visible()
    assert not remote
    page.get_by_role("button", name="怪物图鉴", exact=True).click()
    expect(page.get_by_label("筛选规则")).to_have_value(game)
    expect(page.get_by_test_id("art-choose")).to_be_hidden()
    expect(page.locator(".monster-gallery [data-art]")).to_have_count(12)

    def loaded(selector, index=0):
        image = page.locator(selector).nth(index)
        expect(image).to_be_visible()
        expect(image).to_have_js_property("complete", True)
        assert image.evaluate("img => img.naturalWidth > 0")

    for i in range(12):
        loaded(".monster-gallery img", i)
    assert len(set(remote)) <= 12
    if out:
        page.screenshot(path=out / (game + "-bestiary.png"), animations="disabled")
    page.get_by_role("button", name="下一页").click()
    page.get_by_role("button", name="上一页").click()
    search = page.get_by_role("searchbox", name="搜索怪物")
    search.fill("not a real monster")
    expect(page.locator(".monster-gallery")).to_contain_text("没有匹配")
    query, title, slug = (
        ("犹格斯真菌", "米戈", "mi-go") if phone else ("BugBear", "熊地精", "bugbear")
    )
    search.fill(query)
    page.locator(".monster-gallery").get_by_role(
        "button", name=title, exact=True
    ).click()
    expect(page.locator(".monster-credit a")).to_have_count(2)
    loaded(".monster-gallery img")
    page.get_by_label("目标棋子").select_option(index=1)
    assert page.locator(".tac-library .modal-body").evaluate(
        "e=>e.scrollWidth<=e.clientWidth+1"
    )
    if out:
        page.screenshot(path=out / (game + "-selection.png"), animations="disabled")
    data, _ = command(page, "scene.token", page.get_by_test_id("art-apply"))
    assert data["art"] == "monster:" + slug
    page.get_by_test_id("tactical-open").click()
    expect(page.locator(".tac-unit .tac-beast")).to_have_count(1)
    expect(page.locator(".tac-unit .tac-monster img")).to_have_count(1)
    loaded(".tac-unit .tac-monster img")
    expect(page.locator(".tac-unit .tac-mage")).to_have_count(1)
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    if out:
        expect(page.locator("#toast-layer .toast")).to_have_count(0)
        page.screenshot(path=out / (game + "-board.png"), animations="disabled")
    if phone:
        # The local index may be temporarily unavailable after a page reload.
        page.route("**/v3/media/monsters.json", lambda route: route.abort())
        page.reload()
        choose_tool(page, "战斗")
        page.get_by_test_id("tactical-assets").click()
        page.get_by_role("button", name="怪物图鉴", exact=True).click()
        expect(page.locator(".tac-library")).to_contain_text("怪物图鉴暂时不可用")
        page.keyboard.press("Escape")
        page.get_by_test_id("tactical-open").click()
        expect(page.locator(".tac-unit .tac-beast")).to_have_count(2)
    assert not failed, failed
    print(
        "PASS",
        game,
        "catalog, filters, source, selection, loaded token and offline fallback",
        len(set(remote)),
        "unique lookups",
        flush=True,
    )
    page.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--live-art", action="store_true")
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(exist_ok=True, parents=True)
    with local_server() as base, sync_playwright() as pw:
        browser = launch_browser(pw)
        try:
            for game in ("dnd", "coc"):
                exercise(browser, base, game, args.out, args.live_art)
        finally:
            browser.close()
