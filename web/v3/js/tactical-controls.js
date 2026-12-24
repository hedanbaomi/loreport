import { appendChildren, el, openModal, toast } from "./dom.js";
import { cellName, coords, choices, draftScene, mapExamples } from "./tactical-grid.js";
import { workshop } from "./tactical-editor.js";
import { mountBoard } from "./tactical-board.js";
import { ruleInputs } from "./rule-dice.js";

export const button = (label, action, props = {}) => el("button", { type: "button", onClick: action, ...props }, label);
function field(title, control) {
  control.setAttribute("aria-label", title);
  return el("label", null, el("span", null, title), control);
}
const number = (value, placeholder, props = {}) => el("input", { type: "number", value, placeholder, ...props });
const select = items => el("select", null,
  items.map(([value, label]) => el("option", { value }, label)));

function bindRoster(layout, units) {
  const blocked = new Set([...(layout.environment?.windows || []),
    ...(layout.environment?.doors || []).filter(d => !d.open).map(d => d.at)]);
  const spots = layout.tokens.map(t => t.at);
  layout.rows.forEach((row, y) => [...row].forEach((symbol, x) => {
    const cell = cellName(x, y);
    if (symbol === "." && !blocked.has(cell) && !spots.includes(cell)) spots.push(cell);
  }));
  if (units.length > spots.length) throw new Error("可用空格不足，请先扩大地图。");
  layout.tokens = units.map((u, index) => ({
    at: spots[index], initiative: u.id,
    side: u.seat ? "party" : "neutral",
  }));
}

export function designMap(view, act, activate = false) {
  view = { ...view, tacticalAssets: [...(view.tacticalAssets || [])] };
  const controller = new AbortController();
  const units = (view.game?.initiative || []).filter(u => !u.hidden && u.active);
  const editor = el("textarea", {
    rows: "15", spellcheck: "false", "data-testid": "tactical-json", "aria-label": "战棋地图 JSON",
    style: { fontFamily: "monospace", fontSize: "13px", whiteSpace: "pre", minHeight: "150px" },
  });
  const available = (view.scenes?.items || []).filter(s => s.tactical);
  const template = select([...mapExamples, ...available.map(s => ["room/" + s.id, "本团地形 · " + s.name])]);
  template.setAttribute("aria-label", "地图示例");
  const theme = select([["", "按地图设定"], ...Object.entries(choices(view, "background"))]);
  const bind = el("input", { type: "checkbox", checked: units.length > 0, disabled: !units.length });
  const form = el("div", { class: "tac-form" });
  const preview = el("div", { class: "tac-draft", hidden: true });
  const summary = el("span", { class: "field-hint" });
  const visual = workshop(view, editor, theme, controller.signal);
  let loading = 0, board;
  const read = () => {
    const json = JSON.parse(editor.value);
    const data = json?.op === "scene.tactical" ? json.data : json;
    if (!data || Array.isArray(data) || typeof data !== "object" || data.version !== 1) {
      throw new Error("请粘贴 version 为 1 的地图对象，或一条 scene.tactical 指令。");
    }
    return { ...data, ...(theme.value ? { theme: theme.value } : {}), ...(activate ? { activate: true } : {}) };
  };
  const toggle = button("预览地图", () => {
    try {
      if (preview.hidden) {
        const data = read();
        const draft = draftScene(data, view);
        const audience = data.visibility == null || data.visibility === "all" ? "全桌" :
          data.visibility.length ? "指定席位" : "仅主持";
        summary.textContent = ["主持预览 · 尚未发布", data.name, data.rows[0].length + "×" + data.rows.length,
          draft.tokens.length + " 枚棋子", audience, data.fog === false ? "无迷雾" : "有迷雾"].join(" · ");
        form.hidden = true;
        preview.hidden = false;
        board = mountBoard(preview, cell => board.preview(cell.token, cell));
        board.update(draft, view);
        board.preview();
        toggle.textContent = "返回编辑";
      } else {
        board.destroy();
        board = null;
        preview.replaceChildren(summary);
        preview.hidden = true;
        form.hidden = false;
        toggle.textContent = "预览地图";
      }
    } catch (err) {
      toast(err.message, "error");
    }
  }, { "data-testid": "tactical-preview" });
  preview.append(summary);
  async function fill() {
    const key = ++loading;
    const original = editor.value;
    try {
      const existing = available.find(s => template.value === "room/" + s.id);
      if (existing) {
        // Copy only the projected layout. Never copy a private roster, proposals or turn state.
        const { version, theme, aligned, diagonal, legend, environment } = existing.tactical;
        const { name, visibility, scale, unit, fog } = existing;
        const rows = [...existing.tactical.rows];
        for (const at of [...(environment?.windows || []), ...(environment?.doors || []).filter(d => !d.open).map(d => d.at)]) {
          const [x, y] = coords(at);
          rows[y] = rows[y].slice(0, x) + (existing.editTiles?.[at] ?? ".") + rows[y].slice(x + 1);
        }
        const layout = { version, name: (name + " · 副本").slice(0, 100), visibility, scale, unit, fog,
          theme, aligned, diagonal, rows, legend, environment, tokens: [] };
        if (bind.checked) bindRoster(layout, units);
        visual.write(layout);
        return;
      }
      const res = await fetch("/v3/media/tactical/" + template.value + ".json");
      if (!res.ok) throw new Error("读取示例地图失败");
      const layout = await res.json();
      if (key !== loading || original !== editor.value) return;
      if (bind.checked) bindRoster(layout, units);
      visual.write(layout);
    } catch (err) {
      toast(err.message, "error");
    }
  }
  const modal = openModal({
    title: activate ? "新建并启用战棋地图" : "新建战棋地图", wide: true,
    onClose: () => { controller.abort(); board?.destroy(); },
    buildBody(body) {
      body.append(form, preview);
      appendChildren(form, [
        el("div", { class: "form-row" }, template, button("载入示例", fill)),
        visual.importer, visual.root,
        available.length ? el("small", { class: "field-hint" },
          "可从上方列表复用本团地图的地形与设施。新图保留原图可见范围，不复制棋子、迷雾记录或回合。") : null,
        el("label", { class: "checkbox-row" }, bind, "载入时套用当前在场的公开先攻单位（" + units.length + "）"),
        el("span", { class: "field-hint" }, "可粘贴地图 JSON 或整条 scene.tactical 指令。A1 在左上角，. 平地，# 墙，+ 掩体，~ 浅水，! 危险，- 界外。"),
        editor,
        el("span", { class: "field-hint" }, "示例默认向全桌公开并切换地图。建图会保留旧场景和当前回合。"),
      ]);
      fill();
    },
    buildFooter(footer, close) {
      const save = button(activate ? "创建并启用" : "创建地图", async () => {
        save.disabled = true;
        try {
          await act("scene.tactical", read());
          if (save.isConnected) close();
          toast("已创建战棋地图", "ok");
        } catch (err) {
          toast(err.message, "error");
        } finally {
          save.disabled = false;
        }
      }, { class: "btn-primary", "data-testid": "tactical-create" });
      footer.append(button("取消", close, { class: "btn-ghost" }), toggle, save);
    },
  });
  modal.card.classList.add("te-modal");
}

