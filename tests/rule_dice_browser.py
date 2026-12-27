"""Rule forms against the actual server guides, in an isolated V3 browser."""

from playwright.sync_api import expect, sync_playwright

from browser_acceptance import launch_browser, local_server
import rule_profiles

PREPARE = """
async () => {
    const {createDicePanel} = await import("/v3/js/dice-panel.js");
    const {createSheetPanel} = await import("/v3/js/sheet-panel.js");
    const {createCombatPanel} = await import("/v3/js/combat-panel.js");
    window.calls = [];
    const act = async (op, data, id) => {
        calls.push({op, data, id});
        if (window.fail) throw Object.assign(Error("规则已更新"), {status: window.fail - 1});
        if (window.wait) await new Promise(resolve => window.release = resolve);
        return {total: 5};
    };
    window.dice = createDicePanel({act});
    const sheet = createSheetPanel({act, onQuickRollAttribute: dice.prefillAttributeRoll});
    const combat = createCombatPanel({act});
    const pane = document.createElement("section");
    pane.className = "work-pane";
    pane.style = "position:fixed;inset:0;max-width:380px";
    document.body.replaceChildren(pane, document.getElementById("toast-layer"));
    pane.append(dice.el, sheet.el, combat.el);
    window.update = () => {
        dice.update(view);
        sheet.update(view);
        combat.update(view);
    };
    window.load = guide => {
        window.view = {
            ruleset: guide?.family || "custom", ruleGuide: guide,
            me: {id:"p",role:"kp"}, seats: [{id:"p",name:"船长"},{id:"other",name:"水手"}],
            game: {
                cards: [{id:"pc",seat:"p",name:"菲奥娜",core:{力量:16,先攻:12,射击:3,侦查:55,SAN:60}}],
                initiative:[{id:"unit",name:"甲",score:4}], rolls: [],
            },
        };
        update();
    };
}
"""


def guide(profile, custom=None):
    return rule_profiles.guide(
        dict(
            settings=dict(
                ruleset=rule_profiles.family(profile),
                ruleProfile=profile,
                customRules=custom,
            )
        )
    )


