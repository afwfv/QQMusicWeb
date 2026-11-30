"""QQ 音乐扫码登录协议 —— 纯 Python 逆向实现（不依赖第三方 qq-music-api）。

协议链路（逆向自 @yakult-green-tea/qq-music-api 3.3.9 的 dist/src/services/auth/）：

  ① QIMEI 引导        POST https://api.qimei.qq.com/... → q16/q36 设备指纹（24h 有效）
  ② 创建二维码        music.login.LoginServer.CreateQRCode
                      comm 必须 ct=23, cv=0（ANDROID_QR_CREATE_COMM），tmeAppID=qqmusic
                      → { qrcodeID, qrcode(base64 PNG), expiresIn }
  ③ MQTT 订阅事件     wss://mu.y.qq.com/ws/handshake   （MQTT 5 over WebSocket）
                      CONNECT  properties: authMethod=pass, tmeAppID=qqmusic,
                                            business=management, hashTag=<qrcodeID>,
                                            clientTag=management.user, userID=<qrcodeID>
                      SUBSCRIBE topic: management.qrcode_login/<qrcodeID>
                              properties: authorization=tmelogin, pubsub=unicast
                      推送的事件 type 在 PUBLISH 的 userProperty 里：
                          waiting / scanned / cookies / canceled / timeout / loginFailed
                      cookies 事件 payload：
                          {"cookies":{"qqmusic_uin":{"value":"..."},
                                      "qqmusic_key":{"value":"..."},
                                      "tmeLoginType":{"value":"..."}}}
  ④ 换凭证            music.login.LoginServer.Login
                      param = { musicid, qrCodeID, token=<mqttToken> }
                      comm  tmeLoginType = 6
                      → { str_musicid, musickey, ... }   ← 真正的 CK

之前只做 ② 不做 ③ 的话，扫码事件收不到，状态永远停在 scaned —— 这就是"扫了没反应"的根因。
"""
from __future__ import annotations

import base64
import json
import os
import time
from typing import Any, Dict, Optional

import requests

MQTT_HOST = "mu.y.qq.com"
MQTT_PATH = "/ws/handshake"
ANDROID_UA = "QQMusic 14090008(android 14)"


# ────────────────────────── MQTT 5 报文构造 ──────────────────────────
def _varint(n: int) -> bytes:
    out = bytearray()
    while True:
        d = n % 128
        n //= 128
        if n:
            d |= 0x80
        out.append(d)
        if not n:
            return bytes(out)


def _utf8(s: str) -> bytes:
    b = s.encode("utf-8")
    return len(b).to_bytes(2, "big") + b


def _props(auth_method: Optional[str], pairs: list[tuple[str, str]]) -> bytes:
    body = bytearray()
    if auth_method:
        body += b"\x15" + _utf8(auth_method)          # 0x15 = Authentication Method
    for k, v in pairs:
        body += b"\x26" + _utf8(k) + _utf8(v)         # 0x26 = User Property
    return _varint(len(body)) + bytes(body)


def _packet(header: int, body: bytes) -> bytes:
    return bytes([header]) + _varint(len(body)) + body


def build_connect(client_id: str, qrcode_id: str) -> bytes:
    """CONNECT：MQTT5 + clean session + keepAlive 45 + 五个 user property。"""
    keep_alive = (45).to_bytes(2, "big")
    props = _props("pass", [
        ("tmeAppID", "qqmusic"),
        ("business", "management"),
        ("hashTag", qrcode_id),
        ("clientTag", "management.user"),
        ("userID", qrcode_id),
    ])
    body = _utf8("MQTT") + bytes([0x05, 0x02]) + keep_alive + props + _utf8(client_id)
    return _packet(0x10, body)


def build_subscribe(qrcode_id: str) -> bytes:
    """SUBSCRIBE：topic = management.qrcode_login/<qrcodeID>，QoS0。"""
    props = _props(None, [("authorization", "tmelogin"), ("pubsub", "unicast")])
    body = (1).to_bytes(2, "big") + props + _utf8(f"management.qrcode_login/{qrcode_id}") + b"\x00"
    return _packet(0x82, body)


