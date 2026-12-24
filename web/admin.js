import { requestJson } from "/v3/js/api.js";
import { brand, el, glyph, uid } from "/v3/ui.js";

const sections = {
  overview: ["总览", "查看站点运行状态和最近的管理操作。"],
  users: ["账号", "管理站点角色、账号状态和登录会话。"],
  rooms: ["房间", "查看房间资料，管理站点层面的封存状态。"],
  notices: ["公告", "发布公告，查看发布记录或撤下仍在展示的公告。"],
  settings: ["设置", "设置公开站点名称和新账号注册。"],
  audit: ["审计日志", "查阅管理员执行的站点操作。"],
};

const actions = {
  "user.create": "创建账号",
  "user.role": "调整站点权限",
  "user.disable": "停用账号",
  "user.delete": "删除账号",
  "user.enable": "启用账号",
  "user.sessions": "终止网页登录会话",
  "user.password_reset": "签发密码重置凭证",
  "user.password_changed": "更新账号密码",
  "room.archive": "站点封存房间",
  "room.transfer": "交接房主",
  "room.restore": "解除站点封存",
  "notice.publish": "发布公告",
  "notice.revoke": "撤下公告",
  "settings.update": "更新站点设置",
};
const targetTypes = {
  notice: "公告",
  user: "账号",
  room: "房间",
  site: "站点",
  settings: "站点",
  session: "会话",
};
const roleNames = { admin: "站点管理员", member: "成员" };
const html = (value) =>
  String(value ?? "").replace(
    /[&<>"']/g,
    (char) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[
        char
      ],
  );
const number = new Intl.NumberFormat("zh-CN");
const dateTime = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric",
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});
const date = (value) => {
  const parsed = new Date(
    typeof value === "number" && value < 1e12 ? value * 1000 : value,
  );
  return value && Number.isFinite(parsed.getTime())
    ? dateTime.format(parsed)
    : "—";
};
const profile = (user) => roleNames[user.siteRole] || "成员";
const userStatus = (user) =>
  user.disabled ? "已停用" : user.resetRequired ? "待重置密码" : "可登录";
const roomStatus = (room) =>
  room.siteArchived ? "站点已封存" : room.archived ? "跑团已封存" : "开放";
const tag = (label, tone = "quiet") =>
  `<span class="admin-tag admin-tone-${tone}">${html(label)}</span>`;
const button = (label, attrs = "") =>
  `<button type="button" class="admin-button" ${attrs}>${label}</button>`;

function table(headers, rows, empty) {
  if (!rows.length) return `<p class="admin-empty">${empty}</p>`;
  return `<table class="admin-table" role="table"><thead role="rowgroup"><tr role="row">${headers.map((header) => `<th role="columnheader" scope="col">${header}</th>`).join("")}</tr></thead><tbody role="rowgroup">
    ${rows.map((row) => `<tr role="row">${row.map((cell, index) => `<td role="cell"><span class="admin-cell-label" aria-hidden="true">${headers[index]}</span>${cell}</td>`).join("")}</tr>`).join("")}
  </tbody></table>`;
}

function auditTable(items) {
  return table(
    ["操作", "操作者", "对象", "时间"],
    items.map((entry) => [
      `<strong>${html(actions[entry.action] || entry.action)}</strong>${auditDetail(entry)}`,
      html(entry.actor || "系统"),
      `${html(targetTypes[entry.targetType] || entry.targetType || "—")}${entry.targetId ? `<span class="admin-subline">${html(entry.targetId)}</span>` : ""}`,
      html(date(entry.at)),
    ]),
    "暂无审计记录。",
  );
}

function deletionCounts(counts) {
  const {
    agents,
    seats,
    rooms,
    memberships,
    returned,
    characterCards,
    avatars,
    backgrounds,
  } = counts;
  const extras = [];
  if (Number.isInteger(counts.socialChats)) {
    extras.push(`${number.format(counts.socialLinks)} 条好友关系或申请`, `${number.format(counts.socialChats)} 个站内私聊`);
  }
  if (Number.isInteger(characterCards)) {
    extras.push(`${number.format(characterCards)} 张个人角色卡`);
  }
  if (Number.isInteger(avatars)) {
    extras.push(`${number.format(avatars)} 个个人头像`);
  }
  if (Number.isInteger(backgrounds)) {
    extras.push(`${number.format(backgrounds)} 项个人桌面背景`);
  }
  const extraPart = extras.length ? `、${extras.join("、")}` : "";
  return `清理 ${number.format(agents)} 个 AI${extraPart}、${number.format(seats)} 个席位和 ${number.format(memberships)} 条成员关系，涉及 ${number.format(rooms)} 个房间。归还 ${number.format(returned)} 个代管席位。`;
}

const seatRoles = {
  kp: "主持",
  assistant: "副主持",
  pl: "玩家",
  observer: "旁观者",
};

function impactList(items, empty = "") {
  return items.length
    ? `<ul>${items.map((item) => `<li>${item}</li>`).join("")}</ul>`
    : empty;
}

function deletionBlockers(messages) {
  return messages.length
    ? `<div class="admin-delete-blockers">${impactList(messages.map(html))}</div>`
    : "";
}

function roomDeletionImpact(room, index) {
  const seats = room.seats.map((seat) => {
    const kind = seat.kind === "ai" ? "AI" : "真人";
    const role = seatRoles[seat.role] || seat.role;
    const action = seat.action === "return"
      ? tag("解除代管并归还原主", "good")
      : tag("移除", "warning");
    return `${action} ${html(seat.name)}（${kind} · ${html(role)}）
      <span class="admin-subline">${html(seat.id)}</span>`;
  });
  let transfer = "";
  if (room.owner)
    transfer = room.successors.length
      ? button("交接房主", `data-transfer-room="${index}" aria-label="交接房主 ${html(room.name)}"`)
      : "<p>请先在房间将另一名可用的真人成员设为主持。</p>";
  return `<div class="admin-delete-room">
    <h4>${html(room.name)} <span class="admin-subline">${html(room.id)}</span></h4>
    ${impactList(seats, "<p>没有受影响的席位。</p>")}
    ${deletionBlockers(room.blockers)}
    ${transfer}
  </div>`;
}

