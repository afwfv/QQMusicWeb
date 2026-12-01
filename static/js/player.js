/* player.js —— 音频引擎 + 队列（对应 folia 的 playback 层） */
import { api } from "./transport.js";

const LS = {
  get(k, fb) { try { const v = localStorage.getItem(k); return v === null ? fb : JSON.parse(v); } catch { return fb; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} },
};

export const audio = new Audio();
audio.preload = "metadata";

export const state = {
  queue: LS.get("queue", []),
  index: LS.get("index", -1),
  volume: LS.get("volume", 0.8),
  quality: LS.get("quality", "auto"),
  repeat: LS.get("repeat", "all"),
  shuffle: LS.get("shuffle", false),
  favs: LS.get("favs", []),
  recent: LS.get("recent", []),
  loading: false,
  listeners: {},
};

function emit(name, payload) {
  (state.listeners[name] || []).forEach((fn) => fn(payload));
}
export function on(name, fn) {
  (state.listeners[name] = state.listeners[name] || []).push(fn);
}

const persist = () => {
  LS.set("queue", state.queue);
  LS.set("index", state.index);
};

export function current() {
  return state.queue[state.index] || null;
}

export function isFav(song) {
  return !!(song && song.mid && state.favs.some((x) => x.mid === song.mid));
}
export function toggleFav(song) {
  if (!song || !song.mid) return false;
  if (isFav(song)) state.favs = state.favs.filter((x) => x.mid !== song.mid);
  else state.favs.unshift(song);
  LS.set("favs", state.favs);
  emit("fav", song);
  return isFav(song);
}

export function addRecent(song) {
  state.recent = state.recent.filter((x) => x.mid !== song.mid);
  state.recent.unshift(song);
  state.recent = state.recent.slice(0, 120);
  LS.set("recent", state.recent);
}

export async function playAt(index, list) {
  if (Array.isArray(list)) {
    state.queue = list.slice();
    state.index = index;
  } else {
    state.index = index;
  }
  persist();
  await load(true);
}

export async function load(autoplay = true, keepPosition = false) {
  const song = current();
  if (!song || !song.mid) return;
  const resumeAt = keepPosition ? audio.currentTime : 0;
  emit("loading", song);
  try {
    const info = await api.url(song.mid, state.quality);
    if (!info.ok || !info.url) {
      emit("error", info.error || "没有可用播放地址");
      return;
    }
    audio.src = api.stream(info.url);
    audio.volume = state.volume;
    if (resumeAt > 0) {
      audio.addEventListener("loadedmetadata", () => {
        if (audio.duration > resumeAt) audio.currentTime = resumeAt;
      }, { once: true });
    }
    if (autoplay) {
      try { await audio.play(); } catch { /* 浏览器需要手势 */ }
    }
    addRecent(song);
    emit("quality", info);
    emit("track", song);
    emit("ready", song);
  } catch (e) {
    emit("error", e.message);
  }
}

export function toggle() {
  if (!current()) return;
  if (!audio.src) { load(true); return; }
  audio.paused ? audio.play().catch(() => {}) : audio.pause();
}

export function next(fromEnded = false) {
  if (!state.queue.length) return;
  if (fromEnded && state.repeat === "one") {
    audio.currentTime = 0;
    audio.play();
    return;
  }
  let n;
  if (state.shuffle && state.queue.length > 1) {
    do { n = Math.floor(Math.random() * state.queue.length); } while (n === state.index);
  } else {
    n = state.index + 1;
    if (n >= state.queue.length) {
      if (state.repeat === "all" || !fromEnded) n = 0;
      else { audio.pause(); return; }
    }
  }
  playAt(n);
}

export function prev() {
  if (audio.currentTime > 4) { audio.currentTime = 0; return; }
  if (state.index > 0) playAt(state.index - 1);
  else audio.currentTime = 0;
}

export function seek(fraction1000) {
  if (audio.duration && isFinite(audio.duration)) {
    audio.currentTime = audio.duration * fraction1000 / 1000;
  }
}

export function setQuality(q) {
  state.quality = q;
  LS.set("quality", q);
}

export function setVolume(v) {
  state.volume = v;
  audio.volume = v;
  LS.set("volume", v);
}

export function setRepeat(mode) {
  state.repeat = mode;
  LS.set("repeat", mode);
}
export function setShuffle(on_) {
  state.shuffle = on_;
  LS.set("shuffle", on_);
}

export function addToQueue(song) {
  state.queue.push(song);
  persist();
  return state.queue.length;
}

export function removeFromQueue(i) {
  state.queue.splice(i, 1);
  if (i < state.index) state.index -= 1;
  else if (i === state.index) {
    audio.pause();
    state.index = Math.min(i, state.queue.length - 1);
  }
  persist();
}

export function clearQueue() {
  state.queue = [];
  state.index = -1;
  audio.removeAttribute("src");
  audio.load();
  persist();
  emit("track", null);
}

// 事件桥接
audio.addEventListener("timeupdate", () => emit("time", {
  current: audio.currentTime, duration: audio.duration || 0,
}));
audio.addEventListener("loadedmetadata", () => emit("time", {
  current: audio.currentTime, duration: audio.duration || 0,
}));
audio.addEventListener("play", () => emit("playstate", true));
audio.addEventListener("pause", () => emit("playstate", false));
audio.addEventListener("ended", () => next(true));
audio.addEventListener("error", () => { if (audio.src) emit("error", "音频加载失败"); });
