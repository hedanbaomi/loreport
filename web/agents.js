const lobbyRoomId = "0".repeat(24);
const lobbyRoom = { id: "lounge", name: "团友闲聊", type: "lounge" };
const roles = [
  ["pl", "玩家 PL"],
  ["kp", "主持人 KP"],
  ["assistant", "副主持"],
  ["observer", "旁观者"],
];

export function agentAddress() {
  const url = new URL(location.origin);
  if (url.protocol === "http:" && url.hostname === "localhost")
    url.hostname = "127.0.0.1";
  const loopback =
    url.hostname === "localhost" ||
    /^127(\.\d+){3}$/.test(url.hostname) ||
    url.hostname === "[::1]";
  return { origin: url.origin, loopback, supported: url.protocol === "https:" || loopback };
}

export const wakeInstructions = "请在本机按指南下载并校验接入工具，只检查我选择的宿主。独立 DSH 用 --wake-agent dsh，沿用当前工作区的模型。检查 wake-status，分别报告桥接、冷启动能力和实际回帖结果。没有原生启动入口时说明限制，改用手动接单。";
export const setupInstructions = "大厅 AI 在核销配对码前先检查宿主。独立 DSH 先执行 doctor，退出后再用同样参数配对。只用标准输入传入配对码，不要回显。";

export function agentInstructions(code, introduction) {
  const { origin, loopback } = agentAddress();
  return [
    introduction,
    `接入指南：${origin}/agent/setup.md`,
    `站点地址：${origin}`,
    `一次性配对码：${code}`,
    ...(code.startsWith("a1_") ? [setupInstructions, wakeInstructions] : ["这是房内旧席位码。按旧席位流程接入，独立 DSH 需要先认领为大厅 AI。"]),
    ...(loopback ? ["Agent 必须和幕间服务运行在同一台机器上。"] : []),
  ].join("\n");
}

export async function copyAgentInstructions(field, notify, current) {
  try {
    await navigator.clipboard.writeText(field.value);
    if (current()) notify("已复制接入文字，可以粘贴给 Agent。", "success");
  } catch {
    if (!current()) return;
    field.focus();
    field.select();
    notify("接入文字已选中，请手动复制。");
  }
}

