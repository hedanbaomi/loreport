import { battleAudio } from "./tactical-sound.js";
import { el } from "./dom.js";
import { castGeometry } from "./tactical-cues.js";
import { paintCast } from "./tactical-paint.js";

/** A single transparent viewport for short-lived cues. Never allocate a
 * 36×36 board-sized texture, tick an idle board or keep a private snapshot. */
export function battlefieldEffects(field, plane, reduced) {
  const canvas = el("canvas", { class: "tac-visuals", "aria-hidden": "true" });
  const active = new Set();
  const audio = battleAudio();
  let frame, ctx;
  function drop(item) {
    active.delete(item);
    item.label?.remove();
    item.silence?.();
  }
  function clear() {
    for (const item of active) drop(item);
    if (frame) cancelAnimationFrame(frame);
    frame = null;
    if (canvas.isConnected) {
      canvas.remove();
      canvas.width = canvas.height = 1;
    }
  }
  function render() {
    frame = null;
    if (document.hidden || reduced.matches || !field.isConnected) return clear();
    const now = performance.now();
    const rect = field.getBoundingClientRect(), bounds = plane.getBoundingClientRect();
    const w = rect.width, h = rect.height;
    if (!w || !h || !plane.offsetWidth) return clear();
    const scale = bounds.width / plane.offsetWidth;
    const x = bounds.left - rect.left, y = bounds.top - rect.top;
    const dpr = Math.min(devicePixelRatio || 1, 2, Math.sqrt(1800000/(w*h)));
    if (ctx && canvas.isConnected) {
      if (canvas.width !== Math.round(w*dpr)) canvas.width = Math.round(w*dpr);
      if (canvas.height !== Math.round(h*dpr)) canvas.height = Math.round(h*dpr);
      ctx.resetTransform();
      ctx.clearRect(0,0,canvas.width,canvas.height);
      ctx.setTransform(dpr*scale,0,0,dpr*scale,dpr*x,dpr*y);
    }
    for (const item of active) {
      const { s, start, label } = item;
      const t = now-start;
      if (t >= s.duration) { drop(item); continue; }
      if (ctx) paintCast(ctx, s, t);
      if (label) {
        // The die is labelled so it can never be mistaken for HP loss.
        const wait = s.style === "check" ? 0 : 270;
        const p = Math.max(0,(t-s.impact-wait)/(1060-wait));
        const left = x + s.destination.x*scale;
        const rise = s.style === "fire" ? Math.min(140, scale*122) : 34;
        const top = Math.max(34, y + s.destination.y*scale - (rise + 36*p));
        label.style.transform = "translate(" + left + "px," + top + "px) translate(-50%,-100%)";
        label.style.opacity = Math.max(0,Math.min(1, p*7, (1-p)*5));
        const stage = t < s.impact ? "cast" : t < s.impact+500 ? "impact" : "fade";
        if (label.dataset.stage !== stage) label.dataset.stage = stage;
      }
    }
    if (active.size) frame = requestAnimationFrame(render);
    else clear();
  }
  function add(s, item) {
    if (reduced.matches || document.hidden || !field.isConnected) return;
    if (active.size >= 5) drop(active.values().next().value);
    if (s.style !== "check") {
      ctx ||= canvas.getContext("2d");
      if (ctx && !canvas.isConnected) field.append(canvas);
    }
    if (item.label) field.append(item.label);
    let silence;
    try { silence = audio.play(s); } catch { /* Muted contexts still show the action. */ }
    active.add({ s, start: performance.now(), silence, ...item });
    if (!frame) frame = requestAnimationFrame(render);
  }
  function play(grid, aim, actor, cue, roll, flat) {
    if (!aim || !actor || !roll || !cue || cue.roll !== roll.id) return;
    const s = castGeometry(grid, aim, actor, cue, roll, flat);
    const label = el("div", { class:"tac-fx", "data-fx":cue.mode, "data-look":s.style,
      "aria-hidden":"true" }, s.missed ? "未命中 · 骰 " : "骰 ", el("strong", null, roll.total));
    add(s, { label, roll:roll.id });
  }
  function jump(grid, before, token, flat) {
    const size = Math.min(2.15, 1+.46*(token.size-1))*(flat ? .62 : 1);
    const position = t => {
      const p = grid.center(t);
      return { x:p.left, y:p.top - (flat ? 18 : 50)*size };
    };
    add({ style:"teleport", appearance:token.motion.appearance, size, hand:position(before),
      destination:position(token), duration:1080, area:[], impact:330 }, { motion:token.motion.id });
  }
  function reconcile(scene) {
    if (!active.size) return;
    for (const item of active) {
      const present = item.roll ? scene.effects?.some(e => e.roll === item.roll) :
        scene.tokens.some(t => t.motion?.id === item.motion);
      if (!present) drop(item);
    }
    // Clear obsolete geometry synchronously, even in a throttled tab.
    if (!active.size) clear();
    else if (ctx) {
      ctx.resetTransform();
      ctx.clearRect(0,0,canvas.width,canvas.height);
    }
  }
  return { play, jump, reconcile, clear, audio };
}
