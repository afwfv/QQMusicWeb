"use strict";
/* ───────── utils ───────── */
const $ = id => document.getElementById(id);
const audio = $("audio");
const LS = {
  get(k, fb) { try { const v = localStorage.getItem(k); return v === null ? fb : JSON.parse(v); } catch { return fb; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} }
};
const QUALS = [
  ["auto","自动（最高可用）"],["master","臻品母带"],["atmos2","臻品全景声"],["atmos51","全景声 5.1"],
  ["atmos71","全景声 7.1"],["dolby","杜比全景声"],["dts","DTS:X"],["aicodec","AICodec"],
  ["hires","Hi-Res"],["flac","FLAC 无损"],["ogg640","OGG 640k"],["ogg320","OGG 320k"],
  ["ogg192","OGG 192k"],["ogg96","OGG 96k"],["320","MP3 320k"],["128","MP3 128k"],
  ["aac192","AAC 192k"],["aac96","AAC 96k"],["aac48","AAC 48k"]
];
const state = {
  queue: LS.get("queue", []),
  idx: LS.get("idx", -1),
  quality: LS.get("quality", "auto"),
  volume: LS.get("volume", 0.8),
  repeat: LS.get("repeat", "all"),
  shuffle: LS.get("shuffle", false),
  theme: LS.get("theme", "fume"),
  favs: LS.get("favs", []),
  recent: LS.get("recent", []),
  view: "discover",
  sqPage: 0, sqCat: 10000000, sqSort: 5, sqCats: [],
  sqLoading: false, sqSum: null, sqIO: null, sqScrollHandler: null,
  searchKw: "", searchKind: 0,
  lyrics: [], lyricIdx: -1, lyricToken: 0, loadToken: 0,
  qrTimer: null, qrAppTimer: null, qrChannel: "qqmusic"
};
let toastTid = null;
function toast(msg) {
  const el = $("toast"); el.textContent = msg; el.classList.add("show");
  clearTimeout(toastTid); toastTid = setTimeout(() => el.classList.remove("show"), 2500);
}
async function api(path) {
  const r = await fetch(path);
  if (!r.ok) { let m = `HTTP ${r.status}`; try { const j = await r.json(); m = j.detail || j.error || m; } catch {} throw new Error(m); }
  return r.json();
}
function fmt(s) { if (!isFinite(s) || s < 0) return "0:00"; return `${Math.floor(s/60)}:${String(Math.floor(s%60)).padStart(2,"0")}`; }
function div(cls, text) { const el = document.createElement("div"); if (cls) el.className = cls; if (text !== undefined) el.textContent = text; return el; }
function btn(text, cls, fn, title) { const el = document.createElement("button"); if (cls) el.className = cls; el.textContent = text; if (title) el.title = title; if (fn) el.addEventListener("click", e => { e.stopPropagation(); fn(e); }); return el; }
function img(src, cls) { const el = document.createElement("img"); el.className = cls || ""; el.alt = ""; el.loading = "lazy"; el.src = src || "/static/blank.svg"; el.addEventListener("error", () => { el.src = "/static/blank.svg"; }, {once: true}); return el; }
function coverFor(song) { return song?.album_mid ? `https://y.gtimg.cn/music/photo_new/T002R300x300M000${song.album_mid}.jpg` : ""; }
function proxyCover(url) { return url ? `/api/cover?u=${encodeURIComponent(url)}` : "/static/blank.svg"; }
function setContent(...els) { const c = $("content"); c.replaceChildren(...els); c.focus({preventScroll:true}); }
function head1(title, sub, actions=[]) {
  const h = div("");
  const th = div(""); th.innerHTML = `<h1 class="page-h1" style="margin-bottom:${sub?'4px':'20px'}">${title}</h1>`;
  if (sub) { const s = div(""); s.style.cssText = "font-size:13px;color:var(--p2);margin-bottom:14px"; s.textContent = sub; th.append(s); }
  h.append(th);
  if (actions.length) { const r = div("det-actions"); actions.forEach(a => r.append(a)); h.append(r); }
  return h;
}
function actBtn(label, primary, fn) {
  if (primary) return btn(label, "pill-btn sm", fn);
  return btn(label, "circ-btn text-btn", fn);
}
function card(data, kind) {
  const isTile = ["daily","radio","my-playlists","recommend","square","album","artist"].includes(kind);
  const c = div(`card${isTile ? " tile" : ""}`);
  const art = div("card-art");
  let url = "";
  if (kind === "daily" || kind === "radio") url = coverFor(data);
  else url = proxyCover(data.cover || data.pic || data.avatar || "");
  art.append(img(url));
  if (data.listen) { const b = div("listen-badge"); b.textContent = fmtListen(data.listen); art.append(b); }
  art.append(btn("▶", "card-play"));
  c.append(art);
  c.append(div("card-name", data.name || data.title || ""));
  const sub = data.singer || data.nick || (data.songCount ? `${data.songCount} 首` : "") || (data.fans ? `${data.fans} 粉丝` : "");
  c.append(div("card-sub", sub));
  c.addEventListener("click", () => {
    if (kind === "daily" || kind === "radio") playAt(data._i, data._src);
    else if (["square","my-playlists","recommend"].includes(kind)) openPlaylist(data.dissid);
    else if (kind === "album") openAlbum(data.mid);
    else if (kind === "artist") openArtist(data.mid);
  });
  return c;
}
function fmtListen(n) { if (n >= 100000000) return (n/100000000).toFixed(1) + "亿"; if (n >= 10000) return (n/10000).toFixed(0) + "万"; return n; }

