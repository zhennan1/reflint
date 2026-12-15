"""arXiv：预印本。arXiv ID 是否存在以它为准。"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import List

from ..models import Candidate, Reference
from .base import Resolution, Source, SourceError

API = "https://export.arxiv.org/api/query"
NS = {"a": "http://www.w3.org/2005/Atom"}


def _entries(xml_text: str) -> List[Candidate]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise SourceError("arXiv 返回的 XML 无法解析") from e
    out: List[Candidate] = []
    for e in root.findall("a:entry", NS):
        eid = (e.findtext("a:id", default="", namespaces=NS) or "").strip()
        title = " ".join((e.findtext("a:title", default="", namespaces=NS) or "").split())
        # 查询不存在的 ID 时，arXiv 会返回一个标题为 "Error" 的条目
        if not eid or title.lower() == "error":
            continue
        published = e.findtext("a:published", default="", namespaces=NS) or ""
        m = re.search(r"abs/(.+?)(v\d+)?$", eid)
        out.append(
            Candidate(
                source="arxiv",
                title=title,
                authors=[
                    a.findtext("a:name", default="", namespaces=NS)
                    for a in e.findall("a:author", NS)
                ],
                year=int(published[:4]) if published[:4].isdigit() else None,
                venue="arXiv",
                url=eid,
                record_id=m.group(1) if m else eid,
            )
        )
    return out


class ArxivSource(Source):
    name = "arxiv"
    languages = frozenset({"en"})
    identifiers = frozenset({"arxiv"})
    max_network_retries = 1  # arXiv 只允许单连接，一条反复超时会拖住所有任务

    def resolve_arxiv(self, arxiv_id: str) -> Resolution:
        r = self._get(API, {"id_list": arxiv_id})
        found = _entries(r.text) if r is not None else []
        if not found:
            return Resolution(found=False, authoritative=True)
        return Resolution(found=True, candidate=found[0])

    def search(self, ref: Reference, query: str, limit: int = 5) -> List[Candidate]:
        if ref.authors and query.endswith(" " + ref.authors[0]):
            # "主标题 第一作者"这种检索式放进题名短语里不可能命中，arXiv 还常常因此超时；
            # 加作者条件只会缩小题名检索的结果，所以直接跳过
            raise NotImplementedError
        r = self._get(API, {"search_query": f'ti:"{query}"', "max_results": str(limit)})
        return _entries(r.text) if r is not None else []
