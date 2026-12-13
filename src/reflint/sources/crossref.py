"""Crossref：查询 Crossref 注册的 DOI 和文献元数据。"""

from __future__ import annotations

from typing import List
from urllib.parse import quote

from ..models import Candidate, Reference
from .base import Resolution, Source, SourceError

API = "https://api.crossref.org/works"
FIELDS = "DOI,title,author,issued,container-title"


def _to_candidate(item: dict) -> Candidate:
    title = (item.get("title") or [""])[0]
    authors = [
        " ".join(x for x in (a.get("given"), a.get("family")) if x) or a.get("name", "")
        for a in item.get("author", [])
    ]
    parts = (item.get("issued") or {}).get("date-parts") or [[None]]
    year = parts[0][0] if parts and parts[0] else None
    doi = (item.get("DOI") or "").lower() or None
    return Candidate(
        source="crossref",
        title=title,
        authors=authors,
        year=year,
        venue=(item.get("container-title") or [None])[0],
        doi=doi,
        url=f"https://doi.org/{doi}" if doi else None,
        record_id=doi,
    )


class CrossrefSource(Source):
    name = "crossref"
    languages = frozenset({"en", "zh"})  # 部分中文期刊也注册了 Crossref DOI
    identifiers = frozenset({"doi"})

    def resolve_doi(self, doi: str) -> Resolution:
        data = self._get_json(f"{API}/{quote(doi, safe='/')}")
        if data is None:
            # Crossref 404 只说明 Crossref 没有。DOI 还有其他注册机构（DataCite、
            # 中文 DOI 等），严格来说要都查过才算"不存在"。
            # TODO(sources): 404 后再查 DataCite（api.datacite.org）再下"不存在"的结论
            return Resolution(found=False)
        if not isinstance(data, dict) or not isinstance(data.get("message"), dict):
            raise SourceError("Crossref 返回的 DOI 记录缺少元数据")
        return Resolution(found=True, candidate=_to_candidate(data["message"]))

    def search(self, ref: Reference, query: str, limit: int = 5) -> List[Candidate]:
        # 只取用得到的字段，响应从几十 KB 降到几 KB
        params = {"query.bibliographic": query, "rows": str(limit), "select": FIELDS}
        data = self._get_json(API, params)
        items = ((data or {}).get("message") or {}).get("items", [])
        return [_to_candidate(i) for i in items]
