/** Shared tactical view of the active native scene and the live initiative tracker. */
import { hasPerm, isRoomWritable, normalizeRuleset } from "./contract.js";
import { el, openModal, toast } from "./dom.js";
import { createReviewList } from "/card-review.js";
import { describeCardChange } from "./sheet-panel.js";
import { mountBoard, figure } from "./tactical-board.js";
import { canUploadArt, openArtLibrary } from "./tactical-assets.js";
import { personalTheme, proposalPath, sideNames, vitals, distance } from "./tactical-grid.js";
import { button, cardControls, designMap, diceControls } from "./tactical-controls.js";

import { presentations, rollWindow } from "./tactical-cues.js";
import { mountTacticalChat } from "./tactical-chat.js";
import { manageBattlefields } from "./battlefield-controls.js";
import { waitingControl } from "./encounter-rolls.js";
import { activeEffects, actionReceipt, actionText, manualOnly, rulings } from "./encounter-actions.js";

const systems = { dnd: "D&D", coc: "CoC", custom: "自定义" };
const actions = {
  inspect: ["查看", "查看"], move: ["移动", "移动"], melee: ["近战", "格斗"],
  ranged: ["远程", "射击"], area: ["范围", "范围"], heal: ["治疗", "急救"], buff: ["增益", "支援"],
};
const activeMap = view => view.scenes?.items?.find(s => s.id === view.scenes.active && s.tactical);
const box = (cls, ...children) => el("div", { class: "tac-" + cls }, children);
const chip = text => el("span", { class: "tac-tag" }, text);

// Keep an exact binding list for single-unit retirement, even if its map was shelved.
export function confirmUnitRemoval(view, unit, token = null) {
  const current = activeMap(view);
  const links = hasPerm(view, "map") ? view.scenes.items.filter(s => s.tactical)
    .flatMap(s => s.tokens.filter(t => t.initiative === unit.id).map(t => ({
      scene: s.id, token: t.id, name: s.name, piece: t.name,
    }))) : [];
  if (!links.length) {
    return window.confirm(`确定从先攻表移除「${unit.name}」吗？`) ? { id: unit.id } : null;
  }
  const first = links.find(l => l.scene === current?.id && (!token || token.id === l.token)) || links[0];
  const data = { id: unit.id, scene: first.scene, token: first.token };
  if (first.scene !== current?.id) {
    const revision = view.game.initiativeClear?.revision;
    if (!revision) {
      toast("请在绑定棋子所在的地图确认退场，或等战斗结束后清理", "error");
      return null;
    }
    data.cleanupRevision = revision;
  }
  if (links.length > 1) data.also = links.filter(l => l !== first).map(({ scene, token }) => ({ scene, token }));
  const names = links.map(l => `${l.name} · ${l.piece}`).join("、");
  return window.confirm(`确定移除先攻单位「${unit.name}」和以下棋子吗？角色卡会保留。\n${names}`) ? data : null;
}

export function createTacticalPanel({ act, stage, reloadMap }) {
  const chatPlacement = {}; // Shared by maps at this table only.
  const root = el("div", { class: "tool-card", hidden: true });
  let dialog, current, digest, library;
  let switchingFrom = null;

  async function editMap(op, data, id) {
    const previous = activeMap(current);
    const result = await act(op, data, id);
    // The action receipt and the snapshot showing the replacement can arrive in either order.
    const replacing = op === "scene.tactical" ? data.activate :
      op === "scene.activate" || (["scene.deactivate", "scene.delete"].includes(op) && data.scene === previous?.id);
    if (previous && replacing && activeMap(current)?.id === previous.id) {
      // A later switch may already have restored this map at the same revision.
      switchingFrom = reloadMap();
      if (switchingFrom) panel.update(switchingFrom);
    }
    return result;
  }

  function open() {
    const scene = activeMap(current);
    if (!scene || switchingFrom !== null) return;
    const modal = openModal({
      title: scene.name, wide: true, buildBody() {},
      onClose() {
        dialog?.destroy();
        dialog = null;
      },
    });
    modal.card.classList.add("tac-modal");
    dialog = mountBattle(modal, act, scene.id, stage, chatPlacement);
    dialog.update(current, scene);
  }
  const panel = {
    el: root,
    update(view) {
      current = view;
      if (switchingFrom !== view) switchingFrom = null;
      const syncing = switchingFrom !== null;
      const scene = activeMap(view);
      const create = hasPerm(view, "map") && isRoomWritable(view);
      const upload = canUploadArt(view);
      const boards = create && view.scenes?.items?.some(s => s.tactical);
      const key = JSON.stringify([scene?.id, scene?.name, scene?.tokens.length, create, upload, boards, syncing]);
      if (key !== digest) {
        digest = key;
        root.hidden = !scene && !create && !upload;
        if (root.hidden) root.replaceChildren();
        else {
          const heading = el("div", { class: "tool-card-head tac-heading" },
            el("h3", { class: "tool-card-title" }, "战棋地图"),
            upload ? button("战棋素材", () => { library = openArtLibrary(current, act); },
              { class: "btn-xs", "data-testid": "tactical-assets" }) : null,
            boards ? button("管理地图", () => manageBattlefields(() => current, editMap),
              { class: "btn-xs", "data-testid": "battlefield-manage" }) : null,
            create ? button("新建战棋", () => designMap(current, editMap),
              { class: "btn-xs", "data-testid": "tactical-design" }) : null);
          root.replaceChildren(heading, scene ?
            button(syncing ? "正在同步战棋地图…" : "展开战棋 · " + scene.name + "（" + scene.tokens.length + "）", open,
              { class: "btn-room-accent btn-sm", "data-testid": "tactical-open", disabled: syncing }) :
            el("span", { class: "field-hint" }, create ? "从先攻表布阵，或粘贴 AI 生成的战棋地图。" :
              "可先上传背景、棋子和地形图片，供本团主持布图。"));
        }
      }
      library?.(view);
      dialog?.update(view, scene);
    },
  };
  return panel;
}

