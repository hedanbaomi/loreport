/** Stateless combat illustrations. Time is presentation time in ms. All
 * coordinates are projected by the board. Nothing here can write game state. */
const TAU = Math.PI * 2;
const { sin, cos, sqrt, hypot, atan2, min, max } = Math;
const clamp = n => max(0, min(n, 1));
const out = p => 1 - (1 - clamp(p)) ** 3;
const sample = i => {
  const k = sin(89.13 * i + 713.71) * 17541.19;
  return k - Math.floor(k);
};
const at = (a, b, t) => ({ x:a.x + (b.x - a.x)*t, y:a.y + (b.y - a.y)*t });
const angle = (a, b) => atan2(b.y - a.y, b.x - a.x);
const ink = {
  sun:["#fffdeb", "#ffeb8e", "#ff852b", "#ed3400"],
  blue:["#ffffff", "#aafaff", "#43acff", "#3945e5"],
  mint:["#ffffff", "#cbffda", "#4cefad", "#16a798"],
  moon:["#ffffff", "#efffff", "#afdaff", "#696aec"],
  flame:["#fff4af", "#ffac32", "#f4540c", "#a5230c"],
  smoke:["#5b4a51", "#4a3933", "#392a28", "#27191e"],
  mist:["#edfafa", "#ddf2fd", "#a0c9ec", "#7798bf"],
  shadow:["#0a081b", "#191330", "#382866", "#523a83"],
};

// Reusable 128px falloff textures keep the work independent of map size.
const textures = new Map();
function sprite(key) {
  if (textures.has(key)) return textures.get(key);
  const img = document.createElement("canvas");
  img.width = img.height = 128;
  const c = img.getContext("2d");
  const color = ink[key];
  const cloud = ["mist", "smoke", "shadow", "flame"].includes(key);
  for (let i = 0; i < (cloud ? 24 : 1); i++) {
    const t = sample(i + 82) * TAU;
    const d = i ? 40 * sqrt(sample(i)) : 0, r = i ? 14 + 36*sample(i + 14) : 64;
    const x = 64 + d*cos(t), y = 64 + d*sin(t);
    const g = c.createRadialGradient(x, y, 0, x, y, min(r, 64 - d));
    g.addColorStop(0, color[0]);
    g.addColorStop(cloud ? .28 : .08, color[1] + "f2");
    g.addColorStop(cloud ? .55 : .25, color[2] + "aa");
    g.addColorStop(.74, color[3] + (cloud ? "55" : "25"));
    g.addColorStop(1, color[3] + "00");
    c.fillStyle = g;
    c.globalAlpha = i ? .32 : 1;
    c.fillRect(0, 0, 128, 128);
  }
  textures.set(key, img);
  return img;
}

function glow(c, key, x, y, r, opacity = 1, h = r) {
  if (opacity <= 0 || r <= 0 || h <= 0) return;
  const alpha = c.globalAlpha;
  c.globalAlpha = alpha * clamp(opacity);
  c.drawImage(sprite(key), x-r, y-h, r*2, h*2);
  c.globalAlpha = alpha;
}

function stroke(c, color, width) {
  c.strokeStyle = color;
  c.lineWidth = width;
  c.stroke();
}

function segment(c, a, b, color, width) {
  c.beginPath();
  c.moveTo(a.x, a.y);
  c.lineTo(b.x, b.y);
  stroke(c, color, width);
}

function star(c, x, y, r, color, tilt = 0) {
  c.save();
  c.translate(x, y);
  c.rotate(tilt);
  c.beginPath();
  c.moveTo(0, -r);
  for (let j = 0; j < 4; j++) {
    c.quadraticCurveTo(0, 0, r, 0);
    c.rotate(TAU / 4);
  }
  c.fillStyle = color;
  c.fill();
  c.restore();
}