function deletionImpact({
  user,
  agents,
  characterCards = 0,
  socialLinks = 0,
  socialChats = 0,
  avatars = 0,
  backgrounds = 0,
  rooms,
  blockers,
}) {
  const ownedAgents = agents.map(
    (ai) => `${html(ai.name)} <span class="admin-subline">${html(ai.id)}</span>`,
  );
  const cardCount = Number.isFinite(Number(characterCards))
    ? Number(characterCards)
    : 0;
  const avatarCount = Number.isFinite(Number(avatars)) ? Number(avatars) : 0;
  const backgroundCount = Number.isFinite(Number(backgrounds))
    ? Number(backgrounds)
    : 0;
  return `
    <p class="admin-dialog-object">账号 ${html(user.name)}（${html(profile(user))}）<br>账号 ID ${html(user.id)}</p>
    ${deletionBlockers(blockers)}
    <section class="admin-delete-impact">
      <h3>名下 AI · ${number.format(agents.length)}</h3>
      ${impactList(ownedAgents, "<p>没有名下 AI。</p>")}
      <h3>个人角色卡 · ${number.format(cardCount)}</h3>
      <p>${cardCount ? `将删除该账号个人卡库中的 ${number.format(cardCount)} 张角色卡（不含已带入共享房间的独立副本）。` : "没有个人角色卡。"}</p>
      <h3>个人媒体 · 头像 ${number.format(avatarCount)} · 桌面背景 ${number.format(backgroundCount)}</h3>
      <p>${avatarCount || backgroundCount ? `将清理该账号名下的 ${number.format(avatarCount)} 个个人头像与 ${number.format(backgroundCount)} 项个人桌面背景（不影响共享战役 NPC 头像、全团共享背景与历史聊天图片）。` : "没有个人头像或个人桌面背景。"}</p>
      <h3>受影响的房间与席位 · ${number.format(rooms.length)} 个房间</h3>
      ${rooms.length ? rooms.map(roomDeletionImpact).join("") : "<p>没有受影响的房间。</p>"}
      <h3>好友与站内私聊</h3>
      <p>清除 ${number.format(socialLinks)} 条好友关系或申请和 ${number.format(socialChats)} 个站内私聊，包括好友与该账号名下 AI 的对话。对方也会失去这些聊天记录。</p>
      <h3>删除后保留的记录</h3>
      <p>保留共享房间、战役存档、房间历史发言及其可见范围。设备上的本地记忆不受影响。</p>
    </section>
    <p><strong>删除后无法恢复。</strong>将清理账号、名下 AI、个人角色卡、个人头像与个人桌面背景、成员关系和标记为「移除」的席位，撤销登录、重置凭证、配对码及设备授权。</p>`;
}

function auditDetail({ action, details }) {
  let summary = "";
  if (
    action === "user.role" &&
    roleNames[details?.from] &&
    roleNames[details?.to]
  ) {
    summary = `${roleNames[details.from]} → ${roleNames[details.to]}`;
  } else if (action === "user.sessions" && Number.isInteger(details?.revoked)) {
    summary = `${number.format(details.revoked)} 个会话`;
  } else if (action === "user.delete" && details?.result === "deleted" && details.counts) {
    summary = `${details.name} · ${deletionCounts(details.counts)}`;
  } else if (action === "room.transfer" && details?.result === "transferred") {
    summary = `${details.from} → ${details.to}`;
  }
  if (action === "notice.publish" || action === "notice.revoke")
    summary = noticeNames[details?.scope];
  return summary ? `<span class="admin-subline">${html(summary)}</span>` : "";
}

const updateLabels = {
  current: "已是最新版本",
  available: "有新版本可用",
  ahead: "本站版本高于官方正式版",
  different: "版本不同，需核对来源",
  tracking: "正在跟踪官方版本",
  changed: "官方仓库有新提交",
  unknown: "尚未取得版本信息",
};

