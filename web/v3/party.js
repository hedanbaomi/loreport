import { isSeatOnline, isSeatThinking, ROLE_LABELS, getRulesetMeta } from "/v2/js/contract.js";
import { el, glyph, action, sheet, copyText, model } from "./ui.js";
import { bringAgent } from "./companions.js";

function invitation(code) {
  const { dialog, area } = sheet("邀请团友");
  const value = el("code", { class: "invite-value" }, code);
  const note = el("p", { role: "status" }, "让团友在大厅点「凭码加入」，输入下方邀请码。");
  const button = action(
    "复制邀请码",
    async () => {
      const ok = await copyText(code);
      note.textContent = ok ? "已复制，请把邀请码发给团友。" : "未能自动复制，选中上方邀请码即可手动复制。";
    },
    "solid",
    "copy",
  );
  area.append(note, value, button);
  dialog.showModal();
}

export function partyPanel({ user, current, rooms, mention, refresh }) {
  let view;
  let art;
  const roster = el("ul", { class: "party-list" });
  const count = el("span");
  const detail = el("div", { class: "room-mini" });
  function showInvite() {
    if (current() && view.invite && !view.siteArchived && view.kind !== "lounge") invitation(view.invite);
  }
  const invite = action("邀请团友", showInvite, "solid", "plus");
  invite.hidden = true;
  function showAgents() {
    if (!current() || view.archived || view.siteArchived || view.me.role === "observer") return;
    bringAgent({
      current,
      rooms,
      onMove: refresh,
      target: {
        name: view.name,
        id: view.id,
        type: view.kind,
        role: view.me.role,
        isOwner: view.owner === user.id,
      },
    });
  }
  const add = action("带 AI 入桌", showAgents, "outline", "agent");
  const root = el(
    "aside",
    { class: "party", "aria-label": "本桌成员" },
    detail,
    el("div", { class: "party-actions" }, invite, add),
    el("div", { class: "party-heading" }, el("strong", null, "本桌席位"), count),
    roster,
  );
  const rows = new Map();
  function update(next) {
    view = next;
    const rule = getRulesetMeta(view);
    const lounge = view.kind === "lounge";
    const mood = lounge ? "lounge" : rule.id;
    if (art !== mood) {
      art = mood;
      detail.dataset.rule = mood;
      detail.replaceChildren(model(lounge ? "custom" : rule.id), el("span"));
    }
    const description = lounge ? "团友闲聊" : view.settings?.rule || rule.label;
    if (detail.lastChild.textContent !== description) detail.lastChild.textContent = description;
    invite.hidden = !view.invite || view.siteArchived || lounge;
    add.hidden = view.archived || view.siteArchived || view.me.role === "observer";
    count.textContent = String(view.seats.length);
    const live = new Set(view.seats.map((s) => s.id));
    for (const [id, row] of rows) {
      if (live.has(id)) continue;
      row.item.remove();
      rows.delete(id);
    }
    for (const s of view.seats) {
      let row = rows.get(s.id);
      if (!row) {
        const avatar = el("span", { class: "monogram", "aria-hidden": "true" });
        const name = el("strong");
        const role = el("small");
        const ping = action("@", () => mention(s.id), "quiet");
        const item = el("li", null, avatar, el("div", null, name, role), ping);
        row = { item, avatar, name, role, ping };
        rows.set(s.id, row);
        roster.append(item);
      }
      const self = s.id === view.me.id;
      const ai = s.kind === "ai";
      const status = ai
        ? isSeatThinking(s)
          ? "思考中"
          : s.status === "standby"
            ? "待命"
            : isSeatOnline(s)
              ? "在线"
              : "离线"
        : self
          ? "我"
          : "";
      const caption = [ROLE_LABELS[s.role] || s.role, ai ? "AI" : "", status].filter(Boolean).join(" · ");
      if (row.name.textContent !== s.name || row.role.textContent !== caption) {
        row.item.classList.toggle("companion", ai);
        row.avatar.replaceChildren(ai ? glyph("agent") : Array.from(s.name)[0]);
        row.name.textContent = s.name;
        row.role.textContent = caption;
        row.ping.title = "点名 " + s.name;
        row.ping.setAttribute("aria-label", row.ping.title);
      }
      row.ping.hidden = self || view.siteArchived;
    }
  }
  return { root, update, showInvite, showAgents };
}

export function soundDesk() {
  const loop = new Audio();
  const cue = new Audio();
  loop.loop = true;
  let music, effect, clock;
  const resume = action(
    "启用房间声音",
    () =>
      loop
        .play()
        .then(() => {
          resume.hidden = true;
        })
        .catch(() => {}),
    "quiet",
    "sound",
  );
  resume.hidden = true;
  function source(value) {
    if (!value) return "";
    if (value.startsWith("data:audio/")) return value;
    const url = new URL(value, location.origin);
    return url.origin === location.origin && url.pathname.startsWith("/api/rooms/") ? url.href : "";
  }
  function catchUp() {
    if (!Number.isFinite(loop.duration) || loop.duration <= 0 || !clock) return;
    const elapsed = clock.playing && clock.at ? Math.max(0, (Date.now() - clock.at) / 1000) : 0;
    const position = ((clock.position || 0) + elapsed) % loop.duration;
    if (Math.abs(loop.currentTime - position) > 1.5) loop.currentTime = position;
  }
  loop.addEventListener("loadedmetadata", catchUp);
  function update(data = {}) {
    clock = data;
    const url = source(data.track);
    if (url !== music) {
      music = url;
      loop.pause();
      if (url) loop.src = url;
      else loop.removeAttribute("src");
    }
    if (!url || !data.playing) {
      loop.pause();
      resume.hidden = true;
    }
    if (url) {
      loop.volume = Math.max(0, Math.min(1, data.volume ?? 0.5));
      catchUp();
      if (data.playing && loop.paused)
        loop
          .play()
          .then(() => {
            resume.hidden = true;
          })
          .catch(() => {
            if (music === url && clock?.playing) resume.hidden = false;
          });
    }
    if (data.effect?.id && effect !== data.effect.id) {
      effect = data.effect.id;
      const src = source(data.effect.track);
      if (src && Date.now() - data.effect.at < 10000) {
        cue.src = src;
        cue.play().catch(() => {});
      }
    }
  }
  function close() {
    clock = null;
    for (const a of [loop, cue]) {
      a.pause();
      a.removeAttribute("src");
      a.load();
    }
  }
  return { update, resume, close };
}