// Short ballistic fragments. The coarse leading edge is bright and cools
// as it arcs down. Used for contact, never on ordinary movement.
function fragments(c, key, ms, reach, count, gravity = 65) {
  c.save();
  c.globalCompositeOperation = "lighter";
  for (let i = 0; i < count; i++) {
    const p = (ms - sample(i)*60) / (270 + 570*sample(i+102));
    if (p <= 0 || p >= 1) continue;
    const a = sample(i+67)*TAU;
    const v = reach * (.21 + .91*sample(i+33));
    const x = cos(a)*v, y = (sin(a)-.39)*v*.7;
    const dot = t => ({ x:x*out(t), y:y*out(t) + gravity*t*t });
    const b = dot(p);
    c.globalAlpha = 1-p*p;
    segment(c, dot(max(0, p-.045)), b, ink[key][1], 1+sample(i+44)*2);
    glow(c, key, b.x, b.y, 5 + 6*(1-p), .83);
  }
  c.restore();
}

// Load the original fire atlas only during fire actions. Slow connections
// still get the procedural flash, sparks and falloff at the correct time.
let flame;
export function primeFlame() {
  if (!flame) {
    flame = new Image();
    flame.decoding = "async";
    flame.src = new URL("../media/tactical/combustion.webp", import.meta.url).href;
  }
  return flame;
}
function combustion(c, x, y, u, w, h) {
  if (u < 0 || u >= 1) return;
  if (!flame?.naturalWidth) {
    glow(c, "flame", x, y, w*.42, 1-u, h*.4);
    return;
  }
  const frame = Math.floor(u*24), size = flame.naturalWidth/6;
  c.drawImage(flame, (frame%6)*size, Math.floor(frame/6)*size, size, size, x-w/2, y-h/2, w, h);
}

function fireball(c, s, t) {
  const blast = s.style === "fire";
  const age = t - s.impact, a = s.hand, b = s.destination;
  if (age < 0) {
    const charge = blast ? 195 : 120;
    const p = clamp((t - charge) / (s.impact - charge));
    const ember = at(a, b, p);
    glow(c, "sun", a.x, a.y, 100, .8*(1-p)*clamp(t/125), 73);
    for (let i = 9; i >= 1; --i) {
      const behind = at(a, b, max(0, p - i*.011));
      glow(c, "sun", behind.x, behind.y, 13-i*.63, .6*(1-i/10));
    }
    const r = (blast ? 9 : 7) * out(t/charge);
    glow(c, "sun", ember.x, ember.y, r*6);
    glow(c, "sun", ember.x, ember.y, r*3);
    star(c, ember.x, ember.y, r*(2.3+.32*sin(t*.055)), "#fff5b7", .4 + .003*t);
    return;
  }
  if (s.missed) return;
  const power = blast ? min(3.8, 1 + s.radius * .78) : .86;
  const radius = 82 * power, p = clamp(age / 990), burst = out(age/180);
  c.save();
  c.translate(b.x, b.y);
  // The smoke rises behind the incandescent cap.
  c.globalCompositeOperation = "source-over";
  for (let i = 0; i < 12; i++) {
    const angle = i * 2.4;
    glow(c, "smoke", cos(angle)*radius*.53*burst, (sin(angle)*.19-p*.65)*radius,
      radius*(.25 + .25*sample(i) + .18*p), .38*sin(p*Math.PI));
  }
  c.globalCompositeOperation = "lighter";
  if (age < 430) {
    const ring = out(age/430);
    c.beginPath();
    c.ellipse(0, 0, radius*1.18*ring, radius*(s.flat ? .88 : .49)*ring, 0, 0, TAU);
    stroke(c, "rgba(255,187,90," + .95*(1-ring**2) + ")", 1+5*(1-ring));
    glow(c, "sun", 0, 0, radius*1.5, 1-ring, radius);
  }
  c.globalCompositeOperation = "source-over";
  combustion(c, 0, -radius*.27*burst, p, radius*2.37, radius*2.05);
  c.globalCompositeOperation = "lighter";
  for (let i = 0; i < 13; i++) {
    const a = i*2.4;
    const q = clamp((age - 60*sample(i)) / (480+420*sample(i+37)));
    const d = radius * (.22 + .62*sample(i+67)) * out(q*3.5);
    const r = radius*(.19+.34*sample(i+13))*out(q*5)*(1-q**1.4);
    const x = d*cos(a), y = d*sin(a)*.54 - radius*q*(.23+.61*sample(i+87));
    glow(c, "sun", x, y, r, .36*(1-q*q), r*(.85+q));
  }
  c.globalCompositeOperation = "lighter";
  for (let i = 0; i < 14; i++) {
    const u = sample(i+70)*TAU, d = (.28+sample(i)*.6)*radius*burst;
    glow(c, "sun", cos(u)*d, sin(u)*d*.61 - p*radius*.67,
      radius*(.21+.21*sample(i+12)), .93*(1-clamp(p*1.51)));
  }
  glow(c, "sun", 0, -radius*.34*p, radius*(.32+burst), 1.1-1.5*p);
  fragments(c, "sun", age, radius*1.35, blast ? 68 : 24, radius*.4);
  c.restore();
}

