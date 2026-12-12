import { api, RoomPoller } from "/v2/js/api.js";
import {
  ROLE_LABELS,
  getRulesetMeta,
  getTabsForRuleset,
  hasPerm,
  isRoomWritable,
  isSeatOnline,
  isSeatThinking,
} from "/v2/js/contract.js";
import { icon } from "./icons.js";
import { inviteAgent } from "./dispatch.js";
import { el, openModal, closeModal, copyText, toast, uid } from "/v2/js/dom.js";
import { createStageTimeline } from "/v2/js/timeline.js";
import { createDicePanel } from "/v2/js/dice-panel.js";
import { createSheetPanel } from "/v2/js/sheet-panel.js";
import { createCombatPanel } from "/v2/js/combat-panel.js";
import { createScenesPanel } from "/v2/js/scenes-panel.js";
import { createStudioPanel } from "/v2/js/studio-panel.js";

const chapters = {
  record: ["桌面记录", "记录", "book"],
  dice: ["骰盘", "骰盘", "dice"],
  sheet: ["角色卡册", "角色", "sheet"],
  combat: ["战斗", "战斗", "combat"],
  scenes: ["地图与线索", "场景", "map"],
  studio: ["团务", "团务", "studio"],
};

export function openRoom(root, roomId, user, current, onFatal, rooms) {
  let view = null;
  let active = "record";
  let pendingDM = null;
  let tabSignature;
  let channelSignature;
  const title = el("h1", null, "打开战役…");
  const metadata = el("p", { class: "room-metadata" });
  const offline = el(
    "span",
    { class: "connection", hidden: true, role: "status" },
    "连接中断，正在重连",
  );
  const bar = el("nav", { class: "chapter-tabs", "aria-label": "房间工具" });
  const content = el("section", { class: "chapter-page", "aria-label": "战役工具" });
  const journal = el("section", { class: "journal", "aria-label": "频道记录" });
  const table = el("article", { class: "session-desk" });
  const roster = el("ul", { class: "seat-register" });
  const cover = el("div", { class: "room-cover" });
  function bringAI() {
    if (!current() || !view || view.archived || view.siteArchived || view.me.role === "observer") return;
    inviteAgent({ target: view, rooms, current, afterMove: () => poller.poke() });
  }
  const bring = el("button", { type: "button", class: "outline-button", onClick: bringAI },
    icon("star", 16), "带 AI 入席");
  const write = el("button", { type: "button", class: "text-button", onClick: () => {
    panels.studio.update(view);
    panels.studio.newModule();
  } }, icon("book", 17), "录入剧本");
  const people = el("div", { class: "companions" }, roster, el("div", { class: "seat-tools" }, bring, write));
  const overview = el("aside", { class: "overview" }, cover,
    el("h2", null, icon("people"), "本桌席位"), people);
  const narrow = matchMedia("(max-width: 880px)");
  const channel = el("select", {
    "aria-label": "当前频道",
    onChange: () => stage.setChannel(channel.value),
  });
  const chooseDM = el(
    "button",
    { type: "button", class: "text-button", onClick: newDM },
    "新建私聊",
  );
  const invite = el(
    "button",
    {
      type: "button",
      class: "text-button",
      hidden: true,
      onClick: () => {
        if (view?.invite)
          openModal({
            title: "房间邀请码",
            buildBody: (b) => {
              const code = view.invite;
              const copy = el("button", { type: "button", class: "outline-button", onClick: async () => {
                const success = await copyText(code);
                if (current()) toast(success ? "邀请码已复制" : "请选中邀请码手动复制", success ? "ok" : "warn");
              } }, icon("copy", 16), "复制");
              b.append(el("div", { class: "invite-code" }, el("code", null, code), copy));
            },
          });
      },
    },
    "邀请码",
  );
  const members = el("button", { type: "button", class: "text-button", onClick: () => {
    if (view) openModal({
      title: "本桌席位",
      buildBody: b => b.append(people),
      onClose: () => overview.append(people),
    });
  } }, icon("people", 17), "席位");
  const tools = el("div", { class: "record-tools" }, channel, chooseDM);
  const back = el("a", { class: "back-link", href: "#", "aria-label": "← 战役目录", title: "战役目录" }, icon("left", 19));
  const toolbar = el("header", { class: "room-toolbar" },
    el("div", { class: "chapter-title" }, back,
      el("div", { class: "room-heading" }, title, metadata), offline, members, invite),
    bar);
  table.append(toolbar, journal, content);
  root.replaceChildren(table);

  // Keep stable seats in place while new chat events arrive.
  const seatRows = new Map();
  function showSeats() {
    bring.hidden = view.archived || view.siteArchived || view.me.role === "observer";
    write.hidden = !isRoomWritable(view) || !hasPerm(view, "modules");
    const ids = new Set(view.seats.map(s => s.id));
    for (const [id, row] of seatRows) {
      if (!ids.has(id)) {
        row.remove();
        seatRows.delete(id);
      }
    }
    for (const seat of view.seats) {
      let row = seatRows.get(seat.id);
      if (!row) {
        row = el("li");
        seatRows.set(seat.id, row);
        roster.append(row);
      }
      const status = seat.kind !== "ai" ? "" : seat.status === "standby" ? "AI 待命" : isSeatThinking(seat) ? "AI 思考中"
        : isSeatOnline(seat) ? "AI 在线" : "AI 离线";
      const info = [ROLE_LABELS[seat.role], status, seat.id === view.me.id ? "我" : ""].filter(Boolean).join(" · ");
      if (row.querySelector("small")?.textContent !== info || row.querySelector("strong")?.textContent !== seat.name) {
        row.replaceChildren(el("span", { class: "initial", "aria-hidden": "true" }, Array.from(seat.name)[0]),
          el("strong", null, seat.name), el("small", null, info));
        if (seat.id !== view.me.id) {
          const ping = el("button", {
            type: "button", class: "text-button mention-person", "aria-label": "点名 " + seat.name,
            title: "点名 " + seat.name, onClick: () => {
              if (stage.getChannel().startsWith("terminal/") || stage.el.querySelector(".composer-textarea").disabled) {
                toast("请切换到可发言的聊天频道。", "warn");
                return;
              }
              closeModal();
              select("record");
              requestAnimationFrame(() => { if (current()) stage.addMention(seat.id); });
            },
          }, "@");
          row.append(ping);
        }
      }
      const ping = row.querySelector("button");
      if (ping) ping.hidden = Boolean(view.siteArchived);
    }
    const ruleset = getRulesetMeta(view);
    const art = view.kind === "lounge" ? "lounge" : ruleset.id;
    if (cover.dataset.art !== art) {
      cover.dataset.art = art;
      cover.textContent = view.kind === "lounge" ? "团友闲聊" : ruleset.label;
    }
  }

  async function act(op, data, actionId = uid("act")) {
    if (!current() || !view || view.siteArchived)
      throw new Error("战役已关闭或仅可查阅");
    const result = await api.sendRoomAction(roomId, op, data, actionId);
    if (!current()) throw new Error("已离开战役");
    poller.poke();
    return result;
  }
  const quick = el("button", {
    class: "btn-ghost btn-sm",
    type: "button",
    onClick: () => select("dice"),
  }, icon("dice", 18), "检定");
  const stage = createStageTimeline({
    act,
    presentation: {
      shortHostName: true,
      channelTools: tools,
      quickDice: quick,
      searchIcon: icon("search", 18),
      icPlaceholder: "输入场内叙事或台词…",
    },
    onChannelChange: (id) => {
      channel.value = id;
    },
  });
  journal.append(stage.el);
  const dice = createDicePanel({ act });
  const panels = {
    record: { el: overview, update: showSeats },
    dice,
    sheet: createSheetPanel({
      act,
      onQuickRollAttribute: (id, key) => {
        select("dice");
        dice.prefillAttributeRoll(id, key);
      },
    }),
    combat: createCombatPanel({ act }),
    scenes: createScenesPanel({ roomId, act }),
    studio: createStudioPanel({ roomId, user, act, onBringAgent: bringAI, manageAgentHref: "#agents" }),
  };
  function select(id) {
    if (
      !view ||
      !Array.from(bar.children).some((b) => b.dataset.chapter === id)
    )
      return;
    const leavingJournal = journal.contains(document.activeElement);
    active = id;
    for (const btn of bar.children)
      btn.setAttribute("aria-pressed", String(btn.dataset.chapter === id));
    // Retain measured scroll bounds while a tool covers the journal. A hidden
    // scroller reports zero height and would discard the reader's unread position.
    journal.inert = id === "scenes" || (narrow.matches && id !== "record");
    content.hidden = narrow.matches && id === "record";
    table.dataset.chapter = id;
    content.dataset.chapter = id;
    const panel = panels[id];
    if (content.firstChild !== panel.el) {
      content.replaceChildren(panel.el);
      content.scrollTop = 0;
    }
    panel.update(view);
    if (leavingJournal && journal.inert) {
      bar.querySelector('[aria-pressed="true"]').focus({ preventScroll: true });
    }
  }

  function newDM() {
    if (!view || view.siteArchived || view.me.role === "observer") return;
    const others = view.seats.filter((s) => s.id !== view.me.id);
    const name = el("input", { type: "text", maxlength: 80 });
    const group = el(
      "fieldset",
      null,
      el("legend", null, "参与席位"),
      others.map((s) =>
        el(
          "label",
          { class: "select-member" },
          el("input", { type: "checkbox", value: s.id }),
          s.name,
        ),
      ),
    );
    openModal({
      title: "新建私聊",
      buildBody: (b) =>
        b.append(
          el("label", { class: "desk-field" }, "频道名称（选填）", name),
          group,
        ),
      buildFooter: (footer) => {
        let retry;
        const send = el(
          "button",
          {
            type: "button",
            class: "ink-button",
            onClick: async () => {
              const members = Array.from(
                group.querySelectorAll(":checked"),
                (c) => c.value,
              );
              if (!members.length) {
                toast("请选择至少一个席位", "warn");
                return;
              }
              const data = { members };
              if (name.value.trim()) data.name = name.value.trim();
              const signature = JSON.stringify(data);
              if (retry?.signature !== signature)
                retry = { signature, id: uid("dm") };
              send.disabled = true;
              try {
                const result = await act("thread.create", data, retry.id);
                if (!send.isConnected) return;
                closeModal();
                if (result.channel) {
                  if (view.threads.some((t) => "dm/" + t.id === result.channel)) {
                    stage.setChannel(result.channel);
                  } else {
                    pendingDM = result.channel;
                  }
                }
              } catch (err) {
                toast(err.message, "error");
              } finally {
                send.disabled = false;
              }
            },
          },
          "创建私聊",
        );
        footer.append(send);
      },
    });
  }

  const music = new Audio();
  music.loop = true;
  const sound = new Audio();
  let track = "";
  let effectId;
  function isSafeAudioUrl(url) {
    if (!url || typeof url !== "string") return false;
    return (
      (url.startsWith("/") && !url.startsWith("//")) ||
      url.startsWith("data:audio/")
    );
  }
  function syncAudio(audio = {}) {
    const safeTrack = isSafeAudioUrl(audio.track) ? audio.track : "";
    if (track !== safeTrack) {
      track = safeTrack;
      music.pause();
      if (track) music.src = track;
      else music.removeAttribute("src");
    }
    if (track) {
      music.volume = Math.min(1, Math.max(0, audio.volume ?? 0.5));
      const elapsed =
        audio.playing && audio.at
          ? Math.max(0, (Date.now() - audio.at) / 1000)
          : 0;
      const position = (audio.position || 0) + elapsed;
      if (Number.isFinite(music.duration) && music.duration > 0) {
        const target = position % music.duration;
        if (Math.abs(music.currentTime - target) > 2)
          music.currentTime = target;
      }
      if (!audio.playing) music.pause();
      else if (music.paused) music.play().catch(() => {});
    }
    if (
      audio.effect &&
      audio.effect.id &&
      effectId !== audio.effect.id &&
      isSafeAudioUrl(audio.effect.track)
    ) {
      effectId = audio.effect.id;
      if (Date.now() - audio.effect.at < 10000) {
        sound.src = audio.effect.track;
        sound.play().catch(() => {});
      }
    }
  }

  function render(next) {
    if (next.me?.owner !== user.id || (view && next.me.id !== view.me.id)) {
      onFatal(new Error("当前账号或席位已变更，请重新进入战役。"));
      return;
    }
    if (view && next.accessRevision !== view.accessRevision) closeModal();
    view = next;
    title.textContent = view.name;
    title.title = view.name;
    metadata.textContent = [
      view.kind === "lounge" ? "公共闲聊" : getRulesetMeta(view).shortLabel,
      ROLE_LABELS[view.me.role],
      view.seats.length + " 席",
      view.archived ? "已封存" : "",
    ]
      .filter(Boolean)
      .join(" · ");
    chooseDM.disabled = view.siteArchived || view.me.role === "observer";
    invite.hidden = !view.invite;
    const options = [
      ...(view.kind === "lounge" ? [] : [["ic", "场内叙事"]]),
      ["ooc", "场外闲聊"],
      ...view.threads.map((t) => ["dm/" + t.id, "私聊 · " + t.name]),
      ...view.seats
        .filter((s) => s.kind === "ai" && s.admin === user.id)
        .map((s) => ["terminal/" + s.id, "终端 · " + s.name]),
    ];
    const sig = JSON.stringify(options);
    if (sig !== channelSignature) {
      channelSignature = sig;
      channel.replaceChildren(
        ...options.map(([id, name]) => el("option", { value: id }, name)),
      );
    }
    const ids = [
      "record",
      ...(view.kind === "lounge"
        ? ["studio"]
        : getTabsForRuleset(view).map((t) => t.id)),
    ];
    if (ids.join() !== tabSignature) {
      tabSignature = ids.join();
      bar.replaceChildren(
        ...ids.map((id) => {
          const [label, compact, glyph] = chapters[id];
          return el(
            "button",
            {
              type: "button",
              "aria-label": label,
              dataset: { chapter: id },
              onClick: () => select(id),
            },
            icon(glyph, 17),
            el("span", { class: "chapter-name" }, label),
            el("span", { class: "chapter-short" }, compact),
          );
        }),
      );
    }
    if (!options.some(([id]) => id === stage.getChannel()))
      stage.setChannel(options[0][0]);
    stage.update(view);
    if (active !== "record") showSeats();
    quick.hidden = !ids.includes("dice");
    select(ids.includes(active) ? active : "record");
    if (pendingDM && options.some(([id]) => id === pendingDM)) {
      stage.setChannel(pendingDM);
      pendingDM = null;
    }
    channel.value = stage.getChannel();
    syncAudio(view.audio);
  }
  const poller = new RoomPoller(roomId, {
    onView: render,
    onFatal,
    onConnectionChange: (ok) => {
      offline.hidden = ok;
    },
  });
  const resize = () => select(active);
  const timelineSize = new ResizeObserver(() => stage.resize());
  timelineSize.observe(stage.el.querySelector(".stage-timeline"));
  narrow.addEventListener("change", resize);
  poller.start();
  return () => {
    timelineSize.disconnect();
    narrow.removeEventListener("change", resize);
    poller.stop();
    music.pause();
    sound.pause();
    music.removeAttribute("src");
    sound.removeAttribute("src");
  };
}
