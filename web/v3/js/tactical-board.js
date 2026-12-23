/** Isometric presentation only. All inputs are seat projections. */
import { clear, el } from "./dom.js";
import { glyph } from "../ui.js";
import { battlefieldEffects } from "./tactical-effects.js";
import { hasPerm } from "./contract.js";
import { artNames, artURL, bestiary, gridFor, isUpload, personalTheme, vitals } from "./tactical-grid.js";

const px = n => n + "px";
const point = p => ({ left: px(p.left), top: px(p.top) });
// These entries are composed from the original CSS sprite sheets.
const legacyArt = new Set(["pin", "mage", "archer", "cleric", "detective", "knight", "beast", "warden"]);
export function figure(t, view, thumbnail = false) {
  const portrait = isUpload(t.portrait) && artURL(view, "token", t.portrait);
  const monster = !portrait && bestiary.get(t.art);
  if (portrait || monster) {
    const cls = monster ? "tac-monster" : "tac-uploaded";
    const custom = el("span", { class: "tac-art tac-cutout " + cls, "aria-hidden": "true" });
    const fallback = () => custom.replaceWith(figure(
      portrait ? { ...t, portrait: null } : { ...t, art: "beast" }, view));
    const img = el("img", { alt: "", decoding: "async", onError: fallback,
      ...(monster ? { crossorigin: "anonymous", referrerpolicy: "no-referrer", loading: "lazy" } : {}),
      src: portrait || monster.url });
    custom.append(img);
    return custom;
  }
  const art = isUpload(t.art) ? "uploaded" : Object.hasOwn(artNames, t.art) ? t.art :
    t.art?.startsWith("monster:") ? "beast" : "pin";
  const sprite = el("span", { class: "tac-art tac-" + art, "aria-hidden": "true" });
  if (art === "uploaded") {
    const url = artURL(view, "token", t.art);
    if (url) sprite.style.backgroundImage = 'url("' + url + '")';
    sprite.classList.add("tac-cutout");
  } else if (!legacyArt.has(art)) {
    sprite.classList.add("tac-cutout", "tac-illustration");
    sprite.append(el("img", { alt: "", decoding: "async", loading: thumbnail ? "lazy" : "eager",
      src: artURL(view, "token", art), onError: () => sprite.replaceWith(figure({ ...t, art: "pin" }, view)) }));
  }
  if (art === "pin") {
    sprite.textContent = [...t.name][0];
    const { card } = vitals(view.game, t);
    const src = card?.avatar || view.seats.find(s => s.id === t.seat)?.avatar;
    if (/^\/api\/avatars\/[0-9a-f]{24}$/.test(src)) {
      const img = el("img", { src, alt: "", onError: () => img.remove() });
      sprite.append(img);
    }
  }
  return sprite;
}

function setBackground(field, scene, view) {
  const personal = !hasPerm(view, "map") && personalTheme(view, scene);
  const key = personal || scene.tactical.theme;
  const masked = key === "masked" && /^[0-9a-f]{32}$/.test(scene.id) && /^[0-9a-f]{24}$/.test(view.id);
  // Only the server knows which pixels can be shown. Refresh on changed
  // coverage even when an initiative visibility change kept the scene revision.
  const version = masked ? scene.tactical.rows.join("").split("").reduce(
    (n, s) => (Math.imul(n, 31) + Number(s === "?")) >>> 0, 0) : 0;
  const url = masked ? "/api/rooms/" + view.id + "/tactical-backgrounds/" + scene.id +
    "?rev=" + Number(scene.revision) + "&v=" + version : artURL(view, "background", key);
  field.classList.toggle("is-aligned", !!scene.tactical.aligned && !personal);
  field.dataset.theme = isUpload(key) ? "uploaded" : key;
  if (url) field.style.setProperty("--world", 'url("' + url + '")');
  else field.style.removeProperty("--world");
}

function line(a, b, cls) {
  const x = b.left - a.left, y = b.top - a.top;
  return el("i", {
    class: cls, style: { ...point(a), width: px(Math.hypot(x, y)), transform: "rotate(" + Math.atan2(y, x) + "rad)" },
  });
}

