// Small line icons on a common 24-unit grid. No external sprite or icon font.
const paths = {
  dice: "M12 2 22 7v10l-10 5-10-5V7z M12 2 5 16h14z M2 7l10 3 10-3M12 16v6",
  left: "m14.5 5-7 7 7 7",
  right: "m9.5 5 7 7-7 7",
  arrow: "M3 12h17m-7-7 7 7-7 7",
  sound: "M2 9h4l5-4v14l-5-4H2ZM15 8q4 4 0 8m3-11q7 7 0 14",
  mute: "M2 9h4l5-4v14l-5-4H2Zm13.5.5 5.5 5.5m0-5.5L15.5 15",
  expand: "M3 9V3h6m6 0h6v6m0 6v6h-6m-6 0H3v-6",
  shrink: "M9 3v6H3m12-6v6h6M3 15h6v6m6 0v-6h6",
  close: "M5 5l14 14M19 5 5 19",
  plus: "M12 4v16M4 12h16",
  join: "M14 4h6v16h-6M3 12h13m-5-5 5 5-5 5",
  book: "M12 6C9 4 5 4 2 5v14c3-1 7-1 10 1 3-2 7-2 10-1V5c-3-1-7-1-10 1v14",
  star: "M12 1c1.5 8 3 9.5 10.5 11C15 13.5 13.5 15 12 23 10.5 15 9 13.5 1.5 12 9 10.5 10.5 9 12 1Z",
  chat: "M4 4h16q2 0 2 2v9q0 2-2 2H9l-6 4v-4q-1 0-1-2V6q0-2 2-2Zm3 5h10M7 13h6",
  people: "M2 20v-1q0-5 7-5t7 5v1M9 4a3.6 3.6 0 1 1 0 7.2A3.6 3.6 0 1 1 9 4ZM16 4a3.5 3.5 0 0 1 0 7m2 3q4 1 4 6",
  map: "m2 5 6-2 8 3 6-2v15l-6 2-8-3-6 2ZM8 3v15M16 6v15",
  sheet: "M5 3h14q1 0 1 1v16q0 1-1 1H5q-1 0-1-1V4q0-1 1-1ZM12 6a2.5 2.5 0 1 0 .01 0M8 14q4-4 8 0m-8 3h8",
  combat: "m3 3 5 1 11 12-3 3L4 8Zm11 17 6-6m-3 3 4 4M15 8l3-4 3-1-1 5-3 3M4 14l6 6M3 21l6-6",
  studio: "M3 6h3m4 0h11M3 12h11m4 0h3M3 18h3m4 0h11M6 4h4v4H6Zm8 6h4v4h-4Zm-8 6h4v4H6Z",
  search: "M10 3a7 7 0 1 0 .01 0ZM15 15l6 6",
  copy: "M8 8h12v13H8ZM4 16H3V3h12v1",
  pin: "M19 10c0 5-7 12-7 12S5 15 5 10a7 7 0 0 1 14 0ZM12 7a2.6 2.6 0 1 0 .01 0Z",
};

export function icon(name, size = 20) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  for (const [key, value] of Object.entries({
    width: size, height: size, viewBox: "0 0 24 24", "aria-hidden": "true",
    fill: "none", stroke: "currentColor", "stroke-width": 1.65,
    "stroke-linecap": "round", "stroke-linejoin": "round",
  })) svg.setAttribute(key, value);
  const path = document.createElementNS(ns, "path");
  path.setAttribute("d", paths[name]);
  svg.append(path);
  return svg;
}