/** Native checks and free dice share game.roll with the dice panel. */
export function diceControls(ruleset, mode, refresh, guide) {
  const dnd = ruleset === "dnd", coc = ruleset === "coc";
  const formula = el("input", { value: mode === "heal" ? "1d8" : mode === "buff" ? "1d4" : "1d6", maxlength: 120 });
  const type = select(dnd || coc ? [["check", coc ? "百分骰检定" : "d20 检定"], ["effect", "效果骰"]] : [["effect", "自定骰式"]]);
  if (dnd && ["heal", "buff"].includes(mode)) type.value = "effect";
  const target = number("", coc ? "技能值" : "可选");
  const modifier = el("input", { type: "text", maxlength: 120, placeholder: "如 1d8+12",
    autocomplete: "off", spellcheck: "false", title: "可写加值、附加骰或完整的 d20 骰式" });
  const diceHint = dnd ? el("small", { class: "field-hint" }, "加值可填 1d8+12，或直接填 1d20优势+1d8+12。") : null;
  const bonus = select(coc ?
    [["0", "普通"], ["1", "奖励 1"], ["2", "奖励 2"], ["-1", "惩罚 1"], ["-2", "惩罚 2"]] :
    [["normal", "普通"], ["advantage", "优势"], ["disadvantage", "劣势"]]);
  const radius = number(1, "1", { min: 1, max: 4 });
  const range = number(mode === "melee" ? 1 : "", "自定", { min: 0, max: 99 });
  const visibility = select([["public", "公开掷骰"], ["self_gm", "仅自己与主持"]]);
  visibility.setAttribute("aria-label", "骰点可见范围");
  const check = el("div", { class: "tac-inputs" },
    field(coc ? "技能值" : "AC / DC", target), dnd ? field("加值", modifier) : null, field("方式", bonus));
  const effect = field("骰式", formula);
  function sync() {
    check.hidden = type.value !== "check";
    effect.hidden = !check.hidden;
    if (diceHint) diceHint.hidden = check.hidden;
  }
  type.onchange = sync;
  range.oninput = radius.oninput = refresh;
  sync();
  // Use the live edition for configured tables. Ordinary damage/healing dice
  // remain separate from a check and never imply an automatic settlement.
  const inputs = guide?.configured && ruleInputs({
    guide, tactical: true, defaultExpression: guide.profile === "custom" ? "" : formula.value,
  });
  if (inputs) {
    if (["heal", "buff"].includes(mode) || guide.profile === "custom") inputs.picker.value = "";
    else if (dnd) inputs.picker.value = "attack";
    inputs.render();
  }
  const controls = el("div", { class: inputs ? "tac-dice tac-versioned" : "tac-dice" },
      el("div", { class: "tac-inputs" }, field("距离上限", range),
        mode === "area" ? field("半径", radius) : null,
        inputs ? field("检定方式", inputs.picker) : field("骰种", type)),
      ...(inputs ? inputs.details : [check, diceHint, effect]), visibility);
  const compact = el("details", { class: "tac-compact", open: !matchMedia("(max-height: 690px)").matches },
    el("summary", null, "射程与检定设置"), controls);
  return {
    el: compact,
    radius: () => mode === "area" ? Math.max(1, Math.min(4, Math.round(Number(radius.value)))) : 0,
    range: () => range.value === "" ? Infinity : Number(range.value),
    data(label) {
      const data = { label, system: ruleset === "custom" ? "generic" : ruleset,
        visibility: visibility.disabled ? "self_gm" : visibility.value };
      if (inputs) return { ...data, ...inputs.read() };
      if (type.value === "effect") {
        data.expression = formula.value.trim();
        if (!data.expression) throw new Error("请填写骰式");
        data.system = "generic";
        if (dnd && /优势|劣势/.test(data.expression)) {
          data.system = "dnd";
          data.modifier = 0;
        }
      } else {
        if (target.value) data.target = Number(target.value);
        if (coc) Object.assign(data, { expression: "1d100", bonus: Number(bonus.value) });
        else {
          const extra = modifier.value.replace(/\s+/g, "").replaceAll("＋", "+").replaceAll("－", "-");
          const whole = /^(优势|劣势)?1?d20(?=优势|劣势|[+-]|$)/i.test(extra);
          const value = !extra || whole ? 0 : /^[+-]?\d{1,7}$/.test(extra) ? Number(extra) : extra;
          Object.assign(data, { expression: whole ? extra : "1d20", modifier: value, advantage: bonus.value });
        }
      }
      return data;
    },
    privacy(privateOnly) {
      visibility.disabled = privateOnly;
      if (privateOnly) visibility.value = "self_gm";
    },
  };
}

