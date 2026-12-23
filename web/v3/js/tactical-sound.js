/** Local, opt-in foley. No network, samples, or hooks into game logic. */
export function battleAudio() {
  let ctx, noise;
  function close() {
    const old = ctx;
    ctx = noise = null;
    old?.close().catch(() => {});
  }
  async function toggle() {
    if (ctx) { close(); return false; }
    try {
      const Audio = window.AudioContext || window.webkitAudioContext;
      const audio = ctx = new Audio();
      await audio.resume();
      if (ctx !== audio) return false;
      noise = ctx.createBuffer(1, ctx.sampleRate, ctx.sampleRate);
      const channel = noise.getChannelData(0);
      for (let i=0; i<channel.length; i++) channel[i] = Math.random()*2 - 1;
      return true;
    } catch { close(); return false; }
  }
  function play(s) {
    if (ctx?.state !== "running" || !noise || s.style === "check") return;
    const now = ctx.currentTime, hit = s.impact / 1000;
    const bus = ctx.createGain();
    bus.gain.value = .32;
    bus.connect(ctx.destination);
    function note(when, duration, hz, end, amount, air = false) {
      const start = now + when, gain = ctx.createGain();
      let source, pitch;
      if (air) {
        const filter = ctx.createBiquadFilter();
        filter.type = "bandpass";
        filter.Q.value = .85;
        source = ctx.createBufferSource();
        source.buffer = noise;
        source.connect(filter).connect(gain);
        pitch = filter.frequency;
      } else {
        source = ctx.createOscillator();
        pitch = source.frequency;
        source.connect(gain);
      }
      pitch.setValueAtTime(hz, start);
      pitch.exponentialRampToValueAtTime(end, start+duration);
      gain.gain.setValueAtTime(0, start);
      gain.gain.linearRampToValueAtTime(amount, start+Math.min(.04, duration*.08));
      gain.gain.exponentialRampToValueAtTime(.0001, start+duration);
      gain.connect(bus);
      source.start(start); source.stop(start+duration+.01);
    }
    switch (s.style) {
      case "fire": case "flame": case "breath":
        note(.04, hit, 610, 4600, .62, true);
        if (!s.missed) {
          const power = s.style === "flame" ? .43 : 1;
          note(hit,.73,113,29,power);
          note(hit,.88,2110,68,power*1.6,true);
          note(hit+.075,.75,400,83,power*1.35,true);
        }
        break;
      case "shot":
        note(.08,.26,3300,165,1.2,true);
        note(.09,.27,190,44,.65);
        break;
      case "lightning":
        for (const offset of [0,.047,.13,.22]) note(hit+offset,.27,5600,510,.76,true);
        note(hit+.09,.73,89,30,.62);
        break;
      case "cut": case "arrow": case "strike":
        note(0,hit+.05,3800,570,.65,true);
        if (!s.missed) note(hit,.18,s.style === "cut" ? 1630 : 164,84,.35);
        break;
      case "silver": case "ice": case "ward": case "mend":
        for (const [i, hz] of [1,1.5,2.5].entries()) {
          const tone = hz * (s.style === "silver" ? 1046.5 : s.style === "ice" ? 784 : 392);
          note(hit+i*.083,.65,tone,tone*.996,.19/(i+1));
        }
        note(.05,.49,980,5900,.19,true);
        break;
      case "teleport":
        note(0,.43,2600,260,.48,true);
        note(.33,.48,390,3050,.4,true);
        break;
    }
    return () => bus.disconnect();
  }
  return { toggle, close, play };
}