// Loading the admin page reads a local snapshot. Only an explicit click requests
// an earlier background check. Keep this separate from publishing notices.
function watchUpdates(card, request, userId, onDenied) {
  const url = "/api/admin/updates?expectedUserId=" + encodeURIComponent(userId);
  const home = "https://github.com/hedanbaomi/loreport/";
  const state = el("strong", {role: "status"});
  const build = el("code");
  const latest = el("code");
  const source = document.createTextNode("官方 main ");
  const download = el("a", {target: "_blank", rel: "noreferrer noopener", class: "admin-download"});
  const times = el("p", {class: "admin-check-time"});
  const hint = el("p", {class: "admin-version-note"});
  const error = el("p", {class: "admin-error", role: "alert"});
  const check = el("button", {type: "button", class: "admin-button"}, "立即检查");
  const mark = el("button", {type: "button", class: "admin-button"}, "已知晓此版本");
  const link = el("a", {target: "_blank", rel: "noreferrer noopener"}, "查看更新记录 ↗");
  card.append(
    el("div", {class: "admin-version-body"},
      el("div", {class: "admin-version-heading"}, el("h2", null, "部署更新"), state),
      el("p", {class: "admin-revisions"}, el("span", null, "本站 ", build),
        el("span", null, source, latest)),
      times, hint, error),
    el("div", {class: "admin-version-actions"}, link, check, mark),
  );
  let timer;
  let head;
  let inflight;
  let disposed = false;
  function show(data) {
    head = data.head;
    const behind = data.state === "available";
    state.textContent = data.checking ? "正在检查…" :
      data.error ? "暂时无法检查" : updateLabels[data.state];
    card.classList.toggle("has-update", data.notify);
    if (data.channel === "release") {
      source.data = "官方正式版 ";
      build.textContent = data.installed;
      latest.textContent = head || "待检查";
      link.hidden = !data.releaseUrl;
      if (data.releaseUrl) link.href = data.releaseUrl;
      else link.removeAttribute("href");
      link.textContent = "查看版本说明 ↗";
      if (behind && data.downloadUrl) {
        download.href = data.downloadUrl;
        download.textContent = "下载 " + data.asset;
        if (!download.isConnected) link.before(download);
      } else {
        download.remove();
      }
    } else {
      source.data = "官方 main ";
      build.textContent = data.installed?.slice(0, 10) || "未标记";
      latest.textContent = head?.slice(0, 10) || "待检查";
      download.remove();
      link.hidden = false;
      link.href = home + (behind ? "compare/" + data.installed + "..." + head : "commits/main/");
      link.textContent = behind ? "查看版本差异 ↗" : "查看更新记录 ↗";
    }
    times.replaceChildren(el("span", null, "上次成功 " + date(data.checkedAt)),
      el("span", null, "下次检查 " + date(data.nextCheckAt)));
    hint.textContent = data.state === "different"
      ? "近期记录里没有本站的提交，可能使用了分支或较早的版本。请核对后再升级。"
      : !data.installed
        ? "未提供本站提交号。首次检查会记下远端版本，之后有变化时提醒你。"
        : behind ? "升级前请备份数据库。网页不会安装更新或重启服务。"
          : "仅部署者可见。每 6 小时自动检查一次。";
    error.textContent = data.error && !data.checking
      ? (head ? "上次检查结果为“" + updateLabels[data.state] + "”。" : "") + "稍后会自动重试。" : "";
    mark.hidden = !data.notify;
    mark.disabled = data.checking;
    const cooling = data.coolingDown;
    check.disabled = data.checking || cooling;
    check.textContent = data.checking ? "检查中…" : cooling ? "稍后可再检查" : "立即检查";
    check.title = cooling ? "可在 " + date(data.canCheckAt) + " 后再次检查" : "";
    card.hidden = false;
  }
  async function refresh(body) {
    if (inflight || disposed || !card.isConnected) return;
    clearTimeout(timer);
    const controller = new AbortController();
    const deadline = setTimeout(() => controller.abort(), 10000);
    inflight = controller;
    check.disabled = mark.disabled = true;
    let wait = 60000;
    try {
      let data;
      let notice = "";
      try {
        data = await request(url, body, controller.signal);
      } catch (err) {
        if (!body || err.status !== 400) throw err;
        notice = err.message;
        data = await request(url, undefined, controller.signal);
      }
      if (disposed || !card.isConnected) return;
      show(data);
      if (notice) error.textContent = notice;
      if (data.checking) wait = 1600;
    } catch (err) {
      if (disposed || !card.isConnected) return;
      if (err.status === 403 || err.status === 401) {
        card.remove();
        if (err.status === 401) onDenied();
        return;
      }
      card.hidden = false;
      check.disabled = false;
      check.textContent = "重试";
      mark.hidden = true;
      error.textContent = "未能取得部署信息，请刷新重试。";
    } finally {
      clearTimeout(deadline);
      inflight = null;
      if (!disposed && card.isConnected) timer = setTimeout(refresh, wait);
    }
  }
  check.onclick = () => refresh({op: "check"});
  mark.onclick = () => refresh({op: "acknowledge", head});
  check.disabled = mark.hidden = true;
  refresh();
  return () => {
    disposed = true;
    clearTimeout(timer);
    inflight?.abort();
  };
}

function overview(dashboard, audit) {
  const { counts, settings, status } = dashboard;
  const stats = [
    [
      "账号总数",
      counts.users,
      `${number.format(counts.activeUsers)} 个可登录 · ${number.format(counts.disabledUsers)} 个停用 · ${number.format(counts.users - counts.activeUsers - counts.disabledUsers)} 个待设密码`,
    ],
    ["站点管理员", counts.admins, "已授予管理员角色的账号"],
    [
      "房间总数",
      counts.rooms,
      `${number.format(counts.archivedRooms)} 个已封存`,
    ],
    ["有效登录会话", counts.activeSessions, "含同一账号的多个会话"],
  ];
  return `<section class="admin-overview-status" aria-label="运行状态">
    <div><h2>运行状态</h2><p>${tag(status === "ok" ? "运行正常" : "需要检查", status === "ok" ? "good" : "warning")}</p></div>
    <div><span>开放注册</span><strong>${settings.registrationsOpen ? "已开启" : "已暂停"}</strong></div>
    <div><span>有效 AI 接入租约</span><strong>${number.format(counts.activeLeases)}</strong></div>
    ${button("前往设置 ↗", 'data-section="settings"')}
  </section>
  ${dashboard.canCheckUpdates === true ? '<section class="admin-surface admin-version" aria-label="部署更新" data-software-update hidden></section>' : ""}
  <dl class="admin-metrics" aria-label="站点统计">${stats
    .map(
      ([label, value, sub]) =>
        `<div><dt>${label}</dt><dd>${number.format(value)}<small>${sub}</small></dd></div>`,
    )
    .join("")}</dl>
  <section class="admin-surface" aria-labelledby="recent-audit"><div class="admin-section-head"><h2 id="recent-audit">近期操作</h2>${button("查看审计日志 ↗", 'data-section="audit"')}</div>
    ${auditTable(audit.items.slice(0, 5))}
  </section>`;
}

function select(name, label, current, options) {
  return `<label>${label}<select name="${name}">${options
    .map(
      ([value, caption]) =>
        `<option value="${value}" ${value === current ? "selected" : ""}>${caption}</option>`,
    )
    .join("")}</select></label>`;
}

function searchForm(section, filters) {
  const users = section === "users";
  const label = users ? "搜索账号" : "搜索房间";
  const statusOptions = users
    ? [
        ["all", "全部状态"],
        ["active", "已启用"],
        ["disabled", "已停用"],
        ["reset", "待重置密码"],
      ]
    : [
        ["all", "全部状态"],
        ["active", "开放"],
        ["archived", "已封存"],
      ];
  return `<form class="admin-filters" data-filters role="search">
    <label>${label}<input name="q" type="search" value="${html(filters.q)}" maxlength="100" placeholder="${users ? "账号名称" : "房间名称"}"></label>
    ${select("status", "状态", filters.status, statusOptions)}
    ${
      users
        ? select("role", "站点角色", filters.role, [
            ["all", "全部角色"],
            ["member", "成员"],
            ["admin", "站点管理员"],
          ])
        : ""
    }
    <button class="admin-button admin-primary" type="submit">搜索</button>
  </form>`;
}

