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

import json
import os
import sqlite3
import sys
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

# ── 全音质解析（本地 Vkey 实现，支持 18 档；qq-music-api 只有 flac/320/128/ape/best）
sys.path.insert(0, str(ROOT))
try:
    import qqmusic_sdk as sdk  # noqa: E402
    HAVE_SDK = True
except Exception as _exc:  # noqa: BLE001
    sdk = None
    HAVE_SDK = False
    print(f"[vkey] SDK 不可用，回退 qq-music-api: {_exc}", flush=True)

import qqapp  # noqa: E402  （App 原生协议适配层，所有数据接口走它）
import qqqr  # noqa: E402  （自研扫码协议：CreateQRCode + MQTT5 + Login 换票）
import secrets  # noqa: E402
import threading  # noqa: E402

QUALITY: Dict[str, tuple] = {
    "master":  ("AI00", ".flac", "臻品母带"),
    "atmos2":  ("Q000", ".flac", "臻品全景声"),
    "atmos51": ("Q001", ".flac", "全景声 5.1"),
    "atmos71": ("Q003", ".flac", "全景声 7.1"),
    "dolby":   ("D004", ".m4a",  "杜比全景声"),
    "dts":     ("DT03", ".flac", "DTS:X"),
    "aicodec": ("TL01", ".m4a",  "AICodec"),
    "hires":   ("RS01", ".flac", "Hi-Res"),
    "flac":    ("F000", ".flac", "FLAC 无损"),
    "ape":     ("A000", ".ape",  "APE 无损"),
    "ogg640":  ("O801", ".ogg",  "OGG 640k"),
    "ogg320":  ("O800", ".ogg",  "OGG 320k"),
    "ogg192":  ("O600", ".ogg",  "OGG 192k"),
    "ogg96":   ("O400", ".ogg",  "OGG 96k"),
    "320":     ("M800", ".mp3",  "MP3 320k"),
    "128":     ("M500", ".mp3",  "MP3 128k"),
    "aac192":  ("C600", ".m4a",  "AAC 192k"),
    "aac96":   ("C400", ".m4a",  "AAC 96k"),
    "aac48":   ("C200", ".m4a",  "AAC 48k"),
}
AUTO_ORDER = ["flac", "hires", "320", "128", "aac192", "aac96", "aac48",
              "ogg640", "ogg320", "ogg192", "ogg96", "master", "atmos2", "atmos51",
              "dolby", "dts", "aicodec", "ape"]

app = FastAPI(title="QQMusic Web", version="3.0.0")
STATIC = ROOT / "static"
import folia_api  # noqa: E402  （folia 兼容层：qq-music-api 的 HTTP 契约）
app.include_router(folia_api.router)
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")

_http = requests.Session()# CDN 会拒绝非浏览器 UA（自定义 UA 会被判 403/404，误判音质不可用）
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")
_http.headers.update({"User-Agent": _UA, "Referer": "https://y.qq.com/"})
_QR: Dict[str, Dict[str, Any]] = {}


def _save_bind(uin: str, cookies: Dict[str, Any]) -> None:
    """扫码登录成功后写入绑定（与 qqbind 表结构一致）。"""
    if not uin:
        return
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.execute(
            "insert into qqbind(username,uin,cookies,updated) values('__global',?,?,?) "
            "on conflict(username) do update set uin=excluded.uin,"
            "cookies=excluded.cookies,updated=excluded.updated",
            (uin, json.dumps(cookies, ensure_ascii=False), int(time.time())),
        )
        conn.commit()
        conn.close()
    except Exception as exc:  # noqa: BLE001
        print(f"[bind] 写库失败: {exc}", flush=True)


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


# ───────────────────────── 搜索（App 原生 musicu）─────────────────────────
@app.get("/api/search")
def search(keyword: str, type: str = "song", page: int = 1, limit: int = 30) -> Dict[str, Any]:
    return qqapp.search(keyword, type, page, limit)