/* ───────── song table ───────── */
function songTable(songs, currentIdx) {
  if (!songs.length) return div("empty", "暂无曲目");
  const tbl = div("song-tbl");
  songs.forEach((s, i) => {
    const tr = div("song-row" + (i === currentIdx ? " pl" : ""));
    tr.dataset.mid = s.mid || "";
    const idx = div("s-idx"); idx.textContent = i + 1; tr.append(idx);
    const m = document.createElement("button");
    m.className = "s-cell"; m.style.cssText = "border:0;background:0;color:inherit;text-align:left;padding:0;cursor:pointer";
    m.append(img(coverFor(s), "s-art"));
    const info = div("s-text");
    info.append(div("s-title", s.name || "未知歌曲"));
    info.append(div("s-sub", s.singer || ""));
    m.append(info);
    m.addEventListener("click", () => playAt(i, songs));
    tr.append(m);
    tr.append(div("s-album", s.album || ""));
    tr.append(div("s-time", fmt(s.interval || 0)));
    const ac = div("s-acts");
    ac.append(btn("▶", "ib", () => playAt(i, songs), "播放"));
    ac.append(btn("＋", "ib", () => { state.queue.push(s); saveQ(); toast(`已加入队列：${s.name}`); }, "加入队列"));
    const fBtn = btn(isFav(s) ? "♥" : "♡", "ib", () => { toggleFav(s); fBtn.textContent = isFav(s) ? "♥" : "♡"; }, "收藏");
    ac.append(fBtn);
    ac.append(btn("⇩", "ib", () => dlSong(s), "下载"));
    tr.append(ac);
    tbl.append(tr);
  });
  return tbl;
}
function playAllBtns(songs) {
  return [
    btn("▶ 播放全部", "pill-btn sm", () => { if (songs.length) playAt(0, songs); }),
    btn("⤨ 随机", "ghost-btn", () => { if (!songs.length) return; state.queue = songs.slice(); state.shuffle = true; LS.set("shuffle", true); playAt(Math.floor(Math.random() * songs.length), state.queue); }),
    btn("＋ 加入队列", "ghost-btn", () => { state.queue.push(...songs); saveQ(); toast(`已加入 ${songs.length} 首`); })
  ];
}

/* ───────── views ───────── */
async function showDiscover() {
  const wrap = div("");
  // top bar: greeting (Style.pageTitle)
  const top = div("home-top");
  const greet = div("home-greet");
  greet.textContent = greeting();
  top.append(greet);
  wrap.append(top);

  // header block: 168px tall — daily hero (52%) + two 76px cards (48%)
  const head = div("home-head");
  const hero = div("qm-hero");
  hero.innerHTML = `
    <div class="qm-hero-row">
      <div class="qm-hero-badge">♪</div>
      <div class="qm-hero-title">每日推荐</div>
    </div>
    <div class="qm-hero-sub">每天推荐的新发行流行歌曲</div>
    <div class="qm-btn qm-btn-sm">去听听</div>`;
  hero.addEventListener("click", () => navigate("daily"));
  head.append(hero);

  const sideCol = div("qm-side");
  const mkSide = (icon, title, sub, go) => {
    const c = div("qm-side-card");
    c.innerHTML = `
      <div class="qm-side-badge">${icon}</div>
      <div class="qm-side-text">
        <div class="qm-side-title">${title}</div>
        <div class="qm-side-sub">${sub}</div>
      </div>
      <div class="qm-side-arrow">›</div>`;
    c.addEventListener("click", go);
    return c;
  };
  sideCol.append(
    mkSide("▤", "热门歌单", "全网热门歌单集合", () => navigate("square")),
    mkSide("◎", "歌单漫游", "跟着心情随机漫游", () => navigate("radio"))
  );
  head.append(sideCol);
  wrap.append(head);

  const grid = div("home-grid");
  const left = div(""); const right = div("");
  grid.append(left, right);
  wrap.append(grid);
  setContent(wrap);

  const [mine, rcpl, tops, rad, newest] = await Promise.allSettled([
    api("/api/my/playlists"),
    api("/api/recommend/playlists?n=12"),
    api("/api/toplists"),
    api("/api/radio?n=12"),
    api("/api/top?topId=27&n=12")
  ]);
  function rowSec(target, title, prom, kind, mapper) {
    if (prom.status !== "fulfilled") return;
    const list = (prom.value.items || []).slice(0, 12).map(mapper);
    if (!list.length) return;
    const hd = div("sect-h");
    hd.innerHTML = `<h2>${title}</h2>`;
    target.append(hd);
    const row = div("shelf");
    list.forEach((it, i) => { it._i = i; it._src = list; row.append(card(it, kind)); });
    target.append(row);
  }
  rowSec(left, "推荐歌单", rcpl, "recommend", x => ({ ...x, name: x.title }));
  rowSec(left, "我的歌单", mine, "my-playlists", x => ({ ...x, name: x.title }));
  if (tops.status === "fulfilled") {
    const hd = div("sect-h"); hd.innerHTML = "<h2>排行榜</h2>";
    left.append(hd);
    const chips = div("chip-bar");
    (tops.value.items || []).slice(0, 10).forEach(t => {
      chips.append(btn(t.title, "chip", () => openTop(t.topId, t.title)));
    });
    left.append(chips);
  }
  rowSec(left, "猜你喜欢", rad, "radio", x => x);
  if (newest.status === "fulfilled") {
    const hd = div("sect-h"); hd.innerHTML = "<h2>新歌速递</h2>";
    right.append(hd);
    right.style.cssText = "position:sticky;top:64px;align-self:start";
    const tbl = songTable(newest.value.items || []);
    tbl.classList.add("compact");
    right.append(tbl);
  }
}

function greeting() {
  const h = new Date().getHours();
  return h < 6 ? "凌晨好" : h < 11 ? "早上好" : h < 14 ? "中午好" : h < 18 ? "下午好" : "晚上好";
}

async function showDaily() {
  setContent(head1("每日推荐", "每日精选，仅账号可见"));
  const data = await api("/api/daily?n=50");
  const songs = data.items || [];
  setContent(head1("每日推荐", `${songs.length} 首`, playAllBtns(songs)), songTable(songs));
}

