import { requestJson } from "./api.js";
import { el } from "./dom.js";
import { RULESETS } from "./contract.js";

const defaults = { coc: "coc7", dnd: "dnd5e", custom: "custom" };
const methods = {
  high: "总值 ≥ 目标", low: "总值 ≤ 目标", pool: "骰池计成功数",
  bands: "按总值分档", manual: "只报总值，主持裁决",
};
const modes = { none: "不带属性", add: "加上属性值", target: "属性值作目标", pool: "属性值作骰子数" };
const modesFor = method => method === "pool" ? ["none", "add", "pool"]
  : ["high", "low"].includes(method) ? ["none", "add", "target"] : ["none", "add"];

const field = (label, control) => el("label", { class: "rp-field" }, el("span", null, label), control);
const row = (...children) => el("div", { class: "rp-row" }, ...children);
const button = (label, onClick) => el("button", { type: "button", class: "btn-xs", onClick }, label);
const input = (value, maxlength, placeholder) => el("input", { type: "text", value, maxlength, placeholder });
const number = value => input(value ?? "", 16, "整数");
const showNumber = value => Number.isSafeInteger(value) ? value : "…";
const options = (keys, names, selected) =>
  keys.map(key => el("option", { value: key, selected: selected === key }, names[key]));

function requireFields(obj, allowed, where) {
  if (!obj || typeof obj !== "object" || Array.isArray(obj)) throw Error(where + "应为对象");
  const extra = Object.keys(obj).find(key => !allowed.includes(key));
  if (extra !== undefined) throw Error(where + "存在不适用的字段「" + extra + "」");
}

function validate(data) {
  requireFields(data, ["notes", "checks"], "桌规");
  if ("notes" in data && (typeof data.notes !== "string" || [...data.notes].length > 2400))
    throw Error("桌规说明应为 2400 字以内的文字");
  if ("checks" in data && (!Array.isArray(data.checks) || data.checks.length > 12))
    throw Error("checks 应为数组，最多 12 项");
  const ids = new Set();
  for (const [i, c] of (data.checks || []).entries()) {
    const where = "第 " + (i + 1) + " 项检定";
    const fail = message => { throw Error(where + " · " + message); };
    const text = v => typeof v === "string" && !!v.trim() && !/[\r\n]/.test(v) && [...v].length <= 40;
    const allowed = ["id", "name", "expression", "method", "attributeMode"];
    if (["high", "low", "pool"].includes(c?.method)) allowed.push("defaultTarget");
    if (c?.method === "pool") allowed.push("hitAt");
    if (c?.method === "bands") allowed.push("bands", "fallback");
    requireFields(c, allowed, where);
    if (typeof c.id !== "string" || !/^[a-z][a-z0-9_-]{0,31}$/.test(c.id))
      fail("标识须以小写字母开头，只可含小写字母、数字、_ 和 -，最多 32 位");
    if (ids.has(c.id)) fail("标识重复");
    ids.add(c.id);
    if (!text(c.name)) fail("请填写 1 至 40 字的名称");
    if (typeof c.method !== "string" || !Object.hasOwn(methods, c.method)) fail("请选择判定方式");
    if (!modesFor(c.method).includes(c.attributeMode === undefined ? "none" : c.attributeMode)) fail("属性用法不适用于当前判定");
    const expr = typeof c.expression === "string" && c.expression.replace(/\s/g, "");
    if (!expr || c.expression.length > 120 || !/d/i.test(expr) || /[\r\n]/.test(c.expression) || !/^[+-]?(?:\d*d\d+|\d+)(?:[+-](?:\d*d\d+|\d+))*$/i.test(expr))
      fail("请填写骰式，如 2d6+1");
    if ("defaultTarget" in c && !Number.isSafeInteger(c.defaultTarget)) fail("默认目标应为整数");
    if (c.method === "pool") {
      if (!/^\+?\d*d\d+$/i.test(expr)) fail("骰池请使用单组骰子，如 5d6");
      if (!Number.isSafeInteger(c.hitAt) || c.hitAt < 1 || c.hitAt > Number(expr.split(/d/i)[1]))
        fail("单骰成功线应在 1 和骰子面数之间");
    }
    if (c.method === "bands") {
      if (!text(c.fallback)) fail("请填写低于最低档时的结果，最多 40 字");
      if (!Array.isArray(c.bands) || !c.bands.length || c.bands.length > 8) fail("请设置 1 至 8 档");
      c.bands.forEach((b, j) => {
        requireFields(b, ["min", "label"], where + "分档");
        if (!Number.isSafeInteger(b.min) || !text(b.label)) fail("每档需填写整数下限和 1 至 40 字的结果");
        if (j && b.min >= c.bands[j - 1].min) fail("请按下限从高到低排列，不可重复");
      });
    }
  }
  return data;
}