@app.get("/api/suggest")
def suggest(keyword: str) -> Dict[str, Any]:
    return qqapp.suggest(keyword)


# ───────────────────────── 歌曲 / 播放 ─────────────────────────
@app.get("/api/song")
def song_info(mid: str) -> Dict[str, Any]:
    return qqapp.song_detail(mid)


_MEDIA_CACHE: Dict[str, tuple] = {}


def media_mid_of(mid: str) -> str:
    """songmid ≠ media_mid，拼文件名必须用 media_mid（file.media_mid）。"""
    hit = _MEDIA_CACHE.get(mid)
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    try:
        mm = qqapp.song_detail(mid).get("media_mid") or ""
    except Exception:
        mm = ""
    mm = mm or mid
    _MEDIA_CACHE[mid] = (time.time(), mm)
    return mm


@app.get("/api/url")
def song_url(mid: str, media_mid: Optional[str] = None, quality: str = "auto") -> Dict[str, Any]:
    """播放直链：先用本地 Vkey（18 档全音质），失败再回退 qq-music-api。"""
    r = resolve_quality(mid, media_mid or media_mid_of(mid), quality)
    if r.get("ok"):
        return r
    # 回退：qq-music-api（只有 flac/320/128/ape/best）
    q = quality if quality in ("flac", "320", "128", "ape", "best") else "best"
    try:
        d = api_get(f"/getMusicPlay/{quote(mid)}", quality=q)
        plays = ((d.get("data") or {}).get("playUrl") or {})
        entry = plays.get(mid) or (list(plays.values())[0] if plays else {}) or {}
        url = entry.get("url") or ""
        if url:
            return {"ok": True, "url": url, "quality": q, "quality_name": q,
                    "source": "qqapi", "fallback": quality != q}
    except HTTPException:
        pass
    return r


def _vk_client():
    if not HAVE_SDK:
        return None
    comm_path = os.environ.get("QQM_COMM", "/opt/qqweb/comm.json")
    if not Path(comm_path).exists():
        return None
    try:
        import json as _json
        with open(comm_path, "r", encoding="utf-8") as fh:
            payload = _json.load(fh)
        comm = payload.get("comm") or payload
        return sdk.QQMusicClient(comm, timeout=20.0, retries=1)
    except Exception:
        return None


def _bound_cookies() -> Dict[str, str]:
    import json as _json
    import sqlite3
    if not Path(DB_PATH).exists():
        return {}
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "select cookies from qqbind where length(uin)>0 "
            "order by case when username='__global' then 0 else 1 end, updated desc limit 1"
        ).fetchone()
        conn.close()
        return _json.loads(row["cookies"]) if row else {}
    except Exception:
        return {}


def _url_exists(url: str) -> bool:
    """用 GET Range 探测；UA 必须是浏览器 UA，否则 CDN 直接 404。"""
    for _ in range(2):
        try:
            g = requests.get(url, headers={"Range": "bytes=0-0", "User-Agent": _UA,
                                           "Referer": "https://y.qq.com/"},
                             stream=True, timeout=12)
            ok = g.status_code in (200, 206)
            g.close()
            if ok:
                return True
        except Exception:
            pass
    return False


def _vkey_node(mid: str, filename: str, uin: str) -> Dict[str, Any]:
    """调 UrlGetVkey（带登录态走 H5，否则走原生 SDK）。"""
    param = {"guid": os.environ.get("QQM_GUID", "0123456789ABCDEF"),
             "songmid": [mid], "songtype": [0], "uin": uin,
             "loginflag": 1, "platform": "20", "filename": [filename]}
    cookies = _bound_cookies()
    if cookies:
        try:
            import qqlogin
            node = qqlogin.h5_call(cookies, "music.vkey.GetVkey", "UrlGetVkey", param)
            n = node.get("req_0") or {}
            if n:
                return n
        except Exception:
            pass
    cli = _vk_client()
    if not cli:
        return {}
    try:
        resp = cli.call("music.vkey.GetVkey", "UrlGetVkey", param)
        return resp.get("music.vkey.GetVkey.UrlGetVkey") or {}
    except Exception:
        return {}


