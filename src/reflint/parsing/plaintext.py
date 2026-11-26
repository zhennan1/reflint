"""纯文本参考文献列表的启发式解析。

覆盖两类常见格式：GB/T 7714（中文论文常用）和 APA / IEEE 风格。
启发式解析不了的条目，后续交给 LLM 做结构化提取（见 llm.py），
但 LLM 只会收到参考文献条目本身，不会收到正文。
"""

from __future__ import annotations

import re
from typing import List, Optional

from ..models import Reference
from .common import detect_lang, find_arxiv, find_doi, find_year, strip_latex

ITEM_START = re.compile(r"^\s*(?:\[\d+\]|\d+[\.\)、]|［\d+］)\s*")
GBT_TYPE = re.compile(r"\[(?:J|M|C|D|R|N|P|S|EB/OL|J/OL|Z|A)\]", re.I)


def split_items(text: str) -> List[str]:
    """有编号按编号切；无编号时有空行按段落切，否则一行一条。"""
    lines = [ln.strip() for ln in text.splitlines()]
    if any(ITEM_START.match(ln) for ln in lines):
        items: List[str] = []
        for ln in lines:
            if not ln:
                continue
            if ITEM_START.match(ln) or not items:
                items.append(ITEM_START.sub("", ln))
            else:
                items[-1] += " " + ln
        return items
    if any(not ln for ln in lines) and sum(1 for ln in lines if ln) > 1:
        paras = re.split(r"\n\s*\n", text.strip())
        return [" ".join(p.split()) for p in paras if p.strip()]
    return [ln for ln in lines if ln]


# 姓里不能有句点，以免把 IEEE 的 "A. Vaswani, N. Shazeer" 误认成 APA
APA_AUTHOR = re.compile(r"\s*&?\s*([^\s,&.][^,&.]*?),\s*((?:[A-Z]\.\s*-?\s*)+),?")


def _authors_from(segment: str) -> List[str]:
    segment = re.sub(r"\bet al\.?|等", "", segment)
    if APA_AUTHOR.match(segment):  # APA："He, K., Zhang, X., & Sun, J."
        return [f"{fam.strip()}, {ini.strip()}" for fam, ini in APA_AUTHOR.findall(segment)]
    parts = re.split(r",|，|;|；|\band\b|&", segment)
    return [p.strip(" .") for p in parts if p.strip(" .")]


def _parse_gbt(item: str) -> Reference:
    # 作者. 题名[J]. 刊名, 年, 卷(期): 页.
    head, venue_part = GBT_TYPE.split(item, maxsplit=1)
    authors_part, title = head, ""
    for sep in (". ", "．", "."):
        if sep in head:
            authors_part, _, title = head.partition(sep)
            break
    venue = venue_part.strip(" .．").split(",")[0].split("，")[0].strip() or None
    return Reference(
        raw=item,
        title=title.strip(" .．") or None,
        authors=_authors_from(authors_part),
        year=find_year(venue_part) or find_year(item),
        venue=venue,
        doi=find_doi(item),
        arxiv_id=find_arxiv(item),
        lang=detect_lang(item),
    )


def _parse_western(item: str) -> Reference:
    title: Optional[str] = None
    authors: List[str] = []
    quoted = re.search(r"[\"“](.+?)[\"”]", item)
    if quoted:  # IEEE: A. Author, "Title," Venue, 2020.
        title = quoted.group(1).strip(" ,.")
        authors = _authors_from(item[: quoted.start()])
    else:
        apa = re.search(r"\((\d{4})[a-z]?\)\.?\s*(.+?)\.\s", item + " ")
        if apa:  # APA: Author, A. (2020). Title. Venue.
            title = apa.group(2).strip()
            authors = _authors_from(item[: apa.start()])
        else:  # 兜底：第一句当作者，第二句当题名
            segs = [s.strip() for s in re.split(r"\.\s+", item) if s.strip()]
            if len(segs) >= 2:
                authors, title = _authors_from(segs[0]), segs[1]
    return Reference(
        raw=item,
        title=title,
        authors=authors,
        year=find_year(item),
        doi=find_doi(item),
        arxiv_id=find_arxiv(item),
        lang=detect_lang(item),
    )


def parse_item(item: str) -> Reference:
    return _parse_gbt(item) if GBT_TYPE.search(item) else _parse_western(item)


def parse_plaintext(text: str) -> List[Reference]:
    return [parse_item(i) for i in split_items(text)]


def parse_latex_bibliography(text: str) -> List[Reference]:
    chunks = re.split(r"\\bibitem(?:\[[^\]]*\])?\{([^}]*)\}", text)
    refs: List[Reference] = []
    # chunks: [前文, key1, 内容1, key2, 内容2, ...]
    for key, body in zip(chunks[1::2], chunks[2::2]):
        body = body.split("\\end{thebibliography}")[0]
        ref = parse_item(strip_latex(body.replace("\\newblock", " ")))
        ref.key = key
        refs.append(ref)
    return refs
