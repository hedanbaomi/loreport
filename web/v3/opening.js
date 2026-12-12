import { el, toast } from "/v2/js/dom.js";
import { icon } from "./icons.js";

const scenes = [
  {
    art: "citadel", name: "暮星城", alt: "披着红斗篷的旅人望向暮色中的山城",
    story: "钟楼敲了第十三下。城门正缓缓合拢，一封盖着你家族印章的信从门缝里滑了出来。",
    choices: [
      ["侧身穿过城门", "敏捷", 13, "你滚进门洞。递信的少年冲你比了个噤声的手势。", "铁门在鼻尖前合拢。守卫举着灯，正朝你走来。"],
      ["辨认信上的印章", "调查", 10, "蜡封里藏着一枚小小的钥匙，齿痕正好对上钟楼的剪影。", "你触到蜡封的瞬间，信上的字化成了灰。"],
    ],
  },
  {
    art: "grove", name: "月隐之森", alt: "月光下的林间遗迹里，一头白鹿踏水而来",
    story: "溪水开始向山上流去。一头白鹿走到你面前，鹿角间挂着一盏熄灭的提灯。",
    choices: [
      ["向白鹿伸出手", "驯兽", 12, "白鹿低下头。你接过提灯，掌心亮起了一片星空。", "白鹿一跃而去，蹄声惊醒了树下沉睡的石像。"],
      ["追溯溪水的源头", "察觉", 14, "溪水汇入一扇倒映在水面的门，门后有人轻轻敲了两下。", "水草缠住了靴子，等你挣脱时，溪水已经干涸。"],
    ],
  },
  {
    art: "meridian", name: "流沙星环", alt: "落日照亮沙漠古城上方巨大的金色星环",
    story: "最后一支商队消失在沙丘后。沉寂千年的星环转动了半圈，影子落在你的脚边。",
    choices: [
      ["解读星环刻度", "学识", 15, "刻度排成一张星图，指向白昼也看得见的北方孤星。", "刻度在你眼前飞旋。你忘记了来时的路。"],
      ["沿着影子挖掘", "生存", 11, "沙下埋着一扇铜门。你刚抬手，门就从里面打开了。", "流沙吞没了铁铲，地下传来一声悠长的叹息。"],
    ],
  },
];

function control(label, glyph, click) {
  return el("button", {
    type: "button", class: "round-control", "aria-label": label, title: label, onClick: click,
  }, icon(glyph));
}

// A short local encounter. No account, server action, or saved campaign state.
function encounter(root, scene, login) {
  const result = el("div", { class: "outcome", role: "status" });
  const options = el("div", { class: "paths" });
  const dialog = el("dialog", { class: "entry-dialog encounter", "aria-label": "场景试玩" },
    el("div", { class: "encounter-art" }, el("img", { src: "./art/" + scene.art + ".webp", alt: "" }),
      control("关闭试玩", "close", () => dialog.close()),
      el("h2", null, scene.name)),
    el("div", { class: "encounter-body" },
      el("p", { class: "story" }, scene.story), options, result,
      el("small", null, "掷 1d20 + 2，达到难度即成功。试玩不存档。")));
  function roll([, skill, dc, success, failure]) {
    const die = Math.floor(Math.random() * 20) + 1;
    const passed = die + 2 >= dc;
    options.hidden = true;
    const again = el("button", { type: "button", class: "outline-button", onClick: () => {
      result.replaceChildren();
      options.hidden = false;
      options.firstChild.focus();
    } }, "重新选择");
    result.replaceChildren(
      el("strong", { class: "roll-result" }, icon("dice", 24), skill + " · " + die + " + 2 = " + (die + 2)
        + " · " + (passed ? "成功" : "失败")),
      el("p", { class: "story" }, passed ? success : failure),
      el("div", { class: "form-actions" }, again,
        el("button", { type: "button", class: "ink-button", onClick: () => {
          dialog.close();
          login();
        } }, "登录入席", icon("arrow", 17))));
    again.focus();
  }
  for (const choice of scene.choices) {
    const [action, skill, dc] = choice;
    options.append(el("button", { type: "button", onClick: () => roll(choice) },
      icon("dice", 21), el("strong", null, action), el("small", null, skill + " · 难度 " + dc)));
  }
  dialog.addEventListener("close", () => dialog.remove(), { once: true });
  root.append(dialog);
  dialog.showModal();
}

// Quiet plucked chords. A user gesture is the only way to create an audio context.
function soundtrack() {
  const audio = new AudioContext();
  const chords = [[50, 57, 64, 66, 69], [47, 54, 62, 66, 73], [43, 50, 59, 62, 69], [45, 52, 61, 64, 71]];
  let index = 0;
  function phrase() {
    const chord = chords[index++ % chords.length];
    for (const [i, note] of [0, 1, 2, 4, 3, 2].entries()) {
      const start = audio.currentTime + i * 0.62;
      const tone = audio.createOscillator();
      const gain = audio.createGain();
      tone.frequency.value = 440 * 2 ** ((chord[note] - 69) / 12);
      gain.gain.setValueAtTime(0, start);
      gain.gain.linearRampToValueAtTime(0.055, start + 0.09);
      gain.gain.exponentialRampToValueAtTime(0.0001, start + 4.4);
      tone.connect(gain).connect(audio.destination);
      tone.start(start);
      tone.stop(start + 4.5);
    }
  }
  phrase();
  const timer = setInterval(phrase, 4960);
  return () => { clearInterval(timer); void audio.close(); };
}