function integer(control) {
  return /^-?\d+$/.test(control.value.trim()) ? Number(control.value) : NaN;
}

function checkEditor(check, remove, changed) {
  const name = input(check.name, 40, "如 潜行");
  const id = input(check.id, 32);
  const expression = input(check.expression, 120, "如 2d6+1");
  const method = el("select", null, options(Object.keys(methods), methods, check.method));
  const mode = el("select");
  const target = number(check.defaultTarget);
  target.placeholder = "掷骰时指定";
  const hit = number(check.hitAt ?? 5);
  const fallback = input(check.fallback ?? "失败", 40);
  const bands = [];
  const list = el("div", { class: "rp-stack" });
  const addBand = button("添加分档", () => {
    add({ min: "", label: "" });
    bands.at(-1).min.focus();
    changed();
  });
  function add(b) {
    const item = { min: number(b.min), label: input(b.label, 40) };
    const line = row(field("下限（含）", item.min), field("结果", item.label), button("移除", () => {
      bands.splice(bands.indexOf(item), 1);
      line.remove();
      addBand.disabled = false;
      changed();
    }));
    line.classList.add("rp-band");
    list.append(line);
    bands.push(item);
    addBand.disabled = bands.length >= 8;
  }
  (check.bands ?? [{ min: 10, label: "成功" }, { min: 7, label: "付出代价" }]).forEach(add);
  const extra = el("div", { class: "rp-stack" });
  function switchMethod(selected) {
    mode.replaceChildren(...options(modesFor(method.value), modes, selected));
    extra.replaceChildren();
    if (method.value === "bands") {
      extra.append(el("small", null, "下限从高到低排列，取满足的第一档。"), list, addBand, field("低于最低档", fallback));
    } else if (method.value !== "manual") {
      const goal = field(method.value === "pool" ? "所需成功数（选填）" : "默认目标（选填）", target);
      extra.append(method.value === "pool" ? row(field("单骰成功线 ≥", hit), goal) : goal);
    }
  }
  switchMethod(check.attributeMode);
  method.onchange = () => { switchMethod(mode.value); changed(); };
  const summary = el("summary");
  const node = el("details", { class: "rp-check" }, summary, el("div", { class: "rp-stack" },
    row(field("检定名称", name), field("骰式", expression)),
    field("判定方式", method), extra, field("角色卡属性", mode),
    field("标识（可沿用）", id), button("删除检定", remove)));
  function read() {
    const c = { id: id.value.trim(), name: name.value.trim(), expression: expression.value.trim(),
      method: method.value, attributeMode: mode.value };
    if (["pool", "high", "low"].includes(c.method) && target.value.trim()) c.defaultTarget = integer(target);
    if (c.method === "pool") c.hitAt = integer(hit);
    if (c.method === "bands") {
      c.bands = bands.map(b => ({ min: integer(b.min), label: b.label.value.trim() }));
      c.fallback = fallback.value.trim();
    }
    summary.textContent = (c.name || "未命名检定") + " · " + c.expression + " · " + methods[c.method];
    return c;
  }
  return { node, read, name };
}

