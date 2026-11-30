"use strict";

const $ = (id) => document.getElementById(id);
const audio = $("audio");
const store = {
  get(key, fallback) { try { const v = localStorage.getItem(key); return v === null ? fallback : JSON.parse(v); } catch { return fallback; } },
  set(key, value) { try { localStorage.setItem(key, JSON.stringify(value)); } catch {} }
};

const QUALITY = [
  ["auto", "自动（最高可用）"], ["master", "臻品母带"], ["atmos2", "臻品全景声"],
  ["atmos51", "全景声 5.1"], ["atmos71", "全景声 7.1"], ["dolby", "杜比全景声"],
  ["dts", "DTS:X"], ["aicodec", "AICodec"], ["hires", "Hi-Res"], ["flac", "FLAC 无损"], ["ogg640", "OGG 640k"],
  ["ogg320", "OGG 320k"], ["ogg192", "OGG 192k"], ["ogg96", "OGG 96k"],
  ["320", "MP3 320k"], ["128", "MP3 128k"], ["aac192", "AAC 192k"],
  ["aac96", "AAC 96k"], ["aac48", "AAC 48k"]
];

const state = {
  queue: store.get("queue", []),
  index: store.get("index", -1),
  quality: store.get("quality", "auto"),
  volume: store.get("volume", 0.8),
  repeat: store.get("repeat", "all"),
  shuffle: store.get("shuffle", false),
  theme: store.get("theme", "fume"),
  favorites: store.get("favorites", []),
  recent: store.get("recent", []),
  currentView: "discover",
  searchKind: 0,
  searchKeyword: "",
  squarePage: 0,
  loadingToken: 0,
  lyricToken: 0,
  lyrics: [],
  lyricIndex: -1,
  saveTick: 0,
  qrTimer: null,
  currentInfo: null
};

let toastTimer = null;
function toast(message) {
  const el = $("toast");
  el.textContent = message;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 2600);
}

function node(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined && text !== null) el.textContent = String(text);
  return el;
}

function button(text, className, handler, title) {
  const el = node("button", className, text);
  if (title) el.title = title;
  if (handler) el.addEventListener("click", (event) => { event.stopPropagation(); handler(event); });
  return el;
}

async function api(path) {
  const response = await fetch(path);
  if (!response.ok) {
    let message = `HTTP ${response.status}`;
    try { const data = await response.json(); message = data.detail || data.error || message; } catch {}
    throw new Error(message);
  }
  return response.json();
}

function coverUrl(song) {
  return song && song.album_mid
    ? `https://y.gtimg.cn/music/photo_new/T002R300x300M000${song.album_mid}.jpg`
    : "";
}

function image(url, className) {
  const img = node("img", className);
  img.loading = "lazy";
  img.alt = "";
  img.src = url || "/static/blank.svg";
  img.addEventListener("error", () => { img.src = "/static/blank.svg"; }, { once: true });
  return img;
}

function proxyCover(url) {
  return url ? `/api/cover?u=${encodeURIComponent(url)}` : "/static/blank.svg";
}

