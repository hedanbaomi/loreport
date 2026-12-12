/**
 * Loreport V2 — Main Narrative Timeline, Floating Jump-to-Bottom,
 * Draft Approval Dock, and Persistent IME-Safe Composer
 */

import { hasPerm, isRoomWritable, isSeatThinking } from "./contract.js";
import { appendChildren, clear, el, formatTime, openModal, toast, uid } from "./dom.js";

const NEAR_BOTTOM_THRESHOLD = 96;
const JUMP_SHOW_THRESHOLD = 110;

const PORTRAYAL_LABELS = {
  persona: "角色",
  character: "调查员",
  host: "主持",
  npc: "NPC",
  system: "系统",
};

export function createStageTimeline({ act, onOpenQuickDice, onChannelChange, presentation = {} }) {
  let currentView = null;
  let activeChannel = "ic"; // "ic" | "ooc" | "dm/<id>" | "terminal/<seatId>"
  let searchFilter = "";
  let searchOpen = false;
  let isComposing = false;
  let sending = false;
  const pendingByChannel = new Map();
  let selectedMentions = []; // seatIds
  const draftByChannel = new Map(); // channel -> unsent textarea text
  let isNearBottom = true;
  let unreadWhileScrolledUp = 0;
  let lastSeenMaxId = 0;

  // Incremental DOM caches
  const renderedEvents = new Map(); // key -> { node, digest }
  const renderedDrafts = new Map(); // draftId -> { node, textarea }

  // Root container
  const root = el("div", {
    style: { display: "flex", flexDirection: "column", flex: "1", minHeight: "0", overflow: "hidden" },
  });

  // 1. Stage Header
  const channelDot = el("span", { class: "channel-dot ic" });
  const channelTitleEl = el("span", { class: "stage-channel-name", "data-testid": "stage-channel-name" }, "剧场主频 · IC");
  const channelDescEl = el("span", { class: "stage-channel-desc" }, "场内叙事与系统裁决");

  const thinkingNamesEl = el("span", null, "");
  const thinkingStrip = el(
    "div",
    { class: "stage-thinking-strip", hidden: true, "data-testid": "stage-thinking-strip" },
    el("span", { class: "thinking-dots", "aria-hidden": "true" }, el("span"), el("span"), el("span")),
    thinkingNamesEl
  );

  const searchInput = el("input", {
    type: "search",
    "aria-label": "筛选频道消息",
    placeholder: "筛选当前频道消息…",
    style: { width: "180px", padding: "4px 9px", fontSize: "12px" },
    hidden: true,
    onInput: () => {
      searchFilter = searchInput.value.trim().toLowerCase();
      applySearchFilter();
    },
  });

  const searchToggleBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-sm",
    title: "搜索消息",
    "aria-label": "搜索消息",
    onClick: () => {
      searchOpen = !searchOpen;
      searchInput.hidden = !searchOpen;
      if (searchOpen) {
        searchInput.focus();
      } else {
        searchInput.value = "";
        searchFilter = "";
        applySearchFilter();
      }
    },
  }, presentation.searchIcon ?? "⌕");

  const terminalReqBtn = el("button", {
    type: "button",
    class: "btn-soft btn-sm",
    hidden: true,
    onClick: () => openControlRequestModal(),
  }, "⌘ 控制请求");

  const stageHeader = el(
    "div",
    { class: "stage-header" },
    el("div", { class: "stage-channel-info" }, presentation.channelTools ?? [channelDot, channelTitleEl], channelDescEl),
    el("div", { style: { display: "flex", alignItems: "center", gap: "8px" } }, thinkingStrip, terminalReqBtn, searchInput, searchToggleBtn)
  );

  // 2. Scrollable Timeline Viewport + Floating Jump-to-Bottom
  const timelineList = el("div", {
    class: "stage-timeline",
    role: "log",
    "aria-live": "polite",
    "data-testid": "main-timeline",
  });

  const emptyPlaceholder = el("div", { class: "empty-state", style: { margin: "auto", maxWidth: "420px" } }, "幕布已拉开，发出第一句台词开始故事吧。");
  timelineList.appendChild(emptyPlaceholder);

  const jumpUnreadBadge = el("span", { class: "jump-unread-badge", hidden: true, "data-testid": "jump-unread-badge" }, "0");
  const jumpBottomBtn = el(
    "button",
    {
      type: "button",
      class: "jump-bottom-btn",
      hidden: true,
      "data-testid": "jump-to-bottom",
      onClick: () => scrollToBottom(true),
    },
    el("span", { "aria-hidden": "true" }, "↓"),
    el("span", null, "跳到最新"),
    jumpUnreadBadge
  );

  const timelineWrap = el("div", { class: "stage-timeline-wrap" }, timelineList, jumpBottomBtn);

  function distanceFromBottom() {
    return timelineList.scrollHeight - timelineList.scrollTop - timelineList.clientHeight;
  }

  function updateJumpButtonVisibility() {
    const dist = distanceFromBottom();
    isNearBottom = dist <= NEAR_BOTTOM_THRESHOLD;
    if (isNearBottom) {
      unreadWhileScrolledUp = 0;
    }
    const shouldShow = dist > JUMP_SHOW_THRESHOLD || unreadWhileScrolledUp > 0;
    jumpBottomBtn.hidden = !shouldShow;
    if (unreadWhileScrolledUp > 0) {
      jumpUnreadBadge.hidden = false;
      jumpUnreadBadge.textContent = `${unreadWhileScrolledUp} 条新消息`;
    } else {
      jumpUnreadBadge.hidden = true;
    }
  }

  function scrollToBottom(smooth = false) {
    unreadWhileScrolledUp = 0;
    isNearBottom = true;
    if (typeof timelineList.scrollTo === "function") {
      timelineList.scrollTo({
        top: timelineList.scrollHeight,
        behavior: smooth ? "smooth" : "auto",
      });
    } else {
      timelineList.scrollTop = timelineList.scrollHeight;
    }
    updateJumpButtonVisibility();
  }

  timelineList.addEventListener("scroll", () => {
    updateJumpButtonVisibility();
  }, { passive: true });

  // 3. AI Draft Approval Dock
  const draftDock = el("div", { class: "draft-dock", hidden: true, "data-testid": "draft-dock" });

  // 4. Persistent IME-Safe Composer
  const modeIcBtn = el("button", {
    type: "button",
    class: "active",
    "data-testid": "composer-mode-ic",
    onClick: () => setChannel("ic"),
  }, "场内 IC");
  const modeOocBtn = el("button", {
    type: "button",
    "data-testid": "composer-mode-ooc",
    onClick: () => setChannel("ooc"),
  }, "场外 OOC");
  const channelSeg = el("div", { class: "segmented" }, modeIcBtn, modeOocBtn);

  const npcAliasSelect = el(
    "select",
    { class: "composer-select-inline", hidden: true, "aria-label": "代演 NPC", "data-testid": "composer-npc-alias" },
    el("option", { value: "" }, "以本人身份")
  );

  const mentionSelect = el(
    "select",
    { class: "composer-select-inline", "aria-label": "点名席位", "data-testid": "composer-mention-select" },
    el("option", { value: "" }, "@ 点名席位…")
  );

  mentionSelect.addEventListener("change", () => {
    const sid = mentionSelect.value;
    mentionSelect.value = "";
    if (sid) addMention(sid);
  });

  const mentionChipsWrap = el("div", { class: "mention-chips" });

  const quickDiceBtn = presentation.quickDice ?? el("button", {
    type: "button",
    class: "btn-ghost btn-sm",
    onClick: () => {
      if (onOpenQuickDice) onOpenQuickDice();
    },
  }, "🎲 检定");

  const composerTextarea = el("textarea", {
    class: "composer-textarea",
    "aria-label": "输入消息",
    rows: "2",
    placeholder: "输入场内描写或对话…（Enter 发送，Shift+Enter 换行）",
    "data-testid": "composer-input",
  });

  const sendBtn = el("button", {
    type: "button",
    class: "btn-room-accent composer-send-btn",
    "data-testid": "composer-send",
    onClick: () => submitMessage(),
  }, "发送");

  const noticeBar = el("div", { class: "composer-notice" });

  composerTextarea.addEventListener("compositionstart", () => { isComposing = true; });
  composerTextarea.addEventListener("compositionend", () => { isComposing = false; });
  composerTextarea.addEventListener("input", () => {
    // New text invalidates any prior failed action retry id
    pendingByChannel.delete(activeChannel);
    draftByChannel.set(activeChannel, composerTextarea.value);
    autoResizeTextarea();
  });
  composerTextarea.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.ctrlKey && !e.metaKey && !isComposing && !e.isComposing) {
      e.preventDefault();
      submitMessage();
    }
  });

  function autoResizeTextarea() {
    composerTextarea.style.height = "auto";
    composerTextarea.style.height = `${Math.min(160, Math.max(46, composerTextarea.scrollHeight))}px`;
  }

  const stageComposer = el(
    "div",
    { class: "stage-composer" },
    el(
      "div",
      { class: "composer-toolbar" },
      el("div", { class: "composer-toolbar-left" }, presentation.channelTools ? null : channelSeg, npcAliasSelect, mentionSelect),
      el("div", { class: "composer-toolbar-right" }, quickDiceBtn)
    ),
    mentionChipsWrap,
    el("div", { class: "composer-input-row" }, composerTextarea, sendBtn),
    noticeBar
  );

  root.append(stageHeader, timelineWrap, draftDock, stageComposer);

  function renderMentionChips() {
    clear(mentionChipsWrap);
    if (!selectedMentions.length || !currentView) return;
    const seatMap = new Map((currentView.seats || []).map((s) => [s.id, s]));
    for (const sid of selectedMentions) {
      const seat = seatMap.get(sid);
      const label = seat ? seat.name : sid;
      mentionChipsWrap.appendChild(
        el(
          "span",
          { class: "mention-chip" },
          `@${label}`,
          el("button", {
            type: "button",
            "aria-label": `移除点名 ${label}`,
            onClick: () => {
              selectedMentions = selectedMentions.filter((x) => x !== sid);
              renderMentionChips();
            },
          }, "✕")
        )
      );
    }
  }

  function addMention(seatId) {
    if (!seatId || selectedMentions.includes(seatId)) return;
    selectedMentions.push(seatId);
    renderMentionChips();
    composerTextarea.focus();
  }

  function applySearchFilter() {
    for (const { node } of renderedEvents.values()) {
      if (!searchFilter) {
        node.hidden = false;
      } else {
        const hay = (node.dataset.searchText || "").toLowerCase();
        node.hidden = !hay.includes(searchFilter);
      }
    }
  }

  function openEditEventModal(ev) {
    const input = el("textarea", { rows: "5", value: ev.text || "" });
    openModal({
      title: `修订消息 #${ev.id}`,
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "消息正文"), input)
        );
        setTimeout(() => input.focus(), 20);
      },
      buildFooter: (footer, close) => {
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          el("button", {
            type: "button",
            class: "btn-primary",
            onClick: async () => {
              try {
                await act("timeline.edit", { event: ev.id, text: input.value });
                toast("消息已修订", "ok");
                close();
              } catch (err) {
                toast(err.message || "修订失败", "error");
              }
            },
          }, "保存修订")
        );
      },
    });
  }

  function openControlRequestModal() {
    if (!activeChannel.startsWith("terminal/")) return;
    const seatId = activeChannel.slice("terminal/".length);
    const opSelect = el(
      "select",
      null,
      ["memory.list", "memory.read", "memory.write", "host.read", "host.write", "host.delete", "persona.rollback"].map(
        (o) => el("option", { value: o }, o)
      )
    );
    const pathInput = el("input", { type: "text", placeholder: "路径（可选，如 notes.md）" });
    const contentInput = el("textarea", { rows: "4", placeholder: "内容（写入操作时填写）" });
    const revInput = el("input", { type: "text", placeholder: "版本号（回滚/更新时可选）" });

    openModal({
      title: "发送 AI 终端控制请求",
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "操作类型"), opSelect),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "路径 (path)"), pathInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "内容 (content)"), contentInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "版本 (revision)"), revInput)
        );
      },
      buildFooter: (footer, close) => {
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          el("button", {
            type: "button",
            class: "btn-primary",
            onClick: async () => {
              const data = { seat: seatId, operation: opSelect.value };
              if (pathInput.value.trim()) data.path = pathInput.value.trim();
              if (contentInput.value) data.content = contentInput.value;
              if (revInput.value.trim()) data.revision = revInput.value.trim();
              try {
                await act("control.request", data);
                toast("控制请求已发送至终端", "ok");
                close();
              } catch (err) {
                toast(err.message || "发送控制请求失败", "error");
              }
            },
          }, "提交请求")
        );
      },
    });
  }

  function buildEventNode(ev) {
    const canManageChat = hasPerm(currentView, "chat") && isRoomWritable(currentView);
    const isTerminal = ev._isControl === true;
    const chType = isTerminal
      ? "terminal"
      : ev.channel === "system"
        ? "system"
        : ev.channel === "ooc"
          ? "ooc"
          : String(ev.channel || "").startsWith("dm/")
            ? "dm"
            : "ic";

    const card = el("article", {
      class: `msg-card channel-${chType}${ev.hidden ? " is-hidden" : ""}${ev.kind === "ai" ? " is-ai" : ""}`,
      dataset: { eventId: String(ev.id) },
      "data-testid": "timeline-message",
    });

    const speakerWrap = el("div", { class: "msg-speaker" });
    const metaWrap = el("div", { class: "msg-meta" });
    const bodyEl = el("div", { class: "msg-body" });

    card.append(el("div", { class: "msg-header" }, speakerWrap, metaWrap), bodyEl);
    populateEventNode(card, ev, canManageChat);
    return card;
  }

  function populateEventNode(card, ev, canManageChat) {
    const isTerminal = ev._isControl === true;
    const chType = isTerminal
      ? "terminal"
      : ev.channel === "system"
        ? "system"
        : ev.channel === "ooc"
          ? "ooc"
          : String(ev.channel || "").startsWith("dm/")
            ? "dm"
            : "ic";

    card.className = `msg-card channel-${chType}${ev.hidden ? " is-hidden" : ""}${ev.kind === "ai" ? " is-ai" : ""}`;
    const [header, bodyEl] = card.children;
    const [speakerWrap, metaWrap] = header.children;
    clear(speakerWrap);
    clear(metaWrap);

    if (isTerminal) {
      const titleText = ev.operation ? `⌘ ${ev.operation}` : (ev.actor || ev.name || "终端");
      appendChildren(speakerWrap, [
        el("span", { class: "msg-identity" }, titleText),
        ev.status ? el("span", { class: "badge" }, ev.status) : null,
        ev.path ? el("span", { class: "msg-seat-sub font-mono" }, ev.path) : null
      ]);
      metaWrap.append(el("span", { class: "msg-time" }, ev.at ? formatTime(ev.at) : ""));
      const parts = [];
      if (ev.text) parts.push(ev.text);
      if (ev.content) parts.push(ev.content);
      if (ev.result !== undefined && ev.result !== null) {
        parts.push(typeof ev.result === "string" ? ev.result : JSON.stringify(ev.result, null, 2));
      }
      bodyEl.textContent = parts.join("\n") || "（无正文）";
      card.dataset.searchText = `${titleText} ${bodyEl.textContent}`;
      return;
    }

    const hostLabel = ev.portrayal === "host" && ev.identity === "主持 · " + ev.name;
    const identity = presentation.shortHostName && hostLabel ? ev.name : ev.identity || ev.name || (chType === "system" ? "系统" : "未知席位");
    speakerWrap.append(el("span", { class: "msg-identity" }, identity));

    if (ev.name && ev.name !== identity) {
      speakerWrap.append(el("span", { class: "msg-seat-sub" }, `(${ev.name})`));
    }
    if (ev.kind === "ai") {
      speakerWrap.append(el("span", { class: "badge badge-accent" }, "AI"));
    }
    if (ev.portrayal && ev.portrayal !== "persona" && PORTRAYAL_LABELS[ev.portrayal]) {
      const player = ev.portrayal === "character" && currentView?.ruleset !== "coc";
      speakerWrap.append(el("span", { class: "badge" }, player ? "角色" : PORTRAYAL_LABELS[ev.portrayal]));
    }
    if (ev.knowers && Array.isArray(ev.knowers) && ev.knowers.length) {
      speakerWrap.append(el("span", { class: "badge badge-dm" }, "限定知情"));
    }
    if (ev.version > 1) {
      speakerWrap.append(el("span", { class: "badge" }, `已修订 v${ev.version}`));
    }

    if (canManageChat && chType !== "system" && typeof ev.id === "number") {
      const actions = el("div", { class: "msg-actions" });
      if (!ev.hidden) {
        actions.append(
          el("button", {
            type: "button",
            class: "btn-ghost btn-xs",
            onClick: () => openEditEventModal(ev),
          }, "编辑"),
          el("button", {
            type: "button",
            class: "btn-ghost btn-xs",
            onClick: async () => {
              try {
                await act("timeline.edit", { event: ev.id, hide: true });
                toast("已隐藏该消息", "info");
              } catch (err) {
                toast(err.message || "隐藏失败", "error");
              }
            },
          }, "隐藏")
        );
      } else {
        actions.append(
          el("button", {
            type: "button",
            class: "btn-soft btn-xs",
            onClick: async () => {
              try {
                await act("timeline.edit", { event: ev.id, restore: true });
                toast("已恢复上一版", "ok");
              } catch (err) {
                toast(err.message || "恢复失败", "error");
              }
            },
          }, "恢复")
        );
      }
      metaWrap.append(actions);
    }

    metaWrap.append(el("span", { class: "msg-time" }, formatTime(ev.at)));

    if (ev.hidden) {
      bodyEl.textContent = "（此消息已被主持隐藏）";
    } else {
      bodyEl.textContent = ev.text || "";
    }
    card.dataset.searchText = `${identity} ${ev.name || ""} ${bodyEl.textContent}`;
  }

  function getVisibleItemsForActiveChannel(view) {
    if (!view) return [];
    if (activeChannel.startsWith("terminal/")) {
      const seatId = activeChannel.slice("terminal/".length);
      const controls = (view.controls || []).filter((c) => c.seat === seatId || c.channel === activeChannel);
      return controls.map((c, idx) => ({
        ...c,
        id: c.id || `ctrl-${idx}`,
        _isControl: true,
      }));
    }
    const events = view.events || [];
    if (activeChannel === "ic") {
      return events.filter((ev) => ev.channel === "ic" || ev.channel === "system" || !ev.channel);
    }
    if (activeChannel === "ooc") {
      return events.filter((ev) => ev.channel === "ooc");
    }
    return events.filter((ev) => ev.channel === activeChannel);
  }

  function renderDrafts(view) {
    const drafts = Array.isArray(view?.drafts) ? view.drafts : [];
    draftDock.hidden = drafts.length === 0;
    const activeIds = new Set(drafts.map((d) => d.id));

    for (const [id, entry] of renderedDrafts.entries()) {
      if (!activeIds.has(id)) {
        entry.node.remove();
        renderedDrafts.delete(id);
      }
    }

    for (const draft of drafts) {
      if (renderedDrafts.has(draft.id)) continue;
      const textarea = el("textarea", { rows: "2", value: draft.text || "", style: { fontSize: "13px" } });
      const approveBtn = el("button", {
        type: "button",
        class: "btn-primary btn-sm",
        onClick: async () => {
          approveBtn.disabled = true;
          try {
            await act("ai.draft", { id: draft.id, approve: true, text: textarea.value });
            toast("已批准 AI 草稿发言", "ok");
          } catch (err) {
            toast(err.message || "审批失败", "error");
            approveBtn.disabled = false;
          }
        },
      }, "批准发送");
      const rejectBtn = el("button", {
        type: "button",
        class: "btn-danger btn-sm",
        onClick: async () => {
          rejectBtn.disabled = true;
          try {
            await act("ai.draft", { id: draft.id, approve: false });
            toast("已驳回草稿", "info");
          } catch (err) {
            toast(err.message || "驳回失败", "error");
            rejectBtn.disabled = false;
          }
        },
      }, "驳回");

      const intentsText = Array.isArray(draft.intents) && draft.intents.length
        ? `意图：${draft.intents.join(", ")}`
        : "";

      const card = el(
        "div",
        { class: "draft-card" },
        el(
          "div",
          { style: { display: "flex", alignItems: "center", justifyContent: "space-between", gap: "8px" } },
          el(
            "div",
            { style: { display: "flex", alignItems: "center", gap: "7px" } },
            el("span", { class: "badge badge-warn" }, "待审草稿"),
            el("strong", { style: { fontSize: "13px" } }, draft.name || draft.seat),
            el("span", { class: "badge" }, draft.channel || "ic"),
            intentsText ? el("span", { class: "field-hint font-mono" }, intentsText) : null
          ),
          el("div", { style: { display: "flex", gap: "6px" } }, rejectBtn, approveBtn)
        ),
        textarea
      );
      draftDock.appendChild(card);
      renderedDrafts.set(draft.id, { node: card, textarea });
    }
  }

  function updateComposerChrome(view) {
    if (!view) return;
    const isMainStage = activeChannel === "ic" || activeChannel === "ooc";
    channelSeg.hidden = !isMainStage || view.kind === "lounge";
    modeIcBtn.classList.toggle("active", activeChannel === "ic");
    modeOocBtn.classList.toggle("active", activeChannel === "ooc");

    // NPC alias dropdown (preserve selection)
    const aliases = Array.isArray(view.npcAliases) ? view.npcAliases : [];
    const showAliases = activeChannel === "ic" && aliases.length > 0;
    npcAliasSelect.hidden = !showAliases;
    if (showAliases) {
      const prevVal = npcAliasSelect.value;
      const existing = [...npcAliasSelect.options].map((o) => o.value).join("\u0000");
      const nextSig = ["", ...aliases].join("\u0000");
      if (existing !== nextSig) {
        clear(npcAliasSelect);
        npcAliasSelect.appendChild(el("option", { value: "" }, "以本人身份"));
        for (const a of aliases) {
          npcAliasSelect.appendChild(el("option", { value: a }, `代演：${a}`));
        }
        npcAliasSelect.value = aliases.includes(prevVal) ? prevVal : "";
      }
    }

    // Mention dropdown (preserve)
    const seats = (view.seats || []).filter((s) => s.id !== view.me?.id);
    const seatSig = seats.map((s) => `${s.id}:${s.name}`).join("|");
    if (mentionSelect.dataset.sig !== seatSig) {
      mentionSelect.dataset.sig = seatSig;
      clear(mentionSelect);
      mentionSelect.appendChild(el("option", { value: "" }, "@ 点名席位…"));
      for (const s of seats) {
        mentionSelect.appendChild(el("option", { value: s.id }, `@${s.name}${s.kind === "ai" ? " (AI)" : ""}`));
      }
    }
    mentionSelect.hidden = activeChannel.startsWith("terminal/");
    renderMentionChips();

    // Determine write permission in active channel
    const me = view.me;
    let writable = true;
    let reason = "";
    if (view.siteArchived) {
      writable = false;
      reason = "该房间已被站点管理员封存，当前仅可查阅与导出战报。";
    } else if (activeChannel === "ic") {
      if (view.kind === "lounge") {
        writable = false;
        reason = "公共闲聊室仅支持场外发言与私聊。";
      } else if (view.archived) {
        writable = false;
        reason = "战役已结团封存，场内频道已关闭；仍可在场外或私聊继续交流。";
      } else if (me?.role === "observer") {
        writable = false;
        reason = "旁观席位仅可在场外 (OOC) 发言。";
      }
    } else if (activeChannel.startsWith("dm/")) {
      const thread = (view.threads || []).find((t) => `dm/${t.id}` === activeChannel);
      const isMember = thread && Array.isArray(thread.members) && thread.members.includes(me?.id);
      if (me?.role === "observer") {
        writable = false;
        reason = "旁观席位不可写入私聊。";
      } else if (!isMember && view.settings?.listen !== "intervene") {
        writable = false;
        reason = "你当前正以监听权限旁听此私聊（只读）。";
      }
    } else if (activeChannel.startsWith("terminal/")) {
      const seat = view.seats.find(s => activeChannel === "terminal/" + s.id);
      if (!seat || seat.admin !== view.me.owner || seat.status === "standby") {
        writable = false;
        reason = "此 AI 暂未连接本桌，只能查阅终端记录。";
      }
    }
    terminalReqBtn.hidden = !writable || !activeChannel.startsWith("terminal/");

    composerTextarea.disabled = !writable;
    sendBtn.disabled = !writable || sending;
    if (!writable) {
      composerTextarea.placeholder = reason;
    } else if (activeChannel === "ic") {
      composerTextarea.placeholder = presentation.icPlaceholder ?? "输入场内叙事或台词…（Enter 发送，Shift+Enter 换行）";
    } else if (activeChannel === "ooc") {
      composerTextarea.placeholder = "输入场外讨论 (OOC)…";
    } else if (activeChannel.startsWith("dm/")) {
      composerTextarea.placeholder = "发送私聊消息…";
    } else {
      composerTextarea.placeholder = "向 AI 终端发送指令消息…";
    }

    noticeBar.textContent = writable
      ? (view.settings?.frozen
          ? "⏸ 当前房间 AI 响应已冻结（KP 可在团务设置解除）"
          : activeChannel === "ooc"
            ? "场外闲聊不会打断主舞台 AI 思考；@点名 思考中的 AI 将在其当前回复完成后排队响应"
            : "Enter 发送 · Shift+Enter 换行 · 支持中文输入法")
      : reason;
  }

  function updateStageHeader(view) {
    if (activeChannel === "ic") {
      channelDot.className = "channel-dot ic";
      channelTitleEl.textContent = "剧场主频 · IC";
      channelDescEl.textContent = "场内故事、检定与系统裁决";
    } else if (activeChannel === "ooc") {
      channelDot.className = "channel-dot ooc";
      channelTitleEl.textContent = "场外讨论 · OOC";
      channelDescEl.textContent = "玩家与主持的场外交流";
    } else if (activeChannel.startsWith("dm/")) {
      const tid = activeChannel.slice(3);
      const thread = (view?.threads || []).find((t) => t.id === tid);
      const seatMap = new Map((view?.seats || []).map((s) => [s.id, s.name]));
      const membersText = (thread?.members || []).map((id) => seatMap.get(id) || id).join("、");
      channelDot.className = "channel-dot dm";
      channelTitleEl.textContent = `私聊 · ${thread?.name || "密谈"}`;
      channelDescEl.textContent = membersText ? `成员：${membersText}` : "";
    } else if (activeChannel.startsWith("terminal/")) {
      const sid = activeChannel.slice("terminal/".length);
      const seat = (view?.seats || []).find((s) => s.id === sid);
      channelDot.className = "channel-dot terminal";
      channelTitleEl.textContent = `AI 终端 · ${seat?.name || sid}`;
      channelDescEl.textContent = "仅当前 AI 与其席位管理员可见（约保留 1 小时）";
    }

    // Live AI thinking strip
    const thinkingSeats = (view?.seats || []).filter(isSeatThinking);
    if (thinkingSeats.length > 0) {
      thinkingStrip.hidden = false;
      thinkingNamesEl.textContent = `${thinkingSeats.map((s) => s.name).join("、")} 正在思考`;
    } else {
      thinkingStrip.hidden = true;
    }
  }

  function syncMessages(view, forceScrollBottom = false) {
    const items = getVisibleItemsForActiveChannel(view);
    const wasNearBottom = forceScrollBottom || isNearBottom;
    const canManageChat = hasPerm(view, "chat") && isRoomWritable(view);
    const nextKeySet = new Set(items.map((it) => String(it.id)));

    // Remove stale items no longer in projection (e.g. switched channel or permission change)
    for (const [key, entry] of renderedEvents.entries()) {
      if (!nextKeySet.has(key)) {
        entry.node.remove();
        renderedEvents.delete(key);
      }
    }

    emptyPlaceholder.hidden = items.length > 0;
    let newlyAppendedCount = 0;

    for (const item of items) {
      const key = String(item.id);
      const digest = item._isControl
        ? `ctrl|${item.status || ""}|${item.text || ""}|${item.content || ""}|${JSON.stringify(item.result ?? "")}`
        : `${item.version || 1}|${item.hidden ? 1 : 0}|${item.text || ""}|${item.identity || ""}|${canManageChat ? 1 : 0}`;

      const existing = renderedEvents.get(key);
      if (existing) {
        if (existing.digest !== digest) {
          populateEventNode(existing.node, item, canManageChat);
          existing.digest = digest;
        }
      } else {
        const node = buildEventNode(item);
        timelineList.appendChild(node);
        renderedEvents.set(key, { node, digest });
        if (typeof item.id === "number" && item.id > lastSeenMaxId) {
          newlyAppendedCount += 1;
        } else if (item._isControl) {
          newlyAppendedCount += 1;
        }
      }
    }

    const numericIds = items.filter((i) => typeof i.id === "number").map((i) => i.id);
    if (numericIds.length) {
      lastSeenMaxId = Math.max(lastSeenMaxId, ...numericIds);
    }

    applySearchFilter();

    if (wasNearBottom) {
      scrollToBottom(false);
    } else if (newlyAppendedCount > 0) {
      unreadWhileScrolledUp += newlyAppendedCount;
      updateJumpButtonVisibility();
    } else {
      updateJumpButtonVisibility();
    }
  }

  async function submitMessage() {
    if (sending || !currentView) return;
    const text = composerTextarea.value.trim();
    if (!text) return;

    sending = true;
    sendBtn.disabled = true;
    const channel = activeChannel;
    const data = { channel, text };
    if (activeChannel === "ic" && !npcAliasSelect.hidden && npcAliasSelect.value) {
      data.as = npcAliasSelect.value;
    }
    if (!activeChannel.startsWith("terminal/") && selectedMentions.length > 0) {
      data.mentions = [...selectedMentions];
    }

    const signature = JSON.stringify(data);
    let attempt = pendingByChannel.get(channel);
    if (attempt?.signature !== signature) {
      attempt = { signature, id: uid("chat") };
      pendingByChannel.set(channel, attempt);
    }
    try {
      await act("chat.send", data, attempt.id);
      if (pendingByChannel.get(channel) === attempt) {
        pendingByChannel.delete(channel);
        draftByChannel.delete(channel);
        if (activeChannel === channel) {
          composerTextarea.value = "";
          autoResizeTextarea();
          selectedMentions = [];
          mentionSelect.value = "";
          renderMentionChips();
          scrollToBottom(true);
        }
      }
    } catch (err) {
      if (err.status >= 400 && err.status < 500 && pendingByChannel.get(channel) === attempt) {
        pendingByChannel.delete(channel);
      }
      toast(err.message || "发送失败", "error");
    } finally {
      sending = false;
      updateComposerChrome(currentView);
      if (activeChannel === channel && document.activeElement === sendBtn) composerTextarea.focus();
    }
  }

  function setChannel(nextChannel) {
    if (activeChannel === nextChannel) return;
    draftByChannel.set(activeChannel, composerTextarea.value);
    activeChannel = nextChannel;
    selectedMentions = [];
    mentionSelect.value = "";
    renderMentionChips();
    composerTextarea.value = draftByChannel.get(activeChannel) || "";
    autoResizeTextarea();
    unreadWhileScrolledUp = 0;
    lastSeenMaxId = 0;
    for (const { node } of renderedEvents.values()) node.remove();
    renderedEvents.clear();
    if (currentView) {
      updateStageHeader(currentView);
      updateComposerChrome(currentView);
      syncMessages(currentView, true);
    }
    if (onChannelChange) onChannelChange(activeChannel);
  }

  return {
    el: root,
    getChannel: () => activeChannel,
    setChannel,
    addMention,
    scrollToBottom,
    resize() {
      if (!currentView) return;
      if (isNearBottom) scrollToBottom();
      else updateJumpButtonVisibility();
    },
    update(view) {
      const isFirstLoad = currentView === null;
      currentView = view;

      // In lounge rooms, default main stage to OOC
      if (isFirstLoad && view.kind === "lounge" && activeChannel === "ic") {
        activeChannel = "ooc";
      }
      const allowed = new Set(["ic", "ooc", ...(view.threads || []).map(thread => "dm/" + thread.id)]);
      for (const seat of view.seats || []) {
        if (seat.kind === "ai" && seat.admin === view.me?.owner) allowed.add("terminal/" + seat.id);
      }
      if (!allowed.has(activeChannel)) {
        setChannel(view.kind === "lounge" ? "ooc" : "ic");
      }
      for (const channel of new Set([...draftByChannel.keys(), ...pendingByChannel.keys()])) {
        if (allowed.has(channel)) continue;
        draftByChannel.delete(channel);
        pendingByChannel.delete(channel);
      }

      updateStageHeader(view);
      updateComposerChrome(view);
      renderDrafts(view);
      syncMessages(view, isFirstLoad);
    },
  };
}
