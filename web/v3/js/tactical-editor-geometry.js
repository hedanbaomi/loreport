/** Pure, bounded conversion from Universal VTT world coordinates to square cells. */
import { MAX_SIDE, cellName } from "./tactical-coordinates.js";

const check = (ok, message = "请检查 UVTT 坐标和网格设置。") => {
  if (!ok) throw new Error(message);
};
const finite = n => Number.isFinite(n) && Math.abs(n) <= 1000000;
const point = p => finite(p?.x) && finite(p?.y);
const list = (items = [], limit = 4096) => {
  check(Array.isArray(items) && items.length <= limit, "UVTT 图层格式不正确，或对象过多。");
  return items;
};


export function sourceGrid(doc) {
  const { map_origin: origin = { x: 0, y: 0 }, map_size: size, pixels_per_grid: pitch } = doc?.resolution || {};
  check(point(origin) && point(size) && size.x >= 2 && size.y >= 2 &&
    size.x <= 4096 && size.y <= 4096 && finite(pitch) && pitch >= 1 && pitch <= 8192);
  return { origin, pitch, width: size.x * pitch, height: size.y * pitch };
}

export function cropBox({ cols, rows, left, top, pitch }, source) {
  check([cols, rows].every(n => Number.isInteger(n) && n >= 2 && n <= MAX_SIDE), "行列数须在 2 至 36 之间。");
  check([left, top, pitch].every(finite) && left >= 0 && top >= 0 && pitch >= 1 &&
    left + cols * pitch <= source.width + 1e-6 && top + rows * pitch <= source.height + 1e-6,
  "网格超出图片，请缩小格距、行列数或偏移量。");
  return { cols, rows, left, top, pitch, width: cols * pitch, height: rows * pitch };
}

// Split only at visible cell boundaries. Taking interval midpoints avoids adding
// a spurious cell beyond an endpoint and bounds work even for long off-map lines.
function trace(a, b, cols, rows, visit) {
  const cuts = [0, 1];
  for (const [start, delta, limit] of [[a.x, b.x - a.x, cols], [a.y, b.y - a.y, rows]]) {
    if (!delta) continue;
    for (let n = 0; n <= limit; n++) {
      const t = (n - start) / delta;
      if (t > 0 && t < 1) cuts.push(t);
    }
  }
  cuts.sort((x, y) => x - y);
  for (let i = 1; i < cuts.length; i++) {
    if (cuts[i] - cuts[i - 1] < 1e-12) continue;
    const t = (cuts[i] + cuts[i - 1]) / 2;
    visit({ x: a.x + t * (b.x - a.x), y: a.y + t * (b.y - a.y) });
  }
}

export function rasterize(doc, box) {
  const source = sourceGrid(doc);
  const { cols, rows, left, top, pitch } = cropBox(box, source);
  const grid = Array.from({ length: rows }, () => Array(cols).fill("."));
  const doors = new Map(), lights = new Map(), windows = new Set();
  function convert(p) {
    check(point(p));
    return { x: ((p.x - source.origin.x) * source.pitch - left) / pitch,
      y: ((p.y - source.origin.y) * source.pitch - top) / pitch };
  }
  function inside(p, apply) {
    const x = Math.floor(p.x), y = Math.floor(p.y);
    if (x >= 0 && x < cols && y >= 0 && y < rows) apply(x, y, cellName(x, y));
  }
  let budget = 12000;
  for (const walls of [doc.line_of_sight, doc.objects_line_of_sight]) {
    for (const line of list(walls)) {
      budget -= list(line, 12000).length;
      check(budget >= 0 && line.length >= 2, "UVTT 墙线过多或缺少端点。");
      const points = line.map(convert);
      for (let i = 1; i < points.length; i++) {
        trace(points[i - 1], points[i], cols, rows, p => inside(p, (x, y) => { grid[y][x] = "#"; }));
      }
    }
  }
  for (const portal of list(doc.portals, 1024)) {
    check(portal && (portal.closed === undefined || typeof portal.closed === "boolean"));
    const bounds = list(portal.bounds, 2).map(convert);
    const place = p => inside(p, (x, y, at) => {
      grid[y][x] = ".";
      if (portal.type === "window" || portal.window === true) {
        windows.add(at);
        doors.delete(at);
      } else {
        windows.delete(at);
        doors.set(at, { at, open: portal.closed === false });
      }
    });
    if (bounds.length === 2) trace(...bounds, cols, rows, place);
    else place(convert(portal.position));
  }
  for (const light of list(doc.lights, 1024)) {
    check(finite(light?.range) && light.range >= 0 && (light.intensity === undefined || finite(light.intensity)));
    inside(convert(light.position), (x, y, at) => {
      if (doors.has(at) || windows.has(at)) return;
      grid[y][x] = ".";
      const radius = Math.max(1, Math.min(MAX_SIDE, Math.round(light.range * source.pitch / pitch)));
      lights.set(at, { at, radius, on: light.intensity === undefined || light.intensity > 0 });
    });
  }
  check(doors.size <= 64 && windows.size <= 128 && lights.size <= 32, "选区超过 64 扇门、128 扇窗或 32 盏灯，请缩小选区。");
  return { rows: grid.map(row => row.join("")), environment: {
    vision: true, dark: false, doors: [...doors.values()], windows: [...windows], lights: [...lights.values()],
  } };
}

export function stroke(a, b, rectangle) {
  const cells = [];
  if (rectangle) {
    for (let y = Math.min(a.y, b.y); y <= Math.max(a.y, b.y); y++) {
      for (let x = Math.min(a.x, b.x); x <= Math.max(a.x, b.x); x++) cells.push({ x, y });
    }
  } else {
    const n = Math.max(1, Math.abs(b.x - a.x), Math.abs(b.y - a.y));
    for (let i = 0; i <= n; i++) cells.push({
      x: Math.round(a.x + (b.x - a.x) * i / n), y: Math.round(a.y + (b.y - a.y) * i / n),
    });
  }
  return cells;
}
