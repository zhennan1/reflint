"""报告输出：Markdown（给人看）和 JSON（给程序和评测用）。"""

from __future__ import annotations

import json
from collections import Counter
from typing import List, Optional

from .models import Candidate, CheckResult, Status

USAGE_NOTICE = (
    "本报告供作者在提交前自查使用。“未能核实”只表示在已查询的数据源中没有找到，"
    "不代表文献不存在；“疑似虚构”也需要作者本人核对后确认。"
    "本报告不应作为认定学术不端的依据。"
)

ICON = {
    Status.VERIFIED: "✅",
    Status.METADATA_MISMATCH: "⚠️",
    Status.UNVERIFIED: "❔",
    Status.SUSPECTED_FABRICATED: "❌",
}


def to_bibtex(c: Candidate, key: Optional[str] = None) -> str:
    # TODO(report): 按记录类型输出 @inproceedings / @misc，而不是一律 @article
    fields = {
        "title": c.title,
        "author": " and ".join(a for a in c.authors if a),
        "year": str(c.year) if c.year else None,
        "journal": c.venue,
        "doi": c.doi,
        "url": c.url,
    }
    body = ",\n".join(f"  {k} = {{{v}}}" for k, v in fields.items() if v)
    return f"@article{{{key or 'ref'},\n{body}\n}}"


def to_gbt7714(c: Candidate) -> str:
    """GB/T 7714—2015 顺序编码制（简化版）。"""
    authors = [a for a in c.authors if a]
    author_str = ", ".join(authors[:3]) + (", 等" if len(authors) > 3 else "")
    # TODO(report): 英文作者按"姓 名首字母"格式化（VASWANI A），区分 [J]/[C]/[M] 等文献类型，补卷期页码
    parts = [author_str, f"{c.title}[J]", c.venue or "", str(c.year or "")]
    return ". ".join(p for p in parts[:2] if p) + ". " + ", ".join(p for p in parts[2:] if p) + "."


def summarize(results: List[CheckResult]) -> Counter:
    return Counter(r.status for r in results)


def to_markdown(results: List[CheckResult]) -> str:
    counts = summarize(results)
    lines = ["# 参考文献自查报告", "", f"> {USAGE_NOTICE}", "", "## 概览", ""]
    lines.append("| 结论 | 条数 |")
    lines.append("|---|---|")
    for s in Status:
        lines.append(f"| {ICON[s]} {s.label_zh} | {counts.get(s, 0)} |")
    lines += ["", "## 逐条结果", ""]

    for i, r in enumerate(results, 1):
        ref = r.reference
        title = ref.title or ref.raw[:80]
        lines.append(f"### {i}. {ICON[r.status]} {r.status.label_zh}：{title}")
        lines.append("")
        lines.append(f"- 原文：`{ref.raw[:300]}`")
        for reason in r.reasons:
            lines.append(f"- 依据：{reason}")
        if r.best:
            link = r.best.url or (f"https://doi.org/{r.best.doi}" if r.best.doi else "")
            lines.append(f"- 匹配记录（{r.best.source}）：{r.best.title} {link}".rstrip())
        if r.diffs:
            lines.append("- 字段差异：")
            for d in r.diffs:
                lines.append(f"  - {d.field}（{d.severity.value}）：你写的是 `{d.ours}`，记录是 `{d.theirs}`")
        if r.coverage_note:
            lines.append(f"- 覆盖说明：{r.coverage_note}")
        if r.status == Status.METADATA_MISMATCH and r.best:
            lines += [
                "- 修正建议（请阅读原文确认后再替换）：",
                "",
                "```bibtex",
                to_bibtex(r.best, ref.key),
                "```",
                "",
                f"  GB/T 7714：{to_gbt7714(r.best)}",
            ]
        lines.append("")
    # 伦理设计：不提供"一键替换成真文献"，疑似虚构的条目只提示作者自己去找
    return "\n".join(lines)


def to_json(results: List[CheckResult]) -> str:
    return json.dumps(
        {"notice": USAGE_NOTICE, "results": [r.to_dict() for r in results]},
        ensure_ascii=False,
        indent=2,
        default=str,
    )
