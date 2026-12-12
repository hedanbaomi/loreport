import { api, RoomPoller } from "/v2/js/api.js";
import { getRulesetMeta, getTabsForRuleset, hasPerm, isRoomWritable } from "/v2/js/contract.js";
import { closeModal } from "/v2/js/dom.js";
import { createDicePanel } from "/v2/js/dice-panel.js";
import { createSheetPanel } from "/v2/js/sheet-panel.js";
import { createCombatPanel } from "/v2/js/combat-panel.js";
import { createStudioPanel } from "/v2/js/studio-panel.js";
import { createScenesPanel } from "/v2/js/scenes-panel.js";
import { createStageTimeline } from "/v2/js/timeline.js";
import { partyPanel, soundDesk } from "./party.js";
import { el, field, sheet, glyph, action, iconAction, toast, uid, handleForm } from "./ui.js";

const dockItems = {
  messages: ["记录", "bubble"],
  party: ["同桌", "group"],
  dice: ["掷骰", "die"],
  sheet: ["角色", "card"],
  combat: ["战斗", "battle"],
  scenes: ["场景", "map"],
  studio: ["团务", "tune"],
};

function welcomeAtTable(party, openModule, openSheet) {
  const title = el("strong");
  const note = el("p");
  const invite = action("邀请团友", party.showInvite, "outline", "plus");
  const agent = action("带 AI 入桌", party.showAgents, "outline", "agent");
  const script = action("写入剧本", openModule, "quiet", "book");
  const card = action("填写角色卡", openSheet, "quiet", "card");
  const keys = el("div", { class: "first-actions" }, invite, agent, script, card);
  const root = el("div", { class: "first-line" }, glyph("bubble", 34), title, note, keys);
  let previous;
  function update(view, channel) {
    const playing = channel === "ic" && isRoomWritable(view) && view.me.role !== "observer";
    const canWrite = playing && hasPerm(view, "modules");
    const prepared = canWrite && view.modules?.length > 0;
    const signature = [channel, playing, canWrite, Boolean(view.invite), prepared].join("|");
    if (previous === signature) return;
    previous = signature;
    title.textContent = playing
      ? "从你们的第一句话开始"
      : channel === "ic"
        ? "这里还没有场内记录"
        : channel === "ooc"
          ? "和同桌的人聊一聊"
          : channel.startsWith("dm/")
            ? "这里还没有私聊消息"
            : "还没有终端消息";
    note.textContent = !playing
      ? ""
      : prepared
        ? "资料已保存在团务里，可以开始讲故事了。"
        : canWrite
          ? "可以直接描述开场，也可以先把剧本存进团务。"
          : "写好角色卡，或直接发出你的第一句台词。";
    script.lastChild.textContent = prepared ? "补充剧本" : "写入剧本";
    keys.hidden = !playing;
    invite.hidden = !view.invite;
    script.hidden = !canWrite;
    card.hidden = canWrite;
  }
  return { root, update };
}

function newThread(view, act, open) {
  const { dialog, area } = sheet("新建私聊");
  const choices = view.seats.filter((s) => s.id !== view.me.id);
  if (!choices.length) {
    area.append(el("p", null, "目前只有你在桌上。邀请团友或带 AI 入桌后即可私聊。"));
    dialog.showModal();
    return;
  }
  const name = el("input", { type: "text", name: "name", maxlength: 80, placeholder: "可选" });
  const members = el("fieldset", { class: "recipients" }, el("legend", null, "选择参与者"));
  for (const seat of choices) {
    members.append(
      el("label", null, el("input", { type: "checkbox", name: "members", value: seat.id }), seat.name),
    );
  }
  const form = el("form", { class: "vertical" }, field("频道名称", name), members);
  let attempt;
  handleForm(form, "创建私聊", async (data) => {
    const ids = data.getAll("members");
    if (ids.length === 0) throw new Error("请选择至少一位参与者。");
    const body = { members: ids };
    if (name.value.trim()) body.name = name.value.trim();
    const key = JSON.stringify(body);
    if (attempt?.key !== key) attempt = { key, id: uid("thread") };
    const response = await act("thread.create", body, attempt.id);
    if (!dialog.open) return;
    dialog.close();
    if (response.channel) open(response.channel);
  });
  area.append(form);
  dialog.showModal();
}

function modalSupport(page, bar) {
  const container = document.getElementById("modal-layer");
  let before;
  const observer = new MutationObserver(() => {
    const card = container.querySelector('[role="dialog"]');
    if (card) {
      before ??= document.activeElement;
      const title = card.querySelector(".modal-title");
      if (title) {
        title.id = "active-tool-heading";
        card.setAttribute("aria-labelledby", title.id);
      }
      bar.inert = page.inert = true;
      if (!card.contains(document.activeElement)) card.querySelector("button")?.focus();
    } else {
      bar.inert = page.inert = false;
      if (before?.isConnected) before.focus({ preventScroll: true });
      before = null;
    }
  });
  observer.observe(container, { childList: true });
  return () => {
    observer.disconnect();
    bar.inert = page.inert = false;
  };
}