function customEditor(initial, example, dirty) {
  const notes = el("textarea", { rows: 3, maxlength: 2400, placeholder: "如何判定、何时请主持裁决、AI 可以做什么…" });
  const checks = el("div", { class: "rp-stack" });
  const preview = el("small", { class: "rp-preview" });
  const error = el("small", { class: "rp-error", role: "alert" });
  const source = el("textarea", { rows: 7, spellcheck: "false", placeholder: "粘贴桌规 JSON 后点击导入，或导出当前表单并复制。" });
  let pending = false;
  const entries = [];
  function read() {
    const data = { notes: notes.value.trim(), checks: entries.map(e => e.read()) };
    preview.textContent = data.checks.length ? "预览 · " + data.checks.map(c => {
      let how = methods[c.method];
      if (c.method === "bands") how = c.bands.map(b => "≥" + showNumber(b.min) + " " + b.label).join("，") + "，其余 " + c.fallback;
      if (c.method === "pool") how = "单骰 ≥ " + showNumber(c.hitAt) + " 计成功";
      return c.name + "（" + c.expression + "）" + how + (c.defaultTarget != null ? " · 目标 " + showNumber(c.defaultTarget) : "");
    }).join("\n") : "没有自动检定时，由主持说明如何掷骰和裁决。";
    if (pending) throw Error("JSON 尚未导入，请导入或放弃文本修改");
    return validate(data);
  }
  function refresh() {
    addButton.disabled = entries.length >= 12;
    try {
      read();
      error.textContent = "";
    } catch (err) {
      error.textContent = err.message;
    }
  }
  function changed() { dirty(); refresh(); }
  function add(check) {
    const entry = checkEditor(check, () => {
      entries.splice(entries.indexOf(entry), 1);
      entry.node.remove();
      changed();
    }, changed);
    checks.append(entry.node);
    entries.push(entry);
    return entry;
  }
  function load(data) {
    validate(data);
    notes.value = data.notes || "";
    checks.replaceChildren();
    entries.length = 0;
    (data.checks || []).forEach(add);
    pending = false;
    refresh();
  }
  const addButton = button("添加检定", () => {
    const ids = entries.map(e => e.read().id);
    let n = 1;
    while (ids.includes("check" + n)) n++;
    const entry = add({ id: "check" + n, name: "", expression: "1d20", method: "high", attributeMode: "none" });
    entry.node.open = true;
    entry.name.focus();
    changed();
  });
  const transferError = el("small", { role: "alert", class: "rp-error" });
  const transfer = el("details", { class: "rp-transfer" }, el("summary", null, "导入 / 导出 JSON"),
    field("桌规 JSON", source), transferError,
    el("div", { class: "rp-tools" },
      button("导入并替换表单", () => {
        try {
          load(JSON.parse(source.value));
          dirty();
          transferError.textContent = "";
          transfer.open = false;
        } catch (err) {
          transferError.textContent = err instanceof SyntaxError ? "JSON 格式有误，请检查括号、引号和逗号。" : err.message;
        }
      }),
      button("导出到文本框", () => {
        try {
          source.value = JSON.stringify(read(), null, 2);
          transferError.textContent = "";
          source.focus();
          source.select();
        } catch (err) { transferError.textContent = err.message; }
      }),
      button("放弃文本修改", () => {
        source.value = "";
        pending = false;
        transferError.textContent = "";
        refresh();
      })));
  source.oninput = () => { pending = true; transferError.textContent = ""; };
  const node = el("div", { class: "rp-stack rp-custom", onInput: changed },
    field("桌规说明（全桌可见）", notes), checks,
    el("div", { class: "rp-tools" }, addButton,
      example ? button("填入示例", () => {
        if ((entries.length || notes.value || pending) && !confirm("用示例替换当前桌规和检定？")) return;
        try {
          load(example);
          source.value = "";
          transferError.textContent = "";
          dirty();
        } catch (err) { error.textContent = err.message; }
      }) : null),
    preview, error, transfer);
  load(initial ?? {});
  return { node, read };
}

