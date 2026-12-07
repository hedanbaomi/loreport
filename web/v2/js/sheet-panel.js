/**
 * Loreport V2 — Ruleset-Adaptive Character Sheet Panel
 * - coc: HP / SAN / MP / LUCK vital gauges + skill half/fifth thresholds + investigator archive
 * - dnd: HP / Spell Slots vitals + D&D 6-ability modifiers + spells/gear archive (zero SAN/LUCK clutter)
 * - custom: all resource trackers + custom resource-key mapping
 */

import { hasPerm, isRoomWritable, normalizeRuleset } from "./contract.js";
import { clear, el, openModal, toast } from "./dom.js";

const COC_VITALS = [
  { res: "hp", label: "HP 体力", cls: "hp", aliases: ["HP", "生命", "体力"], maxAliases: ["HP_MAX", "HP上限", "最大HP", "HPMax", "MAXHP"] },
  { res: "san", label: "SAN 理智", cls: "san", aliases: ["SAN", "理智", "理智值"], maxAliases: ["SAN上限", "最大SAN", "SANMax", "MAXSAN"] },
  { res: "mp", label: "MP 魔法", cls: "mp", aliases: ["MP", "魔法", "魔力"], maxAliases: ["MP上限", "最大MP", "MPMax", "MAXMP"] },
  { res: "luck", label: "幸运 LUCK", cls: "luck", aliases: ["幸运", "LUCK", "运气"], maxAliases: [] },
];

const DND_VITALS = [
  { res: "hp", label: "HP 生命", cls: "hp", aliases: ["HP", "生命", "生命值"], maxAliases: ["HP_MAX", "HP上限", "最大HP", "HPMax", "MAXHP"] },
  { res: "slots", label: "法术位", cls: "slots", aliases: ["法术位", "SLOTS", "环位"], maxAliases: ["法术位上限", "最大法术位"] },
];

const CUSTOM_VITALS = [
  ...COC_VITALS,
  { res: "ammo", label: "弹药", cls: "luck", aliases: ["弹药", "AMMO"], maxAliases: [] },
  { res: "slots", label: "法术位", cls: "slots", aliases: ["法术位", "SLOTS"], maxAliases: [] },
];

const DND_CORE_SIX = new Set(["str", "dex", "con", "int", "wis", "cha", "力量", "敏捷", "体质", "智力", "感知", "魅力"]);

function findCoreKey(card, resName, aliases) {
  const core = card?.core || {};
  const mapped = card?.resources?.[resName];
  if (mapped && core[mapped] !== undefined) return mapped;
  for (const alias of aliases) {
    const found = Object.keys(core).find((k) => k.toLowerCase() === alias.toLowerCase());
    if (found) return found;
  }
  return aliases[0];
}

function findCoreMax(card, maxAliases) {
  const core = card?.core || {};
  for (const alias of maxAliases) {
    const found = Object.keys(core).find((k) => k.toLowerCase() === alias.toLowerCase());
    if (found && Number(core[found]) > 0) return Number(core[found]);
  }
  return null;
}

