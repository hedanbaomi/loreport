// Local guest dice. All checks at a real table go through the server.
const dot = (a, b) => a.reduce((s, x, i) => s + x * b[i], 0);
const mul = (v, a) => v.map((x) => x * a);
const sum = (a, b) => a.map((x, i) => x + b[i]);
const unit = (v) => mul(v, 1 / Math.hypot(...v));
const cross = ([x, y, z], [a, b, c]) => [y * c - z * b, z * a - x * c, x * b - y * a];
const phi = (1 + Math.sqrt(5)) / 2;
const vertices = [];
for (const s of [-1, 1])
  for (const t of [-phi, phi]) {
    vertices.push(unit([0, s, t]), unit([t, 0, s]), unit([s, t, 0]));
  }

// The 20 equilateral faces are precisely the 3-cliques of the edge graph.
const faces = [];
const edge = (a, b) => dot(a, b) > 0.44;
for (const [i, a] of vertices.entries()) {
  for (const b of vertices.slice(i + 1)) {
    if (!edge(a, b)) continue;
    for (const c of vertices.slice(vertices.indexOf(b) + 1)) {
      if (!edge(a, c) || !edge(b, c)) continue;
      const center = mul(sum(sum(a, b), c), 1 / 3);
      const n = unit(center);
      const up = unit(sum(a, mul(center, -1)));
      faces.push({ points: [a, b, c], center, n, up, right: cross(up, n) });
    }
  }
}

// Opposite sides add up to 21. Give each face its own local type baseline.
const sequence = [20, 4, 14, 2, 18, 6, 12, 16, 8, 10];
for (const face of faces) {
  const opposite = faces.find((f) => dot(f.n, face.n) < -0.9999);
  face.value = opposite.value ? 21 - opposite.value : sequence.shift();
}

function spin(v, axis, angle) {
  const c = Math.cos(angle);
  return sum(sum(mul(v, c), mul(cross(axis, v), Math.sin(angle))), mul(axis, dot(axis, v) * (1 - c)));
}

// Transform object coordinates to an orientation in which one face reads upright.
function orientation(value) {
  const { right, up, n } = faces.find((f) => f.value === value);
  return (v) => [dot(v, right), dot(v, up), dot(v, n)];
}

function draw(ctx, rotate, lift = 0, slide = 0) {
  const s = ctx.canvas.width / 320;
  ctx.setTransform(s, 0, 0, s, 0, 0);
  ctx.clearRect(0, 0, 320, 266);
  ctx.save();
  ctx.translate(160 + slide, 229);
  ctx.scale(1, 0.14);
  const shadow = ctx.createRadialGradient(0, 0, 5, 0, 0, 114);
  shadow.addColorStop(0, "#11231ea1");
  shadow.addColorStop(0.58, "#243a3352");
  shadow.addColorStop(1, "#0d241e00");
  ctx.globalAlpha = 1 - lift / 46;
  ctx.fillStyle = shadow;
  ctx.fillRect(-122, -120, 244, 240);
  ctx.restore();
  ctx.translate(160 + slide, 128 - lift);
  ctx.lineJoin = "round";
  const radius = 108;
  const visible = faces
    .map((f) => ({ f, n: rotate(f.n) }))
    .filter(({ n }) => n[2] > 0)
    .sort((a, b) => a.n[2] - b.n[2]);
  for (const { f, n } of visible) {
    const polygon = f.points.map(rotate);
    const [x, y] = mul(rotate(f.center), radius);
    const shine = Math.max(0, dot(n, [-0.42, 0.66, 0.62]));
    const hue = 167 + n[0] * 9;
    const lum = 10 + shine * 20 + n[2] * 3;
    ctx.beginPath();
    for (const [vx, vy] of polygon) ctx.lineTo(vx * radius, -vy * radius);
    ctx.closePath();
    const resin = ctx.createLinearGradient(x - 24, -y - 44, x + 34, -y + 52);
    resin.addColorStop(0, "hsl(" + hue + " 46% " + (lum + 8) + "%)");
    resin.addColorStop(1, "hsl(" + hue + " 56% " + (lum - 5) + "%)");
    ctx.fillStyle = resin;
    ctx.fill();
    ctx.strokeStyle = "#113d35";
    ctx.lineWidth = 2.7;
    ctx.stroke();
    ctx.strokeStyle = "rgba(235,198,126," + (0.32 + shine * 0.6) + ")";
    ctx.lineWidth = 1.25;
    ctx.stroke();
    if (n[2] < 0.1) continue;
    ctx.save();
    ctx.clip();
    ctx.translate(x, -y);
    const u = rotate(f.right);
    const v = rotate(f.up);
    ctx.transform(u[0], -u[1], -v[0], v[1], 0, 0);
    ctx.fillStyle = n[2] > 0.95 ? "#fff2c0" : "#efd49f";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.font = "bold 39px Georgia, serif";
    ctx.shadowColor = "#0c241c";
    ctx.shadowOffsetY = 2 * s;
    ctx.shadowBlur = 2 * s;
    ctx.fillText(String(f.value), 0, 2);
    if (f.value === 6 || f.value === 9) ctx.fillRect(-5, 19, 10, 1.8);
    ctx.restore();
  }
}

export function createDie(canvas) {
  const ctx = canvas.getContext("2d");
  const scale = Math.min(3, window.devicePixelRatio || 1);
  canvas.width = 320 * scale;
  canvas.height = 266 * scale;
  let resting = orientation(20);
  let frame;
  draw(ctx, resting);
  return {
    stop() {
      cancelAnimationFrame(frame);
    },
    roll(value, landed) {
      cancelAnimationFrame(frame);
      const target = faces.find((f) => f.value === value);
      const n = resting(target.n);
      const tilt = Math.acos(Math.min(1, Math.max(-1, n[2])));
      const axis = Math.hypot(n[0], n[1]) < 0.00001 ? [1, 0, 0] : unit([n[1], -n[0], 0]);
      const up = spin(resting(target.up), axis, tilt);
      const yaw = Math.atan2(up[0], up[1]);
      const duration = matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 1040;
      const start = performance.now();
      const direction = Math.random() < 0.5 ? -1 : 1;
      const tumble = unit([direction, 0.58, 0.21]);
      function tick(now) {
        const t = duration ? Math.min(1, (now - start) / duration) : 1;
        if (t >= 1) {
          resting = orientation(value);
          draw(ctx, resting);
          landed();
          return;
        }
        const ease = 1 - (1 - t) ** 2.55;
        const bounce = Math.abs(Math.sin(t * Math.PI * 3)) * (1 - t);
        const rotate = (v) => {
          const align = spin(resting(v), axis, tilt * ease);
          const twist = spin(align, [0, 0, 1], yaw * ease);
          return spin(twist, tumble, ease * 4 * Math.PI + 0.45 * bounce);
        };
        draw(ctx, rotate, 26 * bounce, 22 * direction * Math.sin(t * Math.PI * 2) * (1 - t));
        frame = requestAnimationFrame(tick);
      }
      tick(start);
    },
  };
}
