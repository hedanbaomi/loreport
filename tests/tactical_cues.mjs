import { test } from "node:test";
import assert from "node:assert/strict";
import { castGeometry, presentations, rollWindow, visualFor } from "../web/v3/js/tactical-cues.js";
import { gridFor } from "../web/v3/js/tactical-grid.js";

test("only compatible explicit looks and exact action labels get art", () => {
  assert.equal(visualFor({mode:"area"}, {label:"战棋 · 火球术"}), "fire");
  assert.equal(visualFor({mode:"buff"}, {label:"Silvery Barbs"}), "silver");
  assert.equal(visualFor({mode:"area"}, {label:"play 火球术 now"}), "check");
  assert.equal(visualFor({mode:"ranged"}, {label:"火球术"}), "check");
  assert.equal(visualFor({mode:"area", visual:"unknown"}, {label:"火球术"}), "check");
  const styles = new Set();
  for (const [visual, , modes] of presentations) {
    assert(!styles.has(visual));
    styles.add(visual);
    for (const mode of modes) {
      assert.equal(visualFor({mode, visual}, {label:"本团自制动作"}), visual);
    }
  }
  assert.equal(styles.size, 12);
});

test("first load, invisible roll, duplicate cue, changing visibility and reopen stay silent", () => {
  const accept = rollWindow();
  const a = {id: "a"}, b = {id: "b"}, c = {id: "c"};
  assert.deepEqual(accept([a],[{roll:"a"}]), []);
  assert.deepEqual(accept([a],[{roll:"b"}]), []);
  assert.deepEqual(accept([a,b],[{roll:"a"},{roll:"b"},{roll:"b"}]).map(it => it.roll.id), ["b"]);
  assert.deepEqual(accept([],[]), []);
  assert.deepEqual(accept([a,b,c],[{roll:"a"},{roll:"b"}]), []);
  assert.deepEqual(accept([c],[{roll:"c"}]), []);
  assert.deepEqual(rollWindow()([b],[{roll:"b"}]), []);
});

test("line is clipped to the final visible cell, including on both projections of a size-36 field", () => {
  const actor = { id:"a", at:"AD1", size:1, art:"mage-jade" };
  const grid = gridFor({ tactical:{ rows:[".".repeat(32)+"?...", ".".repeat(36)], legend:{} }, tokens:[actor] });
  for (const flat of [true,false]) {
    grid.project(flat);
    const aim = grid.aim(actor, grid.cells.get("AJ1"), 4, "line");
    const s = castGeometry(grid, aim, actor, {mode:"area", shape:"line", radius:4, visual:"lightning"}, {}, flat);
    const tip = grid.cells.get("AF1");
    assert.equal(s.area.length, 2);
    assert.deepEqual(s.destination,{x:tip.left, y:tip.top});
  }
});

test("travel is distance-dependent, and the cast cannot mutate the scene", () => {
  const actor = Object.freeze({id:"a", at:"A1", size:1, art:"mage-ember"});
  const grid = gridFor({ tactical:{ rows:["...........", "..........."], legend:{} }, tokens:[actor] });
  const cast = to => castGeometry(grid,grid.aim(actor,grid.cells.get(to),1,"circle"),actor,
    {mode:"area", radius:1, visual:"fire"}, {label:"free"}, false);
  assert(cast("K2").impact > cast("B1").impact);
  assert.equal(cast("K2").hand.y, grid.cells.get("A1").top-72);
  assert.equal(actor.at,"A1");
});
