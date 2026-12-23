import { test } from "node:test";
import assert from "node:assert/strict";
import { cropBox, rasterize, sourceGrid, stroke } from "../web/v3/js/tactical-editor-geometry.js";

const p = (x, y) => ({ x, y });
const doc = {
  resolution: { map_origin: p(1, 1), map_size: p(7, 6), pixels_per_grid: 32 },
  line_of_sight: [[p(4, 1), p(4, 7)]],
  portals: [{ position: p(4.5, 3.5), closed: true }],
  lights: [{ position: p(6, 5), range: 3 }],
};
const box = { cols: 6, rows: 6, pitch: 32, left: 32, top: 0 };

test("UVTT origin and crop offset are subtracted before rasterization", () => {
  const layout = rasterize(doc, box);
  assert.deepEqual(layout.rows, ["..#...", "..#...", "......", "..#...", "..#...", "..#..."]);
  assert.deepEqual(layout.environment.doors, [{ at: "C3", open: false }]);
  assert.deepEqual(layout.environment.lights, [{ at: "E5", radius: 3, on: true }]);
});

test("wide portals, windows, object walls and lights map to disjoint cells", () => {
  const layout = rasterize({ ...doc, objects_line_of_sight: [[p(2, 5), p(8, 5)]],
    portals: [{ bounds: [p(4, 3), p(4, 5)], closed: false }, { position: p(4, 5), type: "window" }],
    lights: [{ position: p(4, 5), range: 4 }, { position: p(3, 5), range: 100, intensity: 0 }],
  }, box);
  assert.equal(layout.rows[4], "#..###");
  assert.deepEqual(layout.environment.windows, ["C5"]);
  assert.deepEqual(layout.environment.doors, [{ at: "C3", open: true }, { at: "C4", open: true }]);
  assert.deepEqual(layout.environment.lights, [{ at: "B5", radius: 36, on: false }]);
});

test("boundaries include only intersected cells and crop scales light range", () => {
  const layout = rasterize({ ...doc, line_of_sight: [[p(-9999, 1), p(4, 1)], [p(4, 1), p(8, 5)]],
    portals: [], lights: [{ position: p(2, 6), range: 3 }],
  }, { ...box, pitch: 64, cols: 3, rows: 3 });
  assert.deepEqual(layout.rows, ["##.", "..#", "..."]);
  assert.equal(layout.environment.lights[0].radius, 2);
});

test("rejects oversized, invalid and hostile geometry before rendering", () => {
  for (const change of [{ cols: 37 }, { rows: -1 }, { top: Infinity }, { left: 33 }, { pitch: 0 }]) {
    assert.throws(() => cropBox({ ...box, ...change }, sourceGrid(doc)));
  }
  for (const change of [{ resolution: null }, { lights: "invalid" }, { portals: [null] },
    { line_of_sight: [Array(12001).fill(p(0, 0))] }, { line_of_sight: [[p(0, 0), p(null, 5)]] },
    { portals: [{ bounds: [p(1, 1), p(2, 2)], closed: "yes" }] }]) {
    assert.throws(() => rasterize({ ...doc, ...change }, box));
  }
});

test("sparse pointer events fill intervening cells in either direction", () => {
  assert.deepEqual(stroke(p(3, 2), p(0, 2), false), [p(3, 2), p(2, 2), p(1, 2), p(0, 2)]);
  assert.deepEqual(stroke(p(1, 2), p(0, 1), true), [p(0, 1), p(1, 1), p(0, 2), p(1, 2)]);
});

test("36 by 36: AA follows Z, UVTT doors and lights survive at AJ36", async () => {
  const { cellName, coords } = await import("../web/v3/js/tactical-coordinates.js");
  for (let y = 0; y < 36; y++) for (let x = 0; x < 36; x++) {
    assert.deepEqual(coords(cellName(x, y).toLowerCase()), [x, y]);
  }
  assert.equal(cellName(25, 35), "Z36");
  assert.equal(cellName(26, 35), "AA36");
  assert.equal(cellName(35, 35), "AJ36");
  for (const bad of ["AK1", "A37", "BA1", "AA00", "1A"]) assert.deepEqual(coords(bad), [-1, -1]);
  const source = { resolution: { map_size: p(36, 36), pixels_per_grid: 20 },
    portals: [{ position: p(26.5, 35.5), closed: false }], lights: [{ position: p(35.5, 35.5), range: 36 }] };
  const crop = { cols: 36, rows: 36, pitch: 20, left: 0, top: 0 };
  const layout = rasterize(source, crop);
  assert.equal(layout.environment.doors[0].at, "AA36");
  assert.deepEqual(layout.environment.lights, [{ at: "AJ36", radius: 36, on: true }]);
});
