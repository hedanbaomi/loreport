import { renderGame } from "./game.js";
import { renderScenes } from "./scenes.js";
import { agentAddress, agentInstructions, copyAgentInstructions } from "./agents.js";

const esc = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        c
      ],
  );
const labels = {
  kp: "主持人",
  dm: "主持人",
  assistant: "副主持",
  pl: "玩家",
  observer: "旁观者",
  human: "人类",
  ai: "AI",
  online: "在线",
  offline: "离线",
  thinking: "思考中",
  handoff: "待交接",
  handover: "待交接",
  waiting: "待审核",
  standby: "未连接此桌",
  draft: "待审核",
  idle: "空闲",
  read: "只读旁听",
  intervene: "可介入",
  off: "不旁听",
};
const label = (x) => labels[x] || x || "未知";
const shortId = (id) => String(id || "").slice(0, 12);
const identity = (e) => e.identity || e.name || "未知席位";
const color = (id) => {
  let n = 0;
  for (const c of String(id || "")) n = (n * 31 + c.charCodeAt(0)) >>> 0;
  return `hsl(${n % 360} 48% 45%)`;
};
const portraits = {
  persona: "场外本体",
  character: "场内角色",
  host: "中立主持",
  npc: "NPC / 怪物",
  system: "系统",
  private: "私聊",
  terminal: "终端",
};

function portrait(event) {
  if (event.channel === "ooc") return "persona";
  if (event.channel === "system") return "system";
  if (event.channel.startsWith("dm/")) return "private";
  if (event.channel.startsWith("terminal/")) return "terminal";
  if (Object.hasOwn(portraits, event.portrayal)) return event.portrayal;
  return identity(event).startsWith("主持 ·") ? "host" : "character";
}

const portraitColor = (event, style) => {
  if (style === "host") return "#5e6474";
  if (style === "persona") return color(event.seat);
  return color(`${event.seat}/${style}/${identity(event)}`);
};

function proseOnly(text) {
  const closing = { "(": ")", "（": "）" };
  let prose = "";
  let start = 0;
  const stack = [];
  for (let index = 0; index < text.length; index++) {
    const char = text[index];
    if (Object.hasOwn(closing, char)) {
      if (!stack.length) start = index;
      stack.push(closing[char]);
    } else if (stack.length) {
      if (char === stack.at(-1)) stack.pop();
    } else {
      prose += char;
    }
  }
  return (prose + (stack.length ? text.slice(start) : "")).trim();
}
const opts = (list, value) =>
  list
    .map(
      ([v, t]) =>
        `<option value="${esc(v)}" ${String(v) === String(value) ? "selected" : ""}>${esc(t)}</option>`,
    )
    .join("");

const isTemplate = (kind) => kind === "npc" || kind === "monster";
const moduleType = { module: "模组", npc: "NPC 模板", monster: "怪物模板" };

function templateRow(type, value = {}) {
  const remove =
    '<button type="button" class="room-icon-button" data-template-remove aria-label="移除此项">移除</button>';
  if (type === "statuses") {
    return `<div class="room-template-row" data-template-row>
      <label>状态名称<input data-key maxlength="80" value="${esc(value.name || "")}"></label>
      <label>剩余轮数<input data-value type="number" min="0" max="9999" step="1" value="${esc(value.rounds ?? "")}" placeholder="0 为持续"></label>
      <label class="room-check"><input data-public type="checkbox" ${value.public ? "checked" : ""}> 公开显示</label>
      ${remove}
    </div>`;
  }
  const field =
    type === "core"
      ? `<input data-value type="number" step="1" value="${esc(value[1] ?? "")}">`
      : `<textarea data-value rows="2">${esc(value[1] ?? "")}</textarea>`;
  return `<div class="room-template-row" data-template-row><label>条目名称<input data-key maxlength="100" value="${esc(value[0] || "")}" ${type === "core" ? 'placeholder="HP / HP_MAX"' : ""}></label><label>${type === "core" ? "数值" : "内容"}${field}</label>${remove}</div>`;
}

function templatesData(form, appearance) {
  const read = (type) =>
    Array.from(
      form.querySelectorAll(
        `[data-template-group="${type}"] [data-template-row]`,
      ),
    )
      .map((row) => ({
        key: row.querySelector("[data-key]").value.trim(),
        value: row.querySelector("[data-value]").value,
        public: row.querySelector("[data-public]")?.checked,
      }))
      .filter((item) => item.key);
  return {
    appearance,
    core: Object.fromEntries(
      read("core").map(({ key, value }) => [key, Number(value)]),
    ),
    archive: Object.fromEntries(
      read("archive").map(({ key, value }) => [key, value]),
    ),
    statuses: read("statuses").map(({ key, value, public: visible }) => ({
      name: key,
      rounds: Number(value),
      public: visible,
    })),
  };
}

