from __future__ import annotations

from typing import List

from ..net import SafeClient
from .arxiv import ArxivSource
from .base import Resolution, Source, SourceError
from .crossref import CrossrefSource
from .dblp import DblpSource
from .doiorg import DoiOrgSource
from .openalex import OpenAlexSource
from .wanfang import WanfangSource


def default_sources(client: SafeClient) -> List[Source]:
    # TODO(sources): 接入 Semantic Scholar（api.semanticscholar.org，已在白名单）。
    #   不带 key 时实测 8 次请求全部返回 HTTP 429，需要按 key 启用。
    # 顺序有意义：按标识符查询时，doi.org 和万方只在前面的源没有结论时才查。
    return [
        CrossrefSource(client),
        OpenAlexSource(client),
        DoiOrgSource(client),
        WanfangSource(client),  # 需要 WFDATA_APP_KEY，否则不启用
        DblpSource(client),
        ArxivSource(client),
    ]


__all__ = ["Source", "SourceError", "Resolution", "default_sources"]