export function opening(root, login) {
  let active = 0;
  let requested = 0;
  let stopMusic;
  const sceneName = el("span", { class: "scene-name", "aria-live": "polite" });
  const sceneNumber = el("span", { class: "scene-number", "aria-hidden": "true" });
  const picture = ({ art, alt }, priority) => el("img", {
    alt, class: "panorama", width: 1672, height: 941,
    fetchpriority: priority, src: "./art/" + art + ".webp",
  });
  const pictures = [picture(scenes[0], "high")];
  const dots = scenes.map((scene, i) =>
    el("button", { type: "button", "aria-label": "查看" + scene.name, onClick: () => show(i) }));
  function display(i) {
    active = i;
    dots.forEach((dot, index) => {
      pictures[index]?.setAttribute("aria-hidden", String(active !== index));
      dot.setAttribute("aria-pressed", String(active === index));
    });
    sceneName.textContent = scenes[active].name;
    sceneNumber.textContent = String(i + 1).padStart(2, "0") + " / " + String(scenes.length).padStart(2, "0");
  }
  // Keep the current encounter and its artwork together until the next one is ready.
  async function show(index) {
    const i = requested = (index + scenes.length) % scenes.length;
    if (i === active) return;
    if (!pictures[i]) {
      const next = picture(scenes[i], "auto");
      pictures[i] = next;
      next.setAttribute("aria-hidden", "true");
      scene.prepend(next);
    }
    const next = pictures[i];
    try {
      await next.decode();
      if (scene.isConnected && requested === i) display(i);
    } catch {
      if (pictures[i] !== next) return;
      next.remove();
      delete pictures[i];
      if (scene.isConnected && requested === i) {
        requested = active;
        toast("场景插画加载失败，请重新选择。", "warn");
      }
    }
  }
  const music = control("背景音乐", "mute", () => {
    if (stopMusic) {
      stopMusic();
      stopMusic = null;
    } else {
      try { stopMusic = soundtrack(); }
      catch { toast("此浏览器暂时无法播放背景音乐", "warn"); return; }
    }
    music.setAttribute("aria-pressed", String(Boolean(stopMusic)));
    music.replaceChildren(icon(stopMusic ? "sound" : "mute"));
  });
  music.setAttribute("aria-pressed", "false");
  const fullscreen = control("全屏显示", "expand", async () => {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else await document.documentElement.requestFullscreen();
    } catch { toast("当前窗口不支持全屏显示", "warn"); }
  });
  function displayMode() {
    const full = Boolean(document.fullscreenElement);
    fullscreen.hidden = !document.fullscreenEnabled;
    fullscreen.setAttribute("aria-label", fullscreen.title = full ? "退出全屏" : "全屏显示");
    fullscreen.replaceChildren(icon(full ? "shrink" : "expand"));
  }
  displayMode();
  document.addEventListener("fullscreenchange", displayMode);
  const scene = el("section", { class: "hero opening", "data-enter": true, "aria-labelledby": "game-title" },
    pictures[0],
    el("div", { class: "wrap cover" },
      el("div", { class: "hero-text cover-copy" },
        el("h1", { class: "logotype", id: "game-title", "aria-label": "幕间在线跑团桌" },
          el("span", null, "幕间")),
        el("div", { class: "subtitle", lang: "en" }, "Loreport"),
        el("p", { class: "tagline" }, "和朋友一起跑团，带上你的 AI"),
        el("p", { class: "opening-rules" }, "CoC", el("i"), "D&D", el("i"), "自定义规则"),
        el("div", { class: "entry-actions" },
          el("button", { type: "button", class: "ink-button enter", onClick: login }, "登录入席", icon("arrow")),
          el("button", { type: "button", class: "outline-button", onClick: () => encounter(root, scenes[active], login) },
            icon("dice", 23), "场景试玩"))),
      el("div", { class: "opening-foot" },
        el("div", { class: "media-buttons" }, music, fullscreen),
        el("div", { class: "scene-picker", role: "group", "aria-label": "选择场景" },
          el("div", { class: "scene-caption" }, icon("pin", 17), sceneName, sceneNumber),
          control("上一场景", "left", () => show(requested - 1)),
          el("div", { class: "scene-dots" }, dots),
          control("下一场景", "right", () => show(requested + 1))))));
  display(0);
  root.replaceChildren(scene);
  return () => {
    stopMusic?.();
    document.removeEventListener("fullscreenchange", displayMode);
  };
}
