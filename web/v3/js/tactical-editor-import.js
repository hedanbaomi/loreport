import { MAX_SIDE } from "./tactical-coordinates.js";
import { mediaClient, validateImageFile } from "/media-shared.js";
import { el, toast } from "./dom.js";
import { coords, isUpload } from "./tactical-grid.js";
import { cropBox, rasterize, sourceGrid } from "./tactical-editor-geometry.js";

async function readSource(file) {
  if (!file.size || file.size > 24 * 1024 * 1024) throw new Error("请选择 24 MiB 以内的文件。");
  const name = file.name.replace(/\.[^.]+$/, "").slice(0, 80).trim() || "导入地图";
  let doc, image = file, source;
  if (/\.(uvtt|dd2vtt|df2vtt|json)$/i.test(file.name)) {
    doc = JSON.parse(await file.text());
    source = sourceGrid(doc);
    image = null;
    if (doc.image) {
      if (typeof doc.image !== "string") throw new Error("UVTT 底图格式不正确。");
      const raw = atob(doc.image.replace(/^data:image\/(png|jpeg|webp);base64,/i, ""));
      const bytes = new Uint8Array(raw.length);
      for (let i = 0; i < raw.length; i++) bytes[i] = raw.charCodeAt(i);
      const ext = raw.startsWith("RIFF") ? "webp" : bytes[0] === 255 ? "jpg" : "png";
      image = new File([bytes], "map." + ext);
      delete doc.image;
    }
  }
  let bitmap;
  if (image) {
    const valid = await validateImageFile(image, { maxBytes: 16 * 1024 * 1024 });
    if (!valid.ok || !["image/jpeg", "image/png", "image/webp"].includes(valid.mime)) {
      throw new Error(valid.error || "请选择 PNG、JPEG 或 WebP 位图。");
    }
    bitmap = new Image();
    const url = URL.createObjectURL(image);
    try {
      await new Promise((resolve, reject) => {
        bitmap.onload = resolve;
        bitmap.onerror = () => reject(new Error("无法读取位图。"));
        bitmap.src = url;
      });
    } finally { URL.revokeObjectURL(url); }
    const { naturalWidth: width, naturalHeight: height } = bitmap;
    if (width * height > 16000000 || Math.min(width, height) < 2) throw new Error("图片尺寸须至少为 2 × 2，最多 1600 万像素。");
    source ||= { width, height, pitch: Math.max(1, Math.min(Math.min(width, height) / 2, Math.floor(Math.max(width, height) / 12))) };
  }
  return { ...source, bitmap, name, doc };
}

function preview(canvas, source, box, layout) {
  const scale = Math.min(1200 / source.width, 720 / source.height);
  canvas.width = Math.max(1, Math.round(source.width * scale));
  canvas.height = Math.max(1, Math.round(source.height * scale));
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  if (source.bitmap) ctx.drawImage(source.bitmap, 0, 0, source.width, source.height);
  ctx.fillStyle = "#040a15aa";
  ctx.beginPath();
  ctx.rect(0, 0, source.width, source.height);
  ctx.rect(box.left, box.top, box.width, box.height);
  ctx.fill("evenodd");
  ctx.translate(box.left, box.top);
  ctx.scale(box.pitch, box.pitch);
  const mark = (x, y, color) => {
    ctx.fillStyle = color;
    ctx.fillRect(x, y, 1, 1);
  };
  layout.rows.forEach((row, y) => [...row].forEach((s, x) => {
    if (s === "#") mark(x, y, "#b44d4ebd");
  }));
  for (const { at } of layout.environment?.doors || []) mark(...coords(at), "#69d8a9ce");
  for (const at of layout.environment?.windows || []) mark(...coords(at), "#78d2efce");
  for (const { at } of layout.environment?.lights || []) mark(...coords(at), "#ffc356cf");
  ctx.beginPath();
  for (let x = 0; x <= box.cols; x++) { ctx.moveTo(x, 0); ctx.lineTo(x, box.rows); }
  for (let y = 0; y <= box.rows; y++) { ctx.moveTo(0, y); ctx.lineTo(box.cols, y); }
  for (const [width, color] of [[3, "#12121bc0"], [1.5, "#ffedb8"]]) {
    ctx.strokeStyle = color;
    ctx.lineWidth = width / (scale * box.pitch);
    ctx.stroke();
  }
}

async function upload(view, source, box, signal) {
  const canvas = document.createElement("canvas");
  const size = Math.min(1920 / Math.max(box.width, box.height), 1);
  canvas.width = Math.round(box.width * size);
  canvas.height = Math.round(box.height * size);
  const image = source.bitmap, sx = image.naturalWidth / source.width, sy = image.naturalHeight / source.height;
  canvas.getContext("2d").drawImage(image, box.left * sx, box.top * sy, box.width * sx, box.height * sy,
    0, 0, canvas.width, canvas.height);
  const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/webp", .92));
  if (!blob || blob.size > 4 * 1024 * 1024) throw new Error("导出失败或底图超过 4 MiB，请缩小选区。");
  const imageFile = new File([blob], blob.type === "image/webp" ? "map.webp" : "map.png", { type: blob.type });
  return mediaClient.uploadBinary("/api/rooms/" + view.id + "/tactical-assets?kind=background", imageFile, {
    kind: "background", signal, extraHeaders: { "X-Filename": encodeURIComponent([...source.name].slice(0, 24).join("")) },
  });
}

