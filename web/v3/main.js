import { api, requestJson } from "/v2/js/api.js";
import { el, uid, toast, closeModal, formatRelativeTime } from "/v2/js/dom.js";
import {
  ROLE_LABELS,
  buildUiUrl,
  getRulesetMeta,
  handleUiQueryOverride,
  parseRoomIdFromLocation,
  setUiVersionPref,
  switchToUI,
} from "/v2/js/contract.js";
import { mountLobbyAgents } from "/agents.js";
import { opening } from "./opening.js";
import { icon } from "./icons.js";

const root = document.querySelector("#desk");
const header = document.querySelector(".masthead");
const modalLayer = document.querySelector("#modal-layer");
let returnFocus;

// The shared room panels use a single modal layer outside the main content.
// Match the focus and background behavior of the native entry dialogs.
new MutationObserver(() => {
  const dialog = modalLayer.querySelector('[role="dialog"]');
  if (dialog) {
    returnFocus ??= document.activeElement;
    const title = dialog.querySelector(".modal-title");
    title.id = "room-dialog-title";
    dialog.setAttribute("aria-labelledby", title.id);
    root.inert = header.inert = true;
    if (!dialog.contains(document.activeElement)) {
      const field = dialog.querySelector('input:not([type="hidden"], :disabled), textarea:enabled');
      (field ?? dialog.querySelector("button")).focus({ preventScroll: true });
    }
  } else if (returnFocus) {
    root.inert = header.inert = false;
    if (returnFocus.isConnected) returnFocus.focus({ preventScroll: true });
    returnFocus = null;
  }
}).observe(modalLayer, { childList: true });

document.querySelector(".skip-link").addEventListener("click", (event) => {
  event.preventDefault();
  root.focus();
  root.scrollIntoView();
});
const classicLink = document.querySelector("#classic-link");
const studioLink = document.querySelector("#studio-link");
const v3Link = document.querySelector("#v3-link");
for (const link of [classicLink, studioLink, v3Link]) {
  link?.addEventListener("click", (event) => {
    if (
      event.defaultPrevented ||
      event.button !== 0 ||
      event.metaKey ||
      event.ctrlKey ||
      event.shiftKey ||
      event.altKey
    ) {
      return;
    }
    event.preventDefault();
    const target = link.dataset.uiVersion;
    if (target === "v3") {
      setUiVersionPref("v3");
      return;
    }
    switchToUI(target);
  });
}
const accounts =
  typeof BroadcastChannel === "function"
    ? new BroadcastChannel("loreport-account")
    : null;
let epoch = 0;
let dispose;

function button(label, click, className = "ink-button") {
  return el(
    "button",
    { type: "button", class: className, onClick: click },
    label,
  );
}

function field(label, input) {
  return el(
    "label",
    { class: "desk-field" },
    el("span", null, label),
    input,
  );
}

