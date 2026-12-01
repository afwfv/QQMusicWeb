# QQMusic Web

一个可独立部署的 QQ 音乐网页播放器：免账号密码、手机 QQ 扫码绑定、全音质解析、歌单/榜单/歌手/专辑、沉浸歌词和移动端适配。

![首页](docs/preview-home.png)

## 功能

- 手机 QQ 扫码换 `musickey`，CK 保存到服务端 SQLite，刷新/重开浏览器不丢
- 歌曲、歌手、专辑、歌单搜索与输入联想
- 每日推荐、推荐歌单、歌单广场、排行榜、新歌速递、猜你喜欢
- 歌单完整曲目、歌手热门歌曲、专辑详情
- 我的歌单、账号收藏、本地收藏、最近播放、播放队列
- 随机/循环/单曲、拖动进度、音量、下载、加入队列
- 大封面沉浸页、逐行歌词、点歌词跳转、四种歌词主题
- 桌面与移动端自适应

![沉浸歌词](docs/preview-stage.png)

## 全音质

自动模式会探测并选择最高可用格式；手动选择失败会降级并提示实际音质。支持：

`AI00`、`Q000/Q001/Q003`、`D004`、`DT03`、`TL01`、`RS01`、`F000`、`O801/O800/O600/O400`、`M800/M500`、`C600/C400/C200`。

`/api/qualities` 返回 18 种格式的真实可用性；服务端会验证直链，过滤有 vkey 但文件不存在的地址。

## 启动

```bash
pip install -r requirements.txt
cp comm.example.json comm.json  # Windows 用 copy
# 把 comm.json 换成自己抓包的 comm（登录态）
python app.py
```

打开 `http://127.0.0.1:8770`，无需账号密码。点「扫码换号」绑定自己的 QQ 音乐账号。

## 配置

| 环境变量 | 默认 | 用途 |
|---|---|---|
| `PORT` | `8770` | 服务端口 |
| `QQM_COMM` | `./comm.json` | 初始原生协议 comm |
| `QQM_DB` | `./users.db` | CK 持久化数据库 |
| `QQM_ADB` | `adb` | 可选，手机扫码授权读取 CK |
| `QQM_SERIAL` | 空 | adb 设备序列号 |
| `QQM_PUBLIC_HOST` | 自动局域网地址 | 手机授权二维码地址 |
| `QQM_PROXY` | 空 | 可选代理 |

## 目录

```text
app.py               FastAPI 接口与播放代理
static/app.js        页面路由、播放器、队列与收藏
static/style.css     响应式布局与歌词主题
templates/index.html 页面结构
qqmusic_sdk.py       原生 MER 签名 SDK
qqlogin.py           zzc / H5 CGI
qqmobile.py          QQ 开放平台扫码协议
qqdevice.py          adb 手机端辅助
```

## 验证

- 22 项 API 回归全部通过
- 真浏览器 9 个导航页、搜索、播放、歌词、收藏、音质切换、扫码弹窗、刷新持久化通过
- AAC / MP3 128k / MP3 320k / FLAC / 母带实际音频流返回 206 与正确文件头
- 移动端 390px 视口通过
- 测试期间无 JavaScript 异常、无失败网络响应

## 说明

歌曲能否播放及可用音质由账号权益与歌曲版权决定；本项目不绕过服务端限制。

## 数据引擎：App 原生协议（qqapp.py）

所有接口**不再代理第三方 Node 服务**，直接按 QQ 音乐 App 的 `musicu.fcg` 协议实现：

| 层 | 文件 | 职责 |
|---|---|---|
| 协议 | `qqmusic_sdk.py` + `mer_calc.py` | MER sign/mask、TEA-ECB、zlib 帧、`M-Encoding: m1` |
| 适配 | `qqapp.py` | module/method 映射 + 字段归一化 |
| 登录 | `qqqr.py` | CreateQRCode(ct=23) + MQTT5 订阅 + Login 换票 |
| 站点 | `server.py` | FastAPI 路由，全部调用 `qqapp` |

接口 → 原生方法对照见 `qqapp.py` 顶部注释。唯一例外：`/api/mv/url`
（App 的 `GetMvUrl` 实测 500003），回退到 `QQM_QQAPI` 指向的服务。

音质：`/api/url` 支持 18 档（母带/全景声/DTS/Hi-Res/FLAC/OGG/AAC…），
文件名用 **media_mid**（不是 songmid）。
