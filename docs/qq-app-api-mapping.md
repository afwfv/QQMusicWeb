# qq-music-api 接口 → App 原生协议 重写对照表

我们把第三方 `@yakult-green-tea/qq-music-api`（Node 进程）的接口，用**逆向出来的 QQ 音乐 App 协议**重新实现。
协议层直接发 `musicu.fcg`，不经过任何 Node 服务。

## 协议信封

```
POST https://u6.y.qq.com/cgi-bin/musicu.fcg
sign: <MER.calc 前半>          # HMAC-SHA1(key=9FF169D646A3) 取位 → TEA-ECB → XOR 链
mask: <MER.calc 后半>
M-Encoding: m1
x-sign-data-type: json

body = random(5) || zlib({ "comm": {...}, "<module>.<method>": {module,method,param} })
```

签名串 `custom` = `ct&versionCode&uid&uin&now_ms&OpenUDID&android`，
服务端用 mask 解出来校验，所以 comm 里的 ct / uid / qq / OpenUDID 必须与签名串一致。

响应可能是 **Brotli / zlib / 明文 JSON**，三种都要试。

## 接口对照（全部实机验证 node.code=0）

| 站点接口 | module | method | 关键参数 |
|---|---|---|---|
| `/api/search?type=song/singer/album/playlist` | `music.search.SearchCgiService` | `DoSearchForQQMusicDesktop` | `query, num_per_page, page_num, search_type(0/1/2/3)` |
| `/api/search?type=mv`、`/api/mv/search` | 同上 | 同上 | `search_type=4` |
| `/api/song` | `music.pf_song_detail_svr` | `get_song_detail_yqq` | `song_mid` |
| `/api/lyric` | `music.musichallSong.PlayLyricInfo` | `GetPlayLyricInfo` | `songMid`（`lyric` 是 base64） |
| `/api/url`、`/api/qualities` | `music.vkey.GetVkey` | `UrlGetVkey` | `filename=[{prefix}{media_mid}{ext}]` |
| `/api/playlist` | `music.srfDissInfo.DissInfo` | `CgiGetDiss` | `disstid, dirid=0, song_begin, song_num` |
| `/api/album` | `music.musichallAlbum.AlbumInfoServer` | `GetAlbumDetail` | `albumMid` |
| `/api/album`（曲目） | `music.musichallAlbum.AlbumSongList` | `GetAlbumSongList` | `albumMid, begin, num` |
| `/api/artist` | `music.UnifiedHomepage.UnifiedHomepageSrv` | `GetHomepageHeader` | `SingerMid` |
| `/api/artist`（歌曲） | `musichall.song_list_server` | `GetSingerSongList` | `singerMid, order=1, number, begin` |
| `/api/artist/albums` | 外网 CGI `fcg_v8_singer_album.fcg` | — | `singermid, order=1, begin, num`（App 也是这条） |
| `/api/recommend/playlists` | `music.playlist.PlaylistSquare` | `GetRecommendFeed` | `From, Size` |
| `/api/toplists` | `music.musicToplist.Toplist` | `GetAll` | — |
| `/api/top`、`/api/new-songs` | 同上 | `GetDetail` | `topId, offset, num`（新歌榜 topId=27） |
| `/api/categories` | 外网 CGI `fcg_get_diss_tag_conf.fcg` | — | `format=json` |
| `/api/category-playlists` | 外网 CGI `fcg_get_diss_by_tag.fcg` | — | `categoryId, sortId=5, sin, ein` |
| `/api/user/playlists` | `music.musicasset.PlaylistBaseRead` | `GetPlaylistByUin` | `uin` |
| `/api/user/liked` | `music.srfDissInfo.DissInfo` | `CgiGetDiss` | `dirid=201`（"我喜欢"目录） |
| `/api/user/daily` | `music.recommend.TrackRelationServer` | `GetRadarSong` | `Page, ReqType` |
| `/api/suggest` | 外网 CGI `smartbox_new.fcg` | — | `key`（结构 `data.{song,singer,album,mv}.itemlist`） |
| `/api/mv/url` | App `GetMvUrl` 实测 500003 | — | **回退** `QQM_QQAPI`（唯一例外） |

## 身份

设备模板取 `comm.json`（OnePlus LE2100 / Android 14 / QIMEI36），
账号字段用当前绑定 CK 覆盖：

```
comm.qq     = cookies.uin 去前缀 o
comm.authst = cookies.qqmusic_key
```

实测 `uid` 不参与校验，可复用模板值（三种组合 A/B/C 均返回 node.code=0）。

## 音质（18 档）

```
master  AI00.flac   atmos2  Q000.flac   atmos51 Q001.flac   atmos71 Q003.flac
dolby   D004.m4a    dts     DT03.flac   aicodec TL01.m4a    hires   RS01.flac
flac    F000.flac   ape     A000.ape    ogg640  O801.ogg    ogg320  O800.ogg
ogg192  O600.ogg    ogg96   O400.ogg   320     M800.mp3    128     M500.mp3
aac192  C600.m4a    aac96   C400.m4a    aac48   C200.m4a
```

三个真实踩坑：

1. **文件名必须用 `media_mid`**（`track_info.file.media_mid`），不是 `songmid` ——
   用 songmid 拼只有少数格式碰巧命中，表现为"音质莫名变少"。
2. **批量塞多个 filename 会被上游截断**，只有部分回 purl → 逐档查询。
3. **探测必须带浏览器 UA**，自定义 UA 被 CDN 判 404 → 把可用音质误判成不可用。

## 扫码登录

```
① CreateQRCode   comm.ct=23, cv=0（生成二维码专用身份，用 11 会扫了不确认）
② MQTT5 over WSS wss://mu.y.qq.com/ws/handshake
   CONNECT  authMethod=pass + tmeAppID/business=management/hashTag=<qrcodeID>
            /clientTag=management.user/userID=<qrcodeID>
   CONNACK  0x9C/0x9D → 读属性 0x1C serverReference 换路径重连
   SUBSCRIBE management.qrcode_login/<qrcodeID>  (authorization=tmelogin, pubsub=unicast)
   PUBLISH  userProperty type: waiting / scanned / cookies / canceled / timeout / loginFailed
③ Login        { musicid, qrCodeID, token }  comm.tmeLoginType=6  → musickey
```