let catalog;
function getCatalog() {
  catalog ??= requestJson("/api/rules", { signal: AbortSignal.timeout(8000) }).catch(err => {
    catalog = null;
    throw err;
  });
  return catalog;
}

// Both the create dialog and the live settings panel keep their own draft.
export function ruleProfileEditor({ family, settings, label, dirty = () => {}, onProfile }) {
  const original = settings?.ruleProfile || defaults[family];
  const picks = { ...defaults, [family]: original };
  const node = el("div", { class: "rp-stack rule-profile" }, el("small", null, "正在读取规则版本…"));
  const select = el("select", { "data-testid": "rule-profile-select" });
  const description = el("small");
  const hint = el("small");
  const details = el("details", { class: "rp-supported" });
  const body = el("div", { class: "rp-stack" });
  let profiles, example, custom;
  let customDirty = false;
  let autoLabel = false;
  label.addEventListener("input", () => { autoLabel = false; });
  const current = () => profiles?.find(p => p.id === picks[family] && p.family === family);
  const defaultLabel = p => p.id === defaults[p.family] ? RULESETS[p.family].defaultRuleName : p.name;
  function show() {
    const p = current();
    body.replaceChildren();
    hint.hidden = family === "custom" || !hint.textContent;
    details.hidden = !p?.checks.length;
    description.textContent = p?.description || "此版本不在服务器目录中，保存其他设置时将保留原版本。";
    if (!p) return;
    onProfile?.(p);
    label.placeholder = "选填，如 " + defaultLabel(p);
    if (autoLabel) label.value = p.id === original ? settings.rule : defaultLabel(p);
    if (p.checks.length) {
      details.replaceChildren(el("summary", null, "支持的检定 · " + p.checks.length),
        ...p.checks.map(c => el("p", null, el("strong", null, c.name + " · " + c.expression + " "), c.description)));
    }
    if (p.id === "custom") {
      custom ??= customEditor(settings?.customRules, example, () => { customDirty = true; dirty(); });
      body.append(custom.node);
    } else if (settings?.customRules && original === "custom") {
      body.append(el("small", null, "保存新版本会移除原桌规。如需保留，请先回到自定义导出。"));
    }
  }
  function setFamily(next) {
    family = next;
    if (!profiles) return;
    const group = profiles.filter(p => p.family === family);
    select.replaceChildren(...group.map(p => el("option", { value: p.id, selected: p.id === picks[family] }, p.name)));
    if (!current()) select.prepend(el("option", { value: picks[family], selected: true }, picks[family] + "（原版本）"));
    show();
  }
  select.onchange = () => {
    picks[family] = select.value;
    dirty();
    show();
  };
  const ready = getCatalog().then(data => {
    profiles = data.profiles;
    example = data.customExample;
    if (!Array.isArray(profiles) || !profiles.length) throw Error("规则目录为空");
    autoLabel = !!settings && (label.value === settings.rule) &&
      (profiles.some(p => p.id === original && p.name === settings.rule) ||
        [RULESETS[settings.ruleset]?.defaultRuleName, RULESETS[settings.ruleset]?.shortLabel].includes(settings.rule));
    const other = profiles.filter(p => p.family === "custom" && p.id !== "custom").map(p => p.name);
    if (other.length) hint.textContent = "选「自定义」还可使用 " + other.join("、") + "。";
    node.replaceChildren(field("规则版本", select), description, details, hint, body);
    setFamily(family);
  }).catch(() => {
    profiles = null;
    node.replaceChildren(el("small", null, "规则目录暂不可用，沿用原有规则体系。"));
  });
  function payload() {
    const p = current();
    if (!p) return {};
    const result = {};
    if (!settings || p.id !== original) result.ruleProfile = p.id;
    if (!label.value.trim()) result.rule = defaultLabel(p);
    if (p.id === "custom" && customDirty) {
      const data = custom.read();
      result.customRules = data.notes || data.checks.length ? data : null;
    }
    return result;
  }
  return { node, setFamily, ready, payload };
}
