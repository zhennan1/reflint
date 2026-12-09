from __future__ import annotations

import re
from typing import Optional

# 中文标点（全角逗号、句号等）不会出现在 DOI 里，GB/T 7714 条目常把它们紧接在 DOI 后面
DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s,;\"'<>\]}\u3000-\u303f\uff01-\uff0f\uff1a-\uff20]+)", re.I)
ARXIV_RE = re.compile(
    r"(?:arxiv[:\s/]*|arxiv\.org/(?:abs|pdf)/)(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?",
    re.I,
)
YEAR_RE = re.compile(r"(?<!\d)(19[5-9]\d|20[0-4]\d)(?!\d)")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def detect_lang(text: str) -> str:
    return "zh" if len(CJK_RE.findall(text or "")) >= 2 else "en"


def find_doi(text: str) -> Optional[str]:
    m = DOI_RE.search(text or "")
    if not m:
        return None
    doi = m.group(1).rstrip(".")
    # "(doi:10.1/x)" 会把右括号一起截进来；DOI 里成对的括号要保留
    while doi.endswith(")") and doi.count(")") > doi.count("("):
        doi = doi[:-1].rstrip(".")
    return doi.lower()


def find_arxiv(text: str) -> Optional[str]:
    m = ARXIV_RE.search(text or "")
    return m.group(1) if m else None


def find_year(text: str) -> Optional[int]:
    years = YEAR_RE.findall(text or "")
    return int(years[0]) if years else None


def strip_latex(s: str) -> str:
    s = re.sub(r"\\[a-zA-Z]+\s*", " ", s)
    s = s.replace("{", "").replace("}", "").replace("~", " ")
    return re.sub(r"\s+", " ", s).strip()