function timeText(seconds) {
  if (!Number.isFinite(seconds) || seconds < 0) return "0:00";
  return `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;
}

function setContent(...children) {
  const content = $("content");
  content.replaceChildren(...children);
  content.focus({ preventScroll: true });
}

function sectionTitle(text) { return node("h2", "section-title", text); }
function empty(text) { return node("div", "empty", text); }
function errorBox(error) { return node("div", "error", `加载失败：${error.message || error}`); }
function loading() { return node("div", "empty", "加载中…"); }

function pageHead(title, subtitle, actions = []) {
  const head = node("div", "page-head");
  const left = node("div");
  left.append(node("h1", "", title));
  if (subtitle) left.append(node("p", "", subtitle));
  head.append(left);
  if (actions.length) {
    const right = node("div", "page-actions");
    actions.forEach((a) => right.append(a));
    head.append(right);
  }
  return head;
}

function coverCard(data, kind) {
  const isTile = ["daily", "my-playlists", "recommend", "radio", "square", "album-search"].includes(kind);
  const card = node("div", `card${isTile ? " tile" : ""}`);
  card.setAttribute("role", "button");
  card.tabIndex = 0;
  const art = node("div", "cover-art");
  let url = "";
  if (kind === "song" || kind === "daily" || kind === "radio") url = coverUrl(data);
  else url = proxyCover(data.cover || data.pic || data.avatar || "");
  art.append(image(url));
  art.append(button("▶", "play-hover"));
  card.append(art);
  card.append(node("div", "card-name", data.name || data.title || ""));
  const subtitle = data.singer || data.nick || (data.songCount ? `${data.songCount} 首` : "");
  card.append(node("div", "card-sub", subtitle));
  card.addEventListener("click", () => {
    if (kind === "song" || kind === "daily" || kind === "radio") {
      playAt(data._listIndex, data._sourceList);
    } else if (kind === "my-playlists" || kind === "recommend" || kind === "square") {
      openPlaylist(data.dissid);
    } else if (kind === "album-search") {
      openAlbum(data.mid);
    } else if (kind === "artist") {
      openArtist(data.mid);
    } else if (kind === "playlist-search") {
      openPlaylist(data.dissid);
    }
  });
  return card;
}

function songTable(songs, options = {}) {
  if (!songs.length) return empty("这里还没有歌曲");
  const table = node("div", "song-table");
  songs.forEach((song, index) => {
    const row = node("div", "song-row");
    row.dataset.mid = song.mid || "";
    row.append(node("div", "song-index", index + 1));
    const main = node("button", "song-main");
    main.style.border = "0";
    main.style.background = "transparent";
    main.style.color = "inherit";
    main.style.textAlign = "left";
    main.style.padding = "0";
    main.append(image(coverUrl(song)));
    const text = node("span", "");
    text.style.minWidth = "0";
    text.append(node("div", "song-title", song.name || "未知歌曲"));
    text.append(node("div", "song-sub", song.singer || ""));
    main.append(text);
    main.addEventListener("click", () => playAt(index, songs));
    row.append(main);
    row.append(node("div", "song-album", song.album || ""));
    row.append(node("div", "song-time", timeText(song.interval || 0)));
    const actions = node("div", "song-actions");
    actions.append(button("▶", "icon-button", () => playAt(index, songs), "播放"));
    actions.append(button("＋", "icon-button queue-add", () => addToQueue(song), "加入队列"));
    actions.append(button(isFavorite(song) ? "♥" : "♡", "icon-button", () => {
      toggleFavorite(song);
      if (state.currentView === "favorites") showFavorites();
      else row.querySelectorAll(".song-actions .icon-button")[2].textContent = isFavorite(song) ? "♥" : "♡";
    }, "收藏"));
    actions.append(button("⇩", "icon-button", () => downloadSong(song), "下载"));
    row.append(actions);
    table.append(row);
  });
  return table;
}

function playAllActions(songs) {
  return [
    button("▶ 播放全部", "action", () => { if (songs.length) playAt(0, songs); }),
    button("⤨ 随机播放", "action", () => {
      if (!songs.length) return;
      state.queue = songs.slice();
      state.shuffle = true;
      store.set("shuffle", true);
      playAt(Math.floor(Math.random() * songs.length), state.queue);
    }),
    button("＋ 加入队列", "action", () => {
      state.queue.push(...songs);
      saveQueue();
      toast(`已加入 ${songs.length} 首`);
    })
  ];
}

// ---------------- 发现页 ----------------
async function showDiscover() {
  setContent(pageHead(greeting() + "，听点什么", "推荐、榜单、每日私享和你的歌单"), loading());
  const grid = node("div", "home-grid");
  const left = node("div");
  const right = node("aside");
  grid.append(left, right);
  setContent(pageHead(greeting() + "，听点什么", "点封面播放，点底栏封面进入沉浸歌词页"), grid);
  const [daily, mine, recommend, toplists, radio, newest] = await Promise.allSettled([
    api("/api/daily?n=20"), api("/api/my/playlists"), api("/api/recommend/playlists?n=12"),
    api("/api/toplists"), api("/api/radio?n=12"), api("/api/top?topId=27&n=12")
  ]);
  function rowFor(target, title, promise, kind, mapper) {
    if (promise.status !== "fulfilled") return;
    const list = (promise.value.items || []).map(mapper).filter(Boolean);
    if (!list.length) return;
    target.append(sectionTitle(title));
    const row = node("div", "horizontal");
    list.forEach((item, i) => {
      item._listIndex = i;
      item._sourceList = list;
      row.append(coverCard(item, kind));
    });
    target.append(row);
  }
  rowFor(left, "每日推荐", daily, "daily", (x) => x);
  rowFor(left, "我的歌单", mine, "my-playlists", (x) => ({ ...x, name: x.title }));
  rowFor(left, "推荐歌单", recommend, "recommend", (x) => ({ ...x, name: x.title }));
  if (toplists.status === "fulfilled") {
    left.append(sectionTitle("排行榜"));
    const chips = node("div", "rank-chips");
    (toplists.value.items || []).slice(0, 12).forEach((x) => chips.append(button(x.title, "rank-chip", () => openTop(x.topId, x.title))));
    left.append(chips);
  }
  rowFor(left, "猜你喜欢", radio, "radio", (x) => x);
  if (newest.status === "fulfilled") {
    right.append(sectionTitle("新歌速递"));
    const latest = songTable(newest.value.items || []);
    latest.classList.add("compact");
    right.append(latest);
  }
}

function greeting() {
  const hour = new Date().getHours();
  return hour < 6 ? "凌晨好" : hour < 11 ? "早上好" : hour < 14 ? "中午好" : hour < 18 ? "下午好" : "晚上好";
}

async function showDaily() {
  setContent(pageHead("每日推荐", "根据当前账号推荐，每天更新"), loading());
  const data = await api("/api/daily?n=50");
  const songs = data.items || [];
  setContent(pageHead("每日推荐", `${songs.length} 首`, playAllActions(songs)), songTable(songs));
}

async function showSquare(reset = true) {
  if (reset) state.squarePage = 0;
  if (reset) setContent(pageHead("歌单广场", "官方分类歌单，支持继续加载"), loading());
  const data = await api(`/api/square?page=${state.squarePage}&n=30&sort=5`);
  const items = data.items || [];
  if (reset) {
    const grid = node("div", "grid");
    items.forEach((x) => grid.append(coverCard({ ...x, name: x.title }, "square")));
    const more = button("加载更多", "action", () => showSquare(false));
    more.style.display = "block";
    more.style.margin = "24px auto";
    setContent(pageHead("歌单广场", `共 ${data.sum || "—"} 个歌单`), grid, more);
  } else {
    const grid = $("content").querySelector(".grid");
    if (grid) items.forEach((x) => grid.append(coverCard({ ...x, name: x.title }, "square")));
  }
  state.squarePage += 1;
}

async function showToplists() {
  setContent(pageHead("排行榜", "QQ 音乐官方榜单"), loading());
  const data = await api("/api/toplists");
  const wrap = node("div", "rank-chips");
  (data.items || []).forEach((x) => wrap.append(button(x.title, "rank-chip", () => openTop(x.topId, x.title))));
  setContent(pageHead("排行榜", `${(data.items || []).length} 个榜单`), wrap);
}

async function openTop(id, title) {
  setContent(pageHead(title || "榜单", "官方排行"), loading());
  const data = await api(`/api/top?topId=${encodeURIComponent(id)}&n=100`);
  const songs = data.items || [];
  setContent(pageHead(title || "榜单", `${songs.length} 首`, playAllActions(songs)), songTable(songs));
}

async function showRadio() {
  setContent(pageHead("猜你喜欢", "私人电台"), loading());
  const data = await api("/api/radio?n=50");
  const songs = data.items || [];
  setContent(pageHead("猜你喜欢", `${songs.length} 首`, playAllActions(songs)), songTable(songs));
}

async function openPlaylist(id) {
  if (!id) return;
  setContent(pageHead("歌单", "正在加载完整曲目"), loading());
  const data = await api(`/api/playlist?dissid=${encodeURIComponent(id)}&n=1000`);
  const songs = data.items || [];
  const head = node("div", "detail-head");
  head.append(image(proxyCover(data.cover), "detail-cover"));
  const info = node("div");
  info.append(node("h1", "", data.title || "歌单"));
  info.append(node("div", "detail-meta", `${data.nick || ""} · ${songs.length} 首`));
  if (data.desc) info.append(node("div", "detail-desc", data.desc));
  head.append(info);
  setContent(head, node("div", "page-actions", ""), songTable(songs));
  const actions = node("div", "page-actions");
  playAllActions(songs).forEach((a) => actions.append(a));
  head.append(actions);
}

async function showMyPlaylists() {
  setContent(pageHead("我的歌单", "读取已绑定 QQ 音乐账号"), loading());
  const data = await api("/api/my/playlists");
  if (!data.bound) {
    setContent(pageHead("我的歌单"), empty("还没有绑定 CK，请点击左侧「扫码换号」。"));
    return;
  }
  const grid = node("div", "grid");
  (data.items || []).forEach((x) => grid.append(coverCard({ ...x, name: x.title }, "my-playlists")));
  setContent(pageHead("我的歌单", `账号 ${data.uin} · ${(data.items || []).length} 个`), grid);
}

async function showFavorites() {
  setContent(pageHead("我的收藏", "优先显示账号收藏，同时保留浏览器收藏"), loading());
  let accountSongs = [];
  try {
    const data = await api("/api/my/fav?n=500");
    if (data.bound) accountSongs = data.items || [];
  } catch {}
  const local = state.favorites;
  const sections = [];
  if (accountSongs.length) {
    sections.push(pageHead("账号收藏", `${accountSongs.length} 首`, playAllActions(accountSongs)), songTable(accountSongs));
  }
  sections.push(pageHead("浏览器收藏", `${local.length} 首`, playAllActions(local)), songTable(local));
  setContent(...sections);
}

function showRecent() {
  const songs = state.recent;
  setContent(pageHead("最近播放", "仅保存在当前浏览器", playAllActions(songs)), songTable(songs));
}

function showQueue() {
  const songs = state.queue;
  const clear = button("清空队列", "action", () => {
    state.queue = [];
    state.index = -1;
    audio.removeAttribute("src");
    audio.load();
    saveQueue();
    showQueue();
    updateTrackUI();
  });
  const table = songTable(songs);
  if (songs.length) {
    const rows = table.querySelectorAll(".song-row");
    rows.forEach((row, i) => {
      const remove = button("×", "icon-button", () => {
        state.queue.splice(i, 1);
        if (i < state.index) state.index -= 1;
        else if (i === state.index) { audio.pause(); state.index = Math.min(i, state.queue.length - 1); }
        saveQueue();
        showQueue();
      }, "从队列移除");
      row.querySelector(".song-actions").append(remove);
    });
  }
  setContent(pageHead("播放队列", `${songs.length} 首`, [clear]), table);
}

async function openArtist(mid) {
  if (!mid) return;
  setContent(pageHead("歌手", "热门歌曲"), loading());
  const data = await api(`/api/artist?mid=${encodeURIComponent(mid)}&n=100`);
  const head = node("div", "detail-head");
  head.append(image(proxyCover(data.avatar), "detail-cover"));
  const info = node("div");
  info.append(node("h1", "", data.name || "歌手"));
  info.append(node("div", "detail-meta", `粉丝 ${data.fans || "—"} · 热门 ${(data.items || []).length} 首`));
  head.append(info);
  setContent(head, songTable(data.items || []));
}

async function openAlbum(mid) {
  if (!mid) return;
  setContent(pageHead("专辑", "专辑详情"), loading());
  const data = await api(`/api/album?mid=${encodeURIComponent(mid)}`);
  const songs = data.items || [];
  const head = node("div", "detail-head");
  head.append(image(proxyCover(data.cover), "detail-cover"));
  const info = node("div");
  info.append(node("h1", "", data.name || "专辑"));
  info.append(node("div", "detail-meta", `${data.singer || ""}\n${data.publish || ""} ${data.company ? "· " + data.company : ""} · ${songs.length} 首`));
  if (data.desc) info.append(node("div", "detail-desc", data.desc));
  head.append(info);
  const actions = node("div", "page-actions");
  playAllActions(songs).forEach((a) => actions.append(a));
  head.append(actions);
  setContent(head, songTable(songs));
}

// ---------------- 搜索与联想 ----------------
async function doSearch(keyword, kind = 0) {
  keyword = (keyword || "").trim();
  if (!keyword) return;
  clearTimeout(suggestTimer);
  suggestToken += 1;
  $("suggestions").classList.remove("open");
  state.searchKeyword = keyword;
  state.searchKind = kind;
  $("suggestions").classList.remove("open");
  const tabs = node("div", "rank-chips");
  [["歌曲", 0], ["歌手", 1], ["专辑", 2], ["歌单", 3]].forEach(([name, value]) => {
    const tab = button(name, `rank-chip${kind === value ? " active" : ""}`, () => doSearch(keyword, value));
    if (kind === value) tab.style.background = "#ffffff1a";
    tabs.append(tab);
  });
  setContent(pageHead(`搜索「${keyword}」`, "支持歌曲、歌手、专辑、歌单"), tabs, loading());
  const data = await api(`/api/search?kw=${encodeURIComponent(keyword)}&kind=${kind}&n=40`);
  const items = data.items || [];
  if (kind === 0) {
    setContent(pageHead(`搜索「${keyword}」`, `${items.length} 首歌曲`, playAllActions(items)), tabs, songTable(items));
  } else {
    const grid = node("div", "grid");
    items.forEach((x) => {
      const cardKind = kind === 1 ? "artist" : kind === 2 ? "album-search" : "playlist-search";
      grid.append(coverCard({ ...x, name: x.name || x.title }, cardKind));
    });
    setContent(pageHead(`搜索「${keyword}」`, `${items.length} 条结果`), tabs, grid);
  }
}

let suggestTimer = null;
let suggestToken = 0;
function scheduleSuggest() {
  clearTimeout(suggestTimer);
  const kw = $("searchInput").value.trim();
  if (!kw) { $("suggestions").classList.remove("open"); return; }
  suggestTimer = setTimeout(() => loadSuggestions(kw), 250);
}

async function loadSuggestions(kw) {
  const token = ++suggestToken;
  try {
    const data = await api(`/api/suggest?kw=${encodeURIComponent(kw)}`);
    if (token !== suggestToken || $("searchInput").value.trim() !== kw) return;
    const box = $("suggestions");
    box.replaceChildren();
    (data.singers || []).forEach((x) => box.append(suggestItem("歌手", x.name, () => openArtist(x.mid))));
    (data.albums || []).forEach((x) => box.append(suggestItem("专辑", x.name, () => openAlbum(x.mid))));
    (data.songs || []).forEach((x) => box.append(suggestItem("歌曲", `${x.name} · ${x.singer || ""}`, () => doSearch(x.name, 0))));
    box.classList.toggle("open", box.children.length > 0);
  } catch {}
}

function suggestItem(tag, text, handler) {
  const el = button("", "suggest-item", handler);
  el.append(node("span", "suggest-tag", tag), node("span", "", text));
  return el;
}

// ---------------- 播放 ----------------
function saveQueue() {
  store.set("queue", state.queue);
  store.set("index", state.index);
}

function addToQueue(song) {
  state.queue.push(song);
  saveQueue();
  toast(`已加入队列：${song.name}`);
}

function isFavorite(song) {
  return !!(song && song.mid && state.favorites.some((x) => x.mid === song.mid));
}

function toggleFavorite(song) {
  if (!song || !song.mid) return;
  if (isFavorite(song)) state.favorites = state.favorites.filter((x) => x.mid !== song.mid);
  else state.favorites.unshift(song);
  store.set("favorites", state.favorites);
  updateFavoriteUI();
}

function updateFavoriteUI() {
  const current = state.queue[state.index];
  const on = isFavorite(current);
  $("favoriteButton").textContent = on ? "♥" : "♡";
  $("stageFavorite").textContent = on ? "♥" : "♡";
  $("stageFavorite").style.color = on ? "#ff7188" : "";
}

function currentSong() { return state.queue[state.index] || null; }

function updateTrackUI() {
  const song = currentSong();
  $("trackName").textContent = song ? song.name : "未在播放";
  $("trackArtist").textContent = song ? song.singer : "选择一首歌开始";
  const url = song ? coverUrl(song) : "";
  $("playerCover").src = url || "/static/blank.svg";
  $("stageCover").src = url || "/static/blank.svg";
  $("stageTitle").textContent = song ? song.name : "—";
  $("stageArtist").textContent = song ? `${song.singer || ""}${song.album ? " · " + song.album : ""}` : "";
  updateFavoriteUI();
  if (song) tintBackground(url);
}

function tintBackground(url) {
  if (!url) return;
  $("stageBackground").style.backgroundImage = `url(${url})`;
  const img = new Image();
  img.crossOrigin = "anonymous";
  img.onload = () => {
    try {
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = 16;
      const ctx = canvas.getContext("2d");
      ctx.drawImage(img, 0, 0, 16, 16);
      const data = ctx.getImageData(0, 0, 16, 16).data;
      let r = 0, g = 0, b = 0, n = 0;
      for (let i = 0; i < data.length; i += 4) {
        if (data[i] + data[i + 1] + data[i + 2] < 40) continue;
        r += data[i]; g += data[i + 1]; b += data[i + 2]; n++;
      }
      if (n) {
        r = Math.round(r / n); g = Math.round(g / n); b = Math.round(b / n);
        $("aura").style.background = `radial-gradient(60% 65% at 25% 15%, rgba(${r},${g},${b},.7), transparent), radial-gradient(50% 60% at 80% 80%, rgba(${r},${g},${b},.45), transparent), #11151f`;
      }
    } catch {}
  };
  img.src = `/api/cover?u=${encodeURIComponent(url)}`;
}

