import { el } from "/v2/js/dom.js";

// The landing table is local. Its scene notes and rolls never enter a campaign.
const places = [
  { name: "潮线灯塔", note: "灯还亮着。隔着蒙盐的玻璃，你看见旋梯尽头有个影子。", action: "观察灯室", dc: 12 },
  { name: "系缆栈桥", note: "木板还在滴水。缆绳刚刚割断，断口朝向停在岸边的小艇。", action: "检查缆绳", dc: 10 },
  { name: "林间小径", note: "两行靴印穿过松林。靠海的一行更深，像是有人提着重物上山。", action: "追踪足迹", dc: 14 },
];

export function islandDesk() {
  const heading = el("output", { class: "site-title", "aria-label": "当前地点" });
  const note = el("p", { class: "location-note" });
  const target = el("span", { class: "notation" });
  const outcome = el("output", { class: "roll-result", "aria-live": "polite" });
  const roll = el("button", { class: "roll-button", type: "button" });
  const chart = el("div", { class: "island-chart" },
    el("img", { class: "island-art", src: "./tide-map.webp", width: 1360, height: 907,
      srcset: "./tide-map-small.webp 650w, ./tide-map.webp 1360w", sizes: "(max-width: 760px) 95vw, 69vw",
      fetchpriority: "high", alt: "岩岛上的灯塔、小艇与林间石径" }));
  const locations = el("div", { class: "site-tabs", "aria-label": "选择地点", role: "group" });
  let active = 0;
  function choose(index) {
    active = index;
    const site = places[index];
    heading.textContent = site.name;
    note.textContent = site.note;
    target.textContent = "1d20 + 2 / DC " + site.dc;
    roll.textContent = site.action + "  ↗";
    outcome.textContent = "";
    for (const group of [chart, locations]) {
      for (const button of group.querySelectorAll("button"))
        button.setAttribute("aria-pressed", String(Number(button.dataset.site) === index));
    }
  }
  places.forEach((site, index) => {
    const props = { type: "button", dataset: { site: index }, onClick: () => choose(index) };
    chart.append(el("button", { ...props, class: "site-pin", "aria-label": "查看" + site.name }, String(index + 1)));
    locations.append(el("button", { ...props, class: "site-tab" },
      el("span", { "aria-hidden": "true" }, "0" + (index + 1)), site.name));
  });
  roll.addEventListener("click", () => {
    const die = Math.floor(Math.random() * 20) + 1;
    const total = die + 2;
    outcome.textContent = die + " + 2 = " + total + " · " + (total >= places[active].dc ? "成功" : "失败");
  });
  choose(0);
  return el("section", { class: "island-frame app-frame", "aria-label": "离线场景试玩" },
    el("div", { class: "chart-column" },
      el("div", { class: "chart-band" }, el("b", null, "雾岬岛"), el("span", { lang: "en" }, "CAPE MIST / SCENE MAP")),
      chart, locations),
    el("div", { class: "scene-inspector" },
      el("div", { class: "inspector-title" }, el("span", { class: "status-dot" }), "场景试玩"),
      heading, note,
      el("div", { class: "local-check" }, target, roll, outcome, el("small", null, "试掷只在本页显示。"))));
}
