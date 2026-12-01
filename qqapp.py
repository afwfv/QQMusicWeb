"""qqapp.py —— 按 **QQ 音乐 App 原生协议** 重新实现 qq-music-api 的接口。

为什么这么做
------------
第三方包 ``@yakult-green-tea/qq-music-api`` 是 Node 进程，走的是它自己的一套上游封装；
本项目已字节级逆向出 App 的 ``musicu.fcg`` 协议（MER sign/mask + TEA + zlib 帧），
所以这里用**同一协议**直接实现同样的接口，少一个进程、少一层黑盒，也能用上全 18 档音质。

协议层（已在 qqmusic_sdk.py 中字节级验证）
------------------------------------------
* 请求：``POST https://u6.y.qq.com/cgi-bin/musicu.fcg``
* 头：``sign`` / ``mask``（MER.calc = HMAC-SHA1(key=9FF169D646A3) 取位 + TEA-ECB + XOR 链）
      ``M-Encoding: m1``，body = 5 随机字节 + zlib(envelope)
* 签名串 custom = ``ct&versionCode&uid&uin&now_ms&OpenUDID&android``
* 响应：Brotli / zlib / JSON 三种都可能

身份
----
设备身份取 comm.json（OnePlus LE2100 模板）；账号字段（``qq`` / ``authst``）用当前绑定 CK 覆盖。
实测 uid 不参与校验，故可复用模板 uid。

接口对照（module / method 均为实机验证可用的组合）
--------------------------------------------------
search            music.search.SearchCgiService / DoSearchForQQMusicDesktop
song detail       music.pf_song_detail_svr / get_song_detail_yqq
lyric             music.musichallSong.PlayLyricInfo / GetPlayLyricInfo
playlist          music.srfDissInfo.DissInfo / CgiGetDiss
album             music.musichallAlbum.AlbumInfoServer / GetAlbumDetail
                  music.musichallAlbum.AlbumSongList / GetAlbumSongList
artist            music.UnifiedHomepage.UnifiedHomepageSrv / GetHomepageHeader
                  musichall.song_list_server / GetSingerSongList
recommend         music.playlist.PlaylistSquare / GetRecommendFeed
toplists          music.musicToplist.Toplist / GetAll
toplist songs     music.musicToplist.Toplist / GetDetail
daily             music.recommend.TrackRelationServer / GetRadarSong
my playlists      music.musicasset.PlaylistBaseRead / GetPlaylistByUin
liked             music.srfDissInfo.DissInfo / CgiGetDiss (dirid=201)
mv search         music.search.SearchCgiService / DoSearchForQQMusicDesktop (search_type=4)

外网 CGI（App 自身也用它做歌单广场，非 musicu）
--------------------------------------------------
categories        https://c.y.qq.com/splcloud/fcgi-bin/fcg_get_diss_tag_conf.fcg
category lists    https://c.y.qq.com/splcloud/fcgi-bin/fcg_get_diss_by_tag.fcg
artist albums     https://c.y.qq.com/v8/fcg-bin/fcg_v8_singer_album.fcg
"""
from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

import requests

import qqlogin
import qqmusic_sdk as sdk

ROOT = Path(__file__).resolve().parent
DB_PATH = os.environ.get("QQM_DB", str(ROOT / "users.db"))
COMM_FILE = os.environ.get("QQM_COMM", str(ROOT / "comm.json"))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

_lock = threading.Lock()
_clients: Dict[tuple, sdk.QQMusicClient] = {}
_device_template: Dict[str, Any] = {}


# ───────────────────────── 身份 ─────────────────────────
def _load_template() -> Dict[str, Any]:
    global _device_template
    if _device_template:
        return _device_template
    try:
        raw = json.loads(Path(COMM_FILE).read_text(encoding="utf-8"))
        _device_template = dict(raw.get("comm") or raw)
    except Exception:
        _device_template = {}
    return _device_template


def bind() -> Dict[str, Any]:
    """当前绑定的账号（uin + cookies）。"""
    if not Path(DB_PATH).exists():
        return {}
    try:
        conn = sqlite3.connect(DB_PATH)
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "select uin, cookies from qqbind where length(uin)>0 "
            "order by case when username='__global' then 0 else 1 end, updated desc limit 1"
        ).fetchone()
        conn.close()
        if not row:
            return {}
        return {"uin": row["uin"], "cookies": json.loads(row["cookies"] or "{}")}
    except Exception:
        return {}


