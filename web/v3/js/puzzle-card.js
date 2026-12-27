import { el, uid } from "./dom.js";
import { hasPerm, isRoomWritable } from "./contract.js";
import { compass, puzzleControls } from "./puzzle-controls.js";

const kinds = new Map([
  ["dials", "转盘机关"], ["switches", "拨杆机关"], ["sequence", "顺序机关"], ["riddle", "文字谜题"],
]);

// The server authorizes and validates cards. Never parse speech, quoted text
// or attachment metadata as controls. Old/unknown variants keep their prose.
function supported(p) {
  if (!p || !kinds.has(p.kind) || typeof p.title !== "string" || typeof p.prompt !== "string") return false;
  if (p.kind === "riddle") return true;
  if (!Array.isArray(p.items) || p.items.length < 3 || p.items.length > 8 ||
      p.items.some(x => typeof x !== "string")) return false;
  if (p.kind === "sequence") return true;
  if (!Array.isArray(p.start)) return false;
  if (p.kind === "switches") return p.start.length === p.items.length && p.start.every(x => typeof x === "boolean");
  return p.start.length >= 2 && p.start.length <= 5 &&
    p.start.every(n => Number.isInteger(n) && n >= 0 && n < p.items.length);
}

export function draftPuzzle(puzzle) {
  if (!supported(puzzle)) return null;
  const include = el("input", { type: "checkbox", checked: true });
  const node = el("div", { class: "puz-draft" },
    el("label", null, include, "随正文发布 · " + kinds.get(puzzle.kind) + "「" + puzzle.title + "」"),
    el("p", null, puzzle.prompt),
    puzzle.items && el("p", null, "选项　" + puzzle.items.join(" / ")),
    puzzle.hint && el("p", null, "提示　" + puzzle.hint));
  return { node, include };
}

function readOnlyReason(view) {
  if (!isRoomWritable(view)) return "战役只读";
  if (view.me?.kind !== "human" || view.me.role === "observer") return "旁观席仅可查看";
  if (view.settings?.frozen) return "主持已暂停 AI";
  if (view.game?.mode === "combat") return "战斗结束后可继续解谜";
  return "";
}

function panel(event, act) {
  const p = event.puzzle;
  const finished = p.status !== "open";
  const title = el("strong", null, p.title);
  const label = p.status === "solved" ? p.solver + " 已解开" : finished ? "已撤下" : kinds.get(p.kind);
  const top = el("div", { class: "puz-head" }, compass(),
    el("div", { class: "puz-name" }, el("span", { class: "puz-type" }, label), title));
  const node = el("section", {
    class: "puz-card", "aria-label": kinds.get(p.kind) + " · " + p.title,
    dataset: { puzzle: p.kind, state: p.status }, tabindex: "-1",
  }, top);
  if (finished) return { node, update() {}, dispose() { node.remove(); } };

  let busy = false, done = false, disposed = false, reason = "", retry = null;
  const message = el("p", { class: "puz-feedback", role: "status", "aria-live": "polite" });
  const tip = el("p", { class: "puz-hint", hidden: true }, p.hint);
  const hint = el("button", {
    type: "button", class: "puz-mini", hidden: !p.hint, "aria-expanded": "false",
    onClick() {
      tip.hidden = !tip.hidden;
      hint.setAttribute("aria-expanded", String(!tip.hidden));
      hint.textContent = tip.hidden ? "查看提示" : "隐藏提示";
    },
  }, "查看提示");
  const reset = el("button", { type: "button", class: "puz-mini", onClick() {
    controls.reset(); changed();
  } }, "重置");
  const check = el("button", { type: "button", class: "puz-try", onClick: () => send("puzzle.try") });
  const close = el("button", {
    type: "button", class: "puz-mini puz-end", hidden: true, onClick() {
      if (retry?.op === "puzzle.close" ||
          window.confirm("撤下「" + p.title + "」？全桌将无法再作答，原发言仍会保留。")) send("puzzle.close");
    },
  }, "撤下");
  const controls = puzzleControls(p, changed, () => send("puzzle.try"));
  const board = el("fieldset", { class: "puz-board", "aria-label": p.title }, controls.node);
  const policy = el("span", { class: "puz-policy" });
  const body = el("div", { class: "puz-body" },
    el("p", { class: "puz-prompt" }, p.prompt), board, tip,
    el("div", { class: "puz-actions" }, hint, reset, check),
    message, el("div", { class: "puz-foot" }, policy, close));
  const fold = el("button", {
    type: "button", class: "puz-fold", "aria-expanded": "true", onClick: () => expand(body.hidden),
  }, "收起");
  top.append(fold);
  node.append(body);

  function expand(show) {
    body.hidden = !show;
    fold.textContent = show ? "收起" : "展开";
    fold.setAttribute("aria-expanded", String(show));
  }
  function refresh() {
    const withdrawing = retry?.op === "puzzle.close";
    const locked = disposed || busy || done || Boolean(reason);
    board.disabled = reset.disabled = locked || Boolean(retry);
    check.disabled = locked || withdrawing || (!retry && controls.read() === null);
    check.textContent = done ? "已完成" : retry?.op === "puzzle.try" ? (busy ? "核对中…" : "重试上次提交") :
      p.kind === "riddle" ? "提交答案" : "尝试解锁";
    close.disabled = disposed || busy || done || retry?.op === "puzzle.try";
    close.textContent = withdrawing ? (busy ? "撤下中…" : "重试撤下") : "撤下";
    policy.textContent = reason || "答对会在场内通报，答案仅供核对。";
  }
  function feedback(text, state) {
    message.textContent = text;
    message.dataset.tone = state;
  }
  function changed() {
    if (retry || busy) return;
    const tooLong = p.kind === "riddle" && Array.from(controls.node.value.trim()).length > 48;
    feedback(tooLong ? "谜底最多 48 个字。" : "", tooLong ? "miss" : "");
    refresh();
  }
  async function send(op) {
    if (disposed || busy || done || !node.isConnected || (retry && retry.op !== op)) return;
    if (op === "puzzle.close" ? close.hidden : reason) return;
    if (!retry) {
      const data = { event: event.id, version: event.version };
      if (op === "puzzle.try") {
        data.answer = controls.read();
        if (data.answer === null) return;
      }
      retry = { id: uid("puzzle"), op, data };
    }
    const request = retry;
    busy = true;
    refresh();
    try {
      const result = await act(request.op, request.data, request.id);
      if (disposed) return;
      retry = null;
      if (result?.solved === false) {
        feedback(p.kind === "riddle" ? "还没猜中，再想想。" : "机关没有打开，换个组合试试。", "miss");
      } else if (result?.solved || result?.closed) {
        done = true;
        feedback(result.closed ? "已撤下。" : "机关已解开。", "ok");
      } else {
        feedback("请查看最新的机关状态。", "miss");
      }
    } catch (error) {
      if (disposed) return;
      // A dropped response may hide a committed operation. Reuse its exact ID.
      if (error.status >= 400 && error.status < 500) retry = null;
      feedback(retry ? "连接中断，重试可核对上次提交。" : error.message || "未能验证，请刷新。", "miss");
    } finally {
      busy = false;
      if (!disposed) refresh();
    }
  }

  if (p.kind !== "riddle") controls.reset();
  return {
    node, expand,
    update(view) {
      reason = readOnlyReason(view);
      close.hidden = !isRoomWritable(view) || view.me.role === "observer" ||
        !(hasPerm(view, "chat") || view.me.owner === view.owner);
      refresh();
    },
    dispose() { disposed = true; retry = null; node.remove(); },
  };
}