function showAuth(settings, current) {
  const modes = [
    ["login", "登录"],
    ...(settings.registrationsOpen === false ? [] : [["register", "注册"]]),
    ["reset", "重置密码"],
  ];
  const title = el("h2");
  const tabs = el("div", { class: "auth-modes" });
  const form = el("form", { class: "desk-form" });
  let mode;
  let busy = false;
  const message = el("p", { class: "form-message", role: "alert" });
  function choose(next) {
    if (busy) return;
    mode = next;
    for (const tab of tabs.children)
      tab.setAttribute("aria-pressed", String(tab.dataset.mode === mode));
    const reset = mode === "reset";
    title.textContent = reset
      ? "重置密码"
      : mode === "register"
        ? "注册账号"
        : "登录幕间";
    const identity = el("input", {
      name: reset ? "token" : "name",
      type: reset ? "password" : "text",
      autocomplete: reset ? "off" : "username",
      required: true,
      maxlength: reset ? 200 : 48,
    });
    const password = el("input", {
      name: "password",
      type: "password",
      required: true,
      maxlength: 256,
      minlength: mode === "login" ? 1 : 8,
      autocomplete: mode === "login" ? "current-password" : "new-password",
    });
    const submit = el(
      "button",
      { type: "submit", class: "ink-button" },
      reset ? "保存新密码" : mode === "register" ? "创建账号" : "进入跑团桌",
      el("span", { "aria-hidden": "true" }, "→"),
    );
    message.textContent = "";
    form.replaceChildren(
      field(reset ? "一次性重置凭证" : "账号名", identity),
      field(reset ? "新密码" : "密码", password),
      message,
      submit,
    );
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (busy) return;
      busy = true;
      submit.disabled = true;
      try {
        if (reset) {
          await api.resetPassword(identity.value.trim(), password.value);
          if (!current()) return;
          busy = false;
          choose("login");
          message.textContent = "密码已更新，请登录。";
        } else {
          await api[mode](identity.value.trim(), password.value);
          if (!current()) return;
          accounts?.postMessage("change");
          await route();
        }
      } catch (err) {
        message.textContent = err.message;
      } finally {
        busy = false;
        submit.disabled = false;
      }
    };
  }
  for (const [id, label] of modes) {
    const tab = button(label, () => choose(id), "text-button");
    tab.dataset.mode = id;
    tabs.append(tab);
  }
  choose("login");
  const close = button(icon("close"), () => login.close(), "text-button");
  close.setAttribute("aria-label", "关闭");
  const login = el("dialog", { class: "entry-dialog", "aria-label": "账号入口" },
    el("div", { class: "dialog-top" }, title, close), tabs, form);
  const leave = opening(root, () => {
    login.showModal();
    form.querySelector("input")?.focus();
  });
  root.append(login);
  login.addEventListener("close", () => {
    form.reset();
    message.textContent = "";
  });
  return () => {
    leave();
    if (login.open) login.close();
  };
}

function roomForm(mode, current) {
  const create = mode === "create";
  const dialog = el("dialog", {
    class: "entry-dialog",
    "aria-label": create ? "创建战役" : "加入战役",
  });
  const input = el("input", {
    name: create ? "name" : "invite",
    type: "text",
    autocomplete: "off",
    required: true,
    maxlength: 80,
  });
  const ruleset = el(
    "select",
    { name: "ruleset" },
    [
      ["coc", "CoC"],
      ["dnd", "D&D"],
      ["custom", "自定义"],
    ].map(([value, label]) => el("option", { value }, label)),
  );
  const rule = el("input", {
    name: "rule",
    type: "text",
    maxlength: 48,
    placeholder: "选填",
  });
  const ruleHint = el("small", { id: "ruleset-hint" });
  ruleset.setAttribute("aria-describedby", ruleHint.id);
  const describeRules = () => {
    const meta = getRulesetMeta(ruleset.value);
    ruleHint.textContent = meta.description;
    rule.placeholder = "选填，如 " + meta.defaultRuleName;
  };
  describeRules();
  ruleset.addEventListener("change", describeRules);
  const message = el("p", { class: "form-message", role: "alert" });
  const submit = el(
    "button",
    { type: "submit", class: "ink-button" },
    create ? "创建并入席" : "加入房间",
  );
  const cancel = button("取消", () => dialog.close(), "text-button");
  const form = el(
    "form",
    { class: "desk-form" },
    el("h2", null, create ? "创建战役" : "凭邀请入席"),
    field(create ? "战役名称" : "邀请码", input),
    create ? [field("规则系统", ruleset), ruleHint, field("规则名称", rule),
      el("small", null, "新战役从空桌开始。入席后可邀请团友、带上自己的 AI，也可在团务中录入剧本。")] : null,
    message,
    el("div", { class: "form-actions" }, submit, cancel),
  );
  form.onsubmit = async (e) => {
    e.preventDefault();
    if (submit.disabled) return;
    submit.disabled = true;
    try {
      const result = create
        ? await api.createRoom({
            name: input.value.trim(),
            ruleset: ruleset.value,
            rule: rule.value.trim(),
          })
        : await api.joinRoom(input.value.trim());
      if (current() && dialog.open) {
        dialog.close();
        location.hash = "room/" + encodeURIComponent(result.id);
      }
    } catch (err) {
      message.textContent = err.message;
    } finally {
      submit.disabled = false;
    }
  };
  dialog.append(form);
  root.append(dialog);
  dialog.addEventListener("close", () => dialog.remove(), { once: true });
  dialog.showModal();
  input.focus();
}