def comm() -> Dict[str, Any]:
    """设备模板 + 当前账号 → 可用于签名的 comm。"""
    c = dict(_load_template())
    b = bind()
    ck = b.get("cookies") or {}
    uin = (ck.get("uin") or b.get("uin") or "").lstrip("o")
    key = ck.get("qqmusic_key") or ck.get("qm_keyst") or ""
    if uin:
        c["qq"] = uin
    if key:
        c["authst"] = key
    return c


def client() -> sdk.QQMusicClient:
    c = comm()
    ck = (bind().get("cookies") or {})
    sig = (str(c.get("qq")), str(c.get("authst"))[:16])
    with _lock:
        cli = _clients.get(sig)
        if cli is None:
            cli = sdk.QQMusicClient(c, timeout=15.0, retries=1)
            _clients.clear()          # 只保留当前账号
            _clients[sig] = cli
        return cli


def _node(resp: Dict[str, Any], module: str, method: str) -> Dict[str, Any]:
    node = resp.get(f"{module}.{method}")
    if isinstance(node, dict):
        return node
    node = resp.get("req_0")
    return node if isinstance(node, dict) else {}


def call(module: str, method: str, param: Dict[str, Any], prefer_user: bool = False) -> Dict[str, Any]:
    """原生优先；需要账号权益的接口可 H5 优先。两条都失败返回 {}。"""
    b = bind()
    order = ("user", "native") if prefer_user else ("native", "user")
    for ch in order:
        try:
            if ch == "native":
                node = _node(client().call(module, method, param, raise_on_error=False), module, method)
            elif b.get("cookies"):
                node = _node(qqlogin.h5_call(b["cookies"], module, method, param), module, method)
            else:
                continue
            if node and int(node.get("code") or 0) in (0, 200):
                return node
        except Exception:
            continue
    return {}


def cgi(url: str, params: Dict[str, Any]) -> Dict[str, Any]:
    try:
        r = requests.get(url, params=params,
                         headers={"Referer": "https://y.qq.com/", "User-Agent": UA}, timeout=20)
        return r.json() or {}
    except Exception:
        return {}


# ───────────────────────── 归一化 ─────────────────────────
def _singer_name(x: Any) -> str:
    if isinstance(x, str):
        return x
    if isinstance(x, dict):
        return x.get("name") or x.get("singerName") or x.get("title") or ""
    if isinstance(x, list):
        return "、".join(_singer_name(i) for i in x if i)
    return ""


def song_item(row: Any) -> Dict[str, Any]:
    if not isinstance(row, dict):
        return {}
    row = row.get("songInfo") or row.get("track_info") or row
    album = row.get("album") if isinstance(row.get("album"), dict) else {}
    file_ = row.get("file") if isinstance(row.get("file"), dict) else {}
    mid = row.get("mid") or row.get("songmid") or ""
    return {
        "mid": mid,
        "id": row.get("id") or row.get("songid"),
        "name": row.get("name") or row.get("title") or row.get("songname") or "",
        "singer": _singer_name(row.get("singer") or row.get("singerName")),
        "album": album.get("name") or row.get("albumname") or "",
        "album_mid": album.get("mid") or row.get("albummid") or "",
        # 拼 vkey 文件名必须用 media_mid，不是 songmid（逆向实测）
        "media_mid": file_.get("media_mid") or row.get("media_mid") or mid,
        "interval": row.get("interval") or row.get("duration") or 0,
    }


def song_items(rows: Any) -> List[Dict[str, Any]]:
    out, seen = [], set()
    for r in rows if isinstance(rows, list) else []:
        s = song_item(r)
        if s.get("mid") and s["mid"] not in seen:
            seen.add(s["mid"])
            out.append(s)
    return out


def _playlist(x: Dict[str, Any]) -> Dict[str, Any]:
    cover = x.get("cover") if isinstance(x.get("cover"), dict) else {}
    creator = x.get("creator") if isinstance(x.get("creator"), dict) else {}
    return {
        "dissid": x.get("tid") or x.get("dissid") or x.get("dirId"),
        "title": x.get("title") or x.get("dissname") or x.get("dirName") or "",
        "cover": (cover.get("medium_url") or cover.get("default_url")
                  or x.get("picurl") or x.get("imgurl") or "").replace("http://", "https://"),
        "nick": creator.get("nick") or x.get("nick") or "",
        "songCount": x.get("song_cnt") or x.get("songnum") or x.get("songNum"),
        "listen": x.get("play_cnt") or x.get("listennum"),
        "desc": (x.get("desc") or "")[:400],
    }


