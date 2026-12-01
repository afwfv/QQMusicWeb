/* views.js —— 页面渲染层（对应 folia 的 sources/<platform>/core 各 feature 模块） */
import { api, safe } from "./transport.js";
import * as P from "./player.js";

// ───────── DOM helpers ─────────
export const $ = (id) => document.getElementById(id);
export const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null) n.textContent = text;
  return n;
};
export const btn = (text, cls, fn, title) => {
  const b = el("button", cls, text);
  if (title) b.title = title;
  if (fn) b.addEventListener("click", (e) => { e.stopPropagation(); fn(e); });
  return b;
};
export const img = (src, cls) => {
  const i = el("img", cls || "");
  i.alt = "";
  i.loading = "lazy";
  i.src = src || "/static/blank.svg";
  i.addEventListener("error", () => { i.src = "/static/blank.svg"; }, { once: true });
  return i;
};
export const fmt = (s) => {
  if (!isFinite(s) || s < 0) return "0:00";
  return `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;
};
export const fmtCount = (n) => {
  if (!n) return "";
  if (n >= 1e8) return (n / 1e8).toFixed(1) + "亿";
  if (n >= 1e4) return Math.round(n / 1e4) + "万";
  return String(n);
};
const coverOf = (s) => (s && s.album_mid
  ? `https://y.gtimg.cn/music/photo_new/T002R300x300M000${s.album_mid}.jpg` : "");

function setContent(...nodes) {
  const c = $("content");
  c.replaceChildren(...nodes);
  c.scrollTop = 0;
  document.querySelector(".main").scrollTop = 0;
}
function pageTitle(title, sub, actions = []) {
  const wrap = el("div", "page-head");
  wrap.append(el("h1", "page-h1", title));
  if (sub) wrap.append(el("div", "page-sub", sub));
  if (actions.length) {
    const row = el("div", "det-actions");
    actions.forEach((a) => row.append(a));
    wrap.append(row);
  }
  return wrap;
}
function sectionTitle(text) {
  const h = el("div", "sect-h");
  h.append(el("h2", null, text));
  return h;
}
const emptyBox = (t) => el("div", "empty", t);
const errBox = (e) => el("div", "err-box", `加载失败：${e.message || e}`);

// ───────── 卡片 ─────────
export function coverCard(item, kind) {
  const card = el("div", "card tile");
  const art = el("div", "card-art");
  const url = kind === "song" ? coverOf(item) : (item.cover || item.avatar || "");
  art.append(img(url));
  if (item.listen) {
    const b = el("div", "listen-badge", fmtCount(item.listen));
    art.append(b);
  }
  art.append(btn("▶", "card-play"));
  card.append(art);
  card.append(el("div", "card-name", item.name || item.title || ""));
  const sub = item.singer || item.nick || (item.songCount ? `${item.songCount} 首` : "")
    || (item.group || "");
  card.append(el("div", "card-sub", sub));
  card.addEventListener("click", () => {
    if (kind === "song") P.playAt(item._i, item._src);
    else if (kind === "playlist") openPlaylist(item.dissid);
    else if (kind === "album") openAlbum(item.mid);
    else if (kind === "artist") openArtist(item.mid);
    else if (kind === "mv") openMv(item);
  });
  return card;
}

// ───────── 歌曲列表 ─────────
export function songTable(list, compact = false) {
  if (!list || !list.length) return emptyBox("暂无曲目");
  const tbl = el("div", "song-tbl" + (compact ? " compact" : ""));
  list.forEach((s, i) => {
    s._i = i; s._src = list;
    const row = el("div", "song-row");
    row.append(el("div", "s-idx", String(i + 1)));
    const cell = el("button", "s-cell");
    cell.append(img(coverOf(s), "s-art"));
    const text = el("div", "s-text");
    text.append(el("div", "s-title", s.name || "未知歌曲"));
    text.append(el("div", "s-sub", s.singer || ""));
    cell.append(text);
    cell.addEventListener("click", () => P.playAt(i, list));
    row.append(cell);
    row.append(el("div", "s-album", s.album || ""));
    row.append(el("div", "s-time", fmt(s.interval)));
    const acts = el("div", "s-acts");
    acts.append(btn("▶", "ib", () => P.playAt(i, list), "播放"));
    acts.append(btn("＋", "ib", () => { P.addToQueue(s); toast(`已加入队列：${s.name}`); }, "加入队列"));
    const favBtn = btn(P.isFav(s) ? "♥" : "♡", "ib", () => {
      favBtn.textContent = P.toggleFav(s) ? "♥" : "♡";
    }, "收藏");
    acts.append(favBtn);
    row.append(acts);
    tbl.append(row);
  });
  return tbl;
}

function playAllButtons(list) {
  return [
    btn("▶ 播放全部", "pill-btn sm", () => list.length && P.playAt(0, list)),
    btn("⤨ 随机", "ghost-btn", () => {
      if (!list.length) return;
      P.setShuffle(true);
      P.playAt(Math.floor(Math.random() * list.length), list);
    }),
    btn("＋ 加入队列", "ghost-btn", () => {
      list.forEach((s) => P.addToQueue(s));
      toast(`已加入 ${list.length} 首`);
    }),
  ];
}

let toastTimer = null;
export function toast(msg) {
  const t = $("toast");
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove("show"), 2400);
}

