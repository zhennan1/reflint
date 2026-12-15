"""受限的出网客户端。

方案要求"关键限制须由程序强制执行，不能仅依赖提示词"。这里强制三条：
1. 只能访问白名单里的学术数据库域名；
2. 只读。只允许 GET；唯一的例外是 POST_ENDPOINTS 里登记的检索接口（万方检索只接受 POST），
   通用的 post 方法不存在；
3. 单次请求的查询参数（POST 时是请求体）总长度有上限，防止把稿件正文发出去。

所有数据源都必须通过 SafeClient 出网，tests/test_net.py 检查这几条。
"""

from __future__ import annotations

import ipaddress
import json
import os
import threading
import time
from typing import Any, Dict, FrozenSet, Mapping, Optional, Tuple
from urllib.parse import urlencode, urlsplit

import httpx

from . import __version__

ALLOWED_HOSTS = frozenset(
    {
        "api.crossref.org",
        "api.openalex.org",
        "export.arxiv.org",
        "dblp.org",
        "api.semanticscholar.org",
        "doi.org",  # 只用 /doiRA/ 查注册机构，不跟随跳转到出版社页面
        "api.wfdata.com",  # 万方开放平台，需要 WFDATA_APP_KEY
    }
)

# 只接受 POST 的只读检索接口：(域名, 路径)。不在这里的地址一律不能 POST。
POST_ENDPOINTS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("api.wfdata.com", "/openwanfang/getQuery"),
    }
)

# 一条参考文献的标题加作者远小于这个长度；超出说明调用方在发不该发的东西。
MAX_QUERY_CHARS = 600
ARXIV_HOST = "export.arxiv.org"
CROSSREF_HOST = "api.crossref.org"
_arxiv_lock = threading.Lock()
_arxiv_last = 0.0
# 各数据库按来源 IP 限速，所以同一进程里的所有 SafeClient 共用一份时间表，
# 网页端同时运行多个任务时总速率也不会超限。
_shared_next: Dict[str, float] = {}
_shared_lock = threading.Lock()


class EgressDenied(RuntimeError):
    """违反出网策略。这是程序错误，不应被吞掉。"""


def _check_size(size: int) -> None:
    if size > MAX_QUERY_CHARS:
        raise EgressDenied(f"请求过长（{size} 字符），疑似外发了正文")


def _crossref_interval() -> float:
    # 匿名访问每秒 1 次（响应头 x-rate-limit-limit）；带联系方式的"礼貌池"更宽松
    return 0.35 if os.environ.get("REFLINT_MAILTO") else 1.0


def _user_agent() -> str:
    # Crossref 礼貌池需要联系方式；由部署者通过环境变量提供，代码里不写任何个人信息。
    mailto = os.environ.get("REFLINT_MAILTO")
    ua = f"reflint/{__version__}"
    return f"{ua} (mailto:{mailto})" if mailto else ua