def parse_lrc(raw: str) -> List[Dict[str, Any]]:
    text = raw or ""
    if text and not text.lstrip().startswith("["):
        try:
            text = base64.b64decode(text).decode("utf-8", "ignore")
        except Exception:
            pass
    out = []
    for line in text.splitlines():
        m = re.match(r"\[(\d+):(\d+)(?:[.:](\d+))?\](.*)", line)
        if not m:
            continue
        body = m.group(4).strip()
        if not body:
            continue
        out.append({"time": int(m.group(1)) * 60 + int(m.group(2)) + float("0." + (m.group(3) or "0")),
                    "text": body})
    return out


# ───────────────────────── 搜索 ─────────────────────────
_SEARCH_TYPE = {"song": 0, "singer": 1, "album": 2, "playlist": 3, "mv": 4}


def search(keyword: str, type: str = "song", page: int = 1, limit: int = 30) -> Dict[str, Any]:
    kind = _SEARCH_TYPE.get(type, 0)
    node = call("music.search.SearchCgiService", "DoSearchForQQMusicDesktop",
                {"query": keyword, "num_per_page": limit, "page_num": page, "search_type": kind})
    body = ((node.get("data") or {}).get("body")) or {}
    key = {0: "song", 1: "singer", 2: "album", 3: "songlist", 4: "mv"}[kind]
    rows = (body.get(key) or {}).get("list") or []
    total = (body.get(key) or {}).get("totalNum")
    if kind == 0:
        items = song_items(rows)
    elif kind == 1:
        items = [{"mid": x.get("mid") or x.get("singerMID"),
                  "name": x.get("name") or x.get("singerName") or "",
                  "avatar": x.get("pic") or x.get("singerPic") or ""} for x in rows]
    elif kind == 2:
        items = [{"mid": x.get("mid") or x.get("albumMID"),
                  "name": x.get("name") or x.get("albumName") or "",
                  "singer": _singer_name(x.get("singer_list") or x.get("singer")),
                  "cover": (x.get("pic") or "").replace("http://", "https://")} for x in rows]
    elif kind == 3:
        items = [_playlist({"tid": x.get("dissid") or x.get("tid"),
                            "title": x.get("dissname") or x.get("title"),
                            "cover": {"default_url": x.get("imgurl") or x.get("pic")},
                            "creator": {"nick": x.get("creator", {}).get("name")
                                        if isinstance(x.get("creator"), dict) else ""},
                            "song_cnt": x.get("song_count"),
                            "play_cnt": x.get("listennum")}) for x in rows]
    else:
        items = [_mv(x) for x in rows]
    return {"total": total, "more": bool(total and page * limit < total), "items": items}


def suggest(keyword: str) -> Dict[str, Any]:
    # 搜索建议走 H5 CGI（musicu 没有稳定对应方法）
    d = cgi("https://c.y.qq.com/splcloud/fcgi-bin/smartbox_new.fcg",
            {"key": keyword, "format": "json", "g_tk": 5381, "inCharset": "utf-8",
             "outCharset": "utf-8", "notice": 0, "platform": "yqq", "needNewCode": 0})
    data = d.get("data") or {}
    out: List[str] = []
    # 结构是 data.{song,singer,album,mv}.itemlist，按歌→歌手→专辑→MV 排
    for key in ("song", "singer", "album", "mv"):
        for it in ((data.get(key) or {}).get("itemlist") or []):
            name = it.get("name") or it.get("title")
            if name and len(name) <= 40 and name not in out:
                out.append(name)
    return {"suggestions": out[:12]}


def _mv(x: Dict[str, Any]) -> Dict[str, Any]:
    singers = x.get("singer_list") or x.get("singers") or []
    return {
        "vid": x.get("v_id") or x.get("vid"),
        "name": x.get("mv_name") or x.get("name") or x.get("title") or "",
        "singer": _singer_name(singers) or re.sub(r"</?em>", "", x.get("singerName_hilight") or ""),
        "cover": (x.get("mv_pic_url") or x.get("cover") or "").replace("http://", "https://"),
        "duration": x.get("duration"),
        "listen": x.get("play_count") or x.get("playCount"),
    }


# ───────────────────────── 歌曲 / 歌词 ─────────────────────────
def song_detail(mid: str) -> Dict[str, Any]:
    node = call("music.pf_song_detail_svr", "get_song_detail_yqq", {"song_mid": mid})
    return song_item(((node.get("data") or {}).get("track_info")) or {})