/* ─── 歌单广场（带分类 + 排序）─── */
async function loadSquareCategories() {
  if (state.sqCats.length) return;
  try {
    const data = await api("/api/square/categories");
    state.sqCats = data.items || [];
  } catch {}
}
function buildCategoryBar() {
  // group chips
  const bar = div("chip-bar");
  // "全部" always first
  const groups = [...new Set(state.sqCats.map(c => c.group))];
  const allChip = btn("全部", "chip" + (state.sqCat === 10000000 ? " active" : ""), () => {
    state.sqCat = 10000000; state.sqPage = 0; renderSquare();
  });
  bar.append(allChip);
  state.sqCats.forEach(c => {
    const b = btn(c.name, "chip" + (c.id === state.sqCat ? " active" : ""), () => {
      state.sqCat = c.id; state.sqPage = 0; renderSquare();
    });
    b.title = c.group;
    bar.append(b);
  });
  return bar;
}
function buildSortBar() {
  const cat = state.sqCats.find(c => c.id === state.sqCat);
  const sorts = cat ? cat.sorts : [{id:5,name:"推荐"},{id:2,name:"最新"},{id:3,name:"最热"}];
  const bar = div("sort-bar");
  sorts.forEach(s => {
    const b = btn(s.name, "sort-btn" + (s.id === state.sqSort ? " active" : ""), () => {
      state.sqSort = s.id; state.sqPage = 0; renderSquare();
    });
    bar.append(b);
  });
  return bar;
}
async function showSquare() {
  await loadSquareCategories();
  state.sqPage = 0;
  const catBar = buildCategoryBar();
  const sortBar = buildSortBar();
  const gridWrap = div("g4"); gridWrap.id = "sqGrid"; gridWrap.style.paddingTop = "14px";
  // infinite-scroll sentinel (replaces the old 加载更多 button)
  const sentinel = div("");
  sentinel.id = "sqSentinel";
  sentinel.style.cssText = "height:1px;margin-top:8px";
  const tip = div("");
  tip.id = "sqTip";
  tip.style.cssText = "text-align:center;color:var(--p3);font-size:12px;padding:18px 0 8px";
  tip.textContent = "滚动加载更多…";
  setContent(catBar, sortBar, gridWrap, sentinel, tip);
  state.sqSum = null;
  bindSqInfiniteScroll();
  await loadMoreSquare(true);
}

function bindSqInfiniteScroll() {
  // 1) IntersectionObserver on a sentinel
  if (state.sqIO) { state.sqIO.disconnect(); state.sqIO = null; }
  const sentinel = $("sqSentinel");
  if (sentinel && "IntersectionObserver" in window) {
    state.sqIO = new IntersectionObserver((entries) => {
      if (!entries.some(e => e.isIntersecting)) return;
      maybeLoadMoreSquare();
    }, { root: document.querySelector(".main"), rootMargin: "600px 0px" });
    state.sqIO.observe(sentinel);
  }
  // 2) Scroll fallback — covers browsers/containers where IO does not fire
  if (state.sqScrollHandler) {
    document.querySelector(".main")?.removeEventListener("scroll", state.sqScrollHandler);
    window.removeEventListener("scroll", state.sqScrollHandler);
  }
  state.sqScrollHandler = () => {
    if (state.view !== "square") return;
    const main = document.querySelector(".main");
    if (!main) return;
    if (main.scrollTop + main.clientHeight >= main.scrollHeight - 700) maybeLoadMoreSquare();
  };
  document.querySelector(".main")?.addEventListener("scroll", state.sqScrollHandler, { passive: true });
  window.addEventListener("scroll", state.sqScrollHandler, { passive: true });
}

function maybeLoadMoreSquare() {
  if (state.view !== "square") return;
  if (state.sqLoading) return;
  if (state.sqSum != null && state.sqPage * 30 >= state.sqSum) return;
  if (!document.getElementById("sqSentinel")) return;
  loadMoreSquare(false);
}

async function renderSquare() {
  const catBar = buildCategoryBar();
  const sortBar = buildSortBar();
  const old = document.querySelector(".chip-bar");
  if (old) old.replaceWith(catBar);
  const olds = document.querySelector(".sort-row");
  if (olds) olds.replaceWith(sortBar);
  const grid = $("sqGrid");
  if (grid) grid.replaceChildren();
  state.sqSum = null;
  await loadMoreSquare(true);
  bindSqInfiniteScroll();
}

async function loadMoreSquare(reset = false) {
  if (state.sqLoading) return;
  if (reset) state.sqPage = 0;
  const grid = $("sqGrid");
  if (!grid) return;
  state.sqLoading = true;
  const tip = $("sqTip");
  if (tip) tip.textContent = "加载中…";
  try {
    const data = await api(`/api/square?page=${state.sqPage}&n=30&sort=${state.sqSort}&category=${state.sqCat}`);
    state.sqSum = data.sum ?? null;
    (data.items || []).forEach(x => grid.append(card({ ...x, name: x.title }, "square")));
    state.sqPage += 1;
    if (tip) {
      const loaded = state.sqPage * 30;
      tip.textContent = (state.sqSum && loaded >= state.sqSum)
        ? `已全部加载（${state.sqSum} 个歌单）`
        : `已加载 ${loaded} / ${state.sqSum ?? "?"} · 继续下滑加载`;
    }
  } catch (e) {
    if (tip) tip.textContent = `加载失败：${e.message}`;
  } finally {
    state.sqLoading = false;
  }
}

