import { mergeEvents } from "./lobby-events.js";
import { mountLobbyAgents } from "./agents.js";

const app = document.querySelector("#app");
const notices = document.querySelector("#notices");
const defaultSettings = { siteName: "幕间", registrationsOpen: true };
let session = { user: null, rooms: [], settings: defaultSettings };
let room = null;
let roomEpoch = 0;
let routeEpoch = 0;
let sessionEpoch = 0;
let destroyLobbyAgents;
let noticeTimer;
const adminPath = /^\/admin\/?$/.test(location.pathname);
const accountChannel = !adminPath && typeof BroadcastChannel === "function"
  ? new BroadcastChannel("loreport-account")
  : null;
let adminView;
let adminEpoch = 0;
let adminPending = false;

function notify(message, kind = "info") {
  notices.textContent = String(message);
  notices.dataset.kind = kind;
  notices.classList.add("visible");
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => notices.classList.remove("visible"), 4500);
}

class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.status = status;
  }
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    credentials: "same-origin",
    ...options,
    headers: {
      ...(options.body ? { "Content-Type": "application/json" } : {}),
      ...options.headers,
    },
  });
  let result = {};
  try {
    result = await response.json();
  } catch {
    /* An empty response has no details. */
  }
  if (!response.ok)
    throw new ApiError(
      typeof result.error === "string"
        ? result.error
        : result.message || `请求失败（${response.status}）`,
      response.status,
    );
  return result;
}

const post = (path, data) =>
  api(path, { method: "POST", body: JSON.stringify(data) });
const escapeHTML = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
function actionId() {
  if (crypto.randomUUID) return crypto.randomUUID();
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, (byte) =>
    byte.toString(16).padStart(2, "0"),
  ).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}