export function importPanel(view, apply, signal) {
  const file = el("input", { type: "file", "data-testid": "edit-file", "aria-label": "选择地图文件",
    accept: ".uvtt,.dd2vtt,.df2vtt,.json,image/png,image/jpeg,image/webp" });
  const canvas = el("canvas", { "data-testid": "edit-crop", "aria-label": "底图裁剪与网格预览" });
  const note = el("small", { role: "status" });
  const inputs = {};
  const fields = el("div", { class: "te-fields" });
  for (const [key, label] of Object.entries({ cols: "列数", rows: "行数", pitch: "格距 px", left: "左边距 px", top: "上边距 px" })) {
    const count = key === "cols" || key === "rows";
    inputs[key] = el("input", { type: "number", min: count ? 2 : key === "pitch" ? 1 : 0,
      max: count ? MAX_SIDE : undefined, step: count ? 1 : "any", "data-testid": "edit-" + key, onInput: update });
    fields.append(el("label", null, label, inputs[key]));
  }
  const local = el("button", { type: "button", "data-testid": "edit-import", onClick: () => commit(false) }, "仅应用地形");
  const send = el("button", { type: "button", class: "btn-primary", "data-testid": "edit-upload",
    onClick: () => commit(true) }, "上传底图并应用");
  const settings = el("div", { class: "te-settings", hidden: true }, fields, canvas,
    el("small", null, "红墙、绿门、蓝窗、黄灯。墙线按格近似，应用会替换草稿，可撤销。上传的图片会留在本团素材中。"),
    el("div", { class: "te-row" }, local, send));
  const panel = el("details", { class: "te-import" }, el("summary", null, "导入底图或 UVTT / DD2VTT"),
    el("small", null, "本地预览 · PNG、JPEG、WebP 或通用 VTT 文件。调整格距和边距，或在预览中拖动选区。"), file, note, settings);
  let source, pending, revision = 0;
  function update() {
    pending = null;
    try {
      const box = cropBox(Object.fromEntries(Object.entries(inputs).map(([k, v]) => [k, v.valueAsNumber])), source);
      const geometry = source.doc ? rasterize(source.doc, box) : { rows: Array(box.rows).fill(".".repeat(box.cols)) };
      preview(canvas, source, box, geometry);
      canvas.hidden = false;
      pending = { box, layout: { version: 1, name: source.name, fog: false, activate: true, tokens: [], ...geometry } };
      note.textContent = source.width + " × " + source.height + " px · 选区 " + box.cols + " × " + box.rows + " 格";
    } catch (e) {
      canvas.hidden = true;
      note.textContent = e.message;
    }
    local.disabled = send.disabled = !pending;
  }
  let drag;
  canvas.onpointerdown = event => {
    if (!pending || send.disabled || drag || event.button !== 0) return;
    canvas.setPointerCapture(event.pointerId);
    drag = { id: event.pointerId, x: event.clientX, y: event.clientY, box: pending.box };
  };
  canvas.onpointermove = event => {
    if (event.pointerId !== drag?.id || send.disabled) return;
    const bounds = canvas.getBoundingClientRect();
    const { box, x, y } = drag;
    const clamp = (n, max) => Math.max(0, Math.min(max, Math.round(n)));
    inputs.left.value = clamp(box.left + (event.clientX - x) * source.width / bounds.width, source.width - box.width);
    inputs.top.value = clamp(box.top + (event.clientY - y) * source.height / bounds.height, source.height - box.height);
    update();
  };
  canvas.onlostpointercapture = () => { drag = null; };
  file.onchange = async () => {
    const selected = file.files[0], key = ++revision;
    settings.hidden = true;
    if (!selected) return;
    note.textContent = "正在读取本地文件…";
    try {
      const result = await readSource(selected);
      if (signal.aborted || key !== revision) return;
      source = result;
      inputs.cols.value = Math.min(MAX_SIDE, Math.floor(source.width / source.pitch + 1e-8));
      inputs.rows.value = Math.min(MAX_SIDE, Math.floor(source.height / source.pitch + 1e-8));
      inputs.pitch.value = source.pitch;
      inputs.top.value = inputs.left.value = 0;
      local.hidden = !source.doc;
      send.hidden = !source.bitmap;
      settings.hidden = false;
      panel.open = true;
      update();
    } catch (e) { if (key === revision) note.textContent = e.message; }
  };
  async function commit(withImage) {
    if (!pending || signal.aborted) return;
    const { box, layout } = pending;
    const controls = [file, local, send, ...Object.values(inputs)];
    controls.forEach(node => { node.disabled = true; });
    try {
      let item;
      if (withImage) {
        item = await upload(view, source, box, signal);
        if (signal.aborted) return;
        if (!isUpload(item?.id)) throw new Error("未取得战役底图编号。");
      }
      apply(item ? { ...layout, aligned: true, theme: item.id } : layout, item);
      panel.open = false;
      toast(item ? "底图已上传到本团，地图仍是草稿" : "已导入地形，尚未上传图片", "ok");
    } catch (e) { if (!signal.aborted) toast(e.message, "error"); }
    finally { controls.forEach(node => { node.disabled = false; }); }
  }
  return panel;
}
