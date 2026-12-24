// The current seat projection is the only source of checks and their fields.
// Never infer a success tier, roll a confirmation or expand a dice pool here.
import { el, toast } from "./dom.js";

const field = (title, input) => el("label", { class: "field" },
  el("span", { class: "field-label" }, title), input);
const option = (value, label) => el("option", { value }, label);

// The table and the battlefield both submit the same typed server operation.
export function ruleInputs({ guide, card, attribute, button, tactical = false, defaultExpression = "" }) {
  const checks = guide.checks || [];
  const picker = el("select", { "data-testid": tactical ? "tactical-check" : "rule-check" },
    checks.map(c => option(c.id, c.name)), option("", "自由掷骰 · 只报点数"));
  const description = el("div", { class: "field-hint", "aria-live": "polite" });
  const bands = el("div", { class: "rule-dice-bands" });
  const expression = el("span", { class: "badge font-mono" });
  const fields = el("div", { class: "rule-dice-fields" });
  let collecting = false;
  let check;
  let controls;
  const has = name => check?.params.includes(name);
  function add(name, title, input) {
    input.name = name;
    input.dataset.testid = (tactical ? "tactical-rule-" : "rule-") + name;
    controls[name] = input;
    fields.append(field(title, input));
  }
  function number(name, title, attrs = {}) {
    add(name, title, el("input", { type: "number", step: 1, ...attrs }));
  }

  function sync() {
    const reading = has("attribute") && attribute?.value;
    // These alternatives are exclusive. Retain a manual value for switching back.
    for (const [name, hide] of [
      ["target", reading && check.attributeMode === "target"],
      ["value", reading && ["stat", "pool"].includes(check.attributeMode)],
      ["attributeMode", !reading], ["initiative", !collecting],
    ]) {
      if (!controls[name]) continue;
      controls[name].disabled = !!hide;
      controls[name].parentElement.hidden = !!hide;
    }
  }

  function render() {
    check = checks.find(c => c.id === picker.value);
    fields.replaceChildren();
    controls = {};
    expression.hidden = !check;
    expression.textContent = check?.expression || "";
    description.textContent = check?.description || "仅记录骰点，结果由主持裁决。";
    bands.hidden = !check?.bands?.length;
    bands.replaceChildren();
    if (!bands.hidden) {
      for (const band of check.bands) bands.append(el("span", null, "≥ " + band.min + " · " + band.label));
      bands.append(el("span", null, "其余 · " + check.fallback));
    }
    if (button) button.textContent = check ? "执行检定" : "自由掷骰";
    if (!check) {
      add("expression", "骰式", el("input", { type: "text", required: true, maxlength: 120, value: defaultExpression, placeholder: "例如 2d6+3" }));
      return;
    }
    if (card && attribute && has("attribute")) {
      const attributeLabel = {
        add: "属性 / 技能加值", pool: "属性作骰子枚数", target: "属性作目标值", stat: check.valueLabel,
      }[check.attributeMode];
      fields.append(field("角色卡", card), field(attributeLabel || "属性 / 技能", attribute));
    }
    if (attribute && has("attributeMode")) {
      add("attributeMode", "卡面换算", el("select", null,
        option("", "自动识别"), option("score", "基础属性转调整值"), option("modifier", "直接使用加值")));
    }
    if (has("value")) {
      number("value", check.valueLabel || (check.attributeMode === "pool" ? "骰子枚数" : "原始属性"),
        { required: check.attributeMode === "stat", placeholder: "手动输入" });
    }
    if (has("target")) {
      number("target", check.targetLabel || "目标值", {
        required: check.target === "required" && check.defaultTarget == null,
        placeholder: check.defaultTarget != null ? "默认 " + check.defaultTarget : check.target === "required" ? "必填" : "可选",
      });
    }
    if (has("modifier")) number("modifier", "额外修正", { placeholder: "±0" });
    if (has("advantage")) {
      add("advantage", "优劣势", el("select", null,
        option("", "常规"), option("advantage", "优势"), option("disadvantage", "劣势")));
    }
    if (has("bonus")) {
      add("bonus", "奖惩骰", el("select", null,
        option("", "常规"), option(1, "奖励 1"), option(2, "奖励 2"), option(-1, "惩罚 1"), option(-2, "惩罚 2")));
    }
    if (has("threat")) {
      number("threat", "重击威胁下界", { min: 2, max: 20, placeholder: "默认 20" });
    }
    if (!tactical && has("initiative")) {
      controls.initiative = el("input", { type: "checkbox", name: "initiative" });
      fields.append(el("label", { class: "checkbox-row" }, controls.initiative, "录入我的先攻值"));
    }
    sync();
  }

  picker.addEventListener("change", render);
  function read() {
    for (const input of Object.values(controls)) {
      if (!input.reportValidity()) throw new Error("请检查检定参数");
    }
    const data = check
      ? { ruleCheck: check.id, ruleRevision: guide.revision, expression: check.expression, system: check.system }
      : { system: "generic" };
    if (has("attribute") && attribute?.value) {
      data.card = card.value;
      data.attribute = attribute.value;
    }
    for (const [key, input] of Object.entries(controls)) {
      if (input.disabled || !input.value.trim()) continue;
      if (input.type === "checkbox") {
        if (input.checked) data[key] = true;
      } else {
        data[key] = input.type === "number" || key === "bonus" ? Number(input.value) : input.value.trim();
      }
    }
    if (!data.expression) throw new Error("请填写骰式");
    return data;
  }
  const details = [el("div", { class: "rule-dice-summary" }, expression, description), bands, fields];
  render();
  return {
    picker, details, read, render, sync,
    canUseCard: () => has("attribute"),
    collect(active) {
      collecting = active;
      if (!collecting && controls.initiative) controls.initiative.checked = false;
      sync();
    },
  };
}