// ───────── 首页 ─────────
export async function openHome() {
  const box = el("div", "");
  setContent(box);

  const [rec, top, fresh] = await Promise.all([
    safe(api.recommendPlaylists(1, 12), { items: [] }),
    safe(api.toplists(), { items: [] }),
    safe(api.newSongs(12), { items: [] }),
  ]);

  const featured = rec.items.slice(0, 5);
  if (featured.length) {
    // 首屏：居中大封面 + 左右虚化封面流（folia 的沉浸式构图）
    const hero = el("section", "stage-hero");
    const cf = el("div", "cf");
    const order = [2, 1, 0, 3, 4];
    order.forEach((idx, pos) => {
      const item = featured[idx];
      if (!item) return;
      const isMain = pos === 2;
      const far = pos === 0 || pos === 4;
      const node = el("div", "cf-item " + (isMain ? "main" : "side" + (far ? " far" : "")));
      node.append(img(item.cover));
      if (isMain) {
        const play = el("div", "cf-play");
        play.append(el("span", null, "▶"));
        node.append(play);
        node.addEventListener("click", () => openPlaylist(item.dissid));
        node.title = item.title;
      } else {
        node.addEventListener("click", () => openPlaylist(item.dissid));
      }
      cf.append(node);
    });
    hero.append(cf);

    const cap = el("div", "cf-caption");
    const main = featured[0];
    cap.append(el("h1", "cf-title", main.title || "推荐歌单"));
    cap.append(el("div", "cf-meta",
      `${main.nick || "编辑推荐"}${main.songCount ? " · " + main.songCount + " 首" : ""}`));
    const acts = el("div", "cf-actions");
    acts.append(btn("播放", "pill-btn sm", () => openPlaylist(main.dissid)));
    acts.append(btn("查看歌单", "ghost-btn", () => openPlaylist(main.dissid)));
    cap.append(acts);
    hero.append(cap);
    box.append(hero);
  }

  if (rec.items.length) {
    box.append(sectionTitle("推荐歌单"));
    const shelf = el("div", "shelf");
    rec.items.forEach((x) => shelf.append(coverCard(x, "playlist")));
    box.append(shelf);
  }
  if (top.items.length) {
    box.append(sectionTitle("排行榜"));
    const chips = el("div", "chip-bar");
    top.items.slice(0, 12).forEach((t) => {
      chips.append(btn(t.title, "chip", () => openTop(t.id, t.title)));
    });
    box.append(chips);
  }
  if (fresh.items.length) {
    box.append(sectionTitle("新歌速递"));
    box.append(songTable(fresh.items, true));
  }
}