async function showToplists() {
  setContent(head1("排行榜", "官方权威榜单"));
  const data = await api("/api/toplists");
  const wrap = div("chip-bar");
  (data.items || []).forEach(t => {
    const b = btn(t.title, "chip", () => openTop(t.topId, t.title));
    wrap.append(b);
  });
  setContent(head1("排行榜", `${(data.items||[]).length} 个榜单`), wrap);
}
async function openTop(id, title) {
  setContent(head1(title || "榜单", ""));
  const data = await api(`/api/top?topId=${encodeURIComponent(id)}&n=100`);
  const songs = data.items || [];
  setContent(head1(title || "榜单", `${songs.length} 首`, playAllBtns(songs)), songTable(songs));
}
async function showRadio() {
  setContent(head1("猜你喜欢", "私人电台"));
  const data = await api("/api/radio?n=50");
  const songs = data.items || [];
  setContent(head1("猜你喜欢", `${songs.length} 首`, playAllBtns(songs)), songTable(songs));
}
async function openPlaylist(id) {
  if (!id) return;
  setContent(head1("歌单", "加载中…"));
  const data = await api(`/api/playlist?dissid=${encodeURIComponent(id)}&n=1000`);
  const songs = data.items || [];
  const dh = div("det-head");
  dh.append(img(proxyCover(data.cover), "det-art"));
  const info = div("det-info");
  info.append(div("det-eyebrow", "歌单"));
  info.append(div("det-h1", data.title || "歌单"));
  info.append(div("det-meta", `${data.nick || ""} · ${songs.length} 首`));
  if (data.desc) { const d = div("det-desc"); d.textContent = data.desc; info.append(d); }
  const ac = div("det-actions"); playAllBtns(songs).forEach(b => ac.append(b)); info.append(ac);
  dh.append(info);
  setContent(dh, songTable(songs));
}
async function showMyPlaylists() {
  setContent(head1("我的歌单", "加载中…"));
  const data = await api("/api/my/playlists");
  if (!data.bound) { setContent(head1("我的歌单"), div("empty", "请先扫码绑定 QQ 音乐账号")); return; }
  const grid = div("g4");
  (data.items || []).forEach(x => grid.append(card({ ...x, name: x.title }, "my-playlists")));
  setContent(head1("我的歌单", `账号 ${data.uin} · ${(data.items||[]).length} 个`), grid);
}
async function showFavorites() {
  setContent(head1("我的收藏", "加载中…"));
  let acct = [];
  try { const d = await api("/api/my/fav?n=500"); if (d.bound) acct = d.items || []; } catch {}
  const local = state.favs;
  const wrap = div("");
  if (acct.length) { wrap.append(head1("账号收藏", `${acct.length} 首`, playAllBtns(acct))); wrap.append(songTable(acct)); }
  wrap.append(head1("浏览器收藏", `${local.length} 首`, playAllBtns(local)));
  wrap.append(songTable(local));
  setContent(wrap);
}
function showRecent() {
  setContent(head1("最近播放", `${state.recent.length} 首`, playAllBtns(state.recent)), songTable(state.recent));
}
function showQueue() {
  const songs = state.queue;
  const clr = btn("清空队列", "pill-btn sm", () => {
    state.queue = []; state.idx = -1; audio.removeAttribute("src"); audio.load(); saveQ(); showQueue(); updateTrackUI();
  });
  const tbl = songTable(songs, state.idx);
  if (songs.length) {
    tbl.querySelectorAll(".song-row").forEach((tr, i) => {
      const rm = btn("×", "ib", () => {
        state.queue.splice(i, 1); if (i < state.idx) state.idx--; else if (i === state.idx) { audio.pause(); state.idx = Math.min(i, state.queue.length - 1); }
        saveQ(); showQueue();
      }, "移除");
      tr.querySelector(".s-acts").append(rm);
    });
  }
  setContent(head1("播放队列", `${songs.length} 首`, [clr]), tbl);
}
async function openArtist(mid) {
  if (!mid) return;
  setContent(head1("歌手", "加载中…"));
  const data = await api(`/api/artist?mid=${encodeURIComponent(mid)}&n=100`);
  const dh = div("det-head");
  dh.append(img(proxyCover(data.avatar), "det-art"));
  const info = div("det-info");
  info.append(div("det-eyebrow", "歌手"));
  info.append(div("det-h1", data.name || "歌手"));
  info.append(div("det-meta", `粉丝 ${data.fans || "—"}`));
  dh.append(info);
  const tabBar = div("chip-bar");
  let currentTab = "songs";
  const tSongs = btn("热门歌曲", "chip active", () => { currentTab="songs"; tSongs.classList.add("active"); tAlbums.classList.remove("active"); tabContent.replaceChildren(songTable(data.items||[])); });
  const tAlbums = btn("专辑", "chip", async () => {
    currentTab = "albums"; tAlbums.classList.add("active"); tSongs.classList.remove("active");
    tabContent.replaceChildren(div("empty", "加载中…"));
    try {
      const aData = await api(`/api/artist/albums?mid=${encodeURIComponent(mid)}&n=30`);
      const grid = div("g4");
      (aData.items||[]).forEach(a => {
        const c = div("card tile"); c.style.cursor="pointer";
        const art = div("card-art"); art.append(img(proxyCover(a.cover)));
        art.append(btn("▶","play-btn"));
        c.append(art); c.append(div("card-name", a.name||"")); c.append(div("card-sub", a.publish||a.type||""));
        c.addEventListener("click", () => openAlbum(a.mid));
        grid.append(c);
      });
      tabContent.replaceChildren(grid);
    } catch (e) { tabContent.replaceChildren(div("err-box", e.message)); }
  });
  tabBar.append(tSongs, tAlbums);
  const tabContent = div(""); tabContent.append(songTable(data.items||[]));
  setContent(dh, tabBar, tabContent);
}
async function openAlbum(mid) {
  if (!mid) return;
  setContent(head1("专辑", "加载中…"));
  const data = await api(`/api/album?mid=${encodeURIComponent(mid)}`);
  const songs = data.items || [];
  const dh = div("det-head");
  dh.append(img(proxyCover(data.cover), "det-art"));
  const info = div("det-info");
  info.append(div("det-eyebrow", "专辑"));
  info.append(div("det-h1", data.name || "专辑"));
  info.append(div("det-artist", data.singer || ""));
  info.append(div("det-meta", `${data.publish || ""} · ${songs.length} 首`));
  if (data.desc) { const d = div("det-desc"); d.textContent = data.desc; info.append(d); }
  const ac = div("det-actions"); playAllBtns(songs).forEach(b => ac.append(b)); info.append(ac);
  dh.append(info);
  setContent(dh, songTable(songs));
}

async function showMv() {
  setContent(head1("MV 搜索", "搜索歌手名称或歌曲名"));
  const wrap = div("");
  wrap.style.cssText = "display:flex;gap:12px;margin-bottom:20px";
  const inp = document.createElement("input");
  inp.type = "text"; inp.placeholder = "输入歌手或歌曲名…";
  inp.style.cssText = "flex:1;padding:9px 14px;background:var(--glass);border:1px solid var(--divider);border-radius:999px;color:var(--p1);font-size:14px;outline:none";
  const searchBtn = btn("搜索","pill-btn sm", async () => {
    const kw = inp.value.trim(); if (!kw) return;
    grid.replaceChildren(div("empty","加载中…"));
    const data = await api(`/api/mv/search?kw=${encodeURIComponent(kw)}&n=30&page=1`);
    grid.replaceChildren();
    (data.items||[]).forEach(x => {
      const c = div("card tile"); c.style.width="200px"; c.style.cursor="pointer";
      const art = div("card-art");
      art.style.aspectRatio = "16/9"; art.style.borderRadius = "8px";
      art.append(img(proxyCover(x.cover))); art.append(btn("▶","play-btn"));
      c.append(art);
      c.append(div("card-name", x.name||""));
      c.append(div("card-sub", x.singer||""));
      c.addEventListener("click", () => openMv(x));
      grid.append(c);
    });
    if (!data.items?.length) grid.append(div("empty","没有找到相关 MV"));
  });
  inp.addEventListener("keydown", e => { if (e.key === "Enter") searchBtn.click(); });
  wrap.append(inp, searchBtn);
  const grid = div("shelf"); grid.style.flexWrap = "wrap"; grid.style.overflow = "visible";
  setContent(head1("MV 搜索"), wrap, grid);
}

