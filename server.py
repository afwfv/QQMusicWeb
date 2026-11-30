"""QQMusic Web —— 基于 qq-music-api 的站点（数据层全部走该 API）。

架构（分层参考 folia-major 的 source kit）：
    transport  →  本文件的 /api/* 代理到 qq-music-api
    normalize  →  本文件的 _song / _playlist / … 把上游字段归一
    media      →  /stream 代理音频（Range 透传）
    auth       →  /qr/* 走 qq-music-api 的三通道扫码

qq-music-api 端点表（约 120 个，这里只用到其中一部分）：
    GET  /search?keyword=&type=song|singer|album|playlist|mv&page=&limit=
    GET  /search/suggest?keyword=
    GET  /getSongInfo/:songmid
    GET  /getMusicPlay/:songmid              → data.playUrl[mid].url
    GET  /getLyric?songmid=
    GET  /getSongListDetail/:disstid
    GET  /getAlbumInfo/:albummid
    GET  /singer/detail?mid=
    GET  /singer/songs?mid=&limit=&page=
    GET  /singer/mvs?mid=&limit=
    GET  /mv/url?vid=
    GET  /recommend/playlists?page=&limit=
    GET  /recommend/toplists
    GET  /recommend/toplist?id=
    GET  /recommend/new-songs?limit=
    GET  /recommend/categories
    GET  /recommend/category-playlists?categoryId=&page=&limit=
    GET  /user/daily-songs  /user/playlist  /user/liked-songs   （需登录态）
    GET  /login/qr/key → /login/qr/create?key=&channel= → /login/qr/check?key=
"""
from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import requests
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent
API = os.environ.get("QQM_QQAPI", "http://127.0.0.1:3001").rstrip("/")
DB_PATH = os.environ.get("QQM_DB", str(ROOT / "users.db"))

app = FastAPI(title="QQMusic Web", version="3.0.0")
STATIC = ROOT / "static"
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")

_http = requests.Session()
_http.headers.update({"User-Agent": "QQMusicWeb/3.0"})
_QR: Dict[str, Dict[str, Any]] = {}


# ───────────────────────── transport ─────────────────────────
def api_get(path: str, **params) -> Dict[str, Any]:
    """向 qq-music-api 发 GET，返回 JSON（失败抛 502 带原因）。"""
    url = f"{API}{path}"
    try:
        r = _http.get(url, params={k: v for k, v in params.items() if v is not None}, timeout=45)
    except Exception as exc:
        raise HTTPException(502, f"后端不可达: {exc}")
    try:
        data = r.json()
    except Exception:
        raise HTTPException(502, f"后端返回非 JSON: {r.text[:120]}")
    if r.status_code >= 400:
        msg = data.get("message") or data.get("error") or data.get("errorKey") or r.text[:120]
        raise HTTPException(r.status_code, msg)
    return data


