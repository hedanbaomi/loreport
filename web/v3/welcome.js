import { el, glyph, action, model } from "./ui.js";

export const options = [
  { code: "coc", short: "CoC", name: "克苏鲁的呼唤", dice: "D100", summary: "百分骰、奖惩骰、理智与幸运检定" },
  { code: "dnd", short: "D&D", name: "龙与地下城", dice: "D20", summary: "优势与劣势、先攻顺序、战斗轮" },
  {
    code: "custom",
    short: "自定义",
    name: "自定规则",
    dice: "自由骰",
    summary: "自选骰式与属性，按你们的约定开团",
  },
];

export function rulePicker(onPick, current = "coc") {
  const rail = el("div", { class: "rule-picker", role: "group", "aria-label": "规则系统" });
  for (const [i, rule] of options.entries()) {
    const choice = action(
      rule.short,
      () => {
        for (const btn of rail.children) btn.setAttribute("aria-pressed", String(btn === choice));
        onPick(rule);
      },
      "rule-option",
    );
    choice.dataset.rule = rule.code;
    choice.setAttribute("aria-pressed", String(current === rule.code));
    choice.title = rule.name;
    choice.prepend(el("i", { "aria-hidden": "true", class: "face face-" + i }));
    rail.append(choice);
  }
  return rail;
}

export function welcome(root, login) {
  let active = options[0];
  const chosen = el("p", { class: "rule-summary", "aria-live": "polite" });
  const miniature = el("div", { class: "piece" });
  const dieTag = el("strong", { class: "case-code" });
  const plaque = el("span", { class: "case-name" });
  const floor = el(
    "div",
    { class: "miniature" },
    el("div", { class: "cutting-mat", "aria-hidden": "true" }),
    el("div", { class: "rim", "aria-hidden": "true" }),
    miniature,
    el("div", { class: "object-tag" }, glyph("die", 28), el("div", null, dieTag, plaque)),
  );
  const stand = el("section", { class: "welcome", "aria-label": "开始跑团" });
  const art = new Map();
  let requested;
  async function pick(rule) {
    requested = active = rule;
    chosen.textContent = rule.summary;
    stand.dataset.rule = rule.code;
    dieTag.textContent = rule.short + " · " + rule.dice;
    plaque.textContent = rule.name;
    if (!art.has(rule.code)) art.set(rule.code, model(rule.code, { featured: true }));
    const next = art.get(rule.code);
    if (miniature.firstChild === next) return;
    try {
      if (miniature.firstChild) await next.decode();
      if (requested !== rule) return;
      miniature.replaceChildren(next);
    } catch {
      art.delete(rule.code);
      if (requested === rule) miniature.replaceChildren();
    }
  }
  const intro = el(
    "div",
    { class: "welcoming" },
    el("div", { class: "overline" }, el("i", { class: "pilot" }), "自己开团，自己写故事"),
    el("h1", null, el("span", null, "叫上朋友，"), el("span", null, "带上你的 ", el("em", { lang: "en" }, "AI"))),
    el(
      "p",
      { class: "pitch" },
      "用自己的剧本，和团友一起跑团。",
      el("br"),
      "真人和你的 AI 都能当主持，也能当玩家。",
    ),
  );
  const actions = el(
    "div",
    { class: "start-here" },
    rulePicker(pick),
    chosen,
    el(
      "div",
      { class: "main-actions" },
      action("创建战役", () => login({ create: active.code }), "receiver", "plus"),
      action("凭码加入", () => login("join"), "outline", "key"),
    ),
  );
  stand.append(intro, floor, actions);
  root.replaceChildren(
    el(
      "section",
      { class: "attract" },
      stand,
      el(
        "footer",
        { class: "welcome-foot" },
        el(
          "a",
          { class: "sample-link", href: "#try" },
          glyph("mask", 24),
          el("strong", null, "单人试玩"),
          el("span", null, "午夜来电"),
          glyph("arrow", 17),
        ),
        el(
          "a",
          { class: "bridge-link", href: "/agent/setup.md", target: "_blank", rel: "noopener" },
          "AI 接入指南",
          glyph("go", 16),
        ),
      ),
    ),
  );
  pick(active);
  return () => {
    requested = null;
  };
}
