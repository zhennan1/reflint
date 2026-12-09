"""万方数据开放平台：中文期刊、学位论文、会议论文的元数据检索。

- 接口：POST https://api.wfdata.com/openwanfang/getQuery，请求头 X-App-Key；
- 文档：https://github.com/wanfangdata/wfdata-open-skills
  （skills/wfdata-search/references/api-catalog.md）；
- key：在 https://ai.wfdata.com/ 登录后自助创建，通过环境变量 WFDATA_APP_KEY 提供。

没有 key 时这个源不启用。只为中文文献做标题检索；DOI 查询只在 Crossref、OpenAlex
都没有记录时进行，用来补知网、中文 DOI 注册的期刊论文的元数据。

TODO(zh-sources): 返回格式和检索式按官方文档编写，还没有用真实 key 实测。
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional, Tuple

from ..models import Candidate, Reference
from .base import Resolution, Source, SourceError

API = "https://api.wfdata.com/openwanfang/getQuery"
COLLECTIONS = ["OpenPeriodical", "OpenThesis", "OpenConference"]
FIELDS = ["Id", "Title", "Creator", "PublishYear", "PublishDate", "PeriodicalTitle", "MeetingTitle", "DOI"]
DETAIL_PAGE = "https://d.wanfangdata.com.cn/{kind}/{id}"

_SPECIAL = re.compile(r'[+\-&|!(){}\[\]^"~*?:\\/]')
_OPERATOR = re.compile(r"\b(?:AND|OR|NOT|TO)\b")
_YEAR = re.compile(r"(?<!\d)(1[89]\d\d|20\d\d)(?!\d)")


def _terms(text: str) -> str:
    """把题名或人名变成检索词：去掉检索语法的特殊字符，大写的逻辑运算符改成小写。"""
    text = _SPECIAL.sub(" ", text)
    text = _OPERATOR.sub(lambda m: m.group().lower(), text)
    return " ".join(text.split())


def _phrase(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _strings(value: Any) -> List[str]:
    """字段值可能是字符串、数字、列表，或 protobuf Value 的 JSON 形式。"""
    if value is None or isinstance(value, bool):
        return []
    if isinstance(value, (str, int, float)):
        text = str(value).strip()
        return [text] if text else []
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    if isinstance(value, dict):
        keys = ("stringValue", "numberValue", "listValue", "values", "value")
        return [s for k in keys if k in value for s in _strings(value[k])]
    return []


def _fields(doc: dict) -> Dict[str, List[str]]:
    raw = doc.get("fields")
    if isinstance(raw, dict):
        items = list(raw.items())
    elif isinstance(raw, list):  # map 的另一种 JSON 形式：[{"key": ..., "value": ...}]
        items = [(e.get("key"), e.get("value")) for e in raw if isinstance(e, dict)]
    else:
        raise SourceError("万方返回的文献记录缺少字段")
    return {k: _strings(v) for k, v in items if isinstance(k, str)}


def _first(values: List[str]) -> Optional[str]:
    return values[0] if values else None


def _to_candidate(doc: dict) -> Optional[Candidate]:
    f = _fields(doc)
    titles = f.get("Title", [])
    if not titles:
        return None
    year = _YEAR.search(_first(f.get("PublishYear", [])) or _first(f.get("PublishDate", [])) or "")
    doi = (_first(f.get("DOI", [])) or "").lower() or None
    record_id = _first(f.get("Id", []))
    kind = str(doc.get("resourceType") or doc.get("resource_type") or "").lower()
    page = DETAIL_PAGE.format(kind=kind, id=record_id) if kind and record_id else None
    return Candidate(
        source="wanfang",
        title=titles[0],  # 第一个是中文题名，其后是英文等其他语种题名
        other_titles=titles[1:],
        authors=f.get("Creator", []),
        year=int(year.group(1)) if year else None,
        venue=_first(f.get("PeriodicalTitle", [])) or _first(f.get("MeetingTitle", [])),
        doi=doi,
        url=f"https://doi.org/{doi}" if doi else page,
        record_id=record_id,
    )


def _split_author(ref: Reference, query: str) -> Tuple[str, Optional[str]]:
    """agent 的第三种检索式是"主标题 第一作者"，拆开后分别按题名和作者字段检索。"""
    if ref.authors:
        suffix = " " + ref.authors[0]
        if query.endswith(suffix) and len(query) > len(suffix):
            return query[: -len(suffix)], ref.authors[0]
    return query, None


class WanfangSource(Source):
    name = "wanfang"
    languages = frozenset({"zh"})
    identifiers = frozenset({"doi"})
    fallback_resolver = True
    search_languages_only = True  # 按调用计费，英文文献不查
    auth_hint = "，请检查 WFDATA_APP_KEY 和调用额度"

    def __init__(self, client, app_key: Optional[str] = None) -> None:
        super().__init__(client)
        key = os.environ.get("WFDATA_APP_KEY", "") if app_key is None else app_key
        self.app_key = key.strip()

    @property
    def enabled(self) -> bool:
        return bool(self.app_key)

    def search(self, ref: Reference, query: str, limit: int = 5) -> List[Candidate]:
        title, author = _split_author(ref, query)
        title_terms = _terms(title)
        if not title_terms:
            return []
        expr = f"Title:({title_terms})"
        author_terms = _terms(author or "")
        if author_terms:
            expr += f" AND CreatorForSearch:({author_terms})"
        return self._query(expr, limit)

    def resolve_doi(self, doi: str) -> Resolution:
        # 解析器把 DOI 转成了小写，万方可能按原样存成大写
        expr = " OR ".join(f"DOI:{_phrase(form)}" for form in sorted({doi, doi.upper()}))
        for cand in self._query(expr, 3):
            if cand.doi == doi.lower():
                return Resolution(found=True, candidate=cand)
        # 万方不是 DOI 注册机构，没收录不代表 DOI 不存在
        return Resolution(found=False)

    def _query(self, expr: str, rows: int) -> List[Candidate]:
        payload = {
            "collections": COLLECTIONS,
            "query": expr,
            "returned_fields": FIELDS,
            "sort": {"sorts": [{"by": "score", "order": "DESC"}]},
            "rows": rows,
        }
        data = self._json(self._post_json(API, payload, headers={"X-App-Key": self.app_key}))
        if not isinstance(data, dict):
            raise SourceError("万方返回的检索结果格式无法识别")
        docs = data.get("documents")
        if docs is None:
            # protobuf 转 JSON 时会省略空列表和 0，没有命中时返回体可能只有 numFound 或为空
            has_total = "numFound" in data or "num_found" in data
            total = data.get("numFound", data.get("num_found"))
            if data and not (has_total and str(total) == "0"):
                message = data.get("message") or data.get("code")
                raise SourceError(f"万方返回错误：{message}" if message else "万方返回的检索结果格式无法识别")
            docs = []
        if not isinstance(docs, list):
            raise SourceError("万方返回的检索结果格式无法识别")
        return [c for c in (_to_candidate(d) for d in docs if isinstance(d, dict)) if c]
