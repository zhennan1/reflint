from __future__ import annotations

from typing import List

from ..net import SafeClient
from .arxiv import ArxivSource
from .base import Resolution, Source, SourceError
from .chinese import ChinesePlaceholderSource
from .crossref import CrossrefSource
from .dblp import DblpSource
from .openalex import OpenAlexSource


def default_sources(client: SafeClient) -> List[Source]:
    # TODO(sources): 接入 Semantic Scholar（api.semanticscholar.org，已在白名单）作为第五个英文源
    return [
        CrossrefSource(client),
        OpenAlexSource(client),
        DblpSource(client),
        ArxivSource(client),
        ChinesePlaceholderSource(client),
    ]


__all__ = ["Source", "SourceError", "Resolution", "default_sources"]