function openMv(mv) {
  const vid = mv.vid || "";
  if (!vid) { toast("没有可用的 MV 地址"); return; }
  const dh = div("det-head");
  dh.append(img(proxyCover(mv.cover), "det-art"));
  const info = div("det-info");
  info.append(div("det-eyebrow", "MV"));
  info.append(div("det-h1", mv.name||"MV"));
  info.append(div("det-artist", mv.singer||""));
  info.append(div("det-meta", `${mv.publish_date||""} · ${mv.play_count ? fmtListen(mv.play_count)+" 次播放" : ""}`));
  const ac = div("det-actions");
  ac.append(btn("▶ 腾讯视频播放", "pill-btn sm", () => window.open(`https://v.qq.com/x/cover/${vid}.html`, "_blank")));
  ac.append(btn("♪ QQ音乐网页", "circ-btn text-btn", () => window.open(`https://y.qq.com/portal/mv_detail.html?vid=${vid}`, "_blank")));
  info.append(ac);
  dh.append(info);
  const embed = div("");
  embed.style.cssText = "margin-top:20px;border-radius:12px;overflow:hidden;background:#000;border:.5px solid var(--divider)";
  embed.innerHTML = `<iframe src="https://v.qq.com/txp/iframe/player.html?vid=${vid}&auto=0" style="width:100%;aspect-ratio:16/9;border:0" allowfullscreen></iframe>`;
  setContent(dh, embed);
}

async function doSearch(kw, kind = 0) {
  kw = (kw || "").trim(); if (!kw) return;
  state.searchKw = kw; state.searchKind = kind;
  $("suggestions").classList.remove("open");
  const tabs = div("chip-bar");
  [["歌曲",0],["歌手",1],["专辑",2],["歌单",3],["MV",4]].forEach(([label, k]) => {
    const b = btn(label, "chip" + (kind === k ? " active" : ""), () => doSearch(kw, k));
    tabs.append(b);
  });
  setContent(head1(`搜索"${kw}"`, ""), tabs);
  if (kind === 4) {
    // MV 搜索
    const data4 = await api(`/api/mv/search?kw=${encodeURIComponent(kw)}&n=30&page=1`);
    const mvItems = data4.items || [];
    const grid4 = div("grid");
    mvItems.forEach(x => {
      const c = div("card tile"); c.style.cursor = "pointer";
      const art = div("card-art");
      art.append(img(x.cover || "/static/blank.svg"));
      const badge = div("listen-badge"); badge.textContent = "MV"; art.append(badge);
      c.append(art);
      c.append(div("card-name", x.name || ""));
      c.append(div("card-sub", x.singer || ""));
      c.addEventListener("click", () => openMv(x));
      grid4.append(c);
    });
    setContent(head1(`搜索"${kw}" MV`, `${mvItems.length} 个`), tabs, grid4);
    return;
  }
  const data = await api(`/api/search?kw=${encodeURIComponent(kw)}&kind=${kind}&n=40`);
  const items = data.items || [];
  if (kind === 0) {
    setContent(head1(`搜索"${kw}"`, `${items.length} 首`, playAllBtns(items)), tabs, songTable(items));
  } else {
    const grid = div("grid");
    items.forEach(x => {
      const c = card({ ...x, name: x.name || x.title }, kind === 1 ? "artist" : kind === 2 ? "album" : "square");
      grid.append(c);
    });
    setContent(head1(`搜索"${kw}"`, `${items.length} 条`), tabs, grid);
  }
}
let sugTid = null, sugToken = 0;
function scheduleSug() {
  clearTimeout(sugTid); const kw = $("searchInput").value.trim();
  if (!kw) { $("suggestions").classList.remove("open"); return; }
  sugTid = setTimeout(() => fetchSug(kw), 220);
}
async function fetchSug(kw) {
  const tok = ++sugToken;
  const data = await api(`/api/suggest?kw=${encodeURIComponent(kw)}`).catch(() => ({}));
  if (tok !== sugToken || $("searchInput").value.trim() !== kw) return;
  const box = $("suggestions"); box.replaceChildren();
  const addRow = (tag, text, fn) => {
    const r = div("suggest-row"); r.append(div("s-tag", tag), div("", text));
    r.addEventListener("click", () => { $("suggestions").classList.remove("open"); fn(); });
    box.append(r);
  };
  (data.singers || []).forEach(x => addRow("歌手", x.name, () => openArtist(x.mid)));
  (data.albums || []).forEach(x => addRow("专辑", x.name, () => openAlbum(x.mid)));
  (data.songs || []).forEach(x => addRow("歌曲", `${x.name} · ${x.singer || ""}`, () => doSearch(x.name)));
  box.classList.toggle("open", box.children.length > 0);
}

