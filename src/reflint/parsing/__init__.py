"""参考文献解析：本地完成，不调用任何外部服务。"""

from __future__ import annotations

from pathlib import Path
from typing import List

from ..models import Reference
from .bibtex import parse_bibtex
from .plaintext import parse_plaintext, parse_latex_bibliography


def parse_text(text: str, fmt: str = "auto") -> List[Reference]:
    if fmt == "auto":
        if "@" in text and "{" in text and "=" in text:
            fmt = "bibtex"
        elif "\\bibitem" in text:
            fmt = "latex"
        else:
            fmt = "text"
    if fmt == "bibtex":
        return parse_bibtex(text)
    if fmt == "latex":
        return parse_latex_bibliography(text)
    return parse_plaintext(text)


def parse_file(path: Path) -> List[Reference]:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        from .pdf import extract_reference_section

        return parse_plaintext(extract_reference_section(path))
    text = path.read_text(encoding="utf-8", errors="replace")
    fmt = {".bib": "bibtex", ".tex": "latex", ".bbl": "latex"}.get(suffix, "auto")
    return parse_text(text, fmt)


__all__ = ["parse_text", "parse_file", "parse_bibtex", "parse_plaintext"]
