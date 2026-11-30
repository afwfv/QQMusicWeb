"""QQ音乐 21.0.0.8 金币活动协议 SDK（纯 Python，复用已字节级验证的 MER 签名/帧）。

封装依据（全部为本地样本实测结论，不是猜测）：

* ``report/09-protocol-algorithms.md`` §17（MERJni.calc 的 sign/mask）、
  §21（``M-Encoding: m1`` 请求帧）、§23（Brotli 响应 + ``custom`` 语义）
* ``report/10-coin-activity.md``（``music.activeCenter.ActTaskNewSvr`` 的四个方法）

用法::

    from qqmusic_sdk import QQMusicClient, QQMusicError, load_comm

    comm = load_comm()                       # inventory/reqable/payload_39102.json 的 comm
    c = QQMusicClient(comm)                  # 保存登录态 + UA
    print(c.get_act_info("ZNyrUN")["code"])  # 0
    mods = c.get_task_modules("ZNyrUN")      # {"code":0,"data":{...taskModuleList...}}
    tasks = c.get_tasks("ZbC9pj")            # {"code":0,"data":{...taskList...}}
    c.report_task("ZNyrUN", "1wjVid", ad_token="...", reward_gold=1000)

红线（本文件内强制，不依赖调用方自觉）：

* 日志里 **不会** 出现 ``sign`` / ``mask`` / ``authst`` / ``M-Value`` / ``AdToken`` /
  ``psrf_*`` 等原文，统一走 :func:`redact`，只保留长度与 ``authst`` 指纹；
* 不把任何请求头或登录态写到磁盘，除非调用方自己去做；
* 不修改 ``mer_calc.py`` / ``coin_api.py`` 的既有行为，只 import 复用。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import sys
import time
import zlib
from typing import Any, Dict, List, Optional, Tuple

import brotli
import requests

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import mer_calc as mc  # noqa: E402  （纯 Python sign/mask，已字节级验证）

ROOT = os.path.dirname(_HERE)                     # analysis-qm21
DEFAULT_COMM_FILE = os.path.join(ROOT, "inventory", "reqable", "payload_39102.json")

DEFAULT_HOST = "u6.y.qq.com"
DEFAULT_PATH = "/cgi-bin/musicu.fcg"
MODULE = "music.activeCenter.ActTaskNewSvr"

UA = "QQMusic 21000008(android 14)"
# custom 的第 2 段 = CycloneEnvironment.appVersion = versionCode，
# 不在 comm 里（comm.cv 是 21000008 的版本串），见 09a-cgi-envelope.md:435 / 09-appendix-cgi.md:14。
APP_VERSION = 7708
CUSTOM_TAIL = "android"
RANDOM_HEADER_LEN = 5
RANDOM_HEADER_MAX = 100  # app: random(0, 100) -> 0..99

#: 日志脱敏键（大小写不敏感）。值一律替换成 ``***``。
SENSITIVE_KEYS = frozenset(
    k.lower()
    for k in (
        "sign", "mask", "authst", "M-Value", "AdToken", "ad_token",
        "psrf_qqaccess_token", "psrf_access_token_expiresAt", "psrf_qqopenid",
        "QIMEI36", "oaid", "taid", "v4ip", "sid", "tid", "wid",
        "OpenUDID", "OpenUDID2", "udid",
    )
)

_LOG = logging.getLogger("qqmusic_sdk")
_LOG.addHandler(logging.NullHandler())


# --------------------------------------------------------------------------- #
# 异常与脱敏
# --------------------------------------------------------------------------- #
class QQMusicError(Exception):
    """统一异常：服务端 code / 本地错误码 + 可回看的原始体。

    ``code`` 约定：``>0`` = 服务端业务码（如 ``500031`` / ``2000``），
    ``<0`` = 本地错误（-1 入参/comm 不完整，-2 响应解码失败，-3 缺方法节点，
    -4 网络失败）。
    """

    def __init__(self, code: int, msg: str = "", raw: Any = None):
        self.code = int(code)
        self.msg = str(msg or "")
        self.raw = raw
        super().__init__(str(self))

    def __str__(self) -> str:  # 不含 raw，避免把响应体/签名带进日志
        return "[%d] %s" % (self.code, self.msg or "<no msg>")

    def __repr__(self) -> str:
        return "QQMusicError(code=%d, msg=%r)" % (self.code, self.msg)


class _DecodeError(Exception):
    """响应解不开（brotli/zlib/JSON 全失败），内部用于触发重试。"""


def redact(obj: Any) -> Any:
    """递归脱敏：命中 :data:`SENSITIVE_KEYS` 的值替换为 ``***``。"""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            out[k] = "***" if str(k).lower() in SENSITIVE_KEYS else redact(v)
        return out
    if isinstance(obj, list):
        return [redact(x) for x in obj]
    if isinstance(obj, tuple):
        return tuple(redact(x) for x in obj)
    return obj


def load_comm(path: str = DEFAULT_COMM_FILE, key: str = "comm") -> Dict[str, Any]:
    """从抓包记录里取出 ``comm``（登录态）。"""
    with open(path, "rb") as fh:
        data = json.loads(fh.read().decode("utf-8"))
    comm = data.get(key, data)
    if not isinstance(comm, dict):
        raise QQMusicError(-1, "抓包文件里没有 %r 字典" % key)
    return comm


def _fp(value: Optional[str]) -> str:
    """登录态指纹：只暴露前 8 位 sha256，用于日志里区分会话。"""
    if not value:
        return "-"
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()[:8]


# --------------------------------------------------------------------------- #
# 客户端
# --------------------------------------------------------------------------- #
class QQMusicClient:
    """`u6.y.qq.com/cgi-bin/musicu.fcg` 的最小可用客户端。

    :param comm: 抓包里的 ``comm`` 字典（登录态）。会被原样回放到每个信封。
    :param ua: User-Agent，默认与 App 一致。
    :param app_version: custom 第 2 段（versionCode），默认 7708。
    :param timeout: 单次 HTTP 超时（秒）。
    :param retries: 传输层/解码失败的重试次数（每次重算时间戳与签名）。
    :param logger: 传入 ``logging.Logger`` 才输出日志；默认静默。
    :param log_body: 是否把响应 JSON（脱敏后）写进日志，默认只记 code/长度。
    """

    def __init__(
        self,
        comm: Dict[str, Any],
        ua: str = UA,
        app_version: int = APP_VERSION,
        timeout: float = 20.0,
        retries: int = 2,
        logger: Optional[logging.Logger] = None,
        log_body: bool = False,
        session: Optional[requests.Session] = None,
    ):
        if not isinstance(comm, dict):
            raise QQMusicError(-1, "comm 必须是 dict")
        missing = [k for k in ("uid", "qq", "OpenUDID") if not comm.get(k)]
        if missing:
            raise QQMusicError(-1, "comm 缺字段：%s（无法构造 custom）" % ",".join(missing))
        self.comm: Dict[str, Any] = dict(comm)
        self.ua = ua
        self.app_version = int(app_version)
        self.timeout = float(timeout)
        self.retries = max(0, int(retries))
        self.logger = logger
        self.log_body = bool(log_body)
        self.session = session or requests.Session()
        #: 最近一次请求的可公开元信息（不含签名/登录态）
        self.last_request: Optional[Dict[str, Any]] = None

    # -- 只读属性 ---------------------------------------------------------- #
    @property
    def uin(self) -> str:
        return str(self.comm.get("qq") or "")

    @property
    def uid(self) -> str:
        return str(self.comm.get("uid") or "")

    def authst_fingerprint(self) -> str:
        return _fp(self.comm.get("authst"))

    def redacted_comm(self) -> Dict[str, Any]:
        """脱敏后的 comm 副本，可安全打印。"""
        return redact(self.comm)

    def describe(self) -> Dict[str, Any]:
        """一行可打印的身份摘要（无 secret）。"""
        return {
            "uin": self.uin,
            "uid": self.uid,
            "cv": self.comm.get("cv"),
            "ct": self.comm.get("ct"),
            "app_version": self.app_version,
            "authst_fp": self.authst_fingerprint(),
            "keys": sorted(self.comm.keys()),
        }

    # -- 协议构造 ---------------------------------------------------------- #
    def custom_string(self) -> str:
        """签名用的 ``custom``：``ct&versionCode&uid&uin&now_ms&OpenUDID&android``。

        §23.2 已证明这是服务端 ``mask`` 解出来要校验的那一串，字段语义见
        ``09a-cgi-envelope.md``（``env.b``=ct=11、``env.c``=appVersion=7708）。
        """
        return "&".join(
            [
                str(self.comm.get("ct") or "11"),
                str(self.app_version),
                self.uid,
                self.uin,
                str(int(time.time() * 1000)),
                str(self.comm.get("OpenUDID") or ""),
                CUSTOM_TAIL,
            ]
        )

    def build(self, module: str, method: str, param: Optional[Dict[str, Any]]) -> Tuple[bytes, bytes, str, str]:
        """构造 (payload 明文, 请求体, sign, mask)。"""
        envelope = {
            "comm": self.comm,
            "%s.%s" % (module, method): {
                "module": module,
                "method": method,
                "param": param if param is not None else {},
            },
        }
        payload = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        sign, mask = mc.calc(payload, self.custom_string().encode("utf-8")).split(" ")
        body = bytes(random.randrange(RANDOM_HEADER_MAX) for _ in range(RANDOM_HEADER_LEN))
        body += zlib.compress(payload, 6)  # §21.1：服务端只跳过 5 字节再 inflate
        return payload, body, sign, mask

    def build_headers(self, sign: str, mask: str, host: str) -> Dict[str, str]:
        return {
            "Accept": "*/*",
            "sign": sign,
            "mask": mask,
            "User-Agent": self.ua,
            "Host": host,
            "M-Encoding": "m1",
            "x-sign-data-type": "json",
            "Content-Type": "application/x-www-form-urlencoded",
            "Connection": "Keep-Alive",
        }

    # -- 传输 -------------------------------------------------------------- #
    def call(
        self,
        module: str,
        method: str,
        param: Optional[Dict[str, Any]] = None,
        host: str = DEFAULT_HOST,
        path: str = DEFAULT_PATH,
        *,
        raise_on_error: bool = True,
    ) -> Dict[str, Any]:
        """发一次 ``module.method`` 调用，返回完整响应 JSON。

        * 信封 ``code != 0`` 时（签名/登录态层失败）默认抛 :class:`QQMusicError`；
        * 方法节点里的业务码（如 ``500031``）不抛，交由调用方/``strict`` 处理。
        """
        if not module or not method:
            raise QQMusicError(-1, "module/method 不能为空")
        url = "https://%s%s" % (host, path)
        last_exc: Optional[BaseException] = None
        for attempt in range(self.retries + 1):
            try:
                payload, body, sign, mask = self.build(module, method, param)
                headers = self.build_headers(sign, mask, host)
                t0 = time.time()
                resp = self.session.post(url, data=body, headers=headers, timeout=self.timeout)
                cost_ms = int((time.time() - t0) * 1000)
                data = self._decode(resp)
                self.last_request = {
                    "module": module,
                    "method": method,
                    "host": host,
                    "path": path,
                    "http": resp.status_code,
                    "attempt": attempt + 1,
                    "payload_bytes": len(payload),
                    "body_bytes": len(body),
                    "sign_len": len(sign),
                    "mask_len": len(mask),
                    "resp_bytes": len(resp.content),
                    "cost_ms": cost_ms,
                    "envelope_code": data.get("code"),
                }
                self._log(
                    "call %s.%s -> http=%s code=%s cost=%sms"
                    % (module, method, resp.status_code, data.get("code"), cost_ms),
                    payload_bytes=len(payload),
                    resp_bytes=len(resp.content),
                    authst_fp=self.authst_fingerprint(),
                )
                if self.log_body and self.logger is not None:
                    self.logger.debug("resp %s.%s %s", module, method,
                                      json.dumps(redact(data), ensure_ascii=False)[:4000])
                if raise_on_error and int(data.get("code") or 0) != 0:
                    raise QQMusicError(
                        int(data.get("code") or 0),
                        str(data.get("msg") or data.get("errmsg") or data.get("message") or ""),
                        raw=data,
                    )
                return data
            except QQMusicError:
                raise
            except _DecodeError as exc:
                last_exc = exc
                self._log("decode failed attempt=%d: %s" % (attempt + 1, exc))
            except (requests.RequestException, OSError) as exc:
                last_exc = exc
                self._log("transport failed attempt=%d: %s: %s" % (attempt + 1, type(exc).__name__, exc))
            if attempt < self.retries:
                time.sleep(0.6 * (attempt + 1))
        raise QQMusicError(
            -4 if isinstance(last_exc, (requests.RequestException, OSError)) else -2,
            "请求失败：%s: %s" % (type(last_exc).__name__, last_exc),
        )

    @staticmethod
    def _decode(resp: requests.Response) -> Dict[str, Any]:
        """HTTP 状态 + Brotli（§23.1）/ zlib 回退 + JSON 解析。"""
        raw = resp.content
        if resp.status_code != 200:
            raise QQMusicError(resp.status_code, "HTTP %d" % resp.status_code, raw=raw[:200].hex())
        plain: Optional[bytes] = None
        try:
            plain = brotli.decompress(raw)
        except Exception:
            for wbits in (15, -15):
                try:
                    plain = zlib.decompress(raw, wbits)
                    break
                except Exception:
                    continue
        if plain is None:
            plain = raw  # 少数端点直接回明文 JSON
        try:
            data = json.loads(plain.decode("utf-8", "replace"))
        except Exception:
            raise _DecodeError("响应不是 JSON（%d B，头 %s）" % (len(raw), raw[:16].hex()))
        if not isinstance(data, dict):
            raise _DecodeError("响应 JSON 顶层不是对象：%r" % type(data).__name__)
        return data

    # -- 方法节点 ---------------------------------------------------------- #
    @staticmethod
    def method_node(resp: Dict[str, Any], module: str, method: str) -> Dict[str, Any]:
        """取出 ``"<module>.<method>"`` 节点；信封级失败时合成一个同形状节点。"""
        key = "%s.%s" % (module, method)
        node = resp.get(key)
        if isinstance(node, dict):
            return node
        for k, v in resp.items():
            if isinstance(v, dict) and k.endswith("." + method) and "code" in v:
                return v
        top = int(resp.get("code") or 0)
        if top != 0:
            # 信封被拒（例如签名 2000、登录态过期）：把服务端 code 原样带出来
            return {
                "code": top,
                "msg": str(resp.get("msg") or resp.get("errmsg") or ""),
                "_envelope": {k: v for k, v in resp.items() if k in ("code", "ts", "traceid", "msg", "errmsg")},
            }
        raise QQMusicError(-3, "响应缺少方法节点 %s（现有键：%s）" % (key, sorted(resp)[:6]), raw=resp)

    def _call_node(
        self,
        method: str,
        param: Optional[Dict[str, Any]],
        *,
        strict: bool = False,
        module: str = MODULE,
        host: str = DEFAULT_HOST,
        path: str = DEFAULT_PATH,
    ) -> Dict[str, Any]:
        resp = self.call(module, method, param, host=host, path=path, raise_on_error=False)
        node = self.method_node(resp, module, method)
        code = int(node.get("code") or 0)
        if code != 0:
            msg = str(node.get("msg") or node.get("errMsg") or node.get("retMsg") or "")
            self._log("business error %s.%s code=%d msg=%s" % (module, method, code, msg))
            if strict:
                raise QQMusicError(code, msg, raw=node)
        return node

    # -- 业务接口（金币活动） ---------------------------------------------- #
    def get_act_info(self, act_id: str, *, strict: bool = False) -> Dict[str, Any]:
        """``GetActInfo``：活动元信息（ID/startTime/endTime）。"""
        return self._call_node("GetActInfo", {"actID": str(act_id)}, strict=strict)

    def get_task_modules(self, act_id: str, *, strict: bool = False) -> Dict[str, Any]:
        """``GetTaskModuleList``：按模块分组返回任务。"""
        return self._call_node("GetTaskModuleList", {"actID": str(act_id)}, strict=strict)

    def get_tasks(self, act_id: str, *, strict: bool = False) -> Dict[str, Any]:
        """``GetTaskList``：不分模块，直接返回扁平 ``taskList``。"""
        return self._call_node("GetTaskList", {"actID": str(act_id)}, strict=strict)

    def report_task(
        self,
        act_id: str,
        task_id: str,
        ad_token: str,
        reward_gold: Any,
        ad_req_type: str = "1",
        *,
        strict: bool = False,
    ) -> Dict[str, Any]:
        """``TaskActDataReport``：上报领取。``actData`` 恒为 1（客户端行为）。

        假 token 的预期回包是方法节点 ``{"code":500031}``（见 10-coin-activity.md）。
        """
        param = {
            "actID": str(act_id),
            "taskID": str(task_id),
            "actData": 1,
            "actDataExt": {
                "AdToken": str(ad_token),
                "RewardGold": str(reward_gold),
                "AdReqType": str(ad_req_type),
            },
        }
        return self._call_node("TaskActDataReport", param, strict=strict)

    # -- 响应解析小工具 ---------------------------------------------------- #
    @staticmethod
    def iter_tasks(node: Dict[str, Any]) -> List[Tuple[str, Dict[str, Any]]]:
        """把 ``GetTaskModuleList`` / ``GetTaskList`` 的响应摊平为 ``[(module_id, task)]``。"""
        data = node.get("data") if isinstance(node.get("data"), dict) else node
        out: List[Tuple[str, Dict[str, Any]]] = []
        for module in data.get("taskModuleList") or []:
            if not isinstance(module, dict):
                continue
            mid = str(module.get("ID") or "")
            for task in module.get("TaskList") or []:
                if isinstance(task, dict):
                    out.append((mid, task))
        for task in data.get("taskList") or []:
            if isinstance(task, dict):
                out.append((str(task.get("ModuleID") or ""), task))
        return out

    @classmethod
    def find_task(cls, node: Dict[str, Any], task_id: str) -> Optional[Dict[str, Any]]:
        for _mid, task in cls.iter_tasks(node):
            if str(task.get("ID")) == str(task_id):
                return task
        return None

    @staticmethod
    def gold_of(task: Dict[str, Any]) -> int:
        """任务的金币奖励合计（``PrizeList[].Type == 12``）。"""
        total = 0
        for prize in task.get("PrizeList") or []:
            if isinstance(prize, dict) and int(prize.get("Type") or 0) == 12:
                total += int(prize.get("Value") or 0)
        return total

    @staticmethod
    def check(node: Dict[str, Any], expect: int = 0) -> Dict[str, Any]:
        """断言方法节点 code，失败抛 :class:`QQMusicError`（方便脚本里用）。"""
        code = int(node.get("code") or 0)
        if code != expect:
            raise QQMusicError(code, "期望 code=%d，实际 %d" % (expect, code), raw=node)
        return node

    # -- 日志 -------------------------------------------------------------- #
    def _log(self, msg: str, **fields: Any) -> None:
        if self.logger is None or not self.logger.isEnabledFor(logging.INFO):
            return
        if fields:
            msg = "%s %s" % (msg, json.dumps(redact(fields), ensure_ascii=False, sort_keys=True))
        self.logger.info(msg)


__all__ = [
    "QQMusicClient",
    "QQMusicError",
    "load_comm",
    "redact",
    "SENSITIVE_KEYS",
    "MODULE",
    "DEFAULT_HOST",
    "DEFAULT_PATH",
    "DEFAULT_COMM_FILE",
]
