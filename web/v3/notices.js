import { requestJson } from "./js/api.js";
import { el, glyph, iconAction, sheet } from "./ui.js";

const source = (item) => item.scope === "project" ? "幕间项目公告 · 官方" : "本站公告";
const key = (item) => item.scope + ":" + item.id;
const time = new Intl.DateTimeFormat("zh-CN", { dateStyle: "medium", timeStyle: "short" });
const format = (seconds) => time.format(seconds * 1000);
const guestKey = "loreport:notice-reads";
// Keep dismissals through lobby/room navigation in this tab, separately from receipts.
let lastAudience;
let reminded = new Set();

function guestReads() {
  try {
    return new Set(JSON.parse(localStorage.getItem(guestKey) || "[]"));
  } catch {
    return new Set();
  }
}

export function mountNotices({ nav, user, current, view, onAuthInvalid }) {
  const controller = new AbortController();
  const { signal } = controller;
  const active = () => !signal.aborted && current();
  const read = user ? new Set() : guestReads();
  if (lastAudience !== user?.id) {
    lastAudience = user?.id;
    reminded.clear();
  }
  const pending = new Set();
  let items = [];
  let panel;
  let loading = false;
  let error = "";
  let tip;
  let timer;
  let expiryTimer;
  const inboxUrl = user ? "/api/notices?expectedUserId=" + encodeURIComponent(user.id) : "/api/notices";
  const button = iconAction("公告", "bell", () => open());
  button.classList.add("notice-key");
  button.setAttribute("aria-haspopup", "dialog");
  if (view !== "table") nav.prepend(button);

  function hideTip() {
    clearTimeout(timer);
    tip?.remove();
    tip = null;
  }

  function remind(unread) {
    const label = (item) => source(item) + (unread.length > 1 ? " · 共 " + unread.length + " 条未读" : "");
    if (tip) {
      const shown = unread.find((item) => key(item) === tip.dataset.key);
      if (shown) tip.querySelector("span").textContent = label(shown);
      else hideTip();
    }
    if (tip || document.hidden || panel?.dialog.open) return;
    const next = unread.find((item) => !reminded.has(key(item)));
    if (!next) return;
    // One prompt per batch. Closing it never acknowledges an announcement.
    reminded = new Set(unread.map(key));
    const show = el("button", { type: "button", "data-notice-open": true, onClick: () => open(next) },
      el("span", null, label(next)),
      el("strong", null, next.title));
    tip = el("aside", { class: "notice-tip", dataset: { key: key(next) }, "aria-label": "新公告", "aria-live": "polite" },
      show, iconAction("收起公告提醒", "close", hideTip));
    document.body.append(tip);
    function expire() {
      if (tip?.matches(":hover, :focus-within")) timer = setTimeout(expire, 1500);
      else hideTip();
    }
    timer = setTimeout(expire, view === "table" ? 6500 : 12000);
  }

  async function markRead(item) {
    const id = key(item);
    if (!active() || pending.has(id)) return;
    pending.add(id);
    const row = panel.rows.get(id);
    row.message.textContent = "";
    if (row.done === document.activeElement) row.summary.focus({ preventScroll: true });
    row.done.disabled = true;
    try {
      if (user) {
        await requestJson("/api/notices/read", {
          method: "POST", signal, body: { scope: item.scope, id: item.id, expectedUserId: user.id },
        });
        if (!active()) return;
      } else {
        const saved = guestReads();
        saved.add(id);
        try {
          localStorage.setItem(guestKey, JSON.stringify([...saved].slice(-200)));
        } catch {
          // Private browsing can restrict storage. Keep this view's acknowledgement.
        }
      }
      read.add(id);
      if (row.details.isConnected) {
        row.details.open = false;
        if (row.summary === document.activeElement) row.summary.scrollIntoView({ block: "nearest" });
      }
      update();
    } catch (err) {
      if (!active()) return;
      if (err.status === 401) onAuthInvalid?.();
      else row.message.textContent = "未能保存已读状态，请重试。";
    } finally {
      pending.delete(id);
      const latest = panel?.rows.get(id);
      if (active() && latest) latest.done.disabled = false;
    }
  }

  function makeRow(item) {
    const flag = el("span", { class: "notice-unread" }, "未读");
    const summary = el("summary", null,
      el("span", { class: "notice-meta" },
        el("span", { class: "notice-source" }, source(item)), flag, format(item.createdAt)),
      el("strong", null, item.title), glyph("down", 17));
    const done = el("button", { type: "button", class: "quiet", "data-notice-read": true,
      onClick: () => markRead(item), disabled: pending.has(key(item)) }, glyph("tick", 16), "我已读完");
    const message = el("p", { role: "alert", class: "form-error" });
    const details = el("details", { dataset: { scope: item.scope, id: item.id } },
      summary, el("p", { class: "notice-body" }, item.body),
      item.expiresAt ? el("small", null, format(item.expiresAt) + " 失效") : null,
      message, done);
    return { details, summary, flag, done, message };
  }

  function update() {
    if (!active()) return;
    // Expiry is independent of successful polling, including while reading offline.
    clearTimeout(expiryTimer);
    const now = Date.now();
    items = items.filter((item) => !item.expiresAt || item.expiresAt * 1000 > now);
    const next = Math.min(...items.map((item) => item.expiresAt * 1000 || Infinity));
    if (Number.isFinite(next)) expiryTimer = setTimeout(update, Math.min(next - now, 2147483647));
    const unread = items.filter((item) => !read.has(key(item)));
    nav.toggleAttribute("data-notice-unread", !!unread.length);
    button.title = unread.length ? "公告 · " + unread.length + " 条未读" : "公告";
    if (!panel?.dialog.open) {
      remind(unread);
      return;
    }
    const { rows, list, status, retry } = panel;
    status.textContent = error || (items.length ? (unread.length ? unread.length + " 条未读" : "全部已读")
      : loading ? "正在读取公告…" : "暂无公告。");
    retry.hidden = !error;
    const keys = new Set(items.map(key));
    for (const [id, row] of rows) {
      if (!keys.has(id)) {
        row.details.remove();
        rows.delete(id);
      }
    }
    // Keep expanded text, keyboard focus and scroll position on background refresh.
    items.forEach((item, index) => {
      const id = key(item);
      if (!rows.has(id)) rows.set(id, makeRow(item));
      const row = rows.get(id);
      row.flag.hidden = row.done.hidden = read.has(id);
      if (list.children[index] !== row.details) list.insertBefore(row.details, list.children[index] || null);
    });
  }

  async function refresh() {
    if (!active() || loading || document.hidden) return;
    loading = true;
    error = "";
    try {
      const data = await requestJson(inboxUrl, { cache: "no-store", signal });
      if (!active()) return;
      if (!Array.isArray(data.items)) throw new Error("公告列表不可用");
      items = data.items;
      const saved = user ? null : guestReads();
      for (const item of items) {
        if (user ? item.read : saved.has(key(item))) read.add(key(item));
      }
    } catch (err) {
      if (!active()) return;
      if (user && err.status === 401) {
        items = [];
        return onAuthInvalid?.();
      }
      error = "暂时无法更新公告。";
    } finally {
      loading = false;
      if (active()) update();
    }
  }

  function open(target) {
    if (!active()) return;
    if (tip?.contains(document.activeElement)) {
      (view === "table" ? nav.querySelector(".avatar") : button)?.focus({ preventScroll: true });
    }
    hideTip();
    if (!panel?.dialog.open) {
      const { dialog, area } = sheet("公告", "notice-sheet");
      const list = el("div", { class: "notice-list" });
      const status = el("span", { role: "status" });
      const retry = el("button", { type: "button", class: "quiet", onClick: refresh }, "重试");
      area.append(el("div", { class: "notice-status" }, status, retry), list);
      panel = { dialog, status, retry, list, rows: new Map() };
      dialog.addEventListener("close", () => {
        if (panel?.dialog === dialog) panel = null;
      }, { once: true });
      dialog.showModal();
    }
    refresh();
    update();
    const row = target && panel.rows.get(key(target));
    if (row) {
      row.details.open = true;
      row.summary.focus();
      row.summary.scrollIntoView({ block: "start" });
    }
  }

  const poll = setInterval(refresh, 60000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) {
      update();
      refresh();
    }
  }, { signal });
  refresh();
  return {
    open,
    dispose() {
      controller.abort();
      clearInterval(poll);
      clearTimeout(expiryTimer);
      hideTip();
      button.remove();
      nav.removeAttribute("data-notice-unread");
      panel?.dialog.close();
      panel?.dialog.remove();
      panel = null;
    },
  };
}
