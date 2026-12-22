import { el, openModal, toast } from "./dom.js";
import { artURL, isUpload } from "./tactical-grid.js";

export function openPortrait(view, card, media, act, refresh) {
  const file = el("input", { type: "file", accept: "image/png,image/jpeg,image/webp",
    "aria-label": "上传战棋立绘", "data-testid": "portrait-file" });
  const items = (view.tacticalAssets || []).filter(a => a.kind === "token" && isUpload(a.id));
  const choose = el("select", { "aria-label": "本团棋子素材" },
    el("option", { value: "" }, "选择已有立绘"),
    items.map(a => el("option", { value: a.id }, a.name)));
  const preview = el("img", { alt: "立绘预览", hidden: true,
    style: { width: "100%", height: "160px", objectFit: "contain" } });
  const save = el("button", { type: "button", class: "btn-primary", disabled: true }, "使用所选立绘");
  const reset = el("button", { type: "button", class: "btn-ghost", disabled: !card.portrait }, "恢复默认");
  const abort = new AbortController();
  let objectURL;
  function release() {
    if (objectURL) URL.revokeObjectURL(objectURL);
    objectURL = null;
  }
  function show(ref) {
    release();
    const image = file.files[0];
    if (image) objectURL = URL.createObjectURL(image);
    const url = objectURL || artURL(view, "token", ref);
    preview.hidden = !url;
    if (url) preview.src = url;
    else preview.removeAttribute("src");
    save.textContent = image ? "上传并使用" : "使用所选立绘";
    save.disabled = !image && !choose.value;
  }
  choose.onchange = () => { file.value = ""; show(choose.value); };
  file.onchange = () => {
    const image = file.files[0];
    if (image && (image.size > 4 * 1024 * 1024 ||
        (image.type && !["image/png", "image/jpeg", "image/webp"].includes(image.type)))) {
      file.value = "";
      toast("请选择不超过 4 MB 的 PNG、JPEG 或 WebP 立绘", "error");
      show(choose.value || card.portrait);
      return;
    }
    choose.value = "";
    show("");
  };
  show(card.portrait);
  async function apply(clear, close) {
    const image = clear ? null : file.files[0];
    let art = clear ? "" : choose.value;
    for (const node of [file, choose, save, reset]) node.disabled = true;
    try {
      if (image) {
        // The map catalog can also be read by assistants without card access.
        // Avoid copying filenames or hidden character names to it.
        const name = "角色立绘 " + image.size.toString(36).toUpperCase();
        const result = await media.uploadBinary("/api/rooms/" + view.id + "/tactical-assets?kind=token", image, {
          kind: "background", signal: abort.signal, extraHeaders: { "X-Filename": encodeURIComponent(name) },
        });
        if (abort.signal.aborted) return;
        art = result.id;
        if (!items.some(item => item.id === art)) {
          choose.append(el("option", { value: art }, result.name));
          items.push(result);
        }
        choose.value = art;
        file.value = "";
        show(art);
        save.disabled = true;
      }
      await act("game.card_portrait", { card: card.id, art });
      if (abort.signal.aborted) return;
      close();
      toast(clear ? "已恢复默认立绘" : "已更新战棋立绘", "ok");
      refresh?.();
    } catch (error) {
      if (!abort.signal.aborted) toast(error.message || "立绘设置失败", "error");
    } finally {
      file.disabled = choose.disabled = false;
      reset.disabled = !card.portrait;
      save.disabled = !file.files[0] && !choose.value;
    }
  }
  return openModal({
    title: "战棋立绘 · " + card.name,
    buildBody(body) {
      body.append(preview, el("p", null, "仅本团使用。能看到该棋子的团员也能看到立绘。恢复默认会保留上传的素材。"),
        el("label", { class: "field" }, "本团棋子素材", choose),
        el("label", { class: "field" }, "或上传静态 PNG、JPEG、WebP（最多 4 MB）", file));
    },
    buildFooter(footer, close) {
      reset.onclick = () => apply(true, close);
      save.onclick = () => apply(false, close);
      footer.append(reset, save);
    },
    onClose() { abort.abort(); release(); },
  });
}