export async function openDaily() {
  setContent(pageTitle("每日推荐", "需要登录态"));
  const d = await safe(api.userDaily(40), { items: [] });
  if (!d.items.length) {
    setContent(pageTitle("每日推荐"), emptyBox("登录后才有每日推荐，点左下角「扫码换号」"));
    return;
  }
  setContent(pageTitle("每日推荐", `${d.items.length} 首`, playAllButtons(d.items)),
    songTable(d.items));
}

// ───────── 搜索 ─────────
const SEARCH_TABS = [
  ["歌曲", "song"], ["歌手", "singer"], ["专辑", "album"], ["歌单", "playlist"], ["MV", "mv"],
];

export async function openSearch(keyword, type = "song") {
  const tabs = el("div", "chip-bar");
  SEARCH_TABS.forEach(([label, t]) => {
    const b = btn(label, "chip" + (t === type ? " active" : ""), () => openSearch(keyword, t));
    tabs.append(b);
  });
  setContent(pageTitle(`搜索「${keyword}」`), tabs);
  const d = await safe(api.search(keyword, type, 1, 40), { items: [] });
  const items = d.items || [];

  if (type === "song") {
    setContent(pageTitle(`搜索「${keyword}」`, `${items.length} 首`, playAllButtons(items)),
      tabs, songTable(items));
    return;
  }
  const grid = el("div", "g4");
  items.forEach((x) => {
    if (type === "singer") grid.append(coverCard(x, "artist"));
    else if (type === "album") grid.append(coverCard(x, "album"));
    else if (type === "playlist") grid.append(coverCard(x, "playlist"));
    else grid.append(coverCard({ ...x, cover: x.cover }, "mv"));
  });
  setContent(pageTitle(`搜索「${keyword}」`, `${items.length} 条`), tabs,
    items.length ? grid : emptyBox("没有结果"));
}

// ───────── 歌单 / 专辑 / 歌手 ─────────
export async function openPlaylist(dissid) {
  if (!dissid) return;
  setContent(pageTitle("歌单", "加载中…"));
  const d = await api.playlist(dissid);
  const list = d.items || [];
  const head = el("div", "det-head");
  head.append(img(d.cover, "det-art"));
  const info = el("div", "det-info");
  info.append(el("div", "det-eyebrow", "歌单"));
  info.append(el("div", "det-h1", d.title || "歌单"));
  info.append(el("div", "det-meta", `${d.nick || ""} · ${list.length} 首`));
  if (d.desc) info.append(el("div", "det-desc", d.desc));
  const acts = el("div", "det-actions");
  playAllButtons(list).forEach((b) => acts.append(b));
  info.append(acts);
  head.append(info);
  setContent(head, songTable(list));
}

export async function openAlbum(albummid) {
  if (!albummid) return;
  setContent(pageTitle("专辑", "加载中…"));
  const d = await api.album(albummid);
  const list = d.items || [];
  const head = el("div", "det-head");
  head.append(img(d.cover, "det-art"));
  const info = el("div", "det-info");
  info.append(el("div", "det-eyebrow", "专辑"));
  info.append(el("div", "det-h1", d.name || "专辑"));
  info.append(el("div", "det-artist", d.singer || ""));
  info.append(el("div", "det-meta", `${d.publish || ""} · ${list.length} 首`));
  if (d.desc) info.append(el("div", "det-desc", d.desc));
  const acts = el("div", "det-actions");
  playAllButtons(list).forEach((b) => acts.append(b));
  info.append(acts);
  head.append(info);
  setContent(head, songTable(list));
}

