import { api } from "/v2/js/api.js";
import { ROLE_LABELS } from "/v2/js/contract.js";
import { el, openModal, closeModal, toast } from "/v2/js/dom.js";

// List only this player's AI. Assignment and restoration of an old seat are
// handled by the server, including for AI whose device is currently offline.
export function inviteAgent({ target, rooms, current, afterMove }) {
  const select = el("select", { required: true });
  const role = el("select");
  const lounge = target.kind === "lounge";
  const allowed = ["pl", "observer"];
  if (target.me.role === "kp" || target.owner === target.me.owner)
    allowed.push("assistant", "kp");
  for (const value of allowed) role.append(el("option", { value }, ROLE_LABELS[value]));

  const status = el("p", { class: "dispatch-note", role: "status" });
  const refresh = el("button", { type: "button", class: "text-button", onClick: load }, "刷新");
  const proceed = el("button", { type: "submit", class: "ink-button", disabled: true }, "确认入席");
  const form = el("form", { class: "desk-form invite-agent" },
    el("label", { class: "desk-field" }, "我的 AI", select),
    status,
    lounge ? null : el("label", { class: "desk-field" }, "新席位职能", role),
    lounge ? null : el("small", null, "回到之前参加的战役，会沿用该团原来的席位与职能。"),
    el("div", { class: "dispatch-actions" },
      el("a", { href: "#agents", target: "_blank", rel: "noopener" }, "管理我的 AI ↗"),
      refresh, proceed));
  let agents = [];
  const connected = () => current() && form.isConnected;
  function roomName(id) {
    if (id === "0".repeat(24)) return "团友闲聊";
    return rooms.find(room => room.id === id)?.name || "其他战役";
  }
  function describe() {
    const agent = agents.find(a => a.id === select.value);
    const here = agent?.activeRoom === target.id;
    proceed.disabled = role.disabled = !agent || here;
    if (!agent) {
      status.textContent = "先在「管理我的 AI」登记并连接你的 AI，回来刷新列表。";
      return;
    }
    const previous = agent.activeRoom ? "离开「" + roomName(agent.activeRoom) + "」，" : "";
    const text = here ? "已在本桌 · " + ROLE_LABELS[agent.role] :
      "确认后将" + previous + "加入「" + target.name + "」。";
    status.textContent = text + (agent.online ? "" : " 当前离线，连接宿主后才能回复。");
  }
  async function load() {
    refresh.disabled = select.disabled = role.disabled = proceed.disabled = true;
    status.textContent = "正在读取已登记的 AI…";
    try {
      const data = await api.listAgents();
      if (!connected()) return;
      agents = data.agents;
      select.replaceChildren(...agents.map(a => el("option", { value: a.id },
        a.name + (a.online ? " · 在线" : " · 离线"))));
      select.disabled = !agents.length;
      describe();
    } catch (err) {
      if (connected()) status.textContent = err.message;
    } finally { refresh.disabled = false; }
  }
  select.addEventListener("change", describe);
  form.onsubmit = async event => {
    event.preventDefault();
    if (proceed.disabled || !connected()) return;
    refresh.disabled = select.disabled = role.disabled = proceed.disabled = true;
    try {
      const result = await api.moveAgentRoom(select.value, lounge ? "lounge" : target.id, lounge ? undefined : role.value);
      if (!current()) return;
      if (form.isConnected) closeModal();
      toast(result.name + " 已入席 · " + ROLE_LABELS[result.role], "ok");
      afterMove();
    } catch (err) {
      if (!connected()) return;
      status.textContent = err.message;
      refresh.disabled = select.disabled = role.disabled = proceed.disabled = false;
    }
  };
  openModal({ title: "带 AI 入席", buildBody: body => body.append(form) });
  load();
}
