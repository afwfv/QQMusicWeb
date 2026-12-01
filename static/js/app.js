/* app.js —— 外壳：路由、搜索、播放条、歌词、登录弹窗 */
import { api, safe } from "./transport.js";
import * as P from "./player.js";
import * as V from "./views.js";

const { $, el, btn, toast } = V;
const QUALITIES = [
  ["auto", "自动（最高可用）"],
  ["master", "臻品母带"], ["atmos2", "臻品全景声"], ["atmos51", "全景声 5.1"],
  ["atmos71", "全景声 7.1"], ["dolby", "杜比全景声"], ["dts", "DTS:X"],
  ["aicodec", "AICodec"], ["hires", "Hi-Res"], ["flac", "FLAC 无损"],
  ["ape", "APE 无损"], ["ogg640", "OGG 640k"], ["ogg320", "OGG 320k"],
  ["ogg192", "OGG 192k"], ["ogg96", "OGG 96k"], ["320", "MP3 320k"],
  ["128", "MP3 128k"], ["aac192", "AAC 192k"], ["aac96", "AAC 96k"],
  ["aac48", "AAC 48k"],
];

const state = {
  view: "home",
  qrChannel: "qqmusic",
  qrTimer: null,
  lyrics: [],
  lyricIndex: -1,
  loadedMid: null,
};

// ───────── 路由 ─────────
const ROUTES = {
  home: () => V.openHome(),
  daily: () => V.openDaily(),
  search: () => V.openSearch($("searchInput").value.trim() || "周杰伦"),
  categories: () => V.openCategories(),
  toplists: () => V.openToplists(),
  mv: () => V.openMvPage(""),
  mine: () => V.openMyPlaylists(),
  liked: () => V.openLiked(),
  local: () => V.openLocalFav(),
  recent: () => V.openRecent(),
  queue: () => V.openQueue(),
};

export async function navigate(name) {
  if (!ROUTES[name]) return;
  state.view = name;
  document.querySelectorAll("[data-view]").forEach((n) => {
    n.classList.toggle("active", n.dataset.view === name);
  });
  try {
    await ROUTES[name]();
  } catch (e) {
    V.$("content").replaceChildren(el("div", "err-box", `加载失败：${e.message}`));
  }
}

// ───────── 搜索 ─────────
let sugTimer = null, sugToken = 0;
function scheduleSuggest() {
  clearTimeout(sugTimer);
  const kw = $("searchInput").value.trim();
  if (!kw) { $("suggestions").classList.remove("open"); return; }
  sugTimer = setTimeout(() => loadSuggest(kw), 220);
}
async function loadSuggest(kw) {
  const token = ++sugToken;
  const d = await safe(api.suggest(kw), { suggestions: [] });
  if (token !== sugToken) return;
  const box = $("suggestions");
  box.replaceChildren();
  (d.suggestions || []).slice(0, 10).forEach((s) => {
    const row = el("div", "suggest-row");
    row.append(el("span", "s-tag", "搜索"), el("span", null, s));
    row.addEventListener("click", () => {
      $("searchInput").value = s;
      box.classList.remove("open");
      V.openSearch(s, "song");
    });
    box.append(row);
  });
  box.classList.toggle("open", box.children.length > 0);
}