def _read_varint(buf: bytes, off: int = 0):
    mult, val = 1, 0
    for i in range(4):
        if off + i >= len(buf):
            return None
        d = buf[off + i]
        val += (d & 0x7F) * mult
        if not d & 0x80:
            return val, i + 1
        mult *= 128
    raise ValueError("bad varint")


def _read_utf8(buf: bytes, off: int):
    ln = int.from_bytes(buf[off:off + 2], "big")
    s = off + 2
    return buf[s:s + ln].decode("utf-8", "ignore"), s + ln


def _skip_prop(buf: bytes, off: int, pid: int) -> int:
    if pid in (0x03, 0x08, 0x12, 0x15, 0x1A, 0x1C, 0x1F):
        return _read_utf8(buf, off)[1]
    if pid in (0x13, 0x21, 0x22, 0x23):
        return off + 2
    if pid in (0x02, 0x11, 0x18, 0x27):
        return off + 4
    if pid in (0x01, 0x17, 0x19, 0x24, 0x25, 0x28, 0x29, 0x2A):
        return off + 1
    if pid in (0x09, 0x16):
        return off + 2 + int.from_bytes(buf[off:off + 2], "big")
    if pid == 0x0B:
        r = _read_varint(buf, off)
        return off + (r[1] if r else 1)
    return off + 1


def _parse_props(buf: bytes, off: int):
    """返回 (userProperties dict, 结束偏移, 特殊属性 dict)。"""
    r = _read_varint(buf, off)
    if not r:
        return {}, off, {}
    length, n = r
    end = off + n + length
    cur = off + n
    users: Dict[str, str] = {}
    special: Dict[str, str] = {}
    while cur < end:
        pid = buf[cur]
        cur += 1
        if pid == 0x26:                    # User Property：key, value 各一次 UTF-8
            k, cur = _read_utf8(buf, cur)
            v, cur = _read_utf8(buf, cur)
            users[k] = v
        elif pid == 0x1C:                  # Server Reference（重定向用）
            special["serverReference"], cur = _read_utf8(buf, cur)
        elif pid == 0x1F:                  # Reason String
            special["reasonString"], cur = _read_utf8(buf, cur)
        elif pid == 0x15:                  # Authentication Method
            special["authMethod"], cur = _read_utf8(buf, cur)
        else:
            cur = _skip_prop(buf, cur, pid)
    return users, end, special


def split_packets(buf: bytes):
    """把 TCP/WS 字节流拆成完整 MQTT 报文。"""
    out, cur = [], 0
    while cur < len(buf):
        r = _read_varint(buf, cur + 1)
        if not r:
            break
        length, n = r
        end = cur + 1 + n + length
        if end > len(buf):
            break
        out.append(buf[cur:end])
        cur = end
    return out, buf[cur:]


def parse_connack(pkt: bytes) -> Dict[str, Any]:
    r = _read_varint(pkt, 1)
    off = 1 + (r[1] if r else 0)
    reason = pkt[off + 1]
    users, _, special = _parse_props(pkt, off + 2)
    return {"reasonCode": reason, **special, **users}


def parse_publish(pkt: bytes) -> Dict[str, Any]:
    r = _read_varint(pkt, 1)
    cur = 1 + (r[1] if r else 0)
    _, cur = _read_utf8(pkt, cur)                       # topic
    if ((pkt[0] >> 1) & 0x03) > 0:                       # QoS > 0 → packet id
        cur += 2
    users, end, _ = _parse_props(pkt, cur)
    raw = pkt[end:].decode("utf-8", "ignore")
    try:
        payload = json.loads(raw) if raw else None
    except Exception:
        payload = None
    return {"type": users.get("type"), "payload": payload, "props": users}


def redirect_path(path: str, reference: str) -> str:
    """CONNACK 0x9C/0x9D 给 serverReference 时，拼出重定向后的路径。

    与上游一致：末段含 ':' 就替换末段，否则追加一段。
    """
    parts = path.rstrip("/").split("/")
    if ":" in (parts[-1] if parts else ""):
        parts[-1] = reference
    else:
        parts.append(reference)
    return "/".join(parts)


