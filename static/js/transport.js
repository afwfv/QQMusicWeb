/* transport.js —— 唯一负责和后端说话的层（对应 folia 的 core/qqTransport） */
const BASE = "";

async function req(path, params) {
  const url = new URL(BASE + path, location.origin);
  if (params) {
    Object.entries(params).forEach(([k, v]) => {
      if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, v);
    });
  }
  const r = await fetch(url.toString());
  let data = null;
  try { data = await r.json(); } catch { /* 非 JSON */ }
  if (!r.ok) {
    const msg = (data && (data.detail || data.message)) || `HTTP ${r.status}`;
    throw new Error(msg);
  }
  return data;
}

export const api = {
  // 搜索
  search: (keyword, type = "song", page = 1, limit = 30) =>
    req("/api/search", { keyword, type, page, limit }),
  suggest: (keyword) => req("/api/suggest", { keyword }),

  // 歌曲
  song: (mid) => req("/api/song", { mid }),
  url: (mid, quality = "auto") => req("/api/url", { mid, quality }),
  qualities: (mid) => req("/api/qualities", { mid }),
  lyric: (mid) => req("/api/lyric", { mid }),
  stream: (url) => `/stream?url=${encodeURIComponent(url)}`,

  // 集合
  playlist: (dissid) => req("/api/playlist", { dissid }),
  album: (albummid) => req("/api/album", { albummid }),
  artist: (mid, limit = 60) => req("/api/artist", { mid, limit }),
  artistAlbums: (singermid, limit = 30, page = 1) =>
    req("/api/artist/albums", { singermid, limit, page }),

  // 推荐
  recommendPlaylists: (page = 1, limit = 12) =>
    req("/api/recommend/playlists", { page, limit }),
  toplists: () => req("/api/toplists"),
  top: (id, limit = 100) => req("/api/top", { id, limit }),
  newSongs: (limit = 30) => req("/api/new-songs", { limit }),
  categories: () => req("/api/categories"),
  categoryPlaylists: (categoryId, page = 1, limit = 30) =>
    req("/api/category-playlists", { categoryId, page, limit }),

  // MV
  mvSearch: (keyword, page = 1, limit = 24) => req("/api/mv/search", { keyword, page, limit }),
  mvUrl: (vid) => req("/api/mv/url", { vid }),

  // 账号
  userPlaylists: (limit = 60) => req("/api/user/playlists", { limit }),
  userLiked: (limit = 300) => req("/api/user/liked", { limit }),
  userDaily: (limit = 40) => req("/api/user/daily", { limit }),
  userStatus: () => req("/api/user/status"),

  // 登录
  qrChannels: () => req("/qr/channels"),
  qrStart: (channel = "qqmusic") => req("/qr/start", { channel }),
  qrPoll: (token) => req("/qr/poll", { token }),
};

export async function safe(promise, fallback) {
  try { return await promise; } catch (e) { console.warn("[api]", e.message); return fallback; }
}