export function mountBoard(parent, pick) {
  const backplate = el("div", { class: "tac-backplate" });
  const plane = el("div", { class: "tac-plane" }, backplate);
  const size = el("div", { class: "tac-sizer" }, plane);
  const port = el("div", { class: "tac-port", tabIndex: 0, "aria-label": "战场，可滚动查看" }, size);
  const layer = el("div", { class: "tac-traces" });
  const field = el("div", { class: "tac-field" }, port);
  const readout = el("output", { class: "tac-readout" });
  const buttons = el("div", { class: "tac-zoom" });
  field.append(readout, buttons);
  parent.append(field);
  let flat = false, lastPreview;
  let grid, scene, actor, scale = 1, zoom = null, drag;
  const cells = new Map(), tokens = new Map();

  function resize(focus) {
    if (!grid || !port.clientWidth || !port.clientHeight) return;
    const { clientWidth: w, clientHeight: h } = port;
    const fit = Math.min(w / grid.width, h / grid.height);
    // Fit the occupied area on narrow screens, retaining an explicit full-map view.
    const points = scene.tokens.map(grid.center);
    const xs = points.map(p => p.left), ys = points.map(p => p.top);
    const mid = { left: grid.width / 2, top: grid.height / 2 };
    let next = Math.min(2.2, fit * (zoom || 1));
    if (zoom === null && points.length) {
      // Leave room for side plates on compact boards, especially when a
      // foreground piece forces a rear name off its normal baseline.
      const spanX = Math.max(...xs) - Math.min(...xs) + (w < 620 ? 242 : 174);
      const spanY = Math.max(...ys) - Math.min(...ys) + 270;
      next = Math.max(next, Math.min(0.86, w / spanX, h / spanY));
      mid.left = (Math.min(...xs) + Math.max(...xs)) / 2;
      mid.top = (Math.min(...ys) + Math.max(...ys)) / 2 - 46;
    }
    const anchor = {
      left: (port.scrollLeft + w / 2 - plane.offsetLeft) / scale,
      top: (port.scrollTop + h / 2 - plane.offsetTop) / scale,
    };
    scale = next;
    plane.style.setProperty("--name-size", px(Math.min(25, Math.max(16, 11 / scale))));
    const sw = grid.width * scale, sh = grid.height * scale;
    Object.assign(size.style, { width: px(Math.max(sw, w)), height: px(Math.max(sh, h)) });
    Object.assign(plane.style, {
      width: px(grid.width), height: px(grid.height), transform: "scale(" + scale + ")",
      left: px(Math.max(0, (w - sw) / 2)), top: px(Math.max(0, (h - sh) / 2)),
    });
    const center = focus ? zoom === null ? mid : actor ? grid.center(actor) : mid : anchor;
    port.scrollLeft = center.left * scale + plane.offsetLeft - w / 2;
    port.scrollTop = center.top * scale + plane.offsetTop - h / 2;
  }
  function changeZoom(action) {
    if (!grid) return;
    const fit = Math.min(port.clientWidth / grid.width, port.clientHeight / grid.height);
    if (action === "fit") zoom = 1;
    else if (action === "focus") zoom = Math.max(1, 0.8 / fit);
    else zoom = Math.min(2.2 / fit, Math.max(1, scale / fit * action));
    resize(action === "focus" || action === "fit");
  }
  const labels = el("button", {
    type: "button", title: "显示格号", "aria-pressed": "false",
    onClick: () => labels.setAttribute("aria-pressed", String(plane.classList.toggle("is-labelled"))),
  }, "格号");
  const projection = el("button", { type: "button", title: "切换俯视与等距", "aria-pressed": "false",
    onClick: () => {
      if (!grid || stroke) return;
      flat = !flat;
      projection.textContent = flat ? "等距" : "俯视";
      projection.setAttribute("aria-pressed", String(flat));
      stopAllWalks();
      grid.project(flat);
      layout();
      for (const cell of grid.cells.values()) {
        const tile = cells.get(cell.id);
        Object.assign(tile.style, point(cell));
        if (tile.nextElementSibling?.classList.contains("tac-prop")) Object.assign(tile.nextElementSibling.style, point(cell));
      }
      lightTiles();
      for (const t of scene.tokens) Object.assign(tokens.get(t.id).style, placement(grid.cells.get(t.at), t.size));
      zoom = 1;
      if (lastPreview) preview(...lastPreview);
      resize(true);
    } }, "俯视");
  buttons.append(projection, labels);
  port.addEventListener("wheel", e => {
    if (!grid || stroke || !e.deltaY || e.shiftKey) return;
    e.preventDefault();
    const before = plane.getBoundingClientRect();
    const x = (e.clientX - before.left) / scale, y = (e.clientY - before.top) / scale;
    changeZoom(Math.exp(Math.max(-.3, Math.min(.3, -e.deltaY * .002))));
    const after = plane.getBoundingClientRect();
    port.scrollBy(after.left + x * scale - e.clientX, after.top + y * scale - e.clientY);
  }, { passive: false });

  function layout() {
    field.classList.toggle("is-flat", flat);
    const rows = scene.tactical.rows;
    Object.assign(backplate.style, {
      width: px(rows[0].length * 88), height: px(rows.length * 88),
      left: px(flat ? 26 : rows.length * 64 + 26), top: px(flat ? 54 : 116),
      transform: flat ? "none" : "matrix(0.72727273,0.36363636,-0.72727273,0.36363636,0,0)",
    });
  }
  for (const [label, action, desc] of [
    ["−", 0.78, "缩小"], ["全图", "fit", "查看全图"], ["聚焦", "focus", "聚焦角色"], ["＋", 1.28, "放大"],
  ]) {
    buttons.append(el("button", { type: "button", title: desc, "aria-label": desc, onClick: () => changeZoom(action) }, label));
  }
  const observer = new ResizeObserver(() => resize(true));
  observer.observe(port);
  let drawing = false, stroke, drawnClick = false;
  function setDrawing(enabled) {
    drawing = Boolean(enabled);
    port.classList.toggle("is-drawing", drawing);
    if (!drawing) stroke = null;
  }
  // Invert the diamond projection. Crossing a grid corner counts as one diagonal.
  function position(e) {
    const origin = grid.at(0, 0), bounds = plane.getBoundingClientRect();
    if (flat) return { x: ((e.clientX - bounds.left) / scale - origin.left) / 88 + .5,
      y: ((e.clientY - bounds.top) / scale - origin.top) / 88 + .5 };
    const u = ((e.clientX - bounds.left) / scale - origin.left) / 128;
    const v = ((e.clientY - bounds.top) / scale - origin.top) / 64;
    return { x: u + v + .5, y: v - u + .5 };
  }
  function drawTo(e) {
    const end = position(e);
    const { x, y } = stroke;
    const dx = end.x - x, dy = end.y - y;
    // Pointer coordinates may be rounded to device pixels after zooming.
    const pixels = Math.hypot((dx - dy) * 64, (dx + dy) * 32) * scale;
    const corner = 1.5 / Math.max(pixels, 1);
    const sx = Math.sign(dx), sy = Math.sign(dy);
    let col = Math.floor(x), row = Math.floor(y);
    const lastCol = Math.floor(end.x), lastRow = Math.floor(end.y);
    while (stroke && (col !== lastCol || row !== lastRow)) {
      const tx = col === lastCol ? Infinity : (col + Number(dx > 0) - x) / dx;
      const ty = row === lastRow ? Infinity : (row + Number(dy > 0) - y) / dy;
      if (tx <= ty + corner) col += sx;
      if (ty <= tx + corner) row += sy;
      const cell = grid.at(col, row);
      if (!cell) { stroke = null; return; }
      pick(cell, { drag: true });
    }
    if (stroke) Object.assign(stroke, end);
  }
  // Keep a fast paint gesture out of the browser's scroll/fling detector.
  // A fling can consume the next tap on Undo even with pointer capture.
  port.addEventListener("touchstart", e => {
    if (drawing && e.cancelable && e.target.closest(".tac-tile")) e.preventDefault();
  }, { passive: false });
  port.addEventListener("pointerdown", e => {
    drawnClick = false;
    if (drawing && e.isPrimary && e.button === 0 && e.target.closest(".tac-tile")) {
      drawnClick = true;
      port.setPointerCapture(e.pointerId);
      stroke = { ...position(e), id: e.pointerId };
      pick(grid.cells.get(e.target.closest(".tac-tile").dataset.cell), { drag: true });
      return;
    }
    if (e.pointerType !== "mouse" || e.button !== 0) return;
    drag = { x: e.clientX, y: e.clientY, left: port.scrollLeft, top: port.scrollTop };
  });
  port.addEventListener("pointermove", e => {
    if (stroke?.id === e.pointerId) {
      for (const sample of e.getCoalescedEvents?.() || []) if (stroke) drawTo(sample);
      if (stroke) drawTo(e);
      return;
    }
    if (!drag || !e.buttons) return;
    const dx = drag.x - e.clientX, dy = drag.y - e.clientY;
    if (Math.hypot(dx, dy) < 5 && !drag.moving) return;
    port.setPointerCapture(e.pointerId);
    drag.moving = true;
    port.scrollTo(drag.left + dx, drag.top + dy);
  });
  function endDrag(e) {
    if (stroke?.id === e.pointerId) {
      if (e.type === "pointerup") drawTo(e);
      stroke = null;
    }
    drag = null;
  }
  for (const event of ["pointerup", "pointercancel", "lostpointercapture"]) port.addEventListener(event, endDrag);
  plane.addEventListener("click", e => {
    if (drawnClick && e.detail) return;
    const item = e.target.closest("[data-cell]");
    if (item) pick(grid.cells.get(item.dataset.cell));
  });
  plane.addEventListener("pointerover", e => {
    const cell = grid?.cells.get(e.target.closest("[data-cell]")?.dataset.cell);
    if (cell) {
      const cost = lastPreview?.[2]?.get(cell)?.cost;
      readout.textContent = describe(cell) + (cost ? " · 消耗 " + cost + " 格" : "");
    }
  });

  const walks = new Map();
  const reducedMotion = matchMedia("(prefers-reduced-motion: reduce)");
  const effects = battlefieldEffects(field, plane, reducedMotion);
  if (parent.classList.contains("tac-main") && (window.AudioContext || window.webkitAudioContext)) {
    const sound = el("button", { type:"button", "aria-label":"战棋音效", "aria-pressed":"false", title:"本机战棋音效",
      onClick: async () => {
        const enabled = await effects.audio.toggle();
        sound.setAttribute("aria-pressed", String(enabled));
        sound.replaceChildren(glyph(enabled ? "sound" : "mute", 16));
      } }, glyph("mute", 16));
    buttons.append(sound);
  }
  function stopAllWalks() {
    effects.clear();
    for (const node of walks.keys()) stopWalk(node);
  }
  reducedMotion.addEventListener?.("change", stopAllWalks);
  document.addEventListener("visibilitychange", stopAllWalks);
  function placement(cell, size) {
    return {
      ...point(grid.center({ at: cell.id, size })),
      zIndex: 11 + cell.x + cell.y + 2 * (size - 1),
    };
  }
  function stopWalk(node) {
    walks.get(node)?.cancel();
    walks.delete(node);
  }
  function walk(node, old, token) {
    const motion = token.motion;
    const reduced = reducedMotion.matches;
    const same = old && old.size === token.size && old.at === token.at && old.motion?.id === motion?.id;
    if (same && !reduced && motion) return;
    stopWalk(node);
    if (!node.animate || reduced || document.hidden || !old || old.size !== token.size || !motion?.id ||
        motion.id === old.motion?.id || motion.from !== old.at || !Array.isArray(motion.route) ||
        motion.route.at(-1) !== token.at || old.at === token.at) return;
    if (motion.travel === "teleport") {
      if (motion.route.length !== 1 || !grid.cells.has(old.at)) return;
      const start = placement(grid.cells.get(old.at), token.size);
      const end = placement(grid.cells.get(token.at), token.size);
      // Switch cells only while invisible. The logical position already
      // came from the server, and no intermediate cell is ever visited.
      effects.jump(grid, old, token, flat);
      const jump = node.animate([
        { ...start, opacity:1, offset:0 }, { ...start, opacity:0, offset:.31 },
        { ...end, opacity:0, offset:.49 }, { ...end, opacity:1, offset:1 },
      ], { duration:735 });
      track(node, jump);
      return;
    }
    const move = grid.trace(old, motion.route);
    if (!move) return;
    const frames = [grid.cells.get(old.at), ...move.path].map(cell => ({
      ...placement(cell, token.size),
      easing: "cubic-bezier(.31,.13,.69,.87)",
    }));
    const animation = node.animate(frames, { duration: Math.min(3600, 180 * move.path.length + 110) });
    track(node, animation);
  }
  function track(node, animation) {
    walks.set(node, animation);
    animation.onfinish = () => {
      if (walks.get(node) === animation) walks.delete(node);
    };
  }

  function lightTiles() {
    // The server owns the mask. Reconstruct a continuous colour gradient
    // across lit floor tiles, using only lamps visible to this seat.
    const lights = [...grid.cells.values()].filter(c => c.lamp?.on && c.lit);
    const w = flat ? 44 : 64, h = flat ? 44 : 32;
    const unit = flat ? 2 : Math.SQRT2;
    for (const [id, tile] of cells) {
      const p = grid.cells.get(id);
      let near, best = Infinity;
      if (p?.lit) for (const q of lights) {
        const d = Math.hypot(q.x-p.x, q.y-p.y)/(q.lamp.radius+.45);
        if (d < best && d < 1) { near = q; best = d; }
      }
      if (!near) { tile.style.removeProperty("--spill"); continue; }
      const r = unit*(near.lamp.radius+.45);
      const centre = px(w+near.left-p.left) + " " + px(h+near.top-p.top);
      tile.style.setProperty("--spill", "radial-gradient(ellipse " + px(w*r) + " " + px(h*r) +
        " at " + centre + ", #ffe28d83, #ffb44244 47%, #ff8b1300)");
    }
  }

  function describe(cell) {
    return [cell.id, cell.name, cell.token?.name, ...(cell.marks || [])].filter(Boolean).join(" · ");
  }
  function update(next, view) {
    const first = scene?.id !== next.id;
    const previous = first ? [] : scene.tokens;
    if (first || scene.tactical.rows.join() !== next.tactical.rows.join()) effects.clear();
    else effects.reconcile(next);
    if (first) {
      stopAllWalks();
      stroke = null;
      flat = !!next.tactical.aligned;
      projection.textContent = flat ? "等距" : "俯视";
      projection.setAttribute("aria-pressed", String(flat));
    }
    scene = next;
    const battle = view.game?.encounters?.active;
    grid = gridFor(scene, battle?.scene === scene.id ? battle.zones : []);
    grid.project(flat);
    layout();
    lastPreview = null;
    setBackground(field, scene, view);
    const active = new Set();
    field.classList.toggle("is-night", !!scene.tactical.environment?.dark);
    for (const cell of grid.cells.values()) {
      let node = cells.get(cell.id);
      if (!node) {
        node = el("button", {
          type: "button", class: "tac-tile", "data-cell": cell.id,
          tabIndex: -1,
        });
        cells.set(cell.id, node);
        plane.append(node);
      }
      active.add(cell.id);
      Object.assign(node.style, point(cell));
      node.dataset.kind = cell.kind;
      node.classList.toggle("is-lit", cell.lit);
      node.classList.toggle("is-dark", !!scene.tactical.environment?.dark && !cell.lit && cell.kind !== "fog");
      node.dataset.memory = cell.remembered ? cell.memory : "";
      node.dataset.object = cell.door ? (cell.door.open ? "open" : "closed") : cell.window ? "window" :
        cell.lamp ? (cell.lamp.on ? "light" : "off") : "";
      node.classList.toggle("is-web", !!cell.web);
      node.title = describe(cell);
      node.setAttribute("aria-label", node.title);
      node.hidden = cell.kind === "void";
      node.dataset.note = ({ open: "门开", closed: "门闭", window: "窗", light: "☀", off: "☼" })[node.dataset.object] ||
        (cell.marks?.length ? "◆" : /^[A-Z]$/.test(cell.symbol) ? cell.symbol : "");
      let prop = node.nextElementSibling;
      if (!prop?.classList.contains("tac-prop")) prop = null;
      const fixture = node.dataset.object;
      if (cell.kind !== "void" && cell.kind !== "fog" &&
          (fixture || cell.art || ["cover", "wall", "difficult", "hazard"].includes(cell.kind))) {
        if (!prop) {
          prop = el("span", { class: "tac-prop" });
          node.after(prop);
        }
        prop.dataset.kind = cell.kind;
        prop.dataset.fixture = fixture;
        const url = !fixture && artURL(view, "terrain", cell.art);
        prop.classList.toggle("tac-decor", Boolean(url));
        prop.style.backgroundImage = url ? 'url("' + url + '")' : "";
        prop.classList.toggle("is-flame", !fixture && cell.art === "firepit");
        Object.assign(prop.style, point(cell), { zIndex: 10 + cell.x + cell.y });
      } else prop?.remove();
    }
    for (const [id, node] of cells) if (!active.has(id)) {
      if (node.nextElementSibling?.classList.contains("tac-prop")) node.nextElementSibling.remove();
      node.remove();
      cells.delete(id);
    }
    lightTiles();
    for (const [id, node] of tokens) if (!scene.tokens.some(t => t.id === id)) {
      stopWalk(node);
      node.remove();
      tokens.delete(id);
    }
    for (const t of scene.tokens) {
      let node = tokens.get(t.id);
      if (!node) {
        node = el("button", { type: "button", class: "tac-unit" });
        tokens.set(t.id, node);
        plane.append(node);
      }
      const life = vitals(view.game, t);
      const prior = node.vitals;
      node.vitals = { hp: life.hp, tags: life.tags.join("、"), card: life.card?.id };
      const anchor = grid.cells.get(t.at);
      const size = Math.min(2.15, 1 + 0.46 * (t.size - 1));
      Object.assign(node.style, placement(anchor, t.size), {
        width: px(68 * size), height: px(122 * size),
      });
      walk(node, previous.find(old => old.id === t.id), t);
      node.dataset.side = t.side;
      node.dataset.cell = t.at;
      node.dataset.unit = t.id;
      node.title = [t.name, t.at, life.text, ...life.tags].filter(Boolean).join(" · ");
      node.setAttribute("aria-label", node.title);
      node.classList.toggle("is-current", scene.current === t.id);
      node.classList.toggle("is-out", life.unit?.active === false);
      node.replaceChildren(figure(t, view), el("span", { class: "tac-name" }, t.name,
        life.ratio !== null ? el("i", { style: { width: life.ratio * 100 + "%" } }) : null));
      if (life.tags.length) {
        node.append(el("span", { class: "tac-condition", title: life.tags.join("、") }, life.tags[0]));
      }
      // A visual delta between authorized snapshots. No inference from a roll.
      if (!first && prior && prior.card === node.vitals.card && !reducedMotion.matches) {
        const change = life.hp != null && prior.hp != null ? life.hp - prior.hp : 0;
        if (change || prior.tags !== node.vitals.tags) {
          const badge = el("span", { class: "tac-change " + (change < 0 ? "is-hit" : "") },
            change ? (change > 0 ? "+" : "") + change + " HP" : life.tags[0] || "状态解除");
          if (change && node.firstElementChild?.animate) {
            const art = node.firstElementChild;
            const base = getComputedStyle(art).filter;
            const flash = change < 0 ? "#fe602d" : "#8dffc1";
            art.animate([{filter:base},{filter:"brightness(1.55) drop-shadow(0 0 10px " + flash + ")",
              translate:change < 0 ? "4px 0" : "0 -3px", offset:.22}, {filter:base}], {duration:440});
          }
          node.append(badge);
          badge.addEventListener("animationend", () => badge.remove(), { once: true });
        }
      }
    }
    plane.append(layer);
    if (first) zoom = null;
    return grid;
  }

  function preview(selected, target, routes, aim, inspect = false, teleport = false) {
    lastPreview = [selected, target, routes, aim, inspect, teleport];
    const focus = actor?.id !== selected?.id;
    actor = selected;
    const route = routes?.get(target);
    const dest = new Set(route || (teleport && target && actor) ? grid.square(target, actor.size) : []);
    plane.classList.toggle("is-moving", (Boolean(routes) || teleport) && !inspect);
    plane.classList.toggle("is-teleporting", teleport);
    plane.classList.toggle("is-surveying", inspect);
    clear(layer);
    for (const [id, node] of cells) {
      const cell = grid.cells.get(id);
      node.classList.toggle("is-own", !!actor && cell.token === actor);
      const move = routes?.get(cell);
      const over = move && actor.remaining != null && move.cost > actor.remaining;
      node.classList.toggle("is-reachable", Boolean(move && !over));
      node.classList.toggle("is-over", Boolean(over));
      node.dataset.cost = move ? String(move.cost) : "";
      node.classList.toggle("is-zone", aim?.area.includes(cell) || false);
      node.classList.toggle("is-target", cell === target || dest.has(cell));
    }
    // A nearer figure may cover a name plate behind it. Move only the
    // obscured plate to the freer side, leaving hit targets on their cells.
    const centres = scene.tokens.map(t => ({ ...grid.center(t), id:t.id }));
    const leftmost = Math.min(...centres.map(p => p.left));
    for (const p of centres) {
      const node = tokens.get(p.id);
      node.classList.toggle("is-selected", actor?.id === p.id);
      const behind = !flat && centres.some(q => p.top > q.top && p.top-q.top < 104 && Math.abs(q.left-p.left) < 50);
      node.classList.toggle("is-crowded", behind && actor?.id !== p.id);
      node.classList.toggle("is-aimed", !!aim?.affected.some(t => t.id === p.id));
      const front = !flat && centres.some(q => q.top > p.top && q.top-p.top < 149 && Math.abs(q.left-p.left) < 52);
      const left = centres.some(q => q.top >= p.top-45 && q.top-p.top < 135 &&
        q.left < p.left-12 && q.left > p.left-152);
      node.dataset.plate = front ? (left || p.left < 145 || p.left === leftmost ? "right" : "left") : "";
    }
    for (const prop of plane.querySelectorAll(".tac-prop")) {
      const cell = grid.cells.get(prop.previousElementSibling.dataset.cell);
      prop.classList.toggle("is-faded", !!cell && scene.tokens.some(t => {
        const p = grid.center(t);
        return Math.abs(p.left - cell.left) < 70 && cell.top >= p.top && cell.top - p.top < 100;
      }));
    }
    if (route) {
      let last = grid.cells.get(actor.at);
      let spent = 0;
      const costs = new Map();
      for (const step of route.path) {
        const extra = grid.square(step, actor.size).some(c => c?.kind === "difficult" || c?.web);
        spent += extra ? 2 : 1;
        const over = actor.remaining != null && spent > actor.remaining;
        layer.append(line(last, step, "tac-trace" + (over ? " is-blocked" : "")));
        if (route.path.length <= 12 || extra || step === target) {
          costs.get(step)?.remove();
          const marker = el("i", { class: "tac-step" + (over ? " is-over" : extra ? " is-difficult" : ""),
            "aria-hidden": "true", style: point(step) }, spent);
          costs.set(step, marker);
        }
        last = step;
      }
      layer.append(...costs.values());
    } else if (aim?.length) layer.append(line(aim.a, aim.b, "tac-trace" + (aim.blocked ? " is-blocked" : "")));
    readout.textContent = target ? describe(target) : actor ? actor.at + " · " + actor.name : "点选格子";
    resize(focus);
  }

  function play(aim, source, cue, roll) {
    effects.play(grid, aim, source, cue, roll, flat);
  }
  function destroy() {
    observer.disconnect();
    effects.audio.close();
    stroke = drag = null;
    reducedMotion.removeEventListener?.("change", stopAllWalks);
    document.removeEventListener("visibilitychange", stopAllWalks);
    stopAllWalks();
  }
  return { update, preview, play, setDrawing, focus: () => changeZoom("focus"), destroy };
}
