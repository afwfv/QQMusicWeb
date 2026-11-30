"""QQ 登录（扫码）与 H5 CGI 客户端：供 songweb 使用。

- zzc 签名：与 App/页面一致（SHA1 → 固定下标 → XOR → Base64 → 小写）
- QQ 扫码登录：ptqrshow / ptqrlogin（appid=716027609）
- H5 调用：u6.y.qq.com/cgi-bin/musics.fcg，带 uin/skey cookie
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import random
import time
from typing import Any, Dict, Optional, Tuple
from urllib.parse import quote

import requests

HEAD_INDEXES = [23, 14, 6, 36, 16, 40, 7, 19]
TAIL_INDEXES = [16, 1, 32, 12, 19, 27, 8, 5]
XOR_VALUES = [
    89, 39, 179, 150, 218, 82, 58, 252, 177, 52,
    186, 123, 120, 64, 242, 133, 143, 161, 121, 179,
]

PROXIES = None
_proxy = os.environ.get("QQM_PROXY", "").strip()
if _proxy:
    PROXIES = {"http": _proxy, "https": _proxy}

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")


def zzc_sign(body: str) -> str:
    digest = hashlib.sha1(body.encode("utf-8")).hexdigest().upper()
    head = "".join(digest[i] for i in HEAD_INDEXES if i < len(digest))
    tail = "".join(digest[i] for i in TAIL_INDEXES if i < len(digest))
    mixed = bytes(int(digest[2 * i:2 * i + 2], 16) ^ XOR_VALUES[i] for i in range(len(XOR_VALUES)))
    middle = base64.b64encode(mixed).decode().replace("/", "").replace("+", "").replace("=", "")
    return ("zzc" + head + middle + tail).lower()


def hash33(s: str) -> int:
    e = 0
    for ch in s:
        e = (e << 5) + e + ord(ch)
    return e & 0x7FFFFFFF


# ---------------- QQ 扫码登录 ----------------
class QrLogin:
    def __init__(self) -> None:
        self.sessions: Dict[str, requests.Session] = {}
        self.status: Dict[str, Any] = {"show": None, "poll": None, "proxy": bool(PROXIES)}

    def start(self) -> Tuple[str, bytes]:
        token = base64.urlsafe_b64encode(str(time.time_ns()).encode()).decode()[:16]
        sess = requests.Session()
        sess.headers.update({"User-Agent": UA})
        url = ("https://xui.ptlogin2.qq.com/ssl/ptqrshow?appid=716027609&e=2&l=M&s=3&d=72&v=4"
               f"&t={random.random()}&daid=383&pt_3rd_aid=0"
               "&u1=https%3A%2F%2Fy.qq.com%2F")
        resp = sess.get(url, timeout=15, proxies=PROXIES)
        self.status["show"] = resp.status_code
        if resp.status_code != 200 or len(resp.content) < 200:
            raise RuntimeError(f"ptqrshow {resp.status_code} len={len(resp.content)}")
        self.sessions[token] = sess
        return token, resp.content

    def poll(self, token: str) -> Dict[str, Any]:
        sess = self.sessions.get(token)
        if not sess:
            return {"state": "expired", "msg": "会话不存在"}
        qrsig = sess.cookies.get("qrsig") or ""
        url = ("https://xui.ptlogin2.qq.com/ssl/ptqrlogin?appid=716027609&e=2&l=M&s=3&d=72&v=4"
               f"&t={random.random()}&daid=383&pt_3rd_aid=0&u1=" + quote("https://y.qq.com/", safe="")
               + f"&ptqrtoken={hash33(qrsig)}&ptredirect=0&h=1&t=1&g=1&from_ui=1&ptlang=2052"
               + f"&action=0-0-{int(time.time() * 1000)}&js_ver=20102616&js_type=1&login_sig="
               + "&pt_uistyle=40&aid=716027609&daid=383&pt_3rd_aid=0&has_onekey=1")
        resp = sess.get(url, timeout=15, proxies=PROXIES)
        self.status["poll"] = resp.status_code
        text = resp.text
        # ptuiCB('66','0','','0','二维码未失效。','')
        try:
            args = json.loads("[" + text.split("(", 1)[1].rsplit(")", 1)[0].replace("'", '"') + "]")
        except Exception:  # noqa: BLE001
            return {"state": "error", "raw": text[:200]}
        code = args[0] if args else ""
        if code == "0":
            redirect = args[2] if len(args) > 2 else ""
            if redirect:
                try:
                    sess.get(redirect, timeout=15, allow_redirects=True)
                except Exception:  # noqa: BLE001
                    pass
            cookies = sess.cookies.get_dict()
            uin = cookies.get("uin") or cookies.get("p_uin") or ""
            while uin.startswith("o"):
                uin = uin[1:]
            self.sessions.pop(token, None)
            return {"state": "ok", "uin": uin, "cookies": cookies}
        mapping = {"66": "waiting", "67": "scanned", "65": "expired"}
        return {"state": mapping.get(code, "unknown"), "code": code, "raw": text[:200]}


QR = QrLogin()
COOKIE_PATH = "qq_cookies.json"


def save_cookies(cookies: Dict[str, Any]) -> None:
    with open(COOKIE_PATH, "w", encoding="utf-8") as fh:
        json.dump(cookies, fh)


def load_cookies() -> Dict[str, Any]:
    try:
        with open(COOKIE_PATH, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return {}


# ---------------- H5 CGI ----------------
def h5_call(cookies: Dict[str, Any], module: str, method: str, param: Dict[str, Any]) -> Dict[str, Any]:
    uin = cookies.get("uin") or cookies.get("p_uin") or ""
    while uin.startswith("o"):
        uin = uin[1:]
    skey = cookies.get("skey") or cookies.get("p_skey") or ""
    comm = {
        "_appid": "qqmusic",
        "g_tk": hash33(skey),
        "uin": uin,
        "format": "json",
        "inCharset": "utf-8",
        "outCharset": "utf-8",
        "notice": 0,
        "platform": "h5",
        "needNewCode": 1,
        "ct": 11,
        "cv": 21000008,
    }
    body = json.dumps({"comm": comm, "req_0": {"module": module, "method": method, "param": param}},
                      ensure_ascii=False, separators=(",", ":"))
    sign = zzc_sign(body)
    url = (f"https://u6.y.qq.com/cgi-bin/musics.fcg?_webcgikey={method}"
           f"&_={int(time.time() * 1000)}&sign={sign}")
    resp = requests.post(url, data=body.encode("utf-8"), proxies=PROXIES,
                         headers={"User-Agent": UA, "Content-Type": "text/plain",
                                  "Origin": "https://y.qq.com", "Referer": "https://y.qq.com/"},
                         cookies=cookies, timeout=20)
    resp.raise_for_status()
    return resp.json()