/* ───────── playback ───────── */
function saveQ() { LS.set("queue", state.queue); LS.set("idx", state.idx); }
function isFav(song) { return !!(song?.mid && state.favs.some(x => x.mid === song.mid)); }
function toggleFav(song) {
  if (!song?.mid) return;
  if (isFav(song)) state.favs = state.favs.filter(x => x.mid !== song.mid);
  else state.favs.unshift(song);
  LS.set("favs", state.favs); updateFavUI();
}
function updateFavUI() {
  const on = isFav(currentSong());
  $("favBtn").textContent = on ? "♥" : "♡";
  $("stFav").textContent = on ? "♥" : "♡";
}
function currentSong() { return state.queue[state.idx] || null; }
function updateTrackUI() {
  const s = currentSong();
  $("pTitle").textContent = s ? s.name : "未在播放";
  $("pArtist").textContent = s ? (s.singer || "") : "选择一首歌开始";
  const url = s ? coverFor(s) : "";
  $("pCover").src = url || "/static/blank.svg";
  $("stCover").src = url || "/static/blank.svg";
  $("stTitle").textContent = s ? s.name : "—";
  $("stArtist").textContent = s ? `${s.singer || ""}${s.album ? " · " + s.album : ""}` : "";
  updateFavUI();
  if (s && url) tintAura(url);
}
function tintAura(url) {
  $("stBg").style.backgroundImage = `url(${url})`;
  const i = new Image(); i.crossOrigin = "anonymous";
  i.onload = () => {
    try {
      const cv = document.createElement("canvas"); cv.width = cv.height = 16;
      const ctx = cv.getContext("2d"); ctx.drawImage(i, 0, 0, 16, 16);
      const d = ctx.getImageData(0, 0, 16, 16).data;
      let r = 0, g = 0, b = 0, n = 0;
      for (let j = 0; j < d.length; j += 4) {
        if (d[j]+d[j+1]+d[j+2] < 30) continue;
        r += d[j]; g += d[j+1]; b += d[j+2]; n++;
      }
      if (n) {
        r = r/n|0; g = g/n|0; b = b/n|0;
        $("stBg").style.background = `radial-gradient(60% 60% at 20% 25%, rgba(${r},${g},${b},.7), transparent), radial-gradient(50% 50% at 80% 75%, rgba(${r},${g},${b},.5), transparent), #1f1f1f`;
      }
    } catch {}
  };
  i.src = `/api/cover?u=${encodeURIComponent(url)}`;
}
async function playAt(idx, queue) {
  if (Array.isArray(queue)) { state.queue = queue.slice(); state.idx = idx; }
  else { state.idx = idx; }
  saveQ(); await loadTrack(true, false);
}
async function loadTrack(autoplay = true, keepPos = false) {
  const s = currentSong(); if (!s?.mid) { toast("该歌曲缺少 mid"); return; }
  const tok = ++state.loadToken;
  const pos = keepPos ? audio.currentTime : 0;
  updateTrackUI(); $("qBadge").textContent = "解析中…";
  try {
    const info = await api(`/api/resolve?mid=${encodeURIComponent(s.mid)}&media_mid=${encodeURIComponent(s.media_mid||"")}&quality=${encodeURIComponent(state.quality)}`);
    if (tok !== state.loadToken) return;
    if (!info.ok || !info.url) { $("qBadge").textContent = "不可用"; toast(info.error || "暂无播放地址"); return; }
    audio.src = `/stream?mid=${encodeURIComponent(s.mid)}&media_mid=${encodeURIComponent(s.media_mid||"")}&quality=${encodeURIComponent(info.quality)}`;
    audio.volume = state.volume; audio.load();
    $("qBadge").textContent = info.quality_name || info.quality;
    if (info.fallback) toast(`所选音质不可用，已切换为 ${info.quality_name}`);
    if (pos > 0) audio.addEventListener("loadedmetadata", () => { if (audio.duration > pos) audio.currentTime = pos; }, {once:true});
    if (autoplay) audio.play().catch(() => {});
    addRecent(s); loadLyrics(s.mid);
  } catch (e) { if (tok === state.loadToken) { $("qBadge").textContent = "失败"; toast(`播放失败：${e.message}`); } }
}
function addRecent(s) {
  state.recent = state.recent.filter(x => x.mid !== s.mid);
  state.recent.unshift(s); state.recent = state.recent.slice(0, 100);
  LS.set("recent", state.recent);
}
function togglePlay() {
  if (!currentSong()) { toast("先选歌"); return; }
  if (!audio.src) { loadTrack(true, false); return; }
  audio.paused ? audio.play().catch(() => {}) : audio.pause();
}
function nextTrack(fromEnd = false) {
  if (!state.queue.length) return;
  if (fromEnd && state.repeat === "one") { audio.currentTime = 0; audio.play(); return; }
  let n;
  if (state.shuffle && state.queue.length > 1) { do { n = Math.floor(Math.random() * state.queue.length); } while (n === state.idx); }
  else { n = state.idx + 1; if (n >= state.queue.length) { if (state.repeat === "all" || !fromEnd) n = 0; else { audio.pause(); return; } } }
  playAt(n);
}
function prevTrack() { if (audio.currentTime > 4) { audio.currentTime = 0; return; } if (state.idx > 0) playAt(state.idx - 1); else audio.currentTime = 0; }
function seek(frac) { if (audio.duration && isFinite(audio.duration)) audio.currentTime = audio.duration * frac / 1000; }
function dlSong(s) { if (!s?.mid) return; const a = document.createElement("a"); a.href = `/download?mid=${encodeURIComponent(s.mid)}&media_mid=${encodeURIComponent(s.media_mid||"")}&quality=${encodeURIComponent(state.quality)}`; a.download = ""; document.body.append(a); a.click(); a.remove(); }

/* ───────── lyrics ───────── */
async function loadLyrics(mid) {
  const tok = ++state.lyricToken; state.lyrics = []; state.lyricIdx = -1;
  $("lk").replaceChildren(mkLine("歌词加载中…", false));
  try {
    const data = await api(`/api/lyric?mid=${encodeURIComponent(mid)}`);
    if (tok !== state.lyricToken) return;
    state.lyrics = data.lines || [];
    renderLyrics();
  } catch { if (tok === state.lyricToken) $("lk").replaceChildren(mkLine("暂无歌词", false)); }
}
function mkLine(text, active) { const el = div("ll" + (active ? " on" : ""), text); return el; }
function renderLyrics() {
  $("lk").replaceChildren();
  if (!state.lyrics.length) { $("lk").append(mkLine("暂无歌词", false)); return; }
  state.lyrics.forEach((l, i) => {
    const el = mkLine(l.text, false);
    el.addEventListener("click", () => { if (audio.duration) audio.currentTime = l.time; });
    el.dataset.i = i;
    $("lk").append(el);
  });
  updateLyrics(true);
}
function updateLyrics(force = false) {
  if (!state.lyrics.length) return;
  let act = 0;
  for (let i = 0; i < state.lyrics.length; i++) {
    if (state.lyrics[i].time <= audio.currentTime + 0.12) act = i; else break;
  }
  if (!force && act === state.lyricIdx) return;
  state.lyricIdx = act;
  Array.from($("lk").children).forEach((el, i) => el.classList.toggle("on", i === act));
  const el = $("lk").children[act];
  if (el) { const off = -el.offsetTop + $("lv").clientHeight / 2 - el.offsetHeight / 2; $("lk").style.transform = `translateY(${off}px)`; }
}
function updateProgress() {
  const dur = audio.duration || 0; const pct = dur ? audio.currentTime / dur * 1000 : 0;
  $("progress").value = pct; $("stProg").value = pct;
  // fill the visual track
  const fill = $("progFill");
  if (fill) fill.style.width = (pct / 10) + "%";
  $("stEl").textContent = fmt(audio.currentTime); $("stTot").textContent = fmt(dur);
  updateLyrics();
}
function updatePlayState() {
  const t = audio.paused ? "▶" : "⏸";
  $("playBtn").textContent = t; $("stPlay").textContent = t;
}

