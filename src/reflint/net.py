"""受限的出网客户端。

方案要求"关键限制须由程序强制执行，不能仅依赖提示词"。这里强制三条：
1. 只能访问白名单里的学术数据库域名；
2. 只允许 GET，只读；
3. 单次请求的查询参数总长度有上限，防止把稿件正文发出去。

所有数据源都必须通过 SafeClient 出网，tests/test_net.py 检查这几条。
"""

from __future__ import annotations

import os
import threading
import time
from typing import Dict, Mapping, Optional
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
    }
)

# 一条参考文献的标题加作者远小于这个长度；超出说明调用方在发不该发的东西。
MAX_QUERY_CHARS = 600
ARXIV_HOST = "export.arxiv.org"
_arxiv_lock = threading.Lock()
_arxiv_last = 0.0


class EgressDenied(RuntimeError):
    """违反出网策略。这是程序错误，不应被吞掉。"""


def _user_agent() -> str:
    # Crossref 礼貌池需要联系方式；由部署者通过环境变量提供，代码里不写任何个人信息。
    mailto = os.environ.get("REFLINT_MAILTO")
    ua = f"reflint/{__version__}"
    return f"{ua} (mailto:{mailto})" if mailto else ua


class SafeClient:
    def __init__(
        self,
        allowed_hosts: frozenset = ALLOWED_HOSTS,
        timeout: float = 15.0,
        min_interval: float = 0.2,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self.allowed_hosts = allowed_hosts
        self.min_interval = min_interval
        self._custom_transport = transport is not None
        self._last: Dict[str, float] = {}
        self._lock = threading.Lock()
        self._client = httpx.Client(
            timeout=timeout,
            headers={"User-Agent": _user_agent()},
            follow_redirects=False,  # 重定向可能跳出白名单，统一拒绝
            transport=transport,
        )

    def check(self, url: str, params: Optional[Mapping[str, str]] = None) -> None:
        parts = urlsplit(url)
        if parts.scheme != "https":
            raise EgressDenied(f"只允许 https：{url}")
        if parts.hostname not in self.allowed_hosts:
            raise EgressDenied(f"域名不在白名单：{parts.hostname}")
        size = len(parts.path) + len(parts.query) + len(urlencode(params or {}))
        if size > MAX_QUERY_CHARS:
            raise EgressDenied(f"请求过长（{size} 字符），疑似外发了正文")

    def _throttle(self, host: str) -> None:
        with self._lock:
            wait = self._last.get(host, 0) + self.min_interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last[host] = time.monotonic()

    def get(self, url: str, params: Optional[Mapping[str, str]] = None) -> httpx.Response:
        self.check(url, params)
        host = urlsplit(url).hostname or ""
        if host == ARXIV_HOST and not self._custom_transport:
            return self._get_arxiv(url, params)
        self._throttle(host)
        return self._client.get(url, params=params)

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