export function createRuleDice({ guide, card, attribute, visibility, audience, submit, back }) {
  const heading = el("div", { class: "tool-card-head" },
    el("h3", { class: "tool-card-title" }, guide.profile === "custom" && guide.rule && guide.rule !== guide.name
      ? "桌规 · " + guide.rule : guide.name),
    back && el("button", { type: "button", class: "btn-xs", onClick: back }, "返回快捷掷骰"));
  const help = el("details", { class: "rule-dice-help" },
    el("summary", null, "查看本桌约定"),
    [guide.description, guide.notes, guide.manual].filter(Boolean).map(line => el("p", null, line)));
  const label = el("input", { type: "text", maxlength: 120, placeholder: "可选，如搜索暗门" });
  const button = el("button", { type: "submit", class: "btn-room-accent", "data-testid": "dice-roll-submit" });
  const inputs = ruleInputs({ guide, card, attribute, button });
  const { picker } = inputs;
  const checks = guide.checks || [];
  const form = el("form", { class: "rule-dice" },
    heading, help, field("检定方式", picker),
    ...inputs.details,
    field("检定标注", label), field("可见范围", visibility), audience, button);
  if (!checks.length) help.open = true;

  form.addEventListener("change", inputs.sync);
  form.addEventListener("submit", event => {
    event.preventDefault();
    let data;
    try {
      data = inputs.read();
    } catch (error) {
      return toast(error.message, "warn");
    }
    if (label.value.trim()) data.label = label.value.trim();
    submit(data);
  });
  return {
    form, button,
    update(view) {
      inputs.collect(!!view.game?.collecting);
    },
    prefill(key) {
      let next = inputs.canUseCard() ? picker.value : checks.find(c => c.params.includes("attribute"))?.id;
      if (guide.profile === "coc6") {
        const type = /^(SAN|理智值?)$/i.test(key) ? "san" :
          /^(力量|体质|体型|敏捷|外貌|智力|意志|教育|STR|CON|SIZ|DEX|APP|INT|POW|EDU)$/i.test(key) ? "stat" : "skill";
        if (checks.some(c => c.id === type)) next = type;
      }
      if (!next) return toast("本桌没有可带入卡面数值的检定，请与主持确认。", "info");
      picker.value = next;
      label.value = "";
      inputs.render();
      picker.focus();
    },
  };
}
