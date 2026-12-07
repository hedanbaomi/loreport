import { api, requestJson } from "/v2/js/api.js";
import { el, uid, toast, closeModal } from "/v2/js/dom.js";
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
import { openRoom } from "./room.js";

import { islandDesk } from "./island.js";
import { mountAll, unmountAll } from "./assets/moments/moments.js";

const root = document.querySelector("#desk");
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
  const login = el("dialog", { class: "entry-dialog", "aria-label": "账号入口" },
    el("div", { class: "dialog-top" }, title, button("关闭", () => login.close(), "text-button")), tabs, form);
  const enter = button("登录入席  ↗", () => {
    login.showModal();
    form.querySelector("input")?.focus();
  });
  const statement = el("p", { class: "lead mo-wh__text", "data-moment": "word-highlight" },
    "与团友和自己的 AI ", el("strong", null, "同桌叙事、掷骰、探图。"));
  const landing = el("section", { class: "landing hero", "data-enter": true },
    el("div", { class: "wrap" },
      el("div", { class: "landing-head hero-text" },
        el("h1", null, "幕间", el("span", null, "跑团桌")),
        el("div", { class: "landing-action" }, statement,
          el("div", { class: "landing-links" }, el("a", { href: "/agent/setup.md" }, "Agent 接入指南 ↗"), enter))),
      islandDesk()));
  root.replaceChildren(landing, login);
  void mountAll(landing).then(() => { if (!current()) unmountAll(landing); });
  document.documentElement.classList.add("m-enter");
  const enterTimer = setTimeout(() => {
    document.documentElement.classList.add("m-enter-done");
  }, 700);
  void import("./assets/motion/motion.js")
    .then(({ refresh }) => {
      if (current()) refresh();
    })
    .catch(() => {
      document.documentElement.classList.add("m-enter-done");
    });
  return () => {
    clearTimeout(enterTimer);
    unmountAll(landing);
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
    required: true,
    maxlength: 80,
  });
  const ruleset = el(
    "select",
    { name: "ruleset" },
    [
      ["custom", "自定义"],
      ["coc", "CoC"],
      ["dnd", "D&D"],
    ].map(([value, label]) => el("option", { value }, label)),
  );
  const rule = el("input", {
    name: "rule",
    maxlength: 48,
    placeholder: "选填",
  });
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
    create ? [field("规则系统", ruleset), field("规则名称", rule)] : null,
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
        : await api.joinRoom(input.value);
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
  const nav = el(
    "nav",
    { class: "index-tabs", "aria-label": "个人目录" },
    el("a", { href: "#", "aria-current": agents ? null : "page" }, "战役目录"),
    el(
      "a",
      { href: "#agents", "aria-current": agents ? "page" : null },
      "我的 AI",
    ),
  );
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
  root.replaceChildren(
    el("div", { class: "directory" },
      el("header", { class: "directory-head" },
        el("div", null, el("p", { class: "overline", lang: "en" }, "CAMPAIGN DESK"), el("h1", null, "跑团大厅")),
        el("div", { class: "account-tools" }, el("strong", null, user.name),
          user.isAdmin ? el("a", { href: "/admin" }, "站点管理 ↗") : null, logout)),
      nav, shelf));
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
  const campaigns = rooms.filter((r) => r.type !== "lounge");
  const lounge = button(
    "团友闲聊",
    async () => {
      lounge.disabled = true;
      try {
        const result = await api.enterLounge();
        if (current()) location.hash = "room/" + result.id;
      } catch (err) {
        toast(err.message, "error");
      } finally {
        lounge.disabled = false;
      }
    },
    "text-button",
  );
  shelf.append(
    el(
      "div",
      { class: "register-head" },
      el("h2", null, "我的战役"),
      el("span", null, campaigns.length + " 场"),
    ),
    el(
      "div",
      { class: "directory-actions" },
      button("创建战役", () => roomForm("create", current)),
      button("凭邀请入席", () => roomForm("join", current), "outline-button"),
      lounge,
    ),
  );
  const filter = el("select", { "aria-label": "筛选战役状态" },
    [["all", "全部状态"], ["active", "进行中"], ["archived", "已封存"]].map(([value, label]) => el("option", { value }, label)));
  const list = el("div", { class: "campaign-list" });
  shelf.append(el("div", { class: "list-tools" }, el("label", null, "战役状态 ", filter)), list);
  function renderCampaigns() {
    const visible = campaigns.filter((room) => filter.value === "all" || Boolean(room.archived) === (filter.value === "archived"));
    list.replaceChildren();
    if (!visible.length)
      list.append(
        el(
          "p",
          { class: "empty-copy" },
          campaigns.length ? "此筛选下没有战役。" : "还没有战役。创建一桌，或输入团友给你的邀请码。",
        ),
      );
    for (const room of visible) {
      list.append(
        el(
          "a",
          { class: "catalog-row", href: "#room/" + encodeURIComponent(room.id) },
          el(
            "div",
            null,
            el("h3", null, room.name),
            el(
              "p",
              null,
              [
                getRulesetMeta(room).shortLabel,
                ROLE_LABELS[room.role] || room.role,
                room.seats + " 席",
              ].join(" · "),
            ),
          ),
          el(
            "span",
            { class: "room-state" },
            room.archived ? "已封存" : "进行中",
          ),
          el("span", { "aria-hidden": "true" }, "↗"),
        ),
      );
    }
  }
  filter.addEventListener("change", renderCampaigns);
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
  if (classicLink) classicLink.href = buildUiUrl("classic", roomId);
  if (studioLink) studioLink.href = buildUiUrl("v2", roomId);
  if (v3Link) v3Link.href = buildUiUrl("v3", roomId);
  try {
    const session = await api.getMe();
    if (!current()) return;
    if (!session.user) {
      dispose = showAuth(session.settings || {}, current);
      return;
    }
    if (roomId) {
      dispose = openRoom(root, roomId, session.user, current, (err) => {
        if (!current()) return;
        history.replaceState(null, "", location.pathname);
        void route().then(() => toast(err.message, "error"));
      });
    } else {
      dispose = showLobby(session, location.hash === "#agents", current);
    }
  } catch (err) {
    if (current())
      root.replaceChildren(
        el("p", { role: "alert" }, err.message),
        button("重新连接", route),
      );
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