export function mountTable({ page, bar, nav, roomId, user, rooms, current, leaveRoom }) {
  let view;
  let modes = [];
  let lastBindings = "";
  let requestedChannel;
  const compact = matchMedia("(max-width: 920px)");
  const collapsed = matchMedia("(max-width: 1190px)");
  let tool = compact.matches ? "messages" : "dice";
  const sound = soundDesk();
  const unfocus = modalSupport(page, bar);

  async function act(op, data = {}, id = uid("play")) {
    if (!current() || !view || view.siteArchived) throw new Error("当前战役不可写。");
    const response = await api.sendRoomAction(roomId, op, data, id);
    if (!current()) throw new Error("已经离开这张桌子。");
    poller.poke();
    return response;
  }

  const heading = el("h1", null, "正在入桌…");
  const badge = el("span", { class: "rule-badge" });
  const alert = el("span", { class: "connection", role: "status", hidden: true }, "重连中");
  const caption = el(
    "div",
    { class: "table-caption" },
    el(
      "a",
      { href: "#", class: "return", "aria-label": "返回战役大厅", title: "返回战役大厅" },
      glyph("back", 20),
    ),
    heading,
    badge,
    alert,
  );
  bar.insertBefore(caption, nav);

  const party = partyPanel({
    user,
    current,
    rooms,
    refresh: () => poller.poke(),
    mention: (id) => {
      if (stage.getChannel().startsWith("terminal/") || input.disabled) {
        toast("请先切换到可发言的聊天频道。", "info");
        return;
      }
      if (compact.matches || tool === "scenes") select("messages");
      stage.addMention(id);
    },
  });
  const introduction = welcomeAtTable(
    party,
    () => {
      panels.studio.update(view);
      panels.studio.newModule();
    },
    () => select("sheet"),
  );
  const stage = createStageTimeline({
    act,
    onOpenQuickDice: () => select("dice"),
    onChannelChange: reflectChannel,
    compactComposer: true,
    emptyState: introduction.root,
  });
  const input = stage.el.querySelector('[data-testid="composer-input"]');
  input.setAttribute("aria-label", "输入消息");
  input.title = "Enter 发送，Shift+Enter 换行";
  const search = stage.el.querySelector('input[type="search"]');
  search.setAttribute("aria-label", "搜索当前频道");
  const searchButton = search.parentNode.lastElementChild;
  searchButton.replaceChildren(glyph("look", 17));
  searchButton.setAttribute("aria-label", "搜索消息");
  const quick = stage.el.querySelector(".composer-toolbar-right button");
  quick.replaceChildren(glyph("die", 18), "检定");

  const ic = action("场内", () => stage.setChannel("ic"), "quiet");
  const ooc = action("场外", () => stage.setChannel("ooc"), "quiet");
  const privateChannel = el("select", {
    "aria-label": "私聊和终端",
    onChange: () => {
      if (privateChannel.value) stage.setChannel(privateChannel.value);
    },
  });
  const create = iconAction("新建私聊", "plus", () =>
    newThread(view, act, (channel) => {
      requestedChannel = channel;
      syncChannel();
    }),
  );
  const controls = el(
    "div",
    { class: "chat-channels", role: "group", "aria-label": "切换频道" },
    ic,
    ooc,
    privateChannel,
    create,
    sound.resume,
  );
  const journal = el("section", { class: "journal-pane", "aria-label": "桌面记录" }, controls, stage.el);
  const work = el("section", { class: "work-pane", "aria-label": "跑团工具" });
  const dock = el("nav", { class: "tool-dock", "aria-label": "桌上工具" });
  const desk = el("div", { class: "play-table" }, party.root, journal, work, dock);
  page.replaceChildren(desk);
  const timelineSize = new ResizeObserver(() => stage.resize());
  timelineSize.observe(stage.el.querySelector(".stage-timeline"));

  const dice = createDicePanel({ act });
  const panels = {
    dice,
    sheet: createSheetPanel({
      act,
      onQuickRollAttribute: (id, attribute) => {
        select("dice");
        dice.prefillAttributeRoll(id, attribute);
      },
    }),
    scenes: createScenesPanel({ act, roomId }),
    combat: createCombatPanel({ act }),
    studio: createStudioPanel({ act, roomId, user, onBringAgent: party.showAgents, manageAgentHref: "#agents" }),
  };

  function reflectChannel(channel) {
    introduction.update(view, channel);
    ic.setAttribute("aria-pressed", String(channel === "ic"));
    ooc.setAttribute("aria-pressed", String(channel === "ooc"));
    privateChannel.value = /^(dm|terminal)\//.test(channel) ? channel : "";
    privateChannel.classList.toggle("chosen", Boolean(privateChannel.value));
  }

  function syncChannel() {
    const lounge = view.kind === "lounge";
    ic.hidden = quick.hidden = lounge;
    create.disabled = view.siteArchived || view.me.role === "observer";
    const entries = [
      ...view.threads.map((t) => ["dm/" + t.id, "私聊 · " + (t.name || "未命名")]),
      ...view.seats
        .filter((s) => s.kind === "ai" && s.admin === user.id)
        .map((s) => ["terminal/" + s.id, "终端 · " + s.name]),
    ];
    const key = JSON.stringify(entries);
    if (lastBindings !== key) {
      lastBindings = key;
      privateChannel.replaceChildren(
        el("option", { value: "", disabled: true }, "私聊 / 终端"),
        ...entries.map(([value, name]) => el("option", { value }, name)),
      );
      privateChannel.disabled = !entries.length;
    }
    const present = (id) => entries.some((item) => item[0] === id);
    const selected = stage.getChannel();
    if (requestedChannel && present(requestedChannel)) {
      stage.setChannel(requestedChannel);
      requestedChannel = undefined;
    } else if (selected !== "ooc" && (lounge || selected !== "ic") && !present(selected)) {
      stage.setChannel(lounge ? "ooc" : "ic");
    }
    reflectChannel(stage.getChannel());
  }

  function layout() {
    const bigMap = tool === "scenes";
    const people = tool === "party";
    const reading = tool === "messages";
    desk.dataset.tool = tool;
    journal.inert = bigMap || (compact.matches && !reading);
    party.root.hidden = bigMap || (collapsed.matches && !people);
    work.hidden = reading || people;
    for (const btn of dock.children) btn.setAttribute("aria-pressed", String(btn.dataset.tool === tool));
    if (!work.hidden) {
      const panel = panels[tool];
      if (panel.el !== work.firstChild) {
        work.replaceChildren(panel.el);
        work.scrollTop = 0;
      }
      panel.update(view);
    }
  }

  function select(next) {
    if (!view || !modes.includes(next)) return;
    if (journal.contains(document.activeElement) && (compact.matches || next === "scenes"))
      dock.querySelector('[data-tool="' + next + '"]')?.focus({ preventScroll: true });
    tool = next;
    layout();
  }

  function syncDock() {
    if (!view) return;
    const tabs = view.kind === "lounge" ? ["studio"] : getTabsForRuleset(view).map((t) => t.id);
    const desired = ["messages", ...(collapsed.matches ? ["party"] : []), ...tabs];
    if (modes.join() !== desired.join()) {
      modes = desired;
      dock.replaceChildren(
        ...modes.map((key) => {
          const [label, symbol] = dockItems[key];
          const btn = action(label, () => select(key), "tool-key", symbol);
          btn.dataset.tool = key;
          return btn;
        }),
      );
    }
    if (!modes.includes(tool)) tool = "messages";
    layout();
  }

  function stopWithError(err) {
    if (!current()) return;
    leaveRoom().then(() => toast(err.message, "error"));
  }
  function update(snapshot) {
    if (!current()) return;
    if (snapshot.me?.owner !== user.id || (view && snapshot.me.id !== view.me.id)) {
      stopWithError(new Error("当前席位发生变化，请重新入桌。"));
      return;
    }
    if (view && snapshot.accessRevision !== view.accessRevision) {
      closeModal();
      page.querySelectorAll("dialog[open]").forEach((d) => d.close());
    }
    if (!view && !snapshot.archived && snapshot.kind !== "lounge") {
      try {
        sessionStorage.setItem("loreport.recent." + user.id, roomId);
      } catch {}
    }
    view = snapshot;
    if (heading.textContent !== view.name) {
      heading.textContent = heading.title = view.name;
      document.title = view.name + " · 幕间";
    }
    badge.textContent = view.archived
      ? "已封存"
      : view.kind === "lounge"
        ? "闲聊"
        : getRulesetMeta(view).shortLabel;
    party.update(view);
    // Set the dock height before the timeline decides where the last message ends.
    syncDock();
    introduction.update(view, stage.getChannel());
    stage.update(view);
    syncChannel();
    sound.update(view.audio);
  }
  const poller = new RoomPoller(roomId, {
    onView: update,
    onFatal: stopWithError,
    onConnectionChange: (online) => {
      alert.hidden = online;
    },
  });
  compact.addEventListener("change", syncDock);
  collapsed.addEventListener("change", syncDock);
  poller.start();
  return () => {
    poller.stop();
    timelineSize.disconnect();
    compact.removeEventListener("change", syncDock);
    collapsed.removeEventListener("change", syncDock);
    sound.close();
    unfocus();
  };
}