function weapon(c, s, t) {
  const { hand:a, destination:b, style } = s;
  const age = t - s.impact;
  if (style === "arrow" || style === "shot") {
    const bow = style === "arrow";
    const p = clamp((t-70)/(s.impact-70));
    const head = at(a, b, p);
    const loft = bow ? min(70, hypot(b.x-a.x, b.y-a.y)*.13) : 0;
    head.y -= 4*loft*p*(1-p);
    if (!bow && t > 35 && age < 10) {
      glow(c, "sun", a.x, a.y, 67, .95);
      star(c, a.x, a.y, 27, "#fff3be", angle(a, b));
    }
    if (p > 0 && p < 1) {
      c.save();
      c.translate(head.x, head.y);
      c.rotate(atan2(b.y - a.y - 4*loft*(1-2*p), b.x-a.x));
      if (bow) {
        segment(c, {x:-52,y:0}, {x:0,y:0}, "#241a18", 5);
        segment(c, {x:-51,y:0}, {x:0,y:0}, "#ffe3a6", 2);
        c.fillStyle = "#fff3d1";
        for (const side of [-1,1]) {
          c.beginPath();
          c.moveTo(0,0);
          c.lineTo(-14,5*side);
          c.lineTo(-10,0);
          c.moveTo(-38,0);
          c.lineTo(-43,5*side);
          c.lineTo(-57,5*side);
          c.lineTo(-51,0);
          c.fill();
        }
      } else {
        glow(c, "sun", -28, 0, 46, .98, 5);
        segment(c, {x:-58,y:0}, {x:0,y:0}, "#fff6c2", 2);
      }
      c.restore();
    }
  } else if (style === "cut" && age > -190 && age < 240) {
    const p = clamp((age+190)/430);
    c.save();
    c.translate(b.x,b.y);
    c.rotate(angle(a, b)+.64);
    c.scale(s.size, s.size);
    c.globalAlpha = sin(Math.PI*p);
    const end = -90 + 218*out(p*1.5), start = -108 + 182*p*p;
    const cut = (w, color) => {
      c.fillStyle = color;
      c.beginPath();
      c.moveTo(start, -31);
      c.quadraticCurveTo(start*.26, 48+w, end, -15);
      c.quadraticCurveTo(start*.26, 48-w, start, -31);
      c.fill();
    };
    cut(26,"#ff954f55");
    cut(9,"#ffc66c");
    cut(4,"#fffced");
    c.restore();
  }
  if (age < 0 || s.missed) return;
  c.save();
  c.translate(b.x,b.y);
  const p = clamp(age/320);
  if (style === "strike") {
    c.beginPath();
    c.arc(0,0,68*out(p),0,TAU);
    stroke(c,"rgba(255,229,172,"+(1-p)+")",7*(1-p)+.2);
    for (let i = 0; i < 8; i++) {
      const a = i*.785;
      segment(c,{x:cos(a)*12,y:sin(a)*12},{x:cos(a)*51,y:sin(a)*51},
        "rgba(255,235,172," + (1-p) + ")",3);
    }
  }
  glow(c, "sun", 0, 0, 78, 1-2*p);
  fragments(c, "sun", age, style === "strike" ? 73 : 52, 15);
  c.restore();
}

