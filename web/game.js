// Combat and character tools. All user content is inserted through textContent.
export function renderGame(container, ctx) {
  const { act, notify } = ctx;
  // A binding remembers the exact last observed bytes. Never overwrite a file
  // whose bytes changed outside this panel. Directory access is session-only.
  const bindings = new Map();
  const chosenFiles = new Map();
  let syncQueue = Promise.resolve();
  let latestView = ctx.view || {};
  let lastRule;
  let lastPanelSig = "";
  let dirty = true;
  let cardToolsInitialized = false;

  const archiveEqual = (a, b) => {
    if (
      !a ||
      !b ||
      typeof a !== "object" ||
      typeof b !== "object" ||
      Array.isArray(a) ||
      Array.isArray(b)
    )
      return false;
    const ak = Object.keys(a).sort(),
      bk = Object.keys(b).sort();
    return (
      ak.length === bk.length &&
      ak.every(
        (key, i) =>
          key === bk[i] && typeof a[key] === "string" && a[key] === b[key],
      )
    );
  };
  const coreEqual = (a, b) => {
    if (
      !a ||
      !b ||
      typeof a !== "object" ||
      typeof b !== "object" ||
      Array.isArray(a) ||
      Array.isArray(b)
    )
      return false;
    const ak = Object.keys(a).sort(),
      bk = Object.keys(b).sort();
    return (
      ak.length === bk.length &&
      ak.every((key, i) => key === bk[i] && a[key] === b[key])
    );
  };
  const snapshot = (card) =>
    JSON.stringify(
      {
        format: "loreport-card-v1",
        card: card.id,
        name: card.name,
        appearance: card.appearance,
        statuses: card.statuses,
        core: card.core,
        archive: card.archive,
        archiveVersion: card.archiveVersion,
      },
      null,
      2,
    ) + "\n";
  const filename = (card) =>
    "loreport-card-" +
    String(card.id).replace(/[^a-zA-Z0-9_-]/g, "_") +
    ".json";
  async function writeFile(handle, text) {
    const writable = await handle.createWritable();
    try {
      await writable.write(text);
      await writable.close();
    } catch (error) {
      try {
        await writable.abort();
      } catch {}
      throw error;
    }
  }

  const el = (tag, text, cls) => {
    const n = document.createElement(tag);
    if (text != null) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  };
  const add = (parent, ...children) => {
    children.forEach((c) => parent.append(c));
    return parent;
  };
  const group = () => el("div", null, "game-group");
  const section = (title) => {
    const s = el("section", null, "game-section");
    const heading = el("h3", title);
    s.append(heading);
    container.append(s);
    return { el: s, heading };
  };
  const input = (placeholder, value = "", type = "text") => {
    const n = el("input");
    n.placeholder = placeholder;
    n.value = value;
    n.type = type;
    n.setAttribute("aria-label", placeholder);
    return n;
  };
  const select = (label, options = []) => {
    const n = el("select");
    n.setAttribute("aria-label", label);
    syncSelect(n, options);
    return n;
  };
  function syncSelect(selectEl, options, defaultIndex = 0) {
    const sig = JSON.stringify(options);
    if (selectEl.dataset.sig === sig) return false;
    const hadOptions = selectEl.options.length > 0;
    const previous = selectEl.value;
    selectEl.dataset.sig = sig;
    selectEl.replaceChildren(
      ...options.map(([value, text]) => {
        const option = el("option", text);
        option.value = String(value);
        return option;
      }),
    );
    if (hadOptions && options.some(([value]) => String(value) === previous)) {
      selectEl.value = previous;
    } else if (options.length) {
      const idx = Math.min(defaultIndex, options.length - 1);
      selectEl.value = String(options[idx][0]);
    }
    return true;
  }
  const button = (text, fn) => {
    const b = el("button", text);
    b.type = "button";
    b.addEventListener("click", async () => {
      b.disabled = true;
      try {
        await fn();
      } catch (err) {
        notify?.(err.message || String(err));
      } finally {
        b.disabled = false;
      }
    });
    return b;
  };
  const ruleToSystem = (ruleValue) => {
    const rule = String(ruleValue || "").toLowerCase();
    return /coc|克苏鲁|克蘇魯/.test(rule)
      ? "coc"
      : /dnd|d&d|dungeons|龙与地下城|龍與地下城/.test(rule)
        ? "dnd"
        : "generic";
  };

  function getState(view = latestView) {
    const g = view.game || {};
    const seats = view.seats || [];
    const me =
      typeof view.me === "object"
        ? view.me || {}
        : seats.find((s) => s.id === view.me) || {};
    const cards = g.cards || [];
    const units = g.initiative || [];
    const rolls = g.rolls || [];
    const permitted = (p) =>
      me.role === "kp" ||
      (me.role === "assistant" &&
        (me.permissions || []).some((x) => x === p || x === "*"));
    const writable =
      !view.archived && view.kind !== "lounge" && me.role !== "observer";
    return {
      view,
      g,
      seats,
      me,
      cards,
      units,
      rolls,
      writable,
      gmCombat: writable && permitted("combat"),
      gmCards: permitted("cards"),
    };
  }

  const run = (op, data) => {
    const { writable } = getState();
    if (!writable || latestView.archived)
      throw new Error("当前仅可查阅战役档案");
    return act("game." + op, data);
  };

  function syncKeyedList(parent, cache, items, getKey, getSig, build, update) {
    const seen = new Set();
    const ordered = [];
    for (const item of items) {
      const key = String(getKey(item));
      const sig = getSig(item);
      seen.add(key);
      let entry = cache.get(key);
      if (!entry) {
        entry = { el: build(item), sig };
        cache.set(key, entry);
      } else if (entry.sig !== sig) {
        update(entry.el, item);
        entry.sig = sig;
      }
      ordered.push(entry.el);
    }
    for (const [key, entry] of cache) {
      if (!seen.has(key)) {
        entry.el.remove();
        cache.delete(key);
      }
    }
    for (let i = 0; i < ordered.length; i++) {
      const node = ordered[i];
      if (parent.children[i] !== node) {
        parent.insertBefore(node, parent.children[i] || null);
      }
    }
  }

  // Persistent panel skeleton.
  container.replaceChildren();
  container.classList.add("game-panel");

  const heading = el("div", null, "game-heading");
  const modeBadge = el("span", "自由叙事", "game-badge");
  add(heading, el("h2", "战斗与角色"), modeBadge);
  const archivedHint = el(
    "p",
    "战役已封存，可查阅角色卡、骰点、战斗和台账。",
    "game-hint",
  );
  archivedHint.hidden = true;
  container.append(heading, archivedHint);

  // 1. Dice section.
  const diceSec = section("权威掷骰");
  const diceForm = group();
  const expr = input("骰式，如 2d6+3", "1d20");
  const label = input("用途，如伤害、先攻");
  const system = select("规则", [
    ["generic", "普通（目标值及以上）"],
    ["coc", "CoC 百分检定"],
    ["dnd", "D&D 检定"],
  ]);
  const target = input("目标值 / DC（可选）", "", "number");
  const rollCard = select("检定角色", [["", "使用手动目标值"]]);
  const attribute = input("角色属性名（如 侦查、SAN）");
  const attributeMode = select("D&D 卡上数值类型", [
    ["score", "能力值，计算修正"],
    ["modifier", "直接使用技能修正"],
  ]);
  const updateDiceRule = () => {
    attributeMode.hidden = system.value !== "dnd";
  };
  system.addEventListener("change", updateDiceRule);
  const bonus = select("奖惩骰", [
    ["0", "无奖惩骰"],
    ["1", "奖励骰 ×1"],
    ["2", "奖励骰 ×2"],
    ["-1", "惩罚骰 ×1"],
    ["-2", "惩罚骰 ×2"],
  ]);
  const advantage = select("优势或劣势", [
    ["normal", "普通"],
    ["advantage", "优势"],
    ["disadvantage", "劣势"],
  ]);
  const modifier = input("D&D 优势 / 劣势修正", "0", "number");
  const secret = select("骰点可见范围", [
    ["public", "公开"],
    ["self_gm", "暗骰（自己和主持团队）"],
  ]);
  const extraViewer = select("额外暗骰知情人", [["", "无额外知情人"]]);
  const initFlag = el("label");
  const initCheck = input("作为先攻收集", "", "checkbox");
  add(initFlag, initCheck, document.createTextNode("作为先攻收集"));
  const rollData = () => ({
    expression: expr.value,
    label: label.value,
    system: system.value,
    ...(target.value !== "" ? { target: target.value } : {}),
    ...(system.value === "coc" ? { bonus: bonus.value } : {}),
    ...(system.value === "dnd"
      ? { advantage: advantage.value, modifier: modifier.value }
      : {}),
    ...(rollCard.value && attribute.value
      ? {
          card: rollCard.value,
          attribute: attribute.value,
          attributeMode: attributeMode.value,
        }
      : {}),
    visibility: secret.value,
    ...(secret.value === "self_gm" && extraViewer.value
      ? { audience: [extraViewer.value] }
      : {}),
    initiative: initCheck.checked,
  });
  add(
    diceForm,
    el(
      "p",
      "CoC 检定可从卡上读取技能或 SAN。D&D 选择卡上能力值或技能修正后，填写要比较的 DC。",
      "game-hint",
    ),
    expr,
    label,
    system,
    target,
    rollCard,
    attribute,
    attributeMode,
    bonus,
    advantage,
    modifier,
    secret,
    extraViewer,
    initFlag,
    button("掷骰", () => run("roll", rollData())),
  );
  const rollList = el("div", null, "game-list");
  let lastRollsSig = "";
  const contestWrap = group();
  const r1 = select("对抗第一方");
  const r2 = select("对抗第二方");
  add(
    contestWrap,
    r1,
    r2,
    button("比较对抗", () =>
      run("contest", { first: r1.value, second: r2.value }),
    ),
  );
  contestWrap.hidden = true;
  add(diceSec.el, diceForm, rollList, contestWrap);

  // 2. Combat & initiative section.
  const combatSec = section("先攻与回合");
  const gmCombatBtns = group();
  const modeBtn = button("进入战斗轮", () =>
    run("mode", {
      mode: getState().g.mode === "combat" ? "free" : "combat",
    }),
  );
  const nextBtn = button("推进下一回合", () => run("next", {}));
  const collectBtn = button("开启先攻收集", () =>
    run("collect", { enabled: !getState().g.collecting }),
  );
  add(gmCombatBtns, modeBtn, nextBtn, collectBtn);
  const reactionBadge = el("p", "", "game-badge");
  reactionBadge.hidden = true;
  const endTurnBtn = button("结束当前行动", () => run("end_turn", {}));
  endTurnBtn.hidden = true;
  const endedHint = el("p", "当前行动已结束，主持人可推进先攻。", "game-hint");
  endedHint.hidden = true;
  const initList = el("ol", null, "game-initiative");
  let lastInitSig = "";

  const gmCombatForms = group();
  const unitName = input("单位名");
  const unitScore = input("先攻值", "0", "number");
  const unitOwner = select("所属席位", [["", "NPC / 环境"]]);
  const unitController = select("代理人", [["", "主持人"]]);
  const linkedCard = select("关联 NPC 卡", [["", "不关联"]]);
  const hiddenLabel = el("label");
  const hiddenCheck = input("隐藏伏兵", "", "checkbox");
  add(hiddenLabel, hiddenCheck, document.createTextNode("隐藏伏兵"));
  const batch = el("textarea");
  batch.placeholder = "批量添加：每行“单位名,先攻值”，可在末尾加 ,隐藏";
  batch.setAttribute("aria-label", "批量先攻单位");
  const autoInitBtn = button("为所有单位代掷先攻（1d20）", () =>
    run("initiative_auto", {
      ids: getState().units.map((u) => u.id),
      expression: "1d20",
    }),
  );
  autoInitBtn.hidden = true;
  const initRollWrap = group();
  const initUnitSelect = select("先攻单位");
  const initRollSelect = select("先攻骰");
  add(
    initRollWrap,
    initUnitSelect,
    initRollSelect,
    button("将骰点录入先攻", () =>
      run("initiative_roll", {
        id: initUnitSelect.value,
        roll: initRollSelect.value,
      }),
    ),
  );
  initRollWrap.hidden = true;
  const reactionSeat = select("响应席位");
  const reactionReason = input("响应原因");
  const macroName = input("规则宏名称");
  const macroExpr = input("宏骰式", "1d20");
  const macroVisibility = select("宏可见范围", [
    ["public", "公开规则宏"],
    ["gm", "仅主持团队"],
  ]);
  add(
    gmCombatForms,
    unitName,
    unitScore,
    unitOwner,
    unitController,
    linkedCard,
    hiddenLabel,
    button("添加单位", () =>
      run("unit", {
        name: unitName.value,
        score: unitScore.value,
        seat: unitOwner.value || null,
        controller: unitController.value || null,
        card: linkedCard.value || null,
        hidden: hiddenCheck.checked,
      }),
    ),
    batch,
    button("批量添加单位", () =>
      run("unit_batch", {
        units: batch.value
          .split("\n")
          .filter((x) => x.trim())
          .map((line) => {
            const [name, score, flag] = line
              .split(/[,，]/)
              .map((x) => x.trim());
            return { name, score: score || "0", hidden: flag === "隐藏" };
          }),
      }),
    ),
    autoInitBtn,
    initRollWrap,
    reactionSeat,
    reactionReason,
    button("点名临时响应", () =>
      run("reaction", {
        seat: reactionSeat.value,
        reason: reactionReason.value,
      }),
    ),
    button("完成响应", () =>
      run("reaction", { seat: reactionSeat.value, complete: true }),
    ),
    button("返回中立主持", () => run("proxy", { id: null })),
    macroName,
    macroExpr,
    macroVisibility,
    button("保存规则宏", () =>
      run("macro", {
        name: macroName.value,
        expression: macroExpr.value,
        visibility: macroVisibility.value,
      }),
    ),
    button("删除规则宏", () =>
      run("macro", { name: macroName.value, delete: true }),
    ),
  );
  const macrosHint = el("p", "", "game-hint");
  macrosHint.hidden = true;
  add(
    combatSec.el,
    gmCombatBtns,
    reactionBadge,
    endTurnBtn,
    endedHint,
    initList,
    gmCombatForms,
    macrosHint,
  );

  // 3. Roster & character cards section.
  const rosterSec = section("角色卡与资源");
  const cardsWrap = group();
  const cardNodes = new Map();

  const renderCardBody = (box, c) => {
    const openDetails = new Set(
      Array.from(
        box.querySelectorAll("details[open][data-game-detail]"),
        (node) => node.dataset.gameDetail,
      ),
    );
    box.replaceChildren();
    add(box, el("h4", c.name + (c.npc ? " · NPC" : "")));
    if (c.appearance) add(box, el("p", "外貌：" + c.appearance));
    if (c.core) {
      const values = Object.entries(c.core)
        .map(([k, v]) => `${k}: ${v}`)
        .join(" · ");
      add(box, el("p", values || "尚未录入数值"));
    } else {
      add(
        box,
        el(
          "p",
          c.condition ||
            (c.hp != null
              ? `HP ${c.hp}${c.hpMax != null ? " / " + c.hpMax : ""}`
              : "数值未公开"),
        ),
      );
    }
    if (c.statuses?.length) {
      add(
        box,
        el(
          "p",
          "状态：" +
            c.statuses
              .map(
                (s) =>
                  `${s.name}${s.expired ? "（已到期）" : s.rounds ? `（${s.rounds}轮）` : ""}`,
              )
              .join("、"),
        ),
      );
    }
    Object.entries(c.archive || {}).forEach(([k, v]) => {
      const d = el("details");
      d.dataset.gameDetail = JSON.stringify([c.id, k]);
      d.open = openDetails.has(d.dataset.gameDetail);
      add(d, el("summary", k), el("p", v));
      box.append(d);
    });
  };

  const createMyCardWrap = group();
  const newName = input("角色名");
  add(
    createMyCardWrap,
    newName,
    button("创建我的角色卡", () =>
      run("card_create", { name: newName.value || getState().me.name }),
    ),
  );
  createMyCardWrap.hidden = true;

  const createNpcWrap = group();
  const npcName = input("NPC 名称");
  const npcId = input("NPC 单位 ID（可选）");
  const npcVisWrap = group();
  const npcSelect = select("NPC 卡");
  add(
    npcVisWrap,
    npcSelect,
    button("公开 NPC 卡外观与公开状态", () =>
      run("card_visibility", { card: npcSelect.value, public: true }),
    ),
    button("随先攻自动展示 NPC", () =>
      run("card_visibility", { card: npcSelect.value, public: false }),
    ),
  );
  npcVisWrap.hidden = true;
  add(
    createNpcWrap,
    npcName,
    npcId,
    button("创建 NPC 卡", () =>
      run("card_create", {
        name: npcName.value,
        id: npcId.value || undefined,
        seat: null,
        npc: true,
      }),
    ),
    npcVisWrap,
  );
  createNpcWrap.hidden = true;

  const cardToolsWrap = group();
  const cardSelect = select("角色卡");
  const st = input("单行录卡，如 .st 力量60敏捷50 HP12 SAN55");
  const keyInput = input("数值名称，如 HP", "HP");
  const amountInput = input("数值", "0", "number");
  const actionSelect = select("数值操作", [
    ["delta", "增减"],
    ["set", "设为"],
    ["half", "减半"],
  ]);
  const selectedCard = () =>
    getState().cards.find((c) => c.id === cardSelect.value);
  const resource = select("资源类型", [
    ["hp", "HP"],
    ["san", "SAN"],
    ["mp", "MP"],
    ["luck", "幸运"],
    ["ammo", "弹药"],
    ["slots", "法术位"],
  ]);
  const configured = input("快捷键对应数值名称，留空使用默认");
  configured.maxLength = 80;
  const resourceState = el("span", null, "game-hint");
  resourceState.setAttribute("role", "status");
  const resourceKey = () => selectedCard()?.resources?.[resource.value];
  const quickChange = (value) => {
    const existing = resourceKey();
    if (!existing) throw new Error("请先录入该资源的数值");
    return run("change", {
      card: cardSelect.value,
      change: { kind: "core", key: existing, action: "delta", value },
    });
  };
  const less = button("资源 −1", () => quickChange(-1));
  const more = button("资源 +1", () => quickChange(1));
  const updateShortcuts = (resetInput = false) => {
    const selected = selectedCard();
    const existing = resourceKey();
    if (resetInput)
      configured.value = selected?.resourceKeys?.[resource.value] || "";
    resourceState.textContent = existing
      ? `${existing}：${selected.core[existing]}`
      : "尚未录入该资源";
    less.disabled = more.disabled = !existing;
  };
  cardSelect.addEventListener("change", () => updateShortcuts(true));
  resource.addEventListener("change", () => updateShortcuts(true));

  const shortcuts = el("div", null, "game-resource");
  add(
    shortcuts,
    resource,
    resourceState,
    less,
    more,
    configured,
    button("保存资源对应数值", () =>
      run("change", {
        card: cardSelect.value,
        change: {
          kind: "resource_key",
          resource: resource.value,
          key: configured.value,
        },
      }),
    ),
  );
  const statusInput = input("状态名称");
  const roundsInput = input("持续轮数（0 为持续）", "0", "number");
  const statusVisibility = el("label");
  const publicStatus = input("向同桌公开状态", "", "checkbox");
  add(
    statusVisibility,
    publicStatus,
    document.createTextNode("向同桌公开状态"),
  );
  const appearanceInput = input("公开外貌，留空可清除");
  appearanceInput.maxLength = 2000;

  const settleWrap = group();
  const settleRoll = select("伤害或治疗骰");
  const settleDirection = select("结算方式", [
    ["damage", "扣减"],
    ["heal", "增加"],
  ]);
  add(
    settleWrap,
    settleRoll,
    settleDirection,
    button("结算骰点到数值", () =>
      run("settle", {
        card: cardSelect.value,
        roll: settleRoll.value,
        key: keyInput.value,
        direction: settleDirection.value,
      }),
    ),
  );
  settleWrap.hidden = true;

  const fieldInput = input("档案栏目，如背包、背景");
  const contentInput = el("textarea");
  contentInput.placeholder = "栏目内容";
  contentInput.setAttribute("aria-label", "栏目内容");
  const itemInput = input("物品名称，如治疗药水");
  const recipientSelect = select("分享给");
  const sourceInput = el("textarea");
  sourceInput.placeholder =
    "粘贴角色卡。支持 .st 数值行、属性与技能，以及背包、法术、背景、秘密等栏目。未识别文字存入私密导入档案。";
  sourceInput.maxLength = 30000;
  sourceInput.setAttribute("aria-label", "导入角色卡");

  add(
    cardToolsWrap,
    cardSelect,
    st,
    button("批量录卡", () =>
      run("st", { card: cardSelect.value, text: st.value }),
    ),
    el("h4", "数值与状态"),
    keyInput,
    amountInput,
    actionSelect,
    button("提交数值变更", () =>
      run("change", {
        card: cardSelect.value,
        change: {
          kind: "core",
          key: keyInput.value,
          action: actionSelect.value,
          value: amountInput.value,
        },
      }),
    ),
    shortcuts,
    statusInput,
    roundsInput,
    statusVisibility,
    button("设置状态", () =>
      run("change", {
        card: cardSelect.value,
        change: {
          kind: "status",
          name: statusInput.value,
          rounds: roundsInput.value,
          public: publicStatus.checked,
        },
      }),
    ),
    appearanceInput,
    button("更新公开外貌", () =>
      run("change", {
        card: cardSelect.value,
        change: { kind: "appearance", value: appearanceInput.value },
      }),
    ),
    button("移除状态", () =>
      run("change", {
        card: cardSelect.value,
        change: {
          kind: "status",
          name: statusInput.value,
          rounds: 0,
          remove: true,
        },
      }),
    ),
    settleWrap,
    fieldInput,
    contentInput,
    button("更新栏目", () =>
      run("change", {
        card: cardSelect.value,
        change: {
          kind: "archive",
          key: fieldInput.value,
          value: contentInput.value,
        },
      }),
    ),
    itemInput,
    button("获得物品", () =>
      run("change", {
        card: cardSelect.value,
        change: { kind: "item", action: "add", item: itemInput.value },
      }),
    ),
    button("消耗 / 移除物品", () =>
      run("change", {
        card: cardSelect.value,
        change: { kind: "item", action: "remove", item: itemInput.value },
      }),
    ),
    recipientSelect,
    button("分享栏目", () =>
      run("share", {
        card: cardSelect.value,
        key: fieldInput.value,
        seats: [recipientSelect.value],
      }),
    ),
    button("撤销栏目分享", () =>
      run("share", { card: cardSelect.value, key: fieldInput.value, seats: [] }),
    ),
    sourceInput,
    button("拆解导入", () =>
      run("import", { card: cardSelect.value, text: sourceInput.value }),
    ),
  );
  cardToolsWrap.hidden = true;
  add(rosterSec.el, cardsWrap, createMyCardWrap, createNpcWrap, cardToolsWrap);

  // 4. Local full character card section.
  const localSec = section("本地完整角色卡");
  localSec.el.hidden = true;
  const getMyCard = () => {
    const { cards, me } = getState();
    return cards.find(
      (c) => c.seat === me.id && !c.npc && c.core && c.archiveVersion,
    );
  };
  const localWriteWrap = group();
  const fileInput = document.createElement("input");
  fileInput.type = "file";
  fileInput.accept = ".json,application/json";
  fileInput.setAttribute("aria-label", "读取本地完整卡");
  const selectedFile = el("span", "尚未选择文件", "game-hint");
  fileInput.addEventListener("change", () => {
    const card = getMyCard();
    const picked = fileInput.files?.[0];
    if (card && picked) {
      chosenFiles.set(card.id, picked);
      selectedFile.textContent = picked.name;
    }
  });
  let dirButton = null;
  const updateDirButtonLabel = () => {
    if (!dirButton) return;
    const card = getMyCard();
    dirButton.textContent =
      card && bindings.has(card.id) ? "重新选择同步目录" : "选择目录并自动同步";
  };

  async function refreshFiles() {
    for (const card of latestView.game?.cards || []) {
      const binding = bindings.get(card.id);
      if (!binding || !card.core || !card.archiveVersion) continue;
      try {
        const text = await (await binding.handle.getFile()).text();
        if (text !== binding.baseline) {
          bindings.delete(card.id);
          updateDirButtonLabel();
          notify?.(
            `本地角色卡 ${card.name} 已被修改，自动同步已暂停；请导入本地卡或重新选择目录。`,
          );
          continue;
        }
        const next = snapshot(card);
        if (next !== text) {
          await writeFile(binding.handle, next);
          binding.baseline = next;
        }
      } catch (error) {
        bindings.delete(card.id);
        updateDirButtonLabel();
        notify?.(`本地角色卡同步已暂停：${error.message || error}`);
      }
    }
  }

  add(
    localWriteWrap,
    fileInput,
    selectedFile,
    button("提交本地档案修改", async () => {
      const myCard = getMyCard();
      if (!myCard) throw new Error("角色卡已不可用");
      const selected = chosenFiles.get(myCard.id);
      if (!selected) throw new Error("请先选择本地角色卡 JSON");
      let parsed;
      try {
        parsed = JSON.parse(await selected.text());
      } catch {
        throw new Error("本地文件不是有效 JSON");
      }
      if (
        parsed.format !== "loreport-card-v1" ||
        parsed.card !== myCard.id ||
        typeof parsed.archiveVersion !== "string" ||
        !parsed.archive ||
        typeof parsed.archive !== "object" ||
        Array.isArray(parsed.archive)
      )
        throw new Error("文件格式或角色不匹配");
      await run("card_sync", {
        card: myCard.id,
        base: parsed.archiveVersion,
        archive: parsed.archive,
      });
      notify?.("已提交本地档案；如房间启用审核，主持通过后才会生效。");
    }),
  );
  if ("showDirectoryPicker" in window) {
    dirButton = button("选择目录并自动同步", async () => {
      const dir = await window.showDirectoryPicker({ mode: "readwrite" });
      const current = getMyCard();
      if (!current?.archiveVersion) throw new Error("角色卡已不可用");
      let handle,
        existed = true;
      try {
        handle = await dir.getFileHandle(filename(current));
      } catch (error) {
        if (error.name !== "NotFoundError") throw error;
        existed = false;
        handle = await dir.getFileHandle(filename(current), { create: true });
      }
      if (!existed) {
        if ((await handle.getFile()).size !== 0)
          throw new Error("目录中的角色卡刚刚发生变化，未覆盖");
        const fresh = snapshot(current);
        await writeFile(handle, fresh);
        bindings.set(current.id, { handle, baseline: fresh });
      } else {
        const text = await (await handle.getFile()).text();
        let existing;
        try {
          existing = JSON.parse(text);
        } catch {
          throw new Error(
            "目录中已有无法解析的卡文件，未覆盖；请先备份或导入",
          );
        }
        if (
          existing.format !== "loreport-card-v1" ||
          existing.card !== current.id ||
          existing.archiveVersion !== current.archiveVersion ||
          !archiveEqual(existing.archive, current.archive) ||
          !coreEqual(existing.core, current.core)
        )
          throw new Error(
            "目录中已有不同的本地修改，未覆盖；请先导入并处理冲突",
          );
        bindings.set(current.id, { handle, baseline: text });
      }
      updateDirButtonLabel();
      notify?.("目录同步已开启；检测到外部修改时会暂停。");
      syncQueue = syncQueue.then(() => refreshFiles());
    });
    add(
      localWriteWrap,
      dirButton,
      el("p", "目录授权只在当前页面有效；重新打开后请重新选择。", "game-hint"),
    );
  } else {
    add(
      localWriteWrap,
      el(
        "p",
        "当前浏览器不支持目录同步，请使用下载和导入进行手动同步。",
        "game-hint",
      ),
    );
  }
  add(
    localSec.el,
    el(
      "p",
      "下载完整卡以离线保存；导入离线修改时会校验版本。数值以服务器为准，导入只更新文字档案。",
      "game-hint",
    ),
    button("下载完整卡", () => {
      const myCard = getMyCard();
      if (!myCard) return;
      const blob = new Blob([snapshot(myCard)], {
        type: "application/json;charset=utf-8",
      });
      const url = URL.createObjectURL(blob),
        link = document.createElement("a");
      link.href = url;
      link.download = filename(myCard);
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    }),
    localWriteWrap,
  );

  // 5. Pending review section.
  const pendingSec = section("待审核变更");
  pendingSec.el.hidden = true;
  const pendingWrap = group();
  pendingSec.el.append(pendingWrap);
  let lastPendingSig = "";

  // 6. Ledger section.
  const ledgerSec = section("变动台账");
  ledgerSec.el.hidden = true;
  const ledgerWrap = group();
  ledgerSec.el.append(ledgerWrap);
  const ledgerNodes = new Map();

  const buildLedgerNode = (item) => {
    if (item.hasDetail) {
      const detail = el("details", null, "game-ledger-detail");
      detail.dataset.gameDetail = `ledger-${item.id}`;
      add(detail, el("summary", item.title), el("pre", item.detailText));
      return detail;
    }
    return el("p", item.title);
  };
  const updateLedgerNode = (node, item) => {
    if (item.hasDetail && node.tagName === "DETAILS") {
      node.querySelector("summary").textContent = item.title;
      node.querySelector("pre").textContent = item.detailText;
    } else if (!item.hasDetail && node.tagName === "P") {
      node.textContent = item.title;
    } else {
      const replacement = buildLedgerNode(item);
      node.replaceWith(replacement);
      ledgerNodes.get(String(item.id)).el = replacement;
    }
  };

  function syncDom() {
    const {
      view,
      g,
      seats,
      me,
      cards,
      units,
      rolls,
      writable,
      gmCombat,
      gmCards,
    } = getState();

    const rule = view.settings?.rule;
    if (rule !== lastRule) {
      lastRule = rule;
      system.value = ruleToSystem(rule);
    }
    updateDiceRule();

    const cardOptions = cards.filter((c) => c.core).map((c) => [c.id, c.name]);
    const unitOptions = units.map((u) => [u.id, u.name]);
    const rollOptions = rolls.map((r) => [
      r.id,
      `${r.label || r.expression}: ${r.total}`,
    ]);
    const seatOptions = seats.map((s) => [s.id, s.name]);
    const npcCardOptions = cards
      .filter((c) => c.npc && c.core)
      .map((c) => [c.id, c.name]);

    // Header.
    modeBadge.textContent =
      g.mode === "combat" ? `战斗中 · 第 ${g.round || 1} 轮` : "自由叙事";
    archivedHint.hidden = !view.archived;

    // 1. Dice section.
    diceSec.heading.textContent = writable ? "权威掷骰" : "骰点记录";
    diceForm.hidden = !writable;
    if (writable) {
      syncSelect(rollCard, [["", "使用手动目标值"], ...cardOptions]);
      syncSelect(secret, [
        ["public", "公开"],
        ["self_gm", "暗骰（自己和主持团队）"],
        ...(me.role === "kp" ? [["kp_only", "全隐（仅主主持）"]] : []),
      ]);
      syncSelect(extraViewer, [["", "无额外知情人"], ...seatOptions]);
    }

    const recentRolls = rolls.slice(-12).reverse();
    const rollsSig = JSON.stringify(recentRolls);
    if (rollsSig !== lastRollsSig) {
      lastRollsSig = rollsSig;
      rollList.replaceChildren(
        ...recentRolls.map((r) =>
          el(
            "div",
            `${r.label || r.expression}：${r.total}${r.target != null ? " / 目标 " + r.target : ""}${r.result ? " · " + r.result : ""}${r.audience ? " 🔒" : ""} · ${r.detail.map((d) => (d.values ? d.values.join(", ") : d.candidates ? "候选 " + d.candidates.join(", ") : (d.modifier ?? ""))).join("；")}`,
          ),
        ),
      );
    }

    const showContest = writable && rolls.length >= 2;
    contestWrap.hidden = !showContest;
    if (showContest) {
      syncSelect(r1, rollOptions, 0);
      syncSelect(r2, rollOptions, 1);
    }

    // 2. Combat section.
    gmCombatBtns.hidden = !gmCombat;
    if (gmCombat) {
      modeBtn.textContent = g.mode === "combat" ? "结束战斗轮" : "进入战斗轮";
      collectBtn.textContent = g.collecting ? "结束先攻收集" : "开启先攻收集";
    }
    reactionBadge.hidden = !g.reaction;
    if (g.reaction) {
      const targetName =
        seats.find((s) => s.id === g.reaction.seat)?.name || g.reaction.seat;
      reactionBadge.textContent = `临时响应：${targetName} ${g.reaction.reason || ""}`;
    }
    const currentUnit = units.find((u) => u.id === g.current);
    endTurnBtn.hidden = !(
      writable &&
      g.mode === "combat" &&
      currentUnit &&
      !g.ended &&
      (gmCombat ||
        currentUnit.seat === me.id ||
        currentUnit.controller === me.id)
    );
    endedHint.hidden = !g.ended;

    const initSig = JSON.stringify([
      units,
      g.current,
      gmCombat,
      writable,
      me.id,
    ]);
    if (initSig !== lastInitSig) {
      lastInitSig = initSig;
      initList.replaceChildren(
        ...units.map((u, i) => {
          const row = el("li", null, u.id === g.current ? "game-current" : "");
          add(
            row,
            el(
              "span",
              `${u.name} · ${u.score}${u.hidden ? " 🔒" : ""}${!u.active ? " · 退场" : ""}`,
            ),
          );
          if (gmCombat) {
            add(
              row,
              button("点名", () => run("focus", { id: u.id })),
              button(u.active ? "退场" : "加入", () =>
                run("unit", { ...u, active: !u.active }),
              ),
              button(u.hidden ? "现身" : "隐藏", () =>
                run("unit", { ...u, hidden: !u.hidden }),
              ),
              button("移除", () => run("unit_remove", { id: u.id })),
            );
            if (i > 0) {
              add(
                row,
                button("↑", () => {
                  const ids = getState().units.map((x) => x.id);
                  [ids[i - 1], ids[i]] = [ids[i], ids[i - 1]];
                  return run("order", { ids });
                }),
              );
            }
            if (i < units.length - 1) {
              add(
                row,
                button("↓", () => {
                  const ids = getState().units.map((x) => x.id);
                  [ids[i + 1], ids[i]] = [ids[i], ids[i + 1]];
                  return run("order", { ids });
                }),
              );
            }
          }
          if (
            writable &&
            (gmCombat || u.controller === me.id) &&
            u.id === g.current
          ) {
            add(
              row,
              button("代理此单位", () => run("proxy", { id: u.id })),
            );
          }
          return row;
        }),
      );
    }

    gmCombatForms.hidden = !gmCombat;
    if (gmCombat) {
      syncSelect(unitOwner, [["", "NPC / 环境"], ...seatOptions]);
      syncSelect(unitController, [["", "主持人"], ...seatOptions]);
      syncSelect(linkedCard, [["", "不关联"], ...npcCardOptions]);
      autoInitBtn.hidden = !units.length;
      const showInitRoll = Boolean(units.length && rolls.length);
      initRollWrap.hidden = !showInitRoll;
      if (showInitRoll) {
        syncSelect(initUnitSelect, unitOptions);
        syncSelect(initRollSelect, rollOptions);
      }
      syncSelect(reactionSeat, seatOptions);
    }
    const macroEntries = Object.entries(g.macros || {});
    macrosHint.hidden = !macroEntries.length;
    if (macroEntries.length) {
      macrosHint.textContent =
        "规则宏：" +
        macroEntries.map(([name, exprText]) => `${name} = ${exprText}`).join("；");
    }

    // 3. Roster section (keyed cards preserve <details> state).
    syncKeyedList(
      cardsWrap,
      cardNodes,
      cards,
      (c) => c.id,
      (c) => JSON.stringify(c),
      (c) => {
        const box = el("article", null, "game-card");
        renderCardBody(box, c);
        return box;
      },
      renderCardBody,
    );

    createMyCardWrap.hidden = !(writable && !cards.some((c) => c.id === me.id));
    createNpcWrap.hidden = !(writable && gmCards);
    if (writable && gmCards) {
      npcVisWrap.hidden = !npcCardOptions.length;
      if (npcCardOptions.length) syncSelect(npcSelect, npcCardOptions);
    }

    const showCardTools = writable && cardOptions.length > 0;
    cardToolsWrap.hidden = !showCardTools;
    if (showCardTools) {
      const cardChanged = syncSelect(cardSelect, cardOptions);
      syncSelect(recipientSelect, seatOptions);
      settleWrap.hidden = !rolls.length;
      if (rolls.length) syncSelect(settleRoll, rollOptions);
      updateShortcuts(!cardToolsInitialized || cardChanged);
      cardToolsInitialized = true;
    } else {
      cardToolsInitialized = false;
    }

    // 4. Local full card section.
    const myCard = getMyCard();
    localSec.el.hidden = !(myCard && me.kind === "human");
    if (!localSec.el.hidden) {
      localWriteWrap.hidden = !writable;
      selectedFile.textContent =
        chosenFiles.get(myCard.id)?.name || "尚未选择文件";
      updateDirButtonLabel();
    }

    // 5. Pending requests section.
    const pendingItems = gmCards
      ? (g.requests || []).filter((r) => r.status === "pending")
      : [];
    pendingSec.el.hidden = !pendingItems.length;
    const pendingSig = JSON.stringify([writable, pendingItems]);
    if (pendingSig !== lastPendingSig) {
      lastPendingSig = pendingSig;
      pendingWrap.replaceChildren(
        ...pendingItems.flatMap((r) => [
          el("p", `${r.card}：${JSON.stringify(r.change)}`),
          ...(writable
            ? [
                button("通过", () =>
                  run("review", { id: r.id, approve: true }),
                ),
                button("拒绝", () =>
                  run("review", { id: r.id, approve: false }),
                ),
              ]
            : []),
        ]),
      );
    }

    // 6. Ledger section (keyed entries preserve <details> state).
    const recentLedger = (g.ledger || []).slice(-20).reverse();
    ledgerSec.el.hidden = !recentLedger.length;
    if (recentLedger.length) {
      const cardNames = new Map(cards.map((c) => [c.id, c.name]));
      const seatNames = new Map(seats.map((s) => [s.id, s.name]));
      const ledgerItems = recentLedger.map((x) => {
        const name = cardNames.get(x.card) || x.card;
        const actor = seatNames.get(x.actor) || x.actor;
        const hasDetail = Boolean(x.detail && Object.keys(x.detail).length);
        return {
          id: x.id,
          title: `${name} · ${x.action} · ${actor}`,
          hasDetail,
          detailText: hasDetail ? JSON.stringify(x.detail, null, 2) : "",
        };
      });
      syncKeyedList(
        ledgerWrap,
        ledgerNodes,
        ledgerItems,
        (item) => item.id,
        (item) => JSON.stringify(item),
        buildLedgerNode,
        updateLedgerNode,
      );
    }
  }

  function update(view) {
    latestView = view || {};
    syncQueue = syncQueue.then(() => refreshFiles());
    const sig = JSON.stringify([
      latestView.game,
      latestView.archived,
      latestView.kind,
      latestView.settings?.rule,
      latestView.me,
      (latestView.seats || []).map((s) => [s.id, s.name]),
    ]);
    if (sig !== lastPanelSig) {
      lastPanelSig = sig;
      dirty = true;
    }
    if (!container.hidden && dirty) {
      dirty = false;
      syncDom();
    }
  }

  update(ctx.view || {});
  return {
    update,
    destroy() {
      bindings.clear();
      chosenFiles.clear();
      cardNodes.clear();
      ledgerNodes.clear();
      container.replaceChildren();
    },
  };
}