class SafeClient:
    def __init__(
        self,
        allowed_hosts: frozenset = ALLOWED_HOSTS,
        post_endpoints: FrozenSet[Tuple[str, str]] = POST_ENDPOINTS,
        timeout: float = 15.0,
        min_interval: float = 0.2,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self.allowed_hosts = allowed_hosts
        self.post_endpoints = post_endpoints
        self.min_interval = min_interval
        self._custom_transport = transport is not None
        self._host_intervals = {} if self._custom_transport else {CROSSREF_HOST: _crossref_interval()}
        # 每个域名下一次可以发请求的时间
        self._next: Dict[str, float] = {} if self._custom_transport else _shared_next
        self._lock = threading.Lock() if self._custom_transport else _shared_lock
        self._client = httpx.Client(
            timeout=timeout,
            headers={"User-Agent": _user_agent()},
            follow_redirects=False,  # 重定向可能跳出白名单，统一拒绝
            transport=transport,
        )

    def check(self, url: str, params: Optional[Mapping[str, str]] = None) -> None:
        parts = self._check_target(url)
        _check_size(len(parts.path) + len(parts.query) + len(urlencode(params or {})))

    def _check_target(self, url: str):
        parts = urlsplit(url)
        if parts.scheme != "https":
            raise EgressDenied(f"只允许 https：{url}")
        if parts.hostname not in self.allowed_hosts:
            raise EgressDenied(f"域名不在白名单：{parts.hostname}")
        return parts

    def _throttle(self, host: str) -> None:
        interval = max(self.min_interval, self._host_intervals.get(host, 0.0))
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next.get(host, 0.0))
            self._next[host] = slot + interval
        if slot > now:  # 在锁外等待，一个域名限速不拖慢其他域名
            time.sleep(slot - now)

    def get(
        self,
        url: str,
        params: Optional[Mapping[str, str]] = None,
        headers: Optional[Mapping[str, str]] = None,
    ) -> httpx.Response:
        self.check(url, params)
        host = urlsplit(url).hostname or ""
        if host == ARXIV_HOST and not self._custom_transport:
            return self._get_arxiv(url, params)
        self._throttle(host)
        return self._client.get(url, params=params, headers=headers)

    def post_json(
        self, url: str, payload: Any, headers: Optional[Mapping[str, str]] = None
    ) -> httpx.Response:
        """只用于 POST_ENDPOINTS 里登记的检索接口。请求体按实际发送的文本计长度。"""
        parts = self._check_target(url)
        if parts.query or (parts.hostname, parts.path) not in self.post_endpoints:
            raise EgressDenied(f"该地址不允许 POST：{url}")
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        _check_size(len(parts.path) + len(body))
        self._throttle(parts.hostname or "")
        send_headers = {"Content-Type": "application/json", **(headers or {})}
        return self._client.post(url, content=body.encode("utf-8"), headers=send_headers)

    def _get_arxiv(self, url: str, params: Optional[Mapping[str, str]]) -> httpx.Response:
        global _arxiv_last
        # arXiv legacy API allows one connection, with at least three seconds between requests.
        with _arxiv_lock:
            wait = _arxiv_last + 3.1 - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            _arxiv_last = time.monotonic()
            return self._client.get(url, params=params)

    def close(self) -> None:
        self._client.close()


# 模型服务单次请求体的上限（字节）。一条参考文献（不超过 2000 字符）加提示词约 10 KB；
# 超出说明调用方在外发不该发的东西，比如稿件正文。
LLM_MAX_BODY_BYTES = 32_000


def is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class LLMEgressGuard:
    """模型服务的出网检查。LLM 后端把它挂在 HTTP 客户端上，经这个客户端发出的每个请求都要过一遍。

    SafeClient 只有 GET，用于学术数据库；模型服务需要 POST，所以单独限制：
    1. 只能访问配置的那一个模型服务；只允许 https，本机服务（数据不出本机）可以用 http；
    2. 只允许 POST 到配置的接口路径（Messages API 为 /v1/messages，Chat Completions 为 /chat/completions）；
    3. 请求体不超过 LLM_MAX_BODY_BYTES。
    """

    def __init__(self, base_url: str, endpoint: str = "/v1/messages") -> None:
        parts = urlsplit(base_url)
        if not parts.hostname:
            raise EgressDenied(f"模型服务地址无效：{base_url}")
        self.host = parts.hostname
        self.port = parts.port
        self.loopback = is_loopback(self.host)
        if not (parts.scheme == "https" or (parts.scheme == "http" and self.loopback)):
            raise EgressDenied(f"模型服务地址必须是 https（本机服务可以用 http）：{base_url}")
        self.scheme = parts.scheme
        self.path = parts.path.rstrip("/") + endpoint

    def check(self, method: str, url: str, body: bytes) -> None:
        parts = urlsplit(url)
        if parts.scheme != self.scheme:
            raise EgressDenied(f"协议与配置的模型服务不一致：{url}")
        if (parts.hostname, parts.port) != (self.host, self.port):
            raise EgressDenied(f"域名不是配置的模型服务：{parts.hostname}")
        if method.upper() != "POST" or parts.path != self.path:
            raise EgressDenied(f"只允许 POST {self.path}，收到 {method} {parts.path}")
        if len(body) > LLM_MAX_BODY_BYTES:
            raise EgressDenied(f"请求过长（{len(body)} 字节），疑似外发了正文")
