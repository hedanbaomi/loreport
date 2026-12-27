/*! Native adaptation of SOLO controls, graphics and switch styles.
 * Source paths are recorded in the repository at web/v3/media/puzzle-controls-license.md.
 *
 * MIT License
 *
 * Copyright (c) 2026 XiaoDuoYa (https://heyxiaoduo.xyz) and SOLO contributors
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */
import { el } from "./dom.js";

const clamp = (x, min, max) => Math.min(max, Math.max(min, Number(x) || 0));
const ratio = (v, max) => clamp(Number(v) / (Number(max) || 1), 0, 1);

// Keep engraved marks identical after each turn of a wheel.
function repeat(n, sample, seed = 1) {
  n = Math.floor(clamp(n, 0, 16000));
  let state = seed | 0;
  const random = () => (state = (Math.imul(state, 1664525) + 1013904223) >>> 0) / 4294967296;
  return Array.from({ length: n }, (_, i) => sample(i, i / Math.max(n - 1, 1), random));
}

function svg(tag, attrs, ...children) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  node.append(...children);
  return node;
}

export function compass() {
  return svg("svg", { viewBox: "0 0 48 48", class: "puz-compass", "aria-hidden": "true" },
    svg("circle", { cx: 24, cy: 24, r: 17, fill: "none", stroke: "currentColor" }),
    ...repeat(8, i => svg("path", {
      d: i % 2 ? "M24 9 26 22 22 22Z" : "M24 1 28 23 20 23Z",
      fill: "currentColor", transform: "rotate(" + i * 45 + " 24 24)",
    })),
    svg("circle", { cx: 24, cy: 24, r: 4, fill: "var(--puz-ink)", stroke: "currentColor" }),
  );
}

function progressRing() {
  const circle = { cx: 28, cy: 28, r: 24, fill: "none", "stroke-width": 5 };
  const arc = svg("circle", { ...circle, pathLength: 100, stroke: "currentColor", transform: "rotate(-90 28 28)" });
  const node = svg("svg", { viewBox: "0 0 56 56", class: "puz-progress", "aria-hidden": "true" },
    svg("circle", { ...circle, stroke: "currentColor", opacity: 0.25 }), arc);
  return { node, set(value, max) { arc.setAttribute("stroke-dasharray", 100 * ratio(value, max) + " 100"); } };
}

function riddle(changed, submit) {
  const input = el("input", {
    class: "puz-word", type: "text", maxLength: 96, "aria-label": "谜底", placeholder: "写下你的答案",
    autoComplete: "off", spellcheck: "false", onInput: changed,
    onKeyDown(e) {
      if (e.key === "Enter" && !e.isComposing && e.keyCode !== 229) {
        e.preventDefault();
        if (input.value.trim()) submit();
      }
    },
  });
  return {
    node: input,
    read: () => Array.from(input.value.trim()).length <= 48 ? input.value.trim() || null : null,
    reset() { input.value = ""; input.focus(); },
  };
}

function sequence(puzzle, changed) {
  const order = [];
  const ring = progressRing();
  const count = el("span", { "aria-live": "polite" });
  const back = el("button", { type: "button", class: "puz-mini", onClick() { order.pop(); update(); } }, "撤销一步");
  const row = el("div", { class: "puz-seq-line" }, ring.node, count, back);
  const pieces = puzzle.items.map((title, index) => {
    const rank = el("span", { class: "puz-rank", "aria-hidden": "true" });
    const button = el("button", {
      type: "button", class: "puz-chip", onClick() {
        const i = order.indexOf(index);
        if (i >= 0) order.splice(i, 1);
        else order.push(index);
        update();
      },
    }, rank, el("span", null, title));
    return { button, rank, title };
  });
  function update() {
    ring.set(order.length, pieces.length);
    count.textContent = order.length ? order.map(i => pieces[i].title).join(" → ") : "依次按下铭牌，再按一次可取回";
    back.disabled = !order.length;
    pieces.forEach(({ button, rank, title }, i) => {
      const n = order.indexOf(i) + 1;
      rank.textContent = n || "◇";
      button.setAttribute("aria-pressed", String(n > 0));
      button.setAttribute("aria-label", n ? title + "，第 " + n + " 位，点击取回" : title);
    });
    changed();
  }
  const node = el("div", null, el("div", { class: "puz-chips" }, pieces.map(p => p.button)), row);
  return {
    node, read: () => order.length === pieces.length ? order.slice() : null,
    reset() { order.length = 0; update(); },
  };
}