// Preserve the actual input elements (including in-progress IME composition)
// across polls. The deck belongs to a single room mount, never browser storage.
export function createPuzzleDeck(act, reveal) {
  const cards = new Map();
  let seat = "", indexKey = "";
  const index = el("select", { class: "puz-index", hidden: true, "aria-label": "跳到待解机关",
    onChange() {
      const id = index.value;
      index.value = "";
      const card = cards.get(id);
      if (!card) return;
      reveal();
      card.expand?.(true);
      card.node.focus({ preventScroll: true });
      card.node.scrollIntoView({ block: "center" });
    },
  });
  function clear() {
    for (const card of cards.values()) card.dispose();
    cards.clear();
    index.replaceChildren();
    indexKey = "";
  }
  function sync(view, rendered, channel) {
    const owner = JSON.stringify([view.id, view.me?.id, view.me?.role, view.accessRevision]);
    if (owner !== seat) { clear(); seat = owner; }
    const keep = new Set(), pending = [];
    for (const ev of view.events || []) {
      if (!ev.puzzle || ev.hidden || ev.knowers || ev.channel !== "ic" || ev.kind !== "ai" ||
          !Number.isInteger(ev.id) || !supported(ev.puzzle)) continue;
      const key = String(ev.id), p = ev.puzzle;
      const target = channel === "ic" && rendered.get(key)?.node;
      keep.add(key);
      if (p.status === "open") pending.push([key, p.title]);
      let card = cards.get(key);
      const signature = JSON.stringify([ev.version, p]);
      if (card && card.signature !== signature) {
        card.dispose(); cards.delete(key); card = null;
      }
      if (!target) continue;
      if (!card) {
        card = { ...panel(ev, act), signature };
        cards.set(key, card);
      }
      card.update(view);
      if (card.node.parentNode !== target) target.append(card.node);
    }
    for (const [id, card] of cards) {
      if (!keep.has(id)) { card.dispose(); cards.delete(id); }
    }
    const fingerprint = JSON.stringify(pending);
    if (indexKey !== fingerprint) {
      indexKey = fingerprint;
      index.replaceChildren(el("option", { value: "" }, "待解机关 · " + pending.length),
        ...pending.map(([id, title]) => el("option", { value: id }, title)));
    }
    index.hidden = channel !== "ic" || pending.length === 0;
  }
  return { index, sync, clear };
}