/* ───────── stage ───────── */
function openStage() { if (!currentSong()) { toast("先播放一首歌"); return; } $("stage").classList.add("open"); $("stage").setAttribute("aria-hidden","false"); updateLyrics(true); }
function closeStage() { $("stage").classList.remove("open"); $("stage").setAttribute("aria-hidden","true"); }

/* ───────── QR login ───────── */
async function refreshCK() {
  try {
    const d = await api("/api/bind");
    $("ckInfo").textContent = d.bound ? `CK ${d.uin}` : "未绑定，扫码登录";
  } catch { $("ckInfo").textContent = "CK 读取失败"; }
}

// 生成二维码：走 qq-music-api 后端（QQ音乐App / 手机QQ / 微信 三种通道）
async function genQrCode() {
  const ch = state.qrChannel || "qqmusic";
  $("qrMsg").textContent = "生成中…"; $("qrImg").style.display = "none";
  clearInterval(state.qrTimer); clearInterval(state.qrAppTimer);
  const old = $("qrModal").querySelector(".start-poll-btn");
  if (old) old.remove();
  try {
    const data = await api(`/qr/start?channel=${encodeURIComponent(ch)}`);
    $("qrImg").src = data.png;
    $("qrImg").style.display = "block";
    const hint = { qqmusic: "QQ 音乐 App", qq: "手机 QQ", wechat: "微信" }[ch] || ch;
    $("qrMsg").textContent = `用 ${hint} 扫码，然后在手机上确认`;
    const token = data.token;
    state.qrTimer = setInterval(async () => {
      try {
        const r = await api(`/qr/poll?token=${encodeURIComponent(token)}`);
        if (r.state === "ok") {
          clearInterval(state.qrTimer);
          $("qrMsg").textContent = `✅ 登录成功，账号：${r.uin}`;
          await refreshCK();
          setTimeout(() => { closeModal("qrModal"); navigate(state.view); }, 900);
        } else if (r.state === "scanned") {
          $("qrMsg").textContent = "📱 已扫码，请在手机上点「确认」";
        } else if (r.state === "waiting") {
          // keep waiting
        } else if (["expired","error","confirmed_no_key"].includes(r.state)) {
          clearInterval(state.qrTimer);
          $("qrMsg").textContent = r.msg || r.error || `失败：${r.state}`;
        }
      } catch {}
    }, 2000);
  } catch (e) { $("qrMsg").textContent = `生成失败：${e.message}`; }
}

// 备用：粘贴 App 分享链接
async function handleAppQr() {
  const link = $("appQrInput").value.trim();
  if (!link) { toast("请粘贴 App 扫码链接"); return; }
  try {
    const data = await api(`/qr/app/start?link=${encodeURIComponent(link)}`);
    const qrcode_id = data.qrcode_id;
    $("qrMsg").textContent = "正在等待 App 确认…";
    clearInterval(state.qrAppTimer);
    state.qrAppTimer = setInterval(async () => {
      try {
        const r = await api(`/qr/app/poll?qrcode_id=${encodeURIComponent(qrcode_id)}`);
        if (r.state === "ok") {
          clearInterval(state.qrAppTimer);
          $("qrMsg").textContent = `✅ 登录成功：${r.uin}`;
          await refreshCK();
          setTimeout(() => closeModal("qrModal"), 800);
        } else if (r.state === "scanned") {
          $("qrMsg").textContent = "已扫码，请在 App 内确认…";
        } else if (r.state === "expired") {
          clearInterval(state.qrAppTimer);
          $("qrMsg").textContent = "二维码已过期";
        }
      } catch {}
    }, 2000);
  } catch (e) { $("qrMsg").textContent = `解析失败：${e.message}`; }
}

/* ───────── modal ───────── */
function openModal(id) { $(id).classList.add("open"); $(id).setAttribute("aria-hidden","false"); }
function closeModal(id) {
  $(id).classList.remove("open"); $(id).setAttribute("aria-hidden","true");
  if (id === "qrModal") { clearInterval(state.qrTimer); clearInterval(state.qrAppTimer); }
}

/* ───────── navigation ───────── */
const VIEWS = {
  discover: showDiscover, daily: showDaily, square: showSquare,
  toplists: showToplists, radio: showRadio, mv: showMv,
  "my-playlists": showMyPlaylists, favorites: showFavorites,
  recent: showRecent, queue: showQueue
};
async function navigate(name) {
  if (!VIEWS[name]) return;
  state.view = name;
  document.querySelectorAll(".nav-item[data-view], .mnav button[data-view]").forEach(el => {
    el.classList.toggle("active", el.dataset.view === name);
  });
  try { await VIEWS[name](); } catch (e) { setContent(div("err", `加载失败：${e.message}`)); }
}