def verify(page, base):
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.goto(base)
    page.evaluate(PREPARE)
    element = page.get_by_test_id
    choose = element("rule-check").select_option
    roll = element("dice-roll-submit")
    form = element("dice-rule-section")
    attr = page.get_by_label("选择属性或技能", exact=True)
    visibility = page.get_by_label("骰点可见性", exact=True)

    def last():
        return page.evaluate("calls.at(-1)")

    def load(profile, custom=None):
        data = guide(profile, custom)
        page.evaluate("load", data)
        return data

    page.evaluate("load(null)")
    expect(element("custom-dice-mode-generic")).to_be_visible()
    custom = element("dice-custom-section")
    custom.get_by_label("通用骰式").fill("3d6")
    custom.get_by_label("目标值（可选）").fill("12")
    element("custom-dice-mode-coc").click()
    custom.get_by_label("目标技能值").fill("75")
    element("custom-dice-mode-dnd").click()
    roll.click()
    assert last()["data"] == dict(system="dnd", modifier=0), last()
    custom.get_by_label("难度 DC").fill("15")
    custom.get_by_label("骰式 (如").fill("1d20+4")
    for mode, fields in (
        ("generic", dict(expression="3d6", target=12)),
        ("coc", dict(bonus=0, target=75)),
        ("dnd", dict(expression="1d20+4", target=15)),
    ):
        element("custom-dice-mode-" + mode).click()
        page.evaluate("update()")
        roll.click()
        assert last()["data"] == dict(system=mode, **fields), last()

    page.get_by_label("选择角色卡", exact=True).select_option("pc")
    attr.select_option("力量")
    custom.get_by_label("额外调整值").fill("+2")
    custom.get_by_label("检定标注").fill("推门")
    element("custom-dice-mode-coc").click()
    attr.select_option("侦查")
    roll.click()
    assert last()["data"] == dict(system="coc", bonus=0, card="pc", attribute="侦查")
    element("custom-dice-mode-dnd").click()
    roll.click()
    assert last()["data"] == dict(
        system="dnd", card="pc", attribute="力量", attributeMode="score",
        modifier="+2", target=15, label="推门",
    )

    card = page.get_by_label("选择角色卡", exact=True)
    calculation = custom.get_by_label("D&D 属性计算方式")
    calculation.select_option("modifier")
    element("custom-dice-mode-coc").click()
    card.select_option("")
    card.select_option("pc")
    element("custom-dice-mode-dnd").click()
    roll.click()
    assert last()["data"] == dict(
        system="dnd", card="pc", attribute="力量", attributeMode="modifier",
        modifier="+2", target=15, label="推门",
    ), last()

    page.evaluate("view.game.cards.push({id:'pc2',seat:'p',name:'乙',core:{力量:16}}); update()")
    for change in ("unbind", "switch_card", "remove_attribute"):
        element("custom-dice-mode-coc").click()
        if change != "remove_attribute":
            card.select_option("" if change == "unbind" else "pc2")
        else:
            page.evaluate("delete view.game.cards[0].core.力量; update()")
        element("custom-dice-mode-dnd").click()
        expect(calculation).to_have_value("auto")
        roll.click()
        assert last()["data"] == dict(system="dnd", modifier=0, target=15, label="推门"), last()
        if change != "remove_attribute":
            card.select_option("pc")
            attr.select_option("力量")
            calculation.select_option("modifier")
            custom.get_by_label("额外调整值").fill("+2")
    page.evaluate("view.game.cards.pop(); view.game.cards[0].core.力量 = 16; update()")

    page.evaluate("view.game.collecting = true; update()")
    initiative = custom.get_by_label("录入我的先攻值")
    initiative.check()
    element("custom-dice-mode-generic").click()
    expect(initiative).not_to_be_checked()
    roll.click()
    assert "initiative" not in last()["data"]
    initiative.check()
    page.evaluate("view.game.collecting = false; update(); view.game.collecting = true; update()")
    expect(initiative).not_to_be_checked()

    element("custom-dice-mode-dnd").click()
    attr.select_option("")
    custom.get_by_label("额外调整值").fill("+7")
    element("custom-dice-mode-coc").click()
    page.get_by_label("选择角色卡", exact=True).select_option("")
    element("custom-dice-mode-dnd").click()
    roll.click()
    assert last()["data"]["modifier"] == "+7" and "attribute" not in last()["data"]

    for profile in ("dnd5e", "coc7"):
        load(profile)
        expect(element("show-rule-checks")).to_be_visible()
        element("show-rule-checks").click()
        if profile == "coc7":
            choose("hard")
            element("rule-bonus").select_option("-2")
            element("rule-target").fill("75")
            roll.click()
            assert last()["data"]["bonus"] == -2
        form.get_by_text("返回快捷掷骰").click()
        expect(element("show-rule-checks")).to_be_visible()

    data = load("dnd3r")
    choose("attack")
    expect(element("rule-advantage")).to_have_count(0)
    expect(element("panel-combat").get_by_text("自动 1d20")).to_have_count(0)
    page.locator(".stat-cell").filter(has_text="射击").click()
    element("rule-threat").fill("19")
    element("rule-target").fill("15")
    element("rule-modifier").fill("-1")
    element("rule-attributeMode").select_option("modifier")
    visibility.select_option("self_gm")
    page.get_by_label("额外知情席位").select_option("other")
    page.evaluate("view.seats[1].name='改名'; update(); window.wait=true")
    before = page.evaluate("calls.length")
    roll.evaluate("node => { node.click(); node.click(); }")
    assert page.evaluate("calls.length") == before + 1
    assert last()["op"] == "game.roll"
    assert last()["data"] == dict(
        ruleCheck="attack",
        expression="1d20",
        ruleRevision=data["revision"],
        system="dnd",
        attribute="射击",
        card="pc",
        attributeMode="modifier",
        target=15,
        threat=19,
        modifier=-1,
        visibility="self_gm",
        audience=["other"],
    )
    page.evaluate("""() => {
        view.game.rolls = [{
            id:"a", seat:"p", ruleProfile:"dnd3r", ruleCheck:"attack", system:"dnd",
            total:21, expression:"1d20", target:15, result:"重击已确认", audience:["p","other"],
            detail:[
                {values:[19], chosen:19, modifier:2},
                {dice:"1d20", values:[16], chosen:16, modifier:2, confirmation:true, total:18}
            ]
        }];
        update();
        window.wait=false;
        release();
    }""")
    expect(element("roll-entry")).to_contain_text("重击确认 d20 [16] +2 = 18")
    expect(element("roll-entry")).to_contain_text("暗骰")
    assert page.evaluate("calls.length") == before + 1
    expect(roll).to_be_enabled()
    page.evaluate("window.fail=1")
    roll.click()
    key = last()["id"]
    expect(page.locator("#toast-layer")).to_contain_text("未收到掷骰回执")
    page.evaluate("window.fail=0")
    roll.click()
    assert last()["id"] == key
    page.evaluate("window.fail=401")
    roll.click()
    expect(page.locator("#toast-layer")).to_contain_text("规则已更新")
    page.evaluate("window.fail=0")
    visibility.select_option("public")
    choose("initiative")
    page.evaluate("view.game.collecting=true; update()")
    form.get_by_role("checkbox").check()
    roll.click()
    assert last()["data"]["initiative"] and "target" not in last()["data"]

    load("coc6")
    expect(page.locator(".stat-half")).to_have_count(0)
    expect(element("coc-vitals")).not_to_contain_text("幸运")
    expect(element("rule-bonus")).to_have_count(0)
    expect(element("coc-bonus-bar")).to_have_count(0)
    before = page.evaluate("calls.length")
    page.locator(".stat-cell").filter(has_text="力量").click()
    expect(element("rule-check")).to_have_value("stat")
    expect(element("rule-value")).to_be_hidden()
    assert page.evaluate("calls.length") == before
    roll.click()
    assert last()["data"]["attribute"] == "力量" and "value" not in last()["data"]
    choose("resist")
    attr.select_option("")
    element("rule-value").fill("12")
    element("rule-target").fill("9")
    roll.click()
    assert last()["data"]["value"] == 12 and last()["data"]["target"] == 9
    assert "attribute" not in last()["data"]
    page.evaluate("""() => {
        view.game.rolls = [{id: "r", system: "coc", seat: "p", total: 52, target: 65, result: "成功",
            detail: [{active:12, passive:9, candidates:[52], tens:[5], ones:2}]}];
        update();
    }""")
    expect(element("roll-entry")).to_contain_text("主动 12 · 被动 9")
    page.locator(".stat-cell").filter(has_text="SAN").click()
    expect(element("rule-check")).to_have_value("san")
    roll.click()
    assert "target" not in last()["data"] and "bonus" not in last()["data"]

    load("dnd5r")
    choose("concentration")
    element("rule-advantage").select_option("advantage")
    element("rule-target").fill("100")
    roll.click()
    assert last()["data"]["advantage"] == "advantage"
    assert "attribute" not in last()["data"]
    for profile in ("pf2e", "fate", "pbta", "custom"):
        data = load(
            profile, rule_profiles.CUSTOM_EXAMPLE if profile == "custom" else None
        )
        choice = data["checks"][0]
        if choice["target"] == "required":
            element("rule-target").fill("5")
        element("rule-modifier").fill("-2")
        roll.click()
        assert last()["data"]["expression"] == choice["expression"]
        assert last()["data"]["ruleCheck"] == choice["id"]
        assert "advantage" not in last()["data"]
    expect(form).to_contain_text("成功但有代价")
    choose("observe")
    page.locator(".stat-cell").filter(has_text="射击").click()
    roll.click()
    assert (
        last()["data"]["attribute"] == "射击" and last()["data"]["expression"] == "3d6"
    )
    assert "value" not in last()["data"]
    attr.select_option("")
    element("rule-value").fill("5")
    roll.click()
    assert last()["data"]["value"] == 5 and "attribute" not in last()["data"]
    page.evaluate("""() => {
        view.game.rolls = [
          {id:"pool", total:2, detail:[{dice:"5d6",values:[1,5,6,4,3], hits:2,hitAt:5}]},
          {id:"fate", total:3, detail:[{values:[1,2,3,2],faces:[-1,0,1,0]}, {modifier:-8}, {modifier:3}]}
        ];
        update();
    }""")
    expect(element("roll-entry").first).to_contain_text("4dF [-1, 0, +1, 0] +3")
    expect(element("roll-entry").last).to_contain_text("≥ 5 命中 2 枚")
    choose("")
    element("rule-expression").fill("2d8+3")
    roll.click()
    assert last()["data"] == dict(system="generic", expression="2d8+3")
    load("custom", {"notes": "<b>由主持裁定</b>", "checks": []})
    expect(form).to_contain_text("<b>由主持裁定</b>")
    expect(element("rule-expression")).to_have_value("")
    page.evaluate("view.me.role='observer'; update()")
    element("rule-expression").fill("2d6")
    before = page.evaluate("calls.length")
    roll.click()
    assert page.evaluate("calls.length") == before
    for width in (320, 1280):
        page.set_viewport_size(dict(width=width, height=820))
        load("dnd3r")
        choose("attack")
        assert form.evaluate("node => node.scrollWidth <= node.clientWidth")
    assert not errors, errors


if __name__ == "__main__":
    with local_server() as base, sync_playwright() as pw:
        browser = launch_browser(pw)
        try:
            page = browser.new_page()
            page.set_default_timeout(3500)
            verify(page, base)
            print("rule dice browser checks passed")
        finally:
            browser.close()
