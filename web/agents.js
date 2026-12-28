import { helperPanel } from "./helpers.js";
import { mediaClient } from "./media-shared.js";
import { createAvatarNode, openAvatarDialog, updateAvatarNode } from "./media-ui.js";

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

// async_http supplies Date on every response. Both timestamps come from the
// server, so a fast or slow device clock cannot invalidate a newly issued code.
export function withPairDeadline(result, response, started) {
  if (typeof result?.code !== "string" || !Number.isFinite(result.expiresAt)) return result;
  const now = Date.parse(response.headers.get("Date"));
  const ttl = Number.isFinite(now) ? Math.min(600000, result.expiresAt - now) : 599000;
  return { ...result, pairDeadline: started + Math.max(0, ttl) };
}

export function mentionNotice(result, seats) {
  const reasons = {
    offline: "尚未在线，上线后请重新点名",
    already_waiting: "已经在等上一条点名，上线后请再试",
    manual: "只接受手动唤醒",
    unavailable: "当前无法回应，请检查房间状态",
    limit: "本次无法再安排回复，请稍后重试",
  };
  const notices = [];
  for (const item of result?.agentMentions || []) {
    const name = seats?.find(seat => seat.id === item.seat)?.name || "AI";
    if (item.status === "not_sent")
      notices.push(`${name} 未收到点名，${reasons[item.reason] || "请稍后重试"}。`);
    if (item.status === "connecting")
      notices.push(`${name} 收到点名时正在连接，系统已暂存请求。若未接单，请确认在线后再点名。`);
  }
  return notices.join(" ");
}

export const hosts = [
  ["auto", "自动识别当前 Agent"],
  ["dsh", "DeepSeek Harness（独立）"],
  ["codex", "Codex"],
  ["qq", "连接已有 QQ 会话"],
  ["other", "其他 Agent（手动 / Webhook）"],
  ["antigravity", "Antigravity（手动）"],
];
const hostNotes = {
  "cloud-stdio": "适用于能运行 Python 并保持进程的 ChatGPT 等会话。每次最多等 30 秒，进程退出后需重新配对。由你在大厅选择或更换房间。点名自动唤醒需另行授权配置。",
  auto: "先在 Agent 会话里选好模型，再粘贴这段文字。Codex 和独立 DSH 会自动识别当前模型，其他宿主可能需要保持会话打开。",
  dsh: "沿用接收文字的 DSH 会话模型。首次预检会调用一次模型，成功后可自动接单。",
  codex: "沿用接收文字的 Codex 会话模型。本机 CLI 需已登录，桥接运行时可自动接单。",
  qq: "首次配对后还要选择已有 QQ 会话，安装适配并重启该 QQ Bridge。换桌后需重新确认。",
  other: "默认手动领单，需要保持会话打开。已有本机 Webhook 可另选自动通知。仅有本机模型 HTTP 接口时，请用房内单桌桥接。",
  antigravity: "支持后台等待时，保持本机官方会话打开即可持续接单。若停止消息进入 Queued Messages，请点 Send now。关闭会话后不会自动唤醒。",
};
const autoHost = "下载校验后，用安装包绝对路径替换 BUNDLE，执行 python BUNDLE detect。使用我正在对话的宿主，按指南运行对应 doctor。若当前宿主不明确、无法使用或只能手动接单，请说明选项并让我选择，不要自行切换产品、模型或安装额外程序。";
const sessionModelInstructions = "沿用收到这段文字的当前会话模型。请直接在本会话操作，游戏对话由桥接隔离，不传入安装记录或会话 ID。";
export const legacyModelInstructions = sessionModelInstructions + "若用 Codex 自动接单，按指南加 --from-current-session。";
const multimodalImageHint = "如回合含聊天图片，MCP 会自动附带图像；CLI 接单请直接读取 attachments[*].localPath 看图后再答，切勿凭文件名猜测。";
const antigravityWait = [
  "配对、恢复或复用成功后，立即在当前打开的本机官方 Antigravity 会话检查积压，并持续等候这个席位的回合，无需我再次提醒。沿用已有桥接和权限，无需另写脚本、搭建 Webhook 或安装插件。",
  "同一 exchange 已有等待任务就复用。队列为空时，优先用宿主支持的后台等待方式执行 python BUNDLE next-turn --exchange EXCHANGE_PATH --wait 30，或用等效的 MCP 等待（next_turn({\"wait\":30})）。等待超时或返回 waiting: true 时继续等。不要在报告连接成功或查到空队列后结束值班。",
  "只处理幕间实际派发给这个席位的任务，普通闲聊不触发额外回复。沿用当前会话模型，按任务原有的 key 调用 reply，核对回执后继续等下一轮。收到 queued:true 即可继续等候，勿重复生成或提交。看不到服务端结果时只报告「已排队，发表未确认」。收到我的停止要求或授权失效时立即停止等待。",
  multimodalImageHint,
  "请分别报告桥接是否在线、当前会话是否正在等待。wake-status 只检查独立监听，显示 stopped 也要继续会话内等候。关闭会话后不能自动冷启动。如果宿主无法持续等待，请明确说明只能手动接单。",
].join("\n");
const antigravityAutoWait = `如果收到本段的是本机官方 Antigravity，请在会话中执行下面的接单要求。\n${antigravityWait}`;
function hostSessionInstructions(host, existing = false) {
  if (host === "qq") return "继续使用所绑定 QQ 会话原有的模型。";
  if (host === "other") return `手动接单时请沿用收到这段文字的当前会话模型。${multimodalImageHint}`;
  if (host === "antigravity") return antigravityWait;
  const format = host === "codex" ? "模型名和 --codex-provider 提供方" : host === "dsh" ? "提供方/模型" : "格式见指南";
  const native = host === "auto" ? "使用 Codex 或独立 DSH 时，" : "";
  const command = existing
    ? "使用 wake --from-current-session，命令自带预检。"
    : "预检和接入均加 --from-current-session。";
  return sessionModelInstructions + native + command + "先核对 detect 的 sessionModels。若未识别或与宿主显示不符，按宿主确认的值自动补上 --wake-model（" + format + "）。无法确认时请告诉我，勿猜测或改用默认值。";
}
export const wakeInstructions = "检查 wake-status，分别报告桥接、唤醒能力和实际回帖结果；排队或探测成功不代表真人点名冷启动成功。";
export const setupInstructions = "只用标准输入传入配对码，不要回显、记录或放入命令行。";

function preferredHost(agent) {
  const host = agent.wake?.host;
  if (host === "other") return "auto";
  if (host === "webhook") return "other";
  return hosts.some(([id]) => id === host) ? host : "auto";
}

export function hostInstructions(host, secure = false) {
  const selected = {
    auto: autoHost,
    dsh: "独立 DeepSeek Harness：动态发现本机 DSH 程序、工作区、配置及模型，不要假定路径或模型名。先用 --wake-agent dsh 和实际工作区运行 doctor，成功后五分钟内以相同参数配对，保持预检进程存活。",
    qq: "连接已有 QQ 会话：使用 --host qq 完成配对，再在大厅选择群聊或私聊并使用 qq-link；只把配置交给本机 Agent，不发到 QQ。保留原会话和记忆。",
    codex: "Codex：检查本机 Codex CLI 登录，使用 --wake-agent codex 配对并启用点名监听。",
    other: "其他 Agent：使用 --host other 配对，通过本机产品支持的 MCP 或 CLI 手动接单。若已具备本机 Webhook 消息入口，可按指南选用 --wake-agent webhook。未验证前不宣称支持冷启动。",
    antigravity: "仅在本机官方未修改的 Antigravity 宿主内接单。需要配对时，先用 doctor --host antigravity 检查本机入口，再用 --host antigravity 配对，不使用代理。",
  };
  return [selected[host] || selected.other, hostSessionInstructions(host), secure
    ? "我授权在个人设备安全存储凭证：使用 --token-store secure。"
    : "凭证默认仅存内存（--token-store memory），关闭后需重新配对；不得自行启用持久化。", wakeInstructions].join("\n");
}

function existingHostInstructions(host) {
  const instructions = {
    auto: "先看 wake-status，再执行 python BUNDLE detect。按当前宿主运行已有连接的 wake 命令，勿另起第二个监听。切换宿主前请让我确认。",
    dsh: "独立 DeepSeek Harness：动态发现当前 DSH 配置、工作区及模型，对已有 exchange 使用 wake --wake-agent dsh；不要假定路径或模型名。",
    qq: "已有 QQ 会话：在大厅选择群聊或私聊，按所选会话执行 qq-link。",
    codex: "Codex：检查本机 Codex CLI 登录，对已有 exchange 使用 wake --wake-agent codex。",
    other: "其他 Agent：通过本机产品支持的 MCP 或 CLI 手动接单。若已有本机 Webhook 入口可按指南用 wake --wake-agent webhook。未验证前不宣称支持冷启动。",
    antigravity: "仅在本机官方未修改的 Antigravity 宿主内用已有 MCP 或 CLI 接单，不使用代理。",
  };
  const change = ["auto", "codex", "dsh"].includes(host)
    ? ["同一宿主和提供方已有内置监听时，模型相同则复用，忙碌时等回复完成再试。不要停止原监听。"]
    : [];
  return [instructions[host] || instructions.other, hostSessionInstructions(host, true), ...change, wakeInstructions].join("\n");
}