/* ───────── init ───────── */
function bindEvents() {
  document.querySelectorAll("[data-view]").forEach(el => el.addEventListener("click", () => navigate(el.dataset.view)));

  // ── shelves: vertical wheel → horizontal scroll (Apple Music behaviour) ──
  // capture on window so nothing else swallows the event first
  window.addEventListener("wheel", (e) => {
    if (!e.target?.closest) return;
    const shelf = e.target.closest(".shelf");
    if (!shelf) return;
    if (Math.abs(e.deltaX) >= Math.abs(e.deltaY)) return;      // trackpad horizontal gesture
    if (shelf.scrollWidth <= shelf.clientWidth + 2) return;    // nothing to scroll
    const maxLeft = shelf.scrollWidth - shelf.clientWidth;
    const atStart = shelf.scrollLeft <= 1;
    const atEnd = shelf.scrollLeft >= maxLeft - 1;
    // only hand back to the page when pinned at the corresponding edge
    if ((e.deltaY < 0 && atStart) || (e.deltaY > 0 && atEnd)) return;
    e.preventDefault();
    e.stopPropagation();
    shelf.scrollLeft = Math.max(0, Math.min(maxLeft, shelf.scrollLeft + e.deltaY));
  }, { passive: false, capture: true });

  // ── shelves: drag to scroll ──
  document.addEventListener("pointerdown", (e) => {
    const shelf = e.target.closest?.(".shelf");
    if (!shelf || shelf.scrollWidth <= shelf.clientWidth + 2) return;
    let startX = e.clientX, startLeft = shelf.scrollLeft, moved = false;
    shelf.style.cursor = "grabbing";
    shelf.style.scrollSnapType = "none";
    const onMove = (ev) => {
      const dx = ev.clientX - startX;
      if (Math.abs(dx) > 4) moved = true;
      shelf.scrollLeft = startLeft - dx;
    };
    const onUp = () => {
      shelf.style.cursor = "";
      shelf.style.scrollSnapType = "";
      document.removeEventListener("pointermove", onMove);
      document.removeEventListener("pointerup", onUp);
      if (moved) {
        // suppress the click that follows a drag
        const stop = (ev) => { ev.stopPropagation(); ev.preventDefault(); };
        document.addEventListener("click", stop, { capture: true, once: true });
        setTimeout(() => document.removeEventListener("click", stop, true), 0);
      }
    };
    document.addEventListener("pointermove", onMove);
    document.addEventListener("pointerup", onUp);
  });
  $("playBtn").addEventListener("click", togglePlay);
  $("stPlay").addEventListener("click", togglePlay);
  $("nextBtn").addEventListener("click", () => nextTrack());
  $("stNext").addEventListener("click", () => nextTrack());
  $("prevBtn").addEventListener("click", prevTrack);
  $("stPrev").addEventListener("click", prevTrack);
  $("progress").addEventListener("input", e => seek(e.target.value));
  $("stProg").addEventListener("input", e => seek(e.target.value));
  $("pCover").addEventListener("click", openStage);
  $("stageBtn").addEventListener("click", openStage);
  $("stClose").addEventListener("click", closeStage);
  $("stQueue").addEventListener("click", () => { closeStage(); navigate("queue"); });
  $("favBtn").addEventListener("click", () => toggleFav(currentSong()));
  $("stFav").addEventListener("click", () => toggleFav(currentSong()));
  $("dlBtn").addEventListener("click", () => dlSong(currentSong()));
  $("shuffleBtn").addEventListener("click", () => {
    state.shuffle = !state.shuffle; LS.set("shuffle", state.shuffle);
    $("shuffleBtn").style.color = state.shuffle ? "var(--key)" : "";
    toast(state.shuffle ? "随机播放已开" : "已关闭随机");
  });
  $("repeatBtn").addEventListener("click", () => {
    state.repeat = state.repeat === "all" ? "one" : state.repeat === "one" ? "off" : "all";
    LS.set("repeat", state.repeat);
    $("repeatBtn").textContent = {all:"↻",one:"↻1",off:"→"}[state.repeat];
    toast({all:"列表循环",one:"单曲循环",off:"顺序播放"}[state.repeat]);
  });
  $("vol").addEventListener("input", e => { state.volume = Number(e.target.value)/100; audio.volume = state.volume; LS.set("volume", state.volume); });
  $("qualitySelect").addEventListener("change", e => { state.quality = e.target.value; LS.set("quality", state.quality); if (currentSong()) loadTrack(!audio.paused, true); });
  $("themeSelect").addEventListener("change", e => { state.theme = e.target.value; LS.set("theme", state.theme); $("stage").dataset.theme = state.theme; });
  $("searchInput").addEventListener("input", scheduleSug);
  $("searchInput").addEventListener("keydown", e => { if (e.key === "Enter") doSearch($("searchInput").value); });
  $("searchInput").addEventListener("focus", scheduleSug);
  $("searchClear").addEventListener("click", () => { $("searchInput").value = ""; $("suggestions").classList.remove("open"); });
  document.addEventListener("click", e => { if (!e.target.closest(".search-wrap")) $("suggestions").classList.remove("open"); });
  $("qrOpenBtn").addEventListener("click", () => {
    openModal("qrModal");
    // 打开时探测后端通道
    api("/api/qqapi/status").then(s => {
      if (!s.online) $("qrMsg").textContent = "登录后端离线，请检查 qqapi 服务";
      else if (s.channels?.length) {
        document.querySelectorAll(".qr-ch").forEach(b => {
          b.style.display = s.channels.includes(b.dataset.ch) ? "" : "none";
        });
      }
    }).catch(() => {});
  });
  document.querySelectorAll(".qr-ch").forEach(b => {
    b.addEventListener("click", () => {
      document.querySelectorAll(".qr-ch").forEach(x => x.classList.remove("active"));
      b.classList.add("active");
      state.qrChannel = b.dataset.ch;
      $("qrMsg").textContent = "已切换通道，点「生成二维码」";
    });
  });
  $("appQrSubmit").addEventListener("click", handleAppQr);
  $("genQrBtn").addEventListener("click", genQrCode);
  $("bindBtn").addEventListener("click", () => openModal("bindModal"));
  $("ckSave").addEventListener("click", async () => {
    try {
      const r = await fetch("/api/bind", { method:"POST", headers:{"Content-Type":"application/json"}, body: JSON.stringify({cookies: $("ckInput").value}) });
      const j = await r.json(); if (!r.ok) throw new Error(j.detail || "保存失败");
      $("bindMsg").textContent = `已保存：${j.uin}`; await refreshCK();
    } catch (e) { $("bindMsg").textContent = e.message; }
  });
  $("ckClear").addEventListener("click", async () => { await fetch("/api/bind", {method:"DELETE"}); $("bindMsg").textContent = "已解绑"; await refreshCK(); });
  document.querySelectorAll("[data-close]").forEach(el => el.addEventListener("click", () => closeModal(el.dataset.close)));
  audio.addEventListener("timeupdate", updateProgress);
  audio.addEventListener("loadedmetadata", updateProgress);
  audio.addEventListener("play", updatePlayState);
  audio.addEventListener("pause", updatePlayState);
  audio.addEventListener("ended", () => nextTrack(true));
  audio.addEventListener("error", () => { if (audio.src) toast("音频加载失败，可尝试切换音质"); });
  document.addEventListener("keydown", e => {
    if (e.code === "Space" && !["INPUT","TEXTAREA","SELECT"].includes(e.target.tagName)) { e.preventDefault(); togglePlay(); }
    if (e.key === "Escape") { closeStage(); closeModal("qrModal"); closeModal("bindModal"); }
  });
}
function init() {
  QUALS.forEach(([code, name]) => {
    const o = document.createElement("option"); o.value = code; o.textContent = name;
    $("qualitySelect").append(o);
  });
  $("qualitySelect").value = state.quality;
  audio.volume = state.volume; $("vol").value = Math.round(state.volume * 100);
  $("stage").dataset.theme = state.theme; $("themeSelect").value = state.theme;
  $("shuffleBtn").style.color = state.shuffle ? "var(--key)" : "";
  $("repeatBtn").textContent = {all:"↻",one:"↻1",off:"→"}[state.repeat];
  bindEvents(); updateTrackUI(); refreshCK();
  navigate("discover");
}
init();
