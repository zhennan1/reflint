from __future__ import annotations

import re
from typing import Optional

DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s,;\"'<>\]}]+)", re.I)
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
    return m.group(1).rstrip(".").lower() if m else None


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