def api_post(path: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    try:
        r = _http.post(f"{API}{path}", json=payload, timeout=45)
        return r.json()
    except Exception as exc:
        raise HTTPException(502, f"后端不可达: {exc}")


# ───────────────────────── normalize ─────────────────────────
def _singer_names(x: Any) -> str:
    if isinstance(x, str):
        return x
    if isinstance(x, dict):
        return x.get("name") or x.get("singerName") or ""
    if isinstance(x, list):
        return "、".join(
            (i.get("name") or i.get("singerName") or "") if isinstance(i, dict) else str(i)
            for i in x if i
        )
    return ""


def song(x: Dict[str, Any]) -> Dict[str, Any]:
    """上游歌曲对象 → 前端统一结构。"""
    if not isinstance(x, dict):
        return {}
    album = x.get("album") if isinstance(x.get("album"), dict) else {}
    file_info = x.get("file") if isinstance(x.get("file"), dict) else {}
    mid = x.get("mid") or x.get("songmid") or ""
    return {
        "mid": mid,
        "id": x.get("id") or x.get("songid"),
        "name": x.get("name") or x.get("title") or x.get("songname") or "",
        "singer": _singer_names(x.get("singer") or x.get("singerName")),
        "album": album.get("name") or x.get("albumname") or "",
        "album_mid": album.get("mid") or x.get("albummid") or "",
        "media_mid": file_info.get("media_mid") or x.get("media_mid") or mid,
        "interval": x.get("interval") or x.get("duration") or 0,
    }


def songs(rows: Any) -> List[Dict[str, Any]]:
    if not isinstance(rows, list):
        return []
    seen, out = set(), []
    for r in rows:
        s = song(r)
        if s.get("mid") and s["mid"] not in seen:
            seen.add(s["mid"])
            out.append(s)
    return out


def playlist(x: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "dissid": x.get("tid") or x.get("dissid") or x.get("disstid"),
        "title": x.get("title") or x.get("dissname") or x.get("dirName") or "",
        "cover": x.get("picurl") or x.get("imgurl") or x.get("cover") or x.get("picUrl") or "",
        "nick": (x.get("creator") or {}).get("name") if isinstance(x.get("creator"), dict) else (x.get("nick") or ""),
        "songCount": x.get("songnum") or x.get("song_count") or x.get("songNum"),
        "listen": x.get("play_cnt") or x.get("listennum"),
        "desc": (x.get("desc") or "")[:400],
    }


# ───────────────────────── 搜索 ─────────────────────────
@app.get("/api/search")
def search(keyword: str, type: str = "song", page: int = 1, limit: int = 30) -> Dict[str, Any]:
    # MV 走独立端点（上游 /search 不接受 type=mv）
    if type == "mv":
        return mv_search(keyword, page, limit)
    d = api_get("/search", keyword=keyword, type=type, page=page, limit=limit)
    items = d.get("items") or []
    if type == "song":
        out = songs(items)
    elif type == "singer":
        out = [{"mid": x.get("mid"), "name": x.get("name") or x.get("title"),
                "avatar": x.get("pic") or x.get("mid")} for x in items]
    elif type == "album":
        out = [{"mid": x.get("mid") or x.get("albumMID"),
                "name": x.get("name") or x.get("albumName"),
                "singer": _singer_names(x.get("singer")),
                "cover": x.get("pic") or ""} for x in items]
    elif type == "playlist":
        out = [playlist(x) for x in items]
    else:
        out = [{"vid": x.get("vid") or x.get("v_id"), "name": x.get("name") or x.get("title"),
                "singer": _singer_names(x.get("singer")),
                "cover": x.get("cover") or x.get("pic") or ""} for x in items]
    return {"total": d.get("total"), "more": d.get("more"), "items": out}


@app.get("/api/suggest")
def suggest(keyword: str) -> Dict[str, Any]:
    d = api_get("/search/suggest", keyword=keyword)
    return {"suggestions": d.get("suggestions") or []}


# ───────────────────────── 歌曲 / 播放 ─────────────────────────
@app.get("/api/song")
def song_info(mid: str) -> Dict[str, Any]:
    d = api_get(f"/getSongInfo/{quote(mid)}")
    si = (d.get("response") or {}).get("songinfo") or d.get("songinfo") or {}
    track = (si.get("data") or {}).get("track_info") or {}
    return song(track)


@app.get("/api/url")
def song_url(mid: str) -> Dict[str, Any]:
    """取播放直链，兼容 data.playUrl[mid].url 结构。"""
    d = api_get(f"/getMusicPlay/{quote(mid)}")
    plays = ((d.get("data") or {}).get("playUrl") or {})
    entry = plays.get(mid) or (list(plays.values())[0] if plays else {}) or {}
    url = entry.get("url") or ""
    hint = ((entry.get("restriction") or {}).get("hint") or {}).get("message") or ""
    return {"ok": bool(url), "url": url, "error": entry.get("error") or hint}


@app.get("/api/lyric")
def lyric(mid: str) -> Dict[str, Any]:
    d = api_get("/getLyric", songmid=mid)
    text = (d.get("response") or {}).get("lyric") or d.get("lyric") or ""
    return {"raw": text, "lines": parse_lrc(text)}


def parse_lrc(raw: str) -> List[Dict[str, Any]]:
    import re
    out = []
    for line in (raw or "").splitlines():
        m = re.match(r"\[(\d+):(\d+)(?:[.:](\d+))?\](.*)", line)
        if not m:
            continue
        txt = m.group(4).strip()
        if not txt:
            continue
        frac = float("0." + (m.group(3) or "0"))
        out.append({"time": int(m.group(1)) * 60 + int(m.group(2)) + frac, "text": txt})
    return out


@app.get("/stream")
def stream(request: Request, url: str):
    """音频代理：Range 透传，只允许 qq 音乐相关域名。"""
    from urllib.parse import urlparse
    host = (urlparse(url).hostname or "")
    if not any(host.endswith(d) for d in ("qq.com", "qqmusic.tc.qq.com", "gtimg.cn", "y.qq.com")):
        raise HTTPException(400, "不允许的音源域名")
    headers = {}
    if request.headers.get("range"):
        headers["Range"] = request.headers["range"]
    try:
        up = _http.get(url, headers=headers, stream=True, timeout=45)
    except Exception as exc:
        raise HTTPException(502, str(exc))
    if up.status_code >= 400:
        up.close()
        raise HTTPException(502, f"音源 {up.status_code}")
    hdrs = {k: v for k, v in up.headers.items()
            if k.lower() in ("content-length", "content-range", "content-type")}
    hdrs.setdefault("Accept-Ranges", "bytes")

    def body():
        try:
            yield from up.iter_content(65536)
        finally:
            up.close()

    return StreamingResponse(body(), status_code=up.status_code,
                             media_type=up.headers.get("Content-Type", "audio/mpeg"), headers=hdrs)


# ───────────────────────── 歌单 / 专辑 / 歌手 ─────────────────────────
@app.get("/api/playlist")
def playlist_detail(dissid: str) -> Dict[str, Any]:
    d = api_get(f"/getSongListDetail/{quote(dissid)}")
    cd = ((d.get("response") or {}).get("cdlist") or [{}])[0]
    return {
        "dissid": dissid,
        "title": cd.get("dissname") or "",
        "cover": cd.get("logo") or cd.get("cover") or "",
        "nick": (cd.get("creator") or {}).get("name") if isinstance(cd.get("creator"), dict) else "",
        "desc": (cd.get("desc") or "")[:600],
        "items": songs(cd.get("songlist") or []),
    }


@app.get("/api/album")
def album_detail(albummid: str) -> Dict[str, Any]:
    d = api_get("/getAlbumInfo", albummid=albummid)
    data = d.get("response") or d.get("data") or {}
    info = data.get("basicInfo") or data.get("albumInfo") or data
    rows = data.get("songList") or data.get("list") or []
    return {
        "mid": albummid,
        "name": info.get("albumName") or info.get("name") or "",
        "singer": _singer_names(info.get("singer")),
        "publish": info.get("publishDate") or "",
        "desc": (info.get("desc") or "")[:600],
        "cover": f"https://y.gtimg.cn/music/photo_new/T002R500x500M000{albummid}.jpg",
        "items": songs(rows),
    }


@app.get("/api/artist")
def artist_detail(mid: str, limit: int = 60) -> Dict[str, Any]:
    d = api_get("/singer/detail", mid=mid)
    s = d.get("singer") or {}
    tracks = api_get("/singer/songs", mid=mid, limit=limit, page=1)
    return {"mid": mid, "name": s.get("name") or "", "avatar": s.get("pic") or "",
            "fans": s.get("fans"), "desc": (s.get("desc") or "")[:400],
            "items": songs(tracks.get("songs") or [])}


@app.get("/api/artist/albums")
def artist_albums(singermid: str, limit: int = 30, page: int = 1) -> Dict[str, Any]:
    d = api_get("/getSingerAlbum", singermid=singermid, limit=limit, page=page)
    rows = (((d.get("response") or {}).get("singer") or {}).get("data") or {}).get("albumList") or []
    return {"items": [{"mid": x.get("albumMid") or x.get("mid"),
                       "name": x.get("albumName") or x.get("name") or "",
                       "publish": x.get("publishDate") or "",
                       "cover": f"https://y.gtimg.cn/music/photo_new/T002R300x300M000{x.get('albumMid') or x.get('mid')}.jpg"}
                      for x in rows]}


# ───────────────────────── 推荐 / 榜单 / 分类 ─────────────────────────
@app.get("/api/recommend/playlists")
def recommend_playlists(page: int = 1, limit: int = 12) -> Dict[str, Any]:
    d = api_get("/recommend/playlists", page=page, limit=limit)
    return {"items": [playlist(x) for x in d.get("playlists") or []]}


@app.get("/api/toplists")
def toplists() -> Dict[str, Any]:
    d = api_get("/recommend/toplists")
    out = []
    for g in d.get("groups") or []:
        for t in g.get("toplists") or []:
            out.append({"id": t.get("id"), "title": t.get("title"),
                        "cover": t.get("cover") or "", "group": g.get("name")})
    return {"items": out}


@app.get("/api/top")
def toplist(id: str, limit: int = 100) -> Dict[str, Any]:
    d = api_get("/recommend/toplist", id=id, limit=limit)
    rows = d.get("songs") or d.get("songInfoList") or []
    return {"items": songs(rows)}


@app.get("/api/new-songs")
def new_songs(limit: int = 30) -> Dict[str, Any]:
    d = api_get("/recommend/new-songs", limit=limit)
    return {"items": songs(d.get("songs") or [])}


@app.get("/api/categories")
def categories() -> Dict[str, Any]:
    d = api_get("/recommend/categories")
    out = []
    for g in d.get("groups") or []:
        gname = g.get("name") or ""
        for it in g.get("categories") or []:
            out.append({"id": it.get("id"), "name": it.get("name") or "", "group": gname})
    return {"items": out}


@app.get("/api/category-playlists")
def category_playlists(categoryId: str = "10000000", page: int = 1, limit: int = 30) -> Dict[str, Any]:
    d = api_get("/recommend/category-playlists", id=categoryId, page=page, limit=limit)
    rows = d.get("playlists") or d.get("list") or []
    return {"items": [playlist(x) for x in rows], "total": d.get("total")}


# ───────────────────────── MV ─────────────────────────
@app.get("/api/mv/search")
def mv_search(keyword: str, page: int = 1, limit: int = 24) -> Dict[str, Any]:
    d = api_get("/mv/list", keyword=keyword, page=page, limit=limit)
    rows = d.get("mvs") or []
    return {"total": d.get("total"),
            "items": [{"vid": x.get("vid"),
                       "name": x.get("title") or "",
                       "singer": _singer_names(x.get("singers") or x.get("singer")),
                       "cover": (x.get("cover") or "").replace("http://", "https://"),
                       "duration": x.get("duration"),
                       "listen": x.get("playCount")} for x in rows]}


@app.get("/api/mv/url")
def mv_url(vid: str) -> Dict[str, Any]:
    d = api_get("/mv/url", vid=vid)
    files = d.get("files") or []
    best = max(files, key=lambda f: f.get("quality") or 0) if files else {}
    base = (best.get("urls") or [""])[-1]
    path = best.get("path") or best.get("filename") or ""
    url = (base.rstrip("/") + "/" + path.lstrip("/")) if base else ""
    return {"ok": bool(url), "url": url, "quality": best.get("quality")}


# ───────────────────────── 账号 ─────────────────────────
@app.get("/api/user/playlists")
def user_playlists(limit: int = 60) -> Dict[str, Any]:
    d = api_get("/user/playlist", limit=limit)
    rows = d.get("playlists") or d.get("data") or []
    return {"items": [playlist(x) for x in rows] if isinstance(rows, list) else []}


@app.get("/api/user/liked")
def user_liked(limit: int = 300) -> Dict[str, Any]:
    d = api_get("/user/liked-songs", limit=limit)
    rows = d.get("songs") or d.get("items") or []
    return {"items": songs(rows)}


@app.get("/api/user/daily")
def user_daily(limit: int = 40) -> Dict[str, Any]:
    d = api_get("/user/daily-songs", limit=limit)
    rows = d.get("songs") or d.get("items") or []
    return {"items": songs(rows)}


@app.get("/api/user/status")
def user_status() -> Dict[str, Any]:
    try:
        d = api_get("/login/status")
        prof = (d.get("data") or {}).get("profile") or {}
        return {"logged_in": bool(prof), "profile": prof}
    except HTTPException:
        return {"logged_in": False, "profile": {}}


# ───────────────────────── 扫码登录 ─────────────────────────
@app.get("/qr/channels")
def qr_channels() -> Dict[str, Any]:
    try:
        d = api_get("/login/channels")
        dd = d.get("data") or {}
        return {"online": True, "channels": dd.get("channels") or []}
    except HTTPException as exc:
        return {"online": False, "channels": [], "reason": exc.detail}


@app.get("/qr/start")
def qr_start(channel: str = "qqmusic") -> Dict[str, Any]:
    k = api_get("/login/qr/key")
    key = (k.get("data") or {}).get("key") or (k.get("data") or {}).get("unikey")
    if not key:
        raise HTTPException(502, "后端未返回 qr key")
    c = api_get("/login/qr/create", key=key, qrimg="true", channel=channel)
    data = c.get("data") or {}
    png = data.get("qrimg") or data.get("qrcode") or ""
    if not png:
        raise HTTPException(502, "后端未返回二维码")
    if not png.startswith("data:"):
        png = "data:image/png;base64," + png
    token = f"{int(time.time())}-{key[:12]}"
    _QR[token] = {"key": key, "channel": channel, "created": time.time()}
    return {"token": token, "png": png, "channel": channel}


@app.get("/qr/poll")
def qr_poll(token: str) -> Dict[str, Any]:
    item = _QR.get(token)
    if not item:
        return {"state": "expired", "msg": "会话不存在，请重新生成"}
    if time.time() - item["created"] > 300:
        _QR.pop(token, None)
        return {"state": "expired", "msg": "二维码已超时"}
    try:
        body = api_get("/login/qr/check", key=item["key"])
    except HTTPException as exc:
        return {"state": "error", "msg": exc.detail}
    code = body.get("code")
    if code == 803:
        _QR.pop(token, None)
        return {"state": "ok", "cookie": bool(body.get("cookie"))}
    if code == 802:
        return {"state": "scanned", "msg": "已扫码，请在手机上确认"}
    if code == 800:
        _QR.pop(token, None)
        return {"state": "expired", "msg": "二维码已过期"}
    return {"state": "waiting"}


# ───────────────────────── 页面 ─────────────────────────
@app.get("/")
def index() -> Response:
    html = (ROOT / "templates" / "index.html").read_text(encoding="utf-8")
    for asset in ("static/style.css", "static/js/app.js"):
        p = ROOT / asset
        if p.exists():
            html = html.replace(f'"/{asset}"', f'"/{asset}?v={int(p.stat().st_mtime)}"')
    return HTMLResponse(html, headers={"Cache-Control": "no-cache"})


@app.get("/favicon.ico")
def favicon() -> Response:
    return Response(status_code=204)


@app.get("/health")
def health() -> Dict[str, Any]:
    try:
        api_get("/login/channels")
        ok = True
    except HTTPException:
        ok = False
    return {"ok": ok, "version": app.version, "backend": API}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8770")))
