"""四态判定。

最重要的一条规则由这里的代码保证，而不是靠提示词：
    "在所有库里都查不到" 只能得出 "未能核实"，永远不会得出 "疑似虚构"。

"疑似虚构"只有两种正面证据：
  1. 文献自带的 DOI / arXiv ID 被权威源明确回答"不存在"，且按标题也搜不到；
  2. 文献自带的标识符指向的是一篇完全不同的文献，且按标题也搜不到。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from .matching import CLOSE_TITLE, SAME_TITLE, UNRELATED_TITLE, compare, score
from .models import AttemptStatus, Candidate, CheckResult, FieldDiff, Reference, Severity, SourceAttempt, Status


@dataclass
class Evidence:
    """Agent 收集到的全部证据，交给 decide() 做判定。"""

    identifier_missing: List[str] = field(default_factory=list)  # 确认所管辖标识符不存在的来源
    identifier_hits: List[Candidate] = field(default_factory=list)  # 按标识符查到的记录
    search_hits: List[Candidate] = field(default_factory=list)
    attempts: List[SourceAttempt] = field(default_factory=list)
    sources_queried: List[str] = field(default_factory=list)
    sources_failed: List[str] = field(default_factory=list)


def best_match(ref: Reference, cands: List[Candidate]) -> Tuple[Optional[Candidate], float, List[FieldDiff]]:
    best: Tuple[Optional[Candidate], float, List[FieldDiff]] = (None, 0.0, [])
    best_score = -1.0
    for c in cands:
        sim, diffs = compare(ref, c)
        s = score(sim, diffs)
        if s > best_score:
            best, best_score = (c, sim, diffs), s
    return best


def coverage_note(ref: Reference, ev: Evidence) -> str:
    parts = []
    if ev.sources_queried:
        parts.append("已查询：" + "、".join(ev.sources_queried))
    if ev.sources_failed:
        parts.append("查询失败：" + "、".join(ev.sources_failed))
    if ref.lang == "zh":
        parts.append("中文文献在现有数据源中覆盖不完整，查不到不代表文献不存在")
    return "；".join(parts)


def decide(ref: Reference, ev: Evidence) -> CheckResult:
    pool = ev.identifier_hits + ev.search_hits
    cand, sim, diffs = best_match(ref, pool)
    result = CheckResult(
        reference=ref,
        status=Status.UNVERIFIED,
        best=cand,
        title_similarity=round(sim, 3) if cand else None,
        diffs=diffs,
        attempts=ev.attempts,
        coverage_note=coverage_note(ref, ev),
    )
    title_found = cand is not None and sim >= CLOSE_TITLE

    # 没有标题时，只能依赖标识符
    if not ref.title and ev.identifier_hits:
        result.best, result.diffs = ev.identifier_hits[0], compare(ref, ev.identifier_hits[0])[1]
        result.status = Status.VERIFIED if not _has_major(result.diffs) else Status.METADATA_MISMATCH
        result.reasons.append("条目缺少标题，仅按标识符核实")
        return result

    if title_found:
        if ev.identifier_missing and not ev.identifier_hits:
            result.status = Status.METADATA_MISMATCH
            result.reasons.append(
                f"文献存在，但所给标识符在 {'、'.join(ev.identifier_missing)} 中不存在，请改用记录中的标识符"
            )
        elif sim >= SAME_TITLE and not _has_major(diffs):
            result.status = Status.VERIFIED
            result.reasons.append(f"在 {cand.source} 找到匹配记录")
        else:
            result.status = Status.METADATA_MISMATCH
            result.reasons.append(f"在 {cand.source} 找到相近记录，但有字段不一致")
        return result

    # 走到这里：按标题没找到可信匹配
    title_checks = [attempt for attempt in ev.attempts if attempt.action == "search"]
    checked_title = ref.title and title_checks and all(
        attempt.status in (AttemptStatus.HIT, AttemptStatus.MISS) for attempt in title_checks
    )
    if checked_title and ev.identifier_missing and not ev.identifier_hits:
        result.status = Status.SUSPECTED_FABRICATED
        result.best, result.title_similarity, result.diffs = None, None, []
        result.reasons.append(
            f"所给标识符在 {'、'.join(ev.identifier_missing)} 中不存在，且按标题未检索到该文献"
        )
        return result

    if checked_title and ev.identifier_hits:
        id_sim, _ = compare(ref, ev.identifier_hits[0])
        if id_sim < UNRELATED_TITLE:
            result.status = Status.SUSPECTED_FABRICATED
            result.best, result.title_similarity, result.diffs = ev.identifier_hits[0], None, []
            result.reasons.append(
                f"所给标识符指向另一篇文献《{ev.identifier_hits[0].title}》，且按标题未检索到该文献"
            )
            return result

    # 兜底：查不到 ≠ 造假
    result.status = Status.UNVERIFIED
    result.best = None
    result.title_similarity = None
    result.diffs = []
    result.reasons.append("在已查询的数据源中未找到可信匹配")
    return result


def _has_major(diffs: List[FieldDiff]) -> bool:
    return any(d.severity == Severity.MAJOR for d in diffs)
