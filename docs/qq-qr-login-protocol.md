# QQ 音乐扫码登录协议逆向

本文记录 `qqqr.py` 的完整逆向过程与协议细节。实现**不依赖任何第三方库**（除 `websocket-client` 这一层 WebSocket 传输），
协议本身从这里开始逐步复现。

## 0. 结论先行：为什么"扫了没反应"

QQ 音乐 App 扫码登录是 **四段式**，缺任何一段都会停在"已扫码"：

| 段 | 动作 | 缺了会怎样 |
|---|---|---|
| ① | `CreateQRCode` 生成 `qrcodeID` + PNG | 没有码 |
| ② | **MQTT over WebSocket 订阅** `management.qrcode_login/<id>` | **扫码事件收不到 → 永远 `scanned`** |
| ③ | 从 `cookies` 事件里取 `qqmusic_uin` / `qqmusic_key` | 拿不到换凭证的 token |
| ④ | `Login { musicid, qrCodeID, token }` 换 `musickey` | 没有真正的 CK |

绝大多数"自己实现"的实现只做了 ①④，② 用 HTTP 轮询 `GetQRCodeStatus` 代替——但 App 通道的确认事件**只走 MQTT 推送**，
HTTP 轮询那个接口是给网页端二维码用的另一条链路，两者不互通。

## 1. 客户端身份（comm）是第一个坑

`CreateQRCode` 的 `comm` 必须换成**生成二维码专用的客户端类型**，否则服务端建的会话和 MQTT 主题不匹配：

```
ANDROID_QR_CREATE_COMM = { ct: 23, cv: 0 }
```

普通请求用的是 `ct: 11, cv: 14090008`（`ANDROID_CLIENT`）。用错 `ct` 也能拿到 `qrcodeID`，
但这个 ID 对应的 MQTT 主题不会推事件——**这是最隐蔽的失败点**：接口不报错，扫码也有回显，就是等不到确认。

请求体：

```json
{
  "comm": { "ct": 23, "cv": 0, "tmeAppID": "qqmusic", "format": "json", "uid": 0 },
  "music.login.LoginServer.CreateQRCode": {
    "module": "music.login.LoginServer",
    "method": "CreateQRCode",
    "param": { "tmeAppID": "qqmusic", "ct": 23, "cv": 0 }
  }
}
```

`POST https://u.y.qq.com/cgi-bin/musicu.fcg`

响应 `data`：

```json
{
  "qrcodeID": "A...91 字节...",
  "qrcode":   "data:image/png;base64,iVBORw0KGgo...",
  "expiresIn": 900
}
```

## 2. MQTT over WebSocket

```
wss://mu.y.qq.com/ws/handshake
Sec-WebSocket-Protocol: mqtt
Origin: https://y.qq.com
```

MQTT **5.0**，不是 3.1.1——报文里有 properties 段。

### 2.1 CONNECT（0x10）

```
固定头  0x10
变长长度
可变头  "MQTT" | 0x05(协议级) | 0x02(clean session) | keepAlive=45
属性    0x15 authMethod = "pass"
        0x26 UserProperty tmeAppID = "qqmusic"
        0x26 UserProperty business  = "management"
        0x26 UserProperty hashTag   = <qrcodeID>
        0x26 UserProperty clientTag = "management.user"
        0x26 UserProperty userID    = <qrcodeID>
载荷    clientId（任意，如 "<毫秒时间戳><4位随机>"）
```

`0x15` 是 MQTT5 的 **Authentication Method**（UTF-8 字符串）；`0x26` 是 **User Property**，
每个 user property 是「key 一次 UTF-8 + value 一次 UTF-8」。

### 2.2 CONNACK 重定向（0x20）—— 第二个坑

broker 第一次往往不接受，回：

```
reasonCode = 0x9C  (Use another server)
         或 0x9D  (Server moved)
属性 0x1C serverReference = "<分片标识>"
```

必须按 `serverReference` 换路径重连：

```
/ws/handshake  →  /ws/handshake/<serverReference>
```

规则（与官方客户端一致）：路径末段含 `:` 就替换末段，否则追加一段。最多重试 3 次。
`reasonCode` 在可变头之后第二字节；`serverReference` 的属性 id 是 **0x1C**（不是 user property 0x26）。

### 2.3 SUBSCRIBE（0x82）

```
固定头  0x82（0x80=SUBSCRIBE, 低 4 位 0x2 = MQTT5 带属性的 SUBSCRIBE）
包标识  0x0001
属性    0x26 authorization = "tmelogin"
        0x26 pubsub        = "unicast"
载荷    "management.qrcode_login/<qrcodeID>" | 0x00(QoS 0)
```