async function playAt(index, queue) {
  if (Array.isArray(queue)) {
    state.queue = queue.slice();
    state.index = index;
  } else {
    state.index = index;
  }
  if (!currentSong()) return;
  saveQueue();
  await loadTrack(true, false);
}

async function loadTrack(autoplay = true, preservePosition = false) {
  const song = currentSong();
  if (!song || !song.mid) { toast("这首歌曲缺少 mid，无法播放"); return; }
  const token = ++state.loadingToken;
  const resumeAt = preservePosition ? audio.currentTime : 0;
  updateTrackUI();
  $("qualityBadge").textContent = "解析中";
  try {
    const info = await api(`/api/resolve?mid=${encodeURIComponent(song.mid)}&media_mid=${encodeURIComponent(song.media_mid || "")}&quality=${encodeURIComponent(state.quality)}`);
    if (token !== state.loadingToken) return;
    state.currentInfo = info;
    if (!info.ok || !info.url) {
      $("qualityBadge").textContent = "不可用";
      toast(info.error || "该歌曲暂无可用播放地址");
      return;
    }
    audio.src = `/stream?mid=${encodeURIComponent(song.mid)}&media_mid=${encodeURIComponent(song.media_mid || "")}&quality=${encodeURIComponent(info.quality)}`;
    audio.volume = state.volume;
    audio.load();
    $("qualityBadge").textContent = info.quality_name || info.quality;
    $("qualityBadge").title = info.filename || "";
    if (info.fallback) toast(`所选音质不可用，已切换为 ${info.quality_name}`);
    const onMetadata = () => {
      if (resumeAt > 0 && audio.duration > resumeAt) audio.currentTime = resumeAt;
    };
    audio.addEventListener("loadedmetadata", onMetadata, { once: true });
    if (autoplay) {
      try { await audio.play(); } catch { toast("浏览器需要点击一次播放按钮才能出声"); }
    }
    rememberRecent(song);
    loadLyrics(song.mid);
  } catch (error) {
    if (token === state.loadingToken) {
      $("qualityBadge").textContent = "失败";
      toast(`播放失败：${error.message}`);
    }
  }
}