function pagination({ page, pageSize, total }) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  return `<footer class="admin-pagination"><span>${number.format(total)} 条记录 · 第 ${page} / ${pages} 页</span><div>
    ${button("上一页", `data-page="${page - 1}" ${page <= 1 ? "disabled" : ""}`)}
    ${button("下一页", `data-page="${page + 1}" ${page >= pages ? "disabled" : ""}`)}
  </div></footer>`;
}

function usersTable(items) {
  return table(
    ["账号", "站点角色", "账号状态", "操作"],
    items.map((user, index) => [
      `<strong>${html(user.name)}</strong><span class="admin-subline">${html(user.id)}</span>`,
      html(profile(user)),
      tag(
        userStatus(user),
        user.disabled || user.resetRequired ? "warning" : "good",
      ),
      button(
        "管理",
        `data-item="${index}" aria-label="管理账号 ${html(user.name)}"`,
      ),
    ]),
    "没有符合条件的账号。",
  );
}

function roomsTable(items) {
  return table(
    ["房间", "房主", "状态", "成员", "更新时间", "操作"],
    items.map((room, index) => [
      `<strong>${html(room.name || "未命名房间")}</strong><span class="admin-subline">${room.type === "lounge" ? "团友闲聊" : "故事房间"} · ${html(room.id)}</span>`,
      html(room.ownerName || "—"),
      tag(roomStatus(room), room.archived ? "warning" : "good"),
      html(Array.isArray(room.seats) ? room.seats.length : (room.seats ?? "—")),
      html(date(room.updated)),
      button(
        room.siteArchived ? "解封" : "封存",
        `data-item="${index}" aria-label="${room.siteArchived ? "解封" : "封存"}房间 ${html(room.name)}"`,
      ),
    ]),
    "没有符合条件的房间。",
  );
}

const noticeNames = { site: "本站公告", project: "幕间项目公告" };

function noticePanel({ canPublishProject, items }, confirmAction) {
  const official = canPublishProject === true;
  const form = el("form", { class: "admin-surface admin-notice-form", "data-notice-form": true });
  const scope = official ? el("select", { name: "scope" },
    el("option", { value: "site" }, noticeNames.site),
    el("option", { value: "project" }, noticeNames.project),
  ) : null;
  const title = el("input", { name: "title", required: true, placeholder: "最多 80 字" });
  const body = el("textarea", { name: "body", required: true, rows: 6, placeholder: "仅支持纯文本，最多 4000 字" });
  const expiry = el("input", { name: "expiresAt", type: "datetime-local" });
  const audience = el("p", { role: "status" });
  const submit = el("button", { type: "submit", class: "admin-button admin-primary" });
  function updateScope() {
    const project = scope?.value === "project";
    audience.textContent = project
      ? "所有保留内置订阅的站点都会同步，公告对各站的成员和访客公开。"
      : "仅本站的成员和访客可见。";
    audience.classList.toggle("admin-tone-warning", project);
    submit.textContent = "发布" + noticeNames[project ? "project" : "site"];
  }
  scope?.addEventListener("change", updateScope);
  updateScope();
  form.append(
    el("div", { class: "admin-section-head" }, el("h2", null, official ? "新建公告" : "新建本站公告")),
    ...(scope ? [el("label", null, "发布范围", scope)] : []),
    audience, el("label", null, "标题", title), el("label", null, "正文", body),
    el("label", null, "失效时间（本地时间，留空长期展示）", expiry), submit,
  );
  form.oninput = (event) => event.target.setCustomValidity("");
  form.onsubmit = (event) => {
    event.preventDefault();
    for (const [input, limit] of [[title, 80], [body, 4000]]) {
      const length = Array.from(input.value.trim()).length;
      if (!length || length > limit) {
        input.setCustomValidity("请填写 1 至 " + limit + " 字。");
        input.reportValidity();
        return;
      }
    }
    const expiresAt = expiry.value ? new Date(expiry.value).getTime() / 1000 : 0;
    if (expiry.value && !(expiresAt > Date.now() / 1000)) {
      expiry.setCustomValidity("请选择未来的时间。");
      expiry.reportValidity();
      return;
    }
    const preview = el("div", { class: "admin-notice-preview" },
      el("strong", null, title.value.trim()), el("p", null, body.value.trim()),
      el("small", null, expiresAt ? date(expiresAt) + " 失效" : "长期展示"),
    );
    confirmAction({
      label: submit.textContent, note: audience.textContent, preview,
      path: "/api/admin/notices",
      body: { op: "publish", scope: scope?.value || "site", title: title.value.trim(),
        body: body.value.trim(), expiresAt, requestId: uid("notice") },
    });
  };

  const history = el("section", { class: "admin-surface admin-notice-history" },
    el("div", { class: "admin-section-head" }, el("h2", null, "发布记录")));
  for (const item of items) {
    if (item.scope !== "site" && !(official && item.scope === "project")) continue;
    const expired = item.expiresAt && item.expiresAt <= Date.now() / 1000;
    const state = item.revokedAt ? "已撤下" : expired ? "已失效" : "展示中";
    const row = el("article", null,
      el("div", { class: "admin-notice-meta" }, noticeNames[item.scope],
        el("span", { class: "admin-tag" + (state === "展示中" ? " admin-tone-good" : "") }, state)),
      el("details", null, el("summary", null, item.title), el("p", null, item.body)),
      el("small", null, date(item.createdAt) + " 发布",
        item.revokedAt ? " · " + date(item.revokedAt) + " 撤下" :
          item.expiresAt ? " · " + date(item.expiresAt) + " 失效" : " · 长期展示"),
    );
    if (!expired && !item.revokedAt) {
      const revoke = el("button", { class: "admin-button", type: "button",
        "data-notice-revoke": item.id, "aria-label": "撤下公告 " + item.title }, "撤下");
      revoke.onclick = () => confirmAction({
        label: "撤下" + noticeNames[item.scope],
        note: item.scope === "project" ? "所有自建站同步后都将停止展示这条公告。" : "本站将停止展示这条公告。",
        path: "/api/admin/notices",
        body: { op: "revoke", scope: item.scope, id: item.id, requestId: uid("notice") },
      }, item.title);
      row.append(revoke);
    }
    history.append(row);
  }
  if (!history.querySelector("article")) history.append(el("p", { class: "admin-empty" }, "暂无发布记录。"));
  return el("div", { class: "admin-notices" }, form, history);
}