/** Let the table confirm the actual ruling. No automatic HP writes on a dice result. */
export function cardControls(card, submit) {
  if (!card?.core) return null;
  const hp = card.resources?.hp;
  const delta = number("", "如 -3 或 5");
  const status = el("input", { placeholder: "如 祝福", maxlength: "80" });
  const rounds = number(1, "0 持续", { min: 0, max: 10000 });
  const visible = el("input", { type: "checkbox" });
  const send = async change => {
    const result = await submit("game.change", { card: card.id, change });
    if (result) toast(result.pending ? "已送交审核" : "角色卡已更新", "ok");
  };
  return el("details", { class: "tac-settle" },
    el("summary", null, "结算到角色卡 · " + card.name),
    hp ? el("div", { class: "tac-inputs" }, field(hp + " 变化", delta),
      button("提交增减", () => {
        if (Number(delta.value)) send({ kind: "core", action: "delta", key: hp, value: Number(delta.value) });
      })) : null,
    el("div", { class: "tac-inputs" }, field("状态", status), field("轮数", rounds)),
    el("div", { class: "tac-inputs" }, el("label", null, visible, " 公开"),
      button("提交状态", () => {
        if (status.value.trim()) send({ kind: "status", name: status.value.trim(),
          rounds: Number(rounds.value), public: visible.checked });
      })));
}
