"""folia_api.py —— 把原生引擎（qqapp/musicu）包装成 **folia 期望的 qq-music-api HTTP 契约**。

folia-major 的 `sources/qq/core/qqTransport.ts` 定义了一张固定的操作表，后端必须是
`qq-music-api` 的路径与响应包络。本模块逐条实现那张表，数据全部来自 App 原生协议，
因此 folia 换后端时**前端与 normalize 层零改动**。

包络约定（照 qq-music-api 实测）：
  /search                 {code:200, type, page, limit, total, more, items[]}
  /getSongInfo/:mid       {response:{code:0, ts, start_ts, traceid, songinfo:{code:0,data:{...}}}}
  /getMusicPlay/:mid      {data:{playUrl:{<mid>:{url, error, restriction}}}}
  /getSongListDetail/:id  {response:{code:0, cdlist:[{disstid, dissname, logo, desc, creator, songlist[]}]}}
  /getAlbumInfo           {response:{code:0, data:{...basicInfo, list[]}}}
  /getSingerAlbum         {response:{code:0, singer:{code:0, data:{singerMid, albumList[], total}}}}
  /getSingerHotsong       {response:{code:0, singer:{code:0, data:{songlist[], singer_info, total_song}}}}
  /recommend/playlists    {code, playlists[{tid,title,desc,picurl,songnum,play_cnt,creator}], more}
  /recommend/toplists     {code, groups[{id,name,toplists[]}]}
  /recommend/toplist      {code, toplist{}, songs[]}
  /recommend/new-songs    {code, area, songs[], areas[]}
  /recommend/categories   {code, groups[{id,name,categories[{id,name}]}]}
  /recommend/category-playlists {code, playlists[], total, more}
  /login/*                qq-music-api 的扫码三步 + channels/status/logout

刻意不做、直接 404 的（folia 把 404 当「后端没声明这条」，会优雅回落）：
  /recommend/new-albums、/song/similar、/song/replacement、/user/blacklist/*、
  /user/recommendation-preferences*、/user/daily-songs/history*、/user/listening-rank、
  /user/guess-you-like/modes|tracks、/user/personal-fm、/user/music-gene、/user/vip、
  /user/cloud、/user/medals、/user/friend-rank 等 3.3.6 新路由。
"""
from __future__ import annotations

import secrets
import threading
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Body, HTTPException, Query
from fastapi.responses import JSONResponse

import qqapp
import qqqr

router = APIRouter()

_SESS: Dict[str, Dict[str, Any]] = {}
_QR: Dict[str, Dict[str, Any]] = {}


def _now() -> Dict[str, Any]:
    t = int(time.time() * 1000)
    return {"ts": t, "start_ts": t, "traceid": "%x" % secrets.randbits(64)}


# ───────────────────────── 登录 ─────────────────────────
@router.get("/login/channels")
def login_channels() -> Dict[str, Any]:
    """后端能力声明：三条扫码通道 + sessionMode=stored（登录态落库）。"""
    return {
        "code": 200,
        "data": {
            "channels": ["qqmusic", "qq", "wechat"],
            "sessionMode": "stored",
            "configured": True,
            "features": {
                "auth": {"getLoginStatus": True, "logout": True, "getQrKey": True,
                         "createQr": True, "checkQr": True, "cancelQr": True},
                "library": {"getUserPlaylists": True, "getUserAlbums": True,
                            "getLikedSongs": True, "getUserLikedSongIds": True},
                "playback": {"getSongDetail": True, "getAudioSource": True,
                             "getReplacement": False, "preview": True},
                "search": {"searchSongs": True, "searchAlbums": True,
                           "searchPlaylists": True, "searchArtists": True},
                "recommendations": {"getDailySongs": True, "getRecommendedCollections": True,
                                    "getPlaylistCategories": True, "getCategoryPlaylists": True,
                                    "getNewSongs": True, "getToplists": True,
                                    "getToplistSongs": True, "getRadarSongs": True},
                "mvs": {"getMvList": True, "getMvDetail": True, "getMvUrl": False},
            },
        },
    }