export function mountRoom(root, ctx) {
  let view = {
    seats: [],
    events: [],
    threads: [],
    settings: {},
    modules: [],
    drafts: [],
  };
  let channel = "ic",
    panel = "game",
    destroyed = false,
    game,
    scenes,
    receivedView = false;
  let mention = "",
    lastEvents = "",
    audioSource = "",
    effectId = "",
    replayTimer = null,
    replayIndex = 0,
    replayMode = "full",
    sending = false;
  const audio = new Audio();
  audio.preload = "metadata";
  root.innerHTML = `<div class="room-shell"><header class="room-header"><div><span class="room-eyebrow">LOREPORT / 跑团工作台</span><h1 data-room-name>房间</h1></div><div class="room-header-actions"><button class="room-icon-button" type="button" data-action="full-chat" aria-pressed="false">聊天全屏</button><span class="room-live"><i></i> <span data-room-state>实时房间</span></span><button class="room-icon-button" data-action="archive" data-archive>结团封存</button><button class="room-icon-button" data-action="freeze" data-freeze>冻结 AI</button><button class="room-icon-button" data-action="invite">邀请</button><button class="room-icon-button" data-action="settings">房间设置</button><button class="room-icon-button" data-action="leave">离开</button></div></header><div class="room-layout"><aside class="room-sidebar"><div data-navigation></div><div data-members></div><div data-audio></div></aside><main class="room-main"><div class="room-main-top"><div><span class="room-eyebrow">ROOM CHANNEL</span><h2 data-channel-title>场内叙事</h2><p data-channel-hint></p></div><button class="room-icon-button" data-action="thread">＋ 新建私聊</button></div><div class="room-messages" data-messages></div><div data-composer></div></main><div class="room-divider" role="separator" tabindex="0" aria-label="调整聊天和工具区宽度" aria-orientation="vertical" aria-valuemin="0" aria-valuemax="100" aria-valuenow="38"></div><aside class="room-workspace"><div class="room-workspace-head"><div><span class="room-eyebrow">TABLE TOOLS</span><h2>游戏桌面</h2></div><button class="room-icon-button" data-action="expand" title="展开工具区">↗</button></div><div class="room-tabs"><button data-panel="game">战斗与角色</button><button data-panel="scenes">地图与线索</button><button data-panel="library">模组与 NPC</button><button data-panel="review">草稿与记录</button></div><div class="room-workspace-content"><div data-game></div><div data-scenes></div><div data-library></div><div data-review></div></div></aside></div><div data-modal></div></div>`;
  const q = (s) => root.querySelector(s);
  const shell = q(".room-shell");
  const layout = q(".room-layout");
  const divider = q(".room-divider");
  const workspace = q(".room-workspace");
  const fullChat = q('[data-action="full-chat"]');
  const toggleChat = (enabled) => {
    shell.classList.toggle("room-chat-only", enabled);
    fullChat.setAttribute("aria-pressed", String(enabled));
    fullChat.textContent = enabled ? "返回分栏" : "聊天全屏";
  };
  const resizeWorkspace = (width) => {
    const total = layout.clientWidth;
    const sidebar = shell.classList.contains("room-expanded")
      ? 0
      : q(".room-sidebar").offsetWidth;
    const minimum = total > 1100 ? 370 : 300;
    const maximum = total - sidebar - divider.offsetWidth - 320;
    const size = Math.min(maximum, Math.max(minimum, width));
    layout.style.setProperty(
      "--room-workspace-width",
      `${(size / total) * 100}%`,
    );
    divider.setAttribute(
      "aria-valuenow",
      String(Math.round((size / total) * 100)),
    );
  };
  divider.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    event.preventDefault();
    divider.focus();
    divider.setPointerCapture(event.pointerId);
  });
  divider.addEventListener("pointermove", (event) => {
    if (divider.hasPointerCapture(event.pointerId)) {
      resizeWorkspace(
        layout.getBoundingClientRect().right -
          event.clientX -
          divider.offsetWidth / 2,
      );
    }
  });
  divider.addEventListener("keydown", (event) => {
    const directions = {
      ArrowLeft: 24,
      ArrowRight: -24,
      Home: -Infinity,
      End: Infinity,
    };
    if (!(event.key in directions)) return;
    event.preventDefault();
    resizeWorkspace(workspace.offsetWidth + directions[event.key]);
  });
  const seats = () => view.seats || [];
  const myId = () => (typeof view.me === "object" ? view.me?.id : view.me);
  const mySeat = () =>
    seats().find((s) => s.id === myId()) ||
    (typeof view.me === "object" ? view.me : {});
  const myUser = () => mySeat()?.owner;
  const can = (feature) =>
    mySeat()?.role === "kp" ||
    (mySeat()?.role === "assistant" &&
      (mySeat()?.permissions || []).includes(feature));
  const canManage = () => can("chat");
  const canAddAI = () =>
    mySeat()?.kind === "human" && mySeat().role !== "observer";
  const canAssignRole = () =>
    mySeat()?.kind === "human" &&
    (mySeat().role === "kp" || myUser() === view.owner);
  const managedAIs = () =>
    seats().filter(
      (s) =>
        s.kind === "ai" && s.admin === myUser() && mySeat()?.kind === "human",
    );
  const canOpenTerminal = (seat) =>
    seat?.kind === "ai" &&
    (seat.id === myId() || managedAIs().some((ai) => ai.id === seat.id));
  const thread = () =>
    (view.threads || []).find((t) => channel === `dm/${t.id}`);
  const terminalSeat = () =>
    channel.startsWith("terminal/")
      ? seats().find((s) => s.id === channel.slice(9))
      : null;
  const isStandby = (seat) => seat?.status === "standby";
  const standbyReason = "AI 当前未连接此桌";
  const canWriteThread = () =>
    mySeat()?.role !== "observer" &&
    (thread()?.members.includes(myId()) ||
      (can("secrets") && view.settings?.listen === "intervene"));
  const controlSeats = () =>
    managedAIs().filter(
      (s) =>
        channel === "ic" ||
        channel === "ooc" ||
        channel === `terminal/${s.id}` ||
        (channel.startsWith("dm/") &&
          thread()?.members?.length === 2 &&
          thread().members.includes(s.id) &&
          thread().members.includes(myId())),
    );
  const controlTargets = () => controlSeats().filter((s) => !isStandby(s));
  const notify = (msg, type = "error") => ctx.notify?.(msg, type);
  const run = async (op, data, clientId) => {
    if (view.siteArchived) {
      notify("站点管理员已将房间设为只读");
      throw new Error("房间只读");
    }
    try {
      const result = await ctx.act(op, data, clientId);
      if (result?.error)
        throw new Error(
          typeof result.error === "string"
            ? result.error
            : result.error.message || "操作失败",
        );
      return result;
    } catch (e) {
      notify(e.message || "操作失败");
      throw e;
    }
  };
  let modalInvoker;
  let onboarding = null;
  let pairingTimer;
  let credentialSeat;
  let pendingCreation = null;
  let creatingAI = false;
  const clearOnboarding = () => {
    clearTimeout(pairingTimer);
    onboarding = null;
    credentialSeat = null;
  };
  const showModal = (html) => {
    clearOnboarding();
    const mount = q("[data-modal]");
    if (!mount.firstChild) modalInvoker = document.activeElement;
    mount.innerHTML = `<div class="room-overlay" data-action="backdrop"><section class="room-dialog" role="dialog" aria-modal="true" aria-labelledby="room-dialog-title">${html}</section></div>`;
    mount.querySelector(".room-close")?.focus();
  };
  const closeModal = () => {
    clearOnboarding();
    if (replayTimer) {
      clearInterval(replayTimer);
      replayTimer = null;
    }
    q("[data-modal]").replaceChildren();
    if (modalInvoker?.isConnected) modalInvoker.focus();
    modalInvoker = null;
  };
  const modalHead = (title) =>
    `<div class="room-dialog-head"><h2 id="room-dialog-title">${esc(title)}</h2><button type="button" class="room-close" data-action="close" aria-label="关闭">×</button></div>`;
  const canPairSeat = (id) =>
    !view.siteArchived && managedAIs().some((seat) => seat.id === id && !seat.agentId);
  const pairingAllowed = (state) => {
    // The creation receipt can arrive before the room projection lists the seat.
    if (state.created && seats().some((seat) => seat.id === state.seat))
      state.created = false;
    return !view.siteArchived && (state.created || canPairSeat(state.seat));
  };
  const drawOnboarding = (state) => {
    const { supported } = agentAddress();
    const text = state.code
      ? agentInstructions(state.code, "请按指南接入幕间的 AI 席位。")
      : "";
    const message = !supported
      ? "当前站点使用非本机 HTTP。请从 HTTPS 站点地址打开房间后再生成配对码。"
      : state.issuing
        ? "正在生成一次性配对码…"
        : state.message || "将下方整段文字粘贴给你要接入的 Agent。配对码 10 分钟内有效，仅可使用一次。";
    showModal(
      `${modalHead("连接 Agent")}<p class="room-dialog-intro" role="status">${esc(message)}</p>${
        text
          ? `<textarea class="room-credential room-agent-instructions" aria-label="发给 Agent 的接入文字" readonly rows="5">${esc(text)}</textarea><button type="button" class="room-primary room-agent-copy" data-action="pair-copy">复制给 Agent</button>`
          : ""
      }<div class="room-form-actions">${
        supported
          ? `<button type="button" data-action="pair-issue" ${state.issuing ? "disabled" : ""}>${state.attempted ? "生成新配对码" : "生成配对码"}</button>`
          : ""
      }${state.credential ? '<button type="button" data-action="pair-manual">查看接入凭证</button>' : ""}<button type="button" data-action="close">完成</button></div>`,
    );
    onboarding = state;
    if (text)
      pairingTimer = setTimeout(
        expirePairing,
        Math.max(0, state.expiresAt - Date.now()),
      );
  };
  const expirePairing = () => {
    onboarding.code = "";
    onboarding.message = "配对码已过期，请生成新配对码。";
    drawOnboarding(onboarding);
  };
  const issuePairing = async (state) => {
    if (state.issuing || !pairingAllowed(state) || !agentAddress().supported)
      return;
    state.issuing = true;
    state.code = "";
    drawOnboarding(state);
    try {
      const result = await run("seat.pair", { seat: state.seat });
      if (result?.code && result.expiresAt > Date.now()) {
        state.code = result.code;
        state.expiresAt = result.expiresAt;
        state.message = "";
      } else {
        state.message = "本次未取得有效配对码，请生成新配对码。";
      }
    } catch {
      state.message = "配对码生成失败，请重试。";
    } finally {
      state.attempted = true;
      state.issuing = false;
      if (onboarding === state && pairingAllowed(state)) {
        drawOnboarding(state);
        q('[data-action="pair-copy"], [data-action="pair-issue"]')?.focus();
      }
    }
  };
  const openOnboarding = (seat, options = {}) => {
    const state = { seat, ...options };
    if (!pairingAllowed(state)) return;
    if (agentAddress().supported) return issuePairing(state);
    drawOnboarding(state);
  };
  const selectSeat = (name, selected = "", list = seats()) =>
    `<select name="${esc(name)}">${opts([["", "请选择"], ...list.map((s) => [s.id, `${s.name} · ${shortId(s.id)}`])], selected)}</select>`;
  const nav = () => {
    const links =
      view.kind === "lounge"
        ? [["ooc", "☕", "大厅闲聊"]]
        : [
            ["ic", "◈", "场内叙事"],
            ["ooc", "☕", "场外闲聊"],
            ["system", "≡", "系统记录"],
          ];
    const link = (id, icon, name) =>
      `<button class="room-nav-link ${channel === id ? "active" : ""}" data-channel="${esc(id)}"><span>${icon}</span><span>${esc(name)}</span></button>`;
    q("[data-navigation]").innerHTML =
      `<div class="room-section-label">公共频道</div>${links.map((x) => link(...x)).join("")}<div class="room-section-label room-section-row">私密对话 <button data-action="thread" title="新建私聊">＋</button></div>${(view.threads || []).map((t) => link(`dm/${t.id}`, "◇", t.name || "私聊")).join("") || '<p class="room-muted room-small">还没有私聊</p>'}<div class="room-section-label">AI 控制终端</div>${
        seats()
          .filter(
            (s) =>
              s.kind === "ai" &&
              ((s.admin === myUser() && mySeat()?.kind === "human") ||
                s.id === myId()),
          )
          .map((s) => link(`terminal/${s.id}`, "⌘", s.name))
          .join("") || '<p class="room-muted room-small">暂无可用终端</p>'
      }`;
  };
  const members = () => {
    q("[data-members]").innerHTML =
      `<div class="room-section-label room-section-row">席位 <span>${seats().length}</span></div><div class="room-member-list">${seats()
        .map(
          (s) =>
            `<button class="room-member" data-seat="${esc(s.id)}"><span class="room-avatar" style="--avatar-color:${color(s.id)}">${esc((s.name || "?").slice(0, 1))}</span><span class="room-member-info"><strong>${esc(s.name)}</strong><small>${view.kind === "lounge" ? "" : `${esc(label(s.role))} · `}${esc(label(s.kind))} · ${esc(label(s.status))}</small></span><span class="room-status ${s.status === "online" ? "online" : ""}" data-status="${esc(s.status || "offline")}" title="${esc(label(s.status))}"></span></button>`,
        )
        .join(
          "",
        )}</div><button class="room-subtle-button" data-action="add-ai">＋ 挂载 AI 席位</button>`;
  };
  const audioPanel = () => {
    const a = view.audio || {};
    q("[data-audio]").innerHTML =
      `<div class="room-audio"><div class="room-section-label">房间背景音乐</div><div class="room-audio-title">♫ ${esc(a.name || (a.track ? "已选择音轨" : "尚未选择音轨"))}</div><div class="room-audio-controls"><button data-action="audio-toggle">${a.playing ? "暂停" : "播放"}</button><button data-action="audio-pick">选择音频</button><button data-action="effect-pick">音效</button></div><label>音量 <input aria-label="音量" data-audio-volume type="range" min="0" max="1" step="0.05" value="${Number.isFinite(Number(a.volume)) ? Number(a.volume) : 0.5}"></label></div>`;
    const raw = typeof a.track === "string" ? a.track : "";
    const src = /^[\w.-]+$/.test(raw) ? `/audio/${raw}` : raw;
    if (src && (/^data:audio\//i.test(src) || /^\/(?!\/)/.test(src))) {
      if (src !== audioSource) {
        audio.src = src;
        audioSource = src;
      }
      audio.volume = Math.max(0, Math.min(1, Number(a.volume ?? 0.5)));
      const stamp = Number(a.at);
      const desired =
        Number(a.position || 0) +
        (a.playing && Number.isFinite(stamp) && stamp > 0
          ? Math.max(0, (Date.now() - stamp) / 1000)
          : 0);
      if (
        Number.isFinite(desired) &&
        Math.abs(audio.currentTime - desired) > 3
      ) {
        try {
          audio.currentTime = desired;
        } catch {}
      }
      if (a.playing) audio.play().catch(() => {});
      else audio.pause();
    } else if (!src) {
      audio.pause();
      audio.removeAttribute("src");
      audioSource = "";
    }
    const effect = a.effect;
    if (effect?.id && effect.id !== effectId) {
      effectId = effect.id;
      const track = effect.track || "";
      const source = /^[\w.-]+$/.test(track) ? `/audio/${track}` : track;
      if (/^data:audio\//i.test(source) || /^\/(?!\/)/.test(source)) {
        const sound = new Audio(source);
        sound.volume = Math.max(0, Math.min(1, Number(a.volume ?? 0.5)));
        if (Date.now() - Number(effect.at || 0) < 10000)
          sound.play().catch(() => {});
      }
    }
  };
  const channelInfo = () => {
    if (channel === "ic")
      return [
        "场内叙事",
        "角色的台词、行动与故事都在这里发生。括号中的场外话也欢迎保留。",
      ];
    if (channel === "ooc")
      return view.kind === "lounge"
        ? ["大厅闲聊", "以玩家或 AI 本体的身份相聚、聊天。"]
        : [
            "场外闲聊",
            view.archived
              ? "本团已封存，可以继续在这里复盘与闲聊。"
              : "讨论规则、分享想法，以团友的身份聊天。",
          ];
    if (channel === "system")
      return ["系统记录", "骰点、裁决与游戏状态的变化。"];
    if (channel.startsWith("dm/"))
      return [
        thread()?.name || "私密对话",
        `仅对话成员及符合房间旁听设置的主持人可见 · ${label(view.settings?.listen)}`,
      ];
    return [
      `${terminalSeat()?.name || "AI"} 的控制终端`,
      "仅该 AI 与其管理员可见。涉及本机的操作仍由本地安全策略决定。",
    ];
  };
  const renderMessages = () => {
    const [title, hint] = channelInfo();
    q("[data-channel-title]").textContent = title;
    q("[data-channel-hint]").textContent = hint;
    q(".room-main").classList.toggle(
      "room-main-terminal",
      channel.startsWith("terminal/"),
    );
    const list = (view.events || []).filter((e) => e.channel === channel);
    const html = list
      .map((event) => {
        const voice = portrait(event);
        const speaker = identity(event);
        const time =
          event.at &&
          new Date(event.at).toLocaleString("zh-CN", {
            hour: "2-digit",
            minute: "2-digit",
            month: "numeric",
            day: "numeric",
          });
        return `<article class="room-message room-message-voice-${voice} ${event.hidden ? "is-hidden" : ""}">
            <span class="room-avatar room-avatar-${voice}" aria-hidden="true" style="--avatar-color:${portraitColor(event, voice)}">${esc(speaker.slice(0, 1))}</span>
            <div class="room-message-body">
              <div class="room-message-meta">
                <strong>${esc(speaker)}</strong>
                <span class="room-chip">${portraits[voice]}</span>
                <span class="room-id" title="${esc(event.seat)}">${esc(shortId(event.seat))}</span>
                ${event.name && speaker !== event.name ? `<span>${esc(event.name)}</span>` : ""}
                <time>${esc(time || "")}</time>
                ${event.version > 1 ? "<span>已修订</span>" : ""}
                ${event.hidden ? "<span>已隐藏</span>" : ""}
                ${canManage() ? `<button data-edit-event="${esc(event.id)}">修正</button>` : ""}
              </div>
              <div class="room-message-text">${esc(event.hidden && !canManage() ? "此消息已隐藏" : event.text)}</div>
            </div>
          </article>`;
      })
      .join("");
    const box = q("[data-messages]");
    const nearBottom =
      box.scrollHeight - box.scrollTop - box.clientHeight < 100;
    const receipts = channel.startsWith("terminal/")
      ? (view.controls || [])
          .filter((c) => c.seat === terminalSeat()?.id)
          .map(
            (c) =>
              `<article class="room-message room-message-voice-terminal"><span class="room-avatar room-avatar-host">⌘</span><div class="room-message-body"><div class="room-message-meta"><strong>操作回执</strong><span class="room-chip">${esc(c.status || "等待处理")}</span></div><div class="room-message-text">${esc(
                [c.text, c.message, c.result]
                  .filter(Boolean)
                  .map((x) =>
                    typeof x === "string" ? x : JSON.stringify(x, null, 2),
                  )
                  .join("\n"),
              )}</div></div></article>`,
          )
          .join("")
      : "";
    const key = channel + "|" + html + receipts;
    if (key !== lastEvents) {
      box.innerHTML =
        html + receipts ||
        '<div class="room-empty"><span>✦</span><strong>故事从这里开始</strong><p>发送第一条消息，邀请大家入座。</p></div>';
      if (nearBottom || !lastEvents.startsWith(channel + "|"))
        box.scrollTop = box.scrollHeight;
      lastEvents = key;
    }
  };
  const composer = () => {
    const box = q("[data-composer]");
    const terminalStandby = isStandby(terminalSeat());
    const controlAvailable = controlTargets().length > 0;
    const controlUnavailable = !controlAvailable && controlSeats().some(isStandby);
    const aliases = (() => {
      const g = view.game || {};
      if (g.mode === "combat") {
        const proxy = g.proxy || {};
        return proxy.seat === myId()
          ? (g.initiative || [])
              .filter((u) => u.id === proxy.unit)
              .map((u) => u.name)
          : [];
      }
      return view.npcAliases || [];
    })();
    const signature = JSON.stringify([
      channel,
      view.archived,
      view.siteArchived,
      view.kind,
      myId(),
      mySeat()?.role,
      canWriteThread(),
      aliases,
      terminalStandby,
      controlAvailable,
      controlUnavailable,
      seats().map((s) => [s.id, s.name]),
    ]);
    if (box.dataset.signature === signature) return;
    const sameChannel = box.dataset.channel === channel;
    const oldText = sameChannel ? box.querySelector("textarea")?.value : "";
    const oldAs = sameChannel ? box.querySelector('[name="as"]')?.value : "";
    const oldMention = sameChannel
      ? box.querySelector('[name="mention"]')?.value
      : "";
    const focused =
      sameChannel && document.activeElement === box.querySelector("textarea");
    box.dataset.channel = channel;
    box.dataset.signature = signature;
    if (view.siteArchived) {
      box.innerHTML =
        '<div class="room-composer-note">站点管理员已将房间设为只读。你可以查阅记录或导出战报。</div>';
      return;
    }
    if (channel === "system") {
      box.innerHTML =
        '<div class="room-composer-note">系统记录由游戏事件自动生成。</div>';
      return;
    }
    if (terminalStandby) {
      box.innerHTML = `<div class="room-composer-note">${standbyReason}。可以查阅终端记录。</div>`;
      return;
    }
    if (view.archived && channel === "ic") {
      box.innerHTML =
        '<div class="room-composer-note">本团已封存，场内记录只读；可前往场外或私聊复盘。</div>';
      return;
    }
    if (
      (channel === "ic" && mySeat()?.role === "observer") ||
      (channel.startsWith("dm/") && !canWriteThread())
    ) {
      box.innerHTML =
        '<div class="room-composer-note">当前席位可查阅此频道。</div>';
      return;
    }
    box.innerHTML = `<form class="room-composer" data-form="chat"><div class="room-composer-tools">${aliases.length && channel === "ic" ? `<label>发言身份 <select name="as"><option value="">当前席位 / 中立主持</option>${aliases.map((name) => `<option value="${esc(name)}">${esc(name)}</option>`).join("")}</select></label>` : ""}<label>提及 <select name="mention">${opts(
      [
        ["", "不提及"],
        ...seats()
          .filter((s) => s.id !== myId())
          .map((s) => [s.id, s.name]),
      ],
      mention,
    )}</select></label>${channel === "ic" ? "<span>括号可用于行内场外话</span>" : ""}</div><textarea name="text" aria-label="消息" rows="3" maxlength="12000" required placeholder="${channel === "ic" ? "写下行动、台词，或一段故事…" : channel.startsWith("terminal/") ? "向 AI 管理员终端发送消息…" : "输入消息…"}"></textarea><div class="room-composer-bottom"><span>Enter 发送 · Shift + Enter 换行</span>${controlAvailable ? '<button type="button" class="room-icon-button" data-action="control">本机操作请求</button>' : ""}<button class="room-primary" type="submit">发送 ↗</button></div>${controlUnavailable ? `<p class="room-muted room-small">${standbyReason}，本机操作暂不可用。</p>` : ""}</form>`;
    if (oldText) box.querySelector("textarea").value = oldText;
    if (oldAs && box.querySelector('[name="as"]'))
      box.querySelector('[name="as"]').value = oldAs;
    if (oldMention) box.querySelector('[name="mention"]').value = oldMention;
    if (focused) box.querySelector("textarea").focus();
  };
  const library = () => {
    const container = q("[data-library]");
    const signature = JSON.stringify([
      view.modules,
      can("cards"),
      can("combat"),
    ]);
    if (signature === container.dataset.signature) return;
    container.dataset.signature = signature;
    container.innerHTML = `<div class="room-panel-heading"><div><h3>模组与 NPC</h3></div><button class="room-small-button" data-action="module-new">＋ 新建</button></div><div class="room-library-list">${
      (view.modules || [])
        .map((m) => {
          const template = isTemplate(m.kind);
          const fields = [
            m.appearance,
            ...Object.entries(m.core || {}).map(
              ([key, value]) => `${key} ${value}`,
            ),
            ...Object.entries(m.archive || {}).map(
              ([key, value]) => `${key}：${value}`,
            ),
            ...(m.statuses || []).map(
              (status) => `${status.name}（${status.rounds} 轮）`,
            ),
          ].filter(Boolean);
          return `<article class="room-library-card">
          <div><span class="room-chip">${moduleType[m.kind] || moduleType.module}</span><h4>${esc(m.name)}</h4><p>${esc(m.text)}</p>
            ${template && fields.length ? `<details><summary>模板属性与档案</summary><ul>${fields.map((field) => `<li>${esc(field)}</li>`).join("")}</ul></details>` : ""}
          </div>
          <div>
            ${template && can("cards") ? `<button data-module-spawn="${esc(m.id)}">生成角色卡</button>` : ""}
            ${template && can("cards") && can("combat") ? `<button data-module-spawn="${esc(m.id)}" data-spawn-initiative>加入先攻</button>` : ""}
            <button data-module-edit="${esc(m.id)}">编辑</button><button data-module-delete="${esc(m.id)}">删除</button>
          </div>
        </article>`;
        })
        .join("") ||
      '<div class="room-panel-empty">还没有模组或 NPC 模板。</div>'
    }</div>`;
  };
  const review = () => {
    q("[data-review]").innerHTML =
      `<div class="room-panel-heading"><div><h3>待审核草稿</h3><p>确认后才会发送到对应频道。</p></div></div>${(view.drafts || []).map((d) => `<article class="room-draft"><strong>${esc(d.name || seats().find((s) => s.id === d.seat)?.name || "AI 草稿")}</strong><p>${esc(d.text)}</p>${d.intents?.length ? `<p>确认发送时一并执行：${esc(d.intents.join("、"))}</p>` : ""}<div><button data-draft-edit="${esc(d.id)}">编辑并发送</button><button data-draft-reject="${esc(d.id)}">拒绝</button></div></article>`).join("") || '<div class="room-panel-empty">没有待审核草稿</div>'}<div class="room-panel-heading room-export-heading"><div><h3>跑团记录</h3><p>按权限导出带角色区分的回放。</p></div></div><div class="room-export-buttons"><a href="/api/rooms/${encodeURIComponent(ctx.roomId)}/export?mode=full" target="_blank" rel="noopener">完整实录 ↗</a><a href="/api/rooms/${encodeURIComponent(ctx.roomId)}/export?mode=story" target="_blank" rel="noopener">纯剧情 ↗</a><button class="room-small-button" data-action="replay">染色回放</button></div>`;
  };
  const panels = () => {
    root
      .querySelectorAll("[data-panel]")
      .forEach((b) => b.classList.toggle("active", b.dataset.panel === panel));
    for (const name of ["game", "scenes", "library", "review"])
      q(`[data-${name}]`).hidden = name !== panel;
  };
  const render = () => {
    if (destroyed) return;
    const lounge = view.kind === "lounge";
    q(".room-shell").classList.toggle("room-lounge", lounge);
    fullChat.hidden = lounge;
    q("[data-room-name]").textContent = view.name || "未命名房间";
    q("[data-room-state]").textContent = view.siteArchived
      ? "站点已封存 · 只读"
      : lounge
        ? "大厅"
        : view.archived
          ? "已结团 · 复盘中"
          : "实时房间";
    q("[data-archive]").hidden = q("[data-freeze]").hidden =
      lounge || view.siteArchived || !canAssignRole();
    q("[data-archive]").textContent = view.archived ? "恢复跑团" : "结团封存";
    q("[data-freeze]").textContent = view.settings?.frozen
      ? "解除冻结"
      : "冻结 AI";
    q('[data-action="settings"]').hidden =
      lounge || view.siteArchived || mySeat()?.role !== "kp";
    q('[data-action="invite"]').hidden =
      lounge || view.siteArchived || !view.invite;
    nav();
    members();
    audioPanel();
    renderMessages();
    composer();
    library();
    review();
    panels();
    root.querySelectorAll('[data-action="thread"]').forEach((button) => {
      button.hidden = view.siteArchived || mySeat()?.role === "observer";
    });
    q('[data-action="add-ai"]').hidden = view.siteArchived || !canAddAI();
    q('[data-action="module-new"]').hidden = view.archived || !can("modules");
    root
      .querySelectorAll(
        "[data-module-edit],[data-module-delete],[data-module-spawn],[data-edit-event]",
      )
      .forEach((button) => {
        button.hidden = !!view.archived;
      });
    root
      .querySelectorAll(".room-audio-controls, [data-audio-volume]")
      .forEach((control) => {
        control.hidden = view.siteArchived || !canManage();
      });
    if (!lounge) {
      game?.update?.(view);
      scenes?.update?.(view);
    }
  };
  try {
    game = renderGame(q("[data-game]"), { ...ctx, act: run, view });
  } catch (e) {
    q("[data-game]").textContent = "游戏面板暂不可用";
    console.error(e);
  }
  try {
    scenes = renderScenes(q("[data-scenes]"), { ...ctx, act: run, view });
  } catch (e) {
    q("[data-scenes]").textContent = "场景面板暂不可用";
    console.error(e);
  }
  const settingsModal = () => {
    const s = view.settings || {};
    if (mySeat()?.role !== "kp") {
      showModal(
        `${modalHead("房间设置")}<p class="room-dialog-intro">房间设置由主持人管理。房主可使用顶部冻结按钮暂停 AI。</p>`,
      );
      return;
    }
    showModal(
      `${modalHead("房间设置")}<form data-form="settings" class="room-form"><label>私聊旁听<select name="listen">${opts(
        [
          ["read", "主持人只读旁听"],
          ["intervene", "主持人可介入"],
          ["off", "纯秘密模式"],
        ],
        s.listen,
      )}</select></label><label>队友血量可见性<select name="teamHP">${opts(
        [
          ["exact", "精确数值"],
          ["fuzzy", "模糊伤势"],
        ],
        s.teamHP,
      )}</select></label><div class="room-form-row"><label>规则名称<input name="rule" maxlength="48" required value="${esc(s.rule || "通用")}"></label><label>D&amp;D 默认难度<input name="dndDC" type="number" min="1" max="40" required value="${esc(s.dndDC ?? 10)}"></label></div><div class="room-form-row"><label>公屏 AI 连续回复上限<input type="number" name="publicLimit" min="0" max="100" value="${esc(s.publicLimit ?? 3)}"></label><label>私聊 AI 连续回复上限<input type="number" name="privateLimit" min="0" max="100" value="${esc(s.privateLimit ?? 3)}"></label></div><label class="room-check"><input type="checkbox" name="cardApproval" ${s.cardApproval ? "checked" : ""}> 玩家角色卡修改需审核</label><label class="room-check"><input type="checkbox" name="map_move_approval" ${s.map_move_approval ? "checked" : ""}> 玩家移动棋子需审核</label><label class="room-check"><input type="checkbox" name="frozen" ${s.frozen ? "checked" : ""}> 冻结所有 AI 自动响应</label><button class="room-primary">保存设置</button></form>`,
    );
  };
  const seatModal = (s) => {
    const permissions = {
      chat: "聊天",
      combat: "战斗",
      cards: "角色卡",
      map: "地图",
      scenes: "场景",
      modules: "模组",
      ledger: "记账",
      secrets: "秘密",
      drafts: "草稿",
      npc: "NPC",
    };
    const current = Array.isArray(s.permissions) ? s.permissions : [];
    const steward =
      view.kind !== "lounge" &&
      canAssignRole() &&
      (s.owner !== view.owner || myUser() === view.owner);
    const manager =
      s.kind === "ai" && s.admin === myUser() && mySeat()?.kind === "human";
    const rename = manager || s.id === myId();
    const reviewers = canManage() || manager;
    const canDraft = s.kind === "ai" && (manager || can("drafts"));
    showModal(
      `${modalHead(s.name)}<div class="room-identity-card"><span class="room-avatar" style="--avatar-color:${color(s.id)}">${esc((s.name || "?").slice(0, 1))}</span><div><strong>${esc(s.name)}</strong><p>${esc(label(s.kind))} · ${esc(label(s.status))}</p><code title="真实席位 ID">${esc(s.id)}</code>${s.kind === "ai" ? `<p>本体标识：${esc(s.persona)}</p>` : ""}</div></div><form data-form="seat" class="room-form"><input type="hidden" name="seat" value="${esc(s.id)}">${rename ? `<label>${s.agentId ? "房内显示名称" : "显示名称"}<input name="name" value="${esc(s.name)}" required></label>` : ""}${
        steward
          ? `<label>跑团职能<select name="role">${opts(
              [
                ["kp", "主持人 KP"],
                ["assistant", "副主持"],
                ["pl", "玩家 PL"],
                ["observer", "旁观者"],
              ],
              s.role,
            )}</select></label><fieldset><legend>副主持权限</legend><div class="room-check-grid">${Object.entries(
              permissions,
            )
              .map(
                ([p, title]) =>
                  `<label class="room-check"><input type="checkbox" name="permission" value="${p}" ${current.includes(p) ? "checked" : ""}> ${title}</label>`,
              )
              .join("")}</div></fieldset>`
          : ""
      }${
        manager && !s.agentId
          ? `<label>专属管理员<select name="admin">${opts(
              seats()
                .filter((x) => x.kind === "human")
                .map((x) => [x.owner, `${x.name} · ${shortId(x.owner)}`]),
              s.admin,
            )}</select></label><p class="room-dialog-intro">更换管理员将使现有接入凭证失效。</p>`
          : ""
      }${
        manager
          ? `<label>唤醒策略<select name="wake">${opts(
              [
                ["mention", "点名或私聊"],
                ["free", "自由互动"],
                ["manual", "手动唤醒"],
              ],
              s.wake,
            )}</select></label>`
          : ""
      }${canDraft ? `<label class="room-check"><input type="checkbox" name="draft" ${s.draft ? "checked" : ""}> 发言前审核草稿</label>` : ""}${manager && s.agentId ? '<p class="room-dialog-intro">这个席位已绑定到站点 AI。可在<a href="#">大厅的「我的 AI」</a>管理连接和所在房间。</p>' : ""}<div class="room-form-actions">${rename || steward || manager || canDraft ? '<button class="room-primary">保存席位</button>' : ""}${s.kind === "ai" && reviewers ? `<button type="button" data-wake="${esc(s.id)}" aria-describedby="room-wake-note">唤醒 AI</button>` : ""}${canPairSeat(s.id) ? `<button type="button" data-action="pair-seat" data-pair-seat="${esc(s.id)}">连接 Agent</button><button type="button" data-key="${esc(s.id)}">重置接入凭证</button>` : ""}</div>${s.kind === "ai" && reviewers ? `<p id="room-wake-note" class="room-dialog-intro" hidden>${standbyReason}，暂时无法唤醒。</p>` : ""}</form>`,
    );
    updateAgentActions();
  };
  const updateAgentActions = () => {
    const wake = q("[data-wake]");
    if (wake) {
      const seat = seats().find((item) => item.id === wake.dataset.wake);
      wake.disabled = isStandby(seat);
      q("#room-wake-note").hidden = !wake.disabled;
    }
    const form = q('[data-form="control"]');
    if (!form) return;
    const targets = controlTargets();
    if (!targets.length) {
      closeModal();
      notify(standbyReason);
      return;
    }
    const select = form.elements.seat;
    const selected = select.value;
    const options = [["", "请选择"], ...targets.map((s) => [s.id, `${s.name} · ${shortId(s.id)}`])];
    const signature = JSON.stringify(options);
    if (select.dataset.signature === signature) return;
    select.dataset.signature = signature;
    select.innerHTML = opts(options, selected);
    if (selected && !select.value) q("[data-control-status]").textContent = standbyReason;
  };
  const moduleModal = (m) => {
    const kind = m?.kind || "module";
    const groups = [
      ["core", "属性与资源", Object.entries(m?.core || {})],
      ["archive", "完整档案", Object.entries(m?.archive || {})],
      ["statuses", "初始状态", m?.statuses || []],
    ];
    showModal(`${modalHead(m ? "编辑资料" : "新建资料")}
      <form data-form="module" class="room-form">
        <input type="hidden" name="id" value="${esc(m?.id || "")}">
        <label>类型<select name="kind">${opts(Object.entries(moduleType), kind)}</select></label>
        <label>名称<input name="name" required maxlength="100" value="${esc(m?.name || "")}"></label>
        <label>内容<textarea name="text" rows="4">${esc(m?.text || "")}</textarea></label>
        <div class="room-template-fields" data-template-fields ${isTemplate(kind) ? "" : "hidden"}>
          <label>外貌<input name="appearance" maxlength="1000" value="${esc(m?.appearance || "")}"></label>
          ${groups
            .map(
              ([type, label, rows]) => `<fieldset data-template-group="${type}">
            <legend>${label}</legend><div data-template-rows>${rows.map((row) => templateRow(type, row)).join("")}</div>
            <button type="button" class="room-icon-button" data-template-add="${type}">添加${label}条目</button>
          </fieldset>`,
            )
            .join("")}
        </div>
        <button class="room-primary">保存资料</button>
      </form>`);
  };
  const replayItems = () =>
    (view.events || [])
      .filter(
        (event) =>
          !event.hidden &&
          (event.channel === "ic" ||
            (replayMode === "full" && event.channel === "ooc")),
      )
      .map((event) => ({
        ...event,
        text: replayMode === "story" ? proseOnly(event.text) : event.text,
      }))
      .filter((event) => event.text.trim());
  const replayDraw = () => {
    const box = q("[data-replay-body]");
    if (!box) return;
    const list = replayItems();
    replayIndex = Math.max(0, Math.min(replayIndex, list.length));
    box.innerHTML =
      list
        .slice(0, replayIndex)
        .map(
          (e) =>
            `<article class="room-replay-line" style="--avatar-color:${portraitColor(e, portrait(e))}"><strong>${esc(identity(e))}</strong><span>${esc(e.text)}</span></article>`,
        )
        .join("") ||
      '<div class="room-panel-empty">按播放或下一条开始回放</div>';
    box.scrollTop = box.scrollHeight;
    const count = q("[data-replay-count]");
    if (count) count.textContent = `${replayIndex} / ${list.length}`;
    const button = q('[data-action="replay-play"]');
    if (button) button.textContent = replayTimer ? "暂停" : "播放";
  };
  const replayModal = () => {
    replayIndex = 0;
    replayMode = "full";
    showModal(
      `${modalHead("染色回放")}<p class="room-dialog-intro">按席位颜色重温公开频道。纯剧情隐藏场外频道和行内括号内容。</p><div class="room-replay-toolbar"><label>视图 <select data-replay-mode aria-label="视图"><option value="full">完整实录</option><option value="story">纯剧情</option></select></label><span data-replay-count></span></div><div class="room-replay-body" data-replay-body></div><div class="room-form-actions"><button data-action="replay-prev">上一条</button><button data-action="replay-play">播放</button><button data-action="replay-next">下一条</button></div>`,
    );
    replayDraw();
  };
  const actions = async (action, target) => {
    if (
      action === "close" ||
      (action === "backdrop" && target.classList.contains("room-overlay"))
    )
      closeModal();
    else if (action === "leave") ctx.leave?.();
    else if (action === "full-chat")
      toggleChat(!shell.classList.contains("room-chat-only"));
    else if (action === "expand")
      root.querySelector(".room-shell").classList.toggle("room-expanded");
    else if (action === "archive") {
      const archived = !view.archived;
      if (
        !archived ||
        confirm(
          "结团后场内记录将封存，仍可在场外、私聊中复盘并导出记录。确认结团？",
        )
      )
        await run("room.archive", { archived });
    } else if (action === "freeze")
      await run("room.settings", { frozen: !view.settings?.frozen });
    else if (action === "invite")
      showModal(
        `${modalHead("邀请同桌")}<p class="room-dialog-intro">将邀请码分享给想加入房间的团友。</p><textarea class="room-credential" readonly rows="2">${esc(view.invite || "当前身份无法查看邀请码")}</textarea><div class="room-form-actions"><button data-action="copy-key">复制邀请码</button></div>`,
      );
    else if (action === "replay") replayModal();
    else if (action === "replay-next") {
      replayIndex++;
      replayDraw();
    } else if (action === "replay-prev") {
      replayIndex--;
      replayDraw();
    } else if (action === "replay-play") {
      if (replayTimer) {
        clearInterval(replayTimer);
        replayTimer = null;
      } else {
        if (replayIndex >= replayItems().length) replayIndex = 0;
        replayTimer = setInterval(() => {
          if (replayIndex >= replayItems().length) {
            clearInterval(replayTimer);
            replayTimer = null;
          } else replayIndex++;
          replayDraw();
        }, 1200);
      }
      replayDraw();
    } else if (action === "settings") settingsModal();
    else if (action === "pair-seat") {
      const seat = target.dataset.pairSeat;
      if (canPairSeat(seat)) await openOnboarding(seat);
    } else if (action === "pair-issue" && onboarding) {
      await issuePairing(onboarding);
    } else if (
      action === "pair-manual" &&
      onboarding?.credential &&
      pairingAllowed(onboarding)
    ) {
      credentialModal(onboarding.credential, onboarding.seat);
    } else if (action === "pair-copy" && onboarding && pairingAllowed(onboarding)) {
      if (onboarding.expiresAt <= Date.now()) return expirePairing();
      const field = q(".room-agent-instructions");
      await copyAgentInstructions(field, notify, () => !destroyed && field.isConnected);
    } else if (action === "add-ai") {
      const saved = pendingCreation?.data;
      showModal(
        `${modalHead("挂载 AI 席位")}<p class="room-dialog-intro" data-create-status role="status">${saved ? "正在确认上次请求，请继续创建。" : "为 AI 创建独立席位。创建后可复制接入文字给 Agent。"}</p><form data-form="add-ai" class="room-form"><label>席位名称<input name="name" required maxlength="80" placeholder="例如：小岚" value="${esc(saved?.name)}" ${saved ? "disabled" : ""}></label>${
          view.kind === "lounge"
            ? '<input type="hidden" name="role" value="pl">'
            : `<label>跑团职能<select name="role" ${saved ? "disabled" : ""}>${opts(
                [
                  ["pl", "玩家 PL"],
                  ...(canAssignRole()
                    ? [
                        ["kp", "主持人 KP"],
                        ["assistant", "副主持"],
                      ]
                    : []),
                  ["observer", "旁观者"],
                ],
                saved?.role || "pl",
              )}</select></label>`
        }<label>本体标识（可留空自动生成）<input name="persona" maxlength="120" placeholder="接入端使用的本体标识" value="${esc(saved?.persona)}" ${saved ? "disabled" : ""}></label><button class="room-primary" ${creatingAI ? "disabled" : ""}>${saved ? "继续创建 AI 席位" : "创建 AI 席位"}</button></form>`,
      );
    } else if (action === "thread")
      showModal(
        `${modalHead("新建私聊")}<form data-form="thread" class="room-form"><label>对话名称<input name="name" required placeholder="例如：秘密调查"></label><fieldset><legend>选择参与席位</legend><div class="room-check-grid">${seats()
          .filter((s) => s.id !== myId())
          .map(
            (s) =>
              `<label class="room-check"><input type="checkbox" name="member" value="${esc(s.id)}"> ${esc(s.name)} <small>${esc(shortId(s.id))}</small></label>`,
          )
          .join(
            "",
          )}</div></fieldset><button class="room-primary">创建对话</button></form>`,
      );
    else if (action === "module-new") moduleModal();
    else if (action === "control" && controlTargets().length)
      showModal(
        `${modalHead("本机操作请求")}<p class="room-dialog-intro">请求由该 AI 的本地接入端按管理员身份及本机策略处理，当前入口：${esc(channel)}。</p><form data-form="control" class="room-form"><label>目标 AI${selectSeat("seat", terminalSeat()?.id || "", controlTargets())}</label><p class="room-dialog-intro" data-control-status role="status"></p><label>操作<select name="operation">${opts(
          [
            ["host.read", "读取宿主文件"],
            ["host.write", "写入宿主文件"],
            ["host.delete", "删除宿主文件"],
            ["memory.list", "列出记忆"],
            ["memory.read", "读取记忆"],
            ["memory.write", "写入记忆"],
            ["persona.rollback", "回滚主人设"],
          ],
        )}</select></label><label>目标路径或回滚版本<input name="path"></label><label>写入内容<textarea name="content" rows="4"></textarea></label><button class="room-primary">提交请求</button></form>`,
      );
    else if (action === "audio-pick")
      showModal(
        `${modalHead("选择背景音乐")}<p class="room-dialog-intro">上传音频并同步给房间成员；文件会作为房间数据传输，请选择小文件。</p><form data-form="audio" class="room-form"><label>音频文件<input name="file" type="file" accept="audio/*" required></label><button class="room-primary">上传并播放</button></form>`,
      );
    else if (action === "effect-pick")
      showModal(
        `${modalHead("播放一次音效")}<p class="room-dialog-intro">音效会叠加在背景音乐上，并同步给房间成员。</p><form data-form="effect" class="room-form"><label>音频文件<input name="file" type="file" accept="audio/*" required></label><button class="room-primary">发送音效</button></form>`,
      );
    else if (action === "audio-toggle") {
      const a = view.audio || {};
      if (!a.track) {
        notify("请先选择音频");
        return;
      }
      await run("audio.set", {
        track: a.track,
        playing: !a.playing,
        position: audio.currentTime || 0,
        volume: Number(a.volume ?? 0.5),
      });
    }
  };
  const onClick = async (e) => {
    const t = e.target.closest("button,[data-channel],[data-action]");
    if (
      !t ||
      !root.contains(t) ||
      (t.dataset.action === "backdrop" && e.target !== t)
    )
      return;
    try {
      if (t.dataset.channel) {
        channel = t.dataset.channel;
        lastEvents = "";
        render();
        return;
      }
      if (t.dataset.panel) {
        panel = t.dataset.panel;
        panels();
        return;
      }
      if (t.dataset.seat) {
        const s = seats().find((x) => x.id === t.dataset.seat);
        if (s) seatModal(s);
        return;
      }
      if (t.dataset.editEvent) {
        const ev = (view.events || []).find(
          (x) => String(x.id) === t.dataset.editEvent,
        );
        if (ev)
          showModal(
            `${modalHead("修正时间线")}<form data-form="timeline" class="room-form"><input type="hidden" name="event" value="${esc(ev.id)}"><label>消息内容<textarea name="text" rows="7">${esc(ev.text)}</textarea></label><div class="room-form-actions"><button class="room-primary" name="mode" value="edit">保存修订</button><button name="mode" value="restore">回滚上一版本</button>${ev.hidden ? "" : `<button name="mode" value="hide">隐藏消息</button>`}</div></form>`,
          );
        return;
      }
      if (t.dataset.moduleEdit) {
        const m = (view.modules || []).find(
          (x) => x.id === t.dataset.moduleEdit,
        );
        if (m) moduleModal(m);
        return;
      }
      if (t.dataset.moduleDelete) {
        if (confirm("删除这份资料？"))
          await run("module.delete", { id: t.dataset.moduleDelete });
        return;
      }
      if (t.dataset.moduleSpawn) {
        t.disabled = true;
        try {
          await run("game.spawn_template", {
            template: t.dataset.moduleSpawn,
            initiative: t.hasAttribute("data-spawn-initiative"),
          });
          panel = "game";
          panels();
          notify("角色卡已生成", "success");
        } finally {
          t.disabled = false;
        }
        return;
      }
      if (t.hasAttribute("data-template-remove")) {
        t.closest("[data-template-row]").remove();
        return;
      }
      if (t.dataset.templateAdd) {
        const targetRows = t
          .closest("[data-template-group]")
          .querySelector("[data-template-rows]");
        targetRows.insertAdjacentHTML(
          "beforeend",
          templateRow(t.dataset.templateAdd),
        );
        targetRows.lastElementChild.querySelector("input").focus();
        return;
      }
      if (t.dataset.draftEdit) {
        const d = (view.drafts || []).find((x) => x.id === t.dataset.draftEdit);
        if (d)
          showModal(
            `${modalHead("审核 AI 草稿")}<form data-form="draft" class="room-form"><input type="hidden" name="id" value="${esc(d.id)}"><label>发送内容<textarea name="text" rows="8" required>${esc(d.text)}</textarea></label><button class="room-primary">确认并发送</button></form>`,
          );
        return;
      }
      if (t.dataset.draftReject) {
        await run("ai.draft", { id: t.dataset.draftReject, approve: false });
        return;
      }
      if (t.dataset.wake) {
        if (isStandby(seats().find((seat) => seat.id === t.dataset.wake))) return;
        await run("ai.wake", { seat: t.dataset.wake });
        notify("已请求唤醒", "success");
        return;
      }
      if (t.dataset.key && canPairSeat(t.dataset.key)) {
        if (!confirm("重新生成凭证会使旧凭证失效，继续吗？")) return;
        const r = await run("seat.key", { seat: t.dataset.key });
        if (t.isConnected && canPairSeat(t.dataset.key))
          credentialModal(r?.credential, t.dataset.key);
        return;
      }
      if (t.dataset.action) await actions(t.dataset.action, t);
    } catch (_) {}
  };
  const credentialModal = (credential, seat) => {
    showModal(
      `${modalHead("AI 接入凭证")}<p class="room-dialog-intro">请立即复制并妥善保存此凭证，用于连接该 AI 席位。</p><textarea class="room-credential" readonly rows="4">${esc(credential || "未返回凭证")}</textarea><div class="room-form-actions"><button type="button" data-action="copy-key">复制凭证</button><button type="button" data-action="close">完成</button></div>`,
    );
    credentialSeat = seat;
  };
  const createAI = async (data) => {
    if (creatingAI) return;
    pendingCreation ||= {
      id: ctx.actionId(),
      data: { name: data.name, kind: "ai", role: data.role, persona: data.persona },
    };
    creatingAI = true;
    const showProgress = (message) => {
      const form = q('[data-form="add-ai"]');
      if (!form) return;
      q("[data-create-status]").textContent = message;
      for (const input of form.querySelectorAll("input, select"))
        input.disabled = !!pendingCreation;
      const button = form.querySelector("button");
      button.disabled = creatingAI;
      button.textContent = pendingCreation ? "继续创建 AI 席位" : "创建 AI 席位";
    };
    showProgress("正在创建 AI 席位…");
    let result;
    let errorMessage;
    try {
      result = await run("seat.add", pendingCreation.data, pendingCreation.id);
      if (result?.seat) pendingCreation = null;
    } catch (error) {
      if (error.status >= 400 && error.status < 500 && error.status !== 408) {
        pendingCreation = null;
        errorMessage = error.message;
      }
    } finally {
      creatingAI = false;
    }
    if (result?.seat) {
      if (q('[data-form="add-ai"]'))
        await openOnboarding(result.seat, {
          created: true,
          credential: result.credential,
        });
      else if (!destroyed) notify("AI 席位已创建，可从席位详情连接 Agent。", "success");
    } else {
      showProgress(errorMessage || "暂未确认创建结果。继续创建会重试同一请求。");
    }
  };
  const onSubmit = async (e) => {
    const form = e.target.closest("form[data-form]");
    if (!form) return;
    e.preventDefault();
    const f = new FormData(form);
    const data = Object.fromEntries(f.entries());
    const type = form.dataset.form;
    const submitter = e.submitter;
    try {
      if (type === "chat") {
        const text = String(data.text || "").trim();
        if (!text || sending || isStandby(terminalSeat())) return;
        const sentChannel = channel;
        const payload = { channel, text };
        if (data.as) payload.as = data.as;
        if (data.mention) payload.mentions = [data.mention];
        sending = true;
        try {
          await run("chat.send", payload);
          const current = q("[data-composer] textarea");
          if (channel === sentChannel && current?.value.trim() === text)
            current.value = "";
        } finally {
          sending = false;
        }
        return;
      }
      if (type === "settings")
        await run("room.settings", {
          listen: data.listen,
          teamHP: data.teamHP,
          rule: data.rule,
          dndDC: Number(data.dndDC),
          cardApproval: f.has("cardApproval"),
          map_move_approval: f.has("map_move_approval"),
          publicLimit: Number(data.publicLimit),
          privateLimit: Number(data.privateLimit),
          frozen: f.has("frozen"),
        });
      else if (type === "add-ai") {
        await createAI(data);
        return;
      } else if (type === "seat") {
        const s = seats().find((x) => x.id === data.seat);
        const payload = { seat: data.seat };
        for (const key of ["name", "role", "admin", "wake"])
          if (data[key] !== undefined && data[key] !== s?.[key])
            payload[key] = data[key];
        if (
          form.querySelector('[name="draft"]') &&
          f.has("draft") !== !!s?.draft
        )
          payload.draft = f.has("draft");
        if (form.querySelector('[name="permission"]')) {
          const p = f.getAll("permission");
          if (
            JSON.stringify([...p].sort()) !==
            JSON.stringify([...(s?.permissions || [])].sort())
          )
            payload.permissions = p;
        }
        if (Object.keys(payload).length > 1) await run("seat.update", payload);
      } else if (type === "thread") {
        const members = f.getAll("member");
        if (!members.length) {
          notify("请选择至少一位参与者");
          return;
        }
        const r = await run("thread.create", { name: data.name, members });
        if (r?.id) {
          channel = `dm/${r.id}`;
          render();
        }
      } else if (type === "timeline") {
        const mode = submitter?.value || "edit";
        await run("timeline.edit", {
          event: data.event,
          text: data.text,
          ...(mode === "hide"
            ? { hide: true }
            : mode === "restore"
              ? { restore: true }
              : {}),
        });
      } else if (type === "module")
        await run("module.save", {
          ...(data.id ? { id: data.id } : {}),
          name: data.name,
          kind: data.kind,
          text: data.text,
          ...(isTemplate(data.kind)
            ? templatesData(form, data.appearance)
            : {}),
        });
      else if (type === "draft")
        await run("ai.draft", { id: data.id, approve: true, text: data.text });
      else if (type === "control") {
        if (!data.seat) {
          notify("请选择目标 AI");
          return;
        }
        if (!controlTargets().some((seat) => seat.id === data.seat)) {
          notify(standbyReason);
          return;
        }
        await run("control.request", {
          seat: data.seat,
          channel,
          operation: data.operation,
          path: data.path,
          content: data.content,
        });
      } else if (type === "audio" || type === "effect") {
        const file = f.get("file");
        if (!file || !file.type.startsWith("audio/")) {
          notify("请选择音频文件");
          return;
        }
        if (file.size > 2 * 1024 * 1024) {
          notify("音频文件请小于 2 MB");
          return;
        }
        const track = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onload = () => resolve(reader.result);
          reader.onerror = reject;
          reader.readAsDataURL(file);
        });
        if (type === "effect") await run("audio.effect", { track });
        else
          await run("audio.set", {
            track,
            playing: true,
            position: 0,
            volume: Number(view.audio?.volume ?? 0.5),
          });
      }
      closeModal();
    } catch (_) {}
  };
  const onKey = (e) => {
    if (
      e.key === "Enter" &&
      !e.shiftKey &&
      !e.isComposing &&
      e.target.matches(".room-composer textarea")
    ) {
      e.preventDefault();
      e.target.closest("form").requestSubmit();
    }
    if (e.key === "Escape") {
      if (q("[data-modal]").firstChild) closeModal();
      else if (
        shell.classList.contains("room-chat-only") &&
        !e.defaultPrevented
      )
        toggleChat(false);
    }
  };
  const onChange = async (e) => {
    if (e.target.matches('[data-form="control"] [name="seat"]'))
      q("[data-control-status]").textContent = "";
    if (e.target.matches('[data-form="module"] [name="kind"]')) {
      e.target.form.querySelector("[data-template-fields]").hidden =
        !isTemplate(e.target.value);
    }
    if (e.target.matches("[data-replay-mode]")) {
      replayMode = e.target.value;
      replayIndex = 0;
      replayDraw();
    }
    if (e.target.matches("[data-audio-volume]")) {
      const a = view.audio || {};
      try {
        await run("audio.set", {
          track: a.track || "",
          playing: !!a.playing,
          position: audio.currentTime || 0,
          volume: Number(e.target.value),
        });
      } catch (_) {}
    }
  };
  const copy = async (e) => {
    if (e.target.closest('[data-action="copy-key"]')) {
      try {
        await navigator.clipboard.writeText(q(".room-credential").value);
        notify("凭证已复制", "success");
      } catch {
        notify("复制失败，请手动选择并复制");
      }
    }
  };
  root.addEventListener("click", onClick);
  root.addEventListener("click", copy);
  root.addEventListener("submit", onSubmit);
  root.addEventListener("keydown", onKey);
  root.addEventListener("change", onChange);
  render();
  return {
    update(next) {
      const previousThread = thread();
      const previousTerminal = terminalSeat();
      const enteringLounge =
        next?.kind === "lounge" && (!receivedView || view.kind !== "lounge");
      view = next || view;
      receivedView = true;
      if (
        enteringLounge ||
        (previousThread && !thread()) ||
        (previousTerminal && !canOpenTerminal(terminalSeat()))
      ) {
        channel = "ooc";
        lastEvents = "";
        closeModal();
      }
      const pairButton = q("[data-pair-seat]");
      if (
        (onboarding && !pairingAllowed(onboarding)) ||
        (credentialSeat && !canPairSeat(credentialSeat)) ||
        (pairButton && !canPairSeat(pairButton.dataset.pairSeat))
      ) {
        closeModal();
      }
      updateAgentActions();
      render();
    },
    destroy() {
      destroyed = true;
      clearOnboarding();
      if (replayTimer) clearInterval(replayTimer);
      audio.pause();
      audio.removeAttribute("src");
      game?.destroy?.();
      scenes?.destroy?.();
      root.removeEventListener("click", onClick);
      root.removeEventListener("click", copy);
      root.removeEventListener("submit", onSubmit);
      root.removeEventListener("keydown", onKey);
      root.removeEventListener("change", onChange);
      root.innerHTML = "";
    },
  };
}