function switches(puzzle, changed) {
  const rack = el("div", { class: "puz-rack" });
  const levers = puzzle.items.map((label, i) => {
    const input = el("input", {
      type: "checkbox", role: "switch", "aria-label": label, onChange() {
        if (puzzle.linked) {
          for (const next of [levers[i - 1], levers[i + 1]]) {
            if (next) next.input.checked = !next.input.checked;
          }
        }
        update();
      },
    });
    const state = el("span", { class: "puz-lamp", "aria-hidden": "true" });
    rack.append(el("label", { class: "puz-lever" }, state, input, el("span", null, label)));
    return { input, state };
  });
  function update() {
    for (const { input, state } of levers) state.textContent = input.checked ? "开" : "关";
    changed();
  }
  const description = puzzle.linked ? "拨动一根会同时反转左右相邻的拨杆。" : "各拨杆独立控制，亮起表示开。";
  return {
    node: el("div", null, rack, el("p", { class: "puz-help" }, description)),
    read: () => levers.map(it => it.input.checked),
    reset() { levers.forEach((v, i) => { v.input.checked = puzzle.start[i]; }); update(); },
  };
}

function dialScale(steps) {
  const ticks = steps * 6;
  return svg("g", {},
    ...repeat(ticks, (i, _, random) => svg("path", {
      d: i % 6 ? "M50 5V9" : "M50 4V14", stroke: "currentColor",
      opacity: i % 6 ? .4 + random() * .45 : 1, "stroke-width": i % 6 ? 1.1 : 2,
      transform: "rotate(" + i * 360 / ticks + " 50 50)",
    })),
    svg("path", { d: "M46 16 50 5 54 16 50 21Z", fill: "currentColor" }),
  );
}

function dials(puzzle, changed) {
  const values = puzzle.start.slice();
  const { items } = puzzle;
  const row = el("div", { class: "puz-wheels" });
  const wheels = values.map((_, i) => {
    const label = "第 " + (i + 1) + " 枚转盘";
    const scale = dialScale(items.length);
    const dial = svg("svg", { viewBox: "0 0 100 100", class: "puz-dial-face", "aria-hidden": "true" }, scale);
    const current = el("span", { class: "puz-dial-label" });
    const face = el("button", {
      type: "button", class: "puz-dial", title: "点击转动，方向键可前后切换",
      onClick: () => turn(1),
      onKeyDown(e) {
        if (!["ArrowLeft", "ArrowRight", "ArrowDown", "ArrowUp"].includes(e.key)) return;
        e.preventDefault();
        turn(e.key === "ArrowLeft" || e.key === "ArrowDown" ? -1 : 1);
      },
    }, dial, current);
    const step = (dir, glyph) => el("button", {
      type: "button", class: "puz-step", "aria-label": label + (dir > 0 ? "下一格" : "上一格"),
      onClick: () => turn(dir),
    }, glyph);
    const holder = el("div", { class: "puz-wheel" }, face,
      el("div", { class: "puz-steps" }, step(-1, "‹"), step(1, "›")));
    row.append(holder);
    let angle = 0;
    function show() {
      const title = items[values[i]];
      current.textContent = title;
      face.dataset.size = title.length > 3 ? "long" : title.length > 1 ? "pair" : "single";
      face.setAttribute("aria-label", label + "，当前为" + title + "，点击转动");
      scale.style.transform = "rotate(" + angle * 360 / items.length + "deg)";
    }
    function turn(dir) {
      values[i] = (values[i] + dir + items.length) % items.length;
      angle += dir;
      show();
      changed();
    }
    return () => { values[i] = angle = puzzle.start[i]; show(); };
  });
  return {
    node: el("div", null, row, el("p", { class: "puz-help" }, "刻度顺序　" + items.join(" · "))),
    read: () => values.slice(),
    reset() { wheels.forEach(reset => reset()); changed(); },
  };
}

export function puzzleControls(puzzle, changed, submit) {
  if (puzzle.kind === "riddle") return riddle(changed, submit);
  if (puzzle.kind === "sequence") return sequence(puzzle, changed);
  if (puzzle.kind === "switches") return switches(puzzle, changed);
  return dials(puzzle, changed);
}
