"""在手机端（adb + curl）跑 QQ 扫码流程：服务器 IP 被 403 时绕开。"""
from __future__ import annotations

import base64
import os
import re
import subprocess
import tempfile
import time
from typing import Any, Dict, Optional

ADB = os.environ.get("QQM_ADB", "adb")
SERIAL = os.environ.get("QQM_SERIAL", "")
JAR = "/data/local/tmp/qqjar.txt"
PNG = "/data/local/tmp/qqr.png"
UA = "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/122.0 Mobile Safari/537.36"


def _adb(args: list[str], timeout: int = 40) -> subprocess.CompletedProcess:
    base = [ADB] + (["-s", SERIAL] if SERIAL else [])
    return subprocess.run(base + args, capture_output=True, timeout=timeout)


def _shell(cmd: str, timeout: int = 40) -> str:
    r = _adb(["shell", cmd], timeout=timeout)
    return r.stdout.decode("utf-8", "ignore")


def _pull(remote: str) -> bytes:
    tmp = tempfile.mkdtemp()
    local = os.path.join(tmp, os.path.basename(remote))
    _adb(["pull", remote, local], timeout=40)
    with open(local, "rb") as fh:
        return fh.read()


def _hash33(s: str) -> int:
    e = 0
    for ch in s:
        e = (e << 5) + e + ord(ch)
    return e & 0x7FFFFFFF


def start() -> Dict[str, Any]:
    _shell(f"rm -f {JAR} {PNG}")
    url = ("https://ssl.ptlogin2.qq.com/ptqrshow?appid=716027609&e=2&l=M&s=3&d=72&v=4"
           f"&t={time.time()}&daid=383&pt_3rd_aid=0")
    _shell(f"curl -s -A '{UA}' -c {JAR} '{url}' -o {PNG}")
    png = _pull(PNG)
    jar = _shell(f"cat {JAR}").strip()
    qrsig = ""
    for line in jar.splitlines():
        parts = line.split("\t")
        if len(parts) >= 7 and parts[5] == "qrsig":
            qrsig = parts[6]
    if not qrsig:
        return {"ok": False, "error": "no qrsig", "jar": jar[:200]}
    return {"ok": True, "png": "data:image/png;base64," + base64.b64encode(png).decode(),
            "qrsig": qrsig, "token": str(_hash33(qrsig))}


def poll(token: str) -> Dict[str, Any]:
    url = ("https://ssl.ptlogin2.qq.com/ptqrlogin?u1=https%3A%2F%2Fy.qq.com%2F"
           f"&ptqrtoken={token}&ptredirect=0&h=1&t=1&g=1&from_ui=1&ptlang=2052"
           f"&action=0-0-{int(time.time() * 1000)}&js_ver=20102616&js_type=1&login_sig="
           "&pt_uistyle=40&aid=716027609&daid=383&pt_3rd_aid=0&has_onekey=1")
    text = _shell(f"curl -s -A '{UA}' -b {JAR} -c {JAR} '{url}'").strip()
    m = re.search(r"ptuiCB\((.*)\)", text)
    if not m:
        return {"state": "error", "raw": text[:200]}
    args = [a.strip().strip("'\"") for a in m.group(1).split(",")]
    code = args[0] if args else ""
    if code == "0":
        redirect = args[2] if len(args) > 2 else ""
        if redirect:
            _shell(f"curl -s -L -A '{UA}' -b {JAR} -c {JAR} '{redirect}' -o /dev/null")
        _shell(f"curl -s -A '{UA}' -b {JAR} -c {JAR} 'https://y.qq.com/' -o /dev/null")
        jar = _shell(f"cat {JAR}")
        cookies: Dict[str, str] = {}
        for line in jar.splitlines():
            parts = line.split("\t")
            if len(parts) >= 7 and parts[0].endswith("qq.com"):
                cookies[parts[5]] = parts[6]
        uin = cookies.get("uin") or cookies.get("p_uin") or ""
        while uin.startswith("o"):
            uin = uin[1:]
        return {"state": "ok", "uin": uin, "cookies": cookies}
    mapping = {"66": "waiting", "67": "scanned", "65": "expired"}
    return {"state": mapping.get(code, "unknown"), "code": code, "raw": text[:120]}