function rememberRecent(song) {
  state.recent = state.recent.filter((x) => x.mid !== song.mid);
  state.recent.unshift(song);
  state.recent = state.recent.slice(0, 100);
  store.set("recent", state.recent);
}

function togglePlay() {
  if (!currentSong()) { toast("先选择一首歌曲"); return; }
  if (!audio.src) { loadTrack(true, false); return; }
  if (audio.paused) audio.play().catch((e) => toast(e.message));
  else audio.pause();
}

function nextTrack(fromEnded = false) {
  if (!state.queue.length) return;
  if (fromEnded && state.repeat === "one") { audio.currentTime = 0; audio.play(); return; }
  let next;
  if (state.shuffle && state.queue.length > 1) {
    do { next = Math.floor(Math.random() * state.queue.length); } while (next === state.index);
  } else {
    next = state.index + 1;
    if (next >= state.queue.length) {
      if (state.repeat === "all" || !fromEnded) next = 0;
      else { audio.pause(); return; }
    }
  }
  playAt(next);
}

function prevTrack() {
  if (audio.currentTime > 4) { audio.currentTime = 0; return; }
  if (state.index > 0) playAt(state.index - 1);
  else audio.currentTime = 0;
}

function seekFraction(fraction) {
  if (audio.duration && Number.isFinite(audio.duration)) audio.currentTime = audio.duration * fraction / 1000;
}

