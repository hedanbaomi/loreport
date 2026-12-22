/** Public catalog. Only one page of artwork is requested from the curated sources. */
import { el } from "./dom.js";
import { bestiary } from "./tactical-grid.js";
import { figure } from "./tactical-board.js";

const licensePages = {
  "CC BY 3.0": "https://creativecommons.org/licenses/by/3.0/",
  "CC BY 4.0": "https://creativecommons.org/licenses/by/4.0/",
  "CC BY-SA 3.0": "https://creativecommons.org/licenses/by-sa/3.0/",
  "CC BY-SA 4.0": "https://creativecommons.org/licenses/by-sa/4.0/",
  "GPL-2.0-or-later": "https://www.gnu.org/licenses/old-licenses/gpl-2.0.html",
};
const link = (text, href) => el("a", { href, target: "_blank", rel: "noopener noreferrer" }, text);
const pageSize = 12;

export function monsterGallery(view, select) {
  if (!bestiary.size) {
    select(null);
    return el("p", { role: "status" }, "怪物图鉴暂时不可用，可先使用内置棋子或本团素材。");
  }
  let page = 0;
  const search = el("input", { type: "search", placeholder: "搜索中文、英文或别名", "aria-label": "搜索怪物" });
  const game = el("select", { "aria-label": "筛选规则" },
    el("option", { value: "all" }, "全部规则"),
    el("option", { value: "dnd" }, "D&D"),
    el("option", { value: "coc" }, "CoC"));
  game.value = ["coc", "dnd"].includes(view.ruleset) ? view.ruleset : "all";
  const list = el("div", { class: "art-grid", "data-kind": "monsters" });
  const count = el("span", { class: "field-hint", role: "status" });
  const move = (text, by) => el("button", { type: "button", class: "btn-sm",
    onClick: () => { page += by; update(); } }, text);
  const prev = move("上一页", -1), next = move("下一页", 1);
  const credit = el("div", { class: "monster-credit" });
  function inspect(item) {
    select(item);
    credit.replaceChildren(
      el("strong", null, item.name, " · ", item.en),
      el("span", null, item.author + " · ", link(item.title || "原图与出处", item.source),
        " · ", link(item.license, licensePages[item.license])),
      ...(item.note ? [el("span", null, item.note)] : []));
  }
  function update(reset = false) {
    if (reset) page = 0;
    select(null);
    const term = search.value.toLowerCase().trim();
    const items = [...bestiary.values()].filter(m =>
      (game.value === "all" || m.games.includes(game.value)) &&
      [m.name, m.en, ...m.aliases].some(n => n.toLowerCase().includes(term)));
    if (game.value !== "all") items.sort((a, b) => a.games.length - b.games.length);
    const pages = Math.ceil(items.length / pageSize);
    count.textContent = items.length ? items.length + " 种 · " + (page + 1) + " / " + pages + " 页" : "没有匹配的怪物";
    prev.disabled = page === 0;
    next.disabled = page + 1 >= pages;
    credit.replaceChildren(el("span", null, "图片来自公开图源，选择后查看画师和许可。外链不可用时显示本地棋子。"));
    list.replaceChildren(...items.slice(page * pageSize, (page + 1) * pageSize).map(m =>
      el("button", { type: "button", "data-art": m.id, "aria-label": m.name, title: m.name + " / " + m.en,
        "aria-pressed": "false", onClick: () => inspect(m) },
      el("span", { class: "art-picture" }, figure({ name: m.name, art: m.id }, view)),
      el("span", { class: "art-caption" }, m.name, el("small", null, m.en)))));
  }
  search.addEventListener("input", () => update(true));
  game.addEventListener("change", () => update(true));
  update();
  return el("section", { class: "monster-gallery" },
    el("div", { class: "monster-search" }, search, game),
    el("div", { class: "monster-pages" }, count, prev, next), credit, list);
}