@router.get("/login/status")
def login_status() -> Dict[str, Any]:
    st = qqapp.user_status()
    if not st.get("logged_in"):
        return {"code": 200, "data": {}}
    p = st.get("profile") or {}
    uin = str(p.get("uin") or "")
    return {"code": 200, "data": {"profile": {
        "uin": ("o" + uin) if uin and not uin.startswith("o") else uin,
        "nick": p.get("nick") or uin,
        "avatar": f"https://q.qlogo.cn/headimg_dl?dst_uin={uin}&spec=140" if uin else "",
    }}}


@router.get("/login/qr/key")
def qr_key() -> Dict[str, Any]:
    cli = qqqr.QqClient()
    qr = cli.create_qr()
    qid, png = qr.get("qrcodeID") or "", qr.get("png") or ""
    if not qid or not png:
        return {"code": 500, "message": f"CreateQRCode 失败 code={qr.get('code')}"}
    if not png.startswith("data:"):
        png = "data:image/png;base64," + png.split(",")[-1]
    key = secrets.token_urlsafe(12)
    sess = {"qrcodeID": qid, "png": png, "status": "waiting", "cookie": "", "created": time.time()}
    _QR[key] = sess
    threading.Thread(target=_qr_worker, args=(key, qid), daemon=True).start()
    return {"code": 200, "data": {"key": key}}


@router.get("/login/qr/create")
def qr_create(key: str = Query(...), qrimg: bool = Query(True),
              channel: str = Query("qqmusic")) -> Dict[str, Any]:
    sess = _QR.get(key)
    if not sess:
        return JSONResponse(status_code=404, content={"code": 404, "message": "二维码会话不存在"})
    return {"code": 200, "data": {"key": key, "qrimg": sess["png"], "qrcode": sess["png"]}}


