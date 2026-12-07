/**
 * Loreport V2 — Shared Backend/UI Contract Configuration
 * Single place to keep ruleset definitions, UI switcher keys, room URL handoff,
 * and idle-chat contract synced with backend-core.
 */

export const UI_VERSION_STORAGE_KEY = "loreport_ui_version";
export const THEME_STORAGE_KEY = "loreport_v2_theme";
export const CLASSIC_ENTRY_PATH = "/";
export const V2_ENTRY_PATH = "/v2/";

export const RULESETS = Object.freeze({
  coc: {
    id: "coc",
    shortLabel: "CoC",
    label: "CoC · 克苏鲁的呼唤",
    defaultRuleName: "CoC 7th",
    icon: "◈",
    description: "百分骰奖惩检定、理智/幸运追踪、调查员卡与线索白板。",
    tags: ["1d100 奖惩骰", "HP / SAN / MP / 幸运", "线索白板"],
    badgeClass: "badge-coc",
    tabs: [
      { id: "dice", label: "CoC 检定" },
      { id: "sheet", label: "调查员" },
      { id: "scenes", label: "场景线索" },
      { id: "studio", label: "团务" },
    ],
  },
  dnd: {
    id: "dnd",
    shortLabel: "D&D",
    label: "D&D · 龙与地下城",
    defaultRuleName: "D&D 5e",
    icon: "❖",
    description: "d20 优势/劣势检定、先攻战斗轮、属性调整值与法术位。",
    tags: ["d20 优/劣势", "先攻战斗轮", "法术位 & DC"],
    badgeClass: "badge-dnd",
    tabs: [
      { id: "dice", label: "D&D 掷骰" },
      { id: "combat", label: "战斗先攻" },
      { id: "sheet", label: "角色卡" },
      { id: "scenes", label: "战术地图" },
      { id: "studio", label: "团务" },
    ],
  },
  custom: {
    id: "custom",
    shortLabel: "自定义",
    label: "自定义 · 完整工坊",
    defaultRuleName: "通用",
    icon: "✦",
    description: "开放全部规则引擎：通用/CoC/D&D 骰式、完整战斗与自定义卡。",
    tags: ["全规则骰式", "战斗 & 宏", "自由资源"],
    badgeClass: "badge-custom",
    tabs: [
      { id: "dice", label: "掷骰" },
      { id: "sheet", label: "角色卡" },
      { id: "combat", label: "战斗" },
      { id: "scenes", label: "场景" },
      { id: "studio", label: "团务" },
    ],
  },
});

export const RULESET_LIST = [RULESETS.coc, RULESETS.dnd, RULESETS.custom];

/**
 * Normalize ruleset from room summary or room snapshot.
 * Checks canonical `ruleset` field first, then `settings.ruleset`, then infers from `rule`.
 */
export function normalizeRuleset(source) {
  const rawDirect = typeof source === "string"
    ? source
    : (source?.ruleset ?? source?.settings?.ruleset ?? "");
  const direct = String(rawDirect || "").trim().toLowerCase();
  if (direct === "coc" || direct === "dnd" || direct === "custom") {
    return direct;
  }

  const ruleText = typeof source === "string"
    ? source
    : String(source?.rule ?? source?.settings?.rule ?? "");
  const lower = ruleText.trim().toLowerCase();
  if (!lower) return "custom";
  if (lower.includes("coc") || lower.includes("克苏鲁") || lower.includes("call of cthulhu")) {
    return "coc";
  }
  if (lower.includes("dnd") || lower.includes("d&d") || lower.includes("龙与地下城") || lower.includes("5e")) {
    return "dnd";
  }
  return "custom";
}

export function getRulesetMeta(source) {
  return RULESETS[normalizeRuleset(source)] || RULESETS.custom;
}

export function getTabsForRuleset(source) {
  return getRulesetMeta(source).tabs;
}

export function buildCreateRoomPayload({ name, ruleset, rule }) {
  const normalized = normalizeRuleset(ruleset);
  const meta = RULESETS[normalized];
  const ruleLabel = (rule || "").trim() || meta.defaultRuleName;
  return {
    name: name.trim(),
    ruleset: normalized,
    rule: ruleLabel,
  };
}

