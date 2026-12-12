/**
 * Loreport V2 — Combat & Initiative Panel
 * Rendered in D&D and Custom ruleset rooms (strictly omitted in CoC rooms).
 */

import { hasPerm, isRoomWritable } from "./contract.js";
import { clear, el, openModal, toast } from "./dom.js";

export function createCombatPanel({ act }) {
  let currentView = null;
  let lastDigest = "";

  const root = el("div", {
    style: { display: "flex", flexDirection: "column", gap: "12px" },
    "data-testid": "panel-combat",
  });

  function openAddUnitModal() {
    const nameInput = el("input", { type: "text", placeholder: "单位名（如 哥布林弓手）", maxlength: "100" });
    const scoreInput = el("input", { type: "number", value: "10" });
    const hiddenCheck = el("input", { type: "checkbox" });
    const seatSel = el(
      "select",
      null,
      el("option", { value: "" }, "不绑定席位"),
      (currentView?.seats || []).map((s) => el("option", { value: s.id }, s.name))
    );
    const cardSel = el(
      "select",
      null,
      el("option", { value: "" }, "不绑定角色卡"),
      (currentView?.game?.cards || []).map((c) => el("option", { value: c.id }, c.name || c.id))
    );

    openModal({
      title: "添加先攻单位",
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "单位名称"), nameInput),
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "先攻值"), scoreInput),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "归属席位"), seatSel)
          ),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "关联角色卡"), cardSel),
          el("label", { class: "checkbox-row" }, hiddenCheck, "隐藏单位（仅主持可见）")
        );
        setTimeout(() => nameInput.focus(), 20);
      },
      buildFooter: (footer, close) => {
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          el("button", {
            type: "button",
            class: "btn-primary",
            onClick: async () => {
              const name = nameInput.value.trim();
              if (!name) return;
              const data = {
                name,
                score: Number(scoreInput.value || 0),
                hidden: hiddenCheck.checked,
              };
              if (seatSel.value) data.seat = seatSel.value;
              if (cardSel.value) data.card = cardSel.value;
              try {
                await act("game.unit", data);
                toast(`已添加先攻单位「${name}」`, "ok");
                close();
              } catch (err) {
                toast(err.message || "添加单位失败", "error");
              }
            },
          }, "添加")
        );
      },
    });
  }

  function openBatchUnitsModal() {
    const input = el("textarea", {
      rows: "5",
      placeholder: "每行一个单位，格式：单位名,先攻值,隐藏(可选 1/0)\n例如：\n哥布林A,14,0\n伏击刺客,18,1",
    });
    openModal({
      title: "批量添加先攻单位",
      buildBody: (body) => body.append(input),
      buildFooter: (footer, close) => {
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          el("button", {
            type: "button",
            class: "btn-primary",
            onClick: async () => {
              const lines = input.value.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
              if (!lines.length) return;
              const units = lines.map((line) => {
                const [name, scoreStr, hidStr] = line.split(/[，,]/).map((x) => x.trim());
                return {
                  name: name || "单位",
                  score: Number(scoreStr || 0),
                  hidden: hidStr === "1" || hidStr === "true" || hidStr === "隐藏",
                };
              });
              try {
                await act("game.unit_batch", { units });
                toast(`已批量添加 ${units.length} 个单位`, "ok");
                close();
              } catch (err) {
                toast(err.message || "批量添加失败", "error");
              }
            },
          }, "导入先攻表")
        );
      },
    });
  }

  function openMacroModal() {
    const nameInput = el("input", { type: "text", placeholder: "宏名称（如 火球术 / 长剑）", maxlength: "80" });
    const exprInput = el("input", { type: "text", placeholder: "骰式（须以骰项开始，如 8d6 或 1d8+4）", maxlength: "120" });
    const visSel = el(
      "select",
      null,
      el("option", { value: "public" }, "公开宏 (public)"),
      el("option", { value: "gm" }, "主持隐藏宏 (gm)")
    );
    openModal({
      title: "新建 / 更新骰点宏",
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "名称"), nameInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "骰式"), exprInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "可见性"), visSel)
        );
      },
      buildFooter: (footer, close) => {
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          el("button", {
            type: "button",
            class: "btn-primary",
            onClick: async () => {
              if (!nameInput.value.trim() || !exprInput.value.trim()) return;
              try {
                await act("game.macro", {
                  name: nameInput.value.trim(),
                  expression: exprInput.value.trim(),
                  visibility: visSel.value,
                });
                toast("宏已保存", "ok");
                close();
              } catch (err) {
                toast(err.message || "保存宏失败", "error");
              }
            },
          }, "保存")
        );
      },
    });
  }

  function render() {
    clear(root);
    if (!currentView) return;
    const game = currentView.game || {};
    const inCombat = game.mode === "combat";
    const isCombatAdmin = hasPerm(currentView, "combat") && isRoomWritable(currentView);
    const units = game.initiative || [];
    const currentUnit = units.find((u) => u.id === game.current) || null;
    const meId = currentView.me?.id;
    const canEndTurn = inCombat && currentUnit && !game.ended && (
      isCombatAdmin || currentUnit.seat === meId || currentUnit.controller === meId
    );

    // 1. Turn Flow Card
    const statusCard = el(
      "div",
      { class: "tool-card" },
      el(
        "div",
        { class: "tool-card-head" },
        el("h3", { class: "tool-card-title" }, inCombat ? `⚔ 战斗轮 · 第 ${game.round || 1} 轮` : "❖ 自由探索模式"),
        el("span", { class: `badge ${inCombat ? "badge-dnd" : ""}` }, inCombat ? (game.ended ? "本回合已结束" : "行动中") : "非战斗")
      ),
      currentUnit
        ? el(
            "div",
            { class: "banner-alert" },
            el("span", null, `当前行动：${currentUnit.name}`),
            game.proxy ? el("span", { class: "badge badge-accent" }, "代理中") : null
          )
        : null,
      game.reaction
        ? el(
            "div",
            { class: "banner-alert warn" },
            el("span", null, `临时响应：${game.reaction.reason || "响应中"}`),
            isCombatAdmin
              ? el("button", {
                  type: "button",
                  class: "btn-xs",
                  onClick: () => act("game.reaction", { seat: game.reaction.seat, complete: true }).catch((e) => toast(e.message, "error")),
                }, "结束响应")
              : null
          )
        : null,
      el(
        "div",
        { style: { display: "flex", flexWrap: "wrap", gap: "6px" } },
        isCombatAdmin
          ? el("button", {
              type: "button",
              class: inCombat ? "btn-sm" : "btn-room-accent btn-sm",
              "data-testid": "combat-toggle-mode",
              onClick: async () => {
                try {
                  await act("game.mode", { mode: inCombat ? "free" : "combat" });
                  toast(inCombat ? "已退出战斗轮" : "已进入战斗轮", "ok");
                } catch (err) {
                  toast(err.message || "切换模式失败", "error");
                }
              },
            }, inCombat ? "结束战斗" : "进入战斗轮")
          : null,
        isCombatAdmin && inCombat
          ? el("button", {
              type: "button",
              class: "btn-primary btn-sm",
              onClick: () => act("game.next", {}).catch((e) => toast(e.message, "error")),
            }, "下一回合 →")
          : null,
        canEndTurn
          ? el("button", {
              type: "button",
              class: "btn-soft btn-sm",
              onClick: () => act("game.end_turn", {}).catch((e) => toast(e.message, "error")),
            }, "结束本回合")
          : null,
        isCombatAdmin
          ? el("button", {
              type: "button",
              class: `btn-sm${game.collecting ? " btn-soft" : ""}`,
              onClick: () => act("game.collect", { enabled: !game.collecting }).catch((e) => toast(e.message, "error")),
            }, game.collecting ? "✓ 正在收集先攻" : "开启先攻收集")
          : null
      )
    );
    root.append(statusCard);

    // 2. Initiative Roster Card
    const initHeaderActions = el("div", { style: { display: "flex", gap: "4px", flexWrap: "wrap" } });
    if (isCombatAdmin) {
      initHeaderActions.append(
        el("button", { type: "button", class: "btn-xs btn-soft", onClick: openAddUnitModal }, "+ 单位"),
        el("button", { type: "button", class: "btn-xs", onClick: openBatchUnitsModal }, "批量")
      );
      if (units.length) {
        initHeaderActions.append(
          el("button", {
              type: "button",
              class: "btn-xs",
              onClick: async () => {
                try {
                  await act("game.initiative_auto", { ids: units.map((u) => u.id), expression: "1d20" });
                  toast("已自动代掷先攻", "ok");
                } catch (err) {
                  toast(err.message || "自动先攻失败", "error");
                }
              },
            }, "自动 1d20")
        );
      }
    }

    const initList = el("div", { class: "init-list" });
    if (!units.length) {
      initList.append(el("div", { class: "empty-state", style: { padding: "16px" } }, "先攻表为空。主持人可点击「+ 单位」添加参战单位。"));
    } else {
      for (let i = 0; i < units.length; i++) {
        const u = units[i];
        const isCurrent = u.id === game.current;
        const canProxy = inCombat && isCurrent && !game.ended && (isCombatAdmin || u.controller === meId);
        initList.append(
          el(
            "div",
            { class: `init-row${isCurrent ? " is-current" : ""}${u.active === false ? " is-inactive" : ""}` },
            el(
              "div",
              { style: { display: "flex", alignItems: "center", gap: "8px", minWidth: "0" } },
              el("span", { class: "init-score" }, String(u.score ?? 0)),
              el(
                "div",
                { style: { minWidth: "0" } },
                el("div", { class: "truncate", style: { fontWeight: "600", fontSize: "13px" } }, u.name),
                el(
                  "div",
                  { style: { display: "flex", gap: "4px", marginTop: "2px" } },
                  u.hidden ? el("span", { class: "badge badge-dm" }, "隐藏") : null,
                  u.active === false ? el("span", { class: "badge" }, "退场") : null
                )
              )
            ),
            el(
              "div",
              { style: { display: "flex", gap: "3px", flexShrink: "0" } },
              isCombatAdmin && inCombat && u.active !== false
                ? el("button", {
                    type: "button",
                    class: "btn-xs btn-ghost",
                    title: "设为当前行动单位",
                    onClick: () => act("game.focus", { id: u.id }).catch((e) => toast(e.message, "error")),
                  }, "▶")
                : null,
              canProxy
                ? el("button", {
                    type: "button",
                    class: "btn-xs btn-ghost",
                    title: "代理此单位场内发言",
                    onClick: () => act("game.proxy", { id: u.id }).catch((e) => toast(e.message, "error")),
                  }, "代演")
                : null,
              isCombatAdmin && i > 0
                ? el("button", {
                    type: "button",
                    class: "btn-xs btn-ghost",
                    title: "上移",
                    onClick: () => {
                      const ids = units.map((x) => x.id);
                      [ids[i - 1], ids[i]] = [ids[i], ids[i - 1]];
                      act("game.order", { ids }).catch((e) => toast(e.message, "error"));
                    },
                  }, "↑")
                : null,
              isCombatAdmin
                ? el("button", {
                    type: "button",
                    class: "btn-xs btn-danger",
                    title: "移除单位",
                    onClick: () => act("game.unit_remove", { id: u.id }).catch((e) => toast(e.message, "error")),
                  }, "✕")
                : null
            )
          )
        );
      }
    }

    root.append(
      el(
        "div",
        { class: "tool-card" },
        el("div", { class: "tool-card-head" }, el("h3", { class: "tool-card-title" }, `先攻列表 (${units.length})`), initHeaderActions),
        initList
      )
    );

    // 3. Combat Macros Management
    const macros = Object.entries(game.macros || {});
    if (isCombatAdmin || macros.length) {
      root.append(
        el(
          "div",
          { class: "tool-card" },
          el(
            "div",
            { class: "tool-card-head" },
            el("h3", { class: "tool-card-title" }, "⚡ 常用战斗宏"),
            isCombatAdmin ? el("button", { type: "button", class: "btn-xs btn-soft", onClick: openMacroModal }, "+ 宏") : null
          ),
          macros.length
            ? el(
                "div",
                { class: "quick-chips" },
                macros.map(([name, expr]) =>
                  el(
                    "span",
                    { class: "badge" },
                    `${name}: ${expr}`,
                    isCombatAdmin
                      ? el("button", {
                          type: "button",
                          class: "btn-ghost btn-xs",
                          style: { padding: "0 3px" },
                          onClick: () => act("game.macro", { name, delete: true }).catch((e) => toast(e.message, "error")),
                        }, "✕")
                      : null
                  )
                )
              )
            : el("span", { class: "field-hint" }, "尚未配置宏。")
        )
      );
    }
  }

  return {
    el: root,
    update(view) {
      currentView = view;
      const g = view?.game || {};
      const digest = JSON.stringify({
        mode: g.mode,
        round: g.round,
        current: g.current,
        ended: g.ended,
        collecting: g.collecting,
        initiative: g.initiative,
        reaction: g.reaction,
        proxy: g.proxy,
        macros: g.macros,
        admin: hasPerm(view, "combat"),
        writable: isRoomWritable(view),
      });
      if (digest !== lastDigest) {
        lastDigest = digest;
        render();
      }
    },
  };
}