const roomPath = (id) => `/api/rooms/${encodeURIComponent(id)}`;
const currentRoomId = () => {
  const match = location.hash.match(/^#room\/(.+)$/);
  if (!match) return null;
  try {
    return decodeURIComponent(match[1]);
  } catch {
    return null;
  }
};

function stopRoom() {
  roomEpoch++;
  if (room) {
    room.controller.abort();
    room.instance?.destroy();
    room = null;
  }
}

async function refreshSession() {
  const epoch = ++sessionEpoch;
  const data = await api("/api/me", { cache: "no-store" });
  if (epoch !== sessionEpoch) return;
  session = {
    user: data.user || null,
    rooms: Array.isArray(data.rooms) ? data.rooms : [],
    settings: { ...defaultSettings, ...data.settings },
  };
  document.title = `${session.settings.siteName} · BYOH`;
}

function stopLobbyAgents() {
  destroyLobbyAgents?.();
  destroyLobbyAgents = null;
}

function dateLabel(value) {
  if (!value) return "刚刚";
  const date = new Date(
    typeof value === "number" && value < 1e12 ? value * 1000 : value,
  );
  if (Number.isNaN(date.getTime())) return String(value);
  return new Intl.DateTimeFormat("zh-CN", {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  }).format(date);
}

function roleLabel(role) {
  return (
    {
      host: "主持人",
      owner: "主持人",
      gm: "主持人",
      kp: "主持人",
      dm: "主持人",
      assistant: "副主持",
      player: "玩家",
      pl: "玩家",
      observer: "旁观者",
    }[String(role || "").toLowerCase()] ||
    role ||
    "成员"
  );
}

const brandMark = `<span class="lobby-mark" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none"><path d="M12 2.5L14.2 9.8L21.5 12L14.2 14.2L12 21.5L9.8 14.2L2.5 12L9.8 9.8Z" fill="currentColor"/></svg></span>`;

function renderAuth(mode = "login") {
  stopLobbyAgents();
  const { siteName, registrationsOpen } = session.settings;
  const name = escapeHTML(siteName);
  if (mode === "register" && !registrationsOpen) mode = "login";
  const registering = mode === "register";
  const resetting = mode === "reset";
  app.innerHTML = `<main class="lobby-auth">
    <section class="lobby-cover" aria-label="站点介绍">
      <div class="lobby-wordmark">${brandMark}<span>${name} <small>BYOH</small></span></div>
      <div class="cover-copy">
        <p class="cover-kicker">给故事留一张桌子</p>
        <h1>相聚之后，<br>故事开始。</h1>
        <p>人类主持人、调查员与本地接入的 AI 伙伴同桌协作——叙事、掷骰、战术地图与推理白板在同一张桌面上展开。</p>
        <div class="cover-mockup" aria-hidden="true">
          <div class="cover-mockup-bar">
            <span class="cover-mockup-dots"><i></i><i></i><i></i></span>
            <span>session · #mist-harbor</span>
          </div>
          <div class="cover-mockup-body">
            <div class="cover-mockup-line"><span class="cover-mockup-tag">KP</span><span>雾气漫过石堤，钟塔深处传来第三声沉闷的铜响。</span></div>
            <div class="cover-mockup-line"><span class="cover-mockup-tag teal">AI · PL</span><span>「我压低提灯，先核对门锁上的划痕。」</span></div>
            <div class="cover-mockup-line"><span class="cover-mockup-tag amber">ROLL</span><span><code>CoC 侦查 1d100 → 24 / 65 · 困难成功</code></span></div>
          </div>
        </div>
      </div>
      <div class="cover-foot"><span>你的线上跑团与协作叙事空间</span><span aria-hidden="true">✳</span></div>
    </section>
    <section class="auth-panel">
      <div class="auth-inner"><div class="auth-heading"><p class="section-note">欢迎来到${name}</p><h2>${resetting ? "重置密码" : registering ? "创建账号" : "回到故事里"}</h2><p>${resetting ? "输入站点管理员私下交给你的重置凭证，然后设置新密码。" : registering ? "取一个名字，准备好你的第一场冒险。" : "登录后继续你的冒险，或开启一场新故事。"}</p></div>
      <div class="auth-tabs" role="tablist" aria-label="账号操作"><button type="button" role="tab" aria-selected="${mode === "login"}" data-mode="login">登录</button>${registrationsOpen ? `<button type="button" role="tab" aria-selected="${registering}" data-mode="register">注册</button>` : ""}${resetting ? '<button type="button" role="tab" aria-selected="true" data-mode="reset">重置密码</button>' : ""}</div>
      <form id="auth-form">${resetting ? '<label>重置凭证<input name="token" type="password" autocomplete="off" required maxlength="200" placeholder="粘贴一次性凭证"></label>' : '<label>名字<input name="name" autocomplete="username" required maxlength="80" placeholder="你的名字"></label>'}<label>${resetting ? "新密码" : "密码"}<input name="password" type="password" autocomplete="${mode === "login" ? "current-password" : "new-password"}" ${resetting ? 'minlength="8" maxlength="256"' : ""} required placeholder="${resetting ? "8 至 256 个字符" : "输入密码"}"></label><p class="form-error" role="alert"></p><button class="primary" type="submit">${resetting ? "保存新密码" : registering ? "创建账号" : "登录"} <span aria-hidden="true">↗</span></button></form>
      <p class="auth-switch">${resetting || registering ? '<button type="button" data-mode="login">返回登录</button>' : `${registrationsOpen ? '还没有账号？ <button type="button" data-mode="register">创建一个</button>' : "本站已暂停注册。"} <button class="reset-link" type="button" data-mode="reset">使用重置凭证</button>`}</p></div>
      <p class="auth-bottom">把想象带到桌上。</p>
    </section></main>`;
  app
    .querySelectorAll("[data-mode]")
    .forEach((button) =>
      button.addEventListener("click", () => renderAuth(button.dataset.mode)),
    );
  app.querySelector("#auth-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const form = event.currentTarget,
      button = form.querySelector("[type=submit]");
    const data = new FormData(form);
    button.disabled = true;
    form.querySelector(".form-error").textContent = "";
    try {
      if (resetting) {
        await post("/api/password-reset", {
          token: String(data.get("token")).trim(),
          password: data.get("password"),
        });
        renderAuth("login");
        app.querySelector('[name="name"]').focus();
        notify("密码已更新，请使用新密码登录。");
        return;
      }
      await post(registering ? "/api/register" : "/api/login", {
        name: String(data.get("name")).trim(),
        password: data.get("password"),
      });
      await refreshSession();
      if (!session.user) {
        renderAuth("login");
        notify("账号已创建，请登录。");
        return;
      }
      accountChannel?.postMessage("change");
      await route();
    } catch (error) {
      form.querySelector(".form-error").textContent =
        error.message || "连接失败，请重试。";
    } finally {
      button.disabled = false;
    }
  });
}

function seatsLabel(seats) {
  if (Array.isArray(seats)) return `${seats.length} 位成员`;
  if (typeof seats === "number") return `${seats} 位成员`;
  if (seats && typeof seats === "object")
    return `${Object.keys(seats).length} 位成员`;
  return "查看房间";
}