function arc(c, a, b, age, spread, key, branch) {
  const p = clamp(age/380);
  const n = Math.ceil(hypot(a.x-b.x, a.y-b.y)/17);
  const k = Math.floor(age/53);
  const nodes = [a];
  for (let i = 1; i < n; i++) {
    const point = at(a, b, i/n);
    point.x += (sample(i+41*k)-.5)*spread;
    point.y += (sample(i+31*k)-.5)*spread;
    nodes.push(point);
    if (branch && i%4 === 0) {
      arc(c, point, {x:point.x+95*(sample(i+11)-.5), y:point.y-48*sample(i+22)},
        age, 15, key, false);
    }
  }
  nodes.push(b);
  c.beginPath();
  c.moveTo(a.x, a.y);
  for (const point of nodes) c.lineTo(point.x, point.y);
  const r = branch ? 1 : .4;
  c.globalAlpha = .22*(1-p);
  stroke(c, ink[key][3], 25*r);
  c.globalAlpha = .5*(1-p);
  stroke(c, ink[key][2], 9*r);
  c.globalAlpha = 1-p;
  stroke(c, "#fff", 2.7*r);
  c.globalAlpha = 1;
}

function beam(c, s, t) {
  const { hand:a, destination:b, style } = s;
  const age = t - s.impact;
  const key = style === "ice" ? "blue" : "moon";
  if (age < 180) glow(c, key, a.x, a.y, 73, sin(Math.PI * t / (s.impact+180)));
  if (age < -90) return;
  const head = at(a, b, out((age+90)/90));
  if (style === "lightning") {
    if (age < 380) arc(c, a, head, max(0,age), 37, key, true);
  } else {
    const p = clamp(age/335);
    c.save();
    c.translate(a.x, a.y);
    c.rotate(angle(a, head));
    const w = hypot(head.x-a.x, head.y-a.y);
    const g = c.createLinearGradient(0,0,w,0);
    g.addColorStop(0,"#84cfff00"); g.addColorStop(.55,"#c1ebff"); g.addColorStop(1,"#fff");
    for (let i = 0; i < 3; i++) {
      const dir = i===0 ? 0 : i===1 ? 1 : -1;
      c.globalAlpha = (1-p)*(i===0 ? 1 : .65);
      c.beginPath();
      c.moveTo(0,0);
      c.bezierCurveTo(w*.33, dir*28, w*.65, dir*-24, w, 0);
      stroke(c, g, i ? 1.5 : 4);
    }
    c.restore();
  }
  if (age < 0 || s.missed) return;
  c.save();
  c.translate(b.x,b.y);
  const p = clamp(age/650);
  glow(c, key, 0, 0, 102, 1-p);
  if (style === "silver") {
    c.rotate(-.38);
    c.globalAlpha = 1 - clamp(age/425);
    star(c, 0, 0, 57, "#ffffff");
    glow(c, "moon", 0, 0, 180*out(age/100), 1, 13);
    for (let i=0; i<10; i++) {
      const x = (sample(i)-.5)*210*out(age/215);
      star(c, x, 18*sin(i), (1-p)*13, "#e8f9ff", .2);
    }
  } else if (style === "ice") {
    c.globalAlpha = 1-p*p;
    c.scale(s.size, s.size);
    for (let j=0; j<9; j++) {
      c.rotate(TAU/9);
      const size = (32+63*sample(j))*out(age/230);
      for (const side of [-1,1]) {
        c.beginPath(); c.moveTo(0,0);
        c.lineTo(side*9,-size*.61); c.lineTo(0,-size);
        c.fillStyle = side>0 ? "#defaffeb" : "#5ac7efb0"; c.fill();
      }
    }
  } else fragments(c, "blue", age, 128, 30);
  c.restore();
}