function mountBattle(modal, act, id, stage, chatPlacement) {
  const { card, body, close } = modal;
  const title = card.querySelector(".modal-title");
  const round = box("round");
  const turns = box("turns");
  title.after(round, turns);
  const roster = box("roster");
  const main = box("main");
  const board = mountBoard(main, pick);
  const profile = box("profile");
  const modes = box("modes");
  const manualModes = box("manual-modes");
  const hint = box("hint");
  const environment = el("details", { class: "tac-environment" }, el("summary", null, "调整场景"));
  const tools = box("env-tools");
  environment.append(tools);
  const shape = el("select", { "aria-label": "范围形状", "data-testid": "tactical-shape", onChange: refresh },
    [["square", "方形"], ["circle", "圆形"], ["cone", "锥形"], ["line", "直线"]].map(
      ([value, text]) => el("option", { value }, text)));
  const visual = el("select", { "aria-label": "行动演出", "data-testid": "action-visual",
    onChange: () => {
      const template = { fire: "circle", breath: "cone", lightning: "line" }[visual.value];
      if (mode === "area" && template) shape.value = template;
      refresh();
    } });
  const areaShape = el("label", null, "范围形状 ", shape);
  const templates = box("templates", el("label", null, "行动演出 ", visual), areaShape);
  const options = box("options");
  const result = el("output", { class: "tac-result", "aria-live": "polite" });
  const confirm = button("", perform, { class: "tac-confirm", "data-testid": "tactical-confirm" });
  const record = box("record");
  const queue = box("queue");
  queue.setAttribute("aria-live", "polite");
  const reviews = createReviewList({ act, describe: describeCardChange, notify: toast });
  const caption = el("summary", { "aria-live": "polite" });
  const cardInbox = el("details", { class: "tac-inbox", hidden: true }, caption, reviews.root);
  const removal = box("removal");
  const skills = box("skills");
  const rulingsBox = box("rulings");
  const panel = box("panel", profile, queue, cardInbox, skills, modes, manualModes, hint, environment, templates, options, confirm, result, rulingsBox, record, removal);
  main.append(panel);
  body.append(roster, main);
  const chat = stage && mountTacticalChat(body, panel, stage, act, chatPlacement);
  let view, scene, game, system, grid, actor, target, routes, aim, dice;
  let mode = "inspect", digest, turnKey, settleKey, pending = false;
  const newRolls = rollWindow();
  let choice = "", drawing = false, stroke = [], compactSkills;
  const encounter = () => game.encounters?.active;
  function repertoire() {
    const active = encounter();
    if (!actor || active?.scene !== id) return null;
    return active.actors.find(t => t.token === actor.id);
  }
  function acting() {
    const active = encounter();
    if (!writable() || !actor || active?.waiting || active?.scene !== id || active.current !== actor.id ||
        game.mode !== "combat" || game.ended) return null;
    const row = repertoire();
    return row?.canAct ? row : null;
  }
  function selectedAction(row = repertoire()) {
    if (!choice || !row) return null;
    if (choice.startsWith("card:")) return row.cardActions?.find(a => a.name === choice.slice(5));
    return row.actions[Number(choice)];
  }
  function reasonFor(row, a) {
    if (a.slot === "reaction" && !game.reaction) return "等待响应";
    const slot = game.reaction ? "reaction" : (a.slot || "action");
    if (row.used?.includes(slot)) return "已用";
    if (!acting()) return "仅查看";
    return "";
  }
  function chooseAction(key) {
    if (pending) return;
    choice = key;
    setMode(key ? "skill" : "inspect");
  }
  function renderSkills() {
    const row = repertoire();
    const approved = row?.actions || [], extra = row?.cardActions || [];
    compactSkills = Boolean(approved.length || extra.length);
    panel.classList.toggle("has-actions", compactSkills);
    const showSource = skills.querySelector("details")?.open && skills.dataset.actor === actor?.id;
    skills.replaceChildren();
    skills.dataset.actor = actor?.id || "";
    if (!compactSkills) return;
    const picker = el("select", { "aria-label": "角色动作", "data-testid": "encounter-action" },
      el("option", { value: "" }, "全部 " + (approved.length + extra.length) + " 项 · 选择法术、攻击或特性"));
    const groups = new Map();
    const quick = box("quick-actions");
    const append = (a, key, group, shortcut) => {
      const unavailable = reasonFor(row, a);
      const manual = game.reaction || manualOnly(a);
      const suffix = unavailable || (manual ? "交主持" : "");
      if (!groups.has(group)) groups.set(group, el("optgroup", { label: group }));
      groups.get(group).append(el("option", { value: key, disabled: unavailable === "已用" },
        a.name + (suffix ? " · " + suffix : "")));
      if (shortcut && quick.childElementCount < 4) {
        const btn = button(a.name, () => chooseAction(key), {
          disabled: unavailable === "已用", title: a.name + (suffix ? " · " + suffix : " · 按模板结算"),
          "data-skill": key,
        });
        quick.append(btn);
      }
    };
    approved.forEach((a, i) => append(a, String(i), "已确认的模板动作", true));
    const labels = { bonus: "附赠动作", reaction: "反应" };
    extra.forEach(a => append(a, "card:" + a.name,
      labels[a.slot] || (a.origin === "spell" ? "卡面法术" : a.origin === "weapon" ? "武器" : "职业与种族特性"),
      approved.length === 0 && a.slot !== "reaction"));
    for (const g of groups.values()) picker.append(g);
    picker.value = mode === "skill" ? choice : "";
    picker.addEventListener("change", () => chooseAction(picker.value));
    skills.append(el("div", { class: "tac-action-title" },
      el("strong", null, "法术与能力"), el("span", null,
        [approved.length && "模板 " + approved.length, extra.length && "卡面补充 " + extra.length].filter(Boolean).join(" · "))),
      picker, quick);
    if (extra.length) skills.append(el("small", null, "卡面补充交主持裁定，反应需等待响应窗口。"));
    const source = vitals(game, actor).card;
    if (source?.seat === view.me.id && !source.npc) {
      const fields = Object.entries(source.archive || {}).filter(([key]) =>
        /法术|咒语|戏法|能力|特性|专长|动作|反应|技能|武器|攻击|战技|spell|cantrip|feature|abilit|action|weapon|skill/i.test(key) && key !== "战棋动作");
      if (fields.length) skills.append(el("details", { class: "tac-source", open: showSource },
        el("summary", null, "查阅原卡法术与能力"),
        fields.map(([key, text]) => el("div", null, el("b", null, key), el("p", null, text)))));
    }
  }

  const autoPath = button("自动寻路", () => startPath(false), { "data-testid": "route-auto" });
  const drawPath = button("手画路线", () => startPath(true), { "data-testid": "route-draw" });
  const undoStep = button("撤一步", () => updateStroke(stroke.slice(0, -1)), { "data-testid": "route-undo" });
  const clearPath = button("清空", () => updateStroke([]), { "data-testid": "route-clear" });
  let teleport = false;
  const blink = button("传送", () => startPath(false, true), { "data-testid": "route-teleport" });
  const source = el("input", { type: "text", maxlength: 80, placeholder: "特性、法术、道具等", "aria-label": "传送来源" });
  const appearance = el("select", { "aria-label": "传送外观" },
    [["blink", "瞬移"], ["mist", "银雾"], ["shadow", "鸦影"], ["star", "星光"]].map(
      ([value, text]) => el("option", { value }, text)));
  const travelOptions = box("inputs", el("label", null, "来源（可选）", source), el("label", null, "外观", appearance));
  const movement = box("route-controls", autoPath, drawPath, blink, undoStep, clearPath);
  const pathReadout = el("div", { class: "tac-route-readout", "data-testid": "route-readout" });
  function startPath(hand, jump = false) {
    if (pending || mode !== "move" || !actor) return;
    drawing = hand;
    teleport = jump;
    travelOptions.hidden = !teleport;
    board.setDrawing(hand);
    stroke = [];
    result.textContent = "";
    target = null;
    if (hand) updateStroke([]);
    else { routes = teleport ? null : grid.routes(actor); refresh(); }
  }
  function updateStroke(steps) {
    if (!drawing || !actor) return;
    const route = grid.trace(actor, steps);
    if (!route) {
      result.textContent = steps.length > 100 ? "一次最多走 100 步。" : "请点相邻的可通行格，不能穿过墙角或其他棋子。";
      return;
    }
    result.textContent = "";
    stroke = steps;
    target = route.path.at(-1) || null;
    const end = target || grid.cells.get(actor.at);
    routes = new Map();
    if (steps.length < 100) {
      for (let i = -1; i <= 1; i++) for (let j = -1; j <= 1; j++) {
        const step = grid.at(end.x + i, end.y + j);
        if (!step || step === end) continue;
        const next = grid.trace(actor, [...steps, step.id]);
        if (next) routes.set(step, next);
      }
    }
    if (target) routes.set(target, route);
    refresh();
  }
  function extendStroke(cell) {
    if (cell.id === (stroke.at(-1) || actor.at)) return;
    const previous = stroke.at(-2) || actor.at;
    updateStroke(stroke.length && previous === cell.id ? stroke.slice(0, -1) : [...stroke, cell.id]);
  }


  const writable = () => isRoomWritable(view) && view.me.role !== "observer";
  const manager = () => writable() && hasPerm(view, "map");
  const label = key => actions[key][system === "coc" ? 1 : 0];
  const unit = t => game.initiative.find(u => u.id === t?.initiative);
  const controlled = (t, types) => encounter()?.effects?.some(e => e.target === t?.id && types.includes(e.type));
  const canMove = () => !encounter()?.waiting && !!actor && !controlled(actor, ["stasis", "immobile", "restrained"]) &&
    writable() && (manager() || actor.canAct);
  const canRoll = () => !encounter()?.waiting && !!actor && writable() && (hasPerm(view, "combat") || actor.canAct);

  async function submit(op, data) {
    if (pending || !card.isConnected) return;
    pending = true;
    card.setAttribute("aria-busy", "true");
    confirm.disabled = true;
    try {
      return await act(op, data);
    } catch (err) {
      toast(err.message, "error");
      return null;
    } finally {
      pending = false;
      card.removeAttribute("aria-busy");
      if (card.isConnected) refresh();
    }
  }

  function pick(cell) {
    if (!cell || pending) return;
    if (mode === "move" && drawing) {
      extendStroke(cell);
      return;
    }
    if (mode === "inspect" && cell.token && !(environment.open && manager() && (cell.door || cell.lamp))) {
      select(cell.token);
      return;
    }
    target = cell;
    result.textContent = "";
    refresh();
  }

  function select(t) {
    actor = t;
    setMode("inspect");
    renderActor();
  }

  function setMode(next) {
    mode = next;
    panel.dataset.actionMode = next;
    chat?.setMode(mode);
    board.setDrawing(false);
    drawing = teleport = false;
    travelOptions.hidden = true;
    source.value = "";
    appearance.value = "blink";
    stroke = [];
    target = null;
    result.textContent = "";
    routes = mode === "move" || mode === "inspect" ? grid.routes(actor) : null;
    if (mode === "skill" && selectedAction()?.range === 0) target = grid.cells.get(actor.at);
    if (mode !== "skill") choice = "";
    dice = mode !== "move" && mode !== "inspect" && mode !== "skill" ? diceControls(system, mode, refresh, view.ruleGuide) : null;
    if (dice) visual.replaceChildren(el("option", { value: "" }, "仅显示骰点"),
      ...presentations.filter(([, , modes]) => modes.includes(mode)).map(
        ([key, name]) => el("option", { value: key }, name)));
    options.replaceChildren(...(mode === "move" ? [movement, travelOptions, pathReadout] : dice ? [dice.el] : []));
    panel.scrollTop = 0;
    refresh();
  }

  function renderActor() {
    profile.replaceChildren();
    if (actor) {
      const { text, tags, ratio } = vitals(game, actor);
      profile.dataset.side = actor.side;
      profile.append(figure(actor, view), box("bio",
        el("small", null, (scene.current === actor.id ? "当前行动" : sideNames[actor.side]) + "  /  " + actor.at +
          (actor.size > 1 ? " · " + actor.size + "×" + actor.size : "")),
        el("strong", null, actor.name),
        text ? el("span", null, "生命  " + text) : null,
        ratio === null ? null : el("progress", { max: 1, value: ratio }),
        tags.length ? box("tags", tags.map(chip)) : null,
      ));
    }
    profile.hidden = !actor;
    removal.replaceChildren();
    if (actor && manager()) {
      const subject = actor;
      const linked = hasPerm(view, "combat") && unit(subject);
      const retire = button(linked ? "移出地图和先攻表" : "移出地图", () => {
        if (pending || subject !== actor || !retire.isConnected) return;
        if (linked) {
          const data = confirmUnitRemoval(view, linked, subject);
          if (data) submit("game.unit_remove", data);
        } else if (window.confirm(`确定从当前地图移除「${subject.name}」？先攻表和角色卡会保留。`)) {
          submit("scene.remove", { scene: id, collection: "tokens", id: subject.id });
        }
      }, { "data-testid": "tactical-retire" });
      removal.append(retire);
    }
    renderSkills();
    const modeButton = key => button(label(key), () => !pending && setMode(key),
      { "data-mode": key, disabled: !actor && key !== "inspect" });
    modes.replaceChildren(modeButton("inspect"), modeButton("move"));
    manualModes.replaceChildren();
    if (compactSkills) modes.append(button("自定义掷骰", () => !pending && setMode(dice ? "inspect" : "ranged"),
      { "data-mode": "custom" }));
    const free = Object.keys(actions).filter(key => !["inspect", "move"].includes(key));
    (compactSkills ? manualModes : modes).append(...free.map(modeButton));
    for (const node of roster.children) node.setAttribute("aria-pressed", String(node.dataset.id === actor?.id));
    refresh();
  }

  function updateEnvironment() {
    const env = scene.tactical.environment || { doors: [], windows: [], lights: [], dark: false, vision: false };
    const at = target?.id;
    const change = patch => !pending && submit("scene.settings", {
      scene: id, mapRevision: scene.revision, ...patch,
    });
    const controls = [];
    if (target?.door) {
      const open = !target.door.open;
      controls.push(button(open ? "开门" : "关门", () => change({ door: { at, open } }), { "data-testid": "toggle-door" }));
    } else if (target?.lamp) {
      const on = !target.lamp.on;
      controls.push(button(on ? "点灯" : "熄灯", () => change({ light: { at, on } }), { "data-testid": "toggle-light" }));
    } else if (target && !target.window && !target.token) {
      const paint = el("select", { "aria-label": "改为地形" },
        [[".", "平地"], ["#", "墙壁"], ["+", "掩体"], ["~", "困难"], ["!", "危险"],
         ...Object.entries(scene.tactical.legend).map(([key, item]) => [key, item.name])]
          .map(([value, name]) => el("option", { value }, name)));
      paint.value = target.symbol;
      controls.push(paint, button("改地形", () => change({ tiles: { [at]: paint.value } })));
      if (!target.solid) {
        controls.push(button("加门", () => change({ environment: { ...env, doors: [...env.doors, { at, open: false }] } })),
          button("加灯", () => change({ environment: { ...env, lights: [...env.lights, { at, radius: 3, on: true }] } })));
      }
    }
    if (target?.door || target?.window || target?.lamp) {
      controls.push(button("移除设施", () => change({ environment: {
        ...env, doors: env.doors.filter(d => d.at !== at), windows: env.windows.filter(w => w !== at),
        lights: env.lights.filter(l => l.at !== at),
      } })));
    }
    if (!target && actor) {
      const stride = el("input", { type: "number", min: 1, max: 100, placeholder: "格数",
        "aria-label": "每回合移动格数", value: actor.stride ?? "" });
      controls.push(stride, button("设移动额度", () => !pending && submit("scene.token",
        { scene: id, id: actor.id, stride: stride.value ? Number(stride.value) : null })));
    }
    tools.replaceChildren(el("small", null, at ? at + " · " + target.name : "点选地格调整门、灯或地形"), ...controls,
      button(scene.freeTeleport ? "传送需主持批准" : "开放自主传送", () => change({ freeTeleport: !scene.freeTeleport }),
        { "data-testid": "toggle-teleport" }),
      el("small", null, scene.freeTeleport
        ? view.settings?.map_move_approval ? "自主传送已开放。全团移动审批仍然生效。" : "玩家可自行传送到可见空地，距离与消耗另行核对。"
        : "传送由主持核准落点、距离和消耗。"),
      button(env.vision ? "停用动态视野" : "启用动态视野", () => change({ environment: { ...env, vision: !env.vision } })),
      button(env.dark ? "恢复日光" : "切换夜幕", () => change({ environment: { ...env, dark: !env.dark } })),
      el("small", null, scene.fog ? "视野依据本席棋子的视距，夜幕下远处还需光照。" : "未开迷雾，所有获准席位可见全图。"));
  }

  function refresh() {
    if (!grid) return;
    templates.hidden = !dice;
    areaShape.hidden = mode !== "area";
    environment.hidden = mode !== "inspect" || !manager();
    if (!environment.hidden) updateEnvironment();
    removal.hidden = mode !== "inspect" || !removal.childElementCount;
    panel.classList.toggle("is-drawing", drawing);
    manualModes.hidden = !compactSkills || !dice;
    for (const btn of [...modes.children, ...manualModes.children]) {
      btn.setAttribute("aria-pressed", String(btn.dataset.mode === mode || btn.dataset.mode === "custom" && !!dice));
    }
    const picker = skills.querySelector("select");
    if (picker) picker.value = choice;
    for (const btn of skills.querySelectorAll("[data-skill]")) {
      btn.setAttribute("aria-pressed", String(btn.dataset.skill === choice));
    }
    const dest = target?.token;
    const info = dest && vitals(game, dest);
    aim = dice || mode === "skill" ? grid.aim(actor, target, dice?.radius(),
      mode === "skill" ? selectedAction()?.area : mode === "area" ? shape.value : null) : null;
    board.preview(actor, target, routes, aim, mode === "inspect", teleport);
    const lines = [];
    let valid = false;
    const cell = target && [target.id, target.name, ...(target.marks || [])].join(" · ");
    if (actor && !teleport && ["inspect", "move"].includes(mode)) {
      const cost = routes?.get(target)?.cost || 0;
      if (actor.remaining != null) {
        const left = actor.remaining - cost;
        lines.push((left < 0 ? "超出 " + -left : "剩余 " + left) + " / " + actor.stride + " 格 · " +
          +(scene.scale * Math.max(0, left)).toFixed(3) + " " + scene.unit + "（供裁定）");
      } else if (mode === "move") lines.push("未设移动额度");
    }
    if (mode === "inspect") {
      lines.push(cell || (actor ? "点选角色查看状态，选择行动后再点目标。" : "请在场景面板放置棋子或切换地图。"));
      if (routes?.get(target)) lines.push("移动消耗 " + routes.get(target).cost + " 格");
      if (!target) lines.push("每格 " + scene.scale + " " + scene.unit + (scene.tactical.diagonal ? " · 可斜行" : " · 仅直行"));
    } else if (mode === "move") {
      const route = routes?.get(target);
      autoPath.setAttribute("aria-pressed", String(!drawing && !teleport));
      blink.setAttribute("aria-pressed", String(teleport));
      drawPath.setAttribute("aria-pressed", String(drawing));
      undoStep.hidden = clearPath.hidden = !drawing;
      undoStep.disabled = clearPath.disabled = !stroke.length;
      pathReadout.textContent = route ? [actor.at, ...route.path.map(c => c.id)].join(" → ") : "";
      if (drawing) pathReadout.scrollLeft = pathReadout.scrollWidth;
      if (teleport) {
        const parts = target && grid.square(target, actor.size);
        valid = canMove() && Boolean(target && target.id !== actor.at &&
          parts.every(c => c && !c.solid && (!c.token || c.token === actor)));
        const approval = !manager() && (!scene.freeTeleport || view.settings?.map_move_approval);
        const length = target && distance(grid.cells.get(actor.at), target);
        if (target) lines.push(cell + " · " + +(length * scene.scale).toFixed(3) + " " + scene.unit);
        if (!canMove()) lines.push("当前仅可预览。");
        else if (!valid) lines.push("点选可见且能容纳整枚棋子的空地。");
        else if (parts.some(c => c.kind === "hazard" || c.web)) lines.push("落点有危险地形或持续效果。");
        lines.push("不经过沿途格。距离、次数与消耗由主持裁定。");
        confirm.textContent = approval ? "申请传送" : "确认传送";
      } else {
        valid = canMove() && !!route?.path.length && route.path.length <= 100 && target.id !== actor.at;
        if (!canMove()) lines.push("当前仅可预览路径。");
        if (route) {
          const danger = route.path.some(p => grid.square(p, actor.size).some(c => c.kind === "hazard"));
          lines.push(cell, route.path.length + " 步 · 消耗 " + route.cost + " 格 · " + +(route.cost * scene.scale).toFixed(3) + " " + scene.unit);
          if (route.path.length > 100) lines.push("路径超过 100 步，请分段移动。");
          if (danger) lines.push("途经危险地形，请主持裁定。");
        } else if (target) lines.push(cell + " · 无法到达");
        if (drawing) lines.push("点击相邻格或按住拖动，沿上一格退回。");
        else if (!target) lines.push("点选蓝色可达格，预览移动路径。");
        confirm.textContent = !manager() && view.settings?.map_move_approval ? "申请移动" : "确认移动";
      }
    } else if (mode === "skill") {
      const available = repertoire();
      const a = selectedAction(available);
      if (a) {
        const blocked = reasonFor(available, a);
        const point = !a.area && (a.manual || a.check === "manual") && a.range !== 0;
        const checkCover = !a.area && aim?.cover && !controlled(dest, ["cover"]) &&
          (a.kind === "damage" || a.check === "dnd" || (a.check === "save" && /敏捷|dex/i.test(a.attribute)));
        lines.push(actionText(a, scene.unit));
        const core = { ...available.localCore, ...vitals(game, actor).card?.core };
        if (a.check === "dnd" && a.attribute && Number.isFinite(core?.[a.attribute])) {
          const value = core[a.attribute];
          lines.push(a.attribute + (value >= 0 ? " +" : " ") + value);
        }
        if (a.notes) lines.push(a.notes);
        if (blocked) lines.push(blocked === "等待响应" ? "等待主持开启你的响应窗口。" :
          blocked === "已用" ? "当前动作已用。" : "当前仅可预览。");
        if (a.area || point ? target : dest) {
          const distance = +(aim.length * scene.scale).toFixed(3);
          if (a.area) lines.push("范围内可见目标 · " + (aim.affected.map(t => t.name).join("、") || "无"));
          lines.push((a.area || !dest ? target.id : dest.name) + " · " + distance + " " + scene.unit);
          if (a.range != null && distance > a.range) lines.push("超出动作距离");
          else if (aim.blocked || ((a.area || !dest) && ["fog", "void", "wall", "cover"].includes(target.kind))) lines.push("射线被阻挡");
          else if (dest && !a.area && a.effect?.maxSize && dest.size > a.effect.maxSize) lines.push("目标体型超过上限");
          else if (a.area && a.kind === "damage" && !aim.affected.length) lines.push("请选择至少包含一个目标的区域。");
          else {
            if (checkCover) lines.push("途经掩体 · 交主持核对修正");
            valid = !blocked;
          }
        } else if (a.area) lines.push(a.area.shape === "square" ? "点选方形区域的左上格。" : "点选区域中心格。");
        else if (point) lines.push("点选棋子或落点，豁免与效果交主持裁定。");
        else lines.push("点选棋子或上方头像作为目标。");
        confirm.textContent = (blocked || (game.reaction || manualOnly(a) || checkCover
          ? "交主持裁定" : "使用")) + " · " + a.name;
      } else lines.push("当前无法使用此动作。");
    } else {
      const privateOnly = scene.visibility !== "all" || scene.fog ||
        [actor, ...(aim?.affected || [])].some(t => t && (t.visibility !== "all" || unit(t)?.hidden));
      dice.privacy(privateOnly);
      if (aim) {
        const far = aim.length > dice.range();
        const detail = dest ? [dest.name, info.text, ...info.tags].filter(Boolean).join(" · ") : target.name;
        lines.push(target.id + "  " + detail, aim.length + " 格 · " + +(scene.scale * aim.length).toFixed(3) + " " + scene.unit);
        if (aim.blocked) lines.push("射线被墙、边界或迷雾挡住");
        else if (aim.cover) lines.push(system === "coc" && !view.ruleGuide?.configured ? "途经掩体 · 核对惩罚骰" : "途经掩体 · 核对防御");
        if (far) lines.push("超出设定距离");
        if (mode === "area") {
          const allies = aim.affected.filter(t => t.side === actor.side);
          lines.push("范围内 " + (aim.affected.map(t => t.name).join("、") || "无可见单位"));
          if (allies.length) lines.push("含同阵营 " + allies.length + " 人");
        }
        valid = canRoll() && !far && !aim.blocked && !["fog", "wall", "void"].includes(target.kind) &&
          (mode === "area" || Boolean(dest)) && (dest !== actor || !["melee", "ranged"].includes(mode));
        if (mode === "area" && ["line", "cone"].includes(shape.value) && actor.at === target.id) valid = false;
      } else lines.push(mode === "area" ? (["line", "cone"].includes(shape.value) ?
        "点选朝向，半径决定延伸格数。" : "点选中心格，查看覆盖范围与友军。") : "点选" + label(mode) + "目标。");
      if (!canRoll()) lines.push("当前仅可预览。");
      confirm.textContent = label(mode) + " · 掷骰";
    }
    hint.replaceChildren(...lines.map(s => el("span", null, s)));
    confirm.hidden = mode === "inspect";
    confirm.disabled = pending || !valid;
    const linked = (dest ? info : actor && vitals(game, actor))?.card;
    const key = [linked?.id, linked?.name, linked?.resources?.hp, Boolean(linked?.core), writable()].join("/");
    if (key !== settleKey) {
      settleKey = key;
      const edit = writable() && cardControls(linked, submit);
      record.replaceChildren(...(edit ? [edit] : []));
    }
  }

  async function perform() {
    if (pending || confirm.disabled || !target) return;
    if (mode === "move") {
      const jump = teleport;
      const path = jump ? { teleportTo: target.id, appearance: appearance.value, source: source.value.trim() } :
        drawing ? { route: stroke.slice() } : { to: target.id };
      const reply = await submit("scene.move", { scene: id, id: actor.id, from: actor.at, ...path });
      if (!reply || !card.isConnected) return;
      setMode("inspect");
      result.textContent = jump ? (reply.pending ? "已申请传送至 " : "已传送至 ") + reply.to :
        (reply.pending ? "已申请移动至 " : "已移动至 ") + reply.to + " · " + reply.cost + " 格";
    } else if (mode === "skill") {
      const active = encounter();
      const skill = selectedAction(acting());
      if (!skill) return;
      const which = choice.startsWith("card:") ? { cardAction: skill.name } : { action: Number(choice) };
      const token = !skill.area && target.token ? { target: target.token.id } : {};
      const reply = await submit("game.encounter_act", {
        id: active.id, scene: id, actor: actor.id, ...which, ...token, to: target.id, turn: active.turn,
      });
      if (!reply || !card.isConnected) return;
      setMode("inspect");
      result.textContent = actionReceipt(reply);
    } else if (aim) {
      const action = mode, who = actor.id;
      let data;
      try {
        data = dice.data("战棋 · " + label(action));
        data.tactical = { scene: id, actor: who, to: target.id, mode: action };
        if (visual.value) data.tactical.visual = visual.value;
        if (action === "area") Object.assign(data.tactical, { radius: dice.radius(), shape: shape.value });
        else data.tactical.target = target.token.id;
      } catch (err) {
        toast(err.message, "error");
        return;
      }
      const roll = await submit("game.roll", data);
      if (!roll || !card.isConnected || who !== actor?.id) return;
      const text = roll.total == null ? "已提交" : [roll.expression, "→", roll.total, roll.result].filter(s => s != null).join(" ");
      result.textContent = text + " · 由主持确认结算";
    }
  }

  function renderTurns() {
    const live = game.mode === "combat";
    const admin = writable() && hasPerm(view, "combat");
    const current = game.initiative.find(u => u.id === game.current);
    const reaction = game.reaction;
    const responder = view.seats.find(s => s.id === reaction?.seat);
    round.textContent = [
      view.ruleGuide?.name || systems[system], live ? "第 " + game.round + " 轮" : "自由探索",
      reaction ? (responder?.name || "临时") + " 响应" : current?.name,
      game.ended ? "已结束" : "",
    ].filter(Boolean).join(" · ");
    turns.replaceChildren();
    if (!writable()) return;
    const wait = waitingControl(game.encounters?.starting || encounter(), admin && hasPerm(view, "cards") && manager(), submit);
    if (wait) { turns.append(wait); return; }
    if (reaction) {
      if (admin || reaction.seat === view.me.id) turns.append(
        button("结束响应", () => submit("game.reaction", { complete: true })));
    } else if (live) {
      if (admin) turns.append(button(current ? "下一位" : "开始行动", () => submit("game.next", {})));
      if (!game.ended && current && (admin || [current.seat, current.controller].includes(view.me.id))) {
        turns.append(button("结束行动", () => submit("game.end_turn", {})));
      }
    } else if (admin && game.initiative.length) {
      turns.append(button("进入战斗", () => submit("game.mode", { mode: "combat" })));
    }
  }

  function update(next, map) {
    if (!map || map.id !== id) {
      close();
      return;
    }
    view = next;
    chat?.update(next);
    game = view.game;
    const pendingCards = (game.requests || []).filter(r => r.status === "pending");
    cardInbox.hidden = !pendingCards.length;
    const summary = (hasPerm(view, "cards") ? "改卡待审 " : "我的改卡申请 ") + pendingCards.length;
    if (caption.textContent !== summary) caption.textContent = summary;
    reviews.update({ game: { ...game, requests: pendingCards }, seats: view.seats, me: view.me,
      admin: hasPerm(view, "cards"), writable: writable() });
    system = normalizeRuleset(view);
    const key = JSON.stringify([map, personalTheme(view, map), system, view.ruleGuide?.revision, game.initiative, game.current,
      game.cards.map(({ id, name, avatar, core, resources, statuses, hp, hpMax, condition, archiveVersion }) =>
        [id, name, avatar, core, resources, statuses, hp, hpMax, condition, archiveVersion]),
      view.seats.map(s => [s.id, s.avatar, s.name]), game.mode, game.round,
      game.ended, game.reaction, game.encounters?.active, view.me.permissions, view.me.role, view.settings?.map_move_approval, writable()]);
    if (key === digest) return;
    digest = key;
    const incoming = JSON.stringify([map.current, game.mode, game.round, game.reaction, system, view.ruleGuide?.revision, encounter()?.turn, encounter()?.id, encounter()?.waiting]);
    const changed = turnKey !== incoming;
    turnKey = incoming;
    scene = map;
    title.textContent = map.name;
    renderTurns();
    grid = board.update(scene, view);
    const find = id => scene.tokens.find(t => t.id === id);
    const active = game.reaction ? find(encounter()?.current) || scene.tokens.find(t => t.seat === game.reaction.seat) : find(map.current);
    const before = actor;
    actor = (!changed && find(actor?.id)) || active || scene.tokens.find(t => t.seat === view.me.id) || scene.tokens[0];
    const priorTarget = target?.token?.id;
    target = target && grid.cells.get(target.id);
    // Never retarget a single-target check to a different occupant after a live update.
    if ((dice || mode === "skill") && mode !== "area" && !(mode === "skill" && selectedAction()?.area) && target?.token?.id !== priorTarget) {
      target = null;
      result.textContent = "目标位置已变，请重新选择。";
    }
    if (changed || before?.id !== actor?.id || before?.at !== actor?.at) setMode("inspect");
    else if (mode === "move" && drawing) {
      if (grid.trace(actor, stroke)) updateStroke(stroke);
      else {
        updateStroke([]);
        result.textContent = "可通行路线已变化，请重画。";
      }
    } else if (mode === "move" || mode === "inspect") routes = teleport ? null : grid.routes(actor);
    else if (mode === "skill" && !selectedAction()) setMode("inspect");
    const order = new Map(game.initiative.map((u, i) => [u.id, i]));
    const sorted = [...scene.tokens].sort((a, b) => (order.get(a.initiative) ?? Infinity) - (order.get(b.initiative) ?? Infinity));
    roster.replaceChildren(...sorted.map(t => {
      const life = vitals(game, t);
      return button([figure(t, view), box("mini", el("b", null, t.name), el("small", null, t.at + (life.text ? " · " + life.text : "")))],
        () => {
          if (dice || mode === "skill") pick(grid.cells.get(t.at));
          else { select(t); board.focus(); }
        }, {
          "data-id": t.id, "data-side": t.side, title: t.name,
          class: t.id === scene.current ? "is-current" : "",
        });
    }));
    const decisions = writable() && encounter()?.scene === id && rulings(encounter(), scene, submit);
    const effects = encounter()?.scene === id && activeEffects(encounter(), scene, !encounter().waiting && manager() && hasPerm(view, "cards") && hasPerm(view, "combat"), submit);
    rulingsBox.replaceChildren(...[decisions, effects].filter(Boolean));
    queue.replaceChildren(...scene.proposals.map(p => {
      const decide = decision => submit("scene.approve", { scene: id, id: p.id, decision });
      const jump = p.travel === "teleport";
      const length = jump && distance(grid.fromXY(p.origin), grid.fromXY(p.path[0]));
      return box("proposal", box("proposal-path",
        el("span", null, (find(p.token)?.name || "棋子") + (jump
          ? " · 传送 " + +(scene.scale * length).toFixed(3) + " " + scene.unit : " · 消耗 " + p.cost + " 格")),
        el("small", null, proposalPath(scene, p)), jump && el("small", null, p.source || "请核对来源与消耗")),
        manager() ? [button(jump ? "批准传送" : "批准", () => decide(jump ? "accept_teleport" : "accept")),
          button("拒绝", () => decide("reject"))] : writable() && p.seat === view.me.id
          ? button("撤回申请", () => decide("withdraw")) : "待审批");
    }));
    renderActor();
    // Replay only new cues the server linked to a roll this seat can see.
    for (const { effect, roll } of newRolls(game.rolls, map.effects)) {
      const source = find(effect.actor);
      const shot = grid.aim(source, grid.cells.get(effect.to), effect.radius, effect.shape);
      board.play(shot, source, effect, roll);
      if (roll.seat !== view.me.id) {
        result.textContent = [source?.name, label(effect.mode), "→", roll.total, roll.result].filter(v => v != null).join(" ");
      }
    }
  }

  return { update, destroy() { chat?.destroy(); board.destroy(); } };
}
