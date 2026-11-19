// Combat and character tools. All user content is inserted through textContent.
export function renderGame(container, ctx) {
  const { act, notify } = ctx;
  // A binding remembers the exact last observed bytes. Never overwrite a file
  // whose bytes changed outside this panel. Directory access is session-only.
  const bindings = new Map();
  const chosenFiles = new Map();
  let syncQueue = Promise.resolve();
  let latestView = ctx.view || {};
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
  async function refreshFiles() {
    for (const card of latestView.game?.cards || []) {
      const binding = bindings.get(card.id);
      if (!binding || !card.core || !card.archiveVersion) continue;
      try {
        const text = await (await binding.handle.getFile()).text();
        if (text !== binding.baseline) {
          bindings.delete(card.id);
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
        notify?.(`本地角色卡同步已暂停：${error.message || error}`);
      }
    }
  }
  function draw(view) {
    const ruleChanged = latestView.settings?.rule !== view.settings?.rule;
    latestView = view;
    syncQueue = syncQueue.then(() => refreshFiles());
    const previous = [...container.querySelectorAll("input, textarea, select")]
      .filter((n) => n.type !== "file")
      .map((n) => ({
        key: n.getAttribute("aria-label") || n.placeholder,
        value: n.value,
        checked: n.checked,
        focused: n === document.activeElement,
        start: n.selectionStart,
        end: n.selectionEnd,
      }));
    const openDetails = new Set(
      Array.from(
        container.querySelectorAll("details[open][data-game-detail]"),
        (node) => node.dataset.gameDetail,
      ),
    );
    container.replaceChildren();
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
    const section = (title) => {
      const s = el("section", null, "game-section");
      add(s, el("h3", title));
      container.append(s);
      return s;
    };
    const input = (placeholder, value = "", type = "text") => {
      const n = el("input");
      n.placeholder = placeholder;
      n.value = value;
      n.type = type;
      n.setAttribute("aria-label", placeholder);
      return n;
    };
    const select = (label, options) => {
      const n = el("select");
      n.setAttribute("aria-label", label);
      options.forEach(([v, t]) => {
        const o = el("option", t);
        o.value = v;
        n.append(o);
      });
      return n;
    };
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
    const writable =
      !view.archived && view.kind !== "lounge" && me.role !== "observer";
    const run = (op, data) => {
      if (!writable || latestView.archived)
        throw new Error("当前仅可查阅战役档案");
      return act("game." + op, data);
    };
    const gmCombat = writable && permitted("combat"),
      gmCards = permitted("cards");
    const cardChoices = () =>
      cards.filter((c) => c.core).map((c) => [c.id, c.name]);
    const unitChoices = () => units.map((u) => [u.id, u.name]);
    const rollChoices = () =>
      rolls.map((r) => [r.id, `${r.label || r.expression}: ${r.total}`]);
    const seatChoices = () => seats.map((s) => [s.id, s.name]);
    container.classList.add("game-panel");
    const heading = el("div", null, "game-heading");
    add(
      heading,
      el("h2", "战斗与角色"),
      el(
        "span",
        g.mode === "combat" ? `战斗中 · 第 ${g.round || 1} 轮` : "自由叙事",
        "game-badge",
      ),
    );
    container.append(heading);
    if (view.archived)
      container.append(
        el("p", "战役已封存，可查阅角色卡、骰点、战斗和台账。", "game-hint"),
      );

    const dice = section(writable ? "权威掷骰" : "骰点记录");
    let updateDiceRule;
    if (writable) {
      const expr = input("骰式，如 2d6+3", "1d20");
      const label = input("用途，如伤害、先攻");
      const system = select("规则", [
        ["generic", "普通（目标值及以上）"],
        ["coc", "CoC 百分检定"],
        ["dnd", "D&D 检定"],
      ]);
      const rule = String(view.settings?.rule || "").toLowerCase();
      system.value = /coc|克苏鲁|克蘇魯/.test(rule)
        ? "coc"
        : /dnd|d&d|dungeons|龙与地下城|龍與地下城/.test(rule)
          ? "dnd"
          : "generic";
      const target = input("目标值 / DC（可选）", "", "number");
      const rollCard = select("检定角色", [
        ["", "使用手动目标值"],
        ...cardChoices(),
      ]);
      const attribute = input("角色属性名（如 侦查、SAN）");
      const attributeMode = select("D&D 卡上数值类型", [
        ["score", "能力值，计算修正"],
        ["modifier", "直接使用技能修正"],
      ]);
      updateDiceRule = () => {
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
        ...(me.role === "kp" ? [["kp_only", "全隐（仅主主持）"]] : []),
      ]);
      const extraViewer = select("额外暗骰知情人", [
        ["", "无额外知情人"],
        ...seatChoices(),
      ]);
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
        dice,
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
    }
    const rollList = el("div", null, "game-list");
    [...rolls]
      .slice(-12)
      .reverse()
      .forEach((r) =>
        add(
          rollList,
          el(
            "div",
            `${r.label || r.expression}：${r.total}${r.target != null ? " / 目标 " + r.target : ""}${r.result ? " · " + r.result : ""}${r.audience ? " 🔒" : ""} · ${r.detail.map((d) => (d.values ? d.values.join(", ") : d.candidates ? "候选 " + d.candidates.join(", ") : (d.modifier ?? ""))).join("；")}`,
          ),
        ),
      );
    add(dice, rollList);
    if (writable && rolls.length >= 2) {
      const r1 = select("对抗第一方", rollChoices()),
        r2 = select("对抗第二方", rollChoices());
      r2.selectedIndex = 1;
      add(
        dice,
        r1,
        r2,
        button("比较对抗", () =>
          run("contest", { first: r1.value, second: r2.value }),
        ),
      );
    }

    const combat = section("先攻与回合");
    if (gmCombat) {
      add(
        combat,
        button(g.mode === "combat" ? "结束战斗轮" : "进入战斗轮", () =>
          run("mode", { mode: g.mode === "combat" ? "free" : "combat" }),
        ),
        button("推进下一回合", () => run("next", {})),
        button(g.collecting ? "结束先攻收集" : "开启先攻收集", () =>
          run("collect", { enabled: !g.collecting }),
        ),
      );
    }
    if (g.reaction)
      add(
        combat,
        el(
          "p",
          `临时响应：${seats.find((s) => s.id === g.reaction.seat)?.name || g.reaction.seat} ${g.reaction.reason || ""}`,
          "game-badge",
        ),
      );
    const currentUnit = units.find((u) => u.id === g.current);
    if (
      writable &&
      g.mode === "combat" &&
      currentUnit &&
      !g.ended &&
      (gmCombat ||
        currentUnit.seat === me.id ||
        currentUnit.controller === me.id)
    )
      add(
        combat,
        button("结束当前行动", () => run("end_turn", {})),
      );
    if (g.ended)
      add(combat, el("p", "当前行动已结束，主持人可推进先攻。", "game-hint"));
    const list = el("ol", null, "game-initiative");
    units.forEach((u, i) => {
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
        if (i > 0)
          add(
            row,
            button("↑", () => {
              const ids = units.map((x) => x.id);
              [ids[i - 1], ids[i]] = [ids[i], ids[i - 1]];
              return run("order", { ids });
            }),
          );
        if (i < units.length - 1)
          add(
            row,
            button("↓", () => {
              const ids = units.map((x) => x.id);
              [ids[i + 1], ids[i]] = [ids[i], ids[i + 1]];
              return run("order", { ids });
            }),
          );
      }
      if (
        writable &&
        (gmCombat || u.controller === me.id) &&
        u.id === g.current
      )
        add(
          row,
          button("代理此单位", () => run("proxy", { id: u.id })),
        );
      list.append(row);
    });
    add(combat, list);
    if (gmCombat) {
      const name = input("单位名");
      const score = input("先攻值", "0", "number");
      const owner = select("所属席位", [["", "NPC / 环境"], ...seatChoices()]);
      const controller = select("代理人", [["", "主持人"], ...seatChoices()]);
      const linkedCard = select("关联 NPC 卡", [
        ["", "不关联"],
        ...cards.filter((c) => c.npc && c.core).map((c) => [c.id, c.name]),
      ]);
      const hidden = el("label");
      const hc = input("隐藏伏兵", "", "checkbox");
      add(hidden, hc, document.createTextNode("隐藏伏兵"));
      add(
        combat,
        name,
        score,
        owner,
        controller,
        linkedCard,
        hidden,
        button("添加单位", () =>
          run("unit", {
            name: name.value,
            score: score.value,
            seat: owner.value || null,
            controller: controller.value || null,
            card: linkedCard.value || null,
            hidden: hc.checked,
          }),
        ),
      );
      const batch = el("textarea");
      batch.placeholder = "批量添加：每行“单位名,先攻值”，可在末尾加 ,隐藏";
      batch.setAttribute("aria-label", "批量先攻单位");
      add(
        combat,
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
      );
      if (units.length)
        add(
          combat,
          button("为所有单位代掷先攻（1d20）", () =>
            run("initiative_auto", {
              ids: units.map((u) => u.id),
              expression: "1d20",
            }),
          ),
        );
      if (units.length && rolls.length) {
        const u = select("先攻单位", unitChoices()),
          r = select("先攻骰", rollChoices());
        add(
          combat,
          u,
          r,
          button("将骰点录入先攻", () =>
            run("initiative_roll", { id: u.value, roll: r.value }),
          ),
        );
      }
      const rs = select("响应席位", seatChoices()),
        reason = input("响应原因");
      add(
        combat,
        rs,
        reason,
        button("点名临时响应", () =>
          run("reaction", { seat: rs.value, reason: reason.value }),
        ),
        button("完成响应", () =>
          run("reaction", { seat: rs.value, complete: true }),
        ),
        button("返回中立主持", () => run("proxy", { id: null })),
      );
      const macroName = input("规则宏名称"),
        macroExpr = input("宏骰式", "1d20");
      const macroVisibility = select("宏可见范围", [
        ["public", "公开规则宏"],
        ["gm", "仅主持团队"],
      ]);
      add(
        combat,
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
    }
    if (Object.keys(g.macros || {}).length)
      add(
        combat,
        el(
          "p",
          "规则宏：" +
            Object.entries(g.macros)
              .map(([name, expr]) => `${name} = ${expr}`)
              .join("；"),
          "game-hint",
        ),
      );

    const roster = section("角色卡与资源");
    cards.forEach((c) => {
      const box = el("article", null, "game-card");
      add(box, el("h4", c.name + (c.npc ? " · NPC" : "")));
      if (c.appearance) add(box, el("p", "外貌：" + c.appearance));
      if (c.core) {
        const values = Object.entries(c.core)
          .map(([k, v]) => `${k}: ${v}`)
          .join(" · ");
        add(box, el("p", values || "尚未录入数值"));
      } else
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
      if (c.statuses?.length)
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
      Object.entries(c.archive || {}).forEach(([k, v]) => {
        const d = el("details");
        d.dataset.gameDetail = JSON.stringify([c.id, k]);
        d.open = openDetails.has(d.dataset.gameDetail);
        add(d, el("summary", k), el("p", v));
        box.append(d);
      });
      roster.append(box);
    });
    const newName = input("角色名");
    if (writable && !cards.some((c) => c.id === me.id))
      add(
        roster,
        newName,
        button("创建我的角色卡", () =>
          run("card_create", { name: newName.value || me.name }),
        ),
      );
    if (writable && gmCards) {
      const npcName = input("NPC 名称");
      const npcId = input("NPC 单位 ID（可选）");
      add(
        roster,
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
      );
      const npcs = cards.filter((c) => c.npc && c.core);
      if (npcs.length) {
        const npc = select(
          "NPC 卡",
          npcs.map((c) => [c.id, c.name]),
        );
        add(
          roster,
          npc,
          button("公开 NPC 卡外观与公开状态", () =>
            run("card_visibility", { card: npc.value, public: true }),
          ),
          button("随先攻自动展示 NPC", () =>
            run("card_visibility", { card: npc.value, public: false }),
          ),
        );
      }
    }
    let updateShortcuts;
    if (writable && cardChoices().length) {
      const card = select("角色卡", cardChoices());
      const st = input("单行录卡，如 .st 力量60敏捷50 HP12 SAN55");
      add(
        roster,
        card,
        st,
        button("批量录卡", () =>
          run("st", { card: card.value, text: st.value }),
        ),
      );
      const key = input("数值名称，如 HP", "HP"),
        amount = input("数值", "0", "number");
      const action = select("数值操作", [
        ["delta", "增减"],
        ["set", "设为"],
        ["half", "减半"],
      ]);
      const selectedCard = () => cards.find((c) => c.id === card.value);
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
          card: card.value,
          change: { kind: "core", key: existing, action: "delta", value },
        });
      };
      const less = button("资源 −1", () => quickChange(-1));
      const more = button("资源 +1", () => quickChange(1));
      updateShortcuts = (resetInput = false) => {
        const selected = selectedCard();
        const existing = resourceKey();
        if (resetInput)
          configured.value = selected?.resourceKeys?.[resource.value] || "";
        resourceState.textContent = existing
          ? `${existing}：${selected.core[existing]}`
          : "尚未录入该资源";
        less.disabled = more.disabled = !existing;
      };
      card.addEventListener("change", () => updateShortcuts(true));
      resource.addEventListener("change", () => updateShortcuts(true));
      add(
        roster,
        el("h4", "数值与状态"),
        key,
        amount,
        action,
        button("提交数值变更", () =>
          run("change", {
            card: card.value,
            change: {
              kind: "core",
              key: key.value,
              action: action.value,
              value: amount.value,
            },
          }),
        ),
      );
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
            card: card.value,
            change: {
              kind: "resource_key",
              resource: resource.value,
              key: configured.value,
            },
          }),
        ),
      );
      roster.append(shortcuts);
      const status = input("状态名称"),
        rounds = input("持续轮数（0 为持续）", "0", "number");
      const statusVisibility = el("label");
      const publicStatus = input("向同桌公开状态", "", "checkbox");
      add(
        statusVisibility,
        publicStatus,
        document.createTextNode("向同桌公开状态"),
      );
      const appearance = input("公开外貌，留空可清除");
      appearance.maxLength = 2000;
      add(
        roster,
        status,
        rounds,
        statusVisibility,
        button("设置状态", () =>
          run("change", {
            card: card.value,
            change: {
              kind: "status",
              name: status.value,
              rounds: rounds.value,
              public: publicStatus.checked,
            },
          }),
        ),
        appearance,
        button("更新公开外貌", () =>
          run("change", {
            card: card.value,
            change: { kind: "appearance", value: appearance.value },
          }),
        ),
        button("移除状态", () =>
          run("change", {
            card: card.value,
            change: {
              kind: "status",
              name: status.value,
              rounds: 0,
              remove: true,
            },
          }),
        ),
      );
      if (rolls.length) {
        const r = select("伤害或治疗骰", rollChoices()),
          direction = select("结算方式", [
            ["damage", "扣减"],
            ["heal", "增加"],
          ]);
        add(
          roster,
          r,
          direction,
          button("结算骰点到数值", () =>
            run("settle", {
              card: card.value,
              roll: r.value,
              key: key.value,
              direction: direction.value,
            }),
          ),
        );
      }
      const field = input("档案栏目，如背包、背景"),
        content = el("textarea");
      content.placeholder = "栏目内容";
      content.setAttribute("aria-label", "栏目内容");
      add(
        roster,
        field,
        content,
        button("更新栏目", () =>
          run("change", {
            card: card.value,
            change: { kind: "archive", key: field.value, value: content.value },
          }),
        ),
      );
      const item = input("物品名称，如治疗药水");
      add(
        roster,
        item,
        button("获得物品", () =>
          run("change", {
            card: card.value,
            change: { kind: "item", action: "add", item: item.value },
          }),
        ),
        button("消耗 / 移除物品", () =>
          run("change", {
            card: card.value,
            change: { kind: "item", action: "remove", item: item.value },
          }),
        ),
      );
      const recipient = select("分享给", seatChoices());
      add(
        roster,
        recipient,
        button("分享栏目", () =>
          run("share", {
            card: card.value,
            key: field.value,
            seats: [recipient.value],
          }),
        ),
        button("撤销栏目分享", () =>
          run("share", { card: card.value, key: field.value, seats: [] }),
        ),
      );
      const source = el("textarea");
      source.placeholder =
        "粘贴角色卡。支持 .st 数值行、属性与技能，以及背包、法术、背景、秘密等栏目。未识别文字存入私密导入档案。";
      source.maxLength = 30000;
      source.setAttribute("aria-label", "导入角色卡");
      add(
        roster,
        source,
        button("拆解导入", () =>
          run("import", { card: card.value, text: source.value }),
        ),
      );
    }
    const myCard = cards.find(
      (c) => c.seat === me.id && !c.npc && c.core && c.archiveVersion,
    );
    if (myCard && me.kind === "human") {
      const local = section("本地完整角色卡");
      add(
        local,
        el(
          "p",
          "下载完整卡以离线保存；导入离线修改时会校验版本。数值以服务器为准，导入只更新文字档案。",
          "game-hint",
        ),
      );
      add(
        local,
        button("下载完整卡", () => {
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
      );
      if (writable) {
        const file = document.createElement("input");
        file.type = "file";
        file.accept = ".json,application/json";
        file.setAttribute("aria-label", "读取本地完整卡");
        const selectedFile = el(
          "span",
          chosenFiles.get(myCard.id)?.name || "尚未选择文件",
          "game-hint",
        );
        file.addEventListener("change", () => {
          const picked = file.files?.[0];
          if (picked) {
            chosenFiles.set(myCard.id, picked);
            selectedFile.textContent = picked.name;
          }
        });
        add(
          local,
          file,
          selectedFile,
          button("提交本地档案修改", async () => {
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
          add(
            local,
            button(
              bindings.has(myCard.id)
                ? "重新选择同步目录"
                : "选择目录并自动同步",
              async () => {
                const dir = await window.showDirectoryPicker({
                  mode: "readwrite",
                });
                const current = (latestView.game?.cards || []).find(
                  (c) => c.id === myCard.id,
                );
                if (!current?.archiveVersion) throw new Error("角色卡已不可用");
                let handle,
                  existed = true;
                try {
                  handle = await dir.getFileHandle(filename(current));
                } catch (error) {
                  if (error.name !== "NotFoundError") throw error;
                  existed = false;
                  handle = await dir.getFileHandle(filename(current), {
                    create: true,
                  });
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
                notify?.("目录同步已开启；检测到外部修改时会暂停。");
                syncQueue = syncQueue.then(() => refreshFiles());
              },
            ),
          );
          add(
            local,
            el(
              "p",
              "目录授权只在当前页面有效；重新打开后请重新选择。",
              "game-hint",
            ),
          );
        } else
          add(
            local,
            el(
              "p",
              "当前浏览器不支持目录同步，请使用下载和导入进行手动同步。",
              "game-hint",
            ),
          );
      }
    }
    if (gmCards && (g.requests || []).some((r) => r.status === "pending")) {
      const pending = section("待审核变更");
      g.requests
        .filter((r) => r.status === "pending")
        .forEach((r) => {
          add(pending, el("p", `${r.card}：${JSON.stringify(r.change)}`));
          if (writable)
            add(
              pending,
              button("通过", () => run("review", { id: r.id, approve: true })),
              button("拒绝", () => run("review", { id: r.id, approve: false })),
            );
        });
    }
    if ((g.ledger || []).length) {
      const ledger = section("变动台账");
      [...g.ledger]
        .slice(-20)
        .reverse()
        .forEach((x) => {
          const name = cards.find((c) => c.id === x.card)?.name || x.card;
          const actor = seats.find((s) => s.id === x.actor)?.name || x.actor;
          const title = `${name} · ${x.action} · ${actor}`;
          if (x.detail && Object.keys(x.detail).length) {
            const detail = el("details", null, "game-ledger-detail");
            detail.dataset.gameDetail = `ledger-${x.id}`;
            detail.open = openDetails.has(detail.dataset.gameDetail);
            add(
              detail,
              el("summary", title),
              el("pre", JSON.stringify(x.detail, null, 2)),
            );
            ledger.append(detail);
          } else add(ledger, el("p", title));
        });
    }
    [...container.querySelectorAll("input, textarea, select")]
      .filter((n) => n.type !== "file")
      .forEach((n) => {
        const key = n.getAttribute("aria-label") || n.placeholder;
        if (key === "规则" && ruleChanged) return;
        const old = previous.find((x) => x.key === key);
        if (!old) return;
        if (
          n.tagName !== "SELECT" ||
          [...n.options].some((o) => o.value === old.value)
        )
          n.value = old.value;
        if (n.type === "checkbox") n.checked = old.checked;
        if (old.focused) {
          n.focus();
          if (old.start != null && n.setSelectionRange) {
            try {
              n.setSelectionRange(old.start, old.end);
            } catch {}
          }
        }
      });
    updateDiceRule?.();
    if (updateShortcuts) {
      updateShortcuts(
        !previous.some(
          (field) => field.key === "快捷键对应数值名称，留空使用默认",
        ),
      );
    }
  }
  draw(ctx.view || {});
  return {
    update: draw,
    destroy() {
      bindings.clear();
      chosenFiles.clear();
      container.replaceChildren();
    },
  };
}
