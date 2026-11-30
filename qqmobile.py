"""QQ 开放平台扫码登录（openmobile 方案）：create → poll。"""
import hashlib
import random
import time
import urllib.parse
from typing import Any, Dict, Tuple

import requests

APK_SIG_MD5 = "fe4a24d80fcf253a00676a808f62c2c6"
CLIENT_ID = "100497308"
UA = ("Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36")


def hash33(s: str) -> int:
    e = 0
    for ch in s:
        e = (e << 5) + e + ord(ch)
    return e & 0x7FFFFFFF


class QqMobileLogin:
    def __init__(self) -> None:
        self.sess = requests.Session()
        self.sess.headers.update({"User-Agent": UA, "Referer": "https://xui.ptlogin2.qq.com/"})
        self.cookies: Dict[str, str] = {}
        self.xlogin_url = ""
        self.pt_openlogin_data = ""
        self.qrsig = ""
        self.ptqrtoken = 0

    def _cookie_str(self) -> str:
        return "; ".join(f"{k}={v}" for k, v in self.cookies.items())

    def create(self) -> Tuple[bytes, Dict[str, Any]]:
        now = int(time.time())
        sign = hashlib.md5(f"{APK_SIG_MD5}_{now}".encode()).hexdigest()
        params = {
            "cancel_display": "1", "sdkp": "a", "display": "mobile", "format": "json",
            "sign": sign, "sdkv": "3.5.11.lite", "response_type": "token",
            "status_os": "11", "client_id": CLIENT_ID, "switch": "1",
            "status_version": "30", "show_download_ui": "true", "pf": "openmobile_android",
            "scope": "all", "compat_v": "1", "status_machine": "MEIZU+18+Pro",
            "style": "qr", "time": str(now), "redirect_uri": "auth://tauth.qq.com/",
        }
        r = self.sess.get("https://openmobile.qq.com/oauth2.0/m_authorize?" + urllib.parse.urlencode(params), timeout=20)
        src = r.text.split('src = "', 1)[1].split('"', 1)[0] if 'src = "' in r.text else ""
        if not src:
            raise RuntimeError(f"m_authorize 无 xlogin: {r.status_code} {r.text[:120]}")
        xlogin = src.encode().decode("unicode_escape")
        self.xlogin_url = xlogin
        self.pt_openlogin_data = urllib.parse.quote(xlogin.split("?", 1)[1] if "?" in xlogin else "", safe="")

        xr = self.sess.get(xlogin, timeout=20)
        for c in xr.cookies:
            self.cookies[c.name] = c.value
        self.cookies.update(self.sess.cookies.get_dict())

        t = random.random()
        qr = self.sess.get(
            "https://xui.ptlogin2.qq.com/ssl/ptqrshow?s=8&e=0&appid=716027609&type=0"
            f"&t={t}&daid=381&pt_3rd_aid={CLIENT_ID}",
            headers={"Referer": xlogin, "Cookie": self._cookie_str()}, timeout=20)
        for c in qr.cookies:
            self.cookies[c.name] = c.value
        self.qrsig = self.cookies.get("qrsig", "")
        if not self.qrsig:
            raise RuntimeError(f"ptqrshow 未给 qrsig: {qr.status_code} len={len(qr.content)}")
        self.ptqrtoken = hash33(self.qrsig)
        return qr.content, {"status": qr.status_code, "len": len(qr.content), "qrsig": self.qrsig}

    def poll(self, u1: str = "http://connect.qq.com") -> Dict[str, Any]:
        r = random.random()
        url = (
            "https://xui.ptlogin2.qq.com/ssl/ptqrlogin?u1=" + urllib.parse.quote(u1, safe="")
            + f"&from_ui=1&type=1&ptlang=2052&ptqrtoken={self.ptqrtoken}&daid=381&aid=716027609"
            f"&pt_3rd_aid={CLIENT_ID}&pt_openlogin_data={self.pt_openlogin_data}"
            f"&device=2&ptopt=1&pt_uistyle=35&jsver=v1.36.0"
            f"&login_sig={urllib.parse.quote(self.cookies.get('pt_login_sig', ''), safe='')}&r={r}"
        )
        resp = self.sess.get(url, headers={"Referer": self.xlogin_url or "https://xui.ptlogin2.qq.com/",
                                           "Cookie": self._cookie_str()}, timeout=20)
        body = resp.text
        if "ptuiCB" not in body:
            return {"state": "error", "http": resp.status_code, "raw": body[:200]}
        args = [p.strip("'") for p in body[body.index("(") + 1: body.rindex(")")].split(",")]
        code = args[0]
        if code == "0":
            return {"state": "ok", "redirect": args[2], "raw": body[:200]}
        return {"state": {"66": "waiting", "67": "scanned", "65": "expired"}.get(code, code),
                "code": code, "raw": body[:160]}