function downloadSong(song) {
  if (!song || !song.mid) return;
  const link = document.createElement("a");
  link.href = `/download?mid=${encodeURIComponent(song.mid)}&media_mid=${encodeURIComponent(song.media_mid || "")}&quality=${encodeURIComponent(state.quality)}`;
  link.download = "";
  document.body.append(link);
  link.click();
  link.remove();
}

// ---------------- 歌词 ----------------
async function loadLyrics(mid) {
  const token = ++state.lyricToken;
  state.lyrics = [];
  state.lyricIndex = -1;
  $("lyrics").replaceChildren(node("div", "lyric-line", "歌词加载中…"));
  try {
    const data = await api(`/api/lyric?mid=${encodeURIComponent(mid)}`);
    if (token !== state.lyricToken) return;
    state.lyrics = data.lines || [];
    renderLyrics();
  } catch {
    if (token === state.lyricToken) $("lyrics").replaceChildren(node("div", "lyric-line", "暂无歌词"));
  }
}

function renderLyrics() {
  const box = $("lyrics");
  box.replaceChildren();
  if (!state.lyrics.length) { box.append(node("div", "lyric-line", "暂无歌词")); return; }
  state.lyrics.forEach((line, i) => {
    const el = node("div", "lyric-line", line.text);
    el.addEventListener("click", () => { if (audio.duration) audio.currentTime = line.time; });
    el.dataset.index = i;
    box.append(el);
  });
  updateLyrics(true);
}