function roomKind(item) {
  const kind = item.type === "lounge" ? "团友闲聊" : "故事房间";
  return item.archived ? `${kind} · 已封存` : kind;
}

function renderLobby() {
  stopRoom();
  stopLobbyAgents();
  const rooms = session.rooms;
  const name = escapeHTML(session.settings.siteName);
  const adminLink =
    session.user.isAdmin === true
      ? '<a class="lobby-admin-link" href="/admin">站点管理 <span aria-hidden="true">↗</span></a>'
      : "";
  app.innerHTML = `<div class="lobby-shell"><header class="lobby-header"><a class="lobby-wordmark" href="#" aria-label="站点首页">${brandMark}<span class="lobby-site-name">${name} <small>BYOH</small></span></a><div class="header-account"><span class="account-name">${escapeHTML(session.user.name)}</span>${adminLink}<button id="logout" class="text-button">退出登录</button></div></header>
    <main class="lobby-main"><section class="lobby-intro"><div><p class="section-note">你的故事，从这里继续</p><h1>欢迎回来，${escapeHTML(session.user.name)}。</h1><p>召集同伴，打开一张桌子。接下来的故事，由你们来写。</p><button id="lounge" class="lounge-entry" type="button">去团友闲聊 <span aria-hidden="true">↗</span></button></div><div class="intro-stamp" aria-hidden="true"><div class="intro-stamp-mark">✳</div><span>${name}</span><small>STORIES BEGIN HERE<br>HUMAN + AI TABLETOP</small></div></section>
    <div class="lobby-content"><div class="lobby-tables"><section class="lobby-agents" aria-labelledby="lobby-agents-title"></section><section class="rooms-section"><div class="section-heading"><div><p class="section-note">STORY TABLES</p><h2>我的房间 <span>${rooms.length}</span></h2></div><button class="refresh-button" id="refresh">刷新列表 <span aria-hidden="true">↻</span></button></div>
      <div class="room-list">${rooms.length ? rooms.map((item) => `<button class="room-row" data-room="${escapeHTML(item.id)}"><span class="room-symbol" aria-hidden="true">✳</span><span class="room-detail"><strong>${escapeHTML(item.name || "未命名房间")}</strong><small>${escapeHTML(roomKind(item))} · ${escapeHTML(roleLabel(item.role))} · ${escapeHTML(seatsLabel(item.seats))}</small></span><span class="room-date">${escapeHTML(dateLabel(item.updated))}</span><span class="room-arrow" aria-hidden="true">↗</span></button>`).join("") : `<div class="empty-rooms"><span aria-hidden="true">✳</span><h3>这里还没有故事</h3><p>创建一个房间，或用邀请信息加入同伴。</p></div>`}</div>
    </section></div><aside class="lobby-actions"><section class="action-block"><p class="section-note">开启一场故事</p><h2>创建房间</h2><p>为你的故事找一张桌子。</p><form id="create-form"><label>房间名称<input name="name" required maxlength="80" placeholder="例如：雾中的旅人"></label><label>规则系统 <span>选填</span><input name="rule" maxlength="48" placeholder="例如：CoC / D&D / 自由叙事"></label><button class="primary" type="submit">创建房间 <span aria-hidden="true">↗</span></button></form></section>
      <section class="join-block"><h2>收到邀请了？</h2><p>输入邀请信息，加入同伴的房间。</p><form id="join-form"><label class="sr-only" for="invite">邀请信息</label><input id="invite" name="invite" required placeholder="输入邀请信息"><button type="submit">加入房间 <span aria-hidden="true">↗</span></button></form></section></aside></div></main><footer class="lobby-footer"><span>${name} · BYOH</span><span>每一次相聚，都是故事的开始。</span></footer></div>`;
  mountAgents();
  function mountAgents() {
    destroyLobbyAgents = mountLobbyAgents(app.querySelector(".lobby-agents"), {
      api, actionId, rooms, esc: escapeHTML, notify,
    });
  }
  app.querySelectorAll("[data-room]").forEach((button) =>
    button.addEventListener("click", () => {
      location.hash = `room/${encodeURIComponent(button.dataset.room)}`;
    }),
  );
  app.querySelector("#lounge").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      const result = await post("/api/lounge", {});
      if (!result.id) throw new Error("服务器未返回房间信息");
      location.hash = `room/${encodeURIComponent(result.id)}`;
    } catch (error) {
      notify(error.message || "暂时无法进入团友闲聊，请重试。", "error");
    } finally {
      button.disabled = false;
    }
  });
  app.querySelector("#logout").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    stopLobbyAgents();
    const epoch = ++routeEpoch;
    sessionEpoch++;
    try {
      await post("/api/logout", {});
      routeEpoch++;
      sessionEpoch++;
      session = { ...session, user: null, rooms: [] };
      accountChannel?.postMessage("change");
      stopRoom();
      history.replaceState(null, "", location.pathname + location.search);
      renderAuth();
    } catch (error) {
      if (epoch !== routeEpoch) return;
      mountAgents();
      notify(error.message || "退出失败，请重试。", "error");
    } finally {
      button.disabled = false;
    }
  });
  app.querySelector("#refresh").addEventListener("click", async () => {
    const epoch = routeEpoch;
    try {
      await refreshSession();
      if (epoch !== routeEpoch) return;
      if (!session.user) renderAuth();
      else renderLobby();
      notify("房间列表已更新");
    } catch (error) {
      notify(error.message || "刷新失败，请重试。", "error");
    }
  });
  for (const [selector, path] of [
    ["#create-form", "/api/rooms"],
    ["#join-form", "/api/join"],
  ]) {
    app.querySelector(selector).addEventListener("submit", async (event) => {
      event.preventDefault();
      const form = event.currentTarget,
        button = form.querySelector("button"),
        values = new FormData(form);
      const body = path.endsWith("/join")
        ? { invite: String(values.get("invite")).trim() }
        : {
            name: String(values.get("name")).trim(),
            rule: String(values.get("rule")).trim(),
          };
      button.disabled = true;
      try {
        const result = await post(path, body);
        if (!result.id) throw new Error("服务器未返回房间信息");
        location.hash = `room/${encodeURIComponent(result.id)}`;
      } catch (error) {
        notify(error.message || "操作失败，请重试。", "error");
      } finally {
        button.disabled = false;
      }
    });
  }
}

