"""DBLP：计算机领域会议论文覆盖最好。

现状（2026-11）：dblp.org 的搜索 API 对程序访问返回人机验证页（HTTP 202 + HTML），
不能也不应绕过，所以默认关闭（enabled = False）。
TODO(sources): 改用 DBLP 官方数据转储（dblp.xml.gz，CC0）在本地建索引查询，
  或确认是否有官方允许的 API 访问方式后再开启。
"""

from __future__ import annotations

from typing import List

from ..models import Candidate, Reference
from .base import Source

API = "https://dblp.org/search/publ/api"


class DblpSource(Source):
    name = "dblp"
    languages = frozenset({"en"})
    enabled = False

    def search(self, ref: Reference, query: str, limit: int = 5) -> List[Candidate]:
        data = self._get_json(API, {"q": query, "format": "json", "h": str(limit)})
        hits = (((data or {}).get("result") or {}).get("hits") or {}).get("hit", [])
        out: List[Candidate] = []
        for h in hits:
            info = h.get("info", {})
            authors = (info.get("authors") or {}).get("author", [])
            if isinstance(authors, dict):  # 只有一个作者时 DBLP 返回对象而不是列表
                authors = [authors]
            year = str(info.get("year", ""))
            out.append(
                Candidate(
                    source="dblp",
                    title=(info.get("title") or "").rstrip("."),
                    authors=[a.get("text", "") for a in authors],
                    year=int(year) if year.isdigit() else None,
                    venue=info.get("venue"),
                    doi=(info.get("doi") or "").lower() or None,
                    url=info.get("url"),
                    record_id=info.get("key"),
                )
            )
        return out
