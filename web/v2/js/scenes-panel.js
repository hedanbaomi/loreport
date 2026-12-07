/**
 * Loreport V2 — Scenes Panel (Interactive Tactical Map + Investigation Clue Board)
 */

import { api } from "./api.js";
import { hasPerm, isRoomWritable } from "./contract.js";
import { clear, el, openModal, toast } from "./dom.js";

const NODE_KIND_LABELS = {
  clue: "线索",
  person: "人物",
  location: "地点",
  group: "组织",
  note: "便笺",
};

export function createScenesPanel({ roomId, act }) {
  let currentView = null;
  let localSceneId = null;
  // Following the room-wide `scenes.active` until the user picks a local preview.
  let followActive = true;
  let mapTool = "move"; // "move" | "ping" | "mark" | "fog_reveal" | "fog_cover"
  let selectedTokenId = null;
  let boardPan = { x: 0, y: 0, zoom: 1 };
  let lastDigest = "";

  const root = el("div", {
    style: { display: "flex", flexDirection: "column", gap: "12px" },
    "data-testid": "panel-scenes",
  });

  function isSceneAdmin(view) {
    return hasPerm(view, "map") && isRoomWritable(view);
  }

  function openCreateSceneModal(kind) {
    const nameInput = el("input", {
      type: "text",
      placeholder: kind === "map" ? "例如：阿卡姆码头 / 地城一层" : "例如：密斯卡托尼克案件线索板",
      maxlength: "100",
    });
    openModal({
      title: kind === "map" ? "新建战术地图" : "新建推理白板",
      buildBody: (body) => {
        body.append(el("label", { class: "field" }, el("span", { class: "field-label" }, "场景名称"), nameInput));
        setTimeout(() => nameInput.focus(), 20);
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
              try {
                const res = await act("scene.create", { kind, name, visibility: "all" });
                if (res?.id) localSceneId = res.id;
                toast(`已创建${kind === "map" ? "地图" : "白板"}「${name}」`, "ok");
                close();
              } catch (err) {
                toast(err.message || "创建场景失败", "error");
              }
            },
          }, "创建")
        );
      },
    });
  }

  function openAddTokenModal(scene) {
    const nameInput = el("input", { type: "text", placeholder: "棋子名称", maxlength: "80" });
    const xInput = el("input", { type: "number", value: "500", min: "0", max: "1000" });
    const yInput = el("input", { type: "number", value: "500", min: "0", max: "1000" });
    const sightInput = el("input", { type: "number", value: "150", min: "0", max: "1000" });
    const hpInput = el("input", { type: "number", value: "10" });
    const maxHpInput = el("input", { type: "number", value: "10", min: "0" });
    const seatSel = el(
      "select",
      null,
      el("option", { value: "" }, "不绑定控制席位"),
      (currentView?.seats || []).map((s) => el("option", { value: s.id }, s.name))
    );
    openModal({
      title: `添加棋子 · ${scene.name}`,
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "棋子名称"), nameInput),
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "X (0-1000)"), xInput),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "Y (0-1000)"), yInput)
          ),
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "视野半径"), sightInput),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "控制席位"), seatSel)
          ),
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "HP"), hpInput),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "Max HP"), maxHpInput)
          )
        );
        setTimeout(() => nameInput.focus(), 20);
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
              const data = {
                scene: scene.id,
                name,
                x: Number(xInput.value || 500),
                y: Number(yInput.value || 500),
                sight: Number(sightInput.value || 0),
                hp: Number(hpInput.value || 0),
                max_hp: Number(maxHpInput.value || 0),
                visibility: "all",
              };
              if (seatSel.value) data.seat = seatSel.value;
              try {
                await act("scene.token", data);
                toast(`已放置棋子「${name}」`, "ok");
                close();
              } catch (err) {
                toast(err.message || "放置棋子失败", "error");
              }
            },
          }, "放置")
        );
      },
    });
  }

  function openMapSettingsModal(scene) {
    const nameInput = el("input", { type: "text", value: scene.name || "", maxlength: "100" });
    const gridSel = el(
      "select",
      null,
      ["square", "hex", "none"].map((g) => el("option", { value: g, selected: scene.grid === g }, g))
    );
    const gridSizeInput = el("input", { type: "number", value: String(scene.grid_size ?? 50), min: "5", max: "500" });
    const scaleInput = el("input", { type: "number", step: "any", value: String(scene.scale ?? 1) });
    const unitInput = el("input", { type: "text", value: scene.unit || "m", maxlength: "12" });
    const fogCheck = el("input", { type: "checkbox", checked: Boolean(scene.fog) });
    let pendingImageDataUrl = undefined;

    const fileInput = el("input", { type: "file", accept: "image/png,image/jpeg,image/webp" });
    fileInput.addEventListener("change", () => {
      const file = fileInput.files?.[0];
      if (!file) return;
      const reader = new FileReader();
      reader.onload = () => {
        pendingImageDataUrl = String(reader.result || "");
      };
      reader.readAsDataURL(file);
    });

    openModal({
      title: `地图设置 · ${scene.name}`,
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "地图名称"), nameInput),
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "网格"), gridSel),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "单格像素 (5-500)"), gridSizeInput)
          ),
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "单格比例"), scaleInput),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "距离单位"), unitInput)
          ),
          el("label", { class: "checkbox-row" }, fogCheck, "启用战争迷雾 (fog)"),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "上传新底图 (PNG/JPEG/WebP ≤ 4MiB)"), fileInput),
          scene.has_image
            ? el("button", {
                type: "button",
                class: "btn-sm btn-danger",
                onClick: async () => {
                  try {
                    await act("scene.settings", { scene: scene.id, image: null });
                    toast("已恢复缺省底图", "info");
                  } catch (err) {
                    toast(err.message || "清除底图失败", "error");
                  }
                },
              }, "清除自定义底图")
            : null
        );
      },
      buildFooter: (footer, close) => {
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          el("button", {
            type: "button",
            class: "btn-primary",
            onClick: async () => {
              const data = {
                scene: scene.id,
                name: nameInput.value.trim() || scene.name,
                grid: gridSel.value,
                grid_size: Number(gridSizeInput.value || 50),
                scale: Number(scaleInput.value || 1),
                unit: unitInput.value.trim() || "m",
                fog: fogCheck.checked,
              };
              if (pendingImageDataUrl !== undefined) data.image = pendingImageDataUrl;
              try {
                await act("scene.settings", data);
                toast("地图设置已保存", "ok");
                close();
              } catch (err) {
                toast(err.message || "保存失败", "error");
              }
            },
          }, "保存")
        );
      },
    });
  }

  function openNodeModal(scene, existingNode = null) {
    const admin = isSceneAdmin(currentView);
    const titleInput = el("input", { type: "text", value: existingNode?.title || "", placeholder: "卡片标题（如 码头钥匙）", maxlength: "100" });
    const kindSel = el(
      "select",
      { disabled: !admin },
      Object.entries(NODE_KIND_LABELS).map(([k, lbl]) =>
        el("option", { value: k, selected: (existingNode?.kind || (admin ? "clue" : "note")) === k }, lbl)
      )
    );
    const textInput = el("textarea", { rows: "4", value: existingNode?.text || "", placeholder: "线索详情或备注…" });
    const xInput = el("input", { type: "number", value: String(existingNode?.x ?? 120) });
    const yInput = el("input", { type: "number", value: String(existingNode?.y ?? 100) });

    openModal({
      title: existingNode ? `编辑白板卡片 · ${existingNode.title}` : "添加白板卡片",
      buildBody: (body) => {
        body.append(
          el("label", { class: "field" }, el("span", { class: "field-label" }, "标题"), titleInput),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "类型"), kindSel),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "正文"), textInput),
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "X 坐标"), xInput),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "Y 坐标"), yInput)
          )
        );
        setTimeout(() => titleInput.focus(), 20);
      },
      buildFooter: (footer, close) => {
        if (existingNode) {
          footer.append(
            el("button", {
              type: "button",
              class: "btn-danger",
              onClick: async () => {
                try {
                  await act("scene.remove", { scene: scene.id, collection: "nodes", id: existingNode.id });
                  toast("已删除卡片", "info");
                  close();
                } catch (err) {
                  toast(err.message || "删除失败", "error");
                }
              },
            }, "删除")
          );
        }
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          el("button", {
            type: "button",
            class: "btn-primary",
            onClick: async () => {
              const title = titleInput.value.trim();
              if (!title) return;
              const data = {
                scene: scene.id,
                title,
                text: textInput.value,
                x: Number(xInput.value || 120),
                y: Number(yInput.value || 100),
              };
              if (existingNode) data.id = existingNode.id;
              if (admin) {
                data.kind = kindSel.value;
                if (!existingNode) data.visibility = "all";
              }
              try {
                await act("scene.node", data);
                toast("白板卡片已保存", "ok");
                close();
              } catch (err) {
                toast(err.message || "保存失败", "error");
              }
            },
          }, "保存")
        );
      },
    });
  }

  function openEdgeModal(scene) {
    const nodes = scene.nodes || [];
    if (nodes.length < 2) {
      toast("白板上至少需要两张卡片才能连线", "warn");
      return;
    }
    const fromSel = el("select", null, nodes.map((n) => el("option", { value: n.id }, n.title)));
    const toSel = el("select", null, nodes.map((n, i) => el("option", { value: n.id, selected: i === 1 }, n.title)));
    const textInput = el("input", { type: "text", placeholder: "关系说明（如 嫌疑人 / 线索指向）", maxlength: "200" });

    openModal({
      title: "添加卡片连线",
      buildBody: (body) => {
        body.append(
          el("div", { class: "form-row" },
            el("label", { class: "field" }, el("span", { class: "field-label" }, "起点"), fromSel),
            el("label", { class: "field" }, el("span", { class: "field-label" }, "终点"), toSel)
          ),
          el("label", { class: "field" }, el("span", { class: "field-label" }, "关系标注"), textInput)
        );
      },
      buildFooter: (footer, close) => {
        footer.append(
          el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
          el("button", {
            type: "button",
            class: "btn-primary",
            onClick: async () => {
              if (fromSel.value === toSel.value) {
                toast("起点与终点不能相同", "warn");
                return;
              }
              const data = { scene: scene.id, from: fromSel.value, to: toSel.value, text: textInput.value.trim() };
              if (isSceneAdmin(currentView)) data.visibility = "all";
              try {
                await act("scene.edge", data);
                toast("连线已添加", "ok");
                close();
              } catch (err) {
                toast(err.message || "添加连线失败", "error");
              }
            },
          }, "添加连线")
        );
      },
    });
  }

  function renderMapScene(scene, view) {
    const admin = isSceneAdmin(view);
    const writable = isRoomWritable(view) && view.me?.role !== "observer";
    const meId = view.me?.id;

    // Toolbar
    const tools = [
      { id: "move", label: "移动棋子" },
      { id: "ping", label: "Ping" },
      { id: "mark", label: "标记" },
    ];
    if (admin) {
      tools.push({ id: "fog_reveal", label: "揭示迷雾" }, { id: "fog_cover", label: "遮盖迷雾" });
    }
    if (!tools.some((t) => t.id === mapTool)) mapTool = "move";

    const toolBar = el(
      "div",
      { style: { display: "flex", flexWrap: "wrap", gap: "5px", alignItems: "center" } },
      writable
        ? tools.map((t) =>
            el("button", {
              type: "button",
              class: `btn-xs${mapTool === t.id ? " btn-room-accent" : ""}`,
              onClick: () => {
                mapTool = t.id;
                lastDigest = "";
                render();
              },
            }, t.label)
          )
        : null,
      admin ? el("button", { type: "button", class: "btn-xs btn-soft", onClick: () => openAddTokenModal(scene) }, "+ 棋子") : null,
      admin ? el("button", { type: "button", class: "btn-xs", onClick: () => openMapSettingsModal(scene) }, "设置") : null,
      admin && scene.can_undo_draw
        ? el("button", {
            type: "button",
            class: "btn-xs btn-ghost",
            onClick: () => act("scene.undo_draw", { scene: scene.id }).catch((e) => toast(e.message, "error")),
          }, "撤销画笔")
        : null
    );

    // Map Image + SVG Grid + Tokens + Marks
    const imgUrl = api.mapImageUrl(roomId, scene.id, `${scene.revision ?? 0}-${view.revision ?? 0}`);
    const viewport = el("div", { class: "map-viewport" });

    // Map image + overlay share one surface whose box *is* the bitmap's box:
    // the surface is sized from the bitmap's own aspect ratio, so the visual
    // rectangle and the clickable rectangle can never diverge. The square
    // viewport only centres it; its leftover area is pure padding.
    const mapImg = el("img", { class: "map-image", src: imgUrl, alt: scene.name || "地图" });
    const overlay = el("div", { class: "map-overlay", "data-testid": "map-overlay" });
    const surface = el(
      "div",
      { class: "map-surface", "data-testid": "map-surface", "data-ready": "0" },
      mapImg,
      overlay,
    );
    // The viewport is square. A fractional width and the intrinsic ratio fit
    // both wide and tall images, including after a panel or window resize.
    const readRatio = () => {
      const { naturalWidth: width, naturalHeight: height } = mapImg;
      if (width && height) {
        surface.style.width = Math.min(1, width / height) * 100 + "%";
        surface.style.aspectRatio = width + " / " + height;
        surface.dataset.ready = "1";
      }
    };
    mapImg.addEventListener("load", readRatio);
    mapImg.addEventListener("error", () => { surface.dataset.ready = "0"; });
    if (mapImg.complete) readRatio();

    /** Client point -> map coordinate, or null outside the bitmap's box. */
    const surfacePoint = (clientX, clientY) => {
      if (surface.dataset.ready !== "1") return null;
      const rect = surface.getBoundingClientRect();
      if (!rect.width || !rect.height) return null;
      const localX = clientX - rect.left;
      const localY = clientY - rect.top;
      if (localX < -0.5 || localY < -0.5 || localX > rect.width + 0.5 || localY > rect.height + 0.5) {
        return null;
      }
      return {
        x: Math.round(Math.max(0, Math.min(1, localX / rect.width)) * 1000),
        y: Math.round(Math.max(0, Math.min(1, localY / rect.height)) * 1000),
      };
    };
    // Percentage style for a map point / rectangle inside the surface. The
    // surface box equals the bitmap box, so these are exact by construction.
    const overlayPoint = (x, y) => ({ left: `${x / 10}%`, top: `${y / 10}%` });
    const overlayRect = (x, y, w, h) => ({
      left: `${x / 10}%`,
      top: `${y / 10}%`,
      width: `${w / 10}%`,
      height: `${h / 10}%`,
    });

    // Optional square grid overlay
    if (scene.grid === "square" && scene.grid_size >= 10) {
      const svgNS = "http://www.w3.org/2000/svg";
      const svg = document.createElementNS(svgNS, "svg");
      svg.setAttribute("class", "map-grid-svg");
      svg.setAttribute("viewBox", "0 0 1000 1000");
      svg.setAttribute("preserveAspectRatio", "none");
      const step = Math.max(20, Number(scene.grid_size));
      for (let p = step; p < 1000; p += step) {
        const vLine = document.createElementNS(svgNS, "line");
        vLine.setAttribute("x1", String(p));
        vLine.setAttribute("y1", "0");
        vLine.setAttribute("x2", String(p));
        vLine.setAttribute("y2", "1000");
        vLine.setAttribute("stroke", "rgba(255,255,255,0.14)");
        vLine.setAttribute("stroke-width", "1");
        svg.appendChild(vLine);

        const hLine = document.createElementNS(svgNS, "line");
        hLine.setAttribute("x1", "0");
        hLine.setAttribute("y1", String(p));
        hLine.setAttribute("x2", "1000");
        hLine.setAttribute("y2", String(p));
        hLine.setAttribute("stroke", "rgba(255,255,255,0.14)");
        hLine.setAttribute("stroke-width", "1");
        svg.appendChild(hLine);
      }
      overlay.appendChild(svg);
    }

    // Tokens
    for (const tk of scene.tokens || []) {
      const isSelected = tk.id === selectedTokenId;
      const isCurrent = tk.id === scene.current;
      const canControl = admin || tk.seat === meId;
      const tokenEl = el(
        "div",
        {
          class: `map-token${isCurrent ? " is-current" : ""}`,
          style: {
            ...overlayPoint(tk.x, tk.y),
            boxShadow: isSelected ? "0 0 0 3px var(--accent)" : undefined,
          },
          title: `${tk.name} (${Math.round(tk.x)}, ${Math.round(tk.y)})${tk.max_hp > 0 ? ` HP ${tk.hp}/${tk.max_hp}` : ""}`,
          onClick: (e) => {
            e.stopPropagation();
            if (canControl) {
              selectedTokenId = isSelected ? null : tk.id;
              lastDigest = "";
              render();
              if (!isSelected) toast(`已选中棋子「${tk.name}」，点击地图任意位置移动`, "info", 2200);
            } else {
              toast(`棋子：${tk.name}`, "info", 1800);
            }
          },
        },
        (tk.name || "?").slice(0, 2),
        el("span", { class: "map-token-label" }, `${tk.name}${tk.max_hp > 0 ? ` ${tk.hp}/${tk.max_hp}` : ""}`)
      );
      overlay.appendChild(tokenEl);
    }

    // Marks & Pings
    for (const mk of scene.marks || []) {
      const canDelete = admin || mk.author === meId;
      const markEl = el(
        "div",
        {
          class: `map-mark${mk.kind === "ping" ? " ping" : ""}`,
          style: overlayPoint(mk.x, mk.y),
          title: canDelete ? "点击可移除此标记" : (mk.text || mk.kind),
          onClick: async (e) => {
            e.stopPropagation();
            if (!canDelete || !writable) return;
            try {
              await act("scene.remove", { scene: scene.id, collection: "marks", id: mk.id });
              toast("已移除标记", "info");
            } catch (err) {
              toast(err.message || "移除标记失败", "error");
            }
          },
        },
        mk.kind === "ping" ? `◉ ${mk.text || "Ping"}` : `⚑ ${mk.text || mk.kind}`
      );
      overlay.appendChild(markEl);
    }

    viewport.append(surface);

    // Fog drag or click handler. Events are bound to the surface (the bitmap
    // box), so the padding never receives them at all.
    let groundPointer = null;
    let dragStart = null;
    let previewRect = null;

    function clientToMapCoord(e) {
      return surfacePoint(e.clientX, e.clientY);
    }

    surface.addEventListener("pointerdown", (e) => {
      if (!writable || e.target.closest(".map-token, .map-mark")) return;
      const start = clientToMapCoord(e);
      if (!start || e.button !== 0 || !e.isPrimary) return;
      groundPointer = e.pointerId;
      surface.setPointerCapture(e.pointerId);
      if (mapTool === "fog_reveal" || mapTool === "fog_cover") {
        dragStart = start;
        previewRect = el("div", { class: "map-fog-preview" });
        overlay.appendChild(previewRect);
      }
    });

    surface.addEventListener("pointermove", (e) => {
      if (!dragStart || !previewRect) return;
      const cur = clientToMapCoord(e);
      if (!cur) return;
      const x0 = Math.min(dragStart.x, cur.x);
      const y0 = Math.min(dragStart.y, cur.y);
      const w = Math.abs(cur.x - dragStart.x);
      const h = Math.abs(cur.y - dragStart.y);
      Object.assign(previewRect.style, overlayRect(x0, y0, w, h));
    });

    surface.addEventListener("lostpointercapture", () => {
      groundPointer = null;
      dragStart = null;
      previewRect?.remove();
      previewRect = null;
    });

    surface.addEventListener("pointerup", async (e) => {
      if (!writable || e.pointerId !== groundPointer) return;
      groundPointer = null;
      const pt = clientToMapCoord(e);
      if (dragStart && (mapTool === "fog_reveal" || mapTool === "fog_cover")) {
        const start = dragStart;
        dragStart = null;
        if (previewRect) {
          previewRect.remove();
          previewRect = null;
        }
        if (!pt) return; // released inside the padding: ignore entirely
        const x = Math.min(start.x, pt.x);
        const y = Math.min(start.y, pt.y);
        const w = Math.max(10, Math.abs(pt.x - start.x));
        const h = Math.max(10, Math.abs(pt.y - start.y));
        const clampedW = Math.min(w, 1000 - x);
        const clampedH = Math.min(h, 1000 - y);
        if (clampedW >= 1 && clampedH >= 1) {
          try {
            await act("scene.fog", {
              scene: scene.id,
              mode: mapTool === "fog_reveal" ? "reveal" : "cover",
              x, y, w: clampedW, h: clampedH,
            });
            toast(mapTool === "fog_reveal" ? "已揭示该区域迷雾" : "已遮盖该区域", "ok");
          } catch (err) {
            toast(err.message || "迷雾更新失败", "error");
          }
        }
        return;
      }

      if (mapTool === "move" && selectedTokenId) {
        const tk = (scene.tokens || []).find((t) => t.id === selectedTokenId);
        if (!tk) return;
        if (!pt) return; // clicked the padding instead of the bitmap
        const distUnits = ((Math.hypot(pt.x - tk.x, pt.y - tk.y) / (scene.grid_size || 50)) * (scene.scale || 1)).toFixed(1);
        try {
          await act("scene.move", {
            scene: scene.id,
            id: tk.id,
            x: pt.x,
            y: pt.y,
            path: [{ x: tk.x, y: tk.y }, pt],
          });
          toast(`棋子「${tk.name}」移动约 ${distUnits} ${scene.unit || "m"}`, "ok");
        } catch (err) {
          toast(err.message || "移动失败", "error");
        }
      } else if (mapTool === "ping") {
        if (!pt) return;
        try {
          await act("scene.ping", { scene: scene.id, x: pt.x, y: pt.y, text: view.me?.name || "Ping" });
        } catch (err) {
          toast(err.message || "Ping 失败", "error");
        }
      } else if (mapTool === "mark") {
        if (!pt) return;
        const markInput = el("input", { type: "text", value: "线索点", maxlength: "200", placeholder: "标记说明文字" });
        openModal({
          title: `放置地图标记 (${pt.x}, ${pt.y})`,
          buildBody: (b) => {
            b.append(el("label", { class: "field" }, el("span", { class: "field-label" }, "标记文字"), markInput));
            setTimeout(() => markInput.focus(), 20);
          },
          buildFooter: (f, close) => {
            f.append(
              el("button", { type: "button", class: "btn-ghost", onClick: close }, "取消"),
              el("button", {
                type: "button",
                class: "btn-primary",
                onClick: async () => {
                  try {
                    await act("scene.mark", { scene: scene.id, x: pt.x, y: pt.y, text: markInput.value.trim(), kind: "mark" });
                    toast("地图标记已放置", "ok");
                    close();
                  } catch (err) {
                    toast(err.message || "放置标记失败", "error");
                  }
                },
              }, "确认放置")
            );
          },
        });
      }
    });

    const card = el(
      "div",
      { class: "tool-card" },
      toolBar,
      viewport,
      el("div", { class: "field-hint" }, `网格：${scene.grid} · 比例 1格=${scene.scale}${scene.unit} · 迷雾 ${scene.fog ? "开" : "关"}`)
    );

    // Move Proposals (if any)
    const proposals = scene.proposals || [];
    if (proposals.length) {
      const tokenMap = new Map((scene.tokens || []).map((t) => [t.id, t.name]));
      card.append(
        el(
          "div",
          { style: { display: "flex", flexDirection: "column", gap: "6px", marginTop: "6px" } },
          el("strong", { style: { fontSize: "12px" } }, `待审批移动申请 (${proposals.length})`),
          proposals.map((p) =>
            el(
              "div",
              { class: "banner-alert" },
              el("span", null, `棋子 ${tokenMap.get(p.token) || p.token} 申请移动`),
              admin
                ? el(
                    "div",
                    { style: { display: "flex", gap: "4px" } },
                    el("button", {
                      type: "button",
                      class: "btn-xs btn-primary",
                      onClick: () => act("scene.approve", { scene: scene.id, id: p.id, decision: "accept" }).catch((e) => toast(e.message, "error")),
                    }, "批准"),
                    el("button", {
                      type: "button",
                      class: "btn-xs btn-danger",
                      onClick: () => act("scene.approve", { scene: scene.id, id: p.id, decision: "reject" }).catch((e) => toast(e.message, "error")),
                    }, "拒绝")
                  )
                : el("span", { class: "badge badge-warn" }, "待审批")
            )
          )
        )
      );
    }

    return card;
  }

  function renderBoardScene(scene, view) {
    const writable = isRoomWritable(view) && view.me?.role !== "observer";
    const nodes = scene.nodes || [];
    const edges = scene.edges || [];
    const nodeById = new Map(nodes.map((n) => [n.id, n]));

    const stage = el("div", {
      class: "board-stage",
      style: { transform: `translate(${boardPan.x}px, ${boardPan.y}px) scale(${boardPan.zoom})` },
    });

    // Draw SVG edges
    const svgNS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(svgNS, "svg");
    svg.setAttribute("style", "position:absolute;inset:0;width:2400px;height:2400px;pointer-events:none;overflow:visible;");
    for (const edge of edges) {
      const a = nodeById.get(edge.from);
      const b = nodeById.get(edge.to);
      if (!a || !b) continue;
      const line = document.createElementNS(svgNS, "line");
      line.setAttribute("x1", String((a.x || 0) + 60));
      line.setAttribute("y1", String((a.y || 0) + 24));
      line.setAttribute("x2", String((b.x || 0) + 60));
      line.setAttribute("y2", String((b.y || 0) + 24));
      line.setAttribute("stroke", edge.proposed ? "rgba(217,166,92,0.55)" : "rgba(232,214,184,0.42)");
      line.setAttribute("stroke-width", "1.8");
      if (edge.proposed) line.setAttribute("stroke-dasharray", "5,4");
      svg.appendChild(line);
    }
    stage.appendChild(svg);

    for (const n of nodes) {
      stage.appendChild(
        el(
          "div",
          {
            class: "board-node",
            dataset: { kind: n.kind || "note" },
            style: { left: `${n.x || 0}px`, top: `${n.y || 0}px` },
            onClick: (e) => {
              e.stopPropagation();
              if (writable) openNodeModal(scene, n);
            },
          },
          el("div", { class: "board-node-title" }, `${NODE_KIND_LABELS[n.kind] || "卡片"} · ${n.title}`),
          n.text ? el("div", { class: "board-node-text" }, n.text) : null
        )
      );
    }

    const canvas = el("div", { class: "board-canvas" }, stage);
    let panning = null;
    canvas.addEventListener("pointerdown", (e) => {
      if (e.target !== canvas && e.target !== stage) return;
      panning = { startX: e.clientX, startY: e.clientY, origX: boardPan.x, origY: boardPan.y };
    });
    canvas.addEventListener("pointermove", (e) => {
      if (!panning) return;
      boardPan.x = panning.origX + (e.clientX - panning.startX);
      boardPan.y = panning.origY + (e.clientY - panning.startY);
      stage.style.transform = `translate(${boardPan.x}px, ${boardPan.y}px) scale(${boardPan.zoom})`;
    });
    canvas.addEventListener("pointerup", () => { panning = null; });

    return el(
      "div",
      { class: "tool-card" },
      el(
        "div",
        { style: { display: "flex", flexWrap: "wrap", gap: "6px" } },
        writable ? el("button", { type: "button", class: "btn-xs btn-soft", onClick: () => openNodeModal(scene) }, "+ 卡片") : null,
        writable ? el("button", { type: "button", class: "btn-xs", onClick: () => openEdgeModal(scene) }, "+ 连线") : null,
        el("button", {
          type: "button",
          class: "btn-xs btn-ghost",
          onClick: () => {
            boardPan = { x: 0, y: 0, zoom: 1 };
            stage.style.transform = "translate(0px, 0px) scale(1)";
          },
        }, "重置视角")
      ),
      canvas,
      el("div", { class: "field-hint" }, `共 ${nodes.length} 张卡片、${edges.length} 条连线 · 拖拽画布可平移，点击卡片编辑`)
    );
  }

  function render() {
    clear(root);
    if (!currentView) return;
    const scenes = currentView.scenes || { active: null, items: [] };
    const items = scenes.items || [];
    const admin = isSceneAdmin(currentView);
    const activeId = scenes.active || null;
    const activeVisible = Boolean(activeId && items.some((it) => it.id === activeId));

    const visibleActiveId = activeVisible ? activeId : null;

    // Follow the room-wide active scene unless the user deliberately previewed
    // another one. A vanished target (deleted / hidden / re-activated) always
    // resets to following so nobody is stranded on a stale local preview.
    const localVisible = Boolean(localSceneId && items.some((it) => it.id === localSceneId));
    if (!localVisible) {
      followActive = true;
      localSceneId = visibleActiveId || items[0]?.id || null;
    } else if (followActive) {
      if (visibleActiveId) {
        localSceneId = visibleActiveId;
      }
      // activeId === null means the room has no visible active scene: keep the
      // local pick on screen and do not fabricate one.
    } else if (visibleActiveId && localSceneId === visibleActiveId) {
      // The locally previewed scene is now the room-wide active scene (either
      // activated here or by another admin): resume following cleanly.
      followActive = true;
    }

    const following = followActive && activeVisible;
    const sceneSelect = el(
      "select",
      { style: { flex: "1" }, "aria-label": "切换场景", "data-testid": "scene-select" },
      items.length
        ? items.map((s) =>
            el(
              "option",
              { value: s.id, selected: s.id === localSceneId },
              `${s.kind === "board" ? "🗂 白板" : "🗺 地图"} · ${s.name}${s.id === activeId ? " ★" : ""}`
            )
          )
        : el("option", { value: "" }, "暂无可见场景")
    );
    sceneSelect.addEventListener("change", () => {
      const picked = sceneSelect.value;
      localSceneId = picked;
      // Picking the active scene by hand resumes following; anything else is a
      // deliberate local preview that must survive later room updates.
      followActive = picked === activeId;
      selectedTokenId = null;
      lastDigest = "";
      render();
    });

    const topControls = el(
      "div",
      { style: { display: "flex", gap: "6px", flexWrap: "wrap", alignItems: "center" } },
      sceneSelect,
      activeVisible && !following
        ? el("button", {
            type: "button",
            class: "btn-xs btn-room-accent",
            "data-testid": "scene-follow-active",
            title: "跟随全房当前场景",
            onClick: () => {
              followActive = true;
              localSceneId = activeId;
              selectedTokenId = null;
              lastDigest = "";
              render();
              toast("已恢复跟随全房场景", "ok");
            },
          }, "↻ 恢复跟随")
        : null,
      admin ? el("button", { type: "button", class: "btn-xs btn-soft", onClick: () => openCreateSceneModal("map") }, "+ 地图") : null,
      admin ? el("button", { type: "button", class: "btn-xs btn-soft", onClick: () => openCreateSceneModal("board") }, "+ 白板") : null
    );
    root.append(topControls);

    const activeScene = items.find((s) => s.id === localSceneId) || null;
    if (!activeScene) {
      root.append(el("div", { class: "empty-state" }, "房间尚无可见地图或推理白板。"));
      return;
    }

    if (following || (!activeVisible && activeId === null)) {
      root.append(
        el("div", { class: "field-hint", "data-testid": "scene-follow-state" },
          following ? "★ 正在跟随全房当前场景" : "全房当前无激活场景，显示本地选择")
      );
    } else if (!followActive || !activeVisible) {
      root.append(
        el("div",
          { class: "banner-alert warn", "data-testid": "scene-local-preview" },
          activeVisible
            ? "本地预览中：全房当前场景是别的场景，其他同步不会把你切走。"
            : "本地预览中：全房当前场景尚未可见（已删除或被隐藏），可切换或恢复跟随。"
        )
      );
    }

    if (admin) {
      root.append(
        el(
          "div",
          { style: { display: "flex", gap: "6px", justifyContent: "space-between", alignItems: "center" } },
          el("span", { class: "field-hint" }, activeScene.id === scenes.active ? "★ 当前全房激活场景" : "仅本人本地预览"),
          el(
            "div",
            { style: { display: "flex", gap: "5px" } },
            activeScene.id !== scenes.active
              ? el("button", {
                  type: "button",
                  class: "btn-xs btn-soft",
                  onClick: () => {
                    const targetSceneId = activeScene.id;
                    act("scene.activate", { scene: targetSceneId })
                      .then(() => {
                        if (localSceneId === targetSceneId) {
                          followActive = true;
                          lastDigest = "";
                          if (currentView?.scenes?.active === targetSceneId) render();
                        }
                        toast("已设为当前场景", "ok");
                      })
                      .catch((e) => toast(e.message, "error"));
                  },
                }, "设为当前")
              : null,
            el("button", {
              type: "button",
              class: "btn-xs btn-danger",
              onClick: async () => {
                if (!window.confirm(`确定删除场景「${activeScene.name}」吗？`)) return;
                try {
                  await act("scene.delete", { scene: activeScene.id });
                  localSceneId = null;
                  followActive = true;
                  toast("场景已删除", "info");
                } catch (err) {
                  toast(err.message || "删除失败", "error");
                }
              },
            }, "删除")
          )
        )
      );
    }

    if (activeScene.kind === "board") {
      root.append(renderBoardScene(activeScene, currentView));
    } else {
      root.append(renderMapScene(activeScene, currentView));
    }
  }

  return {
    el: root,
    update(view) {
      currentView = view;
      const digest = JSON.stringify({
        scenes: view?.scenes,
        localSceneId,
        followActive,
        mapTool,
        selectedTokenId,
        admin: isSceneAdmin(view),
      });
      if (digest !== lastDigest) {
        lastDigest = digest;
        render();
      }
    },
  };
}