// ───────── 播放条 ─────────
function bindPlayer() {
  $("playBtn").addEventListener("click", () => P.toggle());
  $("nextBtn").addEventListener("click", () => P.next());
  $("prevBtn").addEventListener("click", () => P.prev());
  $("progress").addEventListener("input", (e) => P.seek(Number(e.target.value)));
  $("vol").addEventListener("input", (e) => P.setVolume(Number(e.target.value) / 100));
  $("favBtn").addEventListener("click", () => {
    const on = P.toggleFav(P.current());
    $("favBtn").textContent = on ? "♥" : "♡";
  });
  $("shuffleBtn").addEventListener("click", () => {
    P.setShuffle(!P.state.shuffle);
    $("shuffleBtn").classList.toggle("on", P.state.shuffle);
    toast(P.state.shuffle ? "随机播放开" : "随机播放关");
  });
  $("repeatBtn").addEventListener("click", () => {
    const order = ["all", "one", "off"];
    const next = order[(order.indexOf(P.state.repeat) + 1) % 3];
    P.setRepeat(next);
    $("repeatBtn").textContent = { all: "↻", one: "↻1", off: "→" }[next];
    toast({ all: "列表循环", one: "单曲循环", off: "顺序播放" }[next]);
  });
  $("qualitySelect").addEventListener("change", (e) => {
    P.setQuality(e.target.value);
    if (P.current()) P.load(!P.audio.paused, true);
  });
  $("stageBtn").addEventListener("click", openStage);
  $("lyricBtn")?.addEventListener("click", openStage);
  $("pCover").addEventListener("click", openStage);
  $("stClose").addEventListener("click", closeStage);
  $("stPlay").addEventListener("click", () => P.toggle());
  $("stNext").addEventListener("click", () => P.next());
  $("stPrev").addEventListener("click", () => P.prev());
  $("stProg").addEventListener("input", (e) => P.seek(Number(e.target.value)));
  // 歌词皮肤：APK assets/effects 里是 GLSL 包（none/ass/shiguang10s），这里用 CSS 复刻观感
  document.querySelectorAll(".skin").forEach((b) => {
    b.addEventListener("click", () => applySkin(b.dataset.skin));
  });

  P.on("track", (song) => {
    $("pTitle").textContent = song ? song.name : "未在播放";
    $("pArtist").textContent = song ? (song.singer || "") : "选择一首歌开始";
    const art = song && song.album_mid
      ? `https://y.gtimg.cn/music/photo_new/T002R300x300M000${song.album_mid}.jpg`
      : "/static/blank.svg";
    $("pCover").src = art;
    $("stCover").src = art;
    $("stBg").style.backgroundImage = `url(${art})`;
    paintStageArt(art);
    $("stTitle").textContent = song ? song.name : "—";
    $("stArtist").textContent = song ? `${song.singer || ""}${song.album ? " · " + song.album : ""}` : "";
    $("favBtn").textContent = P.isFav(song) ? "♥" : "♡";
    if (song && song.mid && song.mid !== state.loadedMid) {
      state.loadedMid = song.mid;
      loadLyrics(song.mid);
    }
  });
  P.on("time", ({ current, duration }) => {
    const pct = duration ? (current / duration) * 1000 : 0;
    $("progress").value = pct;
    $("stProg").value = pct;
    $("progFill").style.width = (pct / 10) + "%";
    $("elapsed").textContent = V.fmt(current);
    $("total").textContent = V.fmt(duration);
    $("stEl").textContent = V.fmt(current);
    $("stTot").textContent = V.fmt(duration);
    updateLyrics(current);
  });
  P.on("playstate", (playing) => {
    const g = playing ? "⏸" : "▶";
    $("playBtn").textContent = g;
    $("stPlay").textContent = g;
  });
  P.on("quality", (info) => {
    const badge = $("qBadge");
    if (!badge) return;
    badge.textContent = info && info.quality_name ? info.quality_name : "";
    badge.title = info && info.fallback
      ? `所选音质不可用，已降级到 ${info.quality_name}` : "";
    badge.classList.toggle("fallback", !!(info && info.fallback));
  });
  P.on("error", (msg) => toast(msg));
}

// ───────── 歌词 ─────────
async function loadLyrics(mid) {
  state.lyrics = [];
  state.lyricIndex = -1;
  $("lk").replaceChildren(el("div", "ll", "歌词加载中…"));
  const d = await safe(api.lyric(mid), { lines: [] });
  state.lyrics = d.lines || [];
  $("lk").replaceChildren();
  if (!state.lyrics.length) {
    $("lk").append(el("div", "ll", "暂无歌词"));
    return;
  }
  state.lyrics.forEach((line) => {
    const n = el("div", "ll", line.text);
    n.addEventListener("click", () => { if (P.audio.duration) P.audio.currentTime = line.time; });
    $("lk").append(n);
  });
}
function updateLyrics(t) {
  if (!state.lyrics.length) return;
  let idx = 0;
  for (let i = 0; i < state.lyrics.length; i++) {
    if (state.lyrics[i].time <= t + 0.12) idx = i; else break;
  }
  if (idx === state.lyricIndex) return;
  state.lyricIndex = idx;
  const kids = $("lk").children;
  Array.from(kids).forEach((n, i) => n.classList.toggle("on", i === idx));
  const cur = kids[idx];
  if (cur) $("lk").style.transform = `translateY(${-cur.offsetTop + $("lv").clientHeight / 2 - cur.offsetHeight / 2}px)`;
}
function openStage() {
  if (!P.current()) { toast("先播放一首歌"); return; }
  const d = $("stage");
  if (d && !d.open) d.showModal();          // 原生 modal：焦点、Esc、top layer 全由浏览器管
}
function closeStage() {
  const d = $("stage");
  if (d?.open) d.close();
}