function updateLyrics(force = false) {
  if (!state.lyrics.length) return;
  let active = 0;
  for (let i = 0; i < state.lyrics.length; i++) {
    if (state.lyrics[i].time <= audio.currentTime + 0.15) active = i;
    else break;
  }
  if (!force && active === state.lyricIndex) return;
  state.lyricIndex = active;
  const children = $("lyrics").children;
  Array.from(children).forEach((el, i) => el.classList.toggle("active", i === active));
  const el = children[active];
  if (el) {
    const offset = -el.offsetTop + $("lyricsViewport").clientHeight / 2 - el.offsetHeight / 2;
    $("lyrics").style.transform = `translateY(${offset}px)`;
  }
}

function updateProgress() {
  const duration = audio.duration || 0;
  const pct = duration ? audio.currentTime / duration * 1000 : 0;
  $("progress").value = pct;
  $("stageProgress").value = pct;
  $("elapsed").textContent = timeText(audio.currentTime);
  $("duration").textContent = timeText(duration);
  $("stageElapsed").textContent = timeText(audio.currentTime);
  $("stageDuration").textContent = timeText(duration);
  updateLyrics();
  const now = Date.now();
  if (now - state.saveTick > 3000 && currentSong()) {
    state.saveTick = now;
    store.set("position", { mid: currentSong().mid, time: audio.currentTime });
  }
}

