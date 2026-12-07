/**
 * Loreport V2 — Room Studio Orchestrator (3-Column Adaptive Workspace)
 */

import { RoomPoller, api } from "./api.js";
import {
  ROLE_LABELS,
  applyTheme,
  getRulesetMeta,
  getStoredTheme,
  getTabsForRuleset,
  hasPerm,
  isSeatOnline,
  isSeatThinking,
  normalizeRuleset,
  switchToClassicUI,
} from "./contract.js";
import { createCombatPanel } from "./combat-panel.js";
import { createDicePanel } from "./dice-panel.js";
import { clear, copyText, el, openModal, toast, uid } from "./dom.js";
import { createIdleChatDock } from "./idle-chat.js";
import { createScenesPanel } from "./scenes-panel.js";
import { createSheetPanel } from "./sheet-panel.js";
import { createStudioPanel } from "./studio-panel.js";
import { createStageTimeline } from "./timeline.js";

export function mountRoomView(root, { roomId, user, onLeave, onAuthInvalid }) {
  clear(root);

  let currentView = null;
  let activeRightTab = "dice";
  let theme = getStoredTheme();
  let mobileDrawer = null; // null | "left" | "right"
  let lastLeftDigest = "";
  let lastRightTabsKey = "";
  let lastAudioTrack = "";
  let lastEffectId = null;

  // Audio elements for room BGM & SFX
  const bgmAudio = new Audio();
  bgmAudio.loop = true;
  const sfxAudio = new Audio();

  const shell = el("div", { class: "room-shell", "data-testid": "room-shell" });

  // Action helper: sends action + pokes poller for snappy reflection
  let poller = null;
  async function act(op, data = {}, actionId = uid("act")) {
    const res = await api.sendRoomAction(roomId, op, data, actionId);
    if (poller) poller.poke();
    return res;
  }

  // ---- Top Room Bar ----
  const roomNameHeading = el("span", { class: "room-name-heading", "data-testid": "room-title" }, "正在载入房间…");
  const rulesetBadge = el("span", { class: "badge", "data-testid": "room-ruleset-badge" }, "");
  const statusBadge = el("span", { class: "badge", hidden: true }, "");
  const connBadge = el("span", { class: "badge badge-danger", hidden: true }, "重连中…");

  const inviteBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-sm font-mono",
    hidden: true,
    "data-testid": "copy-invite-btn",
    onClick: async () => {
      if (!currentView?.invite) return;
      const ok = await copyText(currentView.invite);
      toast(ok ? `已复制邀请码：${currentView.invite}` : `邀请码：${currentView.invite}`, ok ? "ok" : "info");
    },
  }, "");

  const themeBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-sm",
    "data-testid": "theme-toggle",
    onClick: () => {
      theme = applyTheme(theme === "dark" ? "light" : "dark");
      themeBtn.textContent = theme === "dark" ? "☀" : "☾";
    },
  }, theme === "dark" ? "☀" : "☾");

  const switchClassicBtn = el("button", {
    type: "button",
    class: "ui-switch-btn",
    "data-testid": "ui-switch-classic",
    onClick: () => switchToClassicUI(roomId),
  }, "⇄ 切回经典界面");

  function setMobileDrawer(next) {
    mobileDrawer = mobileDrawer === next ? null : next;
    workspace.classList.toggle("open-left", mobileDrawer === "left");
    workspace.classList.toggle("open-right", mobileDrawer === "right");
  }

  const topbar = el(
    "header",
    { class: "topbar" },
    el(
      "div",
      { class: "topbar-left" },
      el("button", {
        type: "button",
        class: "btn-ghost btn-sm",
        "data-testid": "room-back-lobby",
        onClick: () => onLeave(),
      }, "← 大厅"),
      el("div", { class: "room-topbar-title" }, roomNameHeading, rulesetBadge, statusBadge, connBadge)
    ),
    el(
      "div",
      { class: "topbar-right" },
      inviteBtn,
      el("button", {
        type: "button",
        class: "btn-sm mobile-drawer-btn",
        onClick: () => setMobileDrawer("left"),
      }, "频道/闲聊"),
      el("button", {
        type: "button",
        class: "btn-sm mobile-drawer-btn",
        onClick: () => setMobileDrawer("right"),
      }, "工具栏"),
      themeBtn,
      switchClassicBtn
    )
  );

  // ---- Center Stage Timeline ----
  const stage = createStageTimeline({
    act,
    onOpenQuickDice: () => {
      selectRightTab("dice");
      if (window.innerWidth <= 980) setMobileDrawer("right");
    },
    onChannelChange: () => {
      if (currentView) renderLeftRail(currentView, true);
    },
  });

  // ---- Left Rail (Channels + Seats + Multi-Agent-Safe Idle Chat) ----
  const leftTopPane = el("div", { class: "left-top-pane" });
  const idleChat = createIdleChatDock({
    act,
    onOpenFullOoc: () => {
      stage.setChannel("ooc");
      if (mobileDrawer === "left") setMobileDrawer(null);
      renderLeftRail(currentView, true);
    },
  });
  const colLeft = el("aside", { class: "room-col-left", "aria-label": "频道、席位与左侧闲聊" }, leftTopPane, idleChat.el);

  // ---- Center Column ----
  const colCenter = el("main", { class: "room-col-center" }, stage.el);

  // ---- Right Tool Atelier (Ruleset-Filtered) ----
  const dicePanel = createDicePanel({ act });
  const sheetPanel = createSheetPanel({
    act,
    onQuickRollAttribute: (cardId, attrKey) => {
      dicePanel.prefillAttributeRoll(cardId, attrKey);
      selectRightTab("dice");
    },
  });
  const combatPanel = createCombatPanel({ act });
  const scenesPanel = createScenesPanel({ roomId, act });
  const studioPanel = createStudioPanel({ roomId, user, act });

  const rightPanelsById = {
    dice: dicePanel,
    sheet: sheetPanel,
    combat: combatPanel,
    scenes: scenesPanel,
    studio: studioPanel,
  };

  const rightRulesetStrip = el("div", { class: "right-ruleset-strip" });
  const rightTabsBar = el("div", { class: "right-tabs", role: "tablist", "data-testid": "right-panel-tabs" });
  const rightPanelBody = el("div", { class: "right-panel-body", "data-testid": "right-panel-body" });

  const colRight = el(
    "aside",
    { class: "room-col-right", "aria-label": "规则专属跑团工具栏", "data-testid": "right-tool-panel" },
    el("div", { class: "right-panel-header" }, rightRulesetStrip, rightTabsBar),
    rightPanelBody
  );

  const drawerBackdrop = el("div", {
    class: "drawer-backdrop",
    onClick: () => setMobileDrawer(null),
  });

  const workspace = el("div", { class: "room-workspace" }, colLeft, colCenter, colRight, drawerBackdrop);
  shell.append(topbar, workspace);
  root.appendChild(shell);

  function openNewDmModal() {
    if (!currentView) return;
    const otherSeats = (currentView.seats || []).filter((s) => s.id !== currentView.me?.id);
    if (!otherSeats.length) {
      toast("房间内暂无其他可私聊席位", "warn");
      return;
    }
    const nameInput = el("input", { type: "text", placeholder: "私聊名称（可选，如 密室商议）", maxlength: "60" });
    const firstMsgInput = el("textarea", { rows: "3", placeholder: "首条私聊消息（可选）" });
    const checks = new Map();

    openModal({
      title: "发起私聊频道",
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "私聊标题"), nameInput),
          el(
            "div",
            { class: "field" },
            el("span", { class: "field-label" }, "选择私聊成员"),
            otherSeats.map((s) => {
              const cb = el("input", { type: "checkbox" });
              checks.set(s.id, cb);
              return el("label", { class: "checkbox-row" }, cb, `${s.name} (${ROLE_LABELS[s.role] || s.role})`);
            })
          ),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "首条消息"), firstMsgInput)
        );
      },
      buildFooter: (footer, close) => {
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          el("button", {
            type: "button",
            class: "btn-primary",
            onClick: async () => {
              const members = [...checks.entries()].filter(([, cb]) => cb.checked).map(([id]) => id);
              if (!members.length) {
                toast("请至少选择一个私聊成员", "warn");
                return;
              }
              const data = { members };
              if (nameInput.value.trim()) data.name = nameInput.value.trim();
              if (firstMsgInput.value.trim()) data.text = firstMsgInput.value.trim();
              try {
                const res = await act("thread.create", data);
                if (res?.channel) {
                  stage.setChannel(res.channel);
                  renderLeftRail(currentView, true);
                }
                toast("私聊频道已创建", "ok");
                close();
              } catch (err) {
                toast(err.message || "创建私聊失败", "error");
              }
            },
          }, "创建私聊")
        );
      },
    });
  }

  function renderLeftRail(view, force = false) {
    if (!view) return;
    const activeCh = stage.getChannel();
    const digest = JSON.stringify({
      activeCh,
      kind: view.kind,
      seats: (view.seats || []).map((s) => ({
        id: s.id, name: s.name, role: s.role, kind: s.kind, status: s.status, admin: s.admin,
      })),
      threads: view.threads || [],
      meId: view.me?.id,
    });
    if (!force && digest === lastLeftDigest) return;
    lastLeftDigest = digest;

    clear(leftTopPane);

    // 1. Channels Section
    const channelSection = el(
      "div",
      { class: "rail-section" },
      el("div", { class: "rail-section-head" }, el("span", null, "剧场频道"))
    );

    if (view.kind !== "lounge") {
      channelSection.append(
        el(
          "button",
          {
            type: "button",
            class: `channel-item${activeCh === "ic" ? " active" : ""}`,
            "data-testid": "channel-ic",
            onClick: () => {
              stage.setChannel("ic");
              if (mobileDrawer === "left") setMobileDrawer(null);
              renderLeftRail(currentView, true);
            },
          },
          el("span", { class: "channel-item-label" }, el("span", { class: "channel-dot ic" }), "剧场主频 · IC")
        )
      );
    }

    channelSection.append(
      el(
        "button",
        {
          type: "button",
          class: `channel-item${activeCh === "ooc" ? " active" : ""}`,
          "data-testid": "channel-ooc",
          onClick: () => {
            stage.setChannel("ooc");
            if (mobileDrawer === "left") setMobileDrawer(null);
            renderLeftRail(currentView, true);
          },
        },
        el("span", { class: "channel-item-label" }, el("span", { class: "channel-dot ooc" }), "场外讨论 · OOC")
      )
    );
    leftTopPane.append(channelSection);

    // 2. Private Threads (DM)
    const threads = view.threads || [];
    const dmSection = el(
      "div",
      { class: "rail-section" },
      el(
        "div",
        { class: "rail-section-head" },
        el("span", null, `私聊频道 (${threads.length})`),
        view.me?.role !== "observer" && !view.siteArchived
          ? el("button", {
              type: "button",
              class: "btn-ghost btn-xs",
              "data-testid": "new-dm-btn",
              onClick: openNewDmModal,
            }, "+ 新建")
          : null
      )
    );

    if (!threads.length) {
      dmSection.append(el("div", { class: "field-hint", style: { padding: "2px 8px" } }, "暂无私聊"));
    } else {
      for (const th of threads) {
        const chKey = `dm/${th.id}`;
        dmSection.append(
          el(
            "button",
            {
              type: "button",
              class: `channel-item${activeCh === chKey ? " active" : ""}`,
              onClick: () => {
                stage.setChannel(chKey);
                if (mobileDrawer === "left") setMobileDrawer(null);
                renderLeftRail(currentView, true);
              },
            },
            el("span", { class: "channel-item-label" }, el("span", { class: "channel-dot dm" }), th.name || "私聊")
          )
        );
      }
    }
    leftTopPane.append(dmSection);

    // 3. AI Terminals (only for AI seats managed by current user)
    const myAdminAis = (view.seats || []).filter((s) => s.kind === "ai" && s.admin === user?.id);
    if (myAdminAis.length) {
      const termSection = el(
        "div",
        { class: "rail-section" },
        el("div", { class: "rail-section-head" }, el("span", null, "AI 终端"))
      );
      for (const ai of myAdminAis) {
        const chKey = `terminal/${ai.id}`;
        termSection.append(
          el(
            "button",
            {
              type: "button",
              class: `channel-item${activeCh === chKey ? " active" : ""}`,
              onClick: () => {
                stage.setChannel(chKey);
                if (mobileDrawer === "left") setMobileDrawer(null);
                renderLeftRail(currentView, true);
              },
            },
            el("span", { class: "channel-item-label" }, el("span", { class: "channel-dot terminal" }), ai.name)
          )
        );
      }
      leftTopPane.append(termSection);
    }

    // 4. Seat Roster with Live Thinking Indicators
    const seats = view.seats || [];
    const rosterSection = el(
      "div",
      { class: "rail-section" },
      el("div", { class: "rail-section-head" }, el("span", null, `入席成员 (${seats.length})`))
    );
    const seatList = el("div", { class: "seat-list", "data-testid": "seat-roster" });
    for (const s of seats) {
      const thinking = isSeatThinking(s);
      const online = s.kind === "human" ? true : isSeatOnline(s);
      const canWake = s.kind === "ai" && (hasPerm(view, "chat") || s.admin === user?.id) && !view.siteArchived;

      seatList.append(
        el(
          "div",
          { class: "seat-row", "data-testid": `seat-row-${s.id}` },
          el(
            "div",
            { class: "seat-row-main" },
            el("span", { class: `agent-status-dot${thinking ? " thinking" : online ? " online" : ""}` }),
            el("span", { class: "seat-name" }, s.name),
            el("span", { class: "badge", style: { fontSize: "10px", padding: "0 5px" } }, s.kind === "ai" ? `AI·${ROLE_LABELS[s.role] || s.role}` : (ROLE_LABELS[s.role] || s.role)),
            thinking
              ? el(
                  "span",
                  { class: "seat-thinking-tag", "data-testid": `seat-thinking-${s.id}` },
                  el("span", { class: "thinking-dots" }, el("span"), el("span"), el("span")),
                  "思考中"
                )
              : null
          ),
          s.id !== view.me?.id
            ? el(
                "div",
                { class: "seat-row-actions" },
                el("button", {
                  type: "button",
                  class: "btn-ghost btn-xs",
                  title: `在主舞台 @${s.name}`,
                  onClick: () => stage.addMention(s.id),
                }, "@"),
                canWake
                  ? el("button", {
                      type: "button",
                      class: "btn-ghost btn-xs",
                      title: `手动唤醒 ${s.name}`,
                      onClick: () => act("ai.wake", { seat: s.id }).then(() => toast(`已唤醒 ${s.name}`, "ok")).catch((e) => toast(e.message, "error")),
                    }, "⚡")
                  : null
              )
            : null
        )
      );
    }
    rosterSection.append(seatList);
    leftTopPane.append(rosterSection);
  }

  function getAllowedRightTabs(view) {
    if (!view) return [];
    if (view.kind === "lounge") {
      return [{ id: "studio", label: "房间管理" }];
    }
    return getTabsForRuleset(view);
  }

  function selectRightTab(tabId) {
    const allowed = getAllowedRightTabs(currentView);
    if (allowed.length && !allowed.some((t) => t.id === tabId)) {
      activeRightTab = allowed[0].id;
    } else {
      activeRightTab = tabId;
    }
    mountActiveRightPanel();
    for (const btn of rightTabsBar.children) {
      btn.classList.toggle("active", btn.dataset.tabId === activeRightTab);
      btn.setAttribute("aria-selected", btn.dataset.tabId === activeRightTab ? "true" : "false");
    }
  }

  function mountActiveRightPanel() {
    const panel = rightPanelsById[activeRightTab];
    if (!panel) return;
    if (rightPanelBody.firstChild !== panel.el) {
      clear(rightPanelBody);
      rightPanelBody.appendChild(panel.el);
    }
    if (currentView) panel.update(currentView);
  }

  function syncRightTabs(view) {
    const rs = normalizeRuleset(view);
    const meta = getRulesetMeta(rs);
    const allowed = getAllowedRightTabs(view);
    const key = `${view.kind}|${rs}|${allowed.map((t) => t.id).join(",")}`;

    if (key !== lastRightTabsKey) {
      lastRightTabsKey = key;
      clear(rightRulesetStrip);
      rightRulesetStrip.append(
        el("span", null, view.kind === "lounge" ? "公共闲聊模式" : `${meta.icon} ${meta.label}`),
        el("span", null, view.kind === "lounge" ? "精简工具" : (rs === "custom" ? "完整工具集" : "规则专属精简"))
      );

      if (!allowed.some((t) => t.id === activeRightTab)) {
        activeRightTab = allowed[0]?.id || "studio";
      }

      clear(rightTabsBar);
      for (const t of allowed) {
        rightTabsBar.append(
          el("button", {
            type: "button",
            role: "tab",
            class: `right-tab${activeRightTab === t.id ? " active" : ""}`,
            dataset: { tabId: t.id },
            "data-testid": `right-tab-${t.id}`,
            "aria-selected": activeRightTab === t.id ? "true" : "false",
            onClick: () => selectRightTab(t.id),
          }, t.label)
        );
      }
      mountActiveRightPanel();
    } else {
      const panel = rightPanelsById[activeRightTab];
      if (panel) panel.update(view);
    }
  }

  function isSafeAudioUrl(url) {
    if (!url || typeof url !== "string") return false;
    return url.startsWith("/") || url.startsWith("data:audio/");
  }

  function syncAudio(view) {
    const audio = view?.audio || {};
    const safeTrack = isSafeAudioUrl(audio.track) ? audio.track : "";
    if (safeTrack !== lastAudioTrack) {
      lastAudioTrack = safeTrack;
      if (lastAudioTrack) {
        bgmAudio.src = lastAudioTrack;
      } else {
        bgmAudio.pause();
        bgmAudio.removeAttribute("src");
      }
    }
    if (lastAudioTrack) {
      bgmAudio.volume = Math.max(0, Math.min(1, Number(audio.volume ?? 0.5)));
      if (audio.playing) {
        if (bgmAudio.paused) {
          bgmAudio.play().catch(() => {
            // Browser autoplay policy requires user gesture; ignore silently
          });
        }
      } else if (!bgmAudio.paused) {
        bgmAudio.pause();
      }
    }
    if (audio.effect && audio.effect.id && audio.effect.id !== lastEffectId && isSafeAudioUrl(audio.effect.track)) {
      lastEffectId = audio.effect.id;
      sfxAudio.src = audio.effect.track;
      sfxAudio.play().catch(() => {});
    }
  }

  function applyView(view) {
    currentView = view;
    const rs = normalizeRuleset(view);
    const meta = getRulesetMeta(rs);
    shell.setAttribute("data-ruleset", rs);

    // Topbar metadata
    roomNameHeading.textContent = view.name || "未命名房间";
    if (view.kind === "lounge") {
      rulesetBadge.className = "badge badge-ooc";
      rulesetBadge.textContent = "公共闲聊";
    } else {
      rulesetBadge.className = `badge ${meta.badgeClass}`;
      rulesetBadge.textContent = `${meta.icon} ${meta.shortLabel}`;
    }

    if (view.siteArchived) {
      statusBadge.hidden = false;
      statusBadge.className = "badge badge-danger";
      statusBadge.textContent = "站点封存";
    } else if (view.archived) {
      statusBadge.hidden = false;
      statusBadge.className = "badge badge-warn";
      statusBadge.textContent = "已结团";
    } else if (view.game?.mode === "combat") {
      statusBadge.hidden = false;
      statusBadge.className = "badge badge-dnd font-mono";
      statusBadge.textContent = `⚔ 战斗 R${view.game.round || 1}`;
    } else {
      statusBadge.hidden = true;
    }

    if (view.invite) {
      inviteBtn.hidden = false;
      inviteBtn.textContent = `邀请码: ${view.invite}`;
    } else {
      inviteBtn.hidden = true;
    }

    // Update all sub-modules cleanly without resetting inputs
    renderLeftRail(view);
    idleChat.update(view);
    stage.update(view);
    syncRightTabs(view);
    syncAudio(view);
  }

  poller = new RoomPoller(roomId, {
    onView: (view) => applyView(view),
    onConnectionChange: (online) => {
      connBadge.hidden = online;
    },
    onFatal: (err) => {
      toast(err.message || "无法继续访问此房间", "error");
      if (err.status === 401) {
        onAuthInvalid();
      } else {
        onLeave();
      }
    },
  });
  poller.start();

  return {
    destroy() {
      if (poller) poller.stop();
      bgmAudio.pause();
      sfxAudio.pause();
    },
  };
}
