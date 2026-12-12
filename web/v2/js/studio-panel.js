/**
 * Loreport V2 — Studio Panel (Modules/Templates, AI Seats & Onboarding,
 * Audio Mixer, Ruleset-Aware Room Settings, Archive & Transcript Export)
 */

import { api } from "./api.js";
import {
  ROLE_LABELS,
  RULESET_LIST,
  hasPerm,
  isRoomWritable,
  isSeatOnline,
  isSeatThinking,
  normalizeRuleset,
} from "./contract.js";
import {
  appendChildren,
  buildSetupInstructions,
  buildWakeInstructions,
  clear,
  copyText,
  el,
  openModal,
  toast,
  uid,
} from "./dom.js";

const ASSISTANT_PERMS = [
  "chat", "combat", "cards", "map", "scenes", "modules", "ledger", "secrets", "drafts", "npc",
];

/** Public body identifier length accepted by the server for `seat.add.persona`. */
const BODY_IDENTITY_LIMIT = 120;

export function createStudioPanel({ roomId, user, act, onBringAgent, manageAgentHref }) {
  let currentView = null;
  let lastDigest = "";

  const root = el("div", {
    style: { display: "flex", flexDirection: "column", gap: "14px" },
    "data-testid": "panel-studio",
  });

  function openAddAiSeatModal() {
    const nameInput = el("input", {
      type: "text",
      placeholder: "AI 席位名（如 守密人 / 助手小艾）",
      maxlength: "48",
      "data-testid": "seat-add-name",
    });
    const roleSel = el(
      "select",
      null,
      el("option", { value: "pl" }, "玩家 (PL)"),
      el("option", { value: "assistant" }, "副 KP"),
      el("option", { value: "kp" }, "主 KP")
    );
    // Public body identity only: how the agent introduces itself to the room.
    // Never ask for a character/persona blurb here. Blank is fine — the server
    // then mints an independent body identifier (not the seat ID).
    const identityInput = el("input", {
      type: "text",
      maxlength: String(BODY_IDENTITY_LIMIT),
      placeholder: "公开称呼，如 银钥匙（可留空）",
      "data-testid": "seat-add-body-identity",
    });
    // One client action id per *intent*, and the payload is frozen with it: if a
    // submit's outcome is unknown (network error / lost response), the retry
    // replays byte-identical parameters. Later edits become a new intent (new
    // form), never a silent duplicate submission.
    let pending = null;

    function seatAddAction(name, role, bodyIdentity) {
      if (!pending) {
        pending = {
          id: uid("seat-add"),
          data: { name, role, ...(bodyIdentity ? { persona: bodyIdentity } : {}) },
        };
      }
      return pending;
    }

    openModal({
      title: "添加 AI 席位",
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "AI 名称"), nameInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "席位角色"), roleSel),
          el(
            "label",
            { class: "field" },
            el(
              "span",
              { class: "field-label" },
              "公开本体标识",
              el("span", { class: "field-hint" }, `${BODY_IDENTITY_LIMIT} 字内 · 可留空`),
            ),
            identityInput,
            el(
              "span",
              { class: "field-hint" },
              "仅填公开称呼；不要写人设简介。留空时自动生成独立标识。",
            ),
          )
        );
        setTimeout(() => nameInput.focus(), 20);
      },
      buildFooter: (footer, close) => {
        const submitBtn = el("button", {
          type: "button",
          class: "btn-primary",
          "data-testid": "seat-add-submit",
          onClick: async () => {
            const name = nameInput.value.trim();
            if (!name) {
              toast("请填写 AI 名称", "warn");
              return;
            }
            if (submitBtn.disabled) return; // double-click guard
            submitBtn.disabled = true;
            for (const field of [nameInput, roleSel, identityInput]) field.disabled = true;
            const bodyIdentity = identityInput.value.trim().slice(0, BODY_IDENTITY_LIMIT);
            const request = seatAddAction(name, roleSel.value, bodyIdentity);
            const sentName = request.data.name;
            try {
              const res = await act("seat.add", request.data, request.id);
              if (!submitBtn.isConnected) return;
              close();
              if (res?.credential) {
                openModal({
                  title: `AI 席位已创建 · ${sentName}`,
                  buildBody: (b) => {
                    b.append(
                      el("div", { class: "banner-alert warn" }, "一次性接入凭证仅本次显示，也可稍后使用「配对码」一键接入。"),
                      el("pre", { class: "copy-box" }, res.credential)
                    );
                  },
                  buildFooter: (f, c2) => {
                    f.append(
                      el("button", {
                        type: "button",
                        class: "btn-primary",
                        onClick: async () => {
                          await copyText(res.credential);
                          toast("已复制凭证", "ok");
                        },
                      }, "复制凭证"),
                      el("button", { type: "button", class: "btn-ghost", onClick: c2 }, "关闭")
                    );
                  },
                });
              } else {
                toast(`已添加 AI 席位「${sentName}」`, "ok");
              }
            } catch (err) {
              if (!submitBtn.isConnected) return;
              // A rejected request can be corrected. An unknown outcome must
              // replay exactly what the server may already have committed.
              if ([400, 403, 404, 422].includes(err.status)) {
                pending = null;
                for (const field of [nameInput, roleSel, identityInput]) field.disabled = false;
              }
              toast(err.message || "添加 AI 席位失败，可重试", "error");
              submitBtn.disabled = false;
              submitBtn.textContent = "重试创建 AI 席位";
            }
          },
        }, "创建 AI 席位");
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          submitBtn
        );
      },
    });
  }

  function openSeatManageModal(seat) {
    const view = currentView;
    const owner = view.owner === user.id;
    const canSetRole = owner || (view.me.role === "kp" && seat.owner !== view.owner);
    const isAiAdmin = seat.kind === "ai" && seat.admin === user?.id;

    const nameInput = el("input", { type: "text", value: seat.name || "", maxlength: "80", disabled: !isAiAdmin });
    const roleSel = el(
      "select",
      { disabled: !canSetRole },
      ["kp", "assistant", "pl", "observer"].map((r) => el("option", { value: r, selected: seat.role === r }, ROLE_LABELS[r]))
    );
    const wakeSel = el(
      "select",
      { disabled: !isAiAdmin },
      [
        { v: "mention", l: "仅被 @点名 时唤醒 (mention)" },
        { v: "free", l: "自由接话 (free)" },
        { v: "manual", l: "仅手动唤醒 (manual)" },
      ].map((o) => el("option", { value: o.v, selected: (seat.wake || "mention") === o.v }, o.l))
    );
    const draftCheck = el("input", {
      type: "checkbox",
      checked: Boolean(seat.draft),
      disabled: !(isAiAdmin || hasPerm(view, "drafts")),
    });

    const permChecks = new Map();
    const curPerms = new Set(seat.permissions || []);
    const permGrid = el(
      "div",
      { style: { display: "grid", gridTemplateColumns: "repeat(2, 1fr)", gap: "6px" } },
      ASSISTANT_PERMS.map((p) => {
        const cb = el("input", { type: "checkbox", checked: curPerms.has(p) || curPerms.has("*"), disabled: !canSetRole });
        permChecks.set(p, cb);
        return el("label", { class: "checkbox-row" }, cb, p);
      })
    );

    const grants = el("div", { class: "field" }, el("span", { class: "field-label" }, "副 KP 细粒度权限"), permGrid);
    grants.hidden = roleSel.value !== "assistant";
    roleSel.addEventListener("change", () => { grants.hidden = roleSel.value !== "assistant"; });
    openModal({
      title: `管理席位 · ${seat.name}`,
      buildBody: (body) => {
        appendChildren(body, [
          el("label", { class: "field" }, el("span", { class: "field-label" }, "席位显示名"), nameInput),
          canSetRole ? el("label", { class: "field" }, el("span", { class: "field-label" }, "角色身份"), roleSel) : null,
          seat.kind === "ai"
            ? el("label", { class: "field" }, el("span", { class: "field-label" }, "AI 唤醒模式"), wakeSel)
            : null,
          seat.kind === "ai"
            ? el("label", { class: "checkbox-row" }, draftCheck, "启用草稿模式（发言需人类审核）")
            : null,
          canSetRole ? grants : null,
        ]);
      },
      buildFooter: (footer, close) => {
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          el("button", {
            type: "button",
            class: "btn-primary",
            onClick: async () => {
              const data = { seat: seat.id };
              if (nameInput.value.trim() && nameInput.value.trim() !== seat.name) {
                data.name = nameInput.value.trim();
              }
              if (canSetRole) {
                data.role = roleSel.value;
                if (roleSel.value === "assistant") {
                  data.permissions = [...permChecks.entries()].filter(([, cb]) => cb.checked).map(([p]) => p);
                }
              }
              if (seat.kind === "ai" && isAiAdmin) {
                data.wake = wakeSel.value;
              }
              if (seat.kind === "ai" && (isAiAdmin || hasPerm(view, "drafts"))) {
                data.draft = draftCheck.checked;
              }
              try {
                await act("seat.update", data);
                toast("席位设置已保存", "ok");
                close();
              } catch (err) {
                toast(err.message || "更新席位失败", "error");
              }
            },
          }, "保存")
        );
      },
    });
  }

  function openModuleModal(existing = null) {
    const nameInput = el("input", { type: "text", value: existing?.name || "", placeholder: "模组/NPC/怪物名称", maxlength: "100" });
    const kindSel = el(
      "select",
      null,
      [
        { v: "module", l: "模组资料 (module)" },
        { v: "npc", l: "NPC 模板 (npc)" },
        { v: "monster", l: "怪物模板 (monster)" },
      ].map((o) => el("option", { value: o.v, selected: (existing?.kind || "module") === o.v }, o.l))
    );
    const textInput = el("textarea", { rows: "7", value: existing?.text || "", placeholder: "模组背景、秘密线索或 NPC 备忘…" });

    openModal({
      title: existing ? `编辑资料 · ${existing.name}` : "新建模组 / 模板",
      wide: true,
      buildBody: (body) => {
        body.append(
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "名称"), nameInput),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "类型"), kindSel)
          ),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "正文内容"), textInput)
        );
      },
      buildFooter: (footer, close) => {
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          el("button", {
            type: "button",
            class: "btn-primary",
            onClick: async () => {
              const name = nameInput.value.trim();
              if (!name) return;
              const data = { name, kind: kindSel.value, text: textInput.value };
              if (existing?.id) data.id = existing.id;
              try {
                await act("module.save", data);
                toast("资料已保存", "ok");
                close();
              } catch (err) {
                toast(err.message || "保存资料失败", "error");
              }
            },
          }, "保存")
        );
      },
    });
  }

  function render() {
    clear(root);
    if (!currentView) return;

    const view = currentView;
    const rs = normalizeRuleset(view);
    const writable = isRoomWritable(view);
    const isKp = view.me?.role === "kp";
    const isOwner = view.owner === user?.id;
    const canModules = hasPerm(view, "modules") && writable;
    const canCards = hasPerm(view, "cards") && writable;
    const canCombat = hasPerm(view, "combat") && writable;
    const canChat = hasPerm(view, "chat") && !view.siteArchived;

    // 1. AI Seats & Onboarding Card
    const aiSeats = (view.seats || []).filter((s) => s.kind === "ai");
    const aiCard = el(
      "div",
      { class: "tool-card" },
      el(
        "div",
        { class: "tool-card-head" },
        el("h3", { class: "tool-card-title" }, `✦ AI 席位管理 (${aiSeats.length})`),
        writable && view.me?.role !== "observer" && onBringAgent
          ? el("button", { type: "button", class: "btn-xs btn-soft", onClick: onBringAgent }, "带 AI 入桌")
          : null,
        writable && view.me?.role !== "observer"
          ? el("button", { type: "button", class: "btn-xs btn-soft", onClick: openAddAiSeatModal }, onBringAgent ? "+ 仅本桌 AI" : "+ 添加 AI")
          : null
      )
    );

    if (!aiSeats.length) {
      aiCard.append(el("div", { class: "field-hint" }, onBringAgent ? "可以带上自己的 AI，也可以新建只在本桌使用的 AI 席位。" : "本房间暂无 AI 席位。点击右上角添加 AI 或在大厅「我的 AI」派遣入房。"));
    } else {
      for (const s of aiSeats) {
        const isAiAdmin = s.admin === user?.id;
        const thinking = isSeatThinking(s);
        const online = isSeatOnline(s);
        aiCard.append(
          el(
            "div",
            { class: "archive-item" },
            el(
              "div",
              { class: "tool-card-head" },
              el(
                "div",
                { style: { display: "flex", alignItems: "center", gap: "7px", minWidth: "0" } },
                el("span", { class: `agent-status-dot${thinking ? " thinking" : online ? " online" : ""}` }),
                el("strong", { class: "truncate", style: { fontSize: "13px" } }, s.name),
                el("span", { class: "badge" }, ROLE_LABELS[s.role] || s.role)
              ),
              el("span", { class: `badge ${thinking ? "badge-accent" : online ? "badge-ok" : ""}` }, thinking ? "思考中" : online ? "在线" : "离线")
            ),
            el(
              "div",
              { style: { display: "flex", flexWrap: "wrap", gap: "5px" } },
              (canChat || isAiAdmin) && s.status !== "standby" && !view.siteArchived
                ? el("button", {
                    type: "button",
                    class: "btn-xs btn-soft",
                    onClick: () => act("ai.wake", { seat: s.id }).then(() => toast(`已点名唤醒 ${s.name}`, "ok")).catch((e) => toast(e.message, "error")),
                  }, "唤醒")
                : null,
              (isKp || isOwner || isAiAdmin)
                ? el("button", { type: "button", class: "btn-xs", onClick: () => openSeatManageModal(s) }, "设置")
                : null,
              isAiAdmin && !s.agentId
                ? el("button", {
                    type: "button",
                    class: "btn-xs",
                    onClick: async () => {
                      try {
                        const res = await act("seat.pair", { seat: s.id });
                        const text = buildSetupInstructions(res.code, s.name);
                        openModal({
                          title: `签发一次性配对码 · ${s.name}`,
                          buildBody: (b) => b.append(
                            el("div", { class: "banner-alert warn" }, "配对码 10 分钟内有效，仅本次展示。"),
                            el("pre", { class: "copy-box" }, text)
                          ),
                          buildFooter: (f, close) => {
                            f.append(
                              el("button", {
                                type: "button",
                                class: "btn-primary",
                                onClick: async () => {
                                  await copyText(text);
                                  toast("已复制完整配对文案", "ok");
                                },
                              }, "复制接入文案"),
                              el("button", { type: "button", class: "btn-ghost", onClick: close }, "关闭")
                            );
                          },
                        });
                      } catch (err) {
                        toast(err.message || "签发配对码失败", "error");
                      }
                    },
                  }, "配对码")
                : null,
              isAiAdmin && s.agentId
                ? manageAgentHref
                  ? el("a", { href: manageAgentHref, target: "_blank", rel: "noopener", class: "btn-xs" }, "管理我的 AI")
                  : el("span", { class: "field-hint" }, "在大厅「我的 AI」管理连接")
                : null,
              isAiAdmin && !s.agentId
                ? el("button", {
                    type: "button",
                    class: "btn-xs btn-ghost",
                    onClick: async () => {
                      await copyText(buildWakeInstructions(s.name));
                      toast("已复制点名唤醒配置文案", "ok");
                    },
                  }, "点名唤醒指引")
                : null
            )
          )
        );
      }
    }
    root.append(aiCard);

    // 2. Modules & NPC/Monster Templates
    const modules = view.modules || [];
    if (canModules || modules.length) {
      const modCard = el(
        "div",
        { class: "tool-card" },
        el(
          "div",
          { class: "tool-card-head" },
          el("h3", { class: "tool-card-title" }, `📜 模组与模板 (${modules.length})`),
          canModules ? el("button", { type: "button", class: "btn-xs btn-soft", onClick: () => openModuleModal(null) }, "+ 新建") : null
        )
      );
      if (!modules.length) {
        modCard.append(el("div", { class: "field-hint" }, "尚未录入模组资料或 NPC 模板。"));
      } else {
        for (const m of modules) {
          modCard.append(
            el(
              "div",
              { class: "archive-item" },
              el(
                "div",
                { class: "tool-card-head" },
                el("strong", { style: { fontSize: "12.5px" } }, m.name),
                el("span", { class: "badge" }, m.kind || "module")
              ),
              m.text ? el("div", { class: "archive-item-body" }, m.text.slice(0, 260) + (m.text.length > 260 ? "…" : "")) : null,
              el(
                "div",
                { style: { display: "flex", gap: "5px", flexWrap: "wrap" } },
                canModules ? el("button", { type: "button", class: "btn-xs", onClick: () => openModuleModal(m) }, "查看/编辑") : null,
                (canModules && canCards && (m.kind === "npc" || m.kind === "monster"))
                  ? el("button", {
                      type: "button",
                      class: "btn-xs btn-soft",
                      onClick: async () => {
                        try {
                          await act("game.spawn_template", { template: m.id, initiative: canCombat && rs !== "coc" });
                          toast(`已从模板「${m.name}」投放角色`, "ok");
                        } catch (err) {
                          toast(err.message || "投放失败", "error");
                        }
                      },
                    }, "投放至战役")
                  : null,
                canModules
                  ? el("button", {
                      type: "button",
                      class: "btn-xs btn-danger",
                      onClick: () => act("module.delete", { id: m.id }).then(() => toast("资料已删除", "info")).catch((e) => toast(e.message, "error")),
                    }, "删除")
                  : null
              )
            )
          );
        }
      }
      root.append(modCard);
    }

    // 3. Room Settings (Ruleset-Aware!)
    const s = view.settings || {};
    if ((isKp || isOwner) && !view.siteArchived) {
      const rulesetSel = el(
        "select",
        { disabled: !isKp, "data-testid": "settings-ruleset-select" },
        RULESET_LIST.map((r) => el("option", { value: r.id, selected: r.id === rs }, r.label))
      );
      const ruleInput = el("input", { type: "text", value: s.rule || "", disabled: !isKp, maxlength: "48" });
      const listenSel = el(
        "select",
        { disabled: !isKp },
        [
          { v: "off", l: "关闭监听 (off)" },
          { v: "read", l: "只读旁听 (read)" },
          { v: "intervene", l: "允许介入 (intervene)" },
        ].map((o) => el("option", { value: o.v, selected: s.listen === o.v }, o.l))
      );
      const teamHpSel = el(
        "select",
        { disabled: !isKp },
        [
          { v: "fuzzy", l: "模糊伤势描述 (fuzzy)" },
          { v: "exact", l: "精确数值 (exact)" },
        ].map((o) => el("option", { value: o.v, selected: s.teamHP === o.v }, o.l))
      );
      const dndDcInput = el("input", { type: "number", value: String(s.dndDC ?? 10), min: "1", max: "40", disabled: !isKp, "data-testid": "settings-dnd-dc" });
      const frozenCheck = el("input", { type: "checkbox", checked: Boolean(s.frozen) });
      const cardAppCheck = el("input", { type: "checkbox", checked: Boolean(s.cardApproval), disabled: !isKp });
      const mapAppCheck = el("input", { type: "checkbox", checked: Boolean(s.map_move_approval), disabled: !isKp });

      const settingsCard = el(
        "div",
        { class: "tool-card", "data-testid": "studio-settings-card" },
        el("h3", { class: "tool-card-title" }, "⚙ 房间规则与团务设置"),
        isKp
          ? el("label", { class: "field" }, el("span", { class: "field-label" }, "规则体系"), rulesetSel)
          : null,
        isKp
          ? el("label", { class: "field" }, el("span", { class: "field-label" }, "规则名称标注"), ruleInput)
          : null,
        // Strictly hide D&D default DC in CoC rooms!
        (isKp && rs !== "coc")
          ? el("label", { class: "field" }, el("span", { class: "field-label" }, "D&D 默认难度 DC (1-40)"), dndDcInput)
          : null,
        isKp
          ? el("div", { class: "form-row" },
              el("label", { class: "field" }, el("span", { class: "field-label" }, "私聊监听"), listenSel),
              el("label", { class: "field" }, el("span", { class: "field-label" }, "队友生命显示"), teamHpSel)
            )
          : null,
        el("label", { class: "checkbox-row" }, frozenCheck, "冻结全部 AI 响应 (frozen)"),
        isKp ? el("label", { class: "checkbox-row" }, cardAppCheck, "玩家改卡需主持审批") : null,
        isKp ? el("label", { class: "checkbox-row" }, mapAppCheck, "地图棋子移动需审批") : null,
        el("button", {
          type: "button",
          class: "btn-soft btn-sm",
          onClick: async () => {
            const payload = { frozen: frozenCheck.checked };
            if (isKp) {
              payload.ruleset = rulesetSel.value;
              if (ruleInput.value.trim()) payload.rule = ruleInput.value.trim();
              payload.listen = listenSel.value;
              payload.teamHP = teamHpSel.value;
              payload.cardApproval = cardAppCheck.checked;
              payload.map_move_approval = mapAppCheck.checked;
              if (rs !== "coc") payload.dndDC = Math.max(1, Math.min(40, Number(dndDcInput.value || 10)));
            }
            try {
              await act("room.settings", payload);
              toast("房间设置已保存", "ok");
            } catch (err) {
              toast(err.message || "保存设置失败", "error");
            }
          },
        }, "保存团务设置")
      );
      root.append(settingsCard);
    }

    // 4. Audio Atmosphere Card
    const audio = view.audio || {};
    if (canChat || audio.track) {
      const uploadAudioInput = el("input", { type: "file", accept: "audio/*", style: { fontSize: "12px" } });
      uploadAudioInput.addEventListener("change", () => {
        const file = uploadAudioInput.files?.[0];
        if (!file) return;
        if (file.size > 3 * 1024 * 1024) {
          toast("音频文件不能超过 3 MiB", "error");
          return;
        }
        const reader = new FileReader();
        reader.onload = async () => {
          try {
            await act("audio.set", { track: String(reader.result || ""), playing: true, position: 0, volume: 0.5 });
            toast("已上传并播放房间背景音轨", "ok");
          } catch (err) {
            toast(err.message || "音频上传失败", "error");
          }
        };
        reader.readAsDataURL(file);
      });

      root.append(
        el(
          "div",
          { class: "tool-card" },
          el("h3", { class: "tool-card-title" }, "♪ 房间氛围音频"),
          audio.track
            ? el(
                "div",
                { style: { display: "flex", gap: "6px", flexWrap: "wrap", alignItems: "center" } },
                el("span", { class: "badge badge-ok" }, audio.playing ? "正在播放" : "已暂停"),
                canChat
                  ? el("button", {
                      type: "button",
                      class: "btn-xs",
                      onClick: () => act("audio.set", {
                        track: audio.track,
                        playing: !audio.playing,
                        position: audio.position || 0,
                        volume: audio.volume ?? 0.5,
                      }).catch((e) => toast(e.message, "error")),
                    }, audio.playing ? "暂停" : "播放")
                  : null,
                canChat
                  ? el("button", {
                      type: "button",
                      class: "btn-xs btn-danger",
                      onClick: () => act("audio.set", { track: "" }).catch((e) => toast(e.message, "error")),
                    }, "清除音轨")
                  : null
              )
            : el("span", { class: "field-hint" }, "当前无背景音轨"),
          canChat ? uploadAudioInput : null
        )
      );
    }

    // 5. Transcript Export & Archive Controls
    root.append(
      el(
        "div",
        { class: "tool-card" },
        el("h3", { class: "tool-card-title" }, "📥 战报导出与结团"),
        el(
          "div",
          { style: { display: "flex", flexWrap: "wrap", gap: "6px" } },
          el("a", { class: "btn btn-sm", href: api.exportUrl(roomId, "full"), download: "byoh-transcript.html" }, "完整战报 HTML"),
          el("a", { class: "btn btn-sm", href: api.exportUrl(roomId, "story"), download: "byoh-story.html" }, "纯故事版 HTML"),
          (isKp || isOwner) && view.kind !== "lounge" && !view.siteArchived
            ? el("button", {
                type: "button",
                class: `btn-sm ${view.archived ? "btn-soft" : "btn-danger"}`,
                onClick: async () => {
                  const nextArchived = !view.archived;
                  if (nextArchived && !window.confirm("确定结团封存本战役吗？结团后场内频道与规则操作将关闭。")) return;
                  try {
                    await act("room.archive", { archived: nextArchived });
                    toast(nextArchived ? "战役已结团封存" : "战役已恢复进行", "ok");
                  } catch (err) {
                    toast(err.message || "操作失败", "error");
                  }
                },
              }, view.archived ? "恢复战役" : "结团封存")
            : null
        )
      )
    );
  }

  return {
    el: root,
    newModule() {
      if (isRoomWritable(currentView) && hasPerm(currentView, "modules")) openModuleModal(null);
    },
    update(view) {
      currentView = view;
      const digest = JSON.stringify({
        rs: normalizeRuleset(view),
        seats: view?.seats,
        modules: view?.modules,
        settings: view?.settings,
        audio: view?.audio,
        archived: view?.archived,
        siteArchived: view?.siteArchived,
        me: view?.me,
      });
      if (digest !== lastDigest) {
        lastDigest = digest;
        render();
      }
    },
  };
}