def lyric(mid: str) -> Dict[str, Any]:
    node = call("music.musichallSong.PlayLyricInfo", "GetPlayLyricInfo", {"songMid": mid})
    d = node.get("data") or {}
    raw = d.get("lyric") or ""
    return {"raw": raw, "lines": parse_lrc(raw), "trans": parse_lrc(d.get("trans") or "")}


# ───────────────────────── 歌单 / 专辑 / 歌手 ─────────────────────────
def playlist_detail(dissid: str, limit: int = 1000) -> Dict[str, Any]:
    rows, meta, begin = [], {}, 0
    while begin < limit:
        node = call("music.srfDissInfo.DissInfo", "CgiGetDiss", {
            "disstid": int(dissid), "dirid": 0, "tag": True, "song_begin": begin,
            "song_num": min(100, limit - begin), "userinfo": True, "orderlist": True})
        d = node.get("data") or {}
        meta = meta or (d.get("dirinfo") or {})
        batch = d.get("songlist") or []
        rows.extend(batch)
        if len(batch) < 100:
            break
        begin += len(batch)
    creator = meta.get("creator") if isinstance(meta.get("creator"), dict) else {}
    return {"dissid": dissid, "title": meta.get("title") or "",
            "cover": (meta.get("picurl") or "").replace("http://", "https://"),
            "nick": creator.get("nick") or meta.get("nick") or "",
            "desc": (meta.get("desc") or "")[:600],
            "items": song_items(rows)}


def album_detail(albummid: str, limit: int = 300) -> Dict[str, Any]:
    info = (call("music.musichallAlbum.AlbumInfoServer", "GetAlbumDetail",
                 {"albumMid": albummid}).get("data") or {})
    basic = info.get("basicInfo") or info
    songs = (call("music.musichallAlbum.AlbumSongList", "GetAlbumSongList",
                  {"albumMid": albummid, "begin": 0, "num": limit}).get("data") or {})
    return {"mid": albummid,
            "name": basic.get("albumName") or basic.get("name") or "",
            "singer": _singer_name(info.get("singer") or basic.get("singer")),
            "publish": basic.get("publishDate") or "",
            "desc": (basic.get("desc") or "")[:600],
            "cover": f"https://y.gtimg.cn/music/photo_new/T002R500x500M000{albummid}.jpg",
            "items": song_items(songs.get("songList") or [])}


def artist_detail(mid: str, limit: int = 60) -> Dict[str, Any]:
    hdr = (call("music.UnifiedHomepage.UnifiedHomepageSrv", "GetHomepageHeader",
                {"SingerMid": mid}).get("data") or {})
    info = hdr.get("Info") or {}
    base = info.get("BaseInfo") or {}
    songs = (call("musichall.song_list_server", "GetSingerSongList",
                  {"singerMid": mid, "order": 1, "number": limit, "begin": 0}).get("data") or {})
    return {"mid": mid,
            "name": base.get("Name") or base.get("name") or "",
            "avatar": (base.get("Avatar") or "").replace("http://", "https://"),
            "fans": info.get("FansNum"),
            "desc": (base.get("Desc") or "")[:400],
            "items": song_items(songs.get("songList") or [])}


def artist_albums(singermid: str, limit: int = 30, page: int = 1) -> Dict[str, Any]:
    d = cgi("https://c.y.qq.com/v8/fcg-bin/fcg_v8_singer_album.fcg",
            {"singermid": singermid, "order": 1, "begin": (page - 1) * limit,
             "num": limit, "format": "json"})
    rows = (d.get("data") or {}).get("list") or []
    return {"items": [{"mid": x.get("album_mid") or x.get("albummid"),
                       "name": x.get("album_name") or x.get("albumname") or "",
                       "publish": x.get("pub_time") or "",
                       "cover": f"https://y.gtimg.cn/music/photo_new/T002R300x300M000"
                                f"{x.get('album_mid') or x.get('albummid')}.jpg"} for x in rows]}


# ───────────────────────── 推荐 / 榜单 / 分类 ─────────────────────────
def recommend_playlists(page: int = 1, limit: int = 12) -> Dict[str, Any]:
    node = call("music.playlist.PlaylistSquare", "GetRecommendFeed",
                {"From": (page - 1) * limit, "Size": limit})
    out = []
    for it in (node.get("data") or {}).get("List") or []:
        basic = ((it.get("Playlist") or {}).get("basic")) or {}
        out.append(_playlist(basic))
    return {"items": out}


