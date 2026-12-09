"""确定性字段比对。结论依据全部来自这里的规则，LLM 不参与打分。"""

from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher
from typing import List, Optional, Tuple

from .models import Candidate, FieldDiff, Reference, Severity

# 阈值。改动需要在 eval/ 上重新跑评测，并在 PR 里附上前后指标。
SAME_TITLE = 0.93  # 以上视为同一标题
CLOSE_TITLE = 0.80  # 介于两者之间：可能是同一文献但标题被改动过
UNRELATED_TITLE = 0.50  # 以下视为完全不同的文献


def normalize(s: Optional[str]) -> str:
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = re.sub(r"[^\w\s]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def title_similarity(a: Optional[str], b: Optional[str]) -> float:
    na, nb = normalize(a), normalize(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    # TODO(matching): 处理副标题（"Title: Subtitle" 只写了主标题）的情况，目前会被扣分
    return SequenceMatcher(None, na, nb).ratio()


def family_name(name: str) -> str:
    # TODO(matching): 中文作者的拼音写法（"Zhang San" vs "张三"）目前无法匹配
    name = name.strip()
    if re.search(r"[一-鿿]", name):
        return name.replace(" ", "")  # 中文姓名整体比较
    if "," in name:  # "Vaswani, Ashish"
        return normalize(name.split(",")[0])
    parts = normalize(name).split()
    return parts[-1] if parts else ""


def compare_authors(ours: List[str], theirs: List[str]) -> Tuple[Severity, str]:
    if not ours or not theirs:
        return Severity.OK, ""
    a = [family_name(x) for x in ours if x]
    b = {family_name(x) for x in theirs if x}
    if not a:
        return Severity.OK, ""
    if a[0] not in b:
        return Severity.MAJOR, "第一作者不一致"
    missing = [x for x in a if x not in b]
    if missing:
        return Severity.MINOR, f"{len(missing)} 位作者未在记录中找到"
    return Severity.OK, ""


def compare(ref: Reference, cand: Candidate) -> Tuple[float, List[FieldDiff]]:
    """返回 (标题相似度, 字段差异列表)。记录有多个语种的题名时，取与引用最接近的一个。"""
    sim, title = max(
        ((title_similarity(ref.title, t), t) for t in [cand.title, *cand.other_titles] if t),
        key=lambda pair: pair[0],
        default=(0.0, cand.title),
    )
    diffs: List[FieldDiff] = []

    if ref.title and SAME_TITLE > sim >= CLOSE_TITLE:
        diffs.append(FieldDiff("title", ref.title, title, Severity.MAJOR))
    elif ref.title and sim >= SAME_TITLE and normalize(ref.title) != normalize(title):
        diffs.append(FieldDiff("title", ref.title, title, Severity.MINOR))

    sev, _note = compare_authors(ref.authors, cand.authors)
    if sev != Severity.OK:
        diffs.append(FieldDiff("authors", "; ".join(ref.authors), "; ".join(cand.authors), sev))

    if ref.year and cand.year and ref.year != cand.year:
        # 预印本和正式发表常差一年，算轻微
        sev = Severity.MINOR if abs(ref.year - cand.year) == 1 else Severity.MAJOR
        diffs.append(FieldDiff("year", str(ref.year), str(cand.year), sev))

    if ref.doi and cand.doi and ref.doi.lower() != cand.doi.lower():
        diffs.append(FieldDiff("doi", ref.doi, cand.doi, Severity.MAJOR))

    # TODO(matching): 比对出处（venue）。需要处理缩写（"Proc. NeurIPS" vs
    #   "Advances in Neural Information Processing Systems"），暂不计入结论。
    return sim, diffs


def score(sim: float, diffs: List[FieldDiff]) -> float:
    """用于在多个候选中排序。"""
    penalty = sum(0.1 if d.severity == Severity.MAJOR else 0.02 for d in diffs)
    return sim - penalty
