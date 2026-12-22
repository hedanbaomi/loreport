"""Temporary CoC room: tactical library, private uploads and personal background."""

import argparse
import json
from pathlib import Path
from secrets import token_hex

from tactical_browser import ASSETS, api, choose_tool, command, expect, launch_browser, local_server, sync_playwright

PROPS = {"desk": "cover", "chairs": "difficult", "electric": "hazard", "rubble": "difficult"}


def exercise(browser, base, out):
    kp = browser.new_page(viewport={"width": 1470, "height": 960})
    pl = browser.new_page(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True)
    errors, images = [], set()

    def inspect(response):
        if response.request.resource_type != "image":
            return
        if not response.ok and response.status != 304:
            errors.append((response.url, response.status))
        images.add(response.url.split("/")[-1])

    def shot(page, name):
        if out:
            expect(page.locator("#toast-layer .toast")).to_have_count(0)
            page.evaluate("document.fonts.ready")
            page.wait_for_timeout(300)
            page.screenshot(path=out / (name + ".png"), animations="disabled")

    for page, name in ((kp, "主持"), (pl, "调查员")):
        page.on("pageerror", lambda err: errors.append(str(err)))
        page.on("response", inspect)
        page.set_default_timeout(8500)
        api(page, base, "register", {"name": name, "password": token_hex(15)})
    rid = api(kp, base, "rooms", {"name": "金菊救济院", "ruleset": "coc"})["id"]
    room = "rooms/" + rid
    api(pl, base, "join", {"invite": api(kp, base, room)["invite"]})
    seat = api(pl, base, room)["me"]["id"]
    for page in (kp, pl):
        page.goto(base + "#room/" + rid)
        choose_tool(page, "战斗")
        page.get_by_test_id("tactical-assets").click()
    expect(pl.get_by_test_id("tactical-design")).to_have_count(0)
    expect(kp.get_by_test_id("art-apply")).to_be_hidden()

    def tab(page, kind):
        page.locator(".art-tabs [data-kind=" + kind + "]").click()

    def option(page, ref):
        return page.locator(f'.art-gallery [data-art="{ref}"]')

    # All local art is available without fetching another campaign's catalog.
    catalog = json.loads((ASSETS.parent / "tactical-art.json").read_text("utf8"))
    for kind, stock in catalog.items():
        for page in (kp, pl):
            tab(page, kind)
            tiles = page.locator(".art-gallery button[data-art]")
            assert tiles.evaluate_all("items => items.map(el => el.dataset.art)") == list(stock)
            assert not page.locator(".art-gallery").evaluate("e => e.scrollWidth > e.clientWidth + 1")
            page.locator(".art-gallery img").evaluate_all(
                """async images => {
                  for (const img of images) img.loading = "eager";
                  await Promise.all(images.map(img => img.decode()));
                }"""
            )
            if kind == "token":
                assert page.locator(".art-gallery .tac-illustration img").evaluate_all(
                    """images => images.length >= 22 && images.every(img => {
                      const box = img.closest(".art-picture").getBoundingClientRect();
                      const item = img.getBoundingClientRect();
                      return getComputedStyle(img).objectFit === "contain" && item.height > 0
                        && item.top >= box.top - 1 && item.bottom <= box.bottom + 1
                        && item.left >= box.left - 1 && item.right <= box.right + 1;
                    })"""
                )
                for art in ("mage-jade", "mage-ember", "cleric-lotus", "cleric-dawn"):
                    expect(option(page, art).locator("img")).to_have_attribute("src", f"/v3/media/tactical/{art}.webp")
            shot(page, ("phone-" if page is pl else "host-") + "stock-" + kind)

    def upload(kind, name, file):
        tab(pl, kind)
        pl.get_by_test_id("art-file").set_input_files(ASSETS / file)
        pl.get_by_label("素材名称").fill(name)
        with pl.expect_response(lambda r: r.request.method == "POST" and "tactical-assets?" in r.url) as posted:
            pl.get_by_test_id("art-upload").click()
        assert posted.value.ok
        ref, = [item["id"] for item in api(pl, base, room)["tacticalAssets"]
                if item["name"] == name and item["kind"] == kind and item["own"]]
        expect(option(pl, ref)).to_have_attribute("aria-pressed", "true")
        tab(kp, kind)
        expect(option(kp, ref)).to_be_visible()
        return ref

    bg = upload("background", "本团石板街", "street.webp")
    shot(pl, "phone-library")
    token = upload("token", "随行医生", "nurse.webp")
    shot(kp, "token-library")
    prop = upload("terrain", "走廊碎石", "rubble.webp")
    shot(kp, "terrain-library")
    for page in (kp, pl):
        page.get_by_label("关闭弹窗").click()
    kp.get_by_test_id("tactical-design").click()
    editor = kp.get_by_test_id("tactical-json")
    spec = dict(
        version=1, name="金菊救济院大厅", fog=False, unit="米", theme="hall",
        rows=["#####.#####", "#.........#", "#.......E.#", "#.........#", "#......C..#",
              "#...D.....#", "#......R..#", "#.........#", "#.........#", "#.........#", "###########"],
        tokens=[dict(at="F2", name="陈澄", seat=seat, art="detective", side="party"),
                dict(at="C5", name="护士小方", art="nurse"), dict(at="E8", name="畸兽", art="beast", side="hostile"),
                dict(at="B9", name="伏哨", art="cultist", side="hostile", visibility=[]),
                dict(at="H8", name="管家", art="civilian"), dict(at="I4", name="巡警", art="officer")],
        legend={k: dict(kind=PROPS[art], art=art, name=name) for k, art, name in [
            ("E", "electric", "裸露电线"), ("D", "desk", "橡木桌"), ("C", "chairs", "倒椅"), ("R", "rubble", "碎石")]})
    editor.fill(json.dumps(spec, ensure_ascii=False))
    kp.get_by_test_id("tactical-preview").click()
    expect(kp.locator(".tac-draft .tac-decor")).to_have_count(4)
    _, created = command(kp, "scene.tactical", kp.get_by_test_id("tactical-create"))
    sid = created["id"]
    for page, count in ((kp, 6), (pl, 5)):
        page.get_by_test_id("tactical-open").click()
        expect(page.locator(".tac-unit")).to_have_count(count)
        expect(page.locator(".tac-field")).to_have_attribute("data-theme", "hall")
        expect(page.locator(".tac-decor")).to_have_count(4)
        if page is pl:
            expect(page.locator(".tac-modal")).not_to_contain_text("伏哨")
        shot(page, "host-hall" if page is kp else "phone-hall")
        page.get_by_label("关闭弹窗").click()
    for key in ["nurse", "civilian", "officer", "cultist", "street", "hall", *PROPS]:
        assert key + ".webp" in images, (key, images)
    # Every preset gets a useful default without silently overriding the KP.
    kp.get_by_test_id("tactical-assets").click()
    tab(kp, "terrain")
    for key, item in catalog["terrain"].items():
        option(kp, key).click()
        expect(kp.get_by_label("通行规则")).to_have_value(item["kind"])
        expect(kp.get_by_label("地形名称")).to_have_value(item["name"])
    option(kp, "firepit").click()
    kp.get_by_label("格号", exact=True).fill("G6")
    sent, _ = command(kp, "scene.settings", kp.get_by_test_id("art-apply"))
    assert sent["terrain"]["kind"] == "hazard"
    for kind, key, op in [("background", "sanctuary", "scene.settings"),
                          ("token", "mage-jade", "scene.token"), ("terrain", "ashes", "scene.settings")]:
        kp.get_by_test_id("tactical-assets").click()
        tab(kp, kind)
        option(kp, key).click()
        if kind == "token":
            kp.get_by_label("目标棋子").select_option(index=0)
        if kind == "terrain":
            kp.get_by_label("格号", exact=True).fill("G6")
        sent, _ = command(kp, op, kp.get_by_test_id("art-apply"))
        assert key in json.dumps(sent)
    for page in (kp, pl):
        page.get_by_test_id("tactical-open").click()
        expect(page.locator(".tac-field")).to_have_attribute("data-theme", "sanctuary")
        expect(page.locator(".tac-unit .tac-mage-jade img")).to_have_count(1)
        expect(page.locator('.tac-tile[data-cell="G6"]')).to_have_attribute("data-kind", "floor")
        shot(page, "stock-active" if page is kp else "phone-stock-active")
        page.get_by_label("关闭弹窗").click()
    pl.get_by_test_id("tactical-assets").click()
    option(pl, bg).click()
    pl.get_by_test_id("art-apply").click()
    pl.get_by_test_id("tactical-open").click()
    expect(pl.locator(".tac-field")).to_have_attribute("data-theme", "uploaded")
    assert api(kp, base, room)["scenes"]["items"][0]["tactical"]["theme"] == "sanctuary"
    pl.get_by_label("关闭弹窗").click()
    pl.get_by_test_id("tactical-assets").click()
    pl.get_by_role("button", name="跟随主持").click()
    for kind, ref, op in [("token", token, "scene.token"), ("terrain", prop, "scene.settings"),
                           ("background", bg, "scene.settings")]:
        kp.get_by_test_id("tactical-assets").click()
        tab(kp, kind)
        option(kp, ref).click()
        if kind == "token":
            kp.get_by_label("目标棋子").select_option(index=0)
        elif kind == "terrain":
            kp.get_by_label("格号", exact=True).fill("D8")
            kp.get_by_label("通行规则").select_option("difficult")
        else:
            shot(kp, "background-library")
        sent, _ = command(kp, op, kp.get_by_test_id("art-apply"))
        assert ref in json.dumps(sent) and sent["scene"] == sid
    kp.get_by_test_id("tactical-open").click()
    expect(kp.locator(".tac-field")).to_have_attribute("data-theme", "uploaded")
    expect(kp.locator(".tac-unit .tac-uploaded")).to_have_count(1)
    expect(kp.locator('.tac-tile[data-cell="D8"]')).to_have_attribute("data-kind", "difficult")
    shot(kp, "room-materials")
    kp.get_by_label("关闭弹窗").click()
    # A draft can switch between supplied templates without posting a new scene.
    kp.get_by_test_id("tactical-design").click()
    for template, title in [("hall", "金菊救济院"), ("street", "雨夜街口"),
                            ("sanctuary", "月下圣堂"), ("railway", "雨夜车站")]:
        kp.get_by_label("地图示例").select_option(template)
        kp.get_by_role("button", name="载入示例").click()
        kp.wait_for_function("s => document.querySelector('[data-testid=tactical-json]').value.includes(s)", arg=title)
        kp.get_by_test_id("tactical-preview").click()
        expect(kp.locator(".tac-draft .tac-field")).to_have_attribute("data-theme", template)
        if template in ("sanctuary", "railway"):
            expect(kp.locator(".tac-draft .tac-illustration img")).to_have_count(5)
            source = json.loads((ASSETS / (template + ".json")).read_text("utf8"))
            tiles = sum(ch in source["legend"] for row in source["rows"] for ch in row)
            expect(kp.locator(".tac-draft .tac-decor")).to_have_count(tiles)
            shot(kp, template + "-preview")
        kp.get_by_test_id("tactical-preview").click()
    kp.get_by_label("关闭弹窗").click()
    assert len(api(kp, base, room)["scenes"]["items"]) == 1
    pl.get_by_test_id("tactical-assets").click()
    api(kp, base, room + "/action", dict(op="seat.update", id=token_hex(12), data=dict(seat=seat, role="observer")))
    expect(pl.locator(".tac-library")).to_have_count(0)
    expect(pl.get_by_test_id("tactical-assets")).to_have_count(0)
    assert not errors, errors
    for page in (kp, pl):
        page.close()
    print("PASS desktop and mobile, stock catalog, 3 uploads, permissions, personal and shared appearance")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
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
