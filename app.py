"""QQMusic Web：免账号登录、扫码绑定 CK、搜索/歌单/排行/歌手/专辑、全音质播放。

启动：python app.py（默认 0.0.0.0:8770）
CK 持久化在 users.db；浏览器本地保存队列、收藏、最近播放和设置。
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import secrets
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, Iterable, Optional
from urllib.parse import urlparse

import requests
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent
SDK_DIR = os.environ.get("QQM_SDK_DIR", str(ROOT))
if SDK_DIR not in sys.path:
    sys.path.insert(0, SDK_DIR)
import qqmusic_sdk as sdk  # noqa: E402
import qqlogin  # noqa: E402
import qqdevice  # noqa: E402
import qqmobile  # noqa: E402
import qqqr  # noqa: E402  （自研扫码协议：CreateQRCode + MQTT + Login）
import threading  # noqa: E402

try:
    import qrcode
except ImportError:
    qrcode = None

COMM_PATH = os.environ.get("QQM_COMM", str(ROOT / "comm.json"))
DB_PATH = os.environ.get("QQM_DB", str(ROOT / "users.db"))
# 第三方 qq-music-api 后端（与 folia 同一套实现），留空则禁用
QQAPI = os.environ.get("QQM_QQAPI", "http://127.0.0.1:3001").rstrip("/")
UA = qqmobile.UA
QUALITY_ORDER = [
    "master", "atmos2", "atmos51", "atmos71", "flac", "hires",
    "ogg640", "ogg320", "ogg192", "ogg96", "320", "128", "aac192", "aac96", "aac48",
]
QUALITY = {
    "master": ("AI00", ".flac", "臻品母带"),
    "atmos2": ("Q000", ".flac", "臻品全景声"),
    "atmos51": ("Q001", ".flac", "全景声 5.1"),
    "atmos71": ("Q003", ".flac", "全景声 7.1"),
    "dolby": ("D004", ".m4a", "杜比全景声"),
    "dts": ("DT03", ".flac", "DTS:X"),
    "aicodec": ("TL01", ".m4a", "AICodec"),
    "hires": ("RS01", ".flac", "Hi-Res"),
    "flac": ("F000", ".flac", "FLAC 无损"),
    "ogg640": ("O801", ".ogg", "OGG 640"),
    "ogg320": ("O800", ".ogg", "OGG 320"),
    "ogg192": ("O600", ".ogg", "OGG 192"),
    "ogg96": ("O400", ".ogg", "OGG 96"),
    "320": ("M800", ".mp3", "MP3 320k"),
    "128": ("M500", ".mp3", "MP3 128k"),
    "aac192": ("C600", ".m4a", "AAC 192k"),
    "aac96": ("C400", ".m4a", "AAC 96k"),
    "aac48": ("C200", ".m4a", "AAC 48k"),
}
# 自动模式优先选浏览器普遍可播、且更容易拿到的格式。
AUTO_ORDER = ["flac", "hires", "320", "128", "aac192", "aac96", "aac48",
              "ogg640", "ogg320", "ogg192", "ogg96", "master", "atmos2", "atmos51"]

app = FastAPI(title="QQMusic Web", version="2.0.0")
app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")
_client: Optional[sdk.QQMusicClient] = None
_comm: Dict[str, Any] = {}
_QR: Dict[str, Any] = {}
_QR_SITE: Dict[str, Dict[str, Any]] = {}


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with db() as conn:
        conn.execute("""create table if not exists qqbind(
            username text primary key, uin text, cookies text, updated integer not null)""")


init_db()


def load_comm() -> Dict[str, Any]:
    global _comm
    if not _comm:
        with open(COMM_PATH, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
        _comm = payload.get("comm") or payload
    return _comm


def client() -> sdk.QQMusicClient:
    global _client
    if _client is None:
        _client = sdk.QQMusicClient(load_comm(), timeout=20.0, retries=1)
    return _client


def get_bind() -> Dict[str, Any]:
    with db() as conn:
        row = conn.execute(
            "select * from qqbind where length(uin)>0 "
            "order by case when username='__global' then 0 else 1 end, updated desc limit 1"
        ).fetchone()
    if not row:
        return {}
    try:
        return {"uin": row["uin"], "cookies": json.loads(row["cookies"] or "{}"),
                "updated": row["updated"]}
    except (TypeError, json.JSONDecodeError):
        return {}


def set_bind(uin: str, cookies: Dict[str, Any]) -> None:
    with db() as conn:
        conn.execute(
            "insert into qqbind(username,uin,cookies,updated) values('__global',?,?,?) "
            "on conflict(username) do update set uin=excluded.uin,cookies=excluded.cookies,updated=excluded.updated",
            (uin, json.dumps(cookies, ensure_ascii=False), int(time.time())),
        )


def _node(resp: Dict[str, Any], module: str, method: str) -> Dict[str, Any]:
    node = resp.get(f"{module}.{method}")
    if isinstance(node, dict):
        return node
    # H5 的 req_0 结构
    node = resp.get("req_0")
    return node if isinstance(node, dict) else {}


def call_api(module: str, method: str, param: Dict[str, Any], prefer_user: bool = False) -> Dict[str, Any]:
    """公开数据优先走原生通道；账号私有/权益接口可指定 H5 优先。"""
    bind = get_bind()
    channels = ("user", "native") if prefer_user else ("native", "user")
    last: Dict[str, Any] = {}
    for channel in channels:
        try:
            if channel == "user" and bind.get("cookies"):
                node = _node(qqlogin.h5_call(bind["cookies"], module, method, param), module, method)
            elif channel == "native":
                node = _node(client().call(module, method, param), module, method)
            else:
                continue
            if node:
                return node
            last = node
        except Exception:
            continue
    return last


def song_item(x: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(x, dict):
        return {}
    file_info = x.get("file") or {}
    singers = x.get("singer") or []
    if isinstance(singers, dict):
        singers = [singers]
    return {
        "id": x.get("id") or x.get("songid"),
        "mid": x.get("mid") or x.get("songmid"),
        "name": x.get("name") or x.get("title") or x.get("songname") or "",
        "singer": "、".join(s.get("name", "") for s in singers if isinstance(s, dict)),
        "album": (x.get("album") or {}).get("name") or x.get("albumname") or "",
        "album_mid": (x.get("album") or {}).get("mid") or x.get("albummid") or "",
        "media_mid": file_info.get("media_mid") or x.get("media_mid") or x.get("strMediaMid") or x.get("mid"),
        "interval": x.get("interval") or 0,
    }


def song_items(rows: Iterable[Any]) -> list[Dict[str, Any]]:
    out = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        item = song_item(row.get("songInfo") or row)
        mid = item.get("mid")
        if mid and mid not in seen:
            seen.add(mid)
            out.append(item)
    return out


# ---------------- 播放地址 / 音质 ----------------
def quality_filename(code: str, media_mid: str) -> str:
    prefix, suffix, _ = QUALITY[code]
    return f"{prefix}{media_mid}{suffix}"


def _vkey_node(mid: str, media_mid: str, filename: str) -> Dict[str, Any]:
    bind = get_bind()
    uin = bind.get("uin") or client().uin
    param = {"guid": os.environ.get("QQM_GUID", "0123456789ABCDEF"),
             "songmid": [mid], "songtype": [0], "uin": uin,
             "loginflag": 1, "platform": "20", "filename": [filename]}
    # 两个服务端实现都试，避免不同账号只支持其中一条。
    last: Dict[str, Any] = {}
    for module, method in (("music.vkey.GetVkey", "UrlGetVkey"),
                           ("vkey.GetVkeyServer", "CgiGetVkey")):
        node = call_api(module, method, param, prefer_user=True)
        if not node:
            continue
        last = node
        rows = (node.get("data") or {}).get("midurlinfo") or []
        if any(x.get("purl") for x in rows if isinstance(x, dict)):
            return node
    return last


def _vkey_info(node: Dict[str, Any]) -> tuple[Dict[str, Any], str, str]:
    data = node.get("data") or {}
    info = (data.get("midurlinfo") or [{}])[0]
    purl = info.get("purl") or ""
    sip = (data.get("sip") or [""])[0]
    url = sip + purl if sip and purl else ""
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    testfile = data.get("testfilewifi") or data.get("testfile2g") or ""
    if testfile and not testfile.startswith("http"):
        testfile = "https://aqqmusic.tc.qq.com/" + testfile
    return info, url, testfile


def _url_exists(url: str) -> bool:
    """vkey 偶尔会给不存在文件的地址，解析时必须再验一次。"""
    try:
        r = requests.head(url, timeout=8, allow_redirects=True)
        if 200 <= r.status_code < 400:
            return True
        if r.status_code not in (403, 405):
            return False
    except requests.RequestException:
        pass
    try:
        r = requests.get(url, headers={"Range": "bytes=0-0"}, stream=True, timeout=10)
        ok = r.status_code in (200, 206)
        r.close()
        return ok
    except requests.RequestException:
        return False


def resolve_song(mid: str, media_mid: Optional[str], requested: str) -> Dict[str, Any]:
    media_mid = media_mid or mid
    if requested != "auto" and requested not in QUALITY:
        raise HTTPException(400, "未知音质")
    order = AUTO_ORDER if requested == "auto" else [requested]
    # 手动选择失败时仍尝试常见格式，避免“能听的歌被音质卡住”。
    if requested != "auto":
        order += [x for x in AUTO_ORDER if x not in order]
    last_error = ""
    preview = ""
    for code in order:
        filename = quality_filename(code, media_mid)
        try:
            node = _vkey_node(mid, media_mid, filename)
            info, url, testfile = _vkey_info(node)
            if url and _url_exists(url):
                return {"ok": True, "url": url, "filename": info.get("filename") or filename,
                        "quality": code, "quality_name": QUALITY[code][2],
                        "requested_quality": requested,
                        "fallback": requested != "auto" and code != requested,
                        "testfile": testfile, "vip_blocked": False}
            last_error = str(info.get("errtype") or info.get("result") or info.get("tips") or "该音质不可用")
            if testfile:
                preview = preview or testfile
        except Exception as exc:
            last_error = str(exc)
    return {"ok": False, "url": "", "quality": requested,
            "requested_quality": requested, "vip_blocked": True,
            "testfile": preview, "error": last_error or "该账号/歌曲没有可用播放地址"}


@app.get("/api/resolve")
def resolve(mid: str, media_mid: Optional[str] = None, quality: str = "auto") -> Dict[str, Any]:
    return resolve_song(mid, media_mid, quality)


@app.get("/api/qualities")
def qualities(mid: str, media_mid: Optional[str] = None) -> Dict[str, Any]:
    media_mid = media_mid or mid
    bind = get_bind()
    uin = bind.get("uin") or client().uin
    codes = list(QUALITY.keys())
    filenames = [quality_filename(code, media_mid) for code in codes]
    param = {"guid": os.environ.get("QQM_GUID", "0123456789ABCDEF"),
             "songmid": [mid] * len(codes), "songtype": [0] * len(codes), "uin": uin,
             "loginflag": 1, "platform": "20", "filename": filenames}
    node = call_api("music.vkey.GetVkey", "UrlGetVkey", param, prefer_user=True)
    data = node.get("data") or {}
    by_file = {x.get("filename"): x for x in data.get("midurlinfo") or []}
    candidates = []
    for code in codes:
        filename = quality_filename(code, media_mid)
        info = by_file.get(filename) or {}
        purl = info.get("purl") or ""
        sip = (data.get("sip") or [""])[0]
        url = (sip + purl) if sip and purl else ""
        if url.startswith("http://"):
            url = "https://" + url[len("http://"):]
        candidates.append((code, filename, info, url))
    with ThreadPoolExecutor(max_workers=8) as pool:
        valid = list(pool.map(lambda item: _url_exists(item[3]) if item[3] else False, candidates))
    out = []
    for (code, filename, info, _), available in zip(candidates, valid):
        out.append({"code": code, "name": QUALITY[code][2], "filename": filename,
                    "available": available,
                    "reason": info.get("errtype") or info.get("result") or ""})
    return {"items": out}


def _stream_url(mid: str, media_mid: Optional[str], quality: str) -> tuple[str, Dict[str, Any]]:
    info = resolve_song(mid, media_mid, quality)
    url = info.get("url") or info.get("testfile") or ""
    if not url:
        raise HTTPException(404, info.get("error") or "没有可用播放地址")
    return url, info


@app.get("/stream")
def stream(request: Request, mid: str, media_mid: Optional[str] = None, quality: str = "auto"):
    url, _ = _stream_url(mid, media_mid, quality)
    headers = {}
    if request.headers.get("range"):
        headers["Range"] = request.headers["range"]
    up = requests.get(url, headers=headers, stream=True, timeout=35)
    if up.status_code >= 400:
        up.close()
        raise HTTPException(502, f"音源返回 {up.status_code}")
    response_headers = {k: v for k, v in up.headers.items()
                        if k.lower() in ("content-length", "content-range", "accept-ranges", "content-type")}
    response_headers.setdefault("Accept-Ranges", "bytes")

    def body():
        try:
            yield from up.iter_content(64 * 1024)
        finally:
            up.close()

    return StreamingResponse(body(), status_code=up.status_code,
                             media_type=up.headers.get("Content-Type", "audio/mpeg"),
                             headers=response_headers)


@app.get("/download")
def download(mid: str, media_mid: Optional[str] = None, quality: str = "auto"):
    url, info = _stream_url(mid, media_mid, quality)
    up = requests.get(url, stream=True, timeout=60)
    up.raise_for_status()
    filename = info.get("filename") or quality_filename(info.get("quality") or "aac96", media_mid or mid)

    def body():
        try:
            yield from up.iter_content(128 * 1024)
        finally:
            up.close()

    return StreamingResponse(body(), media_type="application/octet-stream",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


# ---------------- 搜索 / 发现 ----------------
@app.get("/api/search")
def search(kw: str, n: int = Query(20, ge=1, le=50), page: int = Query(1, ge=1),
           kind: int = 0) -> Dict[str, Any]:
    node = call_api("music.search.SearchCgiService", "DoSearchForQQMusicDesktop",
                    {"query": kw, "num_per_page": n, "page_num": page, "search_type": kind})
    data = (node.get("data") or {}).get("body") or {}
    key = {0: "song", 1: "singer", 2: "album", 3: "songlist", 4: "mv"}.get(kind, "song")
    rows = (data.get(key) or {}).get("list") or []
    if kind == 0:
        items = song_items(rows)
    elif kind == 1:
        items = [{"mid": x.get("mid") or x.get("singerMID"), "name": x.get("name") or x.get("singerName"),
                  "avatar": x.get("pic") or x.get("singerPic"), "songCount": x.get("songNum")}
                 for x in rows]
    elif kind == 2:
        items = [{"mid": x.get("mid") or x.get("albumMID"), "name": x.get("name") or x.get("albumName"),
                  "singer": x.get("singerName"), "cover": x.get("pic"), "publish": x.get("publicTime")}
                 for x in rows]
    elif kind == 3:
        items = [{"dissid": x.get("dissid"), "name": x.get("dissname"), "cover": x.get("imgurl"),
                  "nick": (x.get("creator") or {}).get("name"), "songCount": x.get("song_count")}
                 for x in rows]
    else:
        items = [{"vid": x.get("vid"), "name": x.get("name") or x.get("title"),
                  "singer": x.get("singerName"), "cover": x.get("pic")} for x in rows]
    return {"code": node.get("code"), "items": items, "kind": kind, "page": page}


@app.get("/api/suggest")
def suggest(kw: str) -> Dict[str, Any]:
    r = requests.get("https://c.y.qq.com/splcloud/fcgi-bin/smartbox_new.fcg",
                     params={"key": kw, "format": "json"},
                     headers={"Referer": "https://y.qq.com/", "User-Agent": UA}, timeout=15)
    data = (r.json() or {}).get("data") or {}
    return {
        "songs": [{"mid": x.get("mid"), "name": x.get("name"), "singer": x.get("singer")}
                  for x in ((data.get("song") or {}).get("itemlist") or [])[:8]],
        "singers": [{"mid": x.get("mid"), "name": x.get("name")}
                    for x in ((data.get("singer") or {}).get("itemlist") or [])[:4]],
        "albums": [{"mid": x.get("mid"), "name": x.get("name")}
                   for x in ((data.get("album") or {}).get("itemlist") or [])[:4]],
    }


@app.get("/api/recommend/playlists")
def recommend_playlists(n: int = 12) -> Dict[str, Any]:
    node = call_api("music.playlist.PlaylistSquare", "GetRecommendFeed", {"From": 0, "Size": n})
    out = []
    for it in (node.get("data") or {}).get("List") or []:
        basic = ((it.get("Playlist") or {}).get("basic") or {})
        cover = basic.get("cover") or {}
        out.append({"dissid": basic.get("tid"), "title": basic.get("title"),
                    "cover": cover.get("medium_url") or cover.get("default_url") or "",
                    "playCount": basic.get("play_cnt"),
                    "nick": (basic.get("creator") or {}).get("nick"),
                    "songCount": basic.get("song_cnt")})
    return {"items": out}


@app.get("/api/playlist")
def playlist(dissid: int, n: int = 500) -> Dict[str, Any]:
    n = max(1, min(n, 1000))
    all_rows = []
    meta: Dict[str, Any] = {}
    for begin in range(0, n, 100):
        node = call_api("music.srfDissInfo.DissInfo", "CgiGetDiss", {
            "disstid": dissid, "dirid": 0, "tag": True, "song_begin": begin,
            "song_num": min(100, n - begin), "userinfo": True, "orderlist": True})
        data = node.get("data") or {}
        meta = data.get("dirinfo") or meta
        rows = data.get("songlist") or []
        all_rows.extend(rows)
        if len(rows) < 100:
            break
    return {"title": meta.get("title"), "cover": meta.get("picurl"),
            "desc": (meta.get("desc") or "")[:1000],
            "nick": (meta.get("creator") or {}).get("nick"),
            "items": song_items(all_rows)}


@app.get("/api/toplists")
def toplists() -> Dict[str, Any]:
    node = call_api("music.musicToplist.Toplist", "GetAll", {})
    out = []
    for group in (node.get("data") or {}).get("group") or []:
        for t in group.get("toplist") or []:
            out.append({"topId": t.get("topId"), "title": t.get("title"),
                        "pic": t.get("frontPicUrl") or t.get("headPicUrl"),
                        "period": t.get("period")})
    return {"items": out}


@app.get("/api/top")
def top(topId: int, n: int = 100) -> Dict[str, Any]:
    node = call_api("music.musicToplist.Toplist", "GetDetail",
                    {"topId": topId, "offset": 0, "num": min(n, 300), "withTags": False})
    data = node.get("data") or {}
    songs = data.get("songInfoList") or node.get("songInfoList") or []
    return {"items": song_items(songs)}


@app.get("/api/radio")
def radio(n: int = 30) -> Dict[str, Any]:
    node = call_api("music.radioProxy.MbTrackRadioSvr", "get_radio_track",
                    {"id": 99, "num": n, "from": 0, "scene": 0, "song_ids": [],
                     "ext": {"bluetooth": ""}, "should_count_down": 1})
    return {"items": song_items((node.get("data") or {}).get("tracks") or [])}


@app.get("/api/daily")
def daily(n: int = 30) -> Dict[str, Any]:
    ids: List[Any] = []
    seen_ids = set()
    # 1) 雷达推荐（官方日推，通常只有 5 首）
    for page in (1, 2):
        node = call_api("music.recommend.TrackRelationServer", "GetRadarSong",
                        {"Page": page, "ReqType": 0, "FavSongs": [], "EntranceSongs": []})
        for sid in (node.get("data") or {}).get("RecommendSongIds") or []:
            if sid not in seen_ids:
                seen_ids.add(sid)
                ids.append(sid)
        if len(ids) >= n:
            break

    def one(sid: Any):
        detail = call_api("music.pf_song_detail_svr", "get_song_detail_yqq", {"song_id": sid})
        return (detail.get("data") or {}).get("track_info") or {}

    with ThreadPoolExecutor(max_workers=6) as pool:
        rows = list(pool.map(one, ids[:n]))
    items = song_items(rows)

    # 2) 不足 n 首时用电台补齐
    if len(items) < n:
        try:
            radio_node = call_api("music.radioProxy.MbTrackRadioSvr", "get_radio_track",
                                  {"id": 99, "num": min(n, 50), "from": 0, "scene": 0,
                                   "song_ids": [], "ext": {"bluetooth": ""}, "should_count_down": 1})
            for x in song_items((radio_node.get("data") or {}).get("tracks") or []):
                if len(items) >= n:
                    break
                if x.get("mid") and not any(y.get("mid") == x.get("mid") for y in items):
                    items.append(x)
        except Exception:
            pass
    return {"items": items[:n]}


# ---------------- 我的账号 ----------------
@app.get("/api/my/playlists")
def my_playlists() -> Dict[str, Any]:
    bind = get_bind()
    if not bind.get("uin"):
        return {"items": [], "bound": False}
    node = call_api("music.musicasset.PlaylistBaseRead", "GetPlaylistByUin",
                    {"uin": bind["uin"]}, prefer_user=True)
    data = node.get("data") or {}
    items = [{"dissid": x.get("tid"), "dirid": x.get("dirId"), "title": x.get("dirName"),
              "cover": x.get("picUrl"), "songCount": x.get("songNum"),
              "nick": x.get("nick")} for x in data.get("v_playlist") or []]
    return {"items": items, "bound": True, "uin": bind["uin"]}


@app.get("/api/my/fav")
def my_fav(n: int = 500) -> Dict[str, Any]:
    bind = get_bind()
    if not bind.get("cookies"):
        return {"items": [], "bound": False}
    node = call_api("music.srfDissInfo.DissInfo", "CgiGetDiss", {
        "dirid": 201, "tag": True, "song_begin": 0, "song_num": min(n, 1000),
        "userinfo": True, "orderlist": True}, prefer_user=True)
    return {"items": song_items((node.get("data") or {}).get("songlist") or []), "bound": True}


@app.get("/api/artist/albums")
def artist_albums(mid: str, page: int = 0, n: int = 20) -> Dict[str, Any]:
    r = requests.get("https://c.y.qq.com/v8/fcg-bin/fcg_v8_singer_album.fcg",
                     params={"singermid": mid, "order": 1, "begin": page * n, "num": n, "format": "json"},
                     headers={"Referer": "https://y.qq.com/", "User-Agent": UA}, timeout=15)
    items = []
    for x in (r.json().get("data") or {}).get("list") or []:
        items.append({"mid": x.get("albumMID"), "name": x.get("albumName"),
                      "publish": x.get("publishTime") or x.get("Fpublic_time"),
                      "type": x.get("albumtype"), "company": x.get("company"),
                      "cover": f"https://y.gtimg.cn/music/photo_new/T002R300x300M000{x.get('albumMID','')}.jpg"})
    total = (r.json().get("data") or {}).get("total") or 0
    return {"items": items, "total": total, "page": page}


@app.get("/api/mv/search")
def mv_search(kw: str, n: int = 20, page: int = 1) -> Dict[str, Any]:
    node = call_api("music.search.SearchCgiService", "DoSearchForQQMusicDesktop",
                    {"query": kw, "num_per_page": n, "page_num": page, "search_type": 4})
    data = (node.get("data") or {}).get("body") or {}
    rows = (data.get("mv") or {}).get("list") or []
    items = [{
        "vid": x.get("v_id"),
        "mvId": x.get("mv_id"),
        "name": x.get("mv_name"),
        "singer": (x.get("singer_list") or [{}])[0].get("singerName") or x.get("singerName_hilight", "").replace("<em>","").replace("</em>",""),
        "singerMid": x.get("singerMID"),
        "cover": x.get("mv_pic_url", "").replace("http://", "https://"),
        "duration": x.get("duration"),
        "play_count": x.get("play_count"),
        "publish_date": x.get("publish_date"),
    } for x in rows]
    return {"items": items, "code": node.get("code")}


@app.get("/api/square/categories")
def square_categories() -> Dict[str, Any]:
    r = requests.get("https://c.y.qq.com/splcloud/fcgi-bin/fcg_get_diss_tag_conf.fcg",
                     params={"format": "json"},
                     headers={"Referer": "https://y.qq.com/", "User-Agent": UA}, timeout=15)
    cats = (r.json() or {}).get("data", {}).get("categories") or []
    result = []
    for group in cats:
        group_name = group.get("categoryGroupName", "")
        for item in group.get("items") or []:
            result.append({
                "id": item.get("categoryId"),
                "name": item.get("categoryName", ""),
                "group": group_name,
                "sorts": [{"id": s["sortId"], "name": s["sortName"]}
                          for s in (item.get("allsorts") or [])]
            })
    return {"items": result}


@app.get("/api/square")
def square(page: int = 0, n: int = 24, sort: int = 5, category: int = 10000000) -> Dict[str, Any]:
    count = min(max(n, 1), 50)
    start = max(page, 0) * count
    r = requests.get("https://c.y.qq.com/splcloud/fcgi-bin/fcg_get_diss_by_tag.fcg",
                     params={"categoryId": category, "sortId": sort, "sin": start,
                             "ein": start + count - 1, "picmid": 1, "format": "json"},
                     headers={"User-Agent": UA, "Referer": "https://y.qq.com/"}, timeout=20)
    data = (r.json() or {}).get("data") or {}
    return {"items": [{"dissid": x.get("dissid"), "title": x.get("dissname"),
                       "cover": x.get("imgurl"), "listen": x.get("listennum"),
                       "nick": (x.get("creator") or {}).get("name"),
                       "songCount": x.get("song_count")} for x in data.get("list") or []],
            "sum": data.get("sum"), "page": page, "category": category, "sort": sort}


# ---------------- 歌手 / 专辑 ----------------
@app.get("/api/artist")
def artist(mid: str, n: int = 100) -> Dict[str, Any]:
    node = call_api("music.UnifiedHomepage.UnifiedHomepageSrv", "GetHomepageHeader", {"SingerMid": mid})
    info = (node.get("data") or {}).get("Info") or {}
    base = info.get("BaseInfo") or {}
    songs = call_api("musichall.song_list_server", "GetSingerSongList",
                     {"singerMid": mid, "order": 1, "number": n, "begin": 0})
    return {"name": base.get("Name") or "", "avatar": base.get("Avatar") or "",
            "fans": info.get("FansNum"),
            "items": song_items((songs.get("data") or {}).get("songList") or [])}


@app.get("/api/album")
def album(mid: str, n: int = 300) -> Dict[str, Any]:
    detail = call_api("music.musichallAlbum.AlbumInfoServer", "GetAlbumDetail", {"albumMid": mid})
    info = detail.get("data") or {}
    basic = info.get("basicInfo") or {}
    songs = call_api("music.musichallAlbum.AlbumSongList", "GetAlbumSongList",
                     {"albumMid": mid, "begin": 0, "num": n})
    singer = info.get("singer")
    if isinstance(singer, dict):
        singer_name = singer.get("singerName") or singer.get("name") or ""
    elif isinstance(singer, list):
        singer_name = "、".join(str(x.get("singerName") or x.get("name") or "") if isinstance(x, dict) else str(x)
                                for x in singer)
    else:
        singer_name = str(singer or "")
    company = info.get("company")
    if isinstance(company, dict):
        company = company.get("companyName") or company.get("name") or ""
    elif isinstance(company, list):
        company = "、".join(str(x.get("companyName") or "") if isinstance(x, dict) else str(x) for x in company)
    return {"name": basic.get("albumName") or "", "singer": singer_name,
            "publish": basic.get("publishDate") or "", "company": company or "",
            "desc": basic.get("desc") or "",
            "cover": f"https://y.gtimg.cn/music/photo_new/T002R500x500M000{mid}.jpg",
            "items": song_items((songs.get("data") or {}).get("songList") or [])}


# ---------------- 歌词 / 图片 ----------------
def decode_lrc(raw: str) -> list[Dict[str, Any]]:
    try:
        text = base64.b64decode(raw).decode("utf-8", "ignore")
    except Exception:
        text = raw
    lines = []
    for row in text.splitlines():
        m = re.match(r"\[(\d+):(\d+)(?:[.:](\d+))?\](.*)", row)
        if not m:
            continue
        text_value = m.group(4).strip()
        if not text_value:
            continue
        fraction = m.group(3) or "0"
        second = float(f"0.{fraction}")
        lines.append({"time": int(m.group(1)) * 60 + int(m.group(2)) + second,
                      "text": text_value})
    return lines


@app.get("/api/lyric")
def lyric(mid: str) -> Dict[str, Any]:
    node = call_api("music.musichallSong.PlayLyricInfo", "GetPlayLyricInfo", {"songMid": mid})
    data = node.get("data") or {}
    return {"lines": decode_lrc(data.get("lyric") or ""),
            "trans": decode_lrc(data.get("trans") or ""), "code": node.get("code")}


@app.get("/api/cover")
def cover(u: str):
    parsed = urlparse(u)
    if parsed.scheme not in ("http", "https") or parsed.hostname not in {
        "y.gtimg.cn", "music-file.y.qq.com", "qpic.y.qq.com", "y.qq.com",
        "p.qpic.cn", "qpic.cn"
    }:
        raise HTTPException(400, "不允许的图片地址")
    if parsed.scheme == "http":
        u = "https://" + u[len("http://"):]
    r = requests.get(u, timeout=15, headers={"User-Agent": UA})
    if r.status_code != 200:
        svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="300" height="300"><rect width="300" height="300" fill="#151a26"/><path d="M120 110l80 40-80 40z" fill="#65728c"/></svg>'
        return Response(content=svg, media_type="image/svg+xml", status_code=200)
    return Response(content=r.content, media_type=r.headers.get("Content-Type", "image/jpeg"),
                    headers={"Cache-Control": "public, max-age=86400"})


# ---------------- 登录态 ----------------
@app.get("/api/bind")
def bind_info() -> Dict[str, Any]:
    bind = get_bind()
    return {"uin": bind.get("uin", ""), "bound": bool(bind), "updated": bind.get("updated")}


@app.post("/api/bind")
async def bind_set(request: Request) -> Dict[str, Any]:
    payload = await request.json()
    cookies = qqlogin.parse_cookie_text(payload.get("cookies") or "") if hasattr(qqlogin, "parse_cookie_text") else {}
    if not cookies:
        cookies = {}
        for part in (payload.get("cookies") or "").replace("\n", ";").split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                cookies[k.strip()] = v.strip()
    uin = cookies.get("uin") or cookies.get("p_uin") or ""
    uin = uin.lstrip("o")
    if not uin:
        raise HTTPException(400, "Cookie 缺少 uin")
    set_bind(uin, cookies)
    return {"ok": True, "uin": uin}


@app.delete("/api/bind")
def bind_clear() -> Dict[str, Any]:
    with db() as conn:
        conn.execute("delete from qqbind where username='__global'")
    return {"ok": True}


@app.get("/api/me")
def me() -> Dict[str, Any]:
    return {"user": "__global", "uin": get_bind().get("uin", "")}


# ---------------- QQ 扫码 ----------------
def query_value(text: str, key: str) -> str:
    for part in text.replace("#", "&").replace("?", "&").split("&"):
        if part.startswith(key + "="):
            return part[len(key) + 1:]
    return ""


def parse_cookie_string(raw: str) -> Dict[str, str]:
    """把 'a=1; b=2' 解析成 dict。"""
    out: Dict[str, str] = {}
    for part in (raw or "").replace("\n", ";").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            k = k.strip()
            if k:
                out[k] = v.strip()
    return out


def music_login(comm_type: int, module: str, method: str, param: Dict[str, Any]) -> Dict[str, Any]:
    comm = {"cv": 13020508, "v": 13020508, "ct": 11, "tmeAppID": "qqmusic",
            "format": "json", "inCharset": "utf-8", "outCharset": "utf-8",
            "uid": 0, "tmeLoginType": comm_type}
    body = {"comm": comm, f"{module}.{method}": {"module": module, "method": method, "param": param}}
    for attempt in range(4):
        if attempt:
            time.sleep(1.0)
        try:
            r = requests.post("https://u.y.qq.com/cgi-bin/musicu.fcg", json=body, timeout=25,
                              headers={"User-Agent": UA, "Referer": "https://y.qq.com/"})
            node = r.json().get(f"{module}.{method}") or {}
        except Exception as exc:
            return {"state": "login_failed", "msg": str(exc)}
        info = node.get("data") or {}
        uin = str(info.get("str_musicid") or info.get("musicid") or "")
        key = info.get("musickey") or ""
        if uin and key:
            return {"state": "ok", "uin": uin,
                    "cookies": {"uin": "o" + uin, "qqmusic_key": key, "qm_keyst": key,
                                "openid": info.get("openid") or "", "access_token": info.get("access_token") or "",
                                "refresh_token": info.get("refresh_token") or "",
                                "refresh_key": info.get("refresh_key") or ""}}
        last = {"state": "login_failed", "code": node.get("code"),
                "msg": node.get("msg") or node.get("message") or "未返回 musickey"}
    return last


def finish_qr_login(m: qqmobile.QqMobileLogin) -> Dict[str, Any]:
    poll = m.poll("https://graph.qq.com/oauth2.0/login_jump")
    redirect = poll.get("redirect") or ""
    text = redirect
    if redirect:
        try:
            r = requests.get(redirect, timeout=20, headers={"User-Agent": UA}, allow_redirects=True)
            text += " " + r.url + " " + r.text + " " + str([h.headers.get("location") for h in r.history])
        except Exception:
            pass
    code = query_value(text, "code")
    code_result: Dict[str, Any] = {}
    if code:
        code_result = music_login(1, "QQConnectLogin.LoginServer", "QQLogin", {"code": code})
        if code_result.get("state") == "ok":
            return code_result
    openid = query_value(text, "openid")
    access = query_value(text, "access_token")
    if openid and access:
        return music_login(2, "music.login.LoginServer", "Login",
                           {"openid": openid, "access_token": access, "loginMode": 2})
    if code_result:
        return code_result
    return {"state": "scanned_no_token", "msg": "没有取到 openid/access_token"}


_PTQR: Dict[str, Any] = {}  # token -> {sess, qrsig, ptqrtoken}


def _hash33(s: str) -> int:
    e = 0
    for c in s:
        e = (e * 33 + ord(c)) & 0xFFFFFFFF
    return e & 0x7FFFFFFF


@app.get("/qr/ptqr/create")
def ptqr_create() -> Dict[str, Any]:
    """生成腾讯 ptqrshow 二维码，手机 QQ / QQ 音乐 App 均可扫。"""
    UA_QQ = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36"
    sess = requests.Session()
    sess.headers.update({"User-Agent": UA_QQ, "Referer": "https://y.qq.com/"})
    params = {
        "appid": 549000912, "daid": 4, "style": 2, "login_text": "登录",
        "hide_title_bar": 1, "hide_border": 1, "target": "self",
        "s_url": "https://graph.qq.com/oauth2.0/login_jump",
        "pt_no_auth": 1, "error": 0, "verify": "", "ch": 5002, "clientuin": 0
    }
    r = sess.get("https://ssl.ptlogin2.qq.com/ptqrshow", params=params, timeout=15)
    if r.status_code != 200 or len(r.content) < 100:
        raise HTTPException(502, "ptqrshow 返回异常")
    cookies = {k: v for k, v in sess.cookies.items()}
    qrsig = cookies.get("qrsig", "")
    ptqrtoken = str(_hash33(qrsig))
    token = secrets.token_urlsafe(12)
    _PTQR[token] = {"sess": sess, "qrsig": qrsig, "ptqrtoken": ptqrtoken, "created": time.time()}
    png_b64 = "data:image/png;base64," + base64.b64encode(r.content).decode()
    return {"token": token, "png": png_b64}


@app.get("/qr/ptqr/poll")
def ptqr_poll(token: str) -> Dict[str, Any]:
    """轮询 ptqrlogin 状态，确认后换取 musickey。"""
    item = _PTQR.get(token)
    if not item:
        return {"state": "expired", "msg": "会话不存在，请重新生成"}
    if time.time() - item["created"] > 300:
        _PTQR.pop(token, None)
        return {"state": "expired", "msg": "二维码已超时"}

    sess = item["sess"]
    ptqrtoken = item["ptqrtoken"]
    poll_params = {
        "login_sig": "", "ptqrtoken": ptqrtoken, "regmaster": "",
        "pt_persist_data": 1, "pt_good_link": 0, "keyindex": 9,
        "pt_login_type": 1, "u1": "https://graph.qq.com/oauth2.0/login_jump",
        "ptlang": 2052, "from_ui": 1, "dumy": "",
        "action": f"0-0-{int(time.time()*1000)}",
        "js_ver": 10239, "js_type": 1,
        "login_sig": ptqrtoken,
        "appid": 549000912, "daid": 4
    }
    try:
        r = sess.get("https://ssl.ptlogin2.qq.com/ptqrlogin",
                     params=poll_params, timeout=12)
        text = r.text
    except Exception as exc:
        return {"state": "error", "msg": str(exc)}

    # ptqrlogin 返回格式: ptuiCB('65','0','', ...)
    # code 66=等待 67=已扫 0=登录成功 65=过期
    code_m = re.search(r"ptuiCB\('(\d+)'", text)
    code = int(code_m.group(1)) if code_m else -1
    redirect_url = ""
    url_m = re.search(r"'(https?://[^']+)'", text)
    if url_m:
        redirect_url = url_m.group(1)

    if code == 0:
        # 拿到了 redirect_url，含 code/access_token/openid
        # 步骤：用 openid+access_token 换 musickey
        for key, val in [("code", ""), ("access_token", ""), ("openid", "")]:
            pass
        try:
            r2 = sess.get(redirect_url, timeout=15, allow_redirects=True)
            final = r2.url + " " + r2.text[:500]
        except Exception:
            final = redirect_url

        openid = query_value(final, "openid")
        access_token = query_value(final, "access_token")
        code_val = query_value(final, "code")

        result: Dict[str, Any] = {}
        if openid and access_token:
            result = music_login(2, "music.login.LoginServer", "Login",
                                 {"openid": openid, "access_token": access_token, "loginMode": 2})
        elif code_val:
            result = music_login(1, "QQConnectLogin.LoginServer", "QQLogin", {"code": code_val})

        if result.get("state") == "ok":
            set_bind(result["uin"], result.get("cookies") or {})
            _PTQR.pop(token, None)
            return {"state": "ok", "uin": result["uin"]}

        return {"state": "confirmed_no_key",
                "msg": "已确认但换 key 失败",
                "redirect": redirect_url[:200],
                "openid": openid[:20] if openid else "",
                "has_access_token": bool(access_token)}

    elif code == 67:
        return {"state": "scanned", "msg": "已扫码，请在手机上点确认"}
    elif code in (65, -1):
        _PTQR.pop(token, None)
        return {"state": "expired", "msg": "二维码已过期，请重新生成"}
    else:
        return {"state": "waiting", "code": code}


@app.get("/qr/create")
def qr_create() -> Dict[str, Any]:
    """服务端直接生成 QQ 音乐扫码登录二维码（无需 App 分享链接）。
    
    流程：
    1. 调 CreateQRCode → 拿 qrcodeID + PNG
    2. 把 PNG 展示给用户
    3. 用户用 QQ/微信/QQ音乐 App 扫码确认
    4. 前端轮询 /qr/status?qrcode_id=... 直到 confirmed → 拿到 musickey
    """
    UA_WEB = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/537.36"
    body = {
        "comm": {},
        "req_0": {
            "module": "music.login.LoginServer",
            "method": "CreateQRCode",
            "param": {"tmeAppID": "management", "ct": 11, "cv": 13020508}
        }
    }
    try:
        r = requests.post("https://u.y.qq.com/cgi-bin/musicu.fcg", json=body,
                          headers={"User-Agent": UA_WEB, "Referer": "https://y.qq.com/"}, timeout=12)
        d = (r.json().get("req_0") or {}).get("data") or {}
    except Exception as exc:
        raise HTTPException(502, f"创建二维码失败：{exc}")
    qrcode_id = d.get("qrcodeID") or ""
    qr_png = d.get("qrcode") or ""
    if not qrcode_id:
        raise HTTPException(502, "服务端未返回 qrcodeID")
    return {"qrcode_id": qrcode_id, "png": qr_png, "expires_in": d.get("expiresIn", 900)}


@app.get("/qr/status")
def qr_status(qrcode_id: str) -> Dict[str, Any]:
    """轮询二维码状态。
    
    返回 state:
      waiting   → 未扫
      scanned   → 已扫，等用户在 App 确认
      confirmed → 确认，CK 已入库
      expired   → 二维码超时
      error     → 请求失败
    """
    UA_WEB = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/537.36"
    body = {
        "comm": {},
        "req_0": {
            "module": "music.login.LoginServer",
            "method": "GetQRCodeStatus",
            "param": {"tmeAppID": "management", "qrcodeID": qrcode_id}
        }
    }
    try:
        r = requests.post("https://u.y.qq.com/cgi-bin/musicu.fcg", json=body,
                          headers={"User-Agent": UA_WEB, "Referer": "https://y.qq.com/"}, timeout=12)
        d = (r.json().get("req_0") or {}).get("data") or {}
    except Exception as exc:
        return {"state": "error", "msg": str(exc)}

    info = d.get("info") or {}
    status = info.get("status", "waiting")  # waiting / scaned / confirmed / cancelled / expired

    if status == "confirmed":
        scan_user = info.get("scanUser") or {}
        openid = scan_user.get("openid") or ""
        access_token = scan_user.get("accessToken") or scan_user.get("accesstoken") or ""
        oauth_code = scan_user.get("oauthCode") or info.get("oauthCode") or ""
        token_str = d.get("token") or ""

        # 路径1：用 QRCodeLogin（官方 Web 页面用的方法）
        body3 = {
            "comm": {},
            "req_0": {
                "module": "music.login.LoginServer",
                "method": "QRCodeLogin",
                "param": {
                    "qrcodeID": qrcode_id,
                    "tmeAppID": "management",
                    "oauthCode": oauth_code,
                    "redirectUri": "https://y.qq.com/m/client/qr_code_login/authorize.html",
                    "token": token_str,
                    "Appid": ""
                }
            }
        }
        try:
            UA_WEB = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/537.36"
            r3 = requests.post("https://u.y.qq.com/cgi-bin/musicu.fcg", json=body3,
                               headers={"User-Agent": UA_WEB, "Referer": "https://y.qq.com/"}, timeout=15)
            n3 = r3.json().get("req_0") or {}
            d3 = n3.get("data") or {}
            uin3 = str(d3.get("str_musicid") or d3.get("musicid") or "")
            key3 = d3.get("musickey") or ""
            if uin3 and key3:
                cookies = {"uin": "o" + uin3, "qqmusic_key": key3, "qm_keyst": key3,
                           "openid": openid, "access_token": access_token}
                set_bind(uin3, cookies)
                return {"state": "ok", "uin": uin3}
        except Exception:
            pass

        # 路径2：openid + access_token → music.login.LoginServer.Login
        if openid and access_token:
            result = music_login(2, "music.login.LoginServer", "Login",
                                 {"openid": openid, "access_token": access_token, "loginMode": 2})
            if result.get("state") == "ok":
                set_bind(result["uin"], result.get("cookies") or {})
                return {"state": "ok", "uin": result["uin"]}

        # 路径3：token 字段直接含 musickey
        if token_str:
            try:
                td = json.loads(token_str)
                uin_t = str(td.get("musicid") or td.get("str_musicid") or "")
                key_t = td.get("musickey") or ""
                if uin_t and key_t:
                    cookies = {"uin": "o" + uin_t, "qqmusic_key": key_t, "qm_keyst": key_t}
                    set_bind(uin_t, cookies)
                    return {"state": "ok", "uin": uin_t}
            except Exception:
                pass

        return {"state": "confirmed_no_key",
                "msg": "已确认，但暂时无法拿到 musickey，请重试",
                "debug": {"has_token": bool(token_str), "has_openid": bool(openid),
                          "has_oauth": bool(oauth_code)}}

    state_map = {
        "waiting": "waiting", "scaned": "scanned",
        "cancelled": "expired", "expired": "expired"
    }
    return {"state": state_map.get(status, "waiting"), "raw_status": status,
            "nick": (info.get("scanUser") or {}).get("nick", "")}


@app.get("/qr/app/start")
def qr_app_start(link: str = "") -> Dict[str, Any]:
    """解析 App 分享的扫码链接，提取 qrcode_id，返回给前端轮询。
    link 格式: https://c6.y.qq.com/base/fcgi-bin/u?__=XXXXX
    """
    qrcode_id = ""
    if link:
        try:
            r = requests.get(link, timeout=10, headers={"User-Agent": UA}, allow_redirects=True)
            # Final URL contains qrcode_id=...
            final_url = r.url
            qrcode_id = query_value(final_url + "?" + r.text[:200], "qrcode_id")
        except Exception:
            pass
    if not qrcode_id:
        raise HTTPException(400, "无法解析 qrcode_id，请检查链接")
    return {"qrcode_id": qrcode_id, "link": link}


@app.get("/qr/app/poll")
def qr_app_poll(qrcode_id: str) -> Dict[str, Any]:
    """轮询 App 扫码状态。前端用 App 扫了分享链接后调此接口。"""
    comm = {
        "cv": 13020508, "v": 13020508, "ct": 11,
        "tmeAppID": "qqmusic", "format": "json",
        "inCharset": "utf-8", "outCharset": "utf-8",
        "uid": 0, "tmeLoginType": 2
    }
    body = {
        "comm": comm,
        "music.login.LoginServer.GetScanQRStatus": {
            "module": "music.login.LoginServer",
            "method": "GetScanQRStatus",
            "param": {"qrcode_id": qrcode_id, "tmeLoginType": 2}
        }
    }
    try:
        r = requests.post("https://u.y.qq.com/cgi-bin/musicu.fcg", json=body,
                          headers={"User-Agent": UA, "Referer": "https://y.qq.com/"}, timeout=15)
        resp = r.json()
    except Exception as exc:
        return {"state": "error", "msg": str(exc)}
    node = resp.get("music.login.LoginServer.GetScanQRStatus") or {}
    data = node.get("data") or {}
    scan_state = data.get("scanState") or data.get("state") or node.get("code")
    # scanState: 0=waiting, 1=scanned, 2=confirmed, 3=cancelled/expired
    uin = str(data.get("str_musicid") or data.get("musicid") or "")
    key = data.get("musickey") or ""
    if uin and key:
        cookies = {"uin": "o" + uin, "qqmusic_key": key, "qm_keyst": key}
        set_bind(uin, cookies)
        return {"state": "ok", "uin": uin}
    state_map = {0: "waiting", 1: "scanned", 2: "waiting", 3: "expired"}
    return {"state": state_map.get(scan_state, "waiting"), "scanState": scan_state,
            "code": node.get("code"), "msg": data.get("msg") or ""}


@app.get("/api/qqapi/status")
def qqapi_status() -> Dict[str, Any]:
    """检查第三方后端是否在线，以及支持的扫码通道。"""
    if not QQAPI:
        return {"online": False, "channels": [], "reason": "未配置 QQM_QQAPI"}
    try:
        r = requests.get(f"{QQAPI}/login/channels", timeout=10).json()
        d = r.get("data") or {}
        return {"online": True, "channels": d.get("channels") or [],
                "sessionMode": d.get("sessionMode"), "configured": d.get("configured")}
    except Exception as exc:
        return {"online": False, "channels": [], "reason": str(exc)}


@app.get("/qr/start")
def qr_start(channel: str = "qqmusic") -> Dict[str, Any]:
    """扫码登录：自研协议实现（qqqr.py），不依赖第三方库。

    ① CreateQRCode(comm ct=23,cv=0) → qrcodeID + PNG
    ② 后台线程连 MQTT 订阅 management.qrcode_login/<id>
    ③ 收到 cookies 事件 → ④ Login 换 musickey → 写库
    """
    try:
        cli = qqqr.QqClient()
        qr = cli.create_qr()
        qid = qr.get("qrcodeID") or ""
        png = qr.get("png") or ""
        if not qid or not png:
            raise RuntimeError(f"CreateQRCode 无有效返回: code={qr.get('code')}")
        if not png.startswith("data:"):
            png = "data:image/png;base64," + png.split(",")[-1]

        token = secrets.token_urlsafe(12)
        sess = {
            "qrcodeID": qid,
            "status": "waiting",
            "uin": None,
            "error": None,
            "created": time.time(),
            "events": [],
            "lock": threading.Lock(),
        }
        _QR[token] = sess

        def on_event(ev):
            t = ev.get("type")
            with sess["lock"]:
                sess["events"].append(t)
            if t == "subscribed":
                sess["status"] = "ready"
            elif t == "scanned":
                sess["status"] = "scanned"
            elif t == "cookies":
                ck = ((ev.get("payload") or {}).get("cookies") or {})
                uin = ((ck.get("qqmusic_uin") or {}).get("value") or "")
                mqtt_token = ((ck.get("qqmusic_key") or {}).get("value") or "")
                if not uin or not mqtt_token:
                    sess["status"] = "error"
                    sess["error"] = "cookies 事件缺少 uin/token"
                    return
                try:
                    node = cli.exchange(qid, uin, mqtt_token)
                    d = node.get("data") or {}
                    musickey = d.get("musickey") or ""
                    real_uin = str(d.get("str_musicid") or d.get("musicid") or uin)
                    if musickey:
                        cookies = {"uin": "o" + real_uin, "qqmusic_key": musickey,
                                   "qm_keyst": musickey}
                        set_bind(real_uin, cookies)
                        sess["status"] = "ok"
                        sess["uin"] = real_uin
                    else:
                        sess["status"] = "error"
                        sess["error"] = f"换凭证失败 code={node.get('code')}"
                except Exception as exc:
                    sess["status"] = "error"
                    sess["error"] = str(exc)
            elif t in ("canceled", "timeout"):
                sess["status"] = "expired"
            elif t == "loginFailed":
                sess["status"] = "error"
                sess["error"] = "上游登录失败"

        def worker():
            try:
                qqqr.listen_events(qid, on_event, timeout=300)
            except Exception as exc:
                with sess["lock"]:
                    if sess["status"] not in ("ok", "expired"):
                        sess["status"] = "error"
                        sess["error"] = str(exc)

        threading.Thread(target=worker, daemon=True).start()
        return {"token": token, "png": png, "via": "self", "channel": "qqmusic"}
    except Exception as exc:
        print(f"[qr] 自研通道失败，回退 qqapi: {exc}", flush=True)

    # 兜底：第三方后端
    if QQAPI:
        try:
            k = requests.get(f"{QQAPI}/login/qr/key", timeout=20).json()
            key = (k.get("data") or {}).get("key") or (k.get("data") or {}).get("unikey")
            c = requests.get(f"{QQAPI}/login/qr/create",
                             params={"key": key, "qrimg": "true", "channel": channel},
                             timeout=30).json()
            data = c.get("data") or {}
            png = data.get("qrimg") or data.get("qrcode") or ""
            if not png.startswith("data:"):
                png = "data:image/png;base64," + png
            token = secrets.token_urlsafe(12)
            _QR[token] = {"backend": "qqapi", "key": key, "channel": channel,
                          "created": time.time(), "done": False}
            return {"token": token, "png": png, "via": "qqapi", "channel": channel}
        except Exception as exc:
            print(f"[qr] qqapi 也失败: {exc}", flush=True)

    raise HTTPException(502, "所有扫码通道都不可用")


@app.get("/qr/poll")
def qr_poll(token: str) -> Dict[str, Any]:
    item = _QR.get(token)
    if not item:
        return {"state": "expired", "msg": "二维码会话不存在，请重新获取"}

    # ── 自研通道 ──
    if item.get("qrcodeID"):
        st = item.get("status")
        if st == "ok":
            return {"state": "ok", "uin": item.get("uin")}
        if st == "scanned":
            return {"state": "scanned", "msg": "已扫码，请在手机上确认"}
        if st == "expired":
            return {"state": "expired", "msg": "二维码已过期，请重新生成"}
        if st == "error":
            return {"state": "error", "msg": item.get("error") or "登录失败"}
        return {"state": "waiting"}

    if item.get("done"):
        return item["result"]

    # ── qqapi 兜底 ──
    if item.get("backend") == "qqapi" and QQAPI:
        try:
            r = requests.get(f"{QQAPI}/login/qr/check", params={"key": item["key"]}, timeout=25)
            body = r.json()
        except Exception as exc:
            return {"state": "error", "msg": str(exc)}
        code = body.get("code")
        if code == 803:
            cookie_str = body.get("cookie") or (body.get("data") or {}).get("cookie") or ""
            cookies = parse_cookie_string(cookie_str)
            uin = (cookies.get("uin") or cookies.get("p_uin") or "").lstrip("o")
            if uin:
                set_bind(uin, cookies)
                result = {"state": "ok", "uin": uin}
                item["done"] = True
                item["result"] = result
                return result
            return {"state": "confirmed_no_key", "msg": "登录成功但没拿到 uin"}
        if code == 802:
            return {"state": "scanned", "msg": "已扫码，请在手机上确认"}
        if code == 800:
            return {"state": "expired", "msg": "二维码已过期，请重新生成"}
        return {"state": "waiting", "code": code, "msg": body.get("message") or ""}

    # ── 设备端 ──
    if os.environ.get("QQM_QR_VIA", "server") == "device":
        data = qqdevice.poll(token)
        if data.get("state") == "ok":
            set_bind(data.get("uin") or "", data.get("cookies") or {})
        return data

    # ── openmobile 兜底 ──
    data = item["session"].poll()
    if data.get("state") != "ok":
        return data
    result = finish_qr_login(item["session"])
    if result.get("state") == "ok":
        set_bind(result["uin"], result.get("cookies") or {})
    item["done"] = True
    item["result"] = result
    return result


# ---------------- 手机扫码授权（读取 adb CK） ----------------
def adb_read_cookies() -> Dict[str, Any]:
    import shutil
    import subprocess
    import tempfile
    adb = os.environ.get("QQM_ADB", "adb")
    serial = os.environ.get("QQM_SERIAL", "")
    base = [adb] + (["-s", serial] if serial else [])
    command = ("su -c 'cp /data/data/com.tencent.qqmusic/app_webview/Default/Cookies "
               "/data/local/tmp/ck.db; chmod 666 /data/local/tmp/ck.db'")
    subprocess.run(base + ["shell", command], check=True, capture_output=True, timeout=30)
    tmp = tempfile.mkdtemp()
    local = os.path.join(tmp, "ck.db")
    try:
        subprocess.run(base + ["pull", "/data/local/tmp/ck.db", local],
                       check=True, capture_output=True, timeout=30)
        conn = sqlite3.connect(local)
        rows = conn.execute("select name,value from cookies").fetchall()
        conn.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {name: value for name, value in rows if value}


def lan_host() -> str:
    env = os.environ.get("QQM_PUBLIC_HOST", "").strip()
    if env:
        return env
    import socket
    try:
        sk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sk.connect(("8.8.8.8", 80))
        ip = sk.getsockname()[0]
        sk.close()
    except OSError:
        ip = "127.0.0.1"
    return f"{ip}:{os.environ.get('PORT', '8770')}"


@app.get("/qr2/start")
def qr2_start() -> Dict[str, Any]:
    token = secrets.token_urlsafe(12)
    _QR_SITE[token] = {"created": time.time(), "done": False}
    return {"token": token, "url": f"/qr2/approve?token={token}"}


@app.get("/qr2/png")
def qr2_png(token: str) -> Dict[str, Any]:
    if qrcode is None:
        raise HTTPException(500, "缺少 qrcode 依赖")
    url = f"http://{lan_host()}/qr2/approve?token={token}"
    img = qrcode.make(url)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return {"png": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode(), "url": url}


@app.get("/qr2/approve")
def qr2_approve(token: str) -> Response:
    item = _QR_SITE.get(token)
    if not item:
        return Response("二维码已失效，请回电脑重新生成", status_code=410)
    try:
        cookies = adb_read_cookies()
        uin = (cookies.get("uin") or cookies.get("p_uin") or "").lstrip("o")
        if not uin:
            raise ValueError("手机 Cookie 没有 uin")
        set_bind(uin, cookies)
        item["done"] = True
        item["uin"] = uin
        text = f"已授权，账号 {uin} 的 CK 已保存。电脑端会自动刷新。"
    except Exception as exc:
        text = f"读取手机 CK 失败：{exc}"
    return Response(f"<meta charset=utf-8><body style='background:#0b0d12;color:#eee;font-family:system-ui;"
                    f"display:grid;place-items:center;height:100vh'><div>{text}</div></body>",
                    media_type="text/html")


@app.get("/qr2/poll")
def qr2_poll(token: str) -> Dict[str, Any]:
    item = _QR_SITE.get(token)
    if not item:
        return {"state": "expired"}
    return {"state": "ok" if item.get("done") else "waiting", "uin": item.get("uin", "")}


@app.get("/login")
def login_page() -> RedirectResponse:
    return RedirectResponse("/", status_code=302)


@app.get("/")
def index() -> Response:
    """Serve index.html with cache-busting version on static assets."""
    html_path = ROOT / "templates" / "index.html"
    html = html_path.read_text(encoding="utf-8")
    for asset in ("static/app.js", "static/style.css", "static/blank.svg"):
        p = ROOT / asset
        if p.exists():
            version = str(int(p.stat().st_mtime))
            html = html.replace(f'"/{asset}"', f'"/{asset}?v={version}"')
    return HTMLResponse(html, headers={"Cache-Control": "no-cache, must-revalidate"})


@app.get("/favicon.ico")
def favicon() -> Response:
    return Response(status_code=204)


@app.get("/health")
def health() -> Dict[str, Any]:
    bind = get_bind()
    return {"ok": True, "version": app.version, "uin": bind.get("uin", ""), "bound": bool(bind)}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8770")))