/**
 * Parse room id from current URL hash (`#room/<rid>`) or query (`?room=<rid>`).
 */
export function parseRoomIdFromLocation(loc = window.location) {
  const hash = String(loc.hash || "");
  const m = hash.match(/^#\/?room\/([^/?#]+)/);
  if (m) return decodeURIComponent(m[1]);
  const params = new URLSearchParams(loc.search || "");
  const qRoom = params.get("room");
  return qRoom ? qRoom.trim() : null;
}

export function setRoomHash(roomId) {
  const targetHash = roomId ? `#room/${encodeURIComponent(roomId)}` : "";
  if (window.location.hash !== targetHash) {
    if (targetHash) {
      window.location.hash = targetHash;
    } else {
      history.replaceState(null, "", `${window.location.pathname}${window.location.search}`);
    }
  }
}

/**
 * Handle ?ui=classic or ?ui=v2 query override on /v2/ load.
 * Returns true if redirecting away to Classic UI.
 */
export function handleV2QueryOverride() {
  const params = new URLSearchParams(window.location.search || "");
  const ui = (params.get("ui") || "").trim().toLowerCase();
  if (ui === "classic") {
    try {
      window.localStorage.setItem(UI_VERSION_STORAGE_KEY, "classic");
    } catch {
      // Ignore storage errors
    }
    const hash = window.location.hash || "";
    window.location.replace(`${CLASSIC_ENTRY_PATH}${hash}`);
    return true;
  }
  if (ui === "v2") {
    try {
      window.localStorage.setItem(UI_VERSION_STORAGE_KEY, "v2");
    } catch {
      // Ignore storage errors
    }
    params.delete("ui");
    const nextSearch = params.toString() ? `?${params.toString()}` : "";
    history.replaceState(null, "", `${window.location.pathname}${nextSearch}${window.location.hash || ""}`);
  }
  return false;
}

/**
 * Switch seamlessly back to the Classic UI while preserving the active room.
 */
export function switchToClassicUI(roomId = null) {
  try {
    window.localStorage.setItem(UI_VERSION_STORAGE_KEY, "classic");
  } catch {
    // Ignore storage errors
  }
  const activeRid = roomId || parseRoomIdFromLocation();
  const hash = activeRid ? `#room/${encodeURIComponent(activeRid)}` : (window.location.hash || "");
  window.location.assign(`${CLASSIC_ENTRY_PATH}${hash}`);
}

export function getStoredTheme() {
  try {
    const val = window.localStorage.getItem(THEME_STORAGE_KEY);
    if (val === "light" || val === "dark") return val;
  } catch {
    // ignore
  }
  return "dark";
}

export function applyTheme(theme) {
  const next = theme === "light" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", next);
  try {
    window.localStorage.setItem(THEME_STORAGE_KEY, next);
  } catch {
    // ignore
  }
  return next;
}

/**
 * Detect whether an AI seat is currently thinking/busy based on seat status fields.
 */
export function isSeatThinking(seat) {
  if (!seat || seat.kind !== "ai") return false;
  const st = String(seat.status || "").toLowerCase();
  return (
    st === "thinking" ||
    st === "busy" ||
    st === "working" ||
    st === "generating" ||
    st === "responding" ||
    seat.thinking === true ||
    seat.busy === true
  );
}

export function isSeatOnline(seat) {
  if (!seat) return false;
  const st = String(seat.status || "").toLowerCase();
  if (seat.online === true) return true;
  return st === "online" || st === "idle" || st === "ready" || isSeatThinking(seat);
}

export const ROLE_LABELS = Object.freeze({
  kp: "主 KP",
  assistant: "副 KP",
  pl: "玩家",
  observer: "旁观",
});

export function hasPerm(view, perm) {
  const me = view?.me;
  if (!me) return false;
  if (me.role === "kp") return true;
  if (me.role !== "assistant") return false;
  const perms = Array.isArray(me.permissions) ? me.permissions : [];
  return perms.includes("*") || perms.includes(perm);
}

export function isRoomWritable(view) {
  if (!view) return false;
  return !view.archived && !view.siteArchived && view.kind !== "lounge";
}
