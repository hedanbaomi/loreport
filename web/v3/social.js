import { requestJson } from "./js/api.js";
import { formatShortTime } from "./js/dom.js";
import { action, el, glyph, iconAction, toast, uid } from "./ui.js";
import { createAvatarNode } from "/media-ui.js";

const keyOf = ({ kind, id }) => kind + ":" + id;
const address = ({ kind, id }) => ({ kind, id });
const relationLabels = { none: "非好友", incoming: "申请加你为好友", outgoing: "等待对方同意", friend: "好友" };
const operations = { request: "加好友", accept: "同意", decline: "拒绝", cancel: "撤回申请", remove: "删除好友" };
const delivery = {
  queued: "等待设备接收", thinking: "AI 正在回复", failed: "AI 回复失败", cancelled: "回复已取消",
};
const tabs = { chats: "最近", friends: "好友", agents: "AI", requests: "申请" };

function stamp(at) {
  const date = new Date(at * 1000);
  const day = date.toDateString() === new Date().toDateString() ? "" : date.toLocaleDateString("zh-CN") + " ";
  return day + formatShortTime(date.getTime());
}

function avatar(peer) {
  return createAvatarNode({ name: peer.name, url: peer.avatar, kind: peer.kind === "agent" ? "ai" : "human" });
}

function identity(peer) {
  if (peer.kind === "user") return relationLabels[peer.relation];
  return "AI #" + peer.id.slice(-6) + " · " + (peer.own ? "我的 AI" : peer.ownerName + " 的 AI");
}

function connection(peer) {
  return !peer.paired ? "未挂载" : peer.ready ? "设备在线" : "等待设备上线";
}

function badge(count) {
  return count > 0 ? el("span", { class: "social-count", title: String(count) }, count > 99 ? "99+" : count) : null;
}

function problem(err) {
  return err.status >= 400 && err.status < 500 ? err.message : "暂时连不上幕间，请稍后重试。";
}

