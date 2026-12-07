/**
 * Loreport V2 — Lobby View (Campaign Rooms + Ruleset Creation + Join + My AI Agents)
 */

import { api } from "./api.js";
import {
  RULESET_LIST,
  ROLE_LABELS,
  applyTheme,
  buildCreateRoomPayload,
  getRulesetMeta,
  getStoredTheme,
  normalizeRuleset,
  switchToClassicUI,
} from "./contract.js";
import {
  buildSetupInstructions,
  buildWakeInstructions,
  clear,
  copyText,
  el,
  formatRelativeTime,
  openModal,
  toast,
  uid,
} from "./dom.js";

export function mountLobbyView(root, { user, rooms, settings, onEnterRoom, onRefreshMe, onLoggedOut }) {
  clear(root);

  let activeTab = "campaigns"; // "campaigns" | "agents"
  let filterMode = "all";      // "all" | "active" | "archived" | "lounge"
  let currentRooms = Array.isArray(rooms) ? rooms : [];
  let agentsState = { loaded: false, loading: false, agents: [], legacy: [], error: "" };
  let theme = getStoredTheme();

  const siteName = settings?.siteName || "幕间 BYOH";

  const themeBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-sm",
    "data-testid": "theme-toggle",
    onClick: () => {
      theme = applyTheme(theme === "dark" ? "light" : "dark");
      themeBtn.textContent = theme === "dark" ? "☀ 日间" : "☾ 夜幕";
    },
  }, theme === "dark" ? "☀ 日间" : "☾ 夜幕");

  const switchClassicBtn = el("button", {
    type: "button",
    class: "ui-switch-btn",
    "data-testid": "ui-switch-classic",
    onClick: () => switchToClassicUI(null),
  }, "⇄ 切回经典界面");

  const navCampaignsBtn = el("button", {
    type: "button",
    class: "nav-pill active",
    "data-testid": "lobby-tab-campaigns",
    onClick: () => {
      activeTab = "campaigns";
      renderMain();
    },
  }, "跑团大厅");

  const navAgentsBtn = el("button", {
    type: "button",
    class: "nav-pill",
    "data-testid": "lobby-tab-agents",
    onClick: () => {
      activeTab = "agents";
      renderMain();
      loadAgents();
    },
  }, "我的 AI");

  const adminLink = user?.isAdmin
    ? el("a", { href: "/admin", class: "nav-pill", "data-testid": "lobby-admin-link" }, "站点后台")
    : null;

  const logoutBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-sm",
    "data-testid": "lobby-logout",
    onClick: async () => {
      logoutBtn.disabled = true;
      try {
        await api.logout();
      } catch (err) {
        if (err.status !== 401) {
          toast(err.message || "退出失败，请重试", "error");
          logoutBtn.disabled = false;
          return;
        }
      }
      toast("已退出登录", "info");
      await onLoggedOut();
    },
  }, "退出");

  const topbar = el(
    "header",
    { class: "topbar" },
    el(
      "div",
      { class: "topbar-left" },
      el(
        "div",
        { class: "brand-mark" },
        el("span", { class: "brand-glyph", "aria-hidden": "true" }, "✦"),
        el("span", null, siteName),
        el("span", { class: "brand-tag" }, "V2")
      ),
      el("nav", { class: "nav-pills", "aria-label": "大厅导航" }, navCampaignsBtn, navAgentsBtn, adminLink)
    ),
    el(
      "div",
      { class: "topbar-right" },
      themeBtn,
      switchClassicBtn,
      el(
        "div",
        { class: "user-chip" },
        el("span", { class: "user-avatar" }, (user?.name || "?").slice(0, 1).toUpperCase()),
        el("span", { "data-testid": "lobby-username" }, user?.name || "")
      ),
      logoutBtn
    )
  );

  const mainContainer = el("main", { class: "lobby-main" });
  root.append(topbar, mainContainer);

  function openCreateRoomModal() {
    let selectedRuleset = "coc";
    let customRuleEdited = false;

    const nameInput = el("input", {
      type: "text",
      placeholder: "例如：阿卡姆暗影 / 失落矿坑 / 星海漫游",
      maxlength: "80",
      "data-testid": "create-room-name",
    });

    const ruleSubtitleInput = el("input", {
      type: "text",
      value: getRulesetMeta(selectedRuleset).defaultRuleName,
      placeholder: "可选规则细化标注（最多 48 字）",
      maxlength: "48",
      "data-testid": "create-room-rule-label",
    });

    ruleSubtitleInput.addEventListener("input", () => {
      customRuleEdited = true;
    });

    const errorBanner = el("div", { class: "banner-alert error", hidden: true });
    const optionButtons = new Map();

    function selectRuleset(id) {
      selectedRuleset = id;
      for (const [key, btn] of optionButtons.entries()) {
        btn.classList.toggle("selected", key === id);
        btn.setAttribute("aria-pressed", key === id ? "true" : "false");
      }
      if (!customRuleEdited) {
        ruleSubtitleInput.value = getRulesetMeta(id).defaultRuleName;
      }
    }

    const rulesetGrid = el(
      "div",
      { class: "ruleset-grid", role: "radiogroup", "aria-label": "选择跑团规则" },
      RULESET_LIST.map((rs) => {
        const btn = el(
          "button",
          {
            type: "button",
            class: `ruleset-option${rs.id === selectedRuleset ? " selected" : ""}`,
            dataset: { value: rs.id },
            "data-testid": `ruleset-option-${rs.id}`,
            "aria-pressed": rs.id === selectedRuleset ? "true" : "false",
            onClick: () => selectRuleset(rs.id),
          },
          el("span", { class: "ruleset-option-icon", "aria-hidden": "true" }, rs.icon),
          el("span", { class: "ruleset-option-title" }, rs.label),
          el("span", { class: "ruleset-option-sub" }, rs.description),
          el(
            "div",
            { class: "ruleset-option-tags" },
            rs.tags.map((t) => el("span", { class: "ruleset-tag" }, t))
          )
        );
        optionButtons.set(rs.id, btn);
        return btn;
      })
    );

    let submitting = false;
    let submitBtn = null;

    async function doCreate(close) {
      if (submitting) return;
      const name = nameInput.value.trim();
      if (!name) {
        errorBanner.textContent = "请输入战役房间名称";
        errorBanner.hidden = false;
        nameInput.focus();
        return;
      }
      submitting = true;
      if (submitBtn) submitBtn.disabled = true;
      errorBanner.hidden = true;
      try {
        const payload = buildCreateRoomPayload({
          name,
          ruleset: selectedRuleset,
          rule: ruleSubtitleInput.value,
        });
        const created = await api.createRoom(payload);
        close();
        toast(`战役「${name}」已开团`, "ok");
        onEnterRoom(created.id);
      } catch (err) {
        errorBanner.textContent = err.message || "创建房间失败";
        errorBanner.hidden = false;
      } finally {
        submitting = false;
        if (submitBtn) submitBtn.disabled = false;
      }
    }

    openModal({
      title: "开设新战役",
      wide: true,
      buildBody: (body, close) => {
        const form = el(
          "form",
          {
            class: "field",
            style: { gap: "16px" },
            onSubmit: (e) => {
              e.preventDefault();
              doCreate(close);
            },
          },
          errorBanner,
          el(
            "label",
            { class: "field" },
            el("span", { class: "field-label" }, "战役名称"),
            nameInput
          ),
          el(
            "div",
            { class: "field" },
            el(
              "span",
              { class: "field-label" },
              "选择规则体系",
              el("span", { class: "field-hint" }, "右侧工具面板将自动按所选规则精简")
            ),
            rulesetGrid
          ),
          el(
            "label",
            { class: "field" },
            el(
              "span",
              { class: "field-label" },
              "规则版本标注（可选）",
              el("span", { class: "field-hint" }, "显示在房间简介中，如 CoC 7th / D&D 5e / 村规")
            ),
            ruleSubtitleInput
          )
        );
        body.appendChild(form);
        setTimeout(() => nameInput.focus(), 30);
      },
      buildFooter: (footer, close) => {
        submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          "data-testid": "create-room-submit",
          onClick: () => doCreate(close),
        }, "确认开团");
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          submitBtn
        );
      },
    });
  }

  function renderCampaignsTab() {
    const inviteInput = el("input", {
      type: "text",
      placeholder: "粘贴邀请码…",
      "data-testid": "join-invite-input",
    });
    const seatNameInput = el("input", {
      type: "text",
      placeholder: "席位名（可选）",
      maxlength: "48",
      "data-testid": "join-seat-name",
    });
    const joinBtn = el("button", {
      type: "submit",
      class: "btn-soft",
      "data-testid": "join-room-submit",
    }, "加入战役");

    const joinForm = el(
      "form",
      {
        class: "field",
        style: { gap: "10px" },
        onSubmit: async (e) => {
          e.preventDefault();
          const code = inviteInput.value.trim();
          if (!code) {
            toast("请先输入邀请码", "warn");
            inviteInput.focus();
            return;
          }
          joinBtn.disabled = true;
          try {
            const res = await api.joinRoom(code, seatNameInput.value);
            toast("已加入房间", "ok");
            onEnterRoom(res.id);
          } catch (err) {
            toast(err.message || "加入失败", "error");
          } finally {
            joinBtn.disabled = false;
          }
        },
      },
      el("div", { class: "form-row" }, inviteInput, seatNameInput),
      joinBtn
    );

    const hero = el(
      "section",
      { class: "lobby-hero" },
      el(
        "div",
        { class: "lobby-welcome" },
        el(
          "div",
          null,
          el("h1", null, `欢迎入席，${user?.name || ""}`),
          el("p", null, "选择一段正在进行的冒险，或以专属规则（CoC / D&D / 自定义）开启全新跑团战役。")
        ),
        el(
          "div",
          { class: "lobby-hero-actions" },
          el("button", {
            type: "button",
            class: "btn-primary",
            "data-testid": "open-create-room",
            onClick: openCreateRoomModal,
          }, "+ 创建新团"),
          el("button", {
            type: "button",
            "data-testid": "enter-lounge-btn",
            onClick: async () => {
              try {
                const res = await api.enterLounge();
                onEnterRoom(res.id);
              } catch (err) {
                toast(err.message || "无法进入公共闲聊室", "error");
              }
            },
          }, "☕ 公共闲聊室"),
          el("button", {
            type: "button",
            class: "btn-ghost",
            onClick: async () => {
              await onRefreshMe();
              toast("房间列表已刷新", "info", 1800);
            },
          }, "↻ 刷新")
        )
      ),
      el(
        "div",
        { class: "lobby-join-card" },
        el("h2", null, "凭邀请码加入"),
        el("span", { class: "field-hint" }, "向主持人获取房间邀请码，首次加入将自动分配玩家席位。"),
        joinForm
      )
    );

    const filteredRooms = currentRooms.filter((r) => {
      if (filterMode === "active") return !r.archived && r.type !== "lounge";
      if (filterMode === "archived") return Boolean(r.archived);
      if (filterMode === "lounge") return r.type === "lounge";
      return true;
    });

    const filterSeg = el(
      "div",
      { class: "segmented", role: "tablist" },
      [
        { id: "all", label: `全部 (${currentRooms.length})` },
        { id: "active", label: "进行中" },
        { id: "archived", label: "已归档" },
        { id: "lounge", label: "闲聊室" },
      ].map((f) =>
        el("button", {
          type: "button",
          class: filterMode === f.id ? "active" : "",
          onClick: () => {
            filterMode = f.id;
            renderMain();
          },
        }, f.label)
      )
    );

    const sectionBar = el(
      "div",
      { class: "lobby-section-bar" },
      el("h2", { class: "lobby-section-title" }, "我的战役与房间"),
      filterSeg
    );

    const grid = filteredRooms.length
      ? el(
          "div",
          { class: "room-grid", "data-testid": "lobby-room-grid" },
          filteredRooms.map((r) => {
            const rsId = r.type === "lounge" ? "custom" : normalizeRuleset(r);
            const rsMeta = getRulesetMeta(rsId);
            const badges = [];
            if (r.type === "lounge") {
              badges.push(el("span", { class: "badge badge-ooc" }, "公共闲聊"));
            } else {
              badges.push(el("span", { class: `badge ${rsMeta.badgeClass}` }, `${rsMeta.icon} ${rsMeta.shortLabel}`));
            }
            if (r.archived || r.siteArchived) {
              badges.push(el("span", { class: "badge badge-warn" }, r.siteArchived ? "站点封存" : "已结团"));
            }

            const roleLabel = ROLE_LABELS[r.role] || r.role || "成员";
            return el(
              "button",
              {
                type: "button",
                class: "room-card",
                dataset: { ruleset: rsId, roomId: r.id },
                "data-testid": `room-card-${r.id}`,
                onClick: () => onEnterRoom(r.id),
              },
              el(
                "div",
                { class: "room-card-top" },
                el("div", { class: "room-card-name" }, r.name || "未命名房间"),
                el("div", { style: { display: "flex", gap: "5px", flexShrink: "0" } }, badges)
              ),
              el(
                "div",
                { class: "room-card-meta" },
                el(
                  "div",
                  { style: { display: "flex", gap: "6px", alignItems: "center" } },
                  el("span", { class: "badge" }, roleLabel),
                  r.isOwner ? el("span", { class: "badge badge-accent" }, "房主") : null,
                  el("span", null, `${r.seats ?? 0} 席`)
                ),
                el("span", { class: "font-mono" }, formatRelativeTime(r.updated))
              )
            );
          })
        )
      : el("div", { class: "empty-state" }, "暂无符合筛选条件的房间。点击上方「创建新团」或输入邀请码开始跑团！");

    mainContainer.append(hero, sectionBar, grid);
  }

  async function loadAgents() {
    if (agentsState.loading) return;
    agentsState.loading = true;
    agentsState.error = "";
    renderMain();
    try {
      const data = await api.listAgents();
      agentsState.agents = Array.isArray(data.agents) ? data.agents : [];
      agentsState.legacy = Array.isArray(data.legacy) ? data.legacy : [];
      agentsState.loaded = true;
    } catch (err) {
      agentsState.error = err.message || "加载 AI 列表失败";
    } finally {
      agentsState.loading = false;
      renderMain();
    }
  }

  function showPairingModal(agentName, pairResult) {
    const instructions = buildSetupInstructions(pairResult.code, agentName);
    const expiresText = pairResult.expiresAt
      ? `有效期至 ${new Date(pairResult.expiresAt).toLocaleTimeString()}`
      : "10 分钟内有效";

    openModal({
      title: `配对 AI · ${agentName}`,
      buildBody: (body) => {
        body.append(
          el("div", { class: "banner-alert warn" }, `一次性配对码仅本次显示（${expiresText}），请发送给目标 Agent 或本机桥接器。`),
          el("div", { class: "field" }, el("span", { class: "field-label" }, "完整接入说明（含指南地址与配对码）"), el("pre", { class: "copy-box" }, instructions)),
          el("div", { class: "field" }, el("span", { class: "field-label" }, "纯配对码"), el("pre", { class: "copy-box" }, pairResult.code))
        );
      },
      buildFooter: (footer, close) => {
        footer.append(
          el("button", {
            type: "button",
            class: "btn-soft",
            onClick: async () => {
              const ok = await copyText(pairResult.code);
              toast(ok ? "已复制配对码" : "复制失败，请手动选中复制", ok ? "ok" : "warn");
            },
          }, "仅复制配对码"),
          el("button", {
            type: "button",
            class: "btn-primary",
            onClick: async () => {
              const ok = await copyText(instructions);
              toast(ok ? "已复制完整接入说明" : "复制失败，请手动选中复制", ok ? "ok" : "warn");
            },
          }, "复制完整接入文案"),
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "关闭")
        );
      },
    });
  }

  function renderAgentsTab() {
    const createNameInput = el("input", {
      type: "text",
      placeholder: "为新的 AI 伙伴取个名字…",
      maxlength: "48",
      "data-testid": "agent-create-name",
    });
    let pendingCreateReqId = null;
    const createBtn = el("button", { type: "submit", class: "btn-primary" }, "+ 创建 AI");

    const createForm = el(
      "form",
      {
        style: { display: "flex", gap: "10px", alignItems: "center", flexWrap: "wrap" },
        onSubmit: async (e) => {
          e.preventDefault();
          const name = createNameInput.value.trim();
          if (!name) return;
          if (!pendingCreateReqId) pendingCreateReqId = uid("req");
          createBtn.disabled = true;
          try {
            await api.createAgent(name, pendingCreateReqId);
            pendingCreateReqId = null;
            createNameInput.value = "";
            toast(`已创建 AI「${name}」`, "ok");
            await loadAgents();
          } catch (err) {
            if (err.status >= 400 && err.status < 500) pendingCreateReqId = null;
            toast(err.message || "创建 AI 失败", "error");
          } finally {
            createBtn.disabled = false;
          }
        },
      },
      el("div", { style: { flex: "1 1 240px" } }, createNameInput),
      createBtn,
      el("button", { type: "button", class: "btn-ghost", onClick: () => loadAgents() }, "↻ 刷新")
    );

    mainContainer.append(
      el(
        "div",
        { class: "lobby-section-bar" },
        el("h2", { class: "lobby-section-title" }, "我的 AI 身份与跨房调度"),
        el("span", { class: "field-hint" }, "配对设备一次后，可在大厅将 AI 派遣到不同战役或公共闲聊室。")
      ),
      el("div", { class: "tool-card" }, createForm)
    );

    if (agentsState.error) {
      mainContainer.append(el("div", { class: "banner-alert error" }, agentsState.error));
    }

    if (agentsState.loading && !agentsState.loaded) {
      mainContainer.append(el("div", { class: "empty-state" }, "正在载入 AI 列表…"));
      return;
    }

    const roomChoices = currentRooms.filter((r) => !r.archived && !r.siteArchived);

    if (!agentsState.agents.length) {
      mainContainer.append(el("div", { class: "empty-state" }, "你还没有专属 AI 身份。在上方创建一个新 AI，或在下方认领旧席。"));
    } else {
      const grid = el(
        "div",
        { class: "agents-grid" },
        agentsState.agents.map((ag) => {
          const activeRoomObj = currentRooms.find((r) => r.id === ag.activeRoom);
          const roomSelect = el(
            "select",
            { style: { flex: "1" } },
            el("option", { value: "lounge", selected: activeRoomObj?.type === "lounge" }, "公共闲聊室 (lounge)"),
            roomChoices.map((r) =>
              el("option", { value: r.id, selected: r.id === ag.activeRoom }, `${r.name} (${ROLE_LABELS[r.role] || r.role})`)
            )
          );

          const roleSelect = el(
            "select",
            { style: { width: "100px" } },
            ["pl", "kp", "assistant", "observer"].map((role) =>
              el("option", { value: role, selected: (ag.role || "pl") === role }, ROLE_LABELS[role])
            )
          );

          return el(
            "div",
            { class: "agent-card" },
            el(
              "div",
              { class: "agent-card-head" },
              el(
                "div",
                { style: { display: "flex", alignItems: "center", gap: "8px", minWidth: "0" } },
                el("span", { class: `agent-status-dot${ag.online ? " online" : ""}`, title: ag.online ? "桥接在线" : "离线" }),
                el("strong", { class: "truncate", style: { fontSize: "15px" } }, ag.name)
              ),
              el("span", { class: `badge ${ag.online ? "badge-ok" : ""}` }, ag.online ? "在线" : "待命")
            ),
            ag.persona
              ? el("div", { class: "field-hint", style: { lineHeight: "1.5" } }, ag.persona)
              : null,
            el(
              "div",
              { class: "field-hint" },
              `当前位置：${activeRoomObj ? activeRoomObj.name : (ag.activeRoom || "未入房（待命）")}`,
              ag.role ? ` · ${ROLE_LABELS[ag.role] || ag.role}` : ""
            ),
            el(
              "div",
              { style: { display: "flex", gap: "6px" } },
              roomSelect,
              roleSelect,
              el("button", {
                type: "button",
                class: "btn-sm btn-soft",
                onClick: async () => {
                  try {
                    await api.moveAgentRoom(ag.id, roomSelect.value, roleSelect.value);
                    toast(`已将「${ag.name}」派往目标房间`, "ok");
                    await loadAgents();
                  } catch (err) {
                    toast(err.message || "调度失败", "error");
                  }
                },
              }, "派遣")
            ),
            el(
              "div",
              { style: { display: "flex", flexWrap: "wrap", gap: "6px", marginTop: "2px" } },
              el("button", {
                type: "button",
                class: "btn-sm",
                onClick: async () => {
                  try {
                    const pairRes = await api.pairAgent(ag.id, uid("req"));
                    showPairingModal(ag.name, pairRes);
                  } catch (err) {
                    toast(err.message || "签发配对码失败", "error");
                  }
                },
              }, "签发配对码"),
              el("button", {
                type: "button",
                class: "btn-sm btn-ghost",
                onClick: async () => {
                  const ok = await copyText(buildWakeInstructions(ag.name));
                  toast(ok ? "已复制点名唤醒配置指引" : "复制失败", ok ? "ok" : "warn");
                },
              }, "配置点名唤醒"),
              el("button", {
                type: "button",
                class: "btn-sm btn-danger",
                onClick: async () => {
                  try {
                    await api.disconnectAgent(ag.id);
                    toast(`已断开「${ag.name}」的设备授权`, "info");
                    await loadAgents();
                  } catch (err) {
                    toast(err.message || "断开失败", "error");
                  }
                },
              }, "断开设备")
            )
          );
        })
      );
      mainContainer.append(grid);
    }

    if (agentsState.legacy.length) {
      mainContainer.append(
        el("h3", { class: "lobby-section-title", style: { fontSize: "16px", marginTop: "8px" } }, "可认领的房间旧席"),
        el(
          "div",
          { class: "agents-grid" },
          agentsState.legacy.map((item) =>
            el(
              "div",
              { class: "agent-card" },
              el("strong", null, item.name),
              el("span", { class: "field-hint" }, `所在房间：${item.roomName || item.room}`),
              el("button", {
                type: "button",
                class: "btn-soft btn-sm",
                onClick: async () => {
                  try {
                    await api.claimLegacyAgent(item.room, item.seat, uid("req"));
                    toast(`已认领旧席「${item.name}」`, "ok");
                    await loadAgents();
                  } catch (err) {
                    toast(err.message || "认领失败", "error");
                  }
                },
              }, "认领为大厅 AI")
            )
          )
        )
      );
    }
  }

  function renderMain() {
    navCampaignsBtn.classList.toggle("active", activeTab === "campaigns");
    navAgentsBtn.classList.toggle("active", activeTab === "agents");
    clear(mainContainer);
    if (activeTab === "agents") {
      renderAgentsTab();
    } else {
      renderCampaignsTab();
    }
    mainContainer.append(el("a", {href:"/v3/"}, "打开幕间跑团桌 ↗"));
  }

  renderMain();

  return {
    updateRooms(nextRooms) {
      currentRooms = Array.isArray(nextRooms) ? nextRooms : [];
      if (activeTab === "campaigns") renderMain();
    },
    destroy() {},
  };
}
