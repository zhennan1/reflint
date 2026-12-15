"""OpenAlex：覆盖面最广的开放学术图谱，含部分中文期刊（约 37% 的中文核心期刊）。

匿名访问按 IP 计额度，每天约 100 次检索；在 https://openalex.org/settings/api-key 免费申请 key，
通过环境变量 OPENALEX_API_KEY 提供后约为每天 1000 次。按 DOI 查询不计额度。
（https://help.openalex.org/how-to-use-the-api/rate-limits-and-authentication）
"""

from __future__ import annotations

import os
from typing import List, Optional

from ..models import Candidate, Reference
from .base import Resolution, Source

API = "https://api.openalex.org/works"


def _to_candidate(w: dict) -> Candidate:
    doi = (w.get("doi") or "").replace("https://doi.org/", "").lower() or None
    venue = ((w.get("primary_location") or {}).get("source") or {}).get("display_name")
    return Candidate(
        source="openalex",
        title=w.get("title") or w.get("display_name") or "",
        authors=[
            (a.get("author") or {}).get("display_name", "") for a in w.get("authorships", [])
        ],
        year=w.get("publication_year"),
        venue=venue,
        doi=doi,
        url=w.get("id"),
        record_id=w.get("id"),
    )


class OpenAlexSource(Source):
    name = "openalex"
    languages = frozenset({"en", "zh"})
    identifiers = frozenset({"doi"})
    auth_hint = "，请检查 OPENALEX_API_KEY"

    def __init__(self, client, api_key: Optional[str] = None) -> None:
        super().__init__(client)
        key = (os.environ.get("OPENALEX_API_KEY", "") if api_key is None else api_key).strip()
        self.get_headers = {"Authorization": f"Bearer {key}"} if key else None

    def resolve_doi(self, doi: str) -> Resolution:
        data = self._get_json(f"{API}/doi:{doi}")
        if data is None:
            # OpenAlex 没收录不代表 DOI 不存在，所以不是权威否定
            return Resolution(found=False, authoritative=False)
        return Resolution(found=True, candidate=_to_candidate(data))

    def search(self, ref: Reference, query: str, limit: int = 5) -> List[Candidate]:
        params = {"search": query, "per-page": str(limit)}
        # TODO(sources): 有年份时加 filter=publication_year:{y-1}-{y+1} 缩小范围
        data = self._get_json(API, params)
        return [_to_candidate(w) for w in (data or {}).get("results", [])]