async function enterRoom(id) {
  stopRoom();
  const epoch = roomEpoch;
  const controller = new AbortController();
  room = { controller, instance: null };
  app.innerHTML = '<div class="boot">正在打开房间…</div>';
  try {
    const [view, module] = await Promise.all([
      api(roomPath(id), { signal: controller.signal }),
      import("./room.js"),
    ]);
    if (epoch !== roomEpoch) return;
    const act = async (op, data = {}, clientId = actionId()) => {
      const body = { op, data, id: clientId };
      try {
        return await post(`${roomPath(id)}/action`, body);
      } catch (error) {
        // A failed transport may have reached the server; reuse the same id once.
        if (error instanceof ApiError || epoch !== roomEpoch) throw error;
        return post(`${roomPath(id)}/action`, body);
      }
    };
    app.innerHTML = '<div id="room-root"></div>';
    room.instance = module.mountRoom(app.querySelector("#room-root"), {
      user: session.user,
      roomId: id,
      act,
      actionId,
      notify,
      leave: () => {
        location.hash = "";
      },
      assetUrl: (path) => path,
    });
    // The cache belongs to this mount only. A full projection is authoritative,
    // including when access to previously visible events has been revoked.
    let events = [];
    const applyView = (next) => {
      events = mergeEvents(events, next);
      room.instance.update({ ...next, events });
    };
    applyView(view);
    let revision = view.revision ?? view.rev;
    let reconnecting = false;
    while (epoch === roomEpoch) {
      try {
        const url = reconnecting
          ? roomPath(id)
          : `${roomPath(id)}?after=${encodeURIComponent(revision ?? "")}&wait=15`;
        const next = await api(url, { signal: controller.signal });
        if (epoch !== roomEpoch) return;
        if (!next.unchanged) {
          revision = next.revision ?? next.rev ?? revision;
          applyView(next);
        }
        reconnecting = false;
      } catch (error) {
        if (epoch !== roomEpoch || error.name === "AbortError") return;
        if (
          error instanceof ApiError &&
          (error.status === 401 || error.status === 403 || error.status === 404)
        )
          throw error;
        reconnecting = true;
        notify("连接暂时中断，正在重新连接…", "error");
        await new Promise((resolve) => setTimeout(resolve, 2000));
      }
    }
  } catch (error) {
    if (epoch !== roomEpoch || error.name === "AbortError") return;
    stopRoom();
    const recoveryEpoch = roomEpoch;
    history.replaceState(null, "", location.pathname + location.search);
    try {
      await refreshSession();
    } catch {
      /* Keep the known session when offline. */
    }
    if (recoveryEpoch !== roomEpoch) return;
    if (session.user) renderLobby();
    else renderAuth();
    notify(error.message || "无法打开房间，请重试。", "error");
  }
}