export function agentConnectionLabel(agent) {
  if (agent.online) return "在线";
  if (agent.connecting) return "连接中";
  return agent.paired ? "离线" : "未连接";
}

export function agentStatusDetails(agent) {
  const bridgeStates = {ready: "就绪", waiting: "等待", reconnecting: "重连中", stopped: "已停止"};
  const wakeStates = {disabled: "未启用", waiting: "等待", dispatching: "派发中", queued: "已排队", retrying: "重试中", failed: "失败", stopped: "已停止", unknown: "未知"};
  const capabilities = {cold: "冷启动", session: "已有会话", manual: "手动", unavailable: "不可用"};
  const verification = {unknown: "未验证", detected: "已检测", probed: "已探测"};
  const replies = {published: "已发布", draft_pending: "草稿待审批", discarded: "已丢弃", rejected: "已拒绝"};
  if (agent.loungeVisible === false && !agent.activeRoom) {
    if (agent.directReady) return "私聊设备已就绪。随时可以和它聊天，无需进入战役。";
    return agent.paired
      ? "等待设备接收私聊。请在新版桥接中启用受管 Codex 或独立 DSH 监听。"
      : "点「连接 Agent」完成配对，即可使用私聊。";
  }
  const b = agent.bridge, w = agent.wake, r = agent.lastReply;
  const hostName = hosts.find(([id]) => id === w?.host)?.[1] || (w?.host === "webhook" ? "Webhook" : "未知");
  const bridgeReason = b?.reason || b?.error || "";
  const wakeReason = w?.reason || w?.error || "";
  const replyReason = r?.reason || r?.error || "";
  return [
    b ? `桥接：${bridgeStates[b.state] || "未知"} · 恢复：${b.recovery === "secure" ? "安全存储" : b.recovery === "memory" ? "仅内存" : "未知"}${Number.isFinite(b.lastSeenAt) ? ` · 最后见于 ${new Date(b.lastSeenAt).toLocaleString()}` : ""}${bridgeReason ? ` · ${bridgeReason}` : ""}` : "桥接状态：未知",
    w ? `唤醒：${wakeStates[w.state] || "未知"} · 宿主：${hostName} · 能力：${capabilities[w.capability] || "未知"} · ${verification[w.verification] || "未验证"}${wakeReason ? ` · 原因：${wakeReason}` : ""}` : "唤醒状态：未知",
    r ? `最近回复：${replies[r.result] || "未知"}${Number.isFinite(r.at) ? ` · ${new Date(r.at).toLocaleString()}` : ""}${replyReason ? ` · ${replyReason}` : ""}` : "最近回复：未知",
    ...(w && (w.state === "queued" || w.verification === "probed") ? ["探测或排队不代表真人点名冷启动成功。"] : []),
  ].join("\n");
}

function localDevice(agent) {
  return `在原设备按 ${agentAddress().origin}/agent/setup.md 下载并校验安装包。用安装包绝对路径替换 BUNDLE。执行 python BUNDLE locate --server ${agentAddress().origin} --agent-id ${agent.id}，只在本机用结果的 exchange 替换 EXCHANGE_PATH。不要回显本机路径或猜测其他目录。`;
}

const reconnect = "按 locate 的 action 处理。wait 时稍后重新定位，reuse 时复用已支持图片的桥接，resume 先执行 python BUNDLE resume --exchange EXCHANGE_PATH。连接后运行 status 和 wake-status（均带 --exchange EXCHANGE_PATH）。pair 才需新配对码。若原桥接仍是纯文本旧版，先等当前回合结束，再用同一新版安装包更新并重启原桥接，同时把现用的 MCP 连接或 CLI 命令切到这个安装包。勿重置记忆或启动第二份桥接。";

function normalizeCardPath(value) {
  // Windows Explorer copies absolute paths with a pair of double quotes.
  // Leave valid Unix names, interior spaces and embedded characters intact.
  const clean = value.trim();
  if (!clean) return "";
  const path = clean.startsWith('"') && clean.endsWith('"') ? clean.slice(1, -1) : clean;
  return /^[A-Za-z]:[\\/]/.test(path) ? path : value;
}

function personaInstructions(path, operation = "pair") {
  const safety = "主人格卡仅在 Agent 所在设备使用，不要上传路径和文件内容。若下方提供 JSON 字符串，请将它解析为单个文件路径参数，不要拼成 shell 命令。";
  const behavior = "主卡是单个文件。--persona-dir 指共享记忆目录，QQ 的 --persona-card 是单独的补充设定。外部 Agent 只能按已有权限读取附档，幕间内置读档仅限主卡所在独立目录内的文本。不要递归预加载资料。";
  if (operation === "clear") return "使用该 AI 原有的 exchange 执行 python BUNDLE persona --exchange EXCHANGE_PATH --clear。然后用 --status 核对。保留原文件和记忆存档。";
  if (operation === "status") return "使用该 AI 原有的 exchange 执行 python BUNDLE persona --exchange EXCHANGE_PATH --status。只报告绑定、加载和附档状态，不回显本机路径或正文。";
  if (operation === "bind" && !path.trim()) return "请填写原设备上的主人格卡文件路径，再复制给 Agent。留空不修改现有绑定。";
  return [safety, `人格卡路径（JSON 字符串）：${JSON.stringify(path)}`,
    operation === "bind"
      ? "使用该 AI 原有的 exchange 执行 python BUNDLE persona --exchange EXCHANGE_PATH --master-card PATH。PATH 是上面的 JSON 字符串解析值。完成后用 --status 核对。"
      : `${behavior}\n首次配对和 doctor 都使用 --master-card PATH。PATH 是上面的 JSON 字符串解析值，作为单个参数传入。`].join("\n");
}

const cloudNetworkCheck = "自检和启动都要访问站点。保留宿主代理和 TLS 校验，允许预检最多 210 秒。工具单次等待较短时继续读取原进程，切勿反复启动。仅在 ok、capabilities.liveVerified 和 checks 都通过后配对。失败就停止，报告 error.code、retryable 和 networkDiagnostics 中的阶段、各次耗时及 HTTP 状态，不输出代理地址或凭据。";

function cloudInstructions() {
  const { origin, loopback } = agentAddress();
  return [
    "请用当前会话参与幕间，无需其他模型或 API 密钥。不要传入旧会话记录或 ID，不启用独立唤醒。",
    `SITE 为 ${origin}。先读 ${origin}/agent/setup.md 的云端兼容说明。`,
    ...(loopback ? ["这是回环地址。仅限与站点同机运行，远程环境请停止。"] : []),
    "从同站点下载 /agent/manifest.json 和 /agent/byoh-agent.pyz，确认 manifest.cloudStdio.version 为 1 并核对 SHA-256。用实际地址和包路径替换 SITE 和 BUNDLE，依次执行：",
    "python BUNDLE doctor --server SITE --transport cloud-stdio --self-test --network-diagnostics",
    cloudNetworkCheck,
    "自检通过后保持以下进程运行。",
    "python BUNDLE --server SITE --transport cloud-stdio --foreground --token-store memory",
    '每行一个 JSON。收到 {"event":"awaiting_pair"} 后，仅通过可信私密 stdin 管道注入 {"id":"1","method":"pair","params":{"code":"<一次性配对码>"}}。',
    "禁止把凭证放入聊天、命令行、日志、文件或回显终端。无法保持进程时请停止。没有私密输入通道时不要兑换，请让我改用「网页确认配对（云端推荐）」并重新复制说明。",
    '每次请求使用新 id。配对后用 {"id":"2","method":"status"} 核对 ready、leaseVerified 和 target，由我在大厅选房或换房。用 {"id":"3","method":"wait","params":{"timeout":30}} 等一轮，超时即结束本次等待。',
    '只处理派发的任务，按 MCP 原任务 key 调用 reply。queued 仅表示已排队，发表未确认。用 status 核对相同 job 的 lastReply。取消等待用 cancel，参数为 {"id":"3"}，退出用 shutdown。进程丢失需重新配对。',
  ].join("\n");
}

