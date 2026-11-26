"""最小 BibTeX 解析器（处理嵌套花括号和引号值），不引入第三方依赖。"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from ..models import Reference
from .common import detect_lang, find_arxiv, find_doi, strip_latex

ENTRY_RE = re.compile(r"@(\w+)\s*\{", re.I)
SKIP_TYPES = {"comment", "string", "preamble"}


def _read_braced(text: str, i: int) -> Tuple[str, int]:
    """text[i] == '{'，返回配对括号内的内容和结束位置之后的下标。"""
    depth, start = 0, i
    while i < len(text):
        c = text[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1 : i], i + 1
        i += 1
    return text[start + 1 :], len(text)


def _parse_fields(body: str) -> Tuple[Optional[str], Dict[str, str]]:
    key, _, rest = body.partition(",")
    fields: Dict[str, str] = {}
    i = 0
    while i < len(rest):
        m = re.compile(r"\s*([\w\-]+)\s*=\s*").match(rest, i)
        if not m:
            i += 1
            continue
        name, i = m.group(1).lower(), m.end()
        if i < len(rest) and rest[i] == "{":
            value, i = _read_braced(rest, i)
        elif i < len(rest) and rest[i] == '"':
            j = rest.find('"', i + 1)
            j = len(rest) if j < 0 else j
            value, i = rest[i + 1 : j], j + 1
        else:
            m2 = re.compile(r"[^,]*").match(rest, i)
            value, i = m2.group(0), m2.end()
        fields[name] = strip_latex(value)
    return key.strip() or None, fields


def _split_authors(s: str) -> List[str]:
    return [a.strip() for a in re.split(r"\s+and\s+", s) if a.strip()]


def parse_bibtex(text: str) -> List[Reference]:
    refs: List[Reference] = []
    for m in ENTRY_RE.finditer(text):
        if m.group(1).lower() in SKIP_TYPES:
            continue
        body, end = _read_braced(text, m.end() - 1)
        raw = text[m.start() : end]
        key, f = _parse_fields(body)
        year = f.get("year", "")
        title = f.get("title")
        refs.append(
            Reference(
                raw=raw,
                key=key,
                title=title,
                authors=_split_authors(f.get("author", "")),
                year=int(year[:4]) if year[:4].isdigit() else None,
                venue=f.get("journal") or f.get("booktitle") or f.get("publisher"),
                doi=find_doi(f.get("doi", "")) or find_doi(f.get("url", "")),
                arxiv_id=find_arxiv("arxiv:" + f["eprint"]) if "eprint" in f else find_arxiv(raw),
                url=f.get("url"),
                lang=detect_lang((title or "") + f.get("author", "")),
            )
        )
    return refs