def resolve_quality(mid: str, media_mid: str, requested: str) -> Dict[str, Any]:
    """按 requested 音质解析，失败降级；返回实际音质。

    auto 模式不逐个探测（交给 /stream 真实回源验证），手动选择才探测，避免多请求和被 CDN 限速。
    """
    if requested != "auto" and requested not in QUALITY:
        requested = "auto"
    order = AUTO_ORDER if requested == "auto" else [requested] + [q for q in AUTO_ORDER if q != requested]
    verify = requested != "auto"
    cookies = _bound_cookies()
    uin = (cookies.get("uin") or "").lstrip("o") if cookies else (os.environ.get("QQM_UIN") or "0")
    last_err = ""
    for code in order:
        prefix, ext, label = QUALITY[code]
        filename = f"{prefix}{media_mid}{ext}"
        node = _vkey_node(mid, filename, uin)
        data = node.get("data") or {}
        info = (data.get("midurlinfo") or [{}])[0] or {}
        purl = info.get("purl") or ""
        if not purl:
            last_err = str(info.get("errtype") or info.get("result") or "该音质不可用")
            continue
        sip = (data.get("sip") or [""])[0]
        url = purl if purl.startswith("http") else f"{sip}{purl}"
        url = url.replace("http://", "https://")
        if verify and not _url_exists(url):
            last_err = f"{label} 文件不存在"
            continue
        return {"ok": True, "url": url, "quality": code, "quality_name": label,
                "requested_quality": requested,
                "fallback": requested != "auto" and code != requested,
                "source": "vkey"}
    return {"ok": False, "url": "", "quality": requested, "error": last_err or "没有可用播放地址"}


@app.get("/api/qualities")
def qualities(mid: str, media_mid: Optional[str] = None) -> Dict[str, Any]:
    """逐个探测 18 档音质的真实可用性。

    注意：一次批量塞 19 个 filename，上游只回其中一部分 purl（实测），
    所以这里逐档查询 + Range 校验，并发 4。
    """
    mm = media_mid or media_mid_of(mid)
    cookies = _bound_cookies()
    uin = (cookies.get("uin") or "").lstrip("o") if cookies else "0"
    codes = list(QUALITY.keys())

    def check(code: str) -> Dict[str, Any]:
        prefix, ext, label = QUALITY[code]
        fn = f"{prefix}{mm}{ext}"
        node = _vkey_node(mid, fn, uin)
        data = node.get("data") or {}
        info = (data.get("midurlinfo") or [{}])[0] or {}
        purl = info.get("purl") or ""
        sip = (data.get("sip") or [""])[0]
        url = (purl if purl.startswith("http") else f"{sip}{purl}").replace("http://", "https://")
        return {"code": code, "name": label, "filename": fn,
                "available": bool(purl) and _url_exists(url)}

    # 串行：并发请求上游会触发限流，导致 purl 返回空、把可用音质误判成不可用
    out = [check(c) for c in codes]
    return {"items": out}


@app.get("/api/lyric")
def lyric(mid: str) -> Dict[str, Any]:
    r = qqapp.lyric(mid)
    return {"raw": r.get("raw") or "", "lines": r.get("lines") or [],
            "trans": r.get("trans") or []}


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


# ───────────────────────── 歌单 / 专辑 / 歌手（App 原生）─────────────────────────
@app.get("/api/playlist")
def playlist_detail(dissid: str) -> Dict[str, Any]:
    return qqapp.playlist_detail(dissid)


@app.get("/api/album")
def album_detail(albummid: str) -> Dict[str, Any]:
    return qqapp.album_detail(albummid)


@app.get("/api/artist")
def artist_detail(mid: str, limit: int = 60) -> Dict[str, Any]:
    return qqapp.artist_detail(mid, limit)


@app.get("/api/artist/albums")
def artist_albums(singermid: str, limit: int = 30, page: int = 1) -> Dict[str, Any]:
    return qqapp.artist_albums(singermid, limit, page)


