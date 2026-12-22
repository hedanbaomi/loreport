/** Between-battle maintenance, always based on the current seat's projection. */
import { el, openModal, toast } from "./dom.js";
import { hasPerm, isRoomWritable } from "./contract.js";
import { button, designMap } from "./tactical-controls.js";

const note = text => el("div", { class: "field-hint" }, text);

export function reviewInitiative(view, act) {
  const { initiative, initiativeClear } = view.game;
  if (!initiativeClear || !hasPerm(view, "map") || !hasPerm(view, "combat") || !isRoomWritable(view)) return;
  const inactive = initiative.filter(u => u.active === false);
  const mixed = inactive.length > 0 && inactive.length < initiative.length;
  const scope = el("select", { "aria-label": "清理范围" },
    mixed ? el("option", { value: "inactive" }, `仅已退场（${inactive.length}）`) : null,
    el("option", { value: "all" }, `全部先攻单位（${initiative.length}）`));
  const preview = el("div", { class: "battle-cleanup-preview" });
  const refresh = () => {
    const selected = scope.value === "inactive" ? inactive : initiative;
    const units = new Set(selected.map(u => u.id));
    const groups = (view.scenes?.items || []).map(scene => ({
      scene, pieces: (scene.tokens || []).filter(t => units.has(t.initiative)),
    })).filter(group => group.pieces.length);
    const total = groups.reduce((count, group) => count + group.pieces.length, 0);
    preview.replaceChildren(
      el("strong", null, `将移除 ${selected.length} 个先攻单位和 ${total} 枚关联棋子`),
      note(scope.value === "inactive" ? `保留 ${initiative.length - inactive.length} 个在场单位和对应棋子。` :
        "清空范围包含已退场和隐藏单位。"),
      el("div", { class: "quick-chips" }, selected.map(u =>
        el("span", { class: "badge" }, u.name + (u.hidden ? " · 隐藏" : "") + (u.active === false ? " · 已退场" : "")))),
      ...groups.map(({ scene, pieces }) => el("div", { class: "battle-map-line" },
        el("strong", null, scene.name + (scene.id === view.scenes.active ? " · 当前" : "")),
        note(pieces.map(t => t.name + (t.at ? " " + t.at : "")).join("、")))),
    );
  };
  scope.addEventListener("change", refresh);
  refresh();
  openModal({
    title: mixed ? "清理先攻列表" : "清空先攻列表",
    buildBody(body) {
      body.classList.add("battle-maintenance");
      if (mixed) body.append(el("label", { class: "field" }, el("span", { class: "field-label" }, "清理范围"), scope));
      body.append(preview, note("地图、无关棋子、角色卡、已保存的模板和骰点都会保留。"));
    },
    buildFooter(footer, close) {
      const confirm = button("确认移除", async () => {
        if (confirm.disabled) return;
        confirm.disabled = scope.disabled = true;
        try {
          await act("game.initiative_clear", { revision: initiativeClear.revision, scope: scope.value, confirm: true });
          if (confirm.isConnected) close();
          toast(scope.value === "all" ? "先攻列表已清空，关联棋子已移除" : "已清理退场单位及关联棋子", "ok");
        } catch (err) {
          if (confirm.isConnected) close();
          toast(err.message || "请重新核对先攻列表", "error");
        }
      }, { class: "btn-danger", "data-testid": "initiative-clear-confirm" });
      footer.append(button("取消", close, { class: "btn-ghost" }), confirm);
    },
  });
}

export function manageBattlefields(getView, act) {
  const view = getView();
  const boards = view.scenes.items.filter(s => s.tactical);
  const active = view.scenes.active;
  const busy = view.game.mode !== "free" || view.game.collecting || view.game.encounters?.starting ||
    view.game.encounters?.active?.waiting || view.game.encounters?.active?.pending?.length;
  let pending = false;
  openModal({
    title: "管理战棋地图",
    buildBody(body, close) {
      body.classList.add("battle-maintenance");
      body.append(note(busy ? "请先结束战斗、先攻收集和待处理的裁定。" :
        "换图或撤下会保留原图和棋子，可随时重新启用。删除只影响所选地图，先攻列表单独清理。"));
      boards.sort((a, b) => Number(b.id === active) - Number(a.id === active));
      for (const map of boards) {
        const current = map.id === active;
        const row = el("div", { class: "battle-map-line" });
        const actions = el("div", { class: "quick-chips" });
        const rows = map.tactical.rows;
        row.append(
          el("div", { class: "battle-map-name" },
            el("strong", null, map.name), current ? el("span", { class: "badge badge-accent" }, "当前") : null),
          note(`${rows[0].length} × ${rows.length} 格 · ${map.tokens.length} 枚棋子 · ${map.visibility === "all" ? "全桌可见" : "限定可见"}`),
          actions,
        );
        const change = async op => {
          if (pending || busy || !row.isConnected) return;
          const latest = getView();
          const target = latest.scenes?.items.find(s => s.id === map.id);
          if (!isRoomWritable(latest) || !hasPerm(latest, "map") || !target ||
              latest.scenes.active !== active || target.deleteRevision !== map.deleteRevision) {
            close();
            toast("地图或权限已变化，请重新打开地图列表", "error");
            return;
          }
          const data = { scene: map.id };
          if (op === "scene.delete") {
            if (!window.confirm(`确定永久删除「${map.name}」及图上所有棋子吗？指向该图的场景和白板链接也会解除。先攻、角色卡和已保存的模板会保留。此操作无法撤销。`)) return;
            data.deleteRevision = map.deleteRevision;
          }
          pending = true;
          try {
            await act(op, data);
            if (row.isConnected) close();
            toast(op === "scene.delete" ? "地图已删除" : op === "scene.activate" ? "已切换战棋地图" : "地图已撤下", "ok");
          } catch (err) {
            toast(err.message || "地图操作失败", "error");
          } finally {
            pending = false;
          }
        };
        actions.append(
          button(current ? "撤下" : active ? "替换当前地图" : "启用", () => change(current ? "scene.deactivate" : "scene.activate"),
            { class: "btn-sm btn-soft", disabled: !!busy }),
          button("删除", () => change("scene.delete"), { class: "btn-sm btn-danger", disabled: !!busy }),
        );
        body.append(row);
      }
    },
    buildFooter(footer, close) {
      footer.append(button("关闭", close, { class: "btn-ghost" }),
        button(active ? "新建并替换" : "新建并启用", () => {
          if (!pending) designMap(getView(), act, true);
        }, { class: "btn-room-accent", disabled: !!busy }));
    },
  });
}