**必须在展示二维码之前完成订阅**：CONNECT 用的是 clean session，订阅是 unicast，
上游对订阅之前的发布**既不保留也不补送**——先出码后订阅，早期的 `scanned` 事件会直接丢失。

SUBACK（0x90）最后一个字节是 reason code，`0x00` 才是成功，`>=0x80` 是失败。

### 2.4 PUBLISH（0x30）事件

```
可变头 topic
       packetId（QoS>0 时有）
属性   0x26 UserProperty type = "waiting|scanned|cookies|canceled|timeout|loginFailed"
载荷   JSON 文本
```

`cookies` 事件的载荷（换凭证用的**中间 token**，不是最终 CK）：

```json
{
  "cookies": {
    "qqmusic_uin":  { "value": "123456789" },
    "qqmusic_key":  { "value": "<MQTT token>" },
    "tmeLoginType": { "value": "1 或 2" }
  }
}
```

注意载荷是 **`{name: {value: ...}}`** 的嵌套结构，不是扁平的 cookie 串。

保活：每 ~45s 发 `0xC0 0x00`（PINGREQ）；收到服务端 PINGREQ（0xD0）要回 PINGRESP。

## 3. 换最终凭证

```
POST https://u.y.qq.com/cgi-bin/musicu.fcg

{
  "comm": { "ct": 11, "cv": 14090008, "tmeAppID": "qqmusic", "tmeLoginType": 6 },
  "music.login.LoginServer.Login": {
    "module": "music.login.LoginServer",
    "method": "Login",
    "param": {
      "musicid": 123456789,      // 数字；19 位微信 ID 超过 2^53 要原样当整数字面量送
      "qrCodeID": "<①的 qrcodeID>",
      "token":    "<②的 qqmusic_key>"
    }
  }
}
```

- `comm.tmeLoginType` 一律送 **6**（手机端）；账号实际是 QQ 还是微信由响应里的 `loginType` 决定，
  后续请求要按响应值送（微信是 1）。
- 响应 `data.musickey` 就是最终 CK 里的 `qqmusic_key` / `qm_keyst`，`str_musicid` 是 uin。

最终写库：

```json
{ "uin": "o<uin>", "qqmusic_key": "<musickey>", "qm_keyst": "<musickey>" }
```

## 4. 实现文件

`qqqr.py`：

| 函数 | 作用 |
|---|---|
| `_varint` / `_utf8` / `_props` / `_packet` | MQTT5 报文编码 |
| `build_connect` / `build_subscribe` | CONNECT / SUBSCRIBE 构造 |
| `split_packets` | 字节流拆包（WebSocket 帧可能合并/拆分） |
| `parse_connack` | 取 reasonCode + **0x1C serverReference** |
| `parse_publish` | 取 user property `type` + JSON 载荷 |
| `redirect_path` | 0x9C/0x9D 重定向路径 |
| `QqClient.create_qr` | ① 用 `ct=23,cv=0` 生成二维码 |
| `QqClient.exchange` | ④ 用 token 换 musickey |
| `_connect_mqtt` | ② CONNECT + 重定向循环 |
| `listen_events` | ②③ 订阅并派发事件 |

## 5. 分步自检

每段都能单独验证，出问题时能定位到段：

```bash
# ① 只有 ①②③，不出码不扫码，看 SUBACK
python3 probe_mqtt.py
#   期望：①CREATE code=0 id_len=91 png_len=602 expires=900
#        ②MQTT SUBSCRIBED OK

# ② 完整链路（需要手机扫码）
python3 -c "import qqqr; qqqr.login_flow()"
#   期望：[③] 事件: subscribed → scanned → cookies
#        [④] 换凭证 code=0 uin=... musickey_len=...
```

## 6. 其他通道（对照）

同一套 MQTT 机制也服务 `qq`（手机 QQ）通道，区别只在换凭证：

- `qq` 通道：`Login { musicid: Number(musicid), qrCodeID, token }`，`tmeLoginType: 6`
- `qqmusic` 通道：`musicid` 用 `ExactInteger` 原样送（微信 19 位 ID 用 `Number()` 会变成另一个账号 → 50006）
- `wechat` 通道：走另一条网页 OAuth，拿 `code` 后 `Login { code, strAppid }`，`tmeLoginType: 1`

三条通道的①②完全相同，只有④的参数不同。