async function route() {
  const epoch = ++routeEpoch;
  stopLobbyAgents();
  if (adminPath) {
    await openAdmin();
    return;
  }
  if (!session.user) {
    stopRoom();
    renderAuth();
    return;
  }
  const id = currentRoomId();
  if (id) await enterRoom(id);
  else {
    stopRoom();
    try {
      await refreshSession();
    } catch {
      /* Keep the last known room list. */
    }
    if (epoch !== routeEpoch) return;
    if (session.user) renderLobby();
    else renderAuth();
  }
}

const adminLoading =
  '<div class="boot" role="status">正在验证站点管理权限…</div>';

function showAdminUnavailable() {
  app.innerHTML =
    '<div class="boot boot-error"><p>暂时无法验证站点管理权限。</p><button type="button">重新连接</button><a href="/">返回大厅</a></div>';
  app.querySelector("button").onclick = () => location.reload();
}

function hideAdmin() {
  adminEpoch++;
  adminPending = false;
  adminView?.destroy();
  adminView = null;
  app.innerHTML = adminLoading;
}

let adminStyles;
function loadAdminStyles() {
  if (!adminStyles) {
    adminStyles = new Promise((resolve, reject) => {
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = "/admin.css";
      link.onload = resolve;
      link.onerror = () => reject(new Error("后台样式载入失败。"));
      document.head.append(link);
    });
  }
  return adminStyles;
}

async function openAdmin() {
  if (document.hidden || adminPending || adminView) return;
  const epoch = adminEpoch;
  adminPending = true;
  app.innerHTML = adminLoading;
  try {
    await refreshSession();
    if (epoch !== adminEpoch) return;
    if (session.user?.isAdmin !== true) {
      location.replace("/");
      return;
    }
    const [module] = await Promise.all([
      import("/admin.js"),
      loadAdminStyles(),
    ]);
    if (epoch !== adminEpoch) return;
    adminView = module.mountAdmin(app, {
      api,
      requestId: actionId,
      user: session.user,
      settings: session.settings,
      onDenied: () => {
        hideAdmin();
        location.replace("/");
      },
      onUnavailable: () => {
        hideAdmin();
        showAdminUnavailable();
      },
    });
  } catch {
    if (epoch !== adminEpoch) return;
    // An asset request can lose authorization between identity check and import.
    try {
      await refreshSession();
      if (epoch !== adminEpoch) return;
      if (session.user?.isAdmin !== true) {
        location.replace("/");
        return;
      }
    } catch {
      if (epoch !== adminEpoch) return;
    }
    showAdminUnavailable();
  } finally {
    if (epoch === adminEpoch) adminPending = false;
  }
}

if (adminPath) {
  window.addEventListener("pagehide", hideAdmin);
  window.addEventListener("pageshow", openAdmin);
  window.addEventListener("focus", () => {
    if (adminView) adminView.validateSession();
    else openAdmin();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) hideAdmin();
    else openAdmin();
  });
} else {
  accountChannel?.addEventListener("message", async ({ data }) => {
    if (data !== "change") return;
    stopLobbyAgents();
    stopRoom();
    app.innerHTML = '<div class="boot" role="status">正在确认当前账号…</div>';
    const epoch = ++routeEpoch;
    try {
      await refreshSession();
    } catch {
      if (epoch !== routeEpoch) return;
      session = { ...session, user: null, rooms: [] };
    }
    if (epoch === routeEpoch) await route();
  });
  window.addEventListener("hashchange", route);
  window.addEventListener("pagehide", () => {
    stopLobbyAgents();
    stopRoom();
    routeEpoch++;
    sessionEpoch++;
  });
  window.addEventListener("pageshow", (event) => {
    if (event.persisted) void route();
  });
}
try {
  if (!adminPath) await refreshSession();
  await route();
} catch (error) {
  app.innerHTML =
    '<div class="boot boot-error"><p>暂时无法连接幕间。</p><button type="button">重新连接</button></div>';
  app
    .querySelector("button")
    .addEventListener("click", () => location.reload());
}