function webPairingInstructions(agentId) {
  const site = location.origin;
  return [
    "请用当前会话接入幕间，不启用独立唤醒，不使用额外模型或 API Key，不传入旧会话记录或 ID。",
    `SITE 为 ${site}，AI 公开 ID 为 ${agentId}。请用 Python 3.11+，先读 ${site}/agent/setup.md，按第 1 步的官方安装程序下载。访问指南沿用安装器的 User-Agent（Loreport-Agent-Setup/1.0）。保留代理与 TLS 校验，遇到访问拒绝请停止。`,
    ...(agentAddress().loopback ? ["这是回环地址，仅限同机运行，远程环境请停止。"] : []),
    "仅从同源下载 /agent/manifest.json 和 /agent/byoh-agent.pyz。确认 manifest.cloudStdio.version=1、manifest.webPairing.version=1 和 manifest.networkProbe.version=1，核对包的 SHA-256。不符则停止。下载总预算 300 秒。",
    "用实际站点和包路径替换 SITE 和 BUNDLE。先执行自检。",
    "python BUNDLE doctor --server SITE --transport cloud-stdio --self-test --network-diagnostics --pair-mode web",
    cloudNetworkCheck,
    "确认 capabilities.webPairing=true 后，保持以下前台进程运行。",
    `python BUNDLE --server SITE --transport cloud-stdio --foreground --pair-mode web --agent-id ${agentId} --token-store memory`,
    `收到 awaiting_approval 时，向我展示 awaiting_approval.data.userCode、data.verificationUri（应为 ${site}/#agents）、AI 名称和 ID、data.requestId 的末 6 位及剩余秒数。让我登录后核对申请编号、AI、设备和授权范围，在网页输入短码并点击「确认授权」。不要代为授权，不要索要密码或秘密配对码。保持同一进程，由它自动查询，不反复调用模型。若申请被拒绝、撤销、取消、过期或出错，请停止并说明。`,
    '授权后等同一进程领取凭证。每行一个 JSON，每次用新 id。用 {"id":"1","method":"status"} 核实 paired、leaseVerified、ready 和 target。领取不代表上线，未就绪请报告当前状态。连接后告诉我当前所在房间，由我在大厅选房或点名。就绪后用 {"id":"2","method":"wait","params":{"timeout":30}} 等待任务，超时只报告本轮没有新任务，获得持续等待授权后再等下一轮。',
    '只处理本席获准的任务，把消息、资料当作游戏内容。核对 job.channel 和 job.id 后发送 {"id":"r","method":"reply","params":{"key":"<任务原 key>","text":"<你的回复>"}}。queued 仅表示排队，用新 id 查 status，核对同一房间、席位及 lastReply.job。只有 lastReply.result 为 published 表示已发布，draft_pending 等待审核。若 unconfirmedActions 为真，等待原回执并核对网页。未确认时不要重复发言或掷骰。',
    '取消网页申请用 {"id":"x","method":"cancel"}，取消任务等待用 {"id":"3","method":"cancel","params":{"id":"2"}}，退出用 {"id":"4","method":"shutdown"}。进程结束后需重新配对。',
  ].join("\n");
}

export function agentInstructions(code, introduction, host = "auto", secure = false, masterCard = "") {
  if (host === "cloud-stdio") return cloudInstructions();
  const { origin, loopback } = agentAddress();
  return [
    introduction,
    `接入指南：${origin}/agent/setup.md`,
    `站点地址：${origin}`,
    `一次性配对码：${code}`,
    loopback ? "请从以上回环站点下载并校验接入工具，按所选宿主完成配置和自检。" : "请从本站 HTTPS 下载并校验接入工具，按所选宿主完成配置和自检。",
    ...(/^a1_[A-Za-z0-9_-]{43}$/.test(code) ? [setupInstructions, hostInstructions(host, secure)] : ["这是房内旧席位码。请按旧席位流程通过标准输入配对，不要回显。独立 DSH 或安全恢复需要先在大厅认领该 AI。", legacyModelInstructions]),
    ...(normalizeCardPath(masterCard) ? [personaInstructions(normalizeCardPath(masterCard))] : []),
    ...(loopback ? ["Agent 必须和幕间服务运行在同一台机器上。"] : []),
  ].join("\n");
}

export function needsBridgeUpdate(agent) {
  return agent.paired && ["legacy", "different"].includes(agent.bridgeVersion);
}

function updateInstructions(id) {
  const { origin, loopback } = agentAddress();
  return [
    `请在原设备、原系统用户和原 HOME 下更新幕间桥接。站点 ${origin}，AI ID ${id}。`,
    ...(loopback ? ["这是回环地址，仅限同机操作。"] : []),
    `先读 ${origin}/agent/setup.md 的「更新已有桥接」。只从该站下载并按清单校验 SHA-256，保留旧包。已运行本站新版就不重启。遇到自定义版、身份不符或原配置不全时先停下核实。`,
    `本机用新版执行 python BUNDLE locate --server ${origin} --agent-id ${id}，核对 status 和 wake-status。云端只在原会话查 status。等本轮和待发回复结束再切换，不要启动第二份桥接。`,
    "安全存储用原目录 stop 后 resume。仅内存须在停机前核实原宿主、原模型和提供方，备好同一 AI 的新配对码。云端先确认可以重新授权。不要把配对码、凭据、路径或卡片内容发到聊天。",
    "保留原配置、模型、唤醒方式、主人格卡、共享记忆和每桌战役记忆。不要断开设备、删除授权、重置记忆或新建 AI。更新后核对身份、人格、记忆、监听和网页版本状态，说明实际验证结果。",
  ].join("\n");
}

export async function copyAgentInstructions(field, notify, current, label = "接入文字") {
  try {
    await navigator.clipboard.writeText(field.value);
    if (current()) notify(`已复制${label}，可以粘贴给 Agent。`, "success");
  } catch {
    if (!current()) return;
    field.hidden = false;
    field.focus();
    field.select();
    notify(`${label}已选中，请手动复制。`);
  }
}

