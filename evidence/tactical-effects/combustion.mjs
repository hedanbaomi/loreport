// Original procedural effect. Run once from the repository root with Node
// and FFmpeg. Neither dependency is required by the browser or the server.
import { spawnSync } from "node:child_process";
const n = 320, columns = 6, count = 24;
const image = Buffer.alloc(n*n*4*count);
const { floor, max, min, hypot, abs, exp, sin, cos, atan2 } = Math;
let seed = 0x545254;
const data = Float32Array.from({length:65536}, () => {
  seed = (Math.imul(1664525,seed)+1013904223)>>>0;
  return seed/2147483648-1;
});
const clamp = x => min(1,max(0,x));
const ease = x => x*x*(3-2*x);
const step = (a,b,x) => ease(clamp((x-a)/(b-a)));
const mix = (a,b,q) => a+(b-a)*q;
function noise(x,y) {
  const a = floor(x), b = floor(y);
  const dx = ease(x-a), dy = ease(y-b);
  const j = b*256+a;
  return mix(mix(data[j&65535],data[(j+1)&65535],dx),
    mix(data[(j+256)&65535],data[(j+257)&65535],dx),dy);
}
function fbm(x,y) {
  let v = 0;
  for (let j=0, w=.64;j<6;j++,w*=.54) {
    v += w*noise(x,y);
    const temp = x;
    x = 1.71*x + 1.18*y + 54;
    y = -1.18*temp + 1.71*y + 27;
  }
  return v;
}
// Hot convecting lobes follow a moving pressure front. Warp their noise
// coordinates before mapping temperature to deep reds, gold and white.
const colors = [[35,22,26],[96,30,21],[175,35,5],[243,55,2],[255,102,6],
  [255,152,8],[255,203,40],[255,238,118],[255,252,211],[255,255,246]];
for (let f=0; f<count; f++) {
  const p = (f+.5)/count, shock = 1-exp(-p*13);
  const r = .06+.53*shock+.06*p;
  for (let j=0;j<n;j++) for (let i=0;i<n;i++) {
    const x = (i+.5)/n*2-1;
    const y = (j+.5)/n*2-1;
    const sy = y+.37*p-.034;
    const t = atan2(sy,x), d = hypot(x,sy);
    if (d>1 || d > r+.42) continue;
    const u = x/(.6+r), v = sy/(.6+r);
    const ex = fbm(3*u+35,3*v+2.1*p);
    const ey = fbm(3.2*u,3.2*v+1.8*p);
    const wx = u + ex*.115, wy = v + .13*ey;
    const noise1 = fbm(6.1*wx, 6.1*wy+1.7*p);
    const n2 = fbm(19*wx, 16*wy+5.1*p);
    const crest = .03*sin(t*19+4*noise1)+.055*cos(t*7+.7)+.02*sin(t*55+n2);
    const shell = r + shock*(.24*noise1+.07*n2+crest-.09*ex) - .11*max(sy,0);
    const rho = shell-d;
    const ridges = .4-abs(noise1+.07);
    const heat = .48 + .52*rho + .47*noise1 + .16*n2 + .32*ridges +
      .32*exp(-d*d*9) + .25*exp(-70*(d-r*.74)**2) - 1.13*p;
    const k = min(colors.length-1.001,clamp(heat)*9);
    const index = floor(k);
    const opacity = step(-.05,.035,rho) * (1-step(.55,1,p)) * (1-step(.92,1,max(abs(x),abs(y)))) *
      step(-.24,.07,heat) * (.72 + .28*step(-.045,.09,rho));
    if (opacity < .008) continue;
    const pos = ((floor(f/columns)*n+j)*n*columns + (f%columns)*n + i)*4;
    for (let q=0;q<3;q++) image[pos+q] = mix(colors[index][q], colors[index+1][q], k-index);
    image[pos+3] = 255*opacity;
  }
}
const result = spawnSync("ffmpeg", ["-v","error","-y","-f","rawvideo","-pixel_format","rgba",
  "-video_size", n*columns+"x"+n*count/columns,"-i","pipe:0","-frames:v","1","-c:v","libwebp",
  "-quality","86","-compression_level","5","web/v3/media/tactical/combustion.webp"], {input:image});
if (result.status !== 0) throw result.error || new Error(result.stderr.toString());

// The second sheet illustrates a pair of vortices carrying suspended mist.
// Very little colour is needed, most detail is in the alpha channel.
const k = 192;
const fog = Buffer.alloc(k*k*4*count);
for (let frame=0; frame<count; frame++) {
  const t = (frame+.5)/count;
  for (let j=0;j<k;j++) for (let i=0;i<k;i++) {
    const x = (i+.5)/k*2-1, y = (j+.5)/k*2-1;
    const height = y+.47*t-.24;
    const wind = .16*fbm(2*x+40,2*height+1.25*t);
    const rx = x + wind + .07*cos(6*y+6*t);
    const ry = height + .18*fbm(2*x,1.5*height+1.8*t);
    const r = hypot(rx*.9,ry*.73);
    const a = atan2(ry,rx)+1.35*(1-clamp(r))*sin(rx*2.8+t*2.9);
    const u = r*cos(a), v = r*sin(a);
    const f = fbm(4*u-5, 4*v+2*t);
    const fine = fbm(10*u + f, 9*v+3.8*t);
    const slip = .5+.5*cos(16*ry + 3*f - 2*x + 7*t);
    const glow = clamp(.56 + .5*f + .28*fine + .21*slip);
    const strength = .25 + .55*step(0,.36,t) - .35*step(.55,1,t);
    const alpha = step(1, .63, max(abs(x),abs(y))) * step(strength,.08,r+.21*f) *
      (.31 + .5*glow + .33*slip) * step(0,.27,t) * (1-step(.46,1,t));
    const pos = ((floor(frame/columns)*k+j)*k*columns+(frame%columns)*k+i)*4;
    fog[pos] = 112+138*glow; fog[pos+1]=155+100*glow; fog[pos+2]=191+64*glow;
    fog[pos+3] = 255*clamp(alpha);
  }
}
const mist = spawnSync("ffmpeg", ["-v","error","-y","-f","rawvideo","-pixel_format","rgba",
  "-video_size",k*columns+"x"+k*count/columns,"-i","pipe:0","-frames:v","1","-c:v","libwebp",
  "-quality","86","-compression_level","5","web/v3/media/tactical/vapor.webp"], {input:fog});
if (mist.status !== 0) throw mist.error || new Error(mist.stderr.toString());
