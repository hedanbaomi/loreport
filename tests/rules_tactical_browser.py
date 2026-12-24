"""One live board, two seats, rule changes and map-based checks. No model provider."""
import argparse
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser, local_server
import rule_profiles
from tactical_browser import api, command, mode, on_field
from tactical_effects_browser import campaign, open_board


def verify(browser, base, out):
    gm, pl, path, scene, act, errors = campaign(browser, base)
    act("room.settings", ruleProfile="dnd3r")
    for page in (gm, pl):
        open_board(page, base, path)
        expect(page.locator(".tac-round")).to_contain_text("3R")
    pl.get_by_test_id("battle-chat-toggle").wait_for()

    def pick(page, key, **values):
        mode(page, "ranged")
        select = page.get_by_test_id("tactical-check")
        if not select.is_visible():
            page.locator(".tac-compact summary").click()
        select.select_option(key)
        for field, value in values.items():
            page.get_by_test_id("tactical-rule-" + field).fill(str(value))
        on_field(page, "G4", True).click()
        expect(page.get_by_test_id("tactical-confirm")).to_be_enabled()
        if out:
            expect(page.locator(".tac-fx")).to_have_count(0)
        for cls in (".tac-panel", ".tac-dice"):
            assert page.locator(cls).evaluate("el=>el.scrollWidth<=el.clientWidth+1"), cls

    def verify_roll(page, key, i):
        sent, _ = command(page, "game.roll")
        assert sent.get("ruleCheck") == key
        assert sent["tactical"]["scene"] == scene and sent["tactical"]["to"] == "G4"
        both = [api(p, base, path) for p in (gm, pl)]
        for view in both:
            rolls = view["game"]["rolls"]
            assert len(rolls) == i
            last = rolls[-1]
            assert last.get("ruleCheck") == key
            assert last["ruleRevision"] == view["ruleGuide"]["revision"]
            if key:
                assert sent["ruleRevision"] == last["ruleRevision"]
            else:
                assert last["system"] == "generic" and "ruleRevision" not in sent
        assert both[0]["game"]["rolls"] == both[1]["game"]["rolls"]
        return sent

    pick(gm, "attack", modifier=5, threat=19, target=16)
    if out:
        gm.screenshot(path=out / "tactical-3r-desktop.png")
    assert not gm.get_by_test_id("tactical-rule-advantage").count()
    assert verify_roll(gm, "attack", 1)["threat"] == 19
    pick(pl, "attack", modifier=3, target=15)
    # No old target or AC can remain armed after an in-place rule change.
    act("room.settings", ruleProfile="coc6")
    for page in (gm, pl):
        expect(page.locator(".tac-round")).to_contain_text("CoC 6")
        expect(page.get_by_test_id("tactical-check")).to_have_count(0)
    pick(pl, "skill", target=75)
    assert not pl.get_by_test_id("tactical-rule-bonus").count()
    if out:
        pl.screenshot(path=out / "tactical-coc6-phone.png")
    assert verify_roll(pl, "skill", 2)["target"] == 75

    act("room.settings", ruleProfile="custom", customRules=rule_profiles.CUSTOM_EXAMPLE)
    expect(pl.locator(".tac-round")).to_contain_text("自定义")
    pick(pl, "observe", value=5)
    if out:
        pl.screenshot(path=out / "tactical-pool-phone.png")
    sent = verify_roll(pl, "observe", 3)
    assert sent["value"] == 5 and sent["expression"] == "3d6"
    assert api(pl, base, path)["game"]["rolls"][-1]["expression"] == "5d6"
    pick(pl, "", expression="1d6+2")
    assert verify_roll(pl, None, 4)["expression"] == "1d6+2"
    assert not errors, errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshots", type=Path)
    output = parser.parse_args().screenshots
    if output:
        output.mkdir(exist_ok=True, parents=True)
    with local_server() as site, sync_playwright() as pw:
        chrome = launch_browser(pw)
        try:
            verify(chrome, site, output)
            print("Desktop + phone board shared all four rolls. Rule change cleared pending aim.")
        finally:
            chrome.close()