function blessing(c, s, t) {
  const p = clamp(t/1170);
  if (p === 1 || s.missed) return;
  const guard = s.style === "ward", key = guard ? "blue" : "mint";
  c.save();
  c.translate(s.destination.x, s.destination.y);
  c.scale(s.size,s.size);
  c.globalAlpha = out(t/270) * (1 - clamp((p-.49)*2));
  if (guard) {
    const k = .48 + .52*out(t/260);
    c.scale(k,k);
    const glass = c.createLinearGradient(-58,-43,65,37);
    glass.addColorStop(0,"#abefffbb");
    glass.addColorStop(.4,"#2ca6d325");
    glass.addColorStop(.8,"#5aa6ff49");
    glass.addColorStop(1,"#79f2efcc");
    c.beginPath();
    c.moveTo(0,-74);
    c.quadraticCurveTo(15,-54,57,-48);
    c.bezierCurveTo(58,15,45,45,0,68);
    c.bezierCurveTo(-45,45,-58,15,-57,-48);
    c.quadraticCurveTo(-15,-54,0,-74);
    c.closePath();
    c.fillStyle = glass;
    c.fill();
    stroke(c, "#d0faff", 2.8);
    c.clip();
    for (let x=-4; x<=4; x++) for (let y=-4; y<=4; y++) {
      const u = x*19.5, v = (y+(x%2)/2)*22.5;
      const alpha = max(0,.6-Math.abs(2*p-(v+80)/142)*1.3);
      if (!alpha) continue;
      c.beginPath();
      for (let i=0; i<7; i++) c.lineTo(u+13*cos(i*TAU/6), v+13*sin(i*TAU/6));
      stroke(c, "rgba(194,255,255,"+alpha+")", 1.3);
    }
    glow(c, key, 0, 230*p-94, 113, .9, 32);
  } else {
    glow(c, key, 0, 55, 116, .93, 46);
    for (let i=0; i<22; i++) {
      const q = clamp(p*1.7-sample(i+46)*.7);
      const x = cos(i*2.4+q*1.3) * (24 + 40*sample(i+71));
      const y = 63-156*q;
      const r = sin(q*Math.PI)*(6+12*sample(i));
      glow(c, key, x, y, r*2);
      star(c, x, y, r, "#edffdf", .23);
    }
    for (let i=0; i<3; i++) {
      c.beginPath();
      for (let n=0; n<=40; n++) {
        const u = n/40, a = u*4+TAU*p+2.09*i;
        c.lineTo(cos(a)*56, sin(a)*19 + 94 - 158*p - u*40);
      }
      stroke(c, "#8effcfb8", 2.4);
    }
  }
  c.restore();
}

// The only area painted here consists of projected cells in the actual
// template. A line ends at its last visible cell, not the direction picker.
function footprint(c, s, t) {
  const age = t-s.impact;
  if (age < 0 || age > 860 || !s.area.length) return;
  const flame = s.style === "breath" || s.style === "fire";
  const w = s.flat ? 44 : 64, h = s.flat ? 44 : 32;
  const base = s.style === "breath" ? s.hand : s.destination;
  c.save();
  for (const {x,y} of s.area) {
    const d = min(310, hypot(x-base.x, y-base.y)*.77);
    const q = (age-d)/550;
    if (q <= 0 || q >= 1) continue;
    c.globalAlpha = sin(Math.PI*q);
    c.beginPath();
    if (s.flat) c.rect(x-w,y-h,w*2,h*2);
    else {
      c.moveTo(x-w,y); c.lineTo(x,y-h); c.lineTo(x+w,y); c.lineTo(x,y+h); c.closePath();
    }
    c.fillStyle = flame ? "#ff76212e" : "#a7e8ff23";
    c.fill();
    stroke(c, flame ? "#ffda86d1" : "#c4e9ffb8", 2.5);
    if (s.style === "breath") {
      c.globalCompositeOperation = "source-over";
      for (let i=0; i<3; i++) {
        const x0 = x+(sample(i+x+y)-.5)*w;
        combustion(c, x0, y-q*55, q*.78, 82, 106);
      }
      c.globalCompositeOperation = "lighter";
      glow(c, "sun", x, y-q*38, 77, .94, 62);
    }
  }
  c.restore();
}