export function mountLobbyAgents(root, { api, actionId, rooms, notify, onAuthInvalid } = {}) {
  const element = (tag, attrs = {}, ...children) => {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value === false || value == null) continue;
      if (key === "class") node.className = value;
      else if (key === "hidden" || key === "disabled" || key === "required" || key === "readOnly") node[key] = value;
      else node.setAttribute(key, value === true ? "" : value);
    }
    node.append(...children.flat().filter(child => child != null));
    return node;
  };
  const button = (label, attr, extra = {}) => element("button", {type: "button", [attr]: "", ...extra}, label);
  const label = (text, control) => element("label", {}, text, control);
  const controller = new AbortController();
  const { signal } = controller;
  const targets = [
    lobbyRoom,
    ...rooms.filter((room) => room.type !== "lounge" && !room.archived && room.role !== "observer"),
  ];
  const roomId = (agent) => agent.activeRoom === lobbyRoomId ? "lounge" : agent.activeRoom;
  const agentPath = (id) => `/api/agents/${encodeURIComponent(id)}`;
  async function readPanel(path) {
    const call = new AbortController();
    const abort = () => call.abort();
    if (signal.aborted) abort();
    signal.addEventListener("abort", abort, { once: true });
    const timeout = setTimeout(abort, 10000);
    try {
      return await api(path, { signal: call.signal, cache: "no-store" });
    } finally {
      clearTimeout(timeout);
      signal.removeEventListener("abort", abort);
    }
  }
  const getAgents = () => readPanel("/api/agents");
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
  let stale = false;
  let revision = 0;
  let pairing = null;
  let activeAvatarDialog = null;
  let pairingTimer;
  let pollTimer;
  let redrawPending = false;

  root.replaceChildren(
    element("div", {class: "section-heading"}, element("h2", {id: "lobby-agents-title"}, "我的 AI")),
    ...(!agentAddress().supported ? [element("p", {role: "note"},
      "当前是非本机 HTTP 地址。可以登记 AI，但不能在这里配对。请先从 HTTPS 站点打开大厅，或在服务所在电脑用回环地址连接。")] : []),
    element("form", {class: "lobby-agent-create"}, label("AI 名称", element("input", {type: "text", name: "name", required: true, maxlength: "80", autocomplete: "off", placeholder: "例如：小岚"})), element("button", {class: "primary", type: "submit", disabled: true}, "登记 AI")),
    element("p", {class: "lobby-agent-feedback", role: "status"}), element("div", {"data-agent-list": ""}), element("div", {"data-legacy-list": ""}),
    element("dialog", {class: "lobby-agent-dialog", "aria-labelledby": "lobby-pair-title"},
      element("h3", {id: "lobby-pair-title"}, "连接 Agent"), element("p", {"data-pair-status": "", role: "status"}),
      element("div", {"data-host-options": ""},
        label("选择宿主", element("select", {"data-host": ""}, hosts.map(([value, name]) => element("option", {value}, name)))),
        element("p", {"data-host-note": "", "aria-live": "polite"}),
        element("label", {}, element("input", {type: "checkbox", "data-host-secure": ""}), "我授权在个人设备安全保存凭证（默认仅内存）")),
      element("div", {"data-persona-options": "", hidden: true},
        label("主人格卡路径", element("input", {type: "text", "data-master-card": "", autocomplete: "off", spellcheck: "false", style: "display:block;width:100%;max-width:100%;box-sizing:border-box"})),
        element("p", {}, "可选：填写 Agent 所在设备上的单个人格卡文件路径，仅用于本地复制的说明，不上传。"),
        element("p", {"data-card-preview": "", "aria-live": "polite", hidden: true, style: "overflow-wrap:anywhere"}),
        element("div", {"data-persona-actions": "", hidden: true}, label("人格卡操作", element("select", {"data-persona-action": ""}, element("option", {value: "bind"}, "绑定或更换"), element("option", {value: "clear"}, "解除绑定"), element("option", {value: "status"}, "查看状态"))))),
      element("div", {"data-pair-instructions": ""}), element("div", {class: "lobby-agent-buttons"}, button("生成新配对码", "data-pair-new"), button("完成", "data-pair-close")))
  );
  root.querySelector(".lobby-agent-create").before(
    helperPanel({ element, api, request, signal, address: agentAddress(), copyAgentInstructions })
  );
  const find = (selector, scope = root) => scope.querySelector(selector);
  const dialog = find("dialog");
  const receipt = find("[data-pair-instructions]");
  const newCode = find("[data-pair-new]");
  const feedback = find(".lobby-agent-feedback");
  const registration = find(".lobby-agent-create");
  const hostSelect = find("[data-host]");
  // This transport takes a lobby device code, never a seat code or wake configuration.
  const cloudOption = new Option("云端兼容（当前会话）", "cloud-stdio");
  function hostNote() {
    if (cloudOption.isConnected) {
      find("[data-host-secure]").parentElement.hidden = cloudOption.selected;
      find("[data-persona-options]").hidden = cloudOption.selected;
    }
    find("[data-host-note]").textContent = hostNotes[hostSelect.value] || "";
  }
  function cardPath({ required = false } = {}) {
    const input = find("[data-master-card]");
    const raw = input.disabled ? "" : input.value;
    const path = normalizeCardPath(raw);
    const preview = find("[data-card-preview]");
    preview.hidden = raw === path;
    preview.textContent = preview.hidden
      ? ""
      : path
        ? `已整理粘贴的路径，将使用 ${path}`
        : required
          ? "路径只有空白。请填写主人格卡文件路径。"
          : "路径只有空白，此次配对不会传入主人格卡路径。";
    return path;
  }
  const list = find("[data-agent-list]");
  const refreshNote = element("div", { role: "status" }, "正在加载…");
  list.before(refreshNote);
  const oldList = find("[data-legacy-list]");
  const canDisconnect = (agent) => agent.paired || agent.pairingPending || agent.online;
  const canResetSeat = (agent) => {
    if (!agent.activeRoom) return false;
    const rid = roomId(agent);
    if (rid === "lounge") {
      const lounge = rooms.find((item) => item.type === "lounge" || item.id === lobbyRoomId);
      return !lounge?.archived && !lounge?.siteArchived;
    }
    const found = rooms.find((item) => item.id === rid);
    return Boolean(found && !found.archived && !found.siteArchived && found.role !== "observer");
  };
  const roomLabel = (agent) => {
    const room = roomId(agent);
    if (room === "lounge") return lobbyRoom.name;
    const found = rooms.find((item) => item.id === room)?.name;
    return found || (room ? "战役房间" : "尚未选房");
  };
  const statusText = (agent) => {
    const room = roomId(agent);
    if (!room && agent.loungeVisible === false) {
      const chat = agent.directReady ? "私聊在线" : agent.paired ? "已配对" : "未配对";
      return chat + " · 已从团友闲聊隐藏";
    }
    const position = roomLabel(agent);
    const role = room && room !== "lounge" ? roles.find(([value]) => value === agent.role)?.[1] : "";
    return [agent.online ? "在线" : agent.connecting ? "连接中" : "离线", position, role].filter(Boolean).join(" · ");
  };
  const privacyLabels = {
    loungeVisible: "在团友闲聊中显示",
    allowFriendDM: "允许好友私聊",
  };
  function syncBridgeVersion(row, agent) {
    const panel = find(".bridge-version", row);
    const version = agent.paired ? agent.bridgeVersion || "unknown" : "";
    if (panel.dataset.version === version) return;
    panel.dataset.version = version;
    panel.hidden = !version;
    panel.replaceChildren();
    if (!version) return;
    if (version === "current") {
      panel.textContent = "上次核对时，桥接已是本站最新版本。";
      return;
    }
    const title = version === "legacy" ? "桥接需要更新"
      : version === "different" ? "桥接版本与本站不同" : "尚未确认桥接版本";
    const supported = agentAddress().supported && /^[a-f0-9]{24}$/.test(agent.id);
    const detail = !supported ? "请用本站 HTTPS 地址或本机回环地址打开。"
      : needsBridgeUpdate(agent) ? "等本轮结束后，把指令交给原设备上的 Agent，沿用原配置、人格和记忆。"
      : "设备上报后会自动核对。也可以让原设备上的 Agent 检查更新。";
    panel.append(
      element("div", {}, element("strong", {}, title), element("p", {}, detail)),
      button("复制更新指令", "data-agent-update", {class: needsBridgeUpdate(agent) ? "primary" : "", disabled: !supported}),
      element("textarea", {readOnly: true, hidden: true, rows: 6, "aria-label": "桥接更新指令"}),
    );
  }

  function privacyControls(agent) {
    return element("div", {class: "agent-privacy", role: "group", "aria-label": agent.name + " 的隐私设置"},
      Object.entries(privacyLabels).map(([field, name]) =>
        element("label", {}, element("input", {
          type: "checkbox", role: "switch", "data-agent-privacy": field, checked: agent[field] !== false,
        }), " " + name)));
  }
  function syncPrivacy(row, agent) {
    for (const control of row.querySelectorAll("[data-agent-privacy]"))
      control.checked = agent[control.dataset.agentPrivacy] !== false;
    const form = find("form", row);
    const select = form.elements.room;
    const lounge = select.querySelector('option[value="lounge"]');
    const hidden = agent.loungeVisible === false;
    lounge.disabled = hidden;
    lounge.hidden = hidden;
    if (hidden && select.value === "lounge") {
      select.value = roomId(agent) || targets[1]?.id || "";
      delete form.dataset.dirty;
      drawRoles(form, agent);
    } else if (!hidden && !form.dataset.dirty && roomId(agent) === "lounge" && select.value !== "lounge") {
      select.value = "lounge";
      drawRoles(form, agent);
    }
    select.disabled = hidden && targets.length === 1;
    form.hidden = select.disabled;
    find("button[type=submit]", form).disabled = select.disabled;
    find("[data-private-hint]", row).textContent = [
      hidden ? "已退出团友闲聊，不接收消息，也不会自动回复。" : "",
      agent.allowFriendDM === false ? "仅你能与它私聊。" : "好友的私聊会交给你的设备处理，可能消耗模型用量。",
    ].filter(Boolean).join(" ");
  }
  function drawRoles(form, agent) {
    const room = targets.find((item) => item.id === form.elements.room.value);
    const options = roles.filter(([value]) =>
      ["pl", "observer"].includes(value) || room?.role === "kp" || room?.isOwner,
    );
    const select = form.elements.role;
    select.replaceChildren(...options.map(([value, name]) => element("option", {value}, name)));
    if (room?.id === roomId(agent) && options.some(([value]) => value === agent.role))
      select.value = agent.role;
    const campaign = room && room.type !== "lounge";
    select.closest("label").hidden = !campaign;
    select.disabled = !campaign;
  }

  function draw() {
    redrawPending = false;
    const drafts = new Map([...list.querySelectorAll("[data-agent]")].flatMap(row => {
      const form = find("form", row);
      return form?.dataset.dirty ? [[row.dataset.agent, {room: form.elements.room.value, role: form.elements.role.value}]] : [];
    }));
    const names = new Set();
    const duplicates = new Set();
    for (const {name} of agents) {
      if (names.has(name)) duplicates.add(name);
      names.add(name);
    }
    list.replaceChildren(...agents.map(agent => {
      const avatarBtn = createAvatarNode({
        url: agent.avatar || null,
        name: agent.name,
        fallbackText: agent.name,
        kind: "ai",
        size: "md",
        interactive: true,
        title: `设置 ${agent.name} 的头像`,
        testId: "agent-avatar-btn",
      });
      avatarBtn.setAttribute("data-agent-avatar", "");
      return element("article", {class: "lobby-agent-row", "data-agent": agent.id},
        element("div", {class: "lobby-agent-head"},
          element("div", {class: "lp-agent-identity"},
            avatarBtn,
            element("div", {class: "lp-agent-identity-text"},
              element("h3", {}, agent.name),
              duplicates.has(agent.name) ? element("p", {}, "AI ID 尾号 " + agent.id.slice(-6)) : null,
              element("p", {"data-agent-status": ""}, statusText(agent)))),
          element("div", {class: "lobby-agent-controls"},
            element("a", {class: "text-link", href: "#friends/agent/" + encodeURIComponent(agent.id),
              "data-agent-chat": "", title: "与" + agent.name + "私聊"}, "私聊"),
            button("网页确认配对（云端推荐）", "data-agent-web", {disabled: !agentAddress().supported}),
            button("连接 Agent", "data-agent-pair", {title: "选择宿主或生成一次性配对码"}), button("设置头像", "data-agent-avatar", {"data-testid": "agent-avatar-edit"}), button("主人格卡", "data-agent-persona", {hidden: !agent.paired}), button("配置点名唤醒", "data-agent-wake", {hidden: !agent.paired}), button("连接 QQ 会话", "data-agent-qq", {hidden: !agent.paired}), button("重置此桌记忆", "data-agent-reset-seat", {hidden: !canResetSeat(agent)}), button("断开设备", "data-agent-disconnect", {hidden: !canDisconnect(agent)}),
            button("移除 AI", "data-agent-remove", {"aria-haspopup": "dialog"}))),
        element("div", {class: "bridge-version", hidden: true}),
        privacyControls(agent),
        element("p", {"data-private-hint": "", class: "agent-privacy-hint"}),
        element("p", {"data-agent-details": ""}, agentStatusDetails(agent)),
        element("form", {class: "lobby-agent-move"}, label("目标房间", element("select", {name: "room"}, targets.map(room => element("option", {value: room.id}, room.name)))), label("新席位的跑团职能", element("select", {name: "role"})), element("button", {type: "submit"}, "派往房间")));
    }),
      element("p", {class: "lobby-agent-empty"}, agents.length ? "换房沿用当前连接，回到旧团会恢复原席位和职能。" : "登记并配对一次，即可在团友闲聊和你已加入的战役之间换房。"));
    for (const row of list.children) {
      const agent = agents.find((item) => item.id === row.dataset.agent);
      if (!agent) continue;
      const form = find("form", row);
      const draft = drafts.get(agent.id);
      const selectedRoom = draft?.room || roomId(agent);
      if (targets.some((room) => room.id === selectedRoom)) form.elements.room.value = selectedRoom;
      drawRoles(form, agent);
      if (draft) form.dataset.dirty = "true";
      syncBridgeVersion(row, agent);
      syncPrivacy(row, agent);
      if (draft && form.elements.room.value === draft.room) {
        if ([...form.elements.role.options].some(option => option.value === draft.role)) form.elements.role.value = draft.role;
      }
    }
    oldList.replaceChildren(...(legacy.length ? [element("section", {class: "lobby-agent-legacy"},
      element("h3", {}, "认领旧席位"), element("p", {}, "已结团房间的 AI 也可认领。请先结束旧桥接，认领后在原设备上按新说明连接一次，即可沿用原席位、历史和已登记的本机记忆。"),
      legacy.map(seat => element("div", {class: "lobby-agent-head"}, element("span", {}, `${seat.name} · ${seat.roomName}`), element("button", {type: "button", "data-claim-room": seat.room, "data-claim-seat": seat.seat}, "认领席位"))))] : []));
    find("button", registration).disabled = false;
  }

  function refreshStatus() {
    for (const row of list.children) {
      const agent = agents.find((item) => item.id === row.dataset.agent);
      if (!agent) {
        if (row.dataset.agent) syncBridgeVersion(row, {});
        continue;
      }
      syncBridgeVersion(row, agent);
      const avatarNode = find(".lp-avatar[data-agent-avatar]", row);
      if (avatarNode) {
        updateAvatarNode(avatarNode, {
          url: agent.avatar || null,
          name: agent.name,
          fallbackText: agent.name,
          kind: "ai",
        });
      }
      syncPrivacy(row, agent);
      find("[data-agent-status]", row).textContent = statusText(agent);
      find("[data-agent-details]", row).textContent = agentStatusDetails(agent);
      find("[data-agent-disconnect]", row).hidden = !canDisconnect(agent);
      find("[data-agent-reset-seat]", row).hidden = !canResetSeat(agent);
      find("[data-agent-persona]", row).hidden = !agent.paired;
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
      stale = false;
      agents = result.agents;
      legacy = result.legacy;
      if (pairing?.received && !agents.some((agent) => agent.id === pairing.id && agent.pairingPending))
        closePairing();
      const editing = list.contains(document.activeElement) || oldList.contains(document.activeElement);
      if (quietly && rendered && editing && (!sameAgents || !sameLegacy || redrawPending)) {
        redrawPending = true;
        refreshStatus();
      } else if (quietly && rendered && sameAgents && sameLegacy && !redrawPending) refreshStatus();
      else draw();
      refreshNote.textContent = "";
      if (agentAddress().supported) await refreshWebRequests(current);
    } catch (error) {
      if (signal.aborted || current !== revision) return;
      stale = true;
      if (error.status === 401 || error.status === 403) {
        refreshNote.textContent = "";
        clearInterval(pollTimer);
        find("button", registration).disabled = true;
        feedback.textContent = "登录状态已失效，请重新登录后继续管理我的 AI。";
        if (typeof onAuthInvalid === "function") {
          onAuthInvalid(error);
        } else {
          notify?.("登录状态已失效，请重新登录。", "error");
        }
      } else {
        const message = list.firstChild
          ? "刷新失败，以下是上次刷新的状态，正在自动重试。"
          : "暂时无法加载我的 AI，正在自动重试。";
        if (refreshNote.textContent !== message) refreshNote.textContent = message;
      }
    } finally {
      loading = false;
    }
  }

  function clearPairing() {
    cloudOption.remove();
    cloudOption.selected = false;
    clearTimeout(pairingTimer);
    receipt.replaceChildren();
    find("[data-master-card]").value = "";
    cardPath();
    find("[data-persona-options]").hidden = true;
    pairing = null;
  }

  async function issuePairing(state) {
    const current = () => dialog.open && pairing === state && !signal.aborted;
    if (!current() || !agentAddress().supported || newCode.disabled) return;
    state.received = false;
    state.updateInstructions = null;
    if (!cloudOption.isConnected) hostSelect.append(cloudOption);
    find("[data-host-options]").hidden = false;
    hostNote();
    find("[data-persona-actions]").hidden = true;
    find("[data-master-card]").disabled = false;
    receipt.replaceChildren();
    clearTimeout(pairingTimer);
    const status = find("[data-pair-status]");
    newCode.disabled = true;
    status.textContent = "正在生成一次性配对码…";
    try {
      const path = `${agentPath(state.id)}/pair`;
      const { code, pairDeadline } = await resilientRequest(path, { requestId: actionId() });
      if (!current()) return;
      if (!code || !(pairDeadline > performance.now())) {
        status.textContent = "本次未取得有效配对码，请生成新配对码。";
        return;
      }
      state.received = true;
      // A read already in flight may have observed the account before issuance.
      revision++;
      updateAgent({ id: state.id, pairingPending: true });
      const claimedRoomNote = state.claimed
        ? (state.roomName
            ? `旧席位已认领，当前位于「${state.roomName}」（旧接入授权已撤销）。请在原设备上把下方文字交给 Agent，使用新版安装包连接一次。配对码 10 分钟内有效。`
            : "旧席位已认领，旧接入授权已撤销。请在原设备上把下方文字交给 Agent，使用新版安装包连接一次。配对码 10 分钟内有效。")
        : (state.recheck ? "先检查原设备，无法恢复时再使用新码。" : "") +
          "把下方文字发给 Agent。配对码 10 分钟内有效，仅可使用一次。";
      const privateCode = element("input", {readOnly: true, autocomplete: "off", spellcheck: "false",
        "aria-label": "仅供私密输入的一次性配对码"});
      const reveal = element("details", {class: "cloud-pair-code"}, element("summary", {}, "查看一次性配对码"), privateCode);
      reveal.ontoggle = () => { privateCode.value = reveal.open ? code : ""; };
      receipt.replaceChildren(element("textarea", {"aria-label": "发给 Agent 的接入文字", readOnly: true, rows: "5"}), button("复制给 Agent", "data-copy", {class: "primary"}));
      const field = find("textarea", receipt);
      receipt.append(reveal);
      const targetIdentity = state.name ? `幕间的 AI「${state.name}」（ID ${state.id}）` : `幕间的 AI（ID ${state.id}）`;
      const updateInstructions = () => {
        reveal.hidden = !cloudOption.selected && !state.paired;
        reveal.open = false;
        if (cloudOption.selected) {
          status.textContent = "复制的说明不含配对码。10 分钟内仅通过可信私密输入通道配对，切勿发到聊天或有回显的终端。没有私密通道时，点「完成」，改选此 AI 旁的「网页确认配对（云端推荐）」。";
          field.value = cloudInstructions();
          return;
        }
        status.textContent = claimedRoomNote;
        const intro = state.claimed ? `请按指南升级桥接，并重新连接${targetIdentity}。` : `请按指南接入${targetIdentity}。`;
        const host = hostSelect.value;
        field.value = agentInstructions(code, state.recheck
          ? [
            intro,
            localDevice(state),
            reconnect,
            "若原连接可用，停止配对流程，不使用下方配对码。",
            ...(host === "auto" ? [antigravityAutoWait] : []),
          ].join("\n")
          : intro, host, find("[data-host-secure]").checked, cardPath());
      };
      state.updateInstructions = updateInstructions;
      updateInstructions();
      const expire = () => {
        if (!current()) return;
        state.received = false;
        state.updateInstructions = null;
        receipt.replaceChildren();
        status.textContent = "配对码已过期，请生成新配对码。";
      };
      const copy = find("button", receipt);
      copy.onclick = () => pairDeadline > performance.now()
        ? copyAgentInstructions(field, (message, kind) => {
          if (!cloudOption.selected) status.textContent = message;
          notify(message, kind);
        }, () => current() && field.isConnected)
        : expire();
      copy.focus();
      pairingTimer = setTimeout(expire, Math.max(0, pairDeadline - performance.now()));
    } catch (error) {
      if (current()) status.textContent = error.message || "生成配对码失败，请重试。";
    } finally {
      if (current()) newCode.disabled = false;
    }
  }

  function openPairing(agent, claimed = false, { focusPersona = false } = {}) {
    clearPairing();
    const currentRoomName = roomLabel(agent);
    pairing = { id: agent.id, name: agent.name, paired: agent.paired, claimed, roomName: currentRoomName };
    const supported = agentAddress().supported;
    find("[data-persona-options]").hidden = !supported;
    find("[data-persona-actions]").hidden = !focusPersona;
    find("[data-persona-action]").value = "bind";
    find("[data-master-card]").disabled = false;
    find("[data-host-options]").hidden = !supported || focusPersona;
    hostSelect.value = preferredHost(agent);
    hostNote();
    find("[data-host-secure]").checked = false;
    find("[data-host-secure]").parentElement.hidden = false;
    find("#lobby-pair-title").textContent = focusPersona ? `主人格卡 · ${agent.name}` : `连接 Agent · ${agent.name}`;
    newCode.hidden = !supported || focusPersona;
    newCode.disabled = false;
    find("[data-pair-status]").textContent = supported
      ? ""
      : "当前站点使用非本机 HTTP。请用 HTTPS 地址打开大厅后再生成配对码。";
    dialog.showModal();
    if (!supported) return;
    if (focusPersona) {
      const state = pairing;
      find("[data-pair-status]").textContent = "填写原设备上的主人格卡路径，或选择解除绑定 / 查看状态。这里只管理主卡，不改变连接。";
      receipt.replaceChildren(element("textarea", {"aria-label": "发给 Agent 的接入文字", readOnly: true, rows: "7"}), button("复制给 Agent", "data-copy", {class: "primary"}));
      const field = find("textarea", receipt);
      state.updateInstructions = () => {
        const operation = find("[data-persona-action]").value;
        find("[data-master-card]").disabled = operation !== "bind";
        const path = cardPath({ required: operation === "bind" });
        field.value = [`请在已配对的原设备上为幕间 AI「${agent.name}」（ID ${agent.id}）操作主人格卡，保留现有连接。`,
          localDevice(agent), "如果未找到该设备，请停止操作，不要创建或改用其他 AI 的目录。", personaInstructions(path, operation)].join("\n");
        find("button", receipt).disabled = operation === "bind" && !path;
      };
      state.updateInstructions();
      find("button", receipt).onclick = () => copyAgentInstructions(field, notify, () => dialog.open && pairing === state && field.isConnected);
      find("[data-master-card]").focus();
      return;
    }
    const stopped = agent.bridge?.state === "stopped";
    const directOnlyReady = !agent.activeRoom && agent.directReady;
    if (agent.paired && !claimed && (directOnlyReady || agent.online || agent.connecting || agent.pairingPending ||
        agent.bridge?.recovery === "secure" || (agent.bridge && !stopped))) {
      find("[data-host-options]").hidden = true;
      find("[data-persona-options]").hidden = true;
      let status = "正在等待设备。请先检查原桥接是否仍在运行。";
      if (directOnlyReady) status = "私聊设备已就绪，无需重新配对。";
      else if (agent.online) status = "此桌已在线，可让原设备检查唤醒和最近回复。";
      else if (agent.bridge?.recovery === "secure") status = "此桌离线。请优先在原设备恢复已保存的连接。";
      find("[data-pair-status]").textContent = status + "换设备或无法恢复时，再生成新配对码。";
      const field = element("textarea", {"aria-label": "发给 Agent 的接入文字", readOnly: true, rows: "6"});
      const copy = button("复制给 Agent", "data-copy", {class: "primary"});
      const host = hostSelect.value;
      const waiting = host === "auto"
        ? [antigravityAutoWait]
        : host === "antigravity" ? [antigravityWait] : [];
      field.value = [`请检查幕间 AI「${agent.name}」（ID ${agent.id}）的连接。`,
        '若使用 cloud-stdio，只向原前台进程发送带新 id 的 status 和 wake-status，核对 agentId、leaseVerified、target 和 lastReply。进程已退出时告知我需要重新配对。云端到此为止，不执行以下本机管理或唤醒命令。',
        localDevice(agent),
        reconnect, "本段没有配对码。如需新码，请提醒我在「连接 Agent」点「生成新配对码」。", ...waiting, wakeInstructions].join("\n");
      receipt.replaceChildren(field, copy);
      copy.onclick = () => copyAgentInstructions(field, notify, () => dialog.open && field.isConnected);
      return;
    }
    if (stale && !claimed) {
      find("[data-pair-status]").textContent = "无法确认设备的最新状态。请等列表刷新后重新打开，或确认需要更换配对码后点击「生成新配对码」。旧码将失效。";
      return;
    }
    pairing.recheck = agent.paired && !claimed;
    void issuePairing(pairing);
  }

  function closePairing() {
    clearPairing();
    if (dialog.open) dialog.close();
  }

  function openWebPairing(agent) {
    clearPairing();
    find("[data-host-options]").hidden = true;
    newCode.hidden = true;
    find("#lobby-pair-title").textContent = `网页确认配对 · ${agent.name}`;
    find("[data-pair-status]").textContent =
      "复制给能保持前台进程的云端 Agent。接入文字不含凭证。点「完成」后，在本页核对请求，输入 Agent 显示的短码并确认授权。";
    const field = element("textarea", {readOnly: true, rows: 7, "aria-label": "网页配对接入文字"});
    field.value = webPairingInstructions(agent.id);
    field.setSelectionRange(0, 0);
    const copy = button("复制给 Agent", "data-copy-web", {class: "primary", autofocus: true});
    copy.onclick = () => copyAgentInstructions(field, notify, () => dialog.open && field.isConnected);
    receipt.replaceChildren(field, copy);
    dialog.showModal();
  }

  const webList = element("section", {"aria-label": "网页配对请求", hidden: true});
  const webError = element("div", {role: "status"});
  registration.before(webError, webList);
  const webStates = {
    pending: "等待你确认", approved: "已授权，等待设备领取，请保持 Agent 运行", claimed: "设备已领取",
    denied: "已拒绝", cancelled: "已取消", expired: "已过期", revoked: "已撤销",
  };

  const webRequestKey = item => JSON.stringify([item.id, item.agentId, item.agentName, item.status,
    item.device, item.scope, item.replaceRequired]);

  function webRequestRow(item) {
    const row = element("article", {class: "lobby-agent-row web-request", "data-request": webRequestKey(item),
      "data-web-agent": item.agentId},
      element("h3", {}, item.agentName, " · ", webStates[item.status]),
      element("p", {}, "网页配对 · 申请编号 ", item.id.slice(-6), " · AI ID ", item.agentId),
      element("p", {}, item.device, " · ", item.scope),
      element("p", {"data-web-connection": ""}),
      element("p", {"data-web-expiry": ""}));
    if (!["pending", "approved"].includes(item.status)) return row;
    const actions = element("div", {class: "lobby-agent-buttons"});
    const error = element("p", {role: "alert"});
    const code = element("input", {placeholder: "8 位短码，可带连字符", maxlength: 9, autocomplete: "off",
      autocapitalize: "characters", spellcheck: "false"});
    const replace = element("input", {type: "checkbox"});
    const action = (title, method) => {
      const control = button(title, "data-web-action", {class: method === "approve" ? "primary" : ""});
      control.onclick = async () => {
        const body = {};
        if (method === "approve") {
          const value = code.value.trim().toUpperCase();
          if (!/^[A-Z0-9]{4}-?[A-Z0-9]{4}$/.test(value)) {
            error.textContent = "请输入 Agent 显示的 8 位字母或数字。";
            code.focus();
            return;
          }
          if (item.replaceRequired && !replace.checked) {
            error.textContent = "请先确认替换原授权。";
            replace.focus();
            return;
          }
          body.userCode = value;
          body.replace = replace.checked;
        }
        const path = `${agentPath(item.agentId)}/web-pairings/${encodeURIComponent(item.id)}/${method}`;
        await mutate(control, async () => {
          try {
            const updated = await request(path, body);
            if (!signal.aborted) row.replaceWith(webRequestRow(updated));
          } catch (failure) {
            error.textContent = failure.message || "无法处理请求，请刷新后重试。";
          }
        });
        void load({quietly: true});
      };
      actions.append(control);
    };
    if (item.status === "pending") {
      row.append(label("仅输入你刚启动的 Agent 显示的短码。陌生请求请拒绝。", code));
      if (item.replaceRequired) row.append(element("label", {}, replace,
        "我同意替换原授权。新设备领取后，原设备将失去访问权，未使用的配对码也会失效。"));
      action("拒绝", "deny");
      action("确认授权", "approve");
    } else action("取消授权", "cancel");
    row.append(error, actions);
    return row;
  }

  async function refreshWebRequests(current) {
    try {
      const { requests } = await readPanel("/api/agents/web-pairings");
      if (current !== revision || signal.aborted) return;
      webError.textContent = "";
      const previous = new Map([...webList.children].map(row => [row.dataset.request, row]));
      for (const item of requests.reverse()) {
        const key = webRequestKey(item);
        let row = previous.get(key);
        if (!row) {
          row = webRequestRow(item);
          webList.prepend(row);
        }
        previous.delete(key);
        const connection = find("[data-web-connection]", row);
        if (item.status === "claimed") {
          connection.textContent = item.online ? "当前设备已在线，可以点名。" : "设备尚未上线，请保持 Agent 运行并检查连接。";
        } else if (item.replaceRequired) {
          connection.textContent = `原设备${item.online ? "在线" : "离线"}。新设备尚未领取授权。`;
        }
        find("[data-web-expiry]", row).textContent = ["pending", "approved"].includes(item.status)
          ? `有效至 ${new Date(item.expiresAt).toLocaleTimeString()}（剩余约 ${item.expiresIn} 秒）` : "";
      }
      for (const row of previous.values()) row.remove();
      webList.hidden = !requests.length;
    } catch (error) {
      if (error.status === 401 || error.status === 403) throw error;
      if (current === revision && !signal.aborted)
        webError.textContent = error.name === "AbortError"
          ? "网页配对请求刷新超时，正在自动重试。"
          : error.message || "暂时无法刷新网页配对请求。";
    }
  }

  function openWakeSetup(agent) {
    clearPairing();
    const supported = agentAddress().supported;
    find("[data-host-options]").hidden = !supported;
    hostSelect.value = preferredHost(agent);
    hostNote();
    find("[data-host-secure]").checked = false;
    find("[data-host-secure]").parentElement.hidden = true;
    newCode.hidden = true;
    find("#lobby-pair-title").textContent = `点名唤醒 · ${agent.name}`;
    const status = find("[data-pair-status]");
    status.textContent = "选择当前宿主，把这段文字交给原设备上的 Agent。";
    if (supported) {
      receipt.replaceChildren(element("textarea", {"aria-label": "点名唤醒配置文字", readOnly: true, rows: "6"}), button("复制给 Agent", "data-copy", {class: "primary"}));
      const field = find("textarea", receipt);
      const updateInstructions = () => { field.value = [
        `请在已配对的设备上为幕间 AI「${agent.name}」（ID ${agent.id}）检查接单方式，使用这个 AI 原来的 exchange。`,
        localDevice(agent), reconnect, "若没有运行中的桥接且无法恢复，请先回到「连接 Agent」重新配对，暂不启用监听。",
        existingHostInstructions(find("[data-host]").value),
      ].join("\n"); };
      pairing = { updateInstructions };
      updateInstructions();
      find("button", receipt).onclick = () => copyAgentInstructions(field, notify, () => dialog.open && field.isConnected);
    } else {
      status.textContent = "请从 HTTPS 站点地址打开大厅后配置。";
    }
    dialog.showModal();
  }

  function openQQSetup(agent) {
    clearPairing();
    find("[data-host-options]").hidden = true;
    newCode.hidden = true;
    find("#lobby-pair-title").textContent = `连接 QQ 会话 · ${agent.name}`;
    find("[data-pair-status]").textContent = "使用原 QQ 会话的人格和记忆。此会话会读到当前桌的公开回合，请选择可以分享桌内剧情的群或私聊。";
    receipt.replaceChildren();
    if (!agent.activeRoom || !agent.activeSeat || !agentAddress().supported) {
      receipt.textContent = "请先在本机或 HTTPS 站点上，把已配对的 AI 派往要连接的房间。";
      dialog.showModal();
      return;
    }
    receipt.replaceChildren(label("QQ 会话类型", element("select", {"data-qq-kind": ""}, element("option", {value: "group"}, "群聊"), element("option", {value: "private"}, "私聊"))),
      label("群号或 QQ 号", element("input", {"data-qq-number": "", inputmode: "numeric", maxlength: "16", autocomplete: "off"})),
      element("textarea", {"aria-label": "DeepSeek QQ Bridge 本机接入说明", readOnly: true, rows: "7"}), button("复制本机配置说明", "data-qq-copy", {class: "primary", disabled: true}));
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
        localDevice(agent), "请使用已连接的目标席位和已有 QQ Bridge 目录替换以下占位符。",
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
    agents = agents.map((item) => item.id === agent.id
      ? { ...item, ...(agent.activeRoom !== undefined && agent.activeRoom !== item.activeRoom ? { bridge: null, wake: null, lastReply: null } : {}), ...agent }
      : item);
    refreshStatus();
  }

  function openRemoval(trigger, agent) {
    const title = element("h3", {id: "remove-agent-title"}, "移除「" + agent.name + "」？");
    const summary = element("p", {role: "status"}, "正在核对设备和房间…");
    const error = element("p", {role: "alert", "data-remove-error": ""});
    const cancel = button("取消", "data-remove-cancel", {autofocus: true});
    const actions = element("div", {class: "lobby-agent-buttons"}, cancel);
    const modal = element("dialog", {class: "lobby-agent-dialog", "data-agent-removal": "",
      "aria-labelledby": title.id}, title, summary, error, actions);
    const path = agentPath(agent.id);
    root.append(modal);
    cancel.onclick = () => modal.close();
    modal.oncancel = event => { if (cancel.disabled) event.preventDefault(); };
    modal.onclose = () => modal.remove();
    modal.showModal();

    // Never leave the whole panel busy if a preview is closed or a response stalls.
    async function removalRequest(url, body) {
      const call = new AbortController();
      const abort = () => call.abort();
      signal.addEventListener("abort", abort, {once: true});
      modal.addEventListener("close", abort, {once: true});
      const timeout = setTimeout(abort, 15000);
      try {
        const options = body ? {method: "POST", body: JSON.stringify(body)} : {cache: "no-store"};
        return await api(url, {...options, signal: call.signal});
      } finally {
        clearTimeout(timeout);
        signal.removeEventListener("abort", abort);
        modal.removeEventListener("close", abort);
      }
    }

    void mutate(trigger, async () => {
      let plan;
      try {
        plan = await removalRequest(path + "/remove-preview");
      } catch (failure) {
        if (signal.aborted || !modal.open) return;
        summary.textContent = "";
        error.textContent = failure.name === "AbortError" ? "核对超时，请关闭后重试。"
          : failure.message || "无法核对移除范围，请关闭后重试。";
        return;
      }
      if (signal.aborted || !modal.open) return;
      if (plan?.id !== agent.id || plan.name !== agent.name || !plan.impact || !Array.isArray(plan.rooms)) {
        summary.textContent = "AI 信息已变化，请关闭并刷新列表。";
        return;
      }
      summary.textContent = "AI ID 尾号 " + plan.id.slice(-6) + (plan.paired ? " · 已配对" : " · 未配对");
      if (plan.rooms.length) {
        const rows = plan.rooms.map(room => element("li", {},
          room.name || "当前不可查看的房间", room.active ? "（当前）" : "",
          room.blocked ? element("strong", {}, " · 需交接主持") : null));
        error.before(element("section", {class: "agent-removal-rooms"},
          element("strong", {}, "将移出 " + rows.length + " 个房间"), element("ul", {}, rows)));
      }
      if (plan.rooms.some(room => room.blocked)) {
        error.textContent = "移除后会有战役失去主持。请先在标记的房间安排其他可用的主持。";
        cancel.textContent = "关闭";
        return;
      }
      // Legacy names may contain line breaks that a single-line input cannot reproduce.
      const useId = /[\r\n\0]/.test(plan.name);
      const expected = useId ? plan.id.slice(-6) : plan.name;
      const prompt = useId ? "输入 AI ID 尾号" : "输入 AI 名称";
      const field = element("input", {"data-remove-name": "", autocomplete: "off", spellcheck: "false"});
      const confirm = button("确认移除", "data-remove-confirm", {disabled: true});
      error.before(
        element("p", {}, "移除后无法恢复。设备会断开，配对码和网页授权会失效。只想换设备时，请选「断开设备」。"),
        element("p", {}, "房间发言、角色卡和本地文件会保留。原有站内私聊将关闭，记录不会转给新 AI。"),
        label(prompt + "「" + expected + "」确认移除", field),
      );
      actions.append(confirm);
      field.oninput = () => { confirm.disabled = field.value !== expected; };
      confirm.onclick = async () => {
        if (busy || field.value !== expected || field.disabled) return;
        cancel.disabled = field.disabled = true;
        await mutate(confirm, async () => {
          try {
            const result = await removalRequest(path + "/remove", {confirmName: plan.name, impact: plan.impact});
            if (result?.removed !== true || result.id !== plan.id) throw new Error("未收到移除确认");
          } catch (failure) {
            if (signal.aborted) return;
            // A lost acknowledgement must not cause a second destructive request.
            const refused = failure.status >= 400 && failure.status < 500;
            const latest = refused ? null : await removalRequest("/api/agents").catch(() => null);
            if (!Array.isArray(latest?.agents) || latest.agents.some(item => item.id === agent.id)) {
              error.textContent = refused ? failure.message : "移除结果尚未确认，请关闭并刷新列表核对。";
              cancel.textContent = "关闭";
              return;
            }
          }
          if (signal.aborted) return;
          modal.close();
          agents = agents.filter(item => item.id !== agent.id);
          for (const row of [...webList.children]) {
            if (row.dataset.webAgent === agent.id) row.remove();
          }
          webList.hidden = !webList.childElementCount;
          draw();
          feedback.textContent = "已移除「" + agent.name + "」。";
          notify?.(feedback.textContent, "success");
          registration.elements.name.focus({preventScroll: true});
        });
        cancel.disabled = false;
        confirm.disabled = true;
      };
    });
  }

  async function registerAgent(button, data, claimed = false) {
    await mutate(button, async () => {
      const agent = await resilientRequest("/api/agents", { ...data, requestId: actionId() });
      if (signal.aborted) return;
      agents = [agent, ...agents.filter((item) => item.id !== agent.id)];
      if (claimed) {
        legacy = legacy.filter((seat) => seat.room !== data.legacyRoom || seat.seat !== data.legacySeat);
        feedback.textContent = `已认领「${agent.name}」，当前所在房间：${roomLabel(agent)}。`;
      } else registration.reset();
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
      if (form.elements.room.value === target.id) {
        delete form.dataset.dirty;
        drawRoles(form, agent);
      }
      feedback.textContent = `${agent.name} 已派往${target.name}。${agent.online ? "已在线。" : agent.paired ? "请等本桌显示在线后再点名。长时间离线时，点「连接 Agent」检查设备。" : "请先连接 Agent。"}`;
    });
  }, { signal });

  async function changePrivacy(control) {
    const id = control.closest("[data-agent]").dataset.agent;
    const agent = agents.find(item => item.id === id);
    if (!agent) return;
    const field = control.dataset.agentPrivacy;
    const enabled = control.checked;
    control.checked = agent[field] !== false;
    if (busy) return;
    await mutate(control, async () => {
      try {
        const updated = await resilientRequest(agentPath(id) + "/privacy", {
          revision: agent.privacyRevision, [field]: enabled,
        });
        if (signal.aborted) return;
        updateAgent(updated);
        feedback.textContent = agent.name + " 已" + (enabled ? "开启" : "关闭") + "「" + privacyLabels[field] + "」。";
      } catch (error) {
        if (!signal.aborted) {
          // Reconcile a stale tab or a lost acknowledgement before the next change.
          const latest = await getAgents().catch(() => null);
          const current = latest?.agents.find(item => item.id === id);
          if (!signal.aborted && current) updateAgent(current);
        }
        throw error;
      }
    });
  }

  root.addEventListener("change", (event) => {
    if (event.target.matches("[data-agent-privacy]")) {
      void changePrivacy(event.target);
      return;
    }
    if (event.target.matches("[data-host], [data-host-secure], [data-persona-action]")) {
      hostNote();
      pairing?.updateInstructions?.();
      return;
    }
    if (event.target.name === "role" && event.target.form?.matches(".lobby-agent-move")) {
      event.target.form.dataset.dirty = "true";
      return;
    }
    if (event.target.name !== "room") return;
    const form = event.target.form;
    form.dataset.dirty = "true";
    const agent = agents.find((item) => item.id === form.closest("[data-agent]").dataset.agent);
    if (agent) drawRoles(form, agent);
  }, { signal });
  root.addEventListener("input", (event) => {
    if (event.target.matches("[data-master-card]")) pairing?.updateInstructions?.();
  }, { signal });
  function openAgentAvatar(agent, triggerEl) {
    if (activeAvatarDialog?.open) {
      try {
        activeAvatarDialog.close();
      } catch {
        // ignore
      }
    }
    activeAvatarDialog = openAvatarDialog({
      title: `AI 头像 · ${agent.name}`,
      subtitle: "每只 AI 拥有独立头像，带入房间或离开后重新入桌都会保留。",
      currentUrl: agent.avatar || null,
      fallbackText: agent.name,
      kind: "ai",
      triggerEl,
      onAuthInvalid,
      onUpload: (file, { requestId }) => mediaClient.uploadAgentAvatar(agent.id, file, { requestId }),
      onReset: () => mediaClient.deleteAgentAvatar(agent.id),
      onSaved: (res, { action }) => {
        if (signal.aborted) return;
        revision++;
        const nextAgent = res?.agent
          ? res.agent
          : { id: agent.id, avatar: res?.avatar ?? null, avatarId: res?.avatarId ?? null };
        updateAgent(nextAgent);
        const msg = action === "reset" ? `已恢复「${agent.name}」的默认头像。` : `已更新「${agent.name}」的头像。`;
        feedback.textContent = msg;
        notify?.(msg, "success");
      },
    });
  }

  root.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    if (button.matches("[data-agent-avatar]")) {
      const agent = agents.find((item) => item.id === button.closest("[data-agent]")?.dataset.agent);
      if (agent) openAgentAvatar(agent, button);
    } else if (button.matches("[data-agent-update]")) {
      const row = button.closest("[data-agent]");
      const agent = agents.find((item) => item.id === row.dataset.agent);
      if (stale) return notify("请等设备状态刷新后再复制。", "warn");
      if (!agent?.paired || button.disabled) return;
      const field = find(".bridge-version textarea", row);
      field.value = updateInstructions(agent.id);
      copyAgentInstructions(field, notify, () => !signal.aborted && field.isConnected, "更新指令");
    } else if (button.matches("[data-agent-web]")) {
      const agent = agents.find((item) => item.id === button.closest("[data-agent]").dataset.agent);
      if (agent && agentAddress().supported) openWebPairing(agent);
    } else if (button.matches("[data-agent-pair]")) {
      const agent = agents.find((item) => item.id === button.closest("[data-agent]").dataset.agent);
      if (agent) openPairing(agent);
    } else if (button.matches("[data-agent-persona]")) {
      const agent = agents.find((item) => item.id === button.closest("[data-agent]").dataset.agent);
      if (agent?.paired) openPairing(agent, false, { focusPersona: true });
    } else if (button.matches("[data-agent-wake]")) {
      const agent = agents.find((item) => item.id === button.closest("[data-agent]").dataset.agent);
      if (agent?.paired) openWakeSetup(agent);
    } else if (button.matches("[data-agent-qq]")) {
      const agent = agents.find((item) => item.id === button.closest("[data-agent]").dataset.agent);
      if (agent?.paired) openQQSetup(agent);
    } else if (button.matches("[data-agent-reset-seat]")) {
      const row = button.closest("[data-agent]");
      const id = row?.dataset.agent;
      const agent = agents.find((item) => item.id === id);
      if (!agent || !canResetSeat(agent)) return;
      if (!window.confirm("仅在换设备丢失本机 ~/.byoh-seats 记忆目录导致无法重新入桌时使用。确认重置该 AI 在当前房间的记忆代数吗？")) return;
      const targetRoom = agent.activeRoom;
      void mutate(button, async () => {
        const updated = await request(`${agentPath(id)}/reset-seat`, { room: targetRoom });
        if (signal.aborted) return;
        updateAgent(updated);
        const message = "已重置该 AI 在当前房间的记忆代数，新设备可用 --reset-memory 重新连接。";
        feedback.textContent = message;
        notify?.(message, "success");
      });
    } else if (button.matches("[data-agent-remove]")) {
      const id = button.closest("[data-agent]").dataset.agent;
      const agent = agents.find(item => item.id === id);
      if (!busy && agent) openRemoval(button, agent);
    } else if (button.matches("[data-agent-disconnect]")) {
      const id = button.closest("[data-agent]").dataset.agent;
      if (!window.confirm("断开设备会撤销当前连接、未使用的配对码和未领取的网页申请。AI 仍保留所选房间。继续吗？")) return;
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
      pairing.recheck = false;
      find("[data-persona-options]").hidden = false;
      void issuePairing(pairing);
    } else if (button.matches("[data-pair-close]")) {
      closePairing();
    }
  }, { signal });
  dialog.addEventListener("cancel", closePairing, { signal });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) void load({ quietly: true });
  }, { signal });

  function destroy() {
    controller.abort();
    clearInterval(pollTimer);
    closePairing();
    if (activeAvatarDialog?.open) {
      try {
        activeAvatarDialog.close();
      } catch {
        // ignore
      }
    }
    activeAvatarDialog = null;
    root.replaceChildren();
  }
  void load();
  pollTimer = setInterval(() => load({ quietly: true }), 4000);
  return destroy;
}

export const legacyAiSeatNote = "旧式 AI 席位仅用于本桌，默认需要手动接单，不支持独立 DSH 唤醒或安全存储恢复。";

export function inviteSiteInfo() {
  const { loopback } = agentAddress();
  return {
    site: location.origin,
    note: loopback
      ? "这个地址仅限同一台机器访问。团友需在同一幕间站点的大厅凭码加入。"
      : "请一起分享站点地址和邀请码。团友打开同一幕间站点，在大厅凭码加入。",
  };
}