# ────────────────────────── musicu 调用 ──────────────────────────
class QqClient:
    def __init__(self, timeout: int = 20):
        self.http = requests.Session()
        self.http.headers.update({
            "User-Agent": ANDROID_UA,
            "Content-Type": "application/x-www-form-urlencoded",
        })
        self.timeout = timeout

    def musicu(self, module: str, method: str, param: Dict[str, Any],
               comm: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """匿名 musicu 调用（不签名，ct/cv 由调用方指定）。"""
        base_comm = {
            "cv": 14090008, "v": 14090008, "ct": 11,
            "tmeAppID": "qqmusic", "format": "json",
            "inCharset": "utf-8", "outCharset": "utf-8", "uid": 0,
        }
        if comm:
            base_comm.update(comm)
        body = {
            "comm": base_comm,
            f"{module}.{method}": {"module": module, "method": method, "param": param},
        }
        r = self.http.post("https://u.y.qq.com/cgi-bin/musicu.fcg", json=body,
                           headers={"Referer": "https://y.qq.com/"}, timeout=self.timeout)
        data = r.json()
        return data.get(f"{module}.{method}") or {}

    # ② 创建二维码
    def create_qr(self) -> Dict[str, Any]:
        node = self.musicu(
            "music.login.LoginServer", "CreateQRCode",
            {"tmeAppID": "qqmusic", "ct": 23, "cv": 0},
            comm={"ct": 23, "cv": 0},        # ← 关键：ANDROID_QR_CREATE_COMM
        )
        d = node.get("data") or {}
        return {
            "code": node.get("code"),
            "qrcodeID": d.get("qrcodeID"),
            "png": d.get("qrcode"),
            "expiresIn": d.get("expiresIn"),
        }

    # ④ 换凭证
    def exchange(self, qrcode_id: str, musicid: str, mqtt_token: str) -> Dict[str, Any]:
        node = self.musicu(
            "music.login.LoginServer", "Login",
            {"musicid": int(musicid) if musicid.isdigit() and len(musicid) < 16 else musicid,
             "qrCodeID": qrcode_id, "token": mqtt_token},
            comm={"ct": 11, "cv": 14090008, "tmeLoginType": 6},
        )
        return node


# ────────────────────────── ③ MQTT 监听 ──────────────────────────
def _open_ws(path: str):
    """连一次 WebSocket（子协议 mqtt），返回 (ws, 原始字节缓冲)。"""
    import websocket  # websocket-client
    url = f"wss://{MQTT_HOST}{path}"
    ws = websocket.create_connection(
        url, subprotocols=["mqtt"], timeout=20,
        header=["Origin: https://y.qq.com", f"User-Agent: {ANDROID_UA}"],
    )
    return ws


def _connect_mqtt(qrcode_id: str):
    """CONNECT + 处理 0x9C/0x9D 重定向，返回 (ws, buf)。

    CONNACK reasonCode:
      0x00 成功
      0x9C Use another server  → 按 serverReference 重连
      0x9D Server moved        → 同上
    """
    path = MQTT_PATH
    last = None
    for _ in range(4):
        ws = _open_ws(path)
        client_id = f"{int(time.time()*1000)}{os.urandom(2).hex()}"
        ws.send_binary(build_connect(client_id, qrcode_id))
        buf = b""
        deadline = time.time() + 20
        while time.time() < deadline:
            buf += ws.recv()
            pkts, buf = split_packets(buf)
            ca = None
            for p in pkts:
                if p[0] >> 4 == 2:
                    ca = parse_connack(p)
            if not ca:
                continue
            rc = ca.get("reasonCode", -1)
            if rc == 0:
                return ws, buf
            if rc in (0x9C, 0x9D) and ca.get("serverReference"):
                path = redirect_path(path, ca["serverReference"])
                last = ca
                try:
                    ws.close()
                except Exception:
                    pass
                break
            try:
                ws.close()
            except Exception:
                pass
            raise RuntimeError(f"CONNACK rejected 0x{rc:x} {ca.get('reasonString', '')}")
        else:
            raise RuntimeError("CONNACK timeout")
        if not last:
            raise RuntimeError("CONNACK failed")
    raise RuntimeError("MQTT redirect limit exceeded")


def listen_events(qrcode_id: str, on_event, timeout: float = 180.0) -> None:
    """连 mu.y.qq.com 的 MQTT-over-WS，订阅二维码事件并逐条回调。

    流程（与官方客户端一致）：
      CONNECT(0x10, MQTT5, clean session, keepAlive 45, 5 个 user property)
        → CONNACK 可能回 0x9C/0x9D，需按 serverReference 换路径重连
      SUBSCRIBE(0x82, topic=management.qrcode_login/<id>, authorization=tmelogin, pubsub=unicast)
        → SUBACK（必须等到它才能出码：clean session + unicast 不重放早期事件）
      PUBLISH(0x03) 持续推送 waiting / scanned / cookies / canceled / timeout / loginFailed
    """
    ws, buf = _connect_mqtt(qrcode_id)
    try:
        ws.send_binary(build_subscribe(qrcode_id))
        end = time.time() + timeout
        while time.time() < end:
            try:
                buf += ws.recv()
            except Exception:
                break
            pkts, buf = split_packets(buf)
            for p in pkts:
                kind = p[0] >> 4
                if kind == 9:                 # SUBACK
                    rc = p[-1] if len(p) else 0x80
                    if rc >= 0x80:
                        raise RuntimeError(f"SUBACK rejected 0x{rc:x}")
                    on_event({"type": "subscribed", "payload": None})
                elif kind == 3:               # PUBLISH
                    ev = parse_publish(p)
                    on_event(ev)
                    if ev.get("type") in ("cookies", "canceled", "timeout", "loginFailed"):
                        return
                elif kind == 12:              # PINGREQ from server
                    ws.send_binary(b"\xd0\x00")
    finally:
        try:
            ws.close()
        except Exception:
            pass


# ────────────────────────── 完整流程 ──────────────────────────
def login_flow(show_qr=True) -> Optional[Dict[str, Any]]:
    cli = QqClient()
    qr = cli.create_qr()
    if not qr["qrcodeID"]:
        print("创建二维码失败:", qr)
        return None
    print(f"[②] qrcodeID = {qr['qrcodeID']}")
    print(f"    expiresIn = {qr['expiresIn']}s")
    if show_qr and qr["png"]:
        raw = base64.b64decode(qr["png"].split(",")[-1])
        with open("/tmp/qq_qr.png", "wb") as fh:
            fh.write(raw)
        print("    二维码已存 /tmp/qq_qr.png")

    result: Dict[str, Any] = {}

    def on_event(ev):
        t = ev.get("type")
        if t == "subscribed":
            print("[③] MQTT 已订阅，可以扫码了")
        elif t == "scanned":
            print("[③] 事件: scanned（已扫码，等手机确认）")
        elif t == "cookies":
            ck = ((ev.get("payload") or {}).get("cookies") or {})
            uin = ((ck.get("qqmusic_uin") or {}).get("value") or "")
            key = ((ck.get("qqmusic_key") or {}).get("value") or "")
            ltype = ((ck.get("tmeLoginType") or {}).get("value") or "")
            print(f"[③] 事件: cookies  uin={uin} key_len={len(key)} tmeLoginType={ltype}")
            result["uin"], result["mqtt_token"], result["login_type"] = uin, key, ltype
        else:
            print(f"[③] 事件: {t}")

    print("[③] 连接 MQTT 并订阅…")
    listen_events(qr["qrcodeID"], on_event, timeout=180)

    if not result.get("mqtt_token"):
        print("没有收到 cookies 事件，登录未完成")
        return None

    print("[④] 用 MQTT token 换 musickey…")
    node = cli.exchange(qr["qrcodeID"], result["uin"], result["mqtt_token"])
    d = node.get("data") or {}
    key = d.get("musickey") or ""
    uin = str(d.get("str_musicid") or d.get("musicid") or result["uin"])
    print(f"    换凭证 code={node.get('code')} uin={uin} musickey_len={len(key)}")
    if not key:
        print("    失败:", json.dumps(d, ensure_ascii=False)[:300])
        return None
    return {"uin": uin, "musickey": key, "qrcodeID": qr["qrcodeID"]}


if __name__ == "__main__":
    out = login_flow()
    print("\n结果:", {k: (v[:24] + "…" if isinstance(v, str) and len(v) > 24 else v)
                     for k, v in (out or {}).items()})