function updatePlayState() {
  const text = audio.paused ? "▶" : "⏸";
  $("playButton").textContent = text;
  $("stagePlay").textContent = text;
}

function openStage() {
  if (!currentSong()) { toast("先播放一首歌曲"); return; }
  $("stage").classList.add("open");
  $("stage").setAttribute("aria-hidden", "false");
  updateLyrics(true);
}

function closeStage() {
  $("stage").classList.remove("open");
  $("stage").setAttribute("aria-hidden", "true");
}

// ---------------- 扫码与 CK ----------------
async function refreshAccount() {
  try {
    const data = await api("/api/bind");
    $("accountInfo").textContent = data.bound ? `CK ${data.uin}` : "未绑定 CK，请扫码";
  } catch { $("accountInfo").textContent = "CK 状态读取失败"; }
}

async function openQR() {
  const modal = $("qrModal");
  modal.classList.add("open");
  modal.setAttribute("aria-hidden", "false");
  clearInterval(state.qrTimer);
  $("qrMessage").textContent = "正在获取二维码…";
  try {
    const data = await api("/qr/start");
    $("qrImage").src = data.png;
    $("qrMessage").textContent = "请用手机 QQ 扫码并确认";
    state.qrTimer = setInterval(async () => {
      try {
        const result = await api(`/qr/poll?token=${encodeURIComponent(data.token)}`);
        if (result.state === "ok") {
          clearInterval(state.qrTimer);
          $("qrMessage").textContent = `登录成功：${result.uin}`;
          await refreshAccount();
          setTimeout(() => location.reload(), 700);
        } else if (result.state === "scanned" || result.code === "67") {
          $("qrMessage").textContent = "已扫码，请在手机上确认";
        } else if (["expired", "login_failed", "scanned_no_token"].includes(result.state)) {
          clearInterval(state.qrTimer);
          $("qrMessage").textContent = result.msg || result.error || `失败：${result.code || result.state}`;
        }
      } catch (error) { $("qrMessage").textContent = error.message; }
    }, 2200);
  } catch (error) { $("qrMessage").textContent = `获取二维码失败：${error.message}`; }
}

function closeModal(id) {
  $(id).classList.remove("open");
  $(id).setAttribute("aria-hidden", "true");
  if (id === "qrModal") clearInterval(state.qrTimer);
}

function openBind() {
  $("bindModal").classList.add("open");
  $("bindModal").setAttribute("aria-hidden", "false");
  refreshAccount();
}

// ---------------- 导航与初始化 ----------------
const views = {
  discover: showDiscover,
  daily: showDaily,
  square: showSquare,
  toplists: showToplists,
  radio: showRadio,
  "my-playlists": showMyPlaylists,
  favorites: showFavorites,
  recent: showRecent,
  queue: showQueue
};

async function navigate(name) {
  const fn = views[name];
  if (!fn) return;
  state.currentView = name;
  document.querySelectorAll(".nav-item").forEach((el) => el.classList.toggle("active", el.dataset.view === name));
  try { await fn(); } catch (error) { setContent(pageHead("出错了"), errorBox(error)); }
}