export async function openArtist(mid) {
  if (!mid) return;
  setContent(pageTitle("歌手", "加载中…"));
  const d = await api.artist(mid);
  const head = el("div", "det-head");
  head.append(img(d.avatar, "det-art"));
  const info = el("div", "det-info");
  info.append(el("div", "det-eyebrow", "歌手"));
  info.append(el("div", "det-h1", d.name || ""));
  if (d.fans) info.append(el("div", "det-meta", `${fmtCount(d.fans)} 粉丝`));
  if (d.desc) info.append(el("div", "det-desc", d.desc));
  head.append(info);

  const tabs = el("div", "chip-bar");
  const body = el("div", "");
  const tSongs = btn("热门歌曲", "chip active", async () => {
    tSongs.classList.add("active"); tAlbums.classList.remove("active");
    body.replaceChildren(songTable(d.items || []));
  });
  const tAlbums = btn("专辑", "chip", async () => {
    tAlbums.classList.add("active"); tSongs.classList.remove("active");
    body.replaceChildren(emptyBox("加载中…"));
    const a = await safe(api.artistAlbums(mid, 30, 1), { items: [] });
    const grid = el("div", "g4");
    a.items.forEach((x) => grid.append(coverCard(x, "album")));
    body.replaceChildren(a.items.length ? grid : emptyBox("暂无专辑"));
  });
  tabs.append(tSongs, tAlbums);
  body.append(songTable(d.items || []));
  setContent(head, tabs, body);
}

// ───────── 榜单 / 分类 ─────────
export async function openToplists() {
  setContent(pageTitle("排行榜", "加载中…"));
  const d = await api.toplists();
  const groups = {};
  d.items.forEach((t) => {
    const g = t.group || "榜单";
    (groups[g] = groups[g] || []).push(t);
  });
  const wrap = el("div", "");
  Object.entries(groups).forEach(([g, list]) => {
    wrap.append(sectionTitle(g));
    const chips = el("div", "chip-bar");
    list.forEach((t) => chips.append(btn(t.title, "chip", () => openTop(t.id, t.title))));
    wrap.append(chips);
  });
  setContent(pageTitle("排行榜", `${d.items.length} 个榜单`), wrap);
}

export async function openTop(id, title) {
  setContent(pageTitle(title || "榜单", "加载中…"));
  const d = await api.top(id, 100);
  const list = d.items || [];
  setContent(pageTitle(title || "榜单", `${list.length} 首`, playAllButtons(list)),
    songTable(list));
}

export async function openCategories() {
  setContent(pageTitle("歌单分类", "加载中…"));
  const d = await api.categories();
  const groups = {};
  d.items.forEach((c) => {
    const g = c.group || "分类";
    (groups[g] = groups[g] || []).push(c);
  });
  const wrap = el("div", "");
  Object.entries(groups).forEach(([g, list]) => {
    wrap.append(sectionTitle(g));
    const chips = el("div", "chip-bar");
    list.forEach((c) => chips.append(btn(c.name, "chip", () => openCategory(c))));
    wrap.append(chips);
  });
  setContent(pageTitle("歌单分类", `${d.items.length} 个分类`), wrap);
}

let catPage = 1;
let catCurrent = null;
export async function openCategory(cat, page = 1) {
  if (!cat) { openCategories(); return; }
  catCurrent = cat; catPage = page;
  if (page === 1) {
    const grid = el("div", "g4");
    grid.id = "catGrid";
    const more = btn("加载更多", "pill-btn sm", () => openCategory(cat, catPage + 1));
    more.id = "catMore";
    more.style.cssText = "display:block;margin:20px auto";
    setContent(pageTitle(cat.name), grid, more);
  }
  const d = await api.categoryPlaylists(cat.id, page, 30);
  const grid = $("catGrid");
  if (!grid) return;
  d.items.forEach((x) => grid.append(coverCard(x, "playlist")));
  catPage = page;
  const more = $("catMore");
  if (more) more.textContent = d.total ? `加载更多（${grid.children.length}/${d.total}）` : "加载更多";
}