let mist;
export function primeMist() {
  if (!mist) {
    mist = new Image();
    mist.decoding = "async";
    mist.src = new URL("../media/tactical/vapor.webp", import.meta.url).href;
  }
  return mist;
}

function vapor(c, s, t) {
  const shade = s.appearance === "shadow";
  for (const [location,delay] of [[s.hand,0],[s.destination,283]]) {
    const u = (t-delay)/795;
    if (u <= 0 || u >= 1) continue;
    c.save();
    c.translate(location.x,location.y);
    c.scale(s.size,s.size);
    const fade = sin(Math.PI*u)**.7;
    if (s.appearance === "blink") {
      glow(c,"moon",0,0,55,fade,92);
    } else if (s.appearance === "star") {
      for (let i=0; i<25; i++) {
        const a = sample(i+71)*TAU;
        const r = (14+sample(i)*59)*(delay ? 1-u : u);
        const x = cos(a)*r, y = sin(a)*r*1.5;
        glow(c, "moon", x, y, 15, fade);
        star(c, x, y, 14*fade*sample(i+52), "#fff7d4", u);
      }
      glow(c, "blue", 0, 0, 130*fade, .9, 11);
    } else {
      c.globalCompositeOperation = "source-over";
      if (!shade && primeMist().naturalWidth) {
        const f = Math.floor(u*24);
        c.drawImage(mist, f%6*192, Math.floor(f/6)*192, 192, 192, -90, -118, 180, 221);
      } else for (let i=0; i<16; i++) {
        const a = i*2.4+u*1.9;
        const x = cos(a)*(25+u*25)*sample(i+5);
        const y = sin(a)*42+28-u*61;
        glow(c, shade ? "shadow" : "mist", x, y, (22+47*u)*(.6+.72*sample(i)), .69*fade);
      }
      if (shade) {
        c.fillStyle = "#160e2c";
        c.globalAlpha = fade;
        for (let j=0; j<10; j++) {
          c.save();
          c.translate((sample(j)-.5)*170*u,(sample(j+17)-.77)*140*u);
          c.rotate(5*u+j*2.4);
          c.beginPath();
          c.moveTo(0,11);
          c.quadraticCurveTo(-14,-7,4,-20);
          c.quadraticCurveTo(7,5,0,11);
          c.fill();
          c.restore();
        }
      }
    }
    c.restore();
  }
}

export function paintCast(c, s, elapsed) {
  if (elapsed < 0 || elapsed >= s.duration || s.style === "check") return;
  if (["fire", "flame", "breath"].includes(s.style)) primeFlame();
  c.save();
  c.globalCompositeOperation = "lighter";
  c.lineCap = "round";
  c.lineJoin = "round";
  footprint(c,s,elapsed);
  switch (s.style) {
    case "teleport": vapor(c,s,elapsed); break;
    case "fire": case "flame": fireball(c,s,elapsed); break;
    case "arrow": case "shot": case "cut": case "strike": weapon(c,s,elapsed); break;
    case "ward": case "mend": blessing(c,s,elapsed); break;
    case "lightning": case "ice": case "silver": beam(c,s,elapsed); break;
  }
  c.restore();
}