def toplists() -> Dict[str, Any]:
    node = call("music.musicToplist.Toplist", "GetAll", {})
    out = []
    for g in (node.get("data") or {}).get("group") or []:
        for t in g.get("toplist") or []:
            out.append({"id": t.get("topId"),
                        "title": t.get("title") or "",
                        "cover": (t.get("frontPicUrl") or t.get("headPicUrl") or "").replace("http://", "https://"),
                        "group": g.get("groupName") or ""})
    return {"items": out}


def toplist_songs(top_id: str, limit: int = 100) -> Dict[str, Any]:
    node = call("music.musicToplist.Toplist", "GetDetail",
                {"topId": int(top_id), "offset": 0, "num": min(limit, 300), "withTags": False})
    d = node.get("data") or {}
    return {"items": song_items(d.get("songInfoList") or node.get("songInfoList") or [])}


def new_songs(limit: int = 30) -> Dict[str, Any]:
    return toplist_songs("27", limit)      # 27 = 新歌榜


def categories() -> Dict[str, Any]:
    d = cgi("https://c.y.qq.com/splcloud/fcgi-bin/fcg_get_diss_tag_conf.fcg", {"format": "json"})
    out = []
    for g in ((d.get("data") or {}).get("categories") or []):
        for it in g.get("items") or []:
            out.append({"id": it.get("categoryId"),
                        "name": it.get("categoryName") or "",
                        "group": g.get("categoryGroupName") or ""})
    return {"items": out}


def category_playlists(category_id: str = "10000000", page: int = 1, limit: int = 30) -> Dict[str, Any]:
    start = (page - 1) * limit
    d = cgi("https://c.y.qq.com/splcloud/fcgi-bin/fcg_get_diss_by_tag.fcg",
            {"categoryId": category_id, "sortId": 5, "sin": start, "ein": start + limit - 1,
             "picmid": 1, "format": "json"})
    data = d.get("data") or {}
    rows = data.get("list") or []
    return {"total": data.get("sum"),
            "items": [_playlist({"tid": x.get("dissid"), "title": x.get("dissname"),
                                 "cover": {"default_url": x.get("imgurl")},
                                 "creator": {"nick": x.get("creator", {}).get("name")
                                             if isinstance(x.get("creator"), dict) else ""},
                                 "song_cnt": x.get("listennum"),
                                 "play_cnt": x.get("listennum")}) for x in rows]}


# ───────────────────────── 账号 ─────────────────────────
def user_playlists(limit: int = 60) -> Dict[str, Any]:
    uin = (bind().get("uin") or "").lstrip("o")
    if not uin:
        return {"items": []}
    node = call("music.musicasset.PlaylistBaseRead", "GetPlaylistByUin",
                {"uin": uin}, prefer_user=True)
    rows = (node.get("data") or {}).get("v_playlist") or []
    return {"items": [_playlist(x) for x in rows][:limit]}


def user_liked(limit: int = 300) -> Dict[str, Any]:
    node = call("music.srfDissInfo.DissInfo", "CgiGetDiss",
                {"dirid": 201, "tag": True, "song_begin": 0, "song_num": min(limit, 1000),
                 "userinfo": True, "orderlist": True}, prefer_user=True)
    return {"items": song_items((node.get("data") or {}).get("songlist") or [])}


def user_daily(limit: int = 40) -> Dict[str, Any]:
    node = call("music.recommend.TrackRelationServer", "GetRadarSong",
                {"Page": 1, "ReqType": 0, "FavSongs": [], "EntranceSongs": []}, prefer_user=True)
    ids = (node.get("data") or {}).get("RecommendSongIds") or []
    out: List[Dict[str, Any]] = []
    for sid in ids[:limit]:
        detail = call("music.pf_song_detail_svr", "get_song_detail_yqq", {"song_id": sid})
        s = song_item(((detail.get("data") or {}).get("track_info")) or {})
        if s.get("mid"):
            out.append(s)
    return {"items": out}


def user_status() -> Dict[str, Any]:
    b = bind()
    if not b.get("cookies"):
        return {"logged_in": False, "profile": {}}
    node = call("music.UserInfo.userInfoServer", "GetLoginUser", {})
    d = node.get("data") or {}
    nick = d.get("nick") or d.get("nickname") or ""
    uin = (b.get("uin") or "").lstrip("o")
    return {"logged_in": bool(nick or uin), "profile": {"nick": nick or uin, "uin": uin}}