// ───────── 登录 ─────────
function closeQr() {
  const d = $("qrDialog");
  if (d?.open) d.close();
  clearInterval(state.qrTimer);
  state.qrTimer = null;
}

async function genQr() {
  const ch = state.qrChannel;
  $("qrMsg").textContent = "生成中…";
  $("qrImg").hidden = true;
  $("qrPlaceholder").hidden = false;
  clearInterval(state.qrTimer);
  try {
    const d = await api.qrStart(ch);
    $("qrImg").src = d.png;
    $("qrImg").hidden = false;
    $("qrPlaceholder").hidden = true;
    const hint = { qqmusic: "QQ 音乐 App", qq: "手机 QQ", wechat: "微信" }[ch] || ch;
    $("qrMsg").textContent = `用 ${hint} 扫码，然后在手机上确认`;
    state.qrTimer = setInterval(async () => {
      const r = await safe(api.qrPoll(d.token), { state: "waiting" });
      if (r.state === "ok") {
        clearInterval(state.qrTimer);
        $("qrMsg").textContent = "✅ 登录成功";
        await refreshUser();
        setTimeout(() => { closeQr(); navigate(state.view); }, 800);
      } else if (r.state === "scanned") {
        $("qrMsg").textContent = "📱 已扫码，请在手机上点「确认」";
      } else if (["expired", "error"].includes(r.state)) {
        clearInterval(state.qrTimer);
        $("qrMsg").textContent = r.msg || "二维码已失效，请重新生成";
      }
    }, 2000);
  } catch (e) {
    $("qrMsg").textContent = `生成失败：${e.message}`;
  }
}

async function refreshUser() {
  const st = await safe(api.userStatus(), { logged_in: false, profile: {} });
  const info = $("userInfo");
  if (st.logged_in) {
    const name = st.profile.nick || st.profile.name || "已登录";
    info.textContent = `● ${name}`;
    info.classList.add("online");
  } else {
    info.textContent = "未登录";
    info.classList.remove("online");
  }
}

// ───────── 启动 ─────────
function bindShell() {
  document.querySelectorAll("[data-view]").forEach((n) => {
    n.addEventListener("click", () => navigate(n.dataset.view));
  });
  $("searchInput").addEventListener("input", scheduleSuggest);
  $("searchInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      $("suggestions").classList.remove("open");
      const kw = e.target.value.trim();
      if (kw) V.openSearch(kw, "song");
    }
  });
  $("searchClear").addEventListener("click", () => {
    $("searchInput").value = "";
    $("suggestions").classList.remove("open");
  });
  document.addEventListener("click", (e) => {
    if (!e.target.closest(".search-wrap")) $("suggestions").classList.remove("open");
  });

  $("qrDialog").addEventListener("close", () => clearInterval(state.qrTimer));
  $("qrOpenBtn").addEventListener("click", async () => {
    const c = await safe(api.qrChannels(), { online: false, channels: [] });
    if (!c.online) $("qrMsg").textContent = "登录后端离线";
    else document.querySelectorAll(".qr-ch").forEach((b) => {
      b.style.display = c.channels.includes(b.dataset.ch) ? "" : "none";
    });
  });
  document.querySelectorAll(".qr-ch").forEach((b) => {
    b.addEventListener("click", () => {
      document.querySelectorAll(".qr-ch").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      state.qrChannel = b.dataset.ch;
      $("qrMsg").textContent = "已切换通道，点「生成二维码」";
    });
  });
  $("genQrBtn").addEventListener("click", genQr);
  // 关闭按钮走 <form method="dialog">，无需 JS

  document.addEventListener("keydown", (e) => {
    if (e.code === "Space" && !["INPUT", "TEXTAREA", "SELECT"].includes(e.target.tagName)) {
      e.preventDefault();
      P.toggle();
    }
    if (e.key === "Escape") closeStage();
  });
}