// ───────── MV ─────────
export async function openMvPage(keyword = "") {
  const wrap = el("div", "");
  const bar = el("div", "");
  bar.style.cssText = "display:flex;gap:10px;margin-bottom:18px";
  const input = document.createElement("input");
  input.type = "text";
  input.placeholder = "搜索 MV：歌曲名或歌手名";
  input.value = keyword;
  input.style.cssText = "flex:1;height:36px;padding:0 14px;border:1px solid var(--border);border-radius:999px;outline:0;font-size:13.5px";
  const go = btn("搜索", "pill-btn sm", () => openMvPage(input.value.trim()));
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") go.click(); });
  bar.append(input, go);
  const grid = el("div", "g4");
  grid.id = "mvGrid";
  setContent(pageTitle("MV", "搜索后可播放"), bar, grid);
  if (!keyword) return;
  const d = await api.mvSearch(keyword, 1, 24);
  d.items.forEach((x) => grid.append(coverCard(x, "mv")));
  if (!d.items.length) grid.append(emptyBox("没有找到 MV"));
}

export async function openMv(mv) {
  setContent(pageTitle(mv.name || "MV"));
  const r = await safe(api.mvUrl(mv.vid), { ok: false });
  const head = el("div", "det-head");
  head.append(img(mv.cover, "det-art"));
  const info = el("div", "det-info");
  info.append(el("div", "det-eyebrow", "MV"));
  info.append(el("div", "det-h1", mv.name || ""));
  if (mv.singer) info.append(el("div", "det-artist", mv.singer));
  const acts = el("div", "det-actions");
  if (r.ok) {
    acts.append(btn("在新窗口播放", "pill-btn sm", () => window.open(api.stream(r.url), "_blank")));
  } else {
    acts.append(el("div", "det-meta", "该 MV 暂无可用地址"));
  }
  info.append(acts);
  head.append(info);
  const body = el("div", "");
  if (r.ok) {
    const v = document.createElement("video");
    v.src = api.stream(r.url);
    v.controls = true;
    v.style.cssText = "width:100%;max-height:60vh;border-radius:16px;background:#000;margin-top:18px";
    body.append(v);
  }
  setContent(head, body);
}

// ───────── 我的 ─────────
export async function openMyPlaylists() {
  setContent(pageTitle("我的歌单", "加载中…"));
  const st = await safe(api.userStatus(), { logged_in: false });
  if (!st.logged_in) {
    setContent(pageTitle("我的歌单"), emptyBox("还没登录，点左下角「扫码换号」"));
    return;
  }
  const d = await api.userPlaylists(60);
  const grid = el("div", "g4");
  d.items.forEach((x) => grid.append(coverCard(x, "playlist")));
  setContent(pageTitle("我的歌单", `${d.items.length} 个`), grid);
}

export async function openLiked() {
  setContent(pageTitle("我喜欢", "加载中…"));
  const st = await safe(api.userStatus(), { logged_in: false });
  const d = st.logged_in ? await safe(api.userLiked(300), { items: [] }) : { items: [] };
  if (!d.items.length) {
    setContent(pageTitle("我喜欢"), emptyBox("登录后显示账号收藏；本地收藏见侧栏「本地收藏」"));
    return;
  }
  setContent(pageTitle("我喜欢", `${d.items.length} 首`, playAllButtons(d.items)),
    songTable(d.items));
}

export function openLocalFav() {
  const list = P.state.favs;
  setContent(pageTitle("本地收藏", `${list.length} 首`, playAllButtons(list)), songTable(list));
}

export function openRecent() {
  const list = P.state.recent;
  setContent(pageTitle("最近播放", `${list.length} 首`, playAllButtons(list)), songTable(list));
}

export function openQueue() {
  const list = P.state.queue;
  const tbl = songTable(list);
  tbl.querySelectorAll(".song-row").forEach((row, i) => {
    row.querySelector(".s-acts").append(btn("×", "ib", () => {
      P.removeFromQueue(i);
      openQueue();
    }, "移除"));
  });
  const clear = btn("清空队列", "ghost-btn", () => { P.clearQueue(); openQueue(); });
  setContent(pageTitle("播放队列", `${list.length} 首`, [clear]), tbl);
}
