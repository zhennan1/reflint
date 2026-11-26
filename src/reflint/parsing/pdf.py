"""从 PDF 中只截取参考文献部分。正文从不离开本机。"""

from __future__ import annotations

import re
from pathlib import Path

HEADINGS = re.compile(r"^\s*(references|bibliography|参考文献|参 考 文 献)\s*$", re.I | re.M)


def extract_reference_section(path: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as e:  # pragma: no cover
        raise RuntimeError("解析 PDF 需要安装可选依赖：uv sync --extra pdf") from e
    text = "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)
    matches = list(HEADINGS.finditer(text))
    if not matches:
        raise ValueError("没有找到“参考文献 / References”标题，请直接粘贴参考文献列表")
    # 取最后一个标题之后的内容（目录里也可能出现这个词）
    return text[matches[-1].end() :]