# ───────────────────────── 推荐 / 榜单 / 分类 ─────────────────────────
@app.get("/api/recommend/playlists")
def recommend_playlists(page: int = 1, limit: int = 12) -> Dict[str, Any]:
    return qqapp.recommend_playlists(page, limit)


@app.get("/api/toplists")
def toplists() -> Dict[str, Any]:
    return qqapp.toplists()


@app.get("/api/top")
def toplist(id: str, limit: int = 100) -> Dict[str, Any]:
    return qqapp.toplist_songs(id, limit)


@app.get("/api/new-songs")
def new_songs(limit: int = 30) -> Dict[str, Any]:
    return qqapp.new_songs(limit)


@app.get("/api/categories")
def categories() -> Dict[str, Any]:
    return qqapp.categories()


@app.get("/api/category-playlists")
def category_playlists(categoryId: str = "10000000", page: int = 1, limit: int = 30) -> Dict[str, Any]:
    return qqapp.category_playlists(categoryId, page, limit)


# ───────────────────────── MV ─────────────────────────
@app.get("/api/mv/search")
def mv_search(keyword: str, page: int = 1, limit: int = 24) -> Dict[str, Any]:
    return qqapp.search(keyword, "mv", page, limit)


@app.get("/api/mv/url")
def mv_url(vid: str) -> Dict[str, Any]:
    # App 原生 GetMvUrl 实测 500003（无版权/无权限），回退到 qq-music-api 的 /mv/url
    if QQAPI:
        try:
            d = api_get("/mv/url", vid=vid)
            files = d.get("files") or []
            best = max(files, key=lambda f: f.get("quality") or 0) if files else {}
            base = (best.get("urls") or [""])[-1]
            path = best.get("path") or best.get("filename") or ""
            url = (base.rstrip("/") + "/" + path.lstrip("/")) if base else ""
            if url:
                return {"ok": True, "url": url, "quality": best.get("quality"), "source": "fallback"}
        except HTTPException:
            pass
    return {"ok": False, "url": "", "error": "该 MV 暂无可用地址"}


# ───────────────────────── 账号 ─────────────────────────
@app.get("/api/user/playlists")
def user_playlists(limit: int = 60) -> Dict[str, Any]:
    return qqapp.user_playlists(limit)


@app.get("/api/user/liked")
def user_liked(limit: int = 300) -> Dict[str, Any]:
    return qqapp.user_liked(limit)


@app.get("/api/user/daily")
def user_daily(limit: int = 40) -> Dict[str, Any]:
    return qqapp.user_daily(limit)


@app.get("/api/user/status")
def user_status() -> Dict[str, Any]:
    return qqapp.user_status()


# ───────────────────────── 扫码登录（自研 MQTT 协议，qqqr.py）─────────────────────────
@app.get("/qr/channels")
def qr_channels() -> Dict[str, Any]:
    """三条通道都走同一套原生 MQTT 订阅，区别只在换凭证参数。"""
    return {"online": True, "channels": ["qqmusic", "qq", "wechat"]}