function showLobby(session, agents, current) {
  const { user, rooms } = session;
  const nav = el("nav", { class: "index-tabs", "aria-label": "个人目录" },
    el("a", { href: "#", "aria-current": agents ? null : "page" }, icon("book"), "战役目录"),
    el("a", { href: "#agents", "aria-current": agents ? "page" : null }, icon("star"), "我的 AI"));
  const logout = button(
    "退出",
    async () => {
      logout.disabled = true;
      try {
        await api.logout();
      } catch (err) {
        if (err.status !== 401) {
          toast(err.message, "error");
          logout.disabled = false;
          return;
        }
      }
      accounts?.postMessage("change");
      history.replaceState(null, "", location.pathname);
      await route();
    },
    "text-button",
  );
  const shelf = el("section", { class: "directory-content" });
  const lounge = button([icon("chat"), "团友闲聊"], async () => {
    lounge.disabled = true;
    try {
      const result = await api.enterLounge();
      if (current()) location.hash = "room/" + encodeURIComponent(result.id);
    } catch (err) {
      if (current()) toast(err.message, "error");
    } finally { lounge.disabled = false; }
  }, "text-button");
  nav.append(lounge);
  root.replaceChildren(
    el("div", { class: "directory" },
      el("header", { class: "directory-head" },
        el("div", { class: "account-tools" },
          el("span", { class: "initial", "aria-hidden": "true" }, Array.from(user.name)[0]),
          el("strong", null, user.name),
          user.isAdmin ? el("a", { href: "/admin" }, "站点管理 ↗") : null, logout),
        nav),
      shelf));
  if (agents) {
    const entity = {
      "&": "&amp;",
      "<": "&lt;",
      ">": "&gt;",
      '"': "&quot;",
      "'": "&#39;",
    };
    return mountLobbyAgents(shelf, {
      rooms,
      actionId: () => uid("req"),
      esc: (value) => String(value ?? "").replace(/[&<>"']/g, (c) => entity[c]),
      notify: (msg, type) =>
        toast(msg, type === "success" ? "ok" : type === "error" ? "error" : "info"),
      api: (path, options) =>
        requestJson(path, {
          method: options.method,
          signal: options.signal,
          body: options.body ? JSON.parse(options.body) : undefined,
        }),
    });
  }
  renderDirectory(shelf, rooms.filter((r) => r.type !== "lounge"), current);
}

function renderDirectory(shelf, campaigns, current) {
  const archived = room => room.archived || room.siteArchived;
  // Room summaries arrive in last-updated order. Only offer to resume an active campaign.
  const recent = campaigns.find(room => !archived(room));
  const roomLink = room => "#room/" + encodeURIComponent(room.id);
  const art = { dnd: "citadel", coc: "grove", custom: "meridian" };
  const filter = el("select", { "aria-label": "筛选战役状态" },
    [["all", "全部状态"], ["active", "进行中"], ["archived", "已封存"]]
      .map(([value, label]) => el("option", { value }, label)));
  const search = el("input", { type: "search", "aria-label": "搜索战役", placeholder: "搜索战役" });
  const list = el("div", { class: "campaign-list" });
  const counter = el("span", { class: "campaign-count", role: "status" });
  shelf.append(
    el("section", { class: "lobby-banner", dataset: { art: recent ? getRulesetMeta(recent).id : "dnd" } },
      recent ? el("p", { class: "recent-label" }, icon("book", 17), "最近更新", " · ", formatRelativeTime(recent.updated)) : null,
      el("h1", null, recent ? recent.name : "跑团大厅"),
      el("div", { class: "directory-actions" },
        recent ? el("a", { class: "resume", href: roomLink(recent) }, "继续战役", icon("arrow", 18)) : null,
        button([icon("plus", 18), "创建战役"], () => roomForm("create", current), recent ? "outline-button" : "ink-button"),
        button([icon("join", 18), "凭邀请入席"], () => roomForm("join", current), "outline-button"))),
    el("div", { class: "register-head" },
      el("h2", null, "我的战役", counter),
      campaigns.length ? el("div", { class: "list-tools" }, el("label", { class: "search" }, icon("search", 17), search), filter) : null),
    list);
  function renderCampaigns() {
    const query = search.value.toLocaleLowerCase().trim();
    const visible = campaigns.filter(room =>
      (filter.value === "all" || Boolean(archived(room)) === (filter.value === "archived")) &&
      room.name.toLocaleLowerCase().includes(query));
    counter.textContent = String(visible.length);
    list.replaceChildren();
    if (!visible.length) {
      list.append(el("div", { class: "empty-copy" }, icon("book", 34),
        el("p", null, !campaigns.length ? "还没有战役。创建一桌，或输入团友给你的邀请码。"
          : query ? "没找到符合条件的战役。" : "此筛选下没有战役。")));
    }
    for (const room of visible) {
      const rules = getRulesetMeta(room);
      list.append(el("a", { class: "catalog-row", href: roomLink(room) },
        el("img", { src: "./art/" + art[rules.id] + ".webp", loading: "lazy", width: 165, height: 91, alt: "" }),
        el("div", { class: "catalog-info" }, el("h3", null, room.name),
          el("p", null, [rules.shortLabel, ROLE_LABELS[room.role] || room.role, room.seats + " 席"].join(" · "))),
        el("span", { class: archived(room) ? "room-state archived" : "room-state" },
          room.siteArchived ? "站点封存" : room.archived ? "已封存" : "进行中"),
        icon("right", 18)));
    }
  }
  filter.addEventListener("change", renderCampaigns);
  search.addEventListener("input", renderCampaigns);
  renderCampaigns();
}

async function route() {
  const own = ++epoch;
  const current = () => own === epoch;
  dispose?.();
  dispose = null;
  closeModal();
  document.querySelector("#toast-layer").replaceChildren();
  root.replaceChildren(
    el("p", { class: "loading", role: "status" }, "正在打开跑团桌…"),
  );
  const roomId = parseRoomIdFromLocation();
  const url = new URL(location.href);
  if (url.searchParams.has("room")) {
    url.searchParams.delete("room");
    if (roomId) url.hash = "room/" + encodeURIComponent(roomId);
    history.replaceState(null, "", url);
  }
  if (classicLink) classicLink.href = buildUiUrl("classic", roomId);
  if (studioLink) studioLink.href = buildUiUrl("v2", roomId);
  if (v3Link) v3Link.href = buildUiUrl("v3", roomId);
  try {
    const session = await api.getMe();
    if (!current()) return;
    document.documentElement.dataset.screen = !session.user ? "opening" : roomId ? "room" : "lobby";
    if (!session.user) {
      dispose = showAuth(session.settings || {}, current);
      return;
    }
    if (roomId) {
      const { openRoom } = await import("./room.js");
      if (!current()) return;
      dispose = openRoom(root, roomId, session.user, current, (err) => {
        if (!current()) return;
        history.replaceState(null, "", location.pathname);
        void route().then(() => toast(err.message, "error"));
      }, session.rooms);
    } else {
      dispose = showLobby(session, location.hash === "#agents", current);
    }
  } catch (err) {
    if (current())
      root.replaceChildren(el("div", { class: "connection-error" },
        el("p", { role: "alert" }, err.message),
        button("重新连接", route),
      ));
  }
}

if (!handleUiQueryOverride("v3")) {
  window.addEventListener("hashchange", route);
  window.addEventListener("pagehide", () => {
    ++epoch;
    dispose?.();
    dispose = null;
    closeModal();
    root.replaceChildren();
    document.querySelector("#toast-layer").replaceChildren();
  });
  window.addEventListener("pageshow", (e) => {
    if (e.persisted) void route();
  });
  accounts?.addEventListener("message", (event) => {
    if (event.data === "change") void route();
  });
  void route();
}