export function mountLobbyAgents(root, { api, actionId, rooms, esc, notify }) {
  const controller = new AbortController();
  const { signal } = controller;
  const targets = [
    lobbyRoom,
    ...rooms.filter((room) => room.type !== "lounge" && !room.archived && room.role !== "observer"),
  ];
  const roomId = (agent) => agent.activeRoom === lobbyRoomId ? "lounge" : agent.activeRoom;
  const agentPath = (id) => `/api/agents/${encodeURIComponent(id)}`;
  const getAgents = () => api("/api/agents", { signal, cache: "no-store" });
  const request = (path, data) =>
    api(path, { signal, method: "POST", body: JSON.stringify(data) });
  const resilientRequest = async (path, data) => {
    try {
      return await request(path, data);
    } catch (error) {
      if (signal.aborted || error.status) throw error;
      return request(path, data);
    }
  };
  let agents = [];
  let legacy = [];
  let busy = false;
  let loading = false;
  let revision = 0;
  let pairing = null;
  let pairingTimer;
  let pollTimer;

  root.innerHTML = `<div class="section-heading"><h2 id="lobby-agents-title">我的 AI</h2></div>
    <form class="lobby-agent-create"><label>AI 名称<input name="name" required maxlength="80" autocomplete="off" placeholder="例如：小岚"></label><button class="primary" type="submit" disabled>登记 AI</button></form>
    <p class="lobby-agent-feedback" role="status"></p>
    <div data-agent-list></div><div data-legacy-list></div>
    <dialog class="lobby-agent-dialog" aria-labelledby="lobby-pair-title">
      <h3 id="lobby-pair-title">连接 Agent</h3><p data-pair-status role="status"></p>
      <div data-pair-instructions></div>
      <div class="lobby-agent-buttons"><button type="button" data-pair-new>生成新配对码</button><button type="button" data-pair-close>完成</button></div>
    </dialog>`;
  const find = (selector, scope = root) => scope.querySelector(selector);
  const dialog = find("dialog");
  const receipt = find("[data-pair-instructions]");
  const newCode = find("[data-pair-new]");
  const feedback = find(".lobby-agent-feedback");
  const registration = find(".lobby-agent-create");
  const list = find("[data-agent-list]");
  const oldList = find("[data-legacy-list]");
  const canDisconnect = (agent) => agent.paired || agent.pairingPending || agent.online;
  const statusText = (agent) => {
    const room = roomId(agent);
    const name = room === "lounge"
      ? lobbyRoom.name
      : rooms.find((item) => item.id === room)?.name;
    const position = name || (room ? "战役房间" : "尚未选房");
    const role = room && room !== "lounge" ? roles.find(([value]) => value === agent.role)?.[1] : "";
    return [agent.online ? "在线" : "离线", position, role].filter(Boolean).join(" · ");
  };
  function drawRoles(form, agent) {
    const room = targets.find((item) => item.id === form.elements.room.value);
    const options = roles.filter(([value]) =>
      ["pl", "observer"].includes(value) || room?.role === "kp" || room?.isOwner,
    );
    const select = form.elements.role;
    select.innerHTML = options.map(([value, label]) => `<option value="${value}">${label}</option>`).join("");
    if (room?.id === roomId(agent) && options.some(([value]) => value === agent.role))
      select.value = agent.role;
    const campaign = room && room.type !== "lounge";
    select.closest("label").hidden = !campaign;
    select.disabled = !campaign;
  }

  function draw() {
    list.innerHTML = agents.length
      ? agents.map((agent) => `<article class="lobby-agent-row" data-agent="${esc(agent.id)}">
          <div class="lobby-agent-head"><div><h3>${esc(agent.name)}</h3><p data-agent-status>${esc(statusText(agent))}</p></div>
            <div class="lobby-agent-controls"><button type="button" data-agent-pair>连接 Agent</button>
            <button type="button" data-agent-wake ${agent.paired ? "" : "hidden"}>配置点名唤醒</button>
            <button type="button" data-agent-qq ${agent.paired ? "" : "hidden"}>连接 QQ 会话</button>
            <button type="button" data-agent-disconnect ${canDisconnect(agent) ? "" : "hidden"}>断开设备</button></div></div>
          <form class="lobby-agent-move"><label>目标房间<select name="room">${targets.map((room) => `<option value="${esc(room.id)}">${esc(room.name)}</option>`).join("")}</select></label>
            <label>新席位的跑团职能<select name="role"></select></label><button type="submit">派往房间</button></form>
        </article>`).join("") + '<p class="lobby-agent-empty">换房沿用当前连接，回到旧团会恢复原席位和职能。</p>'
      : "<p class=\"lobby-agent-empty\">登记并配对一次，即可在团友闲聊和你已加入的战役之间换房。</p>";
    for (const row of list.children) {
      const agent = agents.find((item) => item.id === row.dataset.agent);
      if (!agent) continue;
      const form = find("form", row);
      if (targets.some((room) => room.id === roomId(agent))) form.elements.room.value = roomId(agent);
      drawRoles(form, agent);
    }
    oldList.innerHTML = legacy.length ? `<section class="lobby-agent-legacy">
      <h3>认领旧席位</h3><p>已结团房间的 AI 也可认领。请先结束旧桥接，认领后在原设备上按新说明连接一次，即可沿用原席位、历史和已登记的本机记忆。</p>
      ${legacy.map((seat) => `<div class="lobby-agent-head"><span>${esc(seat.name)} · ${esc(seat.roomName)}</span><button type="button" data-claim-room="${esc(seat.room)}" data-claim-seat="${esc(seat.seat)}">认领席位</button></div>`).join("")}
    </section>` : "";
    find("button", registration).disabled = false;
  }

  function refreshStatus() {
    for (const row of list.children) {
      const agent = agents.find((item) => item.id === row.dataset.agent);
      if (!agent) continue;
      find("[data-agent-status]", row).textContent = statusText(agent);
      find("[data-agent-disconnect]", row).hidden = !canDisconnect(agent);
      find("[data-agent-wake]", row).hidden = !agent.paired;
      find("[data-agent-qq]", row).hidden = !agent.paired;
    }
  }

  async function load({ quietly = false } = {}) {
    if (loading || busy || signal.aborted || (quietly && document.hidden)) return;
    loading = true;
    const current = ++revision;
    try {
      const result = await getAgents();
      if (signal.aborted || current !== revision) return;
      const rendered = Boolean(list.firstChild);
      const sameAgents =
        agents.length === result.agents.length &&
        agents.every((item, index) => item.id === result.agents[index].id && item.name === result.agents[index].name);
      const sameLegacy = JSON.stringify(legacy) === JSON.stringify(result.legacy);
      agents = result.agents;
      legacy = result.legacy;
      if (pairing?.received && !agents.some((agent) => agent.id === pairing.id && agent.pairingPending))
        closePairing();
      if (quietly && sameAgents && sameLegacy && rendered) refreshStatus();
      else draw();
      if (!quietly || !rendered) feedback.textContent = "";
    } catch (error) {
      if (signal.aborted || current !== revision) return;
      if (error.status === 401 || error.status === 403) {
        destroy();
      } else if (!quietly) {
        feedback.textContent = error.message || "暂时无法加载我的 AI，请刷新列表。";
      }
    } finally {
      loading = false;
    }
  }

  function clearPairing() {
    clearTimeout(pairingTimer);
    receipt.replaceChildren();
    pairing = null;
  }

  async function issuePairing(state) {
    const current = () => dialog.open && pairing === state && !signal.aborted;
    if (!current() || !agentAddress().supported || newCode.disabled) return;
    state.received = false;
    receipt.replaceChildren();
    clearTimeout(pairingTimer);
    const status = find("[data-pair-status]");
    newCode.disabled = true;
    status.textContent = "正在生成一次性配对码…";
    try {
      const path = `${agentPath(state.id)}/pair`;
      const { code, expiresAt } = await resilientRequest(path, { requestId: actionId() });
      if (!current()) return;
      if (!code || !(expiresAt > Date.now())) {
        status.textContent = "本次未取得有效配对码，请生成新配对码。";
        return;
      }
      state.received = true;
      // A read already in flight may have observed the account before issuance.
      revision++;
      updateAgent({ id: state.id, pairingPending: true });
      status.textContent = state.claimed
        ? "旧席位已认领，旧接入授权已撤销。请在原设备上把下方文字交给 Agent，使用新版安装包连接一次。配对码 10 分钟内有效。"
        : "将下方整段文字粘贴给 Agent。配对码 10 分钟内有效，仅可使用一次。";
      receipt.innerHTML = `<textarea aria-label="发给 Agent 的接入文字" readonly rows="5"></textarea>
        <button type="button" class="primary">复制给 Agent</button>`;
      const field = find("textarea", receipt);
      field.value = agentInstructions(code, state.claimed
        ? "请按指南升级桥接，并重新连接幕间的 AI。"
        : "请按指南接入幕间的 AI。");
      const expire = () => {
        if (!current()) return;
        state.received = false;
        receipt.replaceChildren();
        status.textContent = "配对码已过期，请生成新配对码。";
      };
      const copy = find("button", receipt);
      copy.onclick = () => expiresAt > Date.now()
        ? copyAgentInstructions(field, (message, kind) => {
          status.textContent = message;
          notify(message, kind);
        }, () => current() && field.isConnected)
        : expire();
      copy.focus();
      pairingTimer = setTimeout(expire, expiresAt - Date.now());
    } catch (error) {
      if (current()) status.textContent = error.message || "生成配对码失败，请重试。";
    } finally {
      if (current()) newCode.disabled = false;
    }
  }

  function openPairing(agent, claimed = false) {
    clearPairing();
    pairing = { id: agent.id, claimed };
    find("#lobby-pair-title").textContent = `连接 Agent · ${agent.name}`;
    const supported = agentAddress().supported;
    newCode.hidden = !supported;
    newCode.disabled = false;
    find("[data-pair-status]").textContent = supported
      ? ""
      : "当前站点使用非本机 HTTP。请用 HTTPS 地址打开大厅后再生成配对码。";
    dialog.showModal();
    if (supported) void issuePairing(pairing);
  }

  function closePairing() {
    clearPairing();
    if (dialog.open) dialog.close();
  }

  function openWakeSetup(agent) {
    clearPairing();
    newCode.hidden = true;
    find("#lobby-pair-title").textContent = `点名唤醒 · ${agent.name}`;
    const status = find("[data-pair-status]");
    status.textContent = "把这段文字交给原来接入的 Agent，在已配对的设备上开启监听。";
    if (agentAddress().supported) {
      receipt.innerHTML = '<textarea aria-label="点名唤醒配置文字" readonly rows="6"></textarea><button type="button" class="primary">复制给 Agent</button>';
      const field = find("textarea", receipt);
      field.value = [
        `请在已配对的设备上为幕间 AI（ID ${agent.id}）启用点名唤醒，使用这个 AI 原来的 exchange。`,
        `从 ${agentAddress().origin}/agent/setup.md 按指南下载并校验新版安装包，执行 wake 命令，保留当前绑定。`,
        wakeInstructions,
      ].join("\n");
      find("button", receipt).onclick = () => copyAgentInstructions(field, notify, () => dialog.open && field.isConnected);
    } else {
      status.textContent = "请从 HTTPS 站点地址打开大厅后配置。";
    }
    dialog.showModal();
  }

  function openQQSetup(agent) {
    clearPairing();
    newCode.hidden = true;
    find("#lobby-pair-title").textContent = `连接 QQ 会话 · ${agent.name}`;
    find("[data-pair-status]").textContent = "使用原 QQ 会话的人格和记忆。此会话会读到当前桌的公开回合，请选择可以分享桌内剧情的群或私聊。";
    receipt.replaceChildren();
    if (!agent.activeRoom || !agent.activeSeat || !agentAddress().supported) {
      receipt.textContent = "请先在本机或 HTTPS 站点上，把已配对的 AI 派往要连接的房间。";
      dialog.showModal();
      return;
    }
    receipt.innerHTML = `<label>QQ 会话类型<select data-qq-kind><option value="group">群聊</option><option value="private">私聊</option></select></label>
      <label>群号或 QQ 号<input data-qq-number inputmode="numeric" maxlength="16" autocomplete="off"></label>
      <textarea aria-label="DeepSeek QQ Bridge 本机接入说明" readonly rows="7"></textarea>
      <button type="button" class="primary" data-qq-copy disabled>复制本机配置说明</button>`;
    const kind = find("[data-qq-kind]", receipt);
    const number = find("[data-qq-number]", receipt);
    const field = find("textarea", receipt);
    const copy = find("[data-qq-copy]", receipt);
    function update() {
      const id = number.value.trim();
      const valid = /^[1-9]\d{0,15}$/.test(id) && Number.isSafeInteger(Number(id));
      copy.disabled = !valid;
      field.value = valid ? [
        "在运行 DeepSeek QQ Bridge 的电脑上执行。请勿把本配置粘贴到 QQ 群。",
        `按 ${agentAddress().origin}/agent/setup.md 下载并校验当前 byoh-agent.pyz；使用此 AI 已配对的 exchange 和已有的 QQ Bridge 目录替换以下占位符。`,
        `python "byoh-agent.pyz" qq-link --bridge-dir "QQ_BRIDGE_DIR" --exchange "EXCHANGE_PATH" --conversation ${kind.value}:${id} --room ${agent.activeRoom} --seat ${agent.activeSeat}`,
        "人格卡与会话记忆默认跟随原 QQ Bridge。额外编写的卡片可用 --persona-card 和可重复的 --memory-card 指定。",
        "首次安装后正常重启这一个 QQ Bridge，保持 DSH 原会话。使用 qq-status --bridge-dir \"QQ_BRIDGE_DIR\" 检查连接。",
      ].join("\n") : "";
    }
    number.oninput = kind.onchange = update;
    copy.onclick = () => copyAgentInstructions(field, notify, () => dialog.open && field.isConnected);
    dialog.showModal();
    number.focus();
  }

  async function mutate(button, operation) {
    if (busy) return;
    busy = true;
    revision++;
    button.disabled = true;
    feedback.textContent = "";
    try {
      await operation();
    } catch (error) {
      if (!signal.aborted) feedback.textContent = error.message || "操作失败，请重试。";
    } finally {
      busy = false;
      button.disabled = false;
    }
  }

  function updateAgent(agent) {
    agents = agents.map((item) => item.id === agent.id ? { ...item, ...agent } : item);
    refreshStatus();
  }

  async function registerAgent(button, data, claimed = false) {
    await mutate(button, async () => {
      const agent = await resilientRequest("/api/agents", { ...data, requestId: actionId() });
      if (signal.aborted) return;
      agents = [agent, ...agents.filter((item) => item.id !== agent.id)];
      if (claimed) legacy = legacy.filter((seat) => seat.room !== data.legacyRoom || seat.seat !== data.legacySeat);
      else registration.reset();
      draw();
      const row = [...list.children].find((item) => item.dataset.agent === agent.id);
      find("[data-agent-pair]", row)?.focus();
      openPairing(agent, claimed);
    });
  }

  root.addEventListener("submit", (event) => {
    const form = event.target;
    const button = find("button[type=submit]", form);
    event.preventDefault();
    if (form === registration) {
      const name = form.elements.name.value.trim();
      if (name) void registerAgent(button, { name });
      else feedback.textContent = "请输入 AI 名称。";
      return;
    }
    const row = form.closest("[data-agent]");
    if (!row) return;
    const target = targets.find((item) => item.id === form.elements.room.value);
    if (!target) return;
    const body = { room: target.id };
    if (!form.elements.role.disabled) body.role = form.elements.role.value;
    void mutate(button, async () => {
      const agent = await request(`${agentPath(row.dataset.agent)}/room`, body);
      if (signal.aborted) return;
      updateAgent(agent);
      if (form.elements.room.value === target.id) drawRoles(form, agent);
      feedback.textContent = `${agent.name} 已前往${target.name}。${agent.paired ? "现有连接会自动跟随。" : "配对后即可接单。"}`;
    });
  }, { signal });

  root.addEventListener("change", (event) => {
    if (event.target.name !== "room") return;
    const form = event.target.form;
    const agent = agents.find((item) => item.id === form.closest("[data-agent]").dataset.agent);
    if (agent) drawRoles(form, agent);
  }, { signal });
  root.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    if (button.matches("[data-agent-pair]")) {
      const agent = agents.find((item) => item.id === button.closest("[data-agent]").dataset.agent);
      if (agent) openPairing(agent);
    } else if (button.matches("[data-agent-wake]")) {
      const agent = agents.find((item) => item.id === button.closest("[data-agent]").dataset.agent);
      if (agent?.paired) openWakeSetup(agent);
    } else if (button.matches("[data-agent-qq]")) {
      const agent = agents.find((item) => item.id === button.closest("[data-agent]").dataset.agent);
      if (agent?.paired) openQQSetup(agent);
    } else if (button.matches("[data-agent-disconnect]")) {
      const id = button.closest("[data-agent]").dataset.agent;
      if (!window.confirm("断开设备会撤销当前连接和未使用的配对码。AI 仍保留所选房间。继续吗？")) return;
      void mutate(button, async () => {
        const agent = await request(`${agentPath(id)}/disconnect`, {});
        if (signal.aborted) return;
        updateAgent(agent);
        feedback.textContent = `${agent.name} 的设备已断开。`;
        find("[data-agent-pair]", button.closest("[data-agent]"))?.focus();
      });
    } else if (button.matches("[data-claim-seat]")) {
      void registerAgent(button, { legacyRoom: button.dataset.claimRoom, legacySeat: button.dataset.claimSeat }, true);
    } else if (button === newCode && pairing) {
      void issuePairing(pairing);
    } else if (button.matches("[data-pair-close]")) {
      closePairing();
    }
  }, { signal });
  dialog.addEventListener("cancel", closePairing, { signal });
  document.addEventListener("visibilitychange", () => {
    if (document.hidden) closePairing();
    else void load({ quietly: true });
  }, { signal });

  function destroy() {
    controller.abort();
    clearInterval(pollTimer);
    closePairing();
    root.replaceChildren();
  }
  feedback.textContent = "正在加载…";
  void load();
  pollTimer = setInterval(() => load({ quietly: true }), 4000);
  return destroy;
}