def _qr_worker(token: str, qid: str, channel: str) -> None:
    sess = _QR.get(token)
    if not sess:
        return
    cli = qqqr.QqClient()

    def on_event(ev: Dict[str, Any]) -> None:
        t = ev.get("type")
        if t == "subscribed":
            sess["status"] = "ready"
        elif t == "scanned":
            sess["status"] = "scanned"
        elif t == "cookies":
            ck = ((ev.get("payload") or {}).get("cookies")) or {}
            uin = ((ck.get("qqmusic_uin") or {}).get("value")) or ""
            mqtt_token = ((ck.get("qqmusic_key") or {}).get("value")) or ""
            if not uin or not mqtt_token:
                sess["status"], sess["error"] = "error", "cookies 事件缺少 uin/token"
                return
            try:
                node = cli.exchange(qid, uin, mqtt_token)
                d = node.get("data") or {}
                key = d.get("musickey") or ""
                real_uin = str(d.get("str_musicid") or d.get("musicid") or uin)
                if not key:
                    sess["status"] = "error"
                    sess["error"] = f"换凭证失败 code={node.get('code')}"
                    return
                _save_bind(real_uin, {"uin": "o" + real_uin, "qqmusic_key": key, "qm_keyst": key})
                sess["status"], sess["uin"] = "ok", real_uin
            except Exception as exc:  # noqa: BLE001
                sess["status"], sess["error"] = "error", str(exc)
        elif t in ("canceled", "timeout"):
            sess["status"] = "expired"
        elif t == "loginFailed":
            sess["status"], sess["error"] = "error", "上游登录失败"

    try:
        qqqr.listen_events(qid, on_event, timeout=300)
    except Exception as exc:  # noqa: BLE001
        if sess.get("status") not in ("ok", "expired"):
            sess["status"], sess["error"] = "error", str(exc)


@app.get("/qr/start")
def qr_start(channel: str = "qqmusic") -> Dict[str, Any]:
    cli = qqqr.QqClient()
    qr = cli.create_qr()
    qid, png = qr.get("qrcodeID") or "", qr.get("png") or ""
    if not qid or not png:
        raise HTTPException(502, f"CreateQRCode 失败 code={qr.get('code')}")
    if not png.startswith("data:"):
        png = "data:image/png;base64," + png.split(",")[-1]
    token = secrets.token_urlsafe(12)
    _QR[token] = {"qrcodeID": qid, "channel": channel, "status": "waiting",
                  "uin": None, "error": None, "created": time.time()}
    threading.Thread(target=_qr_worker, args=(token, qid, channel), daemon=True).start()
    return {"token": token, "png": png, "channel": channel}


@app.get("/qr/poll")
def qr_poll(token: str) -> Dict[str, Any]:
    item = _QR.get(token)
    if not item:
        return {"state": "expired", "msg": "会话不存在，请重新生成"}
    if time.time() - item["created"] > 330:
        _QR.pop(token, None)
        return {"state": "expired", "msg": "二维码已超时"}
    st = item.get("status")
    if st == "ok":
        _QR.pop(token, None)
        return {"state": "ok", "uin": item.get("uin")}
    if st == "scanned":
        return {"state": "scanned", "msg": "已扫码，请在手机上确认"}
    if st == "expired":
        _QR.pop(token, None)
        return {"state": "expired", "msg": "二维码已过期，请重新生成"}
    if st == "error":
        return {"state": "error", "msg": item.get("error") or "登录失败"}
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


@app.get("/api/cover")
def cover(url: str):
    """封面代理：让前端能 canvas 取色（y.gtimg.cn 无 CORS 头）。"""
    from urllib.parse import urlparse
    host = (urlparse(url).hostname or "")
    if not any(host.endswith(d) for d in ("gtimg.cn", "qq.com", "y.qq.com")):
        raise HTTPException(400, "不允许的封面域名")
    try:
        up = requests.get(url, headers={"User-Agent": _UA, "Referer": "https://y.qq.com/"},
                          timeout=20)
    except Exception as exc:
        raise HTTPException(502, str(exc))
    if up.status_code >= 400:
        raise HTTPException(502, f"封面 {up.status_code}")
    return Response(content=up.content, media_type=up.headers.get("Content-Type", "image/jpeg"),
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/favicon.ico")
def favicon() -> Response:
    return Response(status_code=204)


@app.get("/health")
def health() -> Dict[str, Any]:
    """健康检查：直接验一次原生 musicu 调用是否签名/登录态可用。"""
    try:
        st = qqapp.user_status()
        probe = qqapp.search("测试", "song", 1, 1)
        ok = bool(st.get("logged_in")) or bool(probe.get("items"))
        err = ""
    except Exception as exc:
        ok, err = False, str(exc)
    return {"ok": ok, "version": app.version, "engine": "native-musicu",
            "uin": (qqapp.bind().get("uin") or ""), "error": err}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8770")))
