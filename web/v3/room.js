import { api, RoomPoller } from "/v2/js/api.js";
import {
  ROLE_LABELS,
  getRulesetMeta,
  getTabsForRuleset,
} from "/v2/js/contract.js";
import { el, openModal, closeModal, toast, uid } from "/v2/js/dom.js";
import { createStageTimeline } from "/v2/js/timeline.js";
import { createDicePanel } from "/v2/js/dice-panel.js";
import { createSheetPanel } from "/v2/js/sheet-panel.js";
import { createCombatPanel } from "/v2/js/combat-panel.js";
import { createScenesPanel } from "/v2/js/scenes-panel.js";
import { createStudioPanel } from "/v2/js/studio-panel.js";

const chapters = {
  record: "桌面记录",
  dice: "骰盘",
  sheet: "角色卡册",
  combat: "战斗",
  scenes: "地图与线索",
  studio: "团务",
};

export function openRoom(root, roomId, user, current, onFatal) {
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
  const content = el("section", { class: "chapter-page" });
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
            buildBody: (b) => b.append(el("code", null, view.invite)),
          });
      },
    },
    "邀请码",
  );
  const members = el(
    "button",
    {
      type: "button",
      class: "text-button",
      onClick: () => {
        if (!view) return;
        openModal({
          title: "本桌席位",
          buildBody: (b) =>
            b.append(
              el(
                "ul",
                { class: "seat-register" },
                view.seats.map((s) =>
                  el(
                    "li",
                    null,
                    el("strong", null, s.name),
                    el(
                      "span",
                      null,
                      [ROLE_LABELS[s.role], s.kind === "ai" ? "AI" : "人类"]
                        .filter(Boolean)
                        .join(" · "),
                    ),
                  ),
                ),
              ),
            ),
        });
      },
    },
    "席位",
  );
  const tools = el(
    "div",
    { class: "record-tools" },
    channel,
    chooseDM,
    members,
    invite,
  );
  root.replaceChildren(
    el(
      "article",
      { class: "session-desk" },
      el(
        "header",
        { class: "chapter-title" },
        el(
          "div",
          null,
          el("a", { class: "back-link", href: "#" }, "← 战役目录"),
          title,
        ),
        el("div", null, metadata, offline),
      ),
      bar,
      tools,
      content,
    ),
  );

  async function act(op, data, actionId = uid("act")) {
    if (!current() || !view || view.siteArchived)
      throw new Error("战役已关闭或仅可查阅");
    const result = await api.sendRoomAction(roomId, op, data, actionId);
    if (!current()) throw new Error("已离开战役");
    poller.poke();
    return result;
  }
  const stage = createStageTimeline({
    act,
    onOpenQuickDice: () => select("dice"),
    onChannelChange: (id) => {
      channel.value = id;
    },
  });
  const dice = createDicePanel({ act });
  const panels = {
    record: stage,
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
    studio: createStudioPanel({ roomId, user, act }),
  };
  function select(id) {
    if (
      !view ||
      !Array.from(bar.children).some((b) => b.dataset.chapter === id)
    )
      return;
    active = id;
    for (const btn of bar.children)
      btn.setAttribute("aria-pressed", String(btn.dataset.chapter === id));
    tools.hidden = id !== "record";
    content.dataset.chapter = id;
    const panel = panels[id];
    if (content.firstChild !== panel.el) content.replaceChildren(panel.el);
    panel.update(view);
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
        ...ids.map((id) =>
          el(
            "button",
            {
              type: "button",
              dataset: { chapter: id },
              onClick: () => select(id),
            },
            chapters[id],
          ),
        ),
      );
    }
    if (active !== "record") stage.update(view);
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
  poller.start();
  return () => {
    poller.stop();
    music.pause();
    sound.pause();
    music.removeAttribute("src");
    sound.removeAttribute("src");
  };
}