function bindEvents() {
  document.querySelectorAll(".nav-item[data-view]").forEach((el) => el.addEventListener("click", () => navigate(el.dataset.view)));
  document.querySelectorAll(".mobile-nav [data-view]").forEach((el) => el.addEventListener("click", () => navigate(el.dataset.view)));
  $("playButton").addEventListener("click", togglePlay);
  $("stagePlay").addEventListener("click", togglePlay);
  $("nextButton").addEventListener("click", () => nextTrack());
  $("stageNext").addEventListener("click", () => nextTrack());
  $("prevButton").addEventListener("click", prevTrack);
  $("stagePrev").addEventListener("click", prevTrack);
  $("progress").addEventListener("input", (e) => seekFraction(e.target.value));
  $("stageProgress").addEventListener("input", (e) => seekFraction(e.target.value));
  $("nowPlaying").addEventListener("click", openStage);
  $("stageButton").addEventListener("click", openStage);
  $("stageClose").addEventListener("click", closeStage);
  $("stageQueue").addEventListener("click", () => { closeStage(); navigate("queue"); });
  $("favoriteButton").addEventListener("click", () => toggleFavorite(currentSong()));
  $("stageFavorite").addEventListener("click", () => toggleFavorite(currentSong()));
  $("downloadButton").addEventListener("click", () => downloadSong(currentSong()));
  $("repeatButton").addEventListener("click", () => {
    state.repeat = state.repeat === "all" ? "one" : state.repeat === "one" ? "off" : "all";
    store.set("repeat", state.repeat);
    $("repeatButton").textContent = state.repeat === "one" ? "↻1" : state.repeat === "off" ? "→" : "↻";
    toast({ all: "列表循环", one: "单曲循环", off: "顺序播放" }[state.repeat]);
  });
  $("shuffleButton").addEventListener("click", () => {
    state.shuffle = !state.shuffle;
    store.set("shuffle", state.shuffle);
    $("shuffleButton").style.color = state.shuffle ? "var(--accent2)" : "";
    toast(state.shuffle ? "随机播放已开" : "随机播放已关");
  });
  $("volume").addEventListener("input", (e) => {
    state.volume = Number(e.target.value) / 100;
    audio.volume = state.volume;
    store.set("volume", state.volume);
  });
  $("qualitySelect").addEventListener("change", (e) => {
    state.quality = e.target.value;
    store.set("quality", state.quality);
    if (currentSong()) loadTrack(!audio.paused, true);
  });
  $("themeSelect").addEventListener("change", (e) => {
    state.theme = e.target.value;
    store.set("theme", state.theme);
    $("stage").dataset.theme = state.theme;
  });
  $("searchInput").addEventListener("input", scheduleSuggest);
  $("searchInput").addEventListener("keydown", (e) => { if (e.key === "Enter") doSearch(e.target.value, 0); });
  $("searchInput").addEventListener("focus", scheduleSuggest);
  $("searchClear").addEventListener("click", () => { $("searchInput").value = ""; $("suggestions").classList.remove("open"); });
  document.addEventListener("click", (e) => { if (!e.target.closest(".search-wrap")) $("suggestions").classList.remove("open"); });
  $("qrButton").addEventListener("click", openQR);
  $("qrRefresh").addEventListener("click", openQR);
  $("bindButton").addEventListener("click", openBind);
  $("saveCookie").addEventListener("click", async () => {
    try {
      const result = await fetch("/api/bind", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cookies: $("cookieInput").value })
      }).then(async (r) => { const j = await r.json(); if (!r.ok) throw new Error(j.detail || "保存失败"); return j; });
      $("bindMessage").textContent = `已保存：${result.uin}`;
      await refreshAccount();
    } catch (error) { $("bindMessage").textContent = error.message; }
  });
  $("clearCookie").addEventListener("click", async () => {
    await fetch("/api/bind", { method: "DELETE" });
    $("bindMessage").textContent = "已解绑";
    await refreshAccount();
  });
  document.querySelectorAll("[data-close]").forEach((el) => el.addEventListener("click", () => closeModal(el.dataset.close)));
  document.addEventListener("keydown", (e) => {
    if (e.code === "Space" && !["INPUT", "TEXTAREA", "SELECT"].includes(e.target.tagName)) { e.preventDefault(); togglePlay(); }
    if (e.key === "Escape") { closeStage(); closeModal("qrModal"); closeModal("bindModal"); }
  });
  audio.addEventListener("timeupdate", updateProgress);
  audio.addEventListener("loadedmetadata", updateProgress);
  audio.addEventListener("play", updatePlayState);
  audio.addEventListener("pause", updatePlayState);
  audio.addEventListener("ended", () => nextTrack(true));
  audio.addEventListener("error", () => { if (audio.src) toast("音频加载失败，可切换音质后重试"); });
}

function init() {
  QUALITY.forEach(([code, name]) => {
    const option = node("option", "", name);
    option.value = code;
    $("qualitySelect").append(option);
  });
  $("qualitySelect").value = state.quality;
  audio.volume = state.volume;
  $("volume").value = Math.round(state.volume * 100);
  $("stage").dataset.theme = state.theme;
  $("themeSelect").value = state.theme;
  $("shuffleButton").style.color = state.shuffle ? "var(--accent2)" : "";
  $("repeatButton").textContent = state.repeat === "one" ? "↻1" : state.repeat === "off" ? "→" : "↻";
  bindEvents();
  updateTrackUI();
  refreshAccount();
  navigate("discover");
}

init();