export function mountSocial(container, { user, onAuthInvalid, onCounts, current, initial }) {
  const lifetime = new AbortController();
  const active = () => !lifetime.signal.aborted && current();
  const drafts = new Map();
  const pendingOps = new Map();
  let directory, conversation, found, opener;
  let tab = "chats";
  let directoryVersion = 0, lookupVersion = 0;

  async function call(path, query = {}, body) {
    const controller = new AbortController();
    const abort = () => controller.abort();
    lifetime.signal.addEventListener("abort", abort, { once: true });
    const timeout = setTimeout(abort, 15000);
    try {
      const params = new URLSearchParams({ ...query, expectedUserId: user.id });
      const url = "/api/social" + path + (body ? "" : "?" + params);
      return await requestJson(url, {
        method: body ? "POST" : "GET", body: body && { ...body, expectedUserId: user.id },
        signal: controller.signal, cache: "no-store",
      });
    } catch (err) {
      if (active() && err.status === 401) onAuthInvalid(err);
      throw err;
    } finally {
      clearTimeout(timeout);
      lifetime.signal.removeEventListener("abort", abort);
    }
  }

  const search = el("input", {
    type: "search", "aria-label": "准确账号名", placeholder: "输入完整账号名", autocomplete: "off", required: true,
    onInput() {
      lookupVersion++;
      found = null;
      result.replaceChildren();
    },
  });
  const result = el("div", { class: "social-result", "aria-live": "polite" });
  const lookup = el("form", { class: "social-search", onSubmit: findPerson },
    search, el("button", { type: "submit", class: "solid" }, glyph("look", 17), "查找"));
  const tabBar = el("div", { class: "social-tabs", role: "group", "aria-label": "联系人分类" });
  for (const [name, label] of Object.entries(tabs)) {
    const button = action(label, () => {
      tab = name;
      renderList();
      list.scrollTop = 0;
    }, "quiet");
    button.dataset.tab = name;
    tabBar.append(button);
  }
  const list = el("div", { class: "social-list" }, el("p", null, "正在加载联系人…"));
  const listError = el("div", { class: "social-error", role: "status" });
  const aside = el("aside", { class: "social-directory", "aria-label": "联系人" },
    el("h1", null, "好友与私聊"), lookup, result, tabBar, listError, list);
  const welcome = el("div", { class: "social-welcome" },
    el("img", { src: "/v3/media/airship.webp", alt: "", width: 204, height: 204 }),
    el("h2", null, "找人聊聊"), el("p", null, "从左侧选择好友或 AI，也可以查找账号，发一条问候。"),
    action("查找新朋友", () => search.focus(), "outline", "look"));
  const panel = el("section", { class: "social-conversation", "aria-label": "私聊" }, welcome);
  const root = el("div", { class: "social-center" }, aside, panel);
  container.classList.add("social-page");
  container.replaceChildren(root);
  const bar = document.getElementById("bar");
  const observer = new ResizeObserver(entries => {
    for (const { target } of entries) {
      if (target === bar) container.style.setProperty("--social-bar", bar.offsetHeight + "px");
      else if (target === conversation?.log) conversation.resize();
    }
  });
  observer.observe(bar);

  async function findPerson(event) {
    event.preventDefault();
    const name = search.value.trim();
    if (!name) return search.focus();
    const version = ++lookupVersion;
    found = null;
    result.textContent = "正在查找…";
    try {
      const response = await call("/user", { name });
      if (!active() || version !== lookupVersion) return;
      found = response.user;
      result.replaceChildren(contact(found, null, true));
    } catch (err) {
      if (active() && version === lookupVersion) result.textContent = problem(err);
    }
  }

  function actions(peer) {
    const ops = { none: ["request"], incoming: ["accept", "decline"], outgoing: ["cancel"], friend: ["remove"] };
    const buttons = el("div", { class: "social-actions" });
    for (const op of ops[peer.relation]) {
      const button = action(operations[op], () => changeRelation(peer, op),
        op === "request" || op === "accept" ? "solid" : "quiet");
      button.dataset.op = op;
      button.dataset.id = peer.id;
      button.disabled = !!pendingOps.get(peer.id)?.busy;
      buttons.append(button);
    }
    return buttons;
  }

  async function changeRelation(peer, op) {
    const prev = pendingOps.get(peer.id);
    if (prev?.busy) return;
    if (op === "remove" && !window.confirm("确定删除好友「" + peer.name + "」吗？")) return;
    const relationId = peer.relationId;
    const body = prev?.body.op === op && prev.body.relationId === relationId
      ? prev.body : { op, userId: peer.id, requestId: uid("friend"), relationId };
    pendingOps.set(peer.id, { body, busy: true });
    const toggle = (busy) => {
      for (const button of root.querySelectorAll("[data-op]")) {
        if (button.dataset.id === peer.id) button.disabled = busy;
      }
    };
    toggle(true);
    try {
      await call("/friend", {}, body);
      if (!active()) return;
      pendingOps.delete(peer.id);
      toast({ request: "好友申请已发出", accept: "已成为好友", decline: "已拒绝申请", cancel: "已撤回申请", remove: "已删除好友" }[op], "ok");
      if (found?.id === peer.id) {
        found = null;
        result.replaceChildren();
      }
    } catch (err) {
      if (!active()) return;
      pendingOps.set(peer.id, { body, busy: false });
      toast(problem(err), "error");
    } finally {
      if (active()) {
        toggle(false);
        refresh();
      }
    }
  }

  function contact(peer, chat, controls = false) {
    const ai = peer.kind === "agent";
    const preview = chat && (chat.last.mine ? "我：" : "") + chat.last.text;
    const button = el("button", {
      class: "social-contact", type: "button", dataset: address(peer),
      "aria-current": String(conversation?.key === keyOf(peer)),
      title: peer.name + " · " + identity(peer),
      onClick: () => open(peer, button),
    }, avatar(peer),
    el("span", { class: "social-summary" },
      el("strong", null, ai && glyph("agent", 16), el("bdi", null, peer.name)),
      ai && el("small", null, identity(peer)),
      el("small", null, preview || (ai ? connection(peer) : identity(peer)))),
    chat && el("span", { class: "social-stamp" }, stamp(chat.last.at), badge(chat.unread)));
    return el("div", { class: "social-row" }, button, controls && actions(peer));
  }

  function renderList() {
    for (const button of tabBar.children) {
      const name = button.dataset.tab;
      button.setAttribute("aria-pressed", String(name === tab));
      const count = (name === "requests" && directory?.pending) || (name === "chats" && directory?.unread) || 0;
      if (button.dataset.count !== String(count)) {
        button.replaceChildren(tabs[name]);
        if (count) button.append(badge(count));
        button.dataset.count = String(count);
      }
    }
    if (!directory) return;
    const { friends, incoming, outgoing, mine, chats } = directory;
    const rows = [];
    function group(title, peers, controls = false) {
      if (title && peers.length) rows.push({ title });
      for (const peer of peers) rows.push({ peer, controls });
    }
    if (tab === "chats") {
      for (const chat of chats) rows.push({ peer: chat.peer, chat });
    } else if (tab === "friends") {
      group("", friends);
    } else if (tab === "agents") {
      group("我的 AI", mine);
      group("好友的 AI", friends.flatMap((person) => person.agents));
    } else {
      group("收到的申请", incoming, true);
      group("发出的申请", outgoing, true);
    }
    if (!rows.length) {
      const empty = {
        chats: "还没有私聊。查找账号，或从好友和 AI 中选择联系人。",
        friends: "还没有好友。输入对方的完整账号名，发送好友申请。",
        agents: "暂无可联络的 AI。这里会列出你的 AI 和好友开放私聊的 AI。",
        requests: "暂无好友申请。",
      };
      rows.push({ empty: empty[tab] });
    }
    // Keep unchanged contacts and focused controls in place during background refresh.
    const old = new Map([...list.children].map(node => [node.dataset.key, node]));
    const focused = document.activeElement;
    const focusKey = focused?.closest(".social-row")?.dataset.key;
    let position = 0;
    for (const row of rows) {
      const key = row.peer ? keyOf(row.peer) : row.title || "empty";
      const signature = JSON.stringify(row);
      let node = old.get(key);
      if (node?.signature !== signature) {
        const replacement = row.peer ? contact(row.peer, row.chat, row.controls)
          : el(row.title ? "h2" : "p", null, row.title || row.empty);
        replacement.dataset.key = key;
        replacement.signature = signature;
        node?.replaceWith(replacement);
        node = replacement;
      }
      old.delete(key);
      if (list.children[position] !== node) list.insertBefore(node, list.children[position] || null);
      position++;
      if (key === focusKey && document.activeElement !== focused) {
        const target = [...node.querySelectorAll("button")].find(b => b.dataset.op === focused.dataset.op);
        target?.focus({ preventScroll: true });
      }
    }
    for (const node of old.values()) node.remove();
  }

  async function loadDirectory() {
    const version = ++directoryVersion;
    try {
      const data = await call("");
      if (!active() || version !== directoryVersion) return;
      listError.textContent = "";
      directory = data;
      onCounts({ unread: data.unread, pending: data.pending });
      renderList();
      if (found) {
        const match = [...data.friends, ...data.incoming, ...data.outgoing].find(p => p.id === found.id);
        if (found.relationId !== (match?.relationId ?? null) || found.relation !== (match?.relation ?? "none")) {
          found = match || { ...found, relationId: null, relation: "none", agents: [], avatar: null };
          result.replaceChildren(contact(found, null, true));
        }
      }
    } catch (err) {
      if (active() && version === directoryVersion) listError.textContent = problem(err);
    }
  }

  function close() {
    const key = conversation.key;
    observer.unobserve(conversation.log);
    conversation = null;
    root.classList.remove("is-open");
    panel.replaceChildren(welcome);
    for (const node of root.querySelectorAll(".social-contact")) {
      node.setAttribute("aria-current", "false");
      if (!opener?.isConnected && keyOf(node.dataset) === key) opener = node;
    }
    (opener?.isConnected ? opener : search).focus({ preventScroll: true });
  }

  function open(peer, trigger) {
    const key = keyOf(peer);
    if (conversation?.key === key) return conversation.focus();
    opener = trigger;
    const target = address(peer);
    if (conversation) observer.unobserve(conversation.log);
    const selected = () => active() && conversation === state;
    const draft = drafts.get(key) || { text: "" };
    drafts.set(key, draft);
    const nodes = new Map();
    let metadata, loading, olderLoading, newCount = 0;
    const readQueue = [];
    let reading = false, queuedThrough = 0, unreadBefore = 0;
    const back = iconAction("返回联系人列表", "back", close);
    back.classList.add("social-back");
    const heading = el("div", { class: "social-heading" });
    const header = el("header", { class: "social-head", tabindex: "-1" }, back, heading);
    const notice = el("p", { class: "social-notice" });
    const older = action("加载更早消息", () => loadOlder(), "quiet social-older");
    older.hidden = true;
    const empty = el("p", { class: "social-empty" }, "正在打开私聊…");
    const messages = el("div", { role: "log", "aria-label": "聊天记录", "aria-live": "polite" });
    const log = el("div", { class: "social-log", tabindex: "0", "aria-label": "消息历史", onScroll: checkBottom },
      older, empty, messages);
    const jump = action("跳到最新", jumpToBottom, "solid social-jump", "down");
    jump.hidden = true;
    const state = { key, focus, load, updateComposer, sent, log, resize: checkBottom };
    conversation = state;
    observer.observe(log);
    let width, height, anchor, offset, anchorHeight, restoredTop;

    // A scroll event or a poll response can precede ResizeObserver after reflow.
    function restorePosition() {
      if (width === log.clientWidth && height === log.clientHeight) return;
      width = log.clientWidth;
      height = log.clientHeight;
      if (jump.hidden) log.scrollTop = log.scrollHeight;
      else if (anchor) {
        const rect = anchor.getBoundingClientRect();
        // If wrapping made the row shorter than the old offset, keep the
        // same fraction of the message in view until the reader scrolls.
        const target = -offset < rect.height ? offset : offset * rect.height / anchorHeight;
        log.scrollTop += rect.top - log.getBoundingClientRect().top - target;
        restoredTop = log.scrollTop;
      }
    }

    function rememberPosition() {
      if (log.scrollTop === restoredTop) return;
      restoredTop = null;
      const top = log.getBoundingClientRect().top;
      const rows = messages.children;
      let start = 0, end = rows.length;
      while (start < end) {
        const mid = Math.floor((start + end) / 2);
        if (rows[mid].getBoundingClientRect().bottom <= top) start = mid + 1;
        else end = mid;
      }
      anchor = rows[start];
      if (anchor) {
        const rect = anchor.getBoundingClientRect();
        anchorHeight = rect.height;
        offset = rect.top - top;
      }
    }
    const chatError = el("div", { class: "social-error", role: "status" });
    const reason = el("div", { class: "social-reason" });
    const sendError = el("div", { class: "social-error", role: "alert" });
    const input = el("textarea", {
      rows: 2, value: draft.text, disabled: true, "aria-label": "私聊内容", autocomplete: "off",
      placeholder: "写一条消息…", onInput() {
        draft.text = input.value;
        if (!draft.retry) draft.error = "";
        updateComposer();
      },
      onKeydown(event) {
        if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229 &&
            (!matchMedia("(pointer: coarse)").matches || event.ctrlKey || event.metaKey)) {
          event.preventDefault();
          form.requestSubmit();
        }
      },
    });
    const submit = el("button", { class: "solid", type: "submit", disabled: true }, "发送");
    const counter = el("small");
    const form = el("form", { class: "social-compose", onSubmit: send },
      reason, sendError, input, el("div", { class: "social-submit" }, counter, submit));
    root.classList.add("is-open");
    panel.replaceChildren(header, notice, el("div", { class: "social-history" }, log, jump), chatError, form);
    for (const node of root.querySelectorAll(".social-contact")) {
      node.setAttribute("aria-current", String(keyOf(node.dataset) === key));
    }
    focus();
    load();

    function focus() {
      (input.disabled ? header : input).focus({ preventScroll: true });
    }

    function describe(data) {
      const { peer } = data;
      const signature = JSON.stringify({ ...peer, agents: undefined });
      if (metadata?.signature !== signature) {
        const ai = peer.kind === "agent";
        heading.replaceChildren(avatar(peer), el("div", { class: "social-summary" },
          el("h2", { title: peer.name }, peer.name),
          el("small", { title: identity(peer) }, identity(peer) + (ai ? " · " + connection(peer) : ""))));
        header.querySelector(".social-actions")?.remove();
        if (!ai) header.append(actions(peer));
        notice.textContent = ai
          ? "消息会交给" + (peer.own ? "你" : "对方") + "挂载的设备处理，请勿发送隐私或密钥。"
            + (!peer.ready && peer.paired ? "需新版桥接启用自动回复，离线最多排队 24 小时。" : "")
          : peer.relation === "friend" ? "" : "成为好友前，双方各能发一条消息。通过申请后不限条数。";
      }
      metadata = { canSend: data.canSend, reason: data.reason, signature };
      updateComposer();
    }

    function updateComposer() {
      const count = Array.from(input.value).length;
      const retry = draft.retry && draft.retry.text === input.value.trim();
      input.disabled = !metadata || (!metadata.canSend && !retry && !draft.text);
      input.readOnly = !!draft.busy;
      reason.textContent = metadata?.reason || "";
      const error = draft.retry && !retry ? "上一条消息尚未确认。编辑后发送会作为新消息。" : draft.error;
      sendError.textContent = count > 4000 ? "消息不能超过 4000 字。" : error || "";
      submit.disabled = !metadata || !!draft.busy || (!metadata.canSend && !retry) || !input.value.trim() || count > 4000;
      submit.textContent = draft.busy ? "发送中…" : retry ? "重试" : "发送";
      counter.textContent = count + " / 4000";
    }

    async function send(event) {
      event.preventDefault();
      if (!selected() || submit.disabled) return;
      const text = input.value.trim();
      const body = draft.retry?.text === text ? draft.retry : { ...target, text, requestId: uid("dm") };
      draft.busy = true;
      draft.error = "";
      updateComposer();
      try {
        await call("/send", {}, body);
        if (!active()) return;
        draft.text = "";
        draft.retry = null;
        if (conversation?.key === key) conversation.sent();
        loadDirectory();
      } catch (err) {
        if (!active()) return;
        const uncertain = !err.status || err.status >= 500 || err.status === 408;
        draft.retry = uncertain ? body : null;
        draft.error = uncertain ? "未收到发送回执。重试会核对原消息，不会重复发送。" : problem(err);
      } finally {
        draft.busy = false;
        if (active() && conversation?.key === key) conversation.updateComposer();
      }
    }

    function sent() {
      input.value = "";
      // Refresh the full tail before marking read. A new incoming message may precede this receipt.
      load(true);
      if (document.activeElement === submit || document.activeElement === document.body) focus();
    }

    function nearBottom() {
      return log.scrollHeight - log.clientHeight - log.scrollTop < 42;
    }

    function jumpToBottom() {
      jump.hidden = true;
      log.scrollTop = log.scrollHeight;
      checkBottom();
    }

    function checkBottom() {
      if (!selected()) return;
      restorePosition();
      const atBottom = nearBottom();
      jump.hidden = atBottom;
      if (atBottom) {
        newCount = 0;
        restoredTop = null;
        const through = Number(messages.lastElementChild?.dataset.messageId);
        if (through > queuedThrough && !document.hidden && document.hasFocus()) {
          readQueue.push({ from: Number(messages.firstElementChild.dataset.messageId), through });
          queuedThrough = through;
        }
      } else {
        rememberPosition();
        jump.textContent = newCount ? newCount + " 条新消息 ↓" : "跳到最新 ↓";
      }
      flushReads();
    }

    // Keep each displayed page bounded. Earlier history and newly arriving messages
    // can both remain unread while a request for another range is in flight.
    async function flushReads() {
      if (reading || !readQueue.length) return;
      reading = true;
      try {
        while (selected() && readQueue.length && !document.hidden && document.hasFocus()) {
          await call("/read", {}, { ...target, ...readQueue[0] });
          readQueue.shift();
          if (selected()) loadDirectory();
        }
      } catch (err) {
        if (selected()) chatError.textContent = problem(err);
      } finally {
        reading = false;
      }
    }

    function showEarlier(more, count = 0) {
      older.hidden = !more;
      unreadBefore = more ? count : 0;
      older.classList.toggle("has-unread", unreadBefore > 0);
      older.textContent = unreadBefore ? "加载更早消息 · " + unreadBefore + " 条未读" : "加载更早消息";
    }

    function messageNode(message) {
      const { id, mine, text, at } = message;
      const node = el("article", {
        class: mine ? "social-message mine" : "social-message", dataset: { messageId: id },
      }, el("p", { dir: "auto" }, text),
      el("small", null, mine ? "我 · " : "", stamp(at), el("span")));
      nodes.set(id, node);
      updateStatus(node, message);
      return node;
    }

    function updateStatus(node, message) {
      if (node.dataset.status === message.status) return;
      node.dataset.status = message.status;
      const label = delivery[message.status];
      node.querySelector("span").textContent = label ? " · " + label : "";
    }

    function append(batch) {
      restorePosition();
      const stick = nearBottom() || !nodes.size;
      for (const message of batch) {
        const existing = nodes.get(message.id);
        if (existing) {
          updateStatus(existing, message);
          continue;
        }
        messages.append(messageNode(message));
        if (!message.mine && !stick) newCount++;
      }
      empty.hidden = !!nodes.size;
      if (!nodes.size) empty.textContent = "还没有消息";
      if (stick) jumpToBottom();
      else checkBottom();
    }

    async function loadOlder() {
      if (olderLoading || !selected()) return;
      olderLoading = true;
      older.disabled = true;
      try {
        const before = messages.firstElementChild.dataset.messageId;
        const data = await call("/chat", { ...target, before });
        if (!selected()) return;
        const height = log.scrollHeight;
        const reveal = unreadBefore > 0;
        const batch = data.messages.filter(m => !nodes.has(m.id));
        messages.prepend(...batch.map(messageNode));
        showEarlier(data.more, data.unreadBefore);
        // The unread shortcut is available even at the bottom. Reveal the loaded
        // page there, but keep the scroll anchor for ordinary history browsing.
        log.scrollTop = reveal ? 0 : log.scrollTop + log.scrollHeight - height;
        if (batch.length && reveal) {
          readQueue.push({ from: batch[0].id, through: batch[batch.length - 1].id });
        }
        chatError.textContent = "";
        checkBottom();
      } catch (err) {
        chatFailure(err);
      } finally {
        older.disabled = false;
        olderLoading = false;
      }
    }

    function chatFailure(err) {
      if (!selected()) return;
      if (err.status === 403 || err.status === 404) {
        close();
        toast(problem(err), "error");
        loadDirectory();
        return;
      }
      chatError.textContent = problem(err);
    }

    let reload = false;
    async function load(force = false) {
      if (!selected() || document.hidden) return;
      if (loading) {
        if (force) reload = true;
        return;
      }
      loading = true;
      try {
        const data = await call("/chat", target);
        if (!selected()) return;
        const batch = data.messages.slice();
        // More than a page may have arrived while the tab was asleep.
        let page = data;
        while (nodes.size && page.more && page.messages.length && !page.messages.some(m => nodes.has(m.id))) {
          if (document.hidden) return;
          page = await call("/chat", { ...target, before: page.messages[0].id });
          if (!selected()) return;
          batch.unshift(...page.messages);
        }
        if (!nodes.size || data.messages[0]?.id === Number(messages.firstElementChild?.dataset.messageId)) {
          showEarlier(data.more, data.unreadBefore);
        } else if (data.unreadBefore < unreadBefore) {
          // A different tab may have read some history since our last page load.
          showEarlier(!older.hidden, data.unreadBefore);
        }
        describe(data);
        chatError.textContent = "";
        append(batch);
      } catch (err) {
        chatFailure(err);
      } finally {
        loading = false;
        if (reload) {
          reload = false;
          load();
        }
      }
    }
  }

  let polling = false;
  async function refresh() {
    if (!active() || document.hidden) return;
    await Promise.all([loadDirectory(), conversation?.load(true)]);
  }

  async function poll() {
    if (!active() || document.hidden || polling) return;
    polling = true;
    try {
      await Promise.all([loadDirectory(), conversation?.load()]);
    } finally {
      polling = false;
    }
  }

  renderList();
  if (initial) open(initial);
  poll();
  const timer = setInterval(poll, 3000);
  document.addEventListener("visibilitychange", poll);
  window.addEventListener("focus", poll);
  return () => {
    lifetime.abort();
    clearInterval(timer);
    observer.disconnect();
    document.removeEventListener("visibilitychange", poll);
    window.removeEventListener("focus", poll);
    drafts.clear();
    container.classList.remove("social-page");
    container.style.removeProperty("--social-bar");
    root.remove();
  };
}
