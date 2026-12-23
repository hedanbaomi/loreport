/** Visual vocabulary, not an ability catalogue. Any ruleset can use any
 * compatible presentation. Names are optional hints on already visible rolls. */
export const presentations = [
  ["cut", "刃斩", ["melee"], /^(?:挥砍|刃斩|斩击|长剑|短剑|大剑|剑击|战斧|巨斧|匕首|太刀|longsword|shortsword|greatsword|dagger|greataxe)$/i],
  ["strike", "钝击", ["melee"], /^(?:钝击|锤击|战锤|重锤|拳击|徒手打击|拳打|unarmedstrike|warhammer)$/i],
  ["arrow", "弓弩", ["ranged"], /^(?:弓弩|弓箭|长弓|短弓|轻弩|重弩|手弩|射箭|longbow|shortbow|(?:hand|light|heavy)?crossbow)$/i],
  ["shot", "枪击", ["ranged"], /^(?:枪击|步枪|手枪|左轮手枪|冲锋枪|霰弹枪|狙击枪|pistol|rifle|revolver|shotgun)$/i],
  ["fire", "火球术", ["area"], /^(?:火球术?|fireball)$/i],
  ["flame", "火焰箭", ["ranged","melee"], /^(?:火焰箭|火焰矢|火焰飞弹|firebolt)$/i],
  ["ice", "寒冰射线", ["ranged","melee"], /^(?:寒冰射线|冷冻射线|冰冻射线|霜寒射线|冰霜射线|rayoffrost)$/i],
  ["lightning", "闪电束", ["area","ranged","melee"], /^(?:闪电束|电爪|电击|闪电箭|lightningbolt|shockinggrasp)$/i],
  ["breath", "烈焰吐息", ["area"], /^(?:烈焰吐息|火焰吐息|燃烧之手|burninghands|firebreath)$/i],
  ["silver", "银光锐语", ["buff","ranged","melee"], /^(?:银光锐语|银光倒刺|silverybarbs)$/i],
  ["ward", "护盾术", ["buff"], /^(?:护盾术|法师护甲|虔诚护盾|shield|magearmor|shieldoffaith)$/i],
  ["mend", "治愈之光", ["heal"], /^(?:治愈之光|疗伤术?|治疗术|治疗真言|治愈真言|圣疗|curewounds|healingword|layonhands)$/i],
];

export function visualFor(effect, roll) {
  const label = String(roll.label || "").normalize("NFKC").replace(/^战棋\s*·\s*/, "").replace(/\s/g, "");
  const row = presentations.find(([id, , modes, pattern]) => modes.includes(effect.mode) &&
    (effect.visual ? id === effect.visual : pattern.test(label)));
  if (row) return row[0];
  return "check";
}

// Attachment points measured on the built-in illustrations, relative to the
// centre of the base. Unknown art (including uploaded portraits) gets a neutral
// shoulder origin. No private card or asset lookup happens in this module.
const hands = new Map([
  ["mage-jade", [23, 95]], ["mage-ember", [27, 72]],
  ["cleric-dawn", [-19, 76]], ["archer-reed", [17, 76]], ["archer-frost", [20, 78]],
]);
const stature = t => Math.min(2.15, 1 + .46 * (t.size - 1));

export function castGeometry(grid, aim, actor, cue, roll, flat) {
  const style = visualFor(cue, roll);
  const origin = grid.center(actor);
  const target = cue.mode !== "area" && aim.b.token;
  const land = target ? grid.center(target) : aim.b;
  const unit = flat ? .62 : 1;
  const size = stature(actor) * unit;
  const facing = land.left < origin.left ? -1 : 1;
  const [x, y] = (!actor.portrait && hands.get(actor.art)) || [facing * 18, actor.art === "pin" ? 39 : 69];
  const hand = { x: origin.left + x * size, y: origin.top - (y - (flat ? 39 : 0)) * size };
  const destination = {
    x: land.left, y: land.top - (target ? (flat ? 14 : target.art === "pin" ? 32 : 56) * stature(target) : 0),
  };
  const area = cue.mode === "area" ? aim.area.map(c => ({ x:c.left, y:c.top })) : [];
  if (cue.shape === "line" && area.length) Object.assign(destination, area.at(-1));
  const length = Math.hypot(destination.x - hand.x, destination.y - hand.y);
  const flight = Math.min(560, Math.max(240, length * .79));
  const impact = ({ fire: 195 + flight, flame: 120 + flight, arrow: 90 + flight,
    shot: 150, lightning: 165, breath: 215, ice: 245, cut: 230, strike: 194,
    ward: 250, mend: 270, silver: 190 })[style] || 120;
  return { style, hand, destination, area, flat, impact, duration: impact + 1110,
    radius: cue.radius || 1, shape: cue.shape, mode: cue.mode, missed: !!cue.missed,
    size: unit * (target ? stature(target) : 1) };
}

// Never play a cue twice when a permission change briefly hides a roll.
export function rollWindow() {
  const seen = new Set();
  let initial = true;
  return (rolls, effects) => {
    const visible = new Map(rolls.map(r => [r.id, r]));
    const fresh = [];
    if (!initial) for (const effect of effects || []) {
      const roll = visible.get(effect.roll);
      if (roll && !seen.has(roll.id)) {
        fresh.push({ effect, roll });
        seen.add(roll.id);
      }
    }
    initial = false;
    for (const id of visible.keys()) seen.add(id);
    // The server itself retains a bounded roll history.
    while (seen.size > 1024) seen.delete(seen.values().next().value);
    return fresh;
  };
}