function settingsForm(settings) {
  return `<form class="admin-surface admin-settings" data-settings>
    <label>站点名称<input name="siteName" value="${html(settings.siteName)}" maxlength="60" required aria-describedby="admin-site-note"></label>
    <p id="admin-site-note">显示在登录页、大厅与浏览器标题中。</p>
    <div class="admin-setting-toggle">
      <label><input name="registrationsOpen" type="checkbox" ${settings.registrationsOpen ? "checked" : ""}>允许新用户注册</label>
      <p>暂停注册后，已有账号仍可登录。</p>
    </div>
    <button class="admin-button admin-primary" type="submit">保存设置</button>
  </form>`;
}

function userActions(user, self) {
  const path = `/api/admin/users/${encodeURIComponent(user.id)}`;
  const isAdmin = user.siteRole === "admin";
  return [
    {
      label: isAdmin ? "撤销站点管理员" : "授予站点管理员",
      note: isAdmin
        ? "账号将失去站点管理权限，现有登录会话会被终止。"
        : "账号将能管理站点设置、房间及其他账号，现有登录会话会被终止。",
      path,
      body: { siteRole: isAdmin ? "member" : "admin" },
      blocked:
        !isAdmin && user.disabled
          ? "请先启用此账号。"
          : !isAdmin && user.resetRequired
            ? "此账号需先完成密码设置。"
            : "",
    },
    {
      label: user.disabled ? "启用账号" : "停用账号",
      note: user.disabled
        ? user.resetRequired
          ? "启用后需签发新的密码凭证，完成密码设置后才可登录。"
          : "此账号将可以重新登录。"
        : self
          ? "当前账号会被停用，你的所有会话都会立即结束。"
          : "此账号将无法登录，现有会话会被终止。",
      path,
      body: { disabled: !user.disabled },
    },
    {
      label: "终止网页登录",
      note: "该账号在所有设备上的网页登录会话会被终止。用户需要重新登录。",
      path: `${path}/sessions`,
      body: {},
    },
    {
      label: "签发密码重置凭证",
      note: "该账号原有密码和会话将立即失效。请私下把一次性凭证交给账号本人。",
      path: `${path}/password`,
      body: {},
      reset: true,
      blocked: user.localPasswordOnly
        ? "此账号的密码由本机操作员管理。"
        : user.disabled
          ? "请先启用此账号。"
          : "",
    },
  ];
}

