"""四态判定。

最重要的一条规则由这里的代码保证，而不是靠提示词：
    "在所有库里都查不到" 只能得出 "未能核实"，永远不会得出 "疑似虚构"。

"疑似虚构"只有两种正面证据：
  1. 文献自带的 DOI / arXiv ID 被权威源明确回答"不存在"，且按标题也搜不到；
  2. 文献自带的标识符指向的是一篇完全不同的文献，且按标题也搜不到。

两条都要求"按标题也搜不到"有说服力。中文文献在现有数据源里的标题覆盖不完整，
所以中文条目不适用这两条，只判"未能核实"，并把标识符的问题写进依据。

检索到题名相同、但作者对不上的记录时，它很可能是另一篇同名文献（见 matching.is_homonym）。
这种记录不用来下结论，也不给修正建议，否则作者照着改会把正确的引用改错；
它同时说明题名检索有结果，所以也不能当作"按标题搜不到"。
TODO(zh-sources): 万方接口用真实 key 实测、eval 上中文真实误报率为 0 之后，
  再考虑让完成了万方检索的中文条目适用这两条。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from .matching import CLOSE_TITLE, SAME_TITLE, UNRELATED_TITLE, compare, is_homonym, points_elsewhere, score
from .models import AttemptStatus, Candidate, CheckResult, FieldDiff, Reference, Severity, SourceAttempt, Status


@dataclass
class Evidence:
    """Agent 收集到的全部证据，交给 decide() 做判定。"""

    identifier_missing: List[str] = field(default_factory=list)  # 确认所管辖标识符不存在的来源
    identifier_hits: List[Candidate] = field(default_factory=list)  # 按标识符查到的记录
    identifier_registered: List[str] = field(default_factory=list)  # 确认标识符已注册、但没有元数据的来源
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


def is_clean_match(sim: float, diffs: List[FieldDiff]) -> bool:
    """题名一致且没有严重的字段差异，足以判"已核实"。"""
    return sim >= SAME_TITLE and not _has_major(diffs)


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
    homonyms = [c for c in pool if is_homonym(ref, c)]
    cand, sim, diffs = best_match(ref, [c for c in pool if c not in homonyms])
    homonym, homonym_sim, _ = best_match(ref, homonyms)
    result = CheckResult(
        reference=ref,
        status=Status.UNVERIFIED,
        best=cand,
        title_similarity=round(sim, 3) if cand else None,
        diffs=diffs,
        attempts=ev.attempts,
        coverage_note=coverage_note(ref, ev),
    )
    wrong_target = next((c for c in ev.identifier_hits if points_elsewhere(ref, c)), None)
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
        elif wrong_target is not None:
            # 题名对得上，但所给 DOI / arXiv ID 是别的文献的，读者会被带到错误的论文
            result.status = Status.METADATA_MISMATCH
            result.reasons.append(
                f"文献存在，但所给标识符指向另一篇文献《{wrong_target.title}》，请改用记录中的标识符"
            )
        elif is_clean_match(sim, diffs):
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
    homonym_found = homonym is not None and homonym_sim >= CLOSE_TITLE
    # 中文文献按标题查不到、或者查到了同名记录，都不能当作反证，见模块说明
    title_miss_is_evidence = checked_title and ref.lang != "zh" and not homonym_found

    if ev.identifier_missing and not ev.identifier_hits:
        missing = "、".join(ev.identifier_missing)
        if title_miss_is_evidence:
            result.status = Status.SUSPECTED_FABRICATED
            result.best, result.title_similarity, result.diffs = None, None, []
            result.reasons.append(f"所给标识符在 {missing} 中不存在，且按标题未检索到该文献")
            return result
        result.reasons.append(f"所给标识符在 {missing} 中不存在，请核对")

    if ev.identifier_hits:
        other = ev.identifier_hits[0]
        id_sim, _ = compare(ref, other)
        if id_sim < UNRELATED_TITLE:
            if title_miss_is_evidence:
                result.status = Status.SUSPECTED_FABRICATED
                result.best, result.title_similarity, result.diffs = other, None, []
                result.reasons.append(f"所给标识符指向另一篇文献《{other.title}》，且按标题未检索到该文献")
                return result
            result.reasons.append(f"所给标识符指向另一篇文献《{other.title}》，请核对")

    if ev.identifier_registered and not ev.identifier_hits:
        result.reasons.append(
            f"所给标识符已注册（{'、'.join(ev.identifier_registered)}），但已查询的数据源没有它的题名等元数据，无法比对"
        )

    # 兜底：查不到 ≠ 造假
    result.status = Status.UNVERIFIED
    result.best = None
    result.title_similarity = None
    result.diffs = []
    if homonym_found:
        result.reasons.append(_describe_homonym(homonym))
    result.reasons.append("在已查询的数据源中未找到可信匹配")
    return result


def _describe_homonym(c: Candidate) -> str:
    authors = "、".join([a for a in c.authors if a][:3])
    about = "，".join(x for x in (authors, str(c.year or "")) if x)
    link = f" {c.url}" if c.url else ""
    return (
        f"在 {c.source} 检索到题名相同或相近的记录《{c.title}》（{about}）{link}，但作者对不上，可能是另一篇文献；"
        "如果引用的就是这一篇，请核对作者和年份"
    )


def _has_major(diffs: List[FieldDiff]) -> bool:
    return any(d.severity == Severity.MAJOR for d in diffs)
