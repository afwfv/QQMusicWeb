# 接入 folia-major

folia 的 QQ 音源（`sources/qq`）不直接连上游，而是连一个 HTTP 后端，契约写在
`sources/qq/core/qqTransport.ts` 的 `ENDPOINTS` 表里（共 60 条操作）。原后端是
`@yakult-green-tea/qq-music-api`（Node）。

本项目用 **App 原生 musicu 协议**实现了同一张表，即 `folia_api.py`，
所以把 folia 的后端地址指过来即可，**folia 前端与 normalize 层零改动**。

## 启动

```bash
# 8770 = 网页版；3001 = folia 后端（qq-music-api 的 drop-in）
PORT=3001 QQM_QQAPI= python3 server.py
```

服务器上：

```
qqnative.service   PORT=3001   原生后端（替换原 qqapi.service）
qqweb.service      PORT=8770   网页版
qqapi.service      已 disable（Node 版，无需再跑）
```

## 覆盖情况

已实现（实机 200）：

| folia 操作 | 路径 | 原生来源 |
|---|---|---|
| login_qr_key/create/check/cancel | `/login/qr/*` | qqqr（CreateQRCode ct=23 + MQTT5） |
| login_status / login_channels / logout / login_refresh | `/login/status` 等 | qqapp |
| search | `/search` | `SearchCgiService/DoSearchForQQMusicDesktop`（透传原始行） |
| song_info | `/getSongInfo/:mid` | `pf_song_detail_svr/get_song_detail_yqq` |
| music_play | `/getMusicPlay/:mid` | `GetVkey/UrlGetVkey`（18 档） |
| song_list_detail | `/getSongListDetail/:id` | `DissInfo/CgiGetDiss` |
| album_info | `/getAlbumInfo?albummid=` | `AlbumInfoServer` + `AlbumSongList` |
| artist_albums | `/getSingerAlbum?singermid=` | `fcg_v8_singer_album.fcg` |
| artist_songs | `/getSingerHotsong?singermid=` | `musichall.song_list_server` |
| recommend_playlists | `/recommend/playlists` | `PlaylistSquare/GetRecommendFeed` |
| recommend_toplists / toplist | `/recommend/toplists`、`/recommend/toplist` | `Toplist/GetAll`、`GetDetail` |
| recommend_new_songs | `/recommend/new-songs` | `Toplist/GetDetail`（topId=27） |
| recommend_categories / category_playlists | 同名路由 | 外网 CGI tag conf |
| recommend_radar | `/recommend/radar` | `TrackRelationServer/GetRadarSong` |
| user_detail / user_playlist / user_liked_songs / user_daily_songs | 同名路由 | 原生 + `prefer_user` |
| radio_list / radio_tracks | 同名路由 | `radioProxy/MbTrackRadioRvr`（本地电台表） |

**刻意 404**（folia 把 404 当「后端没声明这条」，会优雅回落，不报错）：
`/recommend/new-albums`、`/song/similar`、`/song/replacement`、`/user/blacklist/*`、
`/user/recommendation-preferences*`、`/user/daily-songs/history*`、`/user/listening-rank`、
`/user/guess-you-like/*`、`/user/personal-fm`、`/user/vip`、`/user/cloud`、`/user/albums`、
`/user/playlist-detail`、`/user/medley/*` 等 3.3.6 新路由。

## 相对 Node 版的差异

1. **有登录态**：Node 版此实例所有 `/user/*` 都是 401、`/search` 502（匿名搜索被风控）。
   原生版带着 CK 773360093，全部可用。
2. **音质 18 档**（Node 版只有 flac/320/128/ape/best）。
3. `/getMusicPlay` 走本地 vkey 解析，带 Range 校验，失败才降级。

## 注意

`/getMusicPlay` 会 `import server` 复用 `resolve_quality`，两模块同目录即可。
`qqnative.service` 的 `QQM_QQAPI` 必须留空，否则 `/api/mv/url` 会自调用成环。