function init() {
  QUALITIES.forEach(([v, label]) => {
    const o = document.createElement("option");
    o.value = v; o.textContent = label;
    $("qualitySelect").append(o);
  });
  applySkin(localStorage.getItem("stageSkin") || "glow");
  $("qualitySelect").value = P.state.quality;
  $("vol").value = Math.round(P.state.volume * 100);
  P.audio.volume = P.state.volume;
  $("repeatBtn").textContent = { all: "↻", one: "↻1", off: "→" }[P.state.repeat];
  $("shuffleBtn").classList.toggle("on", P.state.shuffle);

  bindShell();
  bindPlayer();
  refreshUser();
  navigate("home");
}



// ───────── 歌词皮肤 ─────────
const SKINS = ["none", "ass", "shiguang", "glow", "flow", "star", "vinyl", "mirror"];

function ensureStageLayers() {
  const st = $("stage");
  if (!st) return;
  if (!st.querySelector(".st-sky")) {
    const sky = document.createElement("div");
    sky.className = "st-sky";
    st.insertBefore(sky, st.firstChild);
  }
  if (!st.querySelector(".st-disc")) {
    const disc = document.createElement("div");
    disc.className = "st-disc";
    st.insertBefore(disc, st.firstChild);
  }
  if (!st.querySelector(".st-reflect")) {
    const rf = document.createElement("div");
    rf.className = "st-reflect";
    st.append(rf);
  }
}

function applySkin(name) {
  const st = $("stage");
  if (!st) return;
  const skin = SKINS.includes(name) ? name : "glow";
  st.dataset.skin = skin;
  localStorage.setItem("stageSkin", skin);
  document.querySelectorAll(".skin").forEach((b) => {
    const on = b.dataset.skin === skin;
    b.classList.toggle("active", on);
    b.setAttribute("aria-selected", on ? "true" : "false");
  });
  ensureStageLayers();
}

/** 从封面取主色，写入 --ly-accent（跨域失败时退回默认蓝） */
function themeFromCover(url) {
  const st = $("stage");
  if (!st) return;
  const fallback = () => st.style.setProperty("--ly-accent", "#7aa2ff");
  if (!url) return fallback();
  const im = new Image();
  im.crossOrigin = "anonymous";
  im.onload = () => {
    try {
      const c = document.createElement("canvas");
      c.width = c.height = 24;
      const ctx = c.getContext("2d", { willReadFrequently: true });
      ctx.drawImage(im, 0, 0, 24, 24);
      const d = ctx.getImageData(0, 0, 24, 24).data;
      let r = 0, g = 0, b = 0, n = 0;
      for (let i = 0; i < d.length; i += 4) {
        const mx = Math.max(d[i], d[i + 1], d[i + 2]);
        const mn = Math.min(d[i], d[i + 1], d[i + 2]);
        if (mx - mn < 12 || mx < 40) continue;   // 跳过灰/暗像素
        r += d[i]; g += d[i + 1]; b += d[i + 2]; n++;
      }
      if (!n) return fallback();
      r = Math.round(r / n); g = Math.round(g / n); b = Math.round(b / n);
      const k = 1.35, lift = (v) => Math.min(255, Math.round(v * k + 18));
      st.style.setProperty("--ly-accent", `rgb(${lift(r)}, ${lift(g)}, ${lift(b)})`);
    } catch { fallback(); }
  };
  im.onerror = fallback;
  im.src = `/api/cover?url=${encodeURIComponent(url)}`;   // 同源代理，canvas 才能取色
}

function paintStageArt(art) {
  const st = $("stage");
  if (!st) return;
  ensureStageLayers();
  const disc = st.querySelector(".st-disc");
  const rf = st.querySelector(".st-reflect");
  if (disc) disc.style.backgroundImage = `url(${art})`;
  if (rf) rf.style.backgroundImage = `url(${art})`;
  themeFromCover(art);
}

init();
