import { MAX_SIDE } from "./tactical-coordinates.js";
import { el, toast } from "./dom.js";
import { figure } from "./tactical-board.js";
import { artURL, cellName, choices, draftScene, gridFor, terrainArt, sideNames } from "./tactical-grid.js";
import { stroke } from "./tactical-editor-geometry.js";
import { importPanel } from "./tactical-editor-import.js";

const row = (...children) => el("div", { class: "te-row" }, ...children);
const label = (title, node) => el("label", null, title, node);
const test = name => ({ "data-testid": "edit-" + name });
const button = (key, title, onClick) => el("button", { ...test(key), type: "button", onClick }, title);
const options = (key, items) => el("select", test(key), Object.entries(items).map(([value, name]) => el("option", { value }, name)));
const count = (key, value, min, max) => el("input", { ...test(key), value, type: "number", min, max });
const flag = key => el("input", { ...test(key), type: "checkbox" });
const terrains = { "#": "墙体", ".": "平地", "+": "掩体", "~": "浅水", "!": "危险", "-": "界外" };
const marks = { wall: "▦", cover: "▰", difficult: "≈", hazard: "!", void: "×" };
const features = { door: "关门", open: "开门", window: "窗户", light: "光源" };
const glyph = { door: "▣", open: "⊔", window: "⊞", light: "☀" };

function environment(data) {
  const env = data.environment ||= { vision: true };
  env.doors ||= [];
  env.windows ||= [];
  env.lights ||= [];
  return env;
}

function setFeature(data, at, kind, radius) {
  const env = environment(data);
  env.doors = env.doors.filter(item => item.at !== at);
  env.windows = env.windows.filter(cell => cell !== at);
  env.lights = env.lights.filter(item => item.at !== at);
  if (kind === "light") env.lights.push({ at, radius, on: true });
  if (kind === "window") env.windows.push(at);
  if (kind === "door" || kind === "open") env.doors.push({ at, open: kind === "open" });
  if (env.doors.length > 64 || env.windows.length > 128 || env.lights.length > 32) {
    throw new Error("每张图最多设置 64 扇门、128 扇窗和 32 盏灯。");
  }
}

function customSymbol(data, id, name) {
  const legend = data.legend ||= {};
  const match = Object.keys(legend).find(key => legend[key].art === id);
  if (match) return match;
  const key = [..."ABCDEFGHIJKLMNOPQRSTUVWXYZ"].find(k => !Object.hasOwn(legend, k));
  if (Object.keys(legend).length >= 8) throw new Error("最多 8 个图例，请先在 JSON 中移除闲置图例。");
  legend[key] = { art: id, name: name.slice(0, 32), kind: terrainArt[id]?.kind || "floor" };
  return key;
}