export function createSheetPanel({ act, onQuickRollAttribute }) {
  let currentView = null;
  let selectedCardId = "";
  let statSearch = "";
  let lastRenderDigest = "";

  const root = el("div", {
    style: { display: "flex", flexDirection: "column", gap: "12px" },
    "data-testid": "panel-sheet",
  });

  const topSelectorBar = el("div", { style: { display: "flex", gap: "6px", alignItems: "center" } });
  const cardPicker = el("select", { style: { flex: "1" }, "aria-label": "切换角色卡", "data-testid": "sheet-card-select" });
  cardPicker.addEventListener("change", () => {
    selectedCardId = cardPicker.value;
    lastRenderDigest = "";
    renderCardDetail();
  });

  const createMyCardBtn = el("button", {
    type: "button",
    class: "btn-soft btn-sm",
    "data-testid": "sheet-create-self",
    onClick: () => openCreateCardModal(false),
  }, "+ 建卡");

  const createNpcBtn = el("button", {
    type: "button",
    class: "btn-ghost btn-sm",
    hidden: true,
    onClick: () => openCreateCardModal(true),
  }, "+ NPC");

  topSelectorBar.append(cardPicker, createMyCardBtn, createNpcBtn);

  const detailHost = el("div", { style: { display: "flex", flexDirection: "column", gap: "12px" } });
  const requestsHost = el("div", { style: { display: "flex", flexDirection: "column", gap: "8px" } });

  root.append(topSelectorBar, detailHost, requestsHost);

  function openCreateCardModal(isNpc) {
    const nameInput = el("input", {
      type: "text",
      placeholder: isNpc ? "NPC 角色名" : (currentView?.me?.name || "角色名"),
      value: isNpc ? "" : (currentView?.me?.name || ""),
      maxlength: "100",
    });

    openModal({
      title: isNpc ? "创建 NPC 角色卡" : "创建我的角色卡",
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "角色名称"), nameInput)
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
              if (!name) {
                toast("请输入角色名称", "warn");
                return;
              }
              const data = isNpc ? { name, npc: true, seat: null } : { name };
              try {
                await act("game.card_create", data);
                toast(`角色卡「${name}」已创建`, "ok");
                close();
              } catch (err) {
                toast(err.message || "建卡失败", "error");
              }
            },
          }, "确认创建")
        );
      },
    });
  }

  function openStModal(card) {
    const rs = normalizeRuleset(currentView);
    const placeholder = rs === "coc"
      ? ".st 力量60 敏捷55 意志65 HP12 HP_MAX12 SAN65 MP13 幸运50 侦查70 图书馆60"
      : rs === "dnd"
        ? ".st 力量16 敏捷14 体质15 智力10 感知12 魅力8 HP24 HP_MAX24 AC16 法术位3"
        : ".st HP12 力量60 敏捷50";
    const input = el("textarea", { rows: "4", placeholder });
    openModal({
      title: `批量录入属性 (.st) · ${card.name}`,
      buildBody: (body) => {
        body.append(
          el("div", { class: "field-hint" }, "支持标准 .st 文本，单次最多 100 项数值。"),
          input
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
              if (!input.value.trim()) return;
              try {
                await act("game.st", { card: card.id, text: input.value.trim() });
                toast("属性录入已提交", "ok");
                close();
              } catch (err) {
                toast(err.message || "录入失败", "error");
              }
            },
          }, "提交录入")
        );
      },
    });
  }

  function openImportTextModal(card) {
    const input = el("textarea", {
      rows: "8",
      placeholder: "粘贴完整角色卡文本（含属性、技能、HP: 10/12、背包、背景、法术等栏目）…",
    });
    openModal({
      title: `文本导入角色卡 · ${card.name}`,
      wide: true,
      buildBody: (body) => {
        body.append(input);
        setTimeout(() => input.focus(), 20);
      },
      buildFooter: (footer, close) => {
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          el("button", {
            type: "button",
            class: "btn-primary",
            onClick: async () => {
              if (!input.value.trim()) return;
              try {
                await act("game.import", { card: card.id, text: input.value });
                toast("角色卡文本导入已提交", "ok");
                close();
              } catch (err) {
                toast(err.message || "导入失败", "error");
              }
            },
          }, "导入")
        );
      },
    });
  }

  function openEditStatModal(card, key, currentValue) {
    const keyInput = el("input", { type: "text", value: key || "", placeholder: "属性或技能名", maxlength: "80" });
    const valInput = el("input", { type: "number", value: currentValue !== undefined ? String(currentValue) : "0" });
    const actionSel = el(
      "select",
      null,
      el("option", { value: "set" }, "设为指定值 (set)"),
      el("option", { value: "delta" }, "增减变化量 (delta)"),
      el("option", { value: "half" }, "数值减半 (half)")
    );

    openModal({
      title: key ? `修改数值 · ${key}` : "新增数值项",
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "属性 / 技能名"), keyInput),
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "方式"), actionSel),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "数值"), valInput)
          )
        );
        setTimeout(() => (key ? valInput : keyInput).focus(), 20);
      },
      buildFooter: (footer, close) => {
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          el("button", {
            type: "button",
            class: "btn-primary",
            onClick: async () => {
              const k = keyInput.value.trim();
              if (!k) return;
              const change = { kind: "core", key: k, action: actionSel.value };
              if (actionSel.value !== "half") change.value = Number(valInput.value || 0);
              try {
                await act("game.change", { card: card.id, change });
                toast(`已提交 ${k} 变更`, "ok");
                close();
              } catch (err) {
                toast(err.message || "修改失败", "error");
              }
            },
          }, "保存")
        );
      },
    });
  }

  function openStatusModal(card) {
    const nameInput = el("input", { type: "text", placeholder: "如 中毒 / 疯狂 / 祝福 / 潜行", maxlength: "80" });
    const roundsInput = el("input", { type: "number", value: "0", min: "0", max: "10000" });
    const pubCheck = el("input", { type: "checkbox" });
    openModal({
      title: `添加状态 · ${card.name}`,
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "状态名称"), nameInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "持续轮数（0 表示持续）"), roundsInput),
          el("label", { class: "checkbox-row" }, pubCheck, "对其他席位公开此状态")
        );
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
              try {
                await act("game.change", {
                  card: card.id,
                  change: {
                    kind: "status",
                    name,
                    rounds: Math.max(0, Number(roundsInput.value || 0)),
                    public: pubCheck.checked,
                  },
                });
                toast(`已添加状态「${name}」`, "ok");
                close();
              } catch (err) {
                toast(err.message || "添加状态失败", "error");
              }
            },
          }, "添加")
        );
      },
    });
  }

  function openArchiveModal(card, sectionKey = "", initialText = "") {
    const keyInput = el("input", { type: "text", value: sectionKey, placeholder: "栏目名（如 背景 / 背包 / 法术 / 秘密）", maxlength: "80" });
    const textInput = el("textarea", { rows: "7", value: initialText, placeholder: "填写档案正文…" });
    openModal({
      title: sectionKey ? `编辑档案 · ${sectionKey}` : `新增档案栏目 · ${card.name}`,
      wide: true,
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "栏目名"), keyInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "正文"), textInput)
        );
      },
      buildFooter: (footer, close) => {
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          el("button", {
            type: "button",
            class: "btn-primary",
            onClick: async () => {
              const k = keyInput.value.trim();
              if (!k) return;
              const nextArchive = { ...(card.archive || {}), [k]: textInput.value };
              try {
                await act("game.card_sync", {
                  card: card.id,
                  base: card.archiveVersion ?? 0,
                  archive: nextArchive,
                });
                toast(`档案「${k}」已保存`, "ok");
                close();
              } catch (err) {
                toast(err.message || "保存档案失败", "error");
              }
            },
          }, "保存档案")
        );
      },
    });
  }

  function openShareModal(card, sectionKey) {
    const currentShared = new Set(card.shares?.[sectionKey] || []);
    const seats = (currentView?.seats || []).filter((s) => s.id !== card.seat);
    const checks = new Map();

    openModal({
      title: `分享栏目「${sectionKey}」`,
      buildBody: (body) => {
        if (!seats.length) {
          body.append(el("div", { class: "empty-state" }, "房间内暂无其他可分享席位"));
          return;
        }
        for (const s of seats) {
          const cb = el("input", { type: "checkbox", checked: currentShared.has(s.id) });
          checks.set(s.id, cb);
          body.append(el("label", { class: "checkbox-row" }, cb, `${s.name} (${s.role})`));
        }
      },
      buildFooter: (footer, close) => {
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          el("button", {
            type: "button",
            class: "btn-primary",
            onClick: async () => {
              const chosen = [...checks.entries()].filter(([, cb]) => cb.checked).map(([id]) => id);
              try {
                await act("game.share", { card: card.id, key: sectionKey, seats: chosen });
                toast("分享权限已更新", "ok");
                close();
              } catch (err) {
                toast(err.message || "更新分享失败", "error");
              }
            },
          }, "确认保存")
        );
      },
    });
  }

  function openSettleModal(card) {
    const rolls = [...(currentView?.game?.rolls || [])].reverse().filter((r) => Number(r.total) >= 0);
    if (!rolls.length) {
      toast("暂无可用于结算的非负骰点", "warn");
      return;
    }
    const rollSel = el(
      "select",
      null,
      rolls.slice(0, 20).map((r) => el("option", { value: r.id }, `#${r.total} (${r.label || r.expression || r.id})`))
    );
    const keyInput = el("input", { type: "text", value: card.resources?.hp || "HP" });
    const dirSel = el(
      "select",
      null,
      el("option", { value: "damage" }, "扣减 / 伤害 (damage)"),
      el("option", { value: "heal" }, "恢复 / 治疗 (heal)")
    );
    openModal({
      title: `按骰点结算数值 · ${card.name}`,
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "选择骰点"), rollSel),
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "目标数值键"), keyInput),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "方向"), dirSel)
          )
        );
      },
      buildFooter: (footer, close) => {
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          el("button", {
            type: "button",
            class: "btn-primary",
            onClick: async () => {
              try {
                const res = await act("game.settle", {
                  card: card.id,
                  roll: rollSel.value,
                  key: keyInput.value.trim() || "HP",
                  direction: dirSel.value,
                });
                toast(res?.status === "pending" ? "结算已提交主持审核" : "数值结算已应用", "ok");
                close();
              } catch (err) {
                toast(err.message || "结算失败", "error");
              }
            },
          }, "确认结算")
        );
      },
    });
  }

  function exportCardJson(card) {
    const payload = {
      format: "loreport-card-v1",
      card: card.id,
      name: card.name,
      appearance: card.appearance || "",
      statuses: card.statuses || [],
      core: card.core || {},
      archive: card.archive || {},
      archiveVersion: card.archiveVersion ?? 0,
    };
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${card.name || card.id}.loreport-card.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function triggerImportJson(card) {
    const fileInput = document.createElement("input");
    fileInput.type = "file";
    fileInput.accept = "application/json,.json";
    fileInput.addEventListener("change", async () => {
      const file = fileInput.files?.[0];
      if (!file) return;
      try {
        const parsed = JSON.parse(await file.text());
        if (parsed.format !== "loreport-card-v1" || parsed.card !== card.id || typeof parsed.archive !== "object") {
          toast("JSON 格式或角色卡 ID 不匹配", "error");
          return;
        }
        await act("game.card_sync", {
          card: card.id,
          base: parsed.archiveVersion ?? card.archiveVersion ?? 0,
          archive: parsed.archive,
        });
        toast("已从本地 JSON 同步档案", "ok");
      } catch (err) {
        toast(err.message || "读取或同步 JSON 失败", "error");
      }
    });
    fileInput.click();
  }

  function renderCardDetail() {
    clear(detailHost);
    if (!currentView) return;

    const rs = normalizeRuleset(currentView);
    const cards = currentView.game?.cards || [];
    const card = cards.find((c) => c.id === selectedCardId) || cards[0];
    if (!card) {
      detailHost.append(
        el("div", { class: "empty-state" }, "房间内暂无可见角色卡。点击右上角「+ 建卡」创建你的角色。")
      );
      return;
    }

    const writable = isRoomWritable(currentView) && currentView.me?.role !== "observer";
    const isFull = card.core !== undefined;
    const isCardAdmin = hasPerm(currentView, "cards");
    const canEdit = writable && isFull && (card.seat === currentView.me?.id || isCardAdmin);

    // Header Summary Card
    const headerBadges = [];
    if (card.npc) headerBadges.push(el("span", { class: "badge badge-accent" }, "NPC"));
    if (card.seat === currentView.me?.id) headerBadges.push(el("span", { class: "badge badge-ok" }, "我的角色"));
    if (!isFull && card.condition) headerBadges.push(el("span", { class: "badge badge-warn" }, card.condition));

    const headerActions = el("div", { style: { display: "flex", flexWrap: "wrap", gap: "5px" } });
    if (canEdit) {
      headerActions.append(
        el("button", { type: "button", class: "btn-xs btn-soft", onClick: () => openStModal(card) }, ".st 录入"),
        el("button", { type: "button", class: "btn-xs", onClick: () => openImportTextModal(card) }, "文本导入"),
        el("button", { type: "button", class: "btn-xs", onClick: () => openSettleModal(card) }, "骰点结算")
      );
      if (!card.npc && card.seat === currentView.me?.id) {
        headerActions.append(
          el("button", { type: "button", class: "btn-xs btn-ghost", onClick: () => exportCardJson(card) }, "导出JSON"),
          el("button", { type: "button", class: "btn-xs btn-ghost", onClick: () => triggerImportJson(card) }, "导入JSON")
        );
      }
    }
    if (card.npc && isCardAdmin && writable) {
      headerActions.append(
        el("button", {
          type: "button",
          class: "btn-xs",
          onClick: async () => {
            try {
              await act("game.card_visibility", { card: card.id, public: true });
              toast("已公开此 NPC 角色卡", "ok");
            } catch (err) {
              toast(err.message || "切换可见性失败", "error");
            }
          },
        }, "公开 NPC")
      );
    }

    const headCard = el(
      "div",
      { class: "tool-card" },
      el(
        "div",
        { class: "tool-card-head" },
        el("h3", { class: "tool-card-title" }, card.name || card.id),
        el("div", { style: { display: "flex", gap: "5px" } }, headerBadges)
      ),
      card.appearance
        ? el("div", { class: "field-hint", style: { lineHeight: "1.55" } }, card.appearance)
        : null,
      !isFull && card.hp !== undefined && card.hp !== null
        ? el("div", { class: "font-mono", style: { fontSize: "13px" } }, `HP: ${card.hp}${card.hpMax ? ` / ${card.hpMax}` : ""}`)
        : null,
      headerActions.childNodes.length ? headerActions : null
    );
    detailHost.append(headCard);

    if (!isFull) {
      // Teammate limited projection
      if ((card.statuses || []).length) {
        detailHost.append(
          el(
            "div",
            { class: "tool-card" },
            el("h3", { class: "tool-card-title" }, "公开状态"),
            el("div", { class: "status-chips" }, card.statuses.map((st) => el("span", { class: "badge" }, st.name)))
          )
        );
      }
      const sharedEntries = Object.entries(card.archive || {});
      if (sharedEntries.length) {
        detailHost.append(
          el(
            "div",
            { class: "tool-card" },
            el("h3", { class: "tool-card-title" }, "共享档案"),
            sharedEntries.map(([k, v]) =>
              el("div", { class: "archive-item" }, el("strong", { style: { fontSize: "12px" } }, k), el("div", { class: "archive-item-body" }, v))
            )
          )
        );
      }
      return;
    }

    // 1. Ruleset-Filtered Vital Gauges
    const vitalDefs = rs === "coc" ? COC_VITALS : rs === "dnd" ? DND_VITALS : CUSTOM_VITALS;
    const vitalsGrid = el(
      "div",
      { class: "vitals-grid", "data-testid": `${rs}-vitals` },
      vitalDefs.map((vd) => {
        const coreKey = findCoreKey(card, vd.res, vd.aliases);
        const val = card.core?.[coreKey];
        const maxVal = findCoreMax(card, vd.maxAliases);
        const pct = (val !== undefined && maxVal) ? Math.max(0, Math.min(100, (Number(val) / maxVal) * 100)) : (val !== undefined ? 100 : 0);

        const quickDelta = async (delta) => {
          try {
            await act("game.change", { card: card.id, change: { kind: "core", key: coreKey, action: "delta", value: delta } });
          } catch (err) {
            toast(err.message || "更新失败", "error");
          }
        };

        return el(
          "div",
          { class: "vital-box" },
          el("div", { class: "vital-head" }, el("span", null, vd.label), el("span", { class: "font-mono text-muted" }, coreKey)),
          el(
            "div",
            { class: "vital-value" },
            val !== undefined ? String(val) : "—",
            maxVal ? el("span", { class: "vital-max" }, `/ ${maxVal}`) : null
          ),
          el("div", { class: "vital-bar-track" }, el("div", { class: `vital-bar-fill ${vd.cls}`, style: { width: `${pct}%` } })),
          canEdit
            ? el(
                "div",
                { class: "vital-controls" },
                el("button", { type: "button", class: "btn-xs", onClick: () => quickDelta(-1) }, "-1"),
                el("button", { type: "button", class: "btn-xs", onClick: () => quickDelta(1) }, "+1"),
                el("button", { type: "button", class: "btn-xs btn-ghost", onClick: () => openEditStatModal(card, coreKey, val ?? 0) }, "改")
              )
            : null
        );
      })
    );
    detailHost.append(vitalsGrid);

    // 2. Core Stats & Skills Grid
    const coreEntries = Object.entries(card.core || {});
    const searchBox = el("input", {
      type: "search",
      value: statSearch,
      placeholder: rs === "coc" ? "筛选调查员技能或属性…" : "筛选属性或数值…",
      style: { padding: "5px 9px", fontSize: "12px" },
      onInput: () => {
        statSearch = searchBox.value.trim().toLowerCase();
        renderStatGrid();
      },
    });
    const statsGrid = el("div", { class: "stats-grid" });

    function renderStatGrid() {
      clear(statsGrid);
      const filtered = coreEntries.filter(([k]) => !statSearch || k.toLowerCase().includes(statSearch));
      if (!filtered.length) {
        statsGrid.append(el("div", { class: "field-hint", style: { gridColumn: "1 / -1" } }, "暂无匹配属性，可点击「.st 录入」快速导入。"));
        return;
      }
      for (const [k, v] of filtered) {
        const num = Number(v);
        let subTag = null;
        if (rs === "coc" && Number.isFinite(num) && num > 0) {
          subTag = el("span", { class: "stat-half" }, `${Math.floor(num / 2)}/${Math.floor(num / 5)}`);
        } else if (rs === "dnd" && Number.isFinite(num) && DND_CORE_SIX.has(k.toLowerCase())) {
          const mod = Math.floor((num - 10) / 2);
          subTag = el("span", { class: "stat-mod" }, mod >= 0 ? `+${mod}` : String(mod));
        }

        statsGrid.append(
          el(
            "button",
            {
              type: "button",
              class: "stat-cell",
              title: "点击直接带入检定，右键或使用「+ 数值」编辑",
              onClick: () => {
                if (onQuickRollAttribute) {
                  onQuickRollAttribute(card.id, k);
                } else if (canEdit) {
                  openEditStatModal(card, k, v);
                }
              },
            },
            el("span", { class: "stat-cell-key" }, k),
            el("span", { class: "stat-cell-val" }, el("span", null, String(v)), subTag)
          )
        );
      }
    }
    renderStatGrid();

    detailHost.append(
      el(
        "div",
        { class: "tool-card" },
        el(
          "div",
          { class: "tool-card-head" },
          el("h3", { class: "tool-card-title" }, rs === "coc" ? "调查员属性与技能" : rs === "dnd" ? "六维属性与能力" : "核心数值"),
          canEdit
            ? el("button", { type: "button", class: "btn-xs btn-soft", onClick: () => openEditStatModal(card, "", 0) }, "+ 数值")
            : null
        ),
        searchBox,
        statsGrid
      )
    );

    // 3. Statuses & Appearance
    const statusChips = el(
      "div",
      { class: "status-chips" },
      (card.statuses || []).length
        ? card.statuses.map((st) =>
            el(
              "span",
              { class: `badge ${st.expired ? "badge-danger" : st.public ? "badge-ok" : ""}` },
              `${st.name}${st.rounds ? ` (${st.rounds}轮)` : ""}${st.expired ? " · 到期" : ""}`,
              canEdit
                ? el("button", {
                    type: "button",
                    class: "btn-ghost btn-xs",
                    style: { padding: "0 3px" },
                    onClick: async () => {
                      try {
                        await act("game.change", { card: card.id, change: { kind: "status", name: st.name, remove: true } });
                      } catch (err) {
                        toast(err.message || "移除状态失败", "error");
                      }
                    },
                  }, "✕")
                : null
            )
          )
        : el("span", { class: "field-hint" }, "当前无异常状态")
    );

    detailHost.append(
      el(
        "div",
        { class: "tool-card" },
        el(
          "div",
          { class: "tool-card-head" },
          el("h3", { class: "tool-card-title" }, "状态与外貌"),
          canEdit
            ? el(
                "div",
                { style: { display: "flex", gap: "5px" } },
                el("button", { type: "button", class: "btn-xs", onClick: () => openStatusModal(card) }, "+ 状态"),
                el("button", {
                  type: "button",
                  class: "btn-xs btn-ghost",
                  onClick: () => {
                    const inp = el("textarea", { rows: "4", value: card.appearance || "", placeholder: "公开外貌描写…" });
                    openModal({
                      title: `编辑公开外貌 · ${card.name}`,
                      buildBody: (b) => b.append(inp),
                      buildFooter: (f, close) => {
                        f.append(
                          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
                          el("button", {
                            type: "button",
                            class: "btn-primary",
                            onClick: async () => {
                              try {
                                await act("game.change", { card: card.id, change: { kind: "appearance", value: inp.value } });
                                toast("外貌已更新", "ok");
                                close();
                              } catch (err) {
                                toast(err.message || "更新失败", "error");
                              }
                            },
                          }, "保存")
                        );
                      },
                    });
                  },
                }, "外貌")
              )
            : null
        ),
        statusChips
      )
    );

    // 4. Archive Sections (Background / Inventory / Spells / Secrets)
    const archiveEntries = Object.entries(card.archive || {});
    detailHost.append(
      el(
        "div",
        { class: "tool-card" },
        el(
          "div",
          { class: "tool-card-head" },
          el("h3", { class: "tool-card-title" }, rs === "dnd" ? "背包、法术与背景档案" : "调查员档案与物品"),
          canEdit
            ? el("button", { type: "button", class: "btn-xs btn-soft", onClick: () => openArchiveModal(card) }, "+ 栏目")
            : null
        ),
        archiveEntries.length
          ? archiveEntries.map(([k, v]) => {
              const sharedCount = (card.shares?.[k] || []).length;
              return el(
                "div",
                { class: "archive-item" },
                el(
                  "div",
                  { class: "tool-card-head" },
                  el("strong", { style: { fontSize: "12.5px" } }, k),
                  canEdit
                    ? el(
                        "div",
                        { style: { display: "flex", gap: "4px" } },
                        el("button", { type: "button", class: "btn-xs btn-ghost", onClick: () => openShareModal(card, k) }, sharedCount ? `分享(${sharedCount})` : "分享"),
                        el("button", { type: "button", class: "btn-xs", onClick: () => openArchiveModal(card, k, v) }, "编辑")
                      )
                    : null
                ),
                el("div", { class: "archive-item-body" }, v || "（空）")
              );
            })
          : el("div", { class: "field-hint" }, "暂无文字档案，点击「+ 栏目」记录背景、背包或法术。")
      )
    );
  }

  function renderRequests(view) {
    clear(requestsHost);
    const pending = (view?.game?.requests || []).filter((r) => r.status === "pending");
    if (!pending.length) return;
    const isCardAdmin = hasPerm(view, "cards") && isRoomWritable(view);
    const cardMap = new Map((view?.game?.cards || []).map((c) => [c.id, c.name]));

    requestsHost.append(
      el(
        "div",
        { class: "tool-card" },
        el("h3", { class: "tool-card-title" }, `待审批改卡申请 (${pending.length})`),
        pending.map((req) =>
          el(
            "div",
            { class: "archive-item" },
            el("div", { style: { fontSize: "12px", fontWeight: "600" } }, `${cardMap.get(req.card) || req.card} · ${req.change?.kind || ""}`),
            el("div", { class: "field-hint font-mono" }, JSON.stringify(req.change)),
            isCardAdmin
              ? el(
                  "div",
                  { style: { display: "flex", gap: "6px", marginTop: "4px" } },
                  el("button", {
                    type: "button",
                    class: "btn-xs btn-primary",
                    onClick: async () => {
                      try {
                        await act("game.review", { id: req.id, approve: true });
                        toast("已通过改卡申请", "ok");
                      } catch (err) {
                        toast(err.message || "审批失败", "error");
                      }
                    },
                  }, "通过"),
                  el("button", {
                    type: "button",
                    class: "btn-xs btn-danger",
                    onClick: async () => {
                      try {
                        await act("game.review", { id: req.id, approve: false });
                        toast("已驳回申请", "info");
                      } catch (err) {
                        toast(err.message || "驳回失败", "error");
                      }
                    },
                  }, "驳回")
                )
              : el("span", { class: "badge badge-warn" }, "等待主持审核")
          )
        )
      )
    );
  }

  return {
    el: root,
    update(view) {
      currentView = view;
      const cards = view?.game?.cards || [];
      const meId = view?.me?.id;
      const hasMyCard = cards.some((c) => c.id === meId || c.seat === meId);
      const writable = isRoomWritable(view) && view?.me?.role !== "observer";
      createMyCardBtn.hidden = hasMyCard || !writable;
      createNpcBtn.hidden = !hasPerm(view, "cards") || !writable;

      // Sync card picker options
      const pickerSig = cards.map((c) => `${c.id}:${c.name}:${c.npc ? 1 : 0}`).join("|");
      if (cardPicker.dataset.sig !== pickerSig) {
        cardPicker.dataset.sig = pickerSig;
        clear(cardPicker);
        if (!cards.length) {
          cardPicker.appendChild(el("option", { value: "" }, "暂无角色卡"));
        } else {
          for (const c of cards) {
            cardPicker.appendChild(el("option", { value: c.id }, `${c.name || c.id}${c.npc ? " [NPC]" : ""}`));
          }
        }
        if (!selectedCardId || !cards.some((c) => c.id === selectedCardId)) {
          const mine = cards.find((c) => c.seat === meId);
          selectedCardId = mine ? mine.id : (cards[0]?.id || "");
        }
        cardPicker.value = selectedCardId;
      }

      const activeCard = cards.find((c) => c.id === selectedCardId) || cards[0] || null;
      const digest = JSON.stringify({
        rs: normalizeRuleset(view),
        card: activeCard,
        writable,
        isAdmin: hasPerm(view, "cards"),
      });
      if (digest !== lastRenderDigest) {
        lastRenderDigest = digest;
        renderCardDetail();
      }
      renderRequests(view);
    },
  };
}