export function mountAdmin(
  root,
  { user, settings, onDenied, onUnavailable },
) {
  const lifetime = new AbortController();
  const { signal } = lifetime;
  const filters = {
    users: { q: "", status: "all", role: "all" },
    rooms: { q: "", status: "all" },
  };
  let section = "overview";
  let listPage = 1;
  let loadVersion = 0;
  let validation;
  let stopUpdates;
  let mutating = false;

  const toolbar = `<header class="admin-toolbar">
        <a href="/">返回大厅</a>
        <span class="admin-identity">${html(user.name)} <span>站点管理员</span></span>
      </header>`;
  root.innerHTML = `<div class="admin-shell">
    <a href="#admin-main" class="admin-skip">跳转到后台内容</a>
    <div class="admin-rail">
      <div class="admin-brand"></div>
      <nav aria-label="管理后台">${Object.entries(sections)
        .map(
          ([key, [label]]) =>
            `<button type="button" data-section="${key}">${label}</button>`,
        )
        .join("")}</nav>
      ${toolbar}
    </div>
    <div class="admin-viewport">
      <main id="admin-main" tabindex="-1">
        <div class="admin-page-heading"><div><span class="admin-site" data-site-name>${html(settings.siteName)}</span><h1>站点管理</h1><p data-section-description></p></div>
          ${button("刷新", "data-refresh")}
        </div>
        <p class="admin-message" role="status" aria-atomic="true" data-status></p>
        <p class="admin-message admin-error" role="alert" data-error></p>
        <div data-content aria-busy="true"></div>
      </main>
    </div>
    <dialog class="admin-dialog" aria-labelledby="admin-dialog-title"></dialog>
  </div>`;

  const find = (selector) => root.querySelector(selector);
  find(".admin-brand").append(brand("/"));
  find(".admin-toolbar a").prepend(glyph("back"));
  find("[data-refresh]").prepend(glyph("restart", 17));
  const icons = { overview: "grid", users: "group", rooms: "die", notices: "bubble", settings: "tune", audit: "book" };
  for (const tab of root.querySelectorAll(".admin-rail [data-section]")) {
    tab.prepend(glyph(icons[tab.dataset.section]));
  }
  const content = find("[data-content]");
  const dialog = find(".admin-dialog");
  const status = find("[data-status]");
  const errorMessage = find("[data-error]");
  const request = (path, body, requestSignal = signal) =>
    requestJson(path, {
      signal: requestSignal,
      cache: "no-store",
      ...(body === undefined
        ? {}
        : { method: "POST", body }),
    });

  const hasOpenTokenModal = () =>
    Boolean(dialog.open && dialog.dataset.tokenModal === "1");

  function validateSession() {
    if (signal.aborted) return Promise.resolve(false);
    if (!validation) {
      validation = request("/api/me")
        .then(({ user: current }) => {
          if (signal.aborted) return false;
          if (current?.isAdmin === true && current.id === user.id) return true;
          onDenied();
          return false;
        })
        .catch((error) => {
          if (signal.aborted) return false;
          if (error.status === 401 || error.status === 403) onDenied();
          else if (hasOpenTokenModal()) {
            errorMessage.textContent =
              "网络连接暂时中断，请先保存当前一次性重置凭证。";
          } else onUnavailable();
          return false;
        })
        .finally(() => {
          validation = null;
        });
    }
    return validation;
  }

  async function showError(error, element = errorMessage) {
    if (signal.aborted) return;
    if (error.status === 401) {
      onDenied();
      return;
    }
    if (error.status === 403 && !(await validateSession())) return;
    if (!signal.aborted)
      element.textContent = error.message || "请求失败，请重试。";
  }

  function setSection(next) {
    if (!Object.hasOwn(sections, next)) return;
    section = next;
    listPage = 1;
    status.textContent = "";
    errorMessage.textContent = "";
    find("#admin-main").focus();
    load();
  }

  async function load() {
    stopUpdates?.();
    stopUpdates = undefined;
    const current = ++loadVersion;
    const [label, description] = sections[section];
    find("[data-section-description]").textContent = description;
    find("h1").textContent = section === "overview" ? "站点管理" : label;
    document.title = `${section === "overview" ? "站点管理" : label} · ${settings.siteName}`;
    for (const tab of root.querySelectorAll(".admin-rail [data-section]")) {
      if (tab.dataset.section === section)
        tab.setAttribute("aria-current", "page");
      else tab.removeAttribute("aria-current");
    }
    errorMessage.textContent = "";
    content.setAttribute("aria-busy", "true");
    content.innerHTML = '<p class="admin-empty">正在载入…</p>';
    try {
      let details;
      let markup;
      if (section === "overview") {
        const [dashboard, audit] = await Promise.all([
          request("/api/admin/dashboard"),
          request("/api/admin/audit"),
        ]);
        markup = overview(dashboard, audit);
      } else if (section === "notices") {
        details = await request("/api/admin/notices");
        if (signal.aborted || current !== loadVersion) return;
        content.replaceChildren(noticePanel(details, confirmAction));
        return;
      } else if (section === "settings") {
        details = await request("/api/admin/settings");
        markup = settingsForm(details);
      } else {
        const query = new URLSearchParams({
          page: listPage,
          ...filters[section],
        });
        details = await request(`/api/admin/${section}?${query}`);
        if (signal.aborted || current !== loadVersion) return;
        const lastPage = Math.max(
          1,
          Math.ceil(details.total / details.pageSize),
        );
        if (listPage > lastPage) {
          listPage = lastPage;
          void load();
          return;
        }
        const list =
          section === "users"
            ? usersTable
            : section === "rooms"
              ? roomsTable
              : auditTable;
        markup = `<section class="admin-surface">${section === "users" ? `<div class="admin-section-head"><h2>账号列表</h2><button class="admin-button admin-primary" type="button" data-new-user>新建成员</button></div>` : ""}
          ${filters[section] ? searchForm(section, filters[section]) : ""}
          ${list(details.items)}${pagination(details)}</section>`;
      }
      if (signal.aborted || current !== loadVersion) return;
      content.innerHTML = markup;
      if (section === "overview") {
        const version = content.querySelector("[data-software-update]");
        if (version) stopUpdates = watchUpdates(version, request, user.id, onDenied);
        const icons = ["group", "key", "die", "clock"];
        content.querySelectorAll(".admin-metrics dt").forEach((label, index) => {
          label.prepend(glyph(icons[index]));
        });
      }
      wireContent(details);
    } catch (error) {
      if (signal.aborted || current !== loadVersion) return;
      content.replaceChildren();
      await showError(error);
    } finally {
      if (!signal.aborted && current === loadVersion)
        content.setAttribute("aria-busy", "false");
    }
  }

  function wireContent(details) {
    const search = find("[data-filters]");
    if (search)
      search.onsubmit = (event) => {
        event.preventDefault();
        const values = Object.fromEntries(new FormData(search));
        filters[section] = { ...values, q: values.q.trim() };
        listPage = 1;
        status.textContent = "";
        load();
      };
    for (const control of content.querySelectorAll("[data-item]")) {
      control.onclick = () => {
        const item = details.items[Number(control.dataset.item)];
        if (section === "users") openUser(item);
        else openRoom(item);
      };
    }
    const form = find("[data-settings]");
    if (form)
      form.onsubmit = (event) => {
        event.preventDefault();
        const body = {
          siteName: form.elements.siteName.value.trim(),
          registrationsOpen: form.elements.registrationsOpen.checked,
        };
        if (!body.siteName) {
          errorMessage.textContent = "请输入站点名称。";
          form.elements.siteName.focus();
          return;
        }
        if (
          body.siteName === details.siteName &&
          body.registrationsOpen === details.registrationsOpen
        ) {
          status.textContent = "设置没有变化。";
          return;
        }
        confirmAction({
          label: "保存设置",
          note: `站点将显示为「${body.siteName}」。新账号注册将${body.registrationsOpen ? "开放" : "暂停"}。`,
          path: "/api/admin/settings",
          body,
        });
      };
  }

  function openDialog(title, body) {
    delete dialog.dataset.tokenModal;
    dialog.innerHTML = `<h2 id="admin-dialog-title">${html(title)}</h2>${body}
      <p role="alert" class="admin-message admin-error" data-dialog-error></p>`;
    if (!dialog.open) dialog.showModal();
    dialog.querySelector("[data-dismiss]")?.focus();
  }

  function openUser(target) {
    const self = target.id === user.id;
    const options = userActions(target, self);
    openDialog(
      `管理账号 · ${target.name}`,
      `
      <p>${html(profile(target))} · ${html(userStatus(target))}</p>
      <div class="admin-dialog-options">${options
        .map(
          (option, index) =>
            `<div>${button(option.label, `data-choice="${index}" ${option.blocked ? "disabled" : ""}`)}${option.blocked ? `<small>${html(option.blocked)}</small>` : ""}</div>`,
        )
        .join("")}</div>
      <div class="admin-delete-account">
        <p>${self ? "后台不能删除当前登录的账号。" : "删除是不可逆操作，请先查看影响范围。"}</p>
        <button type="button" class="admin-button admin-danger" data-delete-account ${self ? "disabled" : ""}>删除账号</button>
      </div>
      <div class="admin-dialog-buttons">${button("关闭", "data-dismiss")}</div>`,
    );
    if (!self)
      dialog.querySelector("[data-delete-account]").onclick = () => previewDeletion(target);
    for (const control of dialog.querySelectorAll("[data-choice]")) {
      control.onclick = () =>
        confirmAction(
          options[Number(control.dataset.choice)],
          target.name,
          () => openUser(target),
        );
    }
  }

  const userAdminPath = (target) => `/api/admin/users/${encodeURIComponent(target.id)}`;

  async function previewDeletion(target, notice = "") {
    if (mutating || signal.aborted || target.id === user.id) return;
    const path = `${userAdminPath(target)}/delete`;
    openDialog(
      "删除账号",
      `<p role="status" data-delete-loading>正在核对「${html(target.name)}」的删除影响…</p>
      <div class="admin-dialog-buttons">${button("取消", "data-dismiss")}</div>`,
    );
    const pending = dialog.querySelector("[data-delete-loading]");
    try {
      const preview = await request(path);
      if (signal.aborted || !dialog.open || !pending.isConnected) return;
      if (preview.user.id !== target.id || preview.user.id === user.id)
        throw new Error("预览对象已变化。");
      showDeletion(preview, notice);
    } catch (error) {
      if (signal.aborted || !dialog.open || !pending.isConnected) return;
      pending.textContent = "无法读取删除预览。请关闭窗口后重新预览。";
      await showError(error, dialog.querySelector("[data-dialog-error]"));
    }
  }

  function showDeletion(preview, notice) {
    const target = preview.user;
    const blocked =
      preview.blockers.length || preview.rooms.some((room) => room.blockers.length);
    openDialog(
      "删除账号",
      `${notice ? `<p class="admin-message" role="status">${html(notice)}</p>` : ""}
      ${deletionImpact(preview)}
      ${blocked
        ? `<p>请先处理上方限制，再重新预览。</p>
          <div class="admin-dialog-buttons">${button("关闭", "data-dismiss")}</div>`
        : `<form data-delete-confirm>
          <label>输入账号名「${html(target.name)}」确认
            <input name="confirmName" autocomplete="off" spellcheck="false" required>
          </label>
          <div class="admin-dialog-buttons">${button("取消", "data-dismiss")}
            <button type="submit" class="admin-button admin-danger" disabled>确认删除账号</button>
          </div>
        </form>`}`,
    );
    dialog.scrollTop = 0;
    for (const control of dialog.querySelectorAll("[data-transfer-room]"))
      control.onclick = () =>
        chooseSuccessor(preview, preview.rooms[Number(control.dataset.transferRoom)]);
    if (blocked) return;
    const form = dialog.querySelector("[data-delete-confirm]");
    const input = form.elements.confirmName;
    const submit = form.querySelector('[type="submit"]');
    input.oninput = (event) => {
      submit.disabled = event.isComposing || input.value !== target.name;
    };
    input.addEventListener("compositionend", () => {
      submit.disabled = input.value !== target.name;
    });
    form.onsubmit = (event) => {
      event.preventDefault();
      if (submit.disabled || input.value !== target.name) return;
      finishDeletionAction(
        `${userAdminPath(target)}/delete`,
        { confirmName: input.value, impact: preview.impact },
        "删除账号",
        (result) => {
          if (!result.deleted || result.user.id !== target.id)
            throw new Error("未能核对删除结果。");
          status.textContent = `已删除账号「${result.user.name}」。${deletionCounts(result.counts)}`;
          dialog.close();
          load();
        },
      );
    };
  }

  function chooseSuccessor(preview, room) {
    if (mutating || !room.owner || !room.successors.length) return;
    openDialog(
      "交接房主",
      `<p class="admin-dialog-object">房间 ${html(room.name)} · ${html(room.id)}</p>
      <p>选择现有的真人主持接任房主。</p>
      <form><label>新房主<select name="successor" required>
        <option value="">请选择</option>
        ${room.successors.map((candidate) => `<option value="${html(candidate.id)}">${html(candidate.name)} · ${html(candidate.id)}</option>`).join("")}
      </select></label>
      <div class="admin-dialog-buttons">
        ${button("返回", "data-back")}
        <button type="submit" class="admin-button admin-primary">继续</button>
      </div></form>`,
    );
    dialog.querySelector("[data-back]").onclick = () => showDeletion(preview);
    const form = dialog.querySelector("form");
    form.elements.successor.focus();
    form.onsubmit = (event) => {
      event.preventDefault();
      const successor = room.successors.find((candidate) => candidate.id === form.elements.successor.value);
      if (successor) confirmRoomTransfer(preview, room, successor);
    };
  }

  function confirmRoomTransfer(preview, room, successor) {
    openDialog(
      "确认交接房主",
      `<p class="admin-dialog-object">房间 ${html(room.name)} · ${html(room.id)}</p>
      <p>房主由「${html(preview.user.name)}」交接给「${html(successor.name)}」（${html(successor.id)}）。交接完成后会重新预览删除影响，删除账号仍需单独确认。</p>
      <div class="admin-dialog-buttons">
        ${button("取消", "data-back")}
        <button type="button" class="admin-button admin-primary" data-confirm-transfer>确认交接房主</button>
      </div>`,
    );
    const back = dialog.querySelector("[data-back]");
    back.onclick = () => showDeletion(preview);
    back.focus();
    dialog.querySelector("[data-confirm-transfer]").onclick = () =>
      finishDeletionAction(
        `${userAdminPath(preview.user)}/transfer-room`,
        { roomId: room.id, successorId: successor.id, impact: preview.impact },
        "交接房主",
        (result) => {
          if (!result.transferred) throw new Error("未能确认交接结果。");
          previewDeletion(preview.user, `房间「${room.name}」已交接给「${successor.name}」。`);
        },
      );
  }

  async function finishDeletionAction(path, body, title, onSuccess) {
    if (mutating || signal.aborted || !dialog.open) return;
    mutating = true;
    const controls = dialog.querySelectorAll("button, input");
    controls.forEach((control) => (control.disabled = true));
    const errors = dialog.querySelector("[data-dialog-error]");
    try {
      const result = await request(path, body);
      if (signal.aborted || !dialog.open || !errors.isConnected) return;
      mutating = false;
      onSuccess(result);
    } catch (error) {
      if (signal.aborted || !dialog.open || !errors.isConnected) return;
      openDialog(
        title,
        `<p>请关闭窗口后重新预览，核对当前影响范围和操作结果。</p>
        <div class="admin-dialog-buttons">${button("关闭", "data-dismiss")}</div>`,
      );
      await showError(error, dialog.querySelector("[data-dialog-error]"));
    } finally {
      mutating = false;
    }
  }

  function inviteMember(previous = "") {
    openDialog(
      "新建成员",
      `<p>创建成员账号后，将生成一份一次性凭证，由本人设置初始密码。</p>
      <form><label>成员名字<input name="name" value="${html(previous)}" autocomplete="off" maxlength="48" required></label>
      <div class="admin-dialog-buttons">${button("取消", "data-dismiss")}<button type="submit" class="admin-button admin-primary">继续</button></div></form>`,
    );
    const form = dialog.querySelector("form");
    form.elements.name.focus();
    form.onsubmit = (event) => {
      event.preventDefault();
      const name = form.elements.name.value.trim();
      if (!name) {
        dialog.querySelector("[data-dialog-error]").textContent =
          "请输入成员名字。";
        form.elements.name.focus();
        return;
      }
      confirmAction(
        {
          label: "新建成员",
          note: "新账号会等待本人设置密码，并拥有普通成员权限。",
          path: "/api/admin/users",
          body: { name },
          reset: true,
        },
        name,
        () => inviteMember(name),
      );
    };
  }

  function openRoom(room) {
    const restore = room.siteArchived;
    confirmAction(
      {
        label: restore ? "解除站点封存" : "站点封存房间",
        note: restore
          ? "解除站点施加的封存。若房间已由主持人结团，原结团状态仍然有效。"
          : "房间会进入封存状态，成员可访问已有记录。",
        path: `/api/admin/rooms/${encodeURIComponent(room.id)}`,
        body: { archived: !restore },
      },
      room.name,
    );
  }

  function revealToken(result, target) {
    openDialog(
      "一次性重置凭证",
      `
      <p>请将凭证私下交给「${html(target)}」。请对方在大厅登录页选择「使用重置凭证」并设置新密码。</p>
      <p>有效期至 ${html(date(result.expiresAt))}。关闭此窗口后，本站不再显示这份凭证。</p>
      <label>重置凭证<input type="text" value="${html(result.resetToken)}" readonly autocomplete="off" spellcheck="false" data-token></label>
      <p class="admin-message" role="status" data-copy-status></p>
      <div class="admin-dialog-buttons">${button("关闭", "data-dismiss")}<button type="button" class="admin-button admin-primary" data-copy>复制凭证</button></div>`,
    );
    dialog.dataset.tokenModal = "1";
    dialog.querySelector("[data-copy]").onclick = async () => {
      const token = dialog.querySelector("[data-token]");
      const copyStatus = dialog.querySelector("[data-copy-status]");
      try {
        await navigator.clipboard.writeText(token.value);
        copyStatus.textContent = "已复制，请私下转交。";
      } catch {
        token.focus();
        token.select();
        copyStatus.textContent = "请手动复制已选中的凭证。";
      }
    };
  }

  function confirmAction(action, target, back) {
    const body = action.reset
      ? { ...action.body, requestId: uid("admin") }
      : action.body;
    openDialog(
      action.label,
      `${target ? `<p class="admin-dialog-object">对象 · ${html(target)}</p>` : ""}
      <p>${html(action.note)}</p><div class="admin-dialog-buttons">
        ${button(back ? "返回" : "取消", back ? "data-back" : "data-dismiss")}
        <button type="button" class="admin-button admin-primary" data-confirm>确认${html(action.label)}</button>
      </div>`,
    );
    if (action.preview) dialog.querySelector(".admin-dialog-buttons").before(action.preview);
    if (back) dialog.querySelector("[data-back]").onclick = back;
    dialog.querySelector("[data-back], [data-dismiss]").focus();
    dialog.querySelector("[data-confirm]").onclick = async () => {
      if (mutating) return;
      mutating = true;
      const controls = [...dialog.querySelectorAll("button")];
      const feedback = dialog.querySelector("[data-dialog-error]");
      controls.forEach((control) => {
        control.disabled = true;
      });
      feedback.textContent = "";
      try {
        const result = await request(action.path, body);
        if (signal.aborted) return;
        if (action.path === "/api/admin/settings") {
          settings = result;
          find("[data-site-name]").textContent = result.siteName;
        }
        if (!(await validateSession())) return;
        status.textContent = action.body.siteRole
          ? "站点权限已更新。"
          : action.path.endsWith("/sessions")
            ? `已终止 ${number.format(result.revoked)} 个登录会话。`
            : `${action.label}成功。`;
        if (action.reset) revealToken(result, target);
        else dialog.close();
        load();
      } catch (error) {
        await showError(error, feedback);
      } finally {
        mutating = false;
        controls.forEach((control) => {
          control.disabled = false;
        });
      }
    };
  }

  dialog.addEventListener("cancel", (event) => {
    if (mutating) event.preventDefault();
  });
  dialog.addEventListener("close", () => {
    delete dialog.dataset.tokenModal;
    if (!dialog.open) dialog.replaceChildren();
  });
  const shell = find(".admin-shell");
  shell.addEventListener("click", (event) => {
    const control = event.target.closest("button");
    if (!control) return;
    if (control.hasAttribute("data-dismiss")) dialog.close();
    if (control.hasAttribute("data-new-user")) inviteMember();
    if (control.dataset.section) setSection(control.dataset.section);
    if (control.dataset.page) {
      listPage = Number(control.dataset.page);
      status.textContent = "";
      load();
    }
    if (control.hasAttribute("data-refresh")) {
      status.textContent = "";
      load();
    }
  });
  const validationTimer = setInterval(validateSession, 10000);
  load();

  return {
    validateSession,
    hasOpenTokenModal,
    destroy() {
      stopUpdates?.();
      lifetime.abort();
      clearInterval(validationTimer);
      if (dialog.open) dialog.close();
      root.replaceChildren();
    },
  };
}