export function workshop(view, editor, theme, signal) {
  const history = [], future = [];
  const name = el("input", { ...test("name"), type: "text", maxLength: 100 });
  const cols = count("width", 10, 2, MAX_SIDE), rows = count("height", 10, 2, MAX_SIDE);
  const layer = options("layer", { terrain: "地形层", environment: "门窗与光源", token: "棋子层" });
  const props = choices(view, "terrain");
  const terrain = options("terrain", { ...terrains, ...props });
  const feature = options("feature", features), radius = count("radius", 4, 1, MAX_SIDE);
  const art = options("figure", choices(view, "token"));
  const side = options("side", sideNames);
  const tokenName = el("input", { ...test("token-name"), type: "text", maxLength: 80, placeholder: "默认取立绘名" });
  const owner = options("owner", { "": "主持控制", ...Object.fromEntries(
    (view.seats || []).filter(s => s.role === "pl").map(s => [s.id, s.name])) });
  const sight = count("sight", 4, 0, MAX_SIDE), stride = count("stride", "", 1, 100);
  stride.placeholder = "不限";
  const fog = flag("fog"), vision = flag("vision"), dark = flag("dark");
  const grid = el("div", { class: "te-grid", ...test("grid"), "aria-label": "战棋绘图区域" });
  const viewport = el("div", { class: "te-viewport" }, grid);
  const zoom = button("zoom", "放大", () => {
    const active = viewport.classList.toggle("te-zoom");
    zoom.textContent = active ? "全图" : "放大";
    pan.hidden = !active;
    if (!active) panning(false);
  });
  const pan = button("pan", "平移", () => panning(!grid.classList.contains("te-pan")));
  pan.hidden = true;
  function panning(active) {
    grid.classList.toggle("te-pan", active);
    pan.setAttribute("aria-pressed", String(active));
    pan.textContent = active ? "继续画" : "平移";
  }
  const info = el("small", { class: "te-info", role: "status" });
  const details = el("small", { class: "te-readout" });
  const undo = button("undo", "撤销", () => restore(history, future));
  const redo = button("redo", "重做", () => restore(future, history));
  const toolButtons = { brush: "画笔", rect: "矩形", erase: "橡皮" };
  const tools = Object.entries(toolButtons).map(([key, title]) => button(key, title, () => choose(key)));
  const tiles = label("地形", terrain), fixtures = row(label("设施", feature), label("半径（格）", radius));
  const pieces = el("div", { class: "te-fields" }, label("棋子名", tokenName), label("阵营", side),
    label("立绘", art), label("控制席位", owner), label("视野（格）", sight), label("移动额度（格）", stride));
  const sample = el("div", { class: "te-sample" });
  let current = "", model, cells, tool = "brush", drag;
  function choose(key) {
    tool = key;
    panning(false);
    tools.forEach((node, i) => node.setAttribute("aria-pressed", String(Object.keys(toolButtons)[i] === key)));
    grid.dataset.tool = tool;
  }
  function palette() {
    tiles.hidden = layer.value !== "terrain";
    fixtures.hidden = layer.value !== "environment";
    pieces.hidden = layer.value !== "token";
    radius.parentNode.hidden = feature.value !== "light";
    tools[1].disabled = layer.value === "token";
    sample.replaceChildren();
    if (!pieces.hidden) sample.append(figure({ art: art.value, name: tokenName.value || "棋" }, view, true));
    if (!tiles.hidden && props[terrain.value]) sample.append(el("img", { src: artURL(view, "terrain", terrain.value), alt: "" }));
    sample.hidden = !sample.childElementCount;
    if (tool === "erase" || tools[1].disabled) choose("brush");
  }
  layer.onchange = terrain.onchange = feature.onchange = art.onchange = palette;
  choose("brush");
  palette();

  function render(data) {
    const scene = draftScene(data, view);
    const env = data.environment || {};
    const symbols = new Map();
    for (const item of env.doors || []) symbols.set(item.at, item.open ? "open" : "door");
    for (const at of env.windows || []) symbols.set(at, "window");
    for (const item of env.lights || []) symbols.set(item.at, "light");
    const { cells: next } = gridFor(scene);
    const w = data.rows[0].length, h = data.rows.length;
    name.value = data.name || "";
    theme.value = data.theme || "";
    cols.value = w;
    rows.value = h;
    fog.checked = data.fog !== false;
    vision.checked = !!env.vision;
    dark.checked = !!env.dark;
    const src = artURL(view, "background", scene.tactical.theme);
    grid.style.backgroundImage = src ? 'url("' + src + '")' : "none";
    grid.style.gridTemplateColumns = "repeat(" + w + ",1fr)";
    grid.style.gridTemplateRows = "repeat(" + h + ",1fr)";
    grid.style.aspectRatio = w + "/" + h;
    grid.style.maxWidth = Math.min(82 * w, 530 * w / h) + "px";
    grid.style.setProperty("--te-cols", w);
    grid.style.setProperty("--te-zoom-width", w * 42 + "px");
    const nodes = [];
    for (const cell of next.values()) {
      const { id, kind, token, symbol } = cell;
      const f = symbols.get(id);
      const title = [id, cell.name, features[f], token?.name].filter(Boolean).join(" · ");
      const node = el("button", { type: "button", title, "aria-label": title, "data-edit-cell": id,
        "data-symbol": symbol, "data-kind": kind, "data-fixture": f, "data-faction": token?.side,
        onClick: event => { if (!event.detail && !grid.classList.contains("te-pan")) paint([cell]); } });
      if (token?.at === id) node.append(figure(token, view));
      else if (f) node.textContent = glyph[f];
      else if (cell.art) node.append(el("img", { src: artURL(view, "terrain", cell.art), alt: "" }));
      else node.textContent = marks[kind] || "";
      nodes.push(node);
      cell.node = node;
    }
    cells = next;
    model = data;
    const focused = grid.contains(document.activeElement) && document.activeElement.dataset.editCell;
    grid.replaceChildren(...nodes);
    cells.get(focused)?.node.focus({ preventScroll: true });
    details.textContent = w + " × " + h + " 格 · " + scene.tokens.length + " 枚棋子";
    info.textContent = "左上角为 A1。拖动绘制，橡皮只清除所选图层。";
  }
  function remember(stack, value) {
    if (value) stack.push(value);
    if (stack.length > 50) stack.shift();
  }
  function sync() {
    drag = null;
    try {
      const json = JSON.parse(editor.value);
      const data = json?.op === "scene.tactical" ? json.data : json;
      if (data?.version !== 1) throw new Error("请检查地图版本。");
      render(data);
      current = editor.value;
    } catch (e) {
      grid.replaceChildren();
      model = cells = null;
      info.textContent = "无法绘制 · " + e.message;
    }
    undo.disabled = !history.length;
    redo.disabled = !future.length;
  }
  function write(data, item) {
    if (item && !view.tacticalAssets.some(asset => asset.id === item.id)) {
      view.tacticalAssets.push(item);
      theme.append(el("option", { value: item.id }, "本团 · " + item.name));
    }
    draftScene(data, view);
    remember(history, current);
    future.length = 0;
    theme.value = "";
    editor.value = JSON.stringify(data, null, 2);
    sync();
  }
  function restore(from, to) {
    if (!from.length) return;
    remember(to, current);
    editor.value = from.pop();
    theme.value = "";
    sync();
  }
  editor.oninput = () => {
    theme.value = "";
    if (current === editor.value) return;
    const previous = current;
    sync();
    if (model && previous) {
      remember(history, previous);
      future.length = 0;
      undo.disabled = false;
      redo.disabled = true;
    }
  };
  function edit(change) {
    if (!model) return;
    try {
      const data = JSON.parse(JSON.stringify(model));
      change(data);
      if (JSON.stringify(data) !== JSON.stringify(model)) write(data);
    } catch (e) {
      toast(e.message, "error");
      sync();
    }
  }
  theme.onchange = () => edit(data => {
    if (theme.value) data.theme = theme.value;
    else delete data.theme;
    delete data.aligned;
  });
  name.onchange = () => edit(data => { data.name = name.value.trim() || data.name; });
  fog.onchange = () => edit(data => { data.fog = fog.checked; });
  vision.onchange = () => edit(data => { environment(data).vision = vision.checked; });
  dark.onchange = () => edit(data => { environment(data).dark = dark.checked; });
  function paint(targets) {
    edit(data => {
      const erase = tool === "erase";
      if (layer.value === "token") {
        const cell = targets.at(-1);
        const tokens = data.tokens ||= [];
        const index = Number(cell.token?.id);
        if (erase) {
          if (cell.token) tokens.splice(index, 1);
          return;
        }
        if (cell.token) throw new Error("这里已有棋子，请先用橡皮移除。");
        if (!sight.checkValidity() || !stride.checkValidity()) throw new Error("请检查视野与步数。");
        tokens.push({ at: cell.id, name: tokenName.value.trim() || art.selectedOptions[0].textContent.slice(0, 80),
          art: art.value, ...(owner.value ? { seat: owner.value } : {}),
          sight: Math.min(1000, Number(sight.value) * (1000 / Math.max(data.rows.length, data.rows[0].length))), side: side.value, ...(stride.value ? { stride: Number(stride.value) } : {}) });
        return;
      }
      const terrainLayer = layer.value === "terrain";
      const symbol = !terrainLayer || erase ? "." : props[terrain.value]
        ? customSymbol(data, terrain.value, props[terrain.value]) : terrain.value;
      for (const { x, y, id } of targets) {
        if (!terrainLayer) {
          if (!erase && feature.value === "light" && (!radius.value || !radius.checkValidity())) throw new Error("光源半径为 1 至 36 格。");
          setFeature(data, id, erase ? null : feature.value, Number(radius.value));
          if (erase) continue;
        }
        const line = data.rows[y];
        data.rows[y] = line.slice(0, x) + symbol + line.slice(x + 1);
      }
    });
  }
  function locate(event) {
    const bounds = grid.getBoundingClientRect();
    const x = Math.floor((event.clientX - bounds.left) / bounds.width * model.rows[0].length);
    const y = Math.floor((event.clientY - bounds.top) / bounds.height * model.rows.length);
    return cells.get(cellName(x, y));
  }
  function extend(cell) {
    if (!cell || cell === drag.last) return;
    if (tool === "rect" || layer.value === "token") {
      for (const item of drag.path) item.node.classList.remove("te-marked");
      drag.path.clear();
    }
    const start = tool === "rect" ? drag.start : drag.last || cell;
    for (const { x, y } of layer.value === "token" ? [cell] : stroke(start, cell, tool === "rect")) {
      const item = cells.get(cellName(x, y));
      item.node.classList.add("te-marked");
      drag.path.add(item);
    }
    drag.last = cell;
  }
  // Prevent a quick touch stroke from starting a fling that swallows Undo.
  grid.addEventListener("touchstart", event => {
    if (model && !grid.classList.contains("te-pan") && event.cancelable) event.preventDefault();
  }, { passive: false });
  grid.onpointerdown = event => {
    if (!model || drag || event.button !== 0 || grid.classList.contains("te-pan")) return;
    const cell = locate(event);
    if (!cell) return;
    grid.setPointerCapture(event.pointerId);
    drag = { id: event.pointerId, start: cell, path: new Set() };
    extend(cell);
  };
  grid.onpointermove = event => {
    if (!model) return;
    const cell = locate(event);
    if (cell) details.textContent = cell.node.title;
    if (drag?.id === event.pointerId) extend(cell);
  };
  function end(event) {
    if (drag?.id !== event.pointerId) return;
    if (event.type === "pointerup") extend(locate(event));
    const targets = [...drag.path];
    drag = null;
    for (const item of targets) item.node.classList.remove("te-marked");
    if (event.type === "pointerup") paint(targets);
  }
  grid.onpointerup = grid.onpointercancel = grid.onlostpointercapture = end;
  grid.oncontextmenu = event => event.preventDefault();
  const blank = button("blank", "空白地图", () => {
    if (![cols, rows].every(n => n.value && n.checkValidity())) return toast("行列数须在 2 至 36 之间。", "error");
    write({ version: 1, name: "新地图", activate: true, fog: false,
      rows: Array(Number(rows.value)).fill(".".repeat(Number(cols.value))), tokens: [] });
  });
  const toolbar = row(...tools, undo, redo);
  toolbar.classList.add("te-tools");
  const checks = row(label("迷雾", fog), label("动态视野", vision), label("黑暗", dark));
  checks.classList.add("te-checks");
  const sidebar = el("div", { class: "te-sidebar" }, row(label("地图名称", name)),
    row(label("列", cols), label("行", rows), blank), label("战棋背景", theme),
    checks, el("small", null, "迷雾下可启用动态视野。黑暗中远处需要光源。"));
  const paletteRow = row(label("图层", layer), tiles, fixtures, sample);
  const paintbox = el("div", { class: "te-paint" }, paletteRow, pieces, toolbar);
  const readout = row(details, pan, zoom);
  readout.classList.add("te-navigation");
  const drawing = el("div", { class: "te-drawing" }, viewport, readout, info);
  const root = el("section", { class: "te-workshop" }, paintbox, drawing, sidebar);
  const importer = importPanel(view, write, signal);
  return { root, importer, write, sync };
}
