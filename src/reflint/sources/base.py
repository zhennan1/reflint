from __future__ import annotations

import time
from abc import ABC
from dataclasses import dataclass
from typing import Any, Callable, FrozenSet, List, Mapping, Optional

import httpx

from ..models import Candidate, Reference
from ..net import EgressDenied, SafeClient


RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


class SourceError(RuntimeError):
    """网络错误、限流、格式变化等。它意味着"没查成"，绝不意味着"不存在"。"""


@dataclass
class Resolution:
    """按标识符（DOI / arXiv ID）查询的结果。

    found=False 且 authoritative=True 表示数据源明确回答"这个标识符不存在"，
    这是判定"疑似虚构"仅有的两种依据之一（另一种是标识符指向了别的文献）。
    found=True 而 candidate 为空表示标识符已注册，但来源不提供题名等元数据（如 doi.org）。
    """

    found: bool
    candidate: Optional[Candidate] = None
    authoritative: bool = False
    note: str = ""


class Source(ABC):
    """数据源接口。新增数据源：继承本类，实现 search，按需实现 resolve_*，
    再在 sources/__init__.py 的 default_sources 里注册。所有请求必须走 self.client。"""

    name: str = "base"
    # 这个源对哪些语言的文献有实质覆盖，用于选源和生成覆盖说明
    languages: FrozenSet[str] = frozenset({"en"})
    # 能按哪类标识符精确查询："doi" / "arxiv"
    identifiers: FrozenSet[str] = frozenset()
    # True：只在排在前面的源既没查到记录、也没确认"不存在"时才按标识符查询
    fallback_resolver: bool = False
    # True：只为 languages 里的语言做标题检索（按调用计费的源用）
    search_languages_only: bool = False

    def __init__(self, client: SafeClient) -> None:
        self.client = client

    def search(self, ref: Reference, query: str, limit: int = 5) -> List[Candidate]:
        raise NotImplementedError

    def resolve_doi(self, doi: str) -> Resolution:
        raise NotImplementedError

    def resolve_arxiv(self, arxiv_id: str) -> Resolution:
        raise NotImplementedError

    max_retries: int = 3  # 限流和服务端临时错误
    max_network_retries: int = 2  # 超时、断连。每次可能等满超时时间，所以次数更少
    retry_delay: float = 1.0
    # 服务端要求等待更久时（例如当日额度用完）不再重试，直接记为查询失败
    max_retry_after: float = 15.0
    # HTTP 401/403 时附在错误信息后的提示，需要 key 的源填写
    auth_hint: str = ""

    # 附在每次 GET 上的请求头，需要 key 的源填写。key 放在请求头里，不会进入网址和日志
    get_headers: Optional[Mapping[str, str]] = None

    def _get(self, url: str, params: Optional[dict] = None) -> Optional[httpx.Response]:
        return self._send(
            lambda: self.client.get(url, params=params, headers=self.get_headers), none_on_404=True
        )

    def _post_json(self, url: str, payload: Any, headers: Optional[Mapping[str, str]] = None) -> httpx.Response:
        r = self._send(lambda: self.client.post_json(url, payload, headers=headers), none_on_404=False)
        assert r is not None
        return r

    def _send(self, request: Callable[[], httpx.Response], none_on_404: bool) -> Optional[httpx.Response]:
        network_failures = retries = 0
        while True:
            try:
                r = request()
            except EgressDenied:
                raise  # 策略违规是程序错误，必须暴露出来
            except httpx.TransportError as e:
                if network_failures >= min(self.max_network_retries, self.max_retries):
                    raise SourceError(f"{self.name} 请求失败：{e or type(e).__name__}") from e
                time.sleep(self.retry_delay * 2**network_failures)
                network_failures += 1
                continue
            except Exception as e:
                raise SourceError(f"{self.name} 请求失败：{e}") from e
            if r.status_code not in RETRY_STATUS or retries >= self.max_retries:
                break
            retry_after = r.headers.get("retry-after", "")
            wait = float(retry_after) if retry_after.isdigit() else self.retry_delay * 2**retries
            if wait > self.max_retry_after:
                break
            time.sleep(wait)
            retries += 1
        if r.status_code == 404 and none_on_404:
            return None
        if r.status_code == 429:
            raise SourceError(f"{self.name} 限流（HTTP 429），重试 {retries} 次后仍失败")
        if r.status_code in (401, 403):
            raise SourceError(f"{self.name} 拒绝访问（HTTP {r.status_code}）{self.auth_hint}")
        if r.status_code == 202 or "text/html" in r.headers.get("content-type", ""):
            raise SourceError(f"{self.name} 返回了网页而不是数据（可能是人机验证），已跳过")
        if r.status_code != 200:
            raise SourceError(f"{self.name} 返回 HTTP {r.status_code}")
        return r

    def _get_json(self, url: str, params: Optional[dict] = None) -> Optional[Any]:
        r = self._get(url, params)
        return None if r is None else self._json(r)

    def _json(self, r: httpx.Response) -> Any:
        try:
            return r.json()
        except ValueError as e:
            raise SourceError(f"{self.name} 返回了非 JSON 内容") from e
