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
let deploymentReminded = false;

function guestReads() {
  try {
    return new Set(JSON.parse(localStorage.getItem(guestKey) || "[]"));
  } catch {
    return new Set();
  }
}

export function mountNotices({ nav, page, user, current, view, onAuthInvalid }) {
  const controller = new AbortController();
  const { signal } = controller;
  const active = () => !signal.aborted && current();
  const read = user ? new Set() : guestReads();
  if (lastAudience !== user?.id) {
    lastAudience = user?.id;
    reminded.clear();
    deploymentReminded = false;
  }
  const pending = new Set();
  let items = [];
  let updateAvailable = false;
  let panel;
  let loading = false;
  let error = "";
  let tip;
  let timer;
  let expiryTimer;
  const inboxUrl = user ? "/api/notices?expectedUserId=" + encodeURIComponent(user.id) : "/api/notices";
  const reading = view === "notices";
  let filter = "all";
  const button = el("a", { class: "text-link notice-key", href: "#notices",
    "aria-current": reading ? "page" : null }, glyph("bell"), "公告");
  if (view !== "table") nav.prepend(button);

  function hideTip() {
    clearTimeout(timer);
    tip?.remove();
    tip = null;
  }

  function remind(unread) {
    const label = (item) => source(item) + (unread.length > 1 ? " · 共 " + unread.length + " 条未读" : "");
    const next = unread.find((item) => !reminded.has(key(item)));
    if (tip?.hasAttribute("data-deployment-tip")) {
      if (!updateAvailable || next) hideTip();
    } else if (tip) {
      const shown = unread.find((item) => key(item) === tip.dataset.key);
      if (shown) tip.querySelector("span").textContent = label(shown);
      else hideTip();
    }
    if (tip || document.hidden || panel?.dialog?.open) return;
    // A new public announcement always takes priority. A deployment change
    // can prompt only on the operator's main lobby, never in the game.
    if (next) {
      reminded = new Set(unread.map(key));
      const show = el("button", { type: "button", "data-notice-open": true, onClick: () => open(next) },
        el("span", null, label(next)), el("strong", null, next.title));
      tip = el("aside", { class: "notice-tip", dataset: { key: key(next) }, "aria-label": "新公告", "aria-live": "polite" },
        show, iconAction("收起公告提醒", "close", hideTip));
    } else {
      if (!updateAvailable || deploymentReminded || view !== "club" || location.hash) return;
      deploymentReminded = true;
      tip = el("aside", { class: "notice-tip", "data-deployment-tip": true, "aria-label": "部署提醒", "aria-live": "polite" },
        el("a", { href: "/admin", "data-notice-open": true },
          el("span", null, "部署版本有变化 · 仅你可见"),
          el("strong", null, "前往后台核对版本 →")),
        iconAction("收起部署提醒", "close", hideTip));
    }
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

  function reader(area, dialog = null) {
    const list = el("div", { class: "notice-list" });
    const status = el("span", { role: "status" });
    const retry = el("button", { type: "button", class: "quiet", hidden: true, onClick: refresh }, "重试");
    const toolbar = el("div", { class: "notice-status" }, status, retry);
    const result = { dialog, toolbar, status, retry, list, rows: new Map() };
    if (!reading) {
      toolbar.append(el("a", { class: "text-link", href: "#notices",
        ...(view === "table" ? { target: "_blank", rel: "noopener" } : {}) },
        "全部公告", glyph(view === "table" ? "go" : "arrow", 16)));
      area.append(toolbar, list);
      return result;
    }
    const filters = el("div", { class: "notice-filters", role: "group", "aria-label": "筛选公告" });
    for (const [id, label] of [["all", "全部"], ["site", "本站公告"], ["project", "项目公告"], ["unread", "未读"]]) {
      filters.append(el("button", {
        type: "button", class: "quiet", "aria-pressed": String(filter === id), dataset: { filter: id },
        onClick() {
          filter = id;
          for (const tab of filters.children) tab.setAttribute("aria-pressed", String(tab.dataset.filter === id));
          update();
        },
      }, label));
    }
    const back = el("a", { href: "#", class: "text-link" }, glyph("back", 17), user ? "返回大厅" : "返回首页");
    const heading = el("div", { class: "notice-heading" }, el("h1", { id: "notice-title" }, "公告"), toolbar);
    const empty = el("p", { class: "notice-empty", hidden: true });
    area.append(back, heading, filters, list, empty);
    return { ...result, toolbar: heading, filters, empty, first: true };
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
    nav.toggleAttribute("data-notice-unread", !!unread.length || updateAvailable);
    button.title = (unread.length ? "公告 · " + unread.length + " 条未读" : "公告")
      + (updateAvailable ? " · 部署版本有变化" : "");
    if (!reading && !panel?.dialog?.open) {
      remind(unread);
      return;
    }
    const { rows, list, status, retry } = panel;
    if (updateAvailable && !panel.updateLink) {
      panel.updateLink = el("a", { class: "notice-deployment", href: "/admin", "data-deployment-update": true },
        el("div", null, el("strong", null, "部署版本有变化"), el("small", null, "仅部署者可见")),
        el("span", null, "前往后台核对 ↗"));
      panel.toolbar.after(panel.updateLink);
    } else if (!updateAvailable && panel.updateLink) {
      panel.updateLink.remove();
      panel.updateLink = null;
    }
    status.textContent = error || (items.length ? (unread.length ? unread.length + " 条未读" : "全部已读")
      : updateAvailable ? "1 条部署提醒，仅你可见" : loading ? "正在读取公告…" : "暂无公告。");
    retry.hidden = !error;
    const keys = new Set(items.map(key));
    for (const [id, row] of rows) {
      if (!keys.has(id)) {
        row.details.remove();
        rows.delete(id);
      }
    }
    // Keep expanded text, keyboard focus and scroll position on background refresh.
    let shown = 0;
    items.forEach((item, index) => {
      const id = key(item);
      if (!rows.has(id)) rows.set(id, makeRow(item));
      const row = rows.get(id);
      row.flag.hidden = row.done.hidden = read.has(id);
      const visible = filter === "all" || filter === item.scope || (filter === "unread" && !read.has(id));
      if (!visible && row.details.contains(document.activeElement)) {
        panel.filters.querySelector('[aria-pressed="true"]').focus({ preventScroll: true });
      }
      row.details.hidden = !visible;
      if (visible) shown++;
      if (list.children[index] !== row.details) list.insertBefore(row.details, list.children[index] || null);
    });
    if (reading) {
      if (panel.first && !loading && !error) {
        const first = unread[0] || items[0];
        if (first) rows.get(key(first)).details.open = true;
        panel.first = false;
      }
      panel.empty.hidden = !!shown || loading || !!error;
      panel.empty.textContent = !items.length ? "暂无公告。" : filter === "unread" ? "没有未读公告。"
        : filter === "project" ? "暂无项目公告。" : "暂无本站公告。";
      if (!error && !loading && !items.length) status.textContent = "";
      if (!error && items.length && filter !== "all") status.textContent = "共 " + shown + " 条";
    }
  }

  async function refresh() {
    if (!active() || loading || document.hidden) return;
    loading = true;
    error = "";
    try {
      const data = await requestJson(inboxUrl, { cache: "no-store", signal });
      if (!active()) return;
      if (!Array.isArray(data.items)) throw new Error("公告列表不可用");
      updateAvailable = user?.isAdmin === true && data.deploymentUpdate === true;
      if (!updateAvailable) deploymentReminded = false;
      items = data.items;
      const saved = user ? null : guestReads();
      for (const item of items) {
        if (user ? item.read : saved.has(key(item))) read.add(key(item));
      }
    } catch (err) {
      if (!active()) return;
      updateAvailable = false;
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
    if (!active() || reading) return;
    if (tip?.contains(document.activeElement)) {
      (view === "table" ? nav.querySelector(".avatar") : button)?.focus({ preventScroll: true });
    }
    hideTip();
    if (!panel?.dialog?.open) {
      const { dialog, area } = sheet("公告", "notice-sheet");
      // A reminder can open before the lazy lobby module replaces #main.
      // The navigation lifetime already closes this dialog on account/view changes.
      document.body.append(dialog);
      panel = reader(area, dialog);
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

  if (reading) {
    const board = el("section", { class: "notice-board", "aria-labelledby": "notice-title" });
    panel = reader(board);
    page.replaceChildren(board);
    panel.status.textContent = "正在读取公告…";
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
      panel?.dialog?.close();
      panel?.dialog?.remove();
      panel = null;
    },
  };
}
