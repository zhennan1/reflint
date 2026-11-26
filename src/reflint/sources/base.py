from __future__ import annotations

import time
from abc import ABC
from dataclasses import dataclass
from typing import Any, FrozenSet, List, Optional

from ..models import Candidate, Reference
from ..net import EgressDenied, SafeClient


class SourceError(RuntimeError):
    """网络错误、限流、格式变化等。它意味着"没查成"，绝不意味着"不存在"。"""


@dataclass
class Resolution:
    """按标识符（DOI / arXiv ID）查询的结果。

    found=False 且 authoritative=True 表示数据源明确回答"这个标识符不存在"，
    这是判定"疑似虚构"仅有的两种依据之一（另一种是标识符指向了别的文献）。
    """

    found: bool
    candidate: Optional[Candidate] = None
    authoritative: bool = False


class Source(ABC):
    """数据源接口。新增数据源：继承本类，实现 search，按需实现 resolve_*，
    再在 sources/__init__.py 的 default_sources 里注册。所有请求必须走 self.client。"""

    name: str = "base"
    # 这个源对哪些语言的文献有实质覆盖，用于选源和生成覆盖说明
    languages: FrozenSet[str] = frozenset({"en"})
    # 能按哪类标识符精确查询："doi" / "arxiv"
    identifiers: FrozenSet[str] = frozenset()

    def __init__(self, client: SafeClient) -> None:
        self.client = client

    def search(self, ref: Reference, query: str, limit: int = 5) -> List[Candidate]:
        raise NotImplementedError

    def resolve_doi(self, doi: str) -> Resolution:
        raise NotImplementedError

    def resolve_arxiv(self, arxiv_id: str) -> Resolution:
        raise NotImplementedError

    max_retries: int = 3

    def _get(self, url: str, params: Optional[dict] = None):
        for attempt in range(self.max_retries + 1):
            try:
                r = self.client.get(url, params=params)
            except EgressDenied:
                raise  # 策略违规是程序错误，必须暴露出来
            except Exception as e:
                raise SourceError(f"{self.name} 请求失败：{e}") from e
            if r.status_code not in (429, 503) or attempt == self.max_retries:
                break
            retry_after = r.headers.get("retry-after", "")
            time.sleep(min(float(retry_after), 10.0) if retry_after.isdigit() else 1.0 * 2**attempt)
        if r.status_code == 404:
            return None
        if r.status_code == 429:
            raise SourceError(f"{self.name} 限流（HTTP 429），重试 {self.max_retries} 次后仍失败")
        if r.status_code == 202 or "text/html" in r.headers.get("content-type", ""):
            raise SourceError(f"{self.name} 返回了网页而不是数据（可能是人机验证），已跳过")
        if r.status_code != 200:
            raise SourceError(f"{self.name} 返回 HTTP {r.status_code}")
        return r

    def _get_json(self, url: str, params: Optional[dict] = None) -> Optional[Any]:
        r = self._get(url, params)
        if r is None:
            return None
        try:
            return r.json()
        except ValueError as e:
            raise SourceError(f"{self.name} 返回了非 JSON 内容") from e