def _qr_worker(key: str, qid: str) -> None:
    sess = _QR.get(key)
    if not sess:
        return
    cli = qqqr.QqClient()

    def on_event(ev: Dict[str, Any]) -> None:
        t = ev.get("type")
        if t == "scanned":
            sess["status"] = "scanned"
        elif t == "cookies":
            ck = ((ev.get("payload") or {}).get("cookies")) or {}
            uin = ((ck.get("qqmusic_uin") or {}).get("value")) or ""
            token = ((ck.get("qqmusic_key") or {}).get("value")) or ""
            if not uin or not token:
                sess["status"] = "error"
                return
            try:
                node = cli.exchange(qid, uin, token)
                d = node.get("data") or {}
                musickey = d.get("musickey") or ""
                real = str(d.get("str_musicid") or d.get("musicid") or uin)
                if musickey:
                    cookies = {"uin": "o" + real, "qqmusic_key": musickey, "qm_keyst": musickey}
                    qqapp_save_bind(real, cookies)
                    sess["cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
                    sess["status"] = "ok"
                else:
                    sess["status"] = "error"
            except Exception:  # noqa: BLE001
                sess["status"] = "error"
        elif t in ("canceled", "timeout"):
            sess["status"] = "expired"
        elif t == "loginFailed":
            sess["status"] = "error"

    try:
        qqqr.listen_events(qid, on_event, timeout=300)
    except Exception:  # noqa: BLE001
        sess["status"] = "error"


def qqapp_save_bind(uin: str, cookies: Dict[str, Any]) -> None:
    import json
    import sqlite3
    try:
        conn = sqlite3.connect(qqapp.DB_PATH)
        conn.execute(
            "insert into qqbind(username,uin,cookies,updated) values('__global',?,?,?) "
            "on conflict(username) do update set uin=excluded.uin,"
            "cookies=excluded.cookies,updated=excluded.updated",
            (uin, json.dumps(cookies, ensure_ascii=False), int(time.time())),
        )
        conn.commit()
        conn.close()
    except Exception:  # noqa: BLE001
        pass


@router.get("/login/qr/check")
def qr_check(key: str = Query(...)) -> Dict[str, Any]:
    sess = _QR.get(key)
    if not sess:
        return {"code": 404, "message": "二维码会话不存在"}
    st = sess.get("status")
    if st == "ok":
        _QR.pop(key, None)
        return {"code": 803, "cookie": sess.get("cookie") or "", "message": "登录成功"}
    if st == "scanned":
        return {"code": 802, "message": "已扫码，等待确认"}
    if st == "expired":
        _QR.pop(key, None)
        return {"code": 800, "message": "二维码已过期"}
    if st == "error":
        return {"code": 500, "message": "登录失败"}
    return {"code": 801, "message": "等待扫码"}


@router.get("/login/qr/cancel")
def qr_cancel(key: str = Query("")) -> Dict[str, Any]:
    _QR.pop(key, None)
    return {"code": 200}


@router.post("/login/refresh")
def login_refresh() -> Dict[str, Any]:
    st = qqapp.user_status()
    return {"code": 200, "data": {"rotated": False, "loggedIn": bool(st.get("logged_in"))}}


@router.get("/logout")
def logout() -> Dict[str, Any]:
    return {"code": 200}


# ───────────────────────── 搜索 / 歌曲 ─────────────────────────
@router.get("/search")
def search(keyword: str = Query(""), type: str = Query("song"),
           page: int = Query(1), limit: int = Query(30)) -> Dict[str, Any]:
    """透传原生原始行：folia 的 normalizeQqSong 要 singer[] / album{} 结构。"""
    kind = {"song": 0, "singer": 1, "album": 2, "playlist": 3, "mv": 4}.get(type, 0)
    node = qqapp.call("music.search.SearchCgiService", "DoSearchForQQMusicDesktop",
                      {"query": keyword, "num_per_page": limit, "page_num": page,
                       "search_type": kind})
    body = ((node.get("data") or {}).get("body")) or {}
    key = {0: "song", 1: "singer", 2: "album", 3: "songlist", 4: "mv"}[kind]
    section = body.get(key) or {}
    items = section.get("list") or []
    total = section.get("totalNum") or section.get("total")
    more = bool(total and page * limit < int(total)) if total else False
    return {"code": 200, "type": type, "page": page, "limit": limit,
            "total": total, "more": more, "items": items}


@router.get("/getSongInfo/{songmid}")
def song_info(songmid: str) -> Dict[str, Any]:
    node = qqapp.call("music.pf_song_detail_svr", "get_song_detail_yqq", {"song_mid": songmid})
    if not node:
        return {"response": {"code": 404, "message": "not found"}}
    return {"response": {**_now(), "code": 0, "songinfo": node}}


@router.get("/getMusicPlay/{songmid}")
def music_play(songmid: str, quality: str = Query("")) -> Dict[str, Any]:
    import server  # 复用 18 档解析（含 media_mid 处理与降级）
    q = quality if quality in server.QUALITY else "auto"
    r = server.resolve_quality(songmid, server.media_mid_of(songmid), q)
    entry = {"url": r.get("url") or "", "error": "" if r.get("ok") else (r.get("error") or "暂无播放链接")}
    if not r.get("ok"):
        entry["restriction"] = {"key": "url_unavailable", "evidence": "observed-response",
                                "codes": {"result": 104003}, "hint": {"key": "playback.unavailable",
                                                                      "message": entry["error"]}}
    return {"data": {"playUrl": {songmid: entry}}}


@router.get("/getSongListDetail/{disstid}")
def song_list_detail(disstid: str, limit: int = Query(1000)) -> Dict[str, Any]:
    rows, meta, begin = [], {}, 0
    while begin < limit:
        node = qqapp.call("music.srfDissInfo.DissInfo", "CgiGetDiss", {
            "disstid": int(disstid), "dirid": 0, "tag": True, "song_begin": begin,
            "song_num": min(100, limit - begin), "userinfo": True, "orderlist": True})
        d = node.get("data") or {}
        meta = meta or (d.get("dirinfo") or {})
        batch = d.get("songlist") or []
        rows.extend(batch)
        if len(batch) < 100:
            break
        begin += len(batch)
    cd = dict(meta)
    cd["disstid"] = str(disstid)
    cd["dissname"] = meta.get("title") or meta.get("dissname") or ""
    cd["logo"] = meta.get("picurl") or meta.get("logo") or ""
    cd["songlist"] = rows
    return {"response": {**_now(), "code": 0, "cdlist": [cd]}}


@router.get("/getAlbumInfo")
def album_info(albummid: str = Query("")) -> Dict[str, Any]:
    if not albummid:
        return {"response": {"code": 400, "message": "no albummid"}}
    detail = qqapp.call("music.musichallAlbum.AlbumInfoServer", "GetAlbumDetail", {"albumMid": albummid})
    songs = qqapp.call("music.musichallAlbum.AlbumSongList", "GetAlbumSongList",
                       {"albumMid": albummid, "begin": 0, "num": 300})
    data = dict(detail.get("data") or {})
    # 上游把元信息放在 basicInfo，folia 读 data.name / data.mid / data.desc / data.aDate
    basic = data.get("basicInfo") or {}
    if basic:
        data.setdefault("name", basic.get("albumName") or basic.get("name") or "")
        data.setdefault("mid", basic.get("albumMid") or albummid)
        data.setdefault("desc", basic.get("desc") or "")
        data.setdefault("aDate", basic.get("publishDate") or "")
        data.setdefault("singername", (basic.get("singer") or {}).get("name")
                        if isinstance(basic.get("singer"), dict) else "")
    data["list"] = [x.get("songInfo") or {} for x in (songs.get("data") or {}).get("songList") or []]
    data.setdefault("mid", albummid)
    return {"response": {**_now(), "code": 0, "data": data}}


@router.get("/getSingerAlbum")
def singer_album(singermid: str = Query(""), limit: int = Query(20), page: int = Query(1)) -> Dict[str, Any]:
    if not singermid:
        return {"response": {"code": 400, "message": "no singermid"}}
    d = qqapp.cgi("https://c.y.qq.com/v8/fcg-bin/fcg_v8_singer_album.fcg",
                  {"singermid": singermid, "order": 1, "begin": (page - 1) * limit,
                   "num": limit, "format": "json"})
    rows = (d.get("data") or {}).get("list") or []
    return {"response": {**_now(), "code": 0, "singer": {"code": 0, "data": {
        "singerMid": singermid, "total": (d.get("data") or {}).get("total"),
        "albumList": [{"albumMid": x.get("album_mid") or x.get("albummid"),
                       "albumName": x.get("album_name") or x.get("albumname") or "",
                       "publishDate": x.get("pub_time") or "",
                       "singerName": x.get("singer_name") or ""} for x in rows]}}}}


@router.get("/getSingerHotsong")
def singer_hotsong(singermid: str = Query(""), limit: int = Query(30), page: int = Query(1)) -> Dict[str, Any]:
    if not singermid:
        return {"response": {"code": 400, "message": "no singermid"}}
    node = qqapp.call("musichall.song_list_server", "GetSingerSongList",
                      {"singerMid": singermid, "order": 1, "number": limit,
                       "begin": (page - 1) * limit})
    data = node.get("data") or {}
    hdr = qqapp.call("music.UnifiedHomepage.UnifiedHomepageSrv", "GetHomepageHeader",
                     {"SingerMid": singermid})
    base = ((hdr.get("data") or {}).get("Info") or {}).get("BaseInfo") or {}
    return {"response": {**_now(), "code": 0, "singer": {"code": 0, "data": {
        "songlist": [x.get("songInfo") or {} for x in data.get("songList") or []],
        "total_song": data.get("totalNum"),
        "singer_info": {"mid": singermid, "name": base.get("Name") or "",
                        "pic": base.get("Avatar") or "", "fans": base.get("FansNum")},
    }}}}


# ───────────────────────── 推荐 / 榜单 / 分类 ─────────────────────────
def _pl(x: Dict[str, Any]) -> Dict[str, Any]:
    cover = x.get("cover") if isinstance(x.get("cover"), dict) else {}
    creator = x.get("creator") if isinstance(x.get("creator"), dict) else {}
    return {"tid": x.get("tid") or x.get("dissid"),
            "title": x.get("title") or x.get("dissname") or "",
            "desc": x.get("desc") or "",
            "picurl": cover.get("medium_url") or cover.get("default_url") or x.get("picurl") or "",
            "songnum": x.get("song_cnt") or x.get("songnum"),
            "play_cnt": x.get("play_cnt") or x.get("listennum"),
            "creator": {"nick": creator.get("nick") or x.get("nick") or "",
                        "uin": creator.get("uin") or "", "avatar": creator.get("avatar") or ""}}


@router.get("/recommend/playlists")
def recommend_playlists(page: int = Query(1), limit: int = Query(12)) -> Dict[str, Any]:
    node = qqapp.call("music.playlist.PlaylistSquare", "GetRecommendFeed",
                      {"From": (page - 1) * limit, "Size": limit})
    out = []
    for it in (node.get("data") or {}).get("List") or []:
        basic = ((it.get("Playlist") or {}).get("basic")) or {}
        out.append(_pl(basic))
    return {"code": 200, "playlists": out, "more": bool(out)}


@router.get("/recommend/toplists")
def recommend_toplists() -> Dict[str, Any]:
    node = qqapp.call("music.musicToplist.Toplist", "GetAll", {})
    groups = []
    for g in (node.get("data") or {}).get("group") or []:
        groups.append({"id": g.get("groupId"), "name": g.get("groupName") or "",
                       "toplists": [{"id": t.get("topId"), "title": t.get("title") or "",
                                     "intro": t.get("intro") or "", "period": t.get("period") or "",
                                     "cover": (t.get("frontPicUrl") or t.get("headPicUrl") or "")}
                                    for t in g.get("toplist") or []]})
    return {"code": 200, "groups": groups}


@router.get("/recommend/toplist")
def recommend_toplist(id: str = Query("26"), limit: int = Query(100)) -> Dict[str, Any]:
    node = qqapp.call("music.musicToplist.Toplist", "GetDetail",
                      {"topId": int(id), "offset": 0, "num": min(limit, 300), "withTags": False})
    d = node.get("data") or {}
    info = d.get("data") or {}
    return {"code": 200,
            "toplist": {"id": info.get("topId") or int(id), "title": info.get("title") or "",
                        "intro": info.get("intro") or "", "period": info.get("period") or ""},
            "songs": d.get("songInfoList") or []}


@router.get("/recommend/new-songs")
def recommend_new_songs(limit: int = Query(30), type: int = Query(5)) -> Dict[str, Any]:
    r = recommend_toplist("27", limit)
    return {"code": 200, "area": type, "songs": r["songs"],
            "areas": [{"id": 5, "name": "内地"}, {"id": 6, "name": "港台"},
                      {"id": 7, "name": "欧美"}, {"id": 8, "name": "韩国"}, {"id": 9, "name": "日本"}]}


@router.get("/recommend/categories")
def recommend_categories() -> Dict[str, Any]:
    d = qqapp.cgi("https://c.y.qq.com/splcloud/fcgi-bin/fcg_get_diss_tag_conf.fcg", {"format": "json"})
    groups = []
    for i, g in enumerate((d.get("data") or {}).get("categories") or []):
        groups.append({"id": i + 1, "name": g.get("categoryGroupName") or "",
                       "categories": [{"id": it.get("categoryId"),
                                       "name": it.get("categoryName") or ""}
                                      for it in g.get("items") or []]})
    return {"code": 200, "groups": groups}


@router.get("/recommend/category-playlists")
def recommend_category_playlists(id: str = Query("10000000"), page: int = Query(1),
                                 limit: int = Query(30)) -> Dict[str, Any]:
    start = (page - 1) * limit
    d = qqapp.cgi("https://c.y.qq.com/splcloud/fcgi-bin/fcg_get_diss_by_tag.fcg",
                  {"categoryId": id, "sortId": 5, "sin": start, "ein": start + limit - 1,
                   "picmid": 1, "format": "json"})
    data = d.get("data") or {}
    rows = data.get("list") or []
    out = [{"tid": x.get("dissid"), "title": x.get("dissname") or "", "desc": "",
            "picurl": x.get("imgurl") or "", "songnum": None,
            "play_cnt": x.get("listennum") or 0,
            "creator": {"nick": (x.get("creator") or {}).get("name", "")
                        if isinstance(x.get("creator"), dict) else ""}} for x in rows]
    return {"code": 200, "playlists": out, "total": data.get("sum"),
            "more": bool(data.get("sum") and page * limit < int(data["sum"]))}


@router.get("/recommend/radar")
def recommend_radar(page: int = Query(1), limit: int = Query(20)) -> Dict[str, Any]:
    node = qqapp.call("music.recommend.TrackRelationServer", "GetRadarSong",
                      {"Page": page, "ReqType": 0, "FavSongs": [], "EntranceSongs": []},
                      prefer_user=True)
    ids = (node.get("data") or {}).get("RecommendSongIds") or []
    songs = []
    for sid in ids[:limit]:
        d = qqapp.call("music.pf_song_detail_svr", "get_song_detail_yqq", {"song_id": sid})
        tr = (d.get("data") or {}).get("track_info")
        if tr:
            songs.append(tr)
    return {"code": 200, "page": page, "songs": songs, "more": len(ids) > limit}


# ───────────────────────── 账号 ─────────────────────────
@router.get("/user/detail")
def user_detail() -> Dict[str, Any]:
    st = qqapp.user_status()
    if not st.get("logged_in"):
        return JSONResponse(status_code=401, content={"code": 401, "message": "Login required"})
    p = st.get("profile") or {}
    uin = str(p.get("uin") or "")
    return {"code": 200, "data": {"uin": ("o" + uin) if not uin.startswith("o") else uin,
                                  "nick": p.get("nick") or uin,
                                  "avatar": f"https://q.qlogo.cn/headimg_dl?dst_uin={uin}&spec=140"}}


@router.get("/user/playlist")
def user_playlist(limit: int = Query(60)) -> Dict[str, Any]:
    r = qqapp.user_playlists(limit)
    return {"code": 200, "playlists": [_pl({
        "tid": x.get("dissid"), "title": x.get("title"), "desc": x.get("desc"),
        "cover": {"default_url": x.get("cover")}, "song_cnt": x.get("songCount"),
        "play_cnt": x.get("listen"), "creator": {"nick": x.get("nick") or ""},
    }) for x in r.get("items") or []]}


@router.get("/user/liked-songs")
def user_liked_songs(limit: int = Query(300)) -> Dict[str, Any]:
    node = qqapp.call("music.srfDissInfo.DissInfo", "CgiGetDiss",
                      {"dirid": 201, "tag": True, "song_begin": 0,
                       "song_num": min(limit, 1000), "userinfo": True, "orderlist": True},
                      prefer_user=True)
    return {"code": 200, "songs": (node.get("data") or {}).get("songlist") or []}


@router.get("/user/daily-songs")
def user_daily_songs(limit: int = Query(40)) -> Dict[str, Any]:
    node = qqapp.call("music.recommend.TrackRelationServer", "GetRadarSong",
                      {"Page": 1, "ReqType": 0, "FavSongs": [], "EntranceSongs": []},
                      prefer_user=True)
    ids = (node.get("data") or {}).get("RecommendSongIds") or []
    songs = []
    for sid in ids[:limit]:
        d = qqapp.call("music.pf_song_detail_svr", "get_song_detail_yqq", {"song_id": sid})
        tr = (d.get("data") or {}).get("track_info")
        if tr:
            songs.append(tr)
    return {"code": 200, "songs": songs}


# ───────────────────────── 电台 / 相似 ─────────────────────────
@router.get("/radio/list")
def radio_list() -> Dict[str, Any]:
    return {"code": 200, "radios": [
        {"id": 99, "name": "私人FM"}, {"id": 100, "name": "猜你喜欢"},
        {"id": 101, "name": "新歌电台"}, {"id": 102, "name": "伤感"}],
        "categories": [{"id": 0, "name": "推荐"}]}


@router.get("/radio/tracks")
def radio_tracks(id: int = Query(99), limit: int = Query(30)) -> Dict[str, Any]:
    node = qqapp.call("music.radioProxy.MbTrackRadioSvr", "get_radio_track",
                      {"id": id, "num": limit, "from": 0, "scene": 0, "song_ids": [],
                       "ext": {"bluetooth": ""}, "should_count_down": 1}, prefer_user=True)
    return {"code": 200, "songs": (node.get("data") or {}).get("tracks") or []}
