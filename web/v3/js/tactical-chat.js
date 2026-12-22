/** Floating in-character chat. The live timeline stays owned by the main table. */
import { el, toast } from "./dom.js";
import { glyph } from "../ui.js";
import { hasPerm, isRoomWritable } from "./contract.js";

const clamp = (value, max) => Math.max(0, Math.min(value, max));
const gap = 8;

export function mountTacticalChat(body, panel, stage, act, placement) {
  const grip = el("div", {
    class: "battle-chat-grip", tabIndex: 0, role: "group",
    "aria-label": "移动聊天窗，方向键移动，Home 键复位", title: "拖动聊天窗，双击复位",
    "data-testid": "battle-chat-grip",
  }, el("span", { class: "battle-chat-handle", "aria-hidden": "true" }),
  glyph("bubble", 17), el("span", { class: "battle-chat-label" }, "场内聊天"));
  const badge = el("span", { class: "battle-chat-count", hidden: true, "aria-live": "polite" });
  const toggle = el("button", { type: "button", class: "battle-chat-toggle", "data-testid": "battle-chat-toggle" });
  const proxy = el("button", { type: "button", class: "battle-chat-proxy", hidden: true });
  const header = el("div", { class: "battle-chat-head" }, grip, badge, proxy, toggle);
  const content = el("div", { class: "battle-chat-content" });
  const root = el("section", { class: "battle-chat", "aria-label": "战棋场内聊天",
    "data-testid": "battle-chat" }, header, content);
  body.append(root);
  const restore = stage.mountBattleChat(content);
  const viewport = window.visualViewport;
  let view, drag, x = 0, y = 0, seen = null, busy = false;
  const compact = () => content.hidden;
  const small = window.matchMedia("(max-width: 960px), (max-height: 560px)");
  let targeting = false;
  // An explicit placement or toggle takes priority over temporary auto-folding.
  const shouldFold = () => placement.minimized ?? (small.matches && targeting && placement.x == null);

  function place(left, top) {
    const bounds = body.getBoundingClientRect();
    const start = Math.max(0, (viewport?.offsetTop || 0) - bounds.top);
    const visibleBottom = viewport ? viewport.offsetTop + viewport.height : window.innerHeight;
    // Account for a panned visual viewport when a phone keyboard is open.
    const bottom = Math.max(0, Math.min(bounds.bottom, visibleBottom) - bounds.top - start - 2 * gap);
    root.style.maxHeight = bottom + "px";
    const width = Math.max(0, body.clientWidth - root.offsetWidth - 2 * gap);
    const height = Math.max(0, bottom - root.offsetHeight);
    if (left !== undefined) {
      placement.x = width ? clamp(left - gap, width) / width : 0;
      placement.y = height ? clamp(top - gap - start, height) / height : 1;
    }
    const controls = panel.getBoundingClientRect();
    // In portrait the action tray sits under the map. Leave it accessible by default.
    const trayTop = controls.width > bounds.width * 0.85
      ? controls.top - bounds.top - root.offsetHeight - 2 * gap : height;
    x = gap + Math.round((placement.x ?? 0) * width);
    y = gap + start + Math.round(placement.y == null ? clamp(trayTop - start, height) : placement.y * height);
    root.style.transform = "translate(" + x + "px," + y + "px)";
  }
  const reposition = () => place();
  const observer = new ResizeObserver(reposition);
  for (const area of [root, body, panel]) observer.observe(area);
  viewport?.addEventListener("resize", reposition);
  viewport?.addEventListener("scroll", reposition);
  grip.addEventListener("pointerdown", event => {
    if (drag || event.button !== 0 || !event.isPrimary) return;
    event.preventDefault();
    grip.setPointerCapture(event.pointerId);
    drag = { id: event.pointerId, dx: event.clientX - x, dy: event.clientY - y };
    root.classList.add("dragging");
  });
  grip.addEventListener("pointermove", event => {
    if (event.pointerId === drag?.id) place(event.clientX - drag.dx, event.clientY - drag.dy);
  });
  function finishDrag(event) {
    if (event.pointerId !== drag?.id) return;
    drag = null;
    root.classList.remove("dragging");
  }
  for (const name of ["pointerup", "pointercancel", "lostpointercapture"]) grip.addEventListener(name, finishDrag);
  function reset() {
    delete placement.x;
    delete placement.y;
    fitMode();
    place();
  }
  grip.addEventListener("dblclick", reset);
  grip.addEventListener("keydown", event => {
    const step = event.shiftKey ? 48 : 16;
    const offset = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[event.key];
    if (event.key === "Home") reset();
    else if (offset) place(x + offset[0], y + offset[1]);
    else return;
    event.preventDefault();
  });

  function display() {
    content.hidden = shouldFold();
    root.classList.toggle("minimized", compact());
    toggle.textContent = compact() ? "展开" : "−";
    toggle.title = compact() ? "展开聊天" : "最小化聊天";
    toggle.setAttribute("aria-label", toggle.title);
    toggle.setAttribute("aria-expanded", String(!compact()));
    if (!compact()) {
      badge.hidden = true;
      stage.scrollToBottom();
      stage.checkMentions();
    }
    place();
  }
  toggle.addEventListener("click", () => {
    placement.minimized = !compact();
    display();
    update(view);
  });
  display();

  function fitMode() {
    if (compact() === shouldFold()) return;
    display();
    if (view) update(view);
  }
  small.addEventListener("change", fitMode);

  function proxyChoice() {
    const game = view.game;
    if (!hasPerm(view, "combat") || !isRoomWritable(view) || game.mode !== "combat") return null;
    if (game.proxy) return game.proxy.seat === view.me.id ? { id: null, label: "退出代演" } : null;
    const unit = game.initiative.find(u => u.id === game.current);
    if (!unit || unit.hidden || unit.controller || unit.seat || game.ended || game.reaction) return null;
    if (view.seats.some(s => s.id === unit.id) ||
        game.cards?.some(c => !c.npc && (c.id === unit.card || c.id === unit.id))) return null;
    return { id: unit.id, label: "代演 " + unit.name };
  }
  proxy.addEventListener("click", async () => {
    const choice = proxyChoice();
    if (busy || !choice) return;
    busy = content.inert = proxy.disabled = true;
    try {
      await act("game.proxy", { id: choice.id });
    } catch (error) {
      toast(error.message || "切换代演失败", "error");
    } finally {
      busy = content.inert = proxy.disabled = false;
    }
  });
  function update(next) {
    view = next;
    const option = proxyChoice();
    proxy.hidden = compact() || !option;
    if (option) proxy.textContent = proxy.title = option.label;
    let count = 0, latest = seen ?? 0;
    for (const e of view.events || []) {
      if (e.channel !== "ic" || e.hidden || typeof e.id !== "number") continue;
      latest = Math.max(latest, e.id);
      if (seen !== null && e.id > seen && e.seat !== view.me.id) count++;
    }
    if (!compact() || seen === null) seen = latest;
    badge.hidden = !compact() || !count;
    badge.textContent = count > 99 ? "99+" : String(count);
  }
  return {
    update,
    setMode(mode) {
      targeting = mode !== "inspect";
      fitMode();
    },
    destroy() {
      small.removeEventListener("change", fitMode);
      observer.disconnect();
      viewport?.removeEventListener("resize", reposition);
      viewport?.removeEventListener("scroll", reposition);
      restore();
      root.remove();
    },
  };
}
