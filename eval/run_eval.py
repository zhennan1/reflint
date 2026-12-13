"""评测脚本：在带标签的文献集上算指标，分语言报告。

数据格式（JSONL，每行一条）：
  {"raw": "参考文献原文", "label": "real" | "fake" | "mismatch", "lang": "zh" | "en", "note": "可选"}

指标：
  - 虚构召回率：label=fake 的条目中，被判为"疑似虚构"的比例
  - 真实误报率：label=real 的条目中，被判为"疑似虚构"的比例（最关键的伦理指标，分语言看）
  - 真实误标率：label=real 的条目中，被判为"元数据不一致"的比例（条目写对了却让作者去改）
  - 不一致检出率：label=mismatch 的条目中，被判为"元数据不一致"的比例
  - 未能核实率：label=real 的条目中，被判为"未能核实"的比例（反映覆盖不足）

用法：uv run python eval/run_eval.py eval/data/seed.jsonl

TODO(eval): 扩充数据集到中英文各 ≥100 条（真实 + LLM 生成的假文献 + 字段扰动 + 公开的顶会幻觉引用案例）
TODO(eval): 在同一数据集上跑 RefChecker 作为基线，结果写进 eval/results/
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

from reflint.agent import Checker
from reflint.models import Status
from reflint.parsing.plaintext import parse_item


def main(path: str) -> None:
    rows = [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]
    refs = [parse_item(r["raw"]) for r in rows]
    checker = Checker()
    try:
        results = checker.check_all(refs)
    finally:
        checker.close()

    stats = defaultdict(lambda: defaultdict(int))
    for row, res in zip(rows, results):
        lang, label = row.get("lang", res.reference.lang), row["label"]
        stats[lang][f"{label}_total"] += 1
        stats[lang][f"{label}->{res.status.value}"] += 1
        ok = {
            "real": res.status == Status.VERIFIED,
            "fake": res.status == Status.SUSPECTED_FABRICATED,
            "mismatch": res.status == Status.METADATA_MISMATCH,
        }[label]
        if not ok:
            print(f"[{lang}] 期望 {label}，得到 {res.status.label_zh}：{row['raw'][:80]}")
            if "查询失败" in res.coverage_note:
                print(f"      {res.coverage_note}")

    print()
    fab = Status.SUSPECTED_FABRICATED.value
    for lang, s in sorted(stats.items()):
        real, fake = s["real_total"], s["fake_total"]
        print(f"== {lang} ==  real={real}  fake={fake}  mismatch={s['mismatch_total']}")
        if fake:
            print(f"  虚构召回率   {s[f'fake->{fab}'] / fake:.1%}")
        if real:
            print(f"  真实误报率   {s[f'real->{fab}'] / real:.1%}")
            print(f"  真实误标率   {s[f'real->{Status.METADATA_MISMATCH.value}'] / real:.1%}")
            print(f"  真实未能核实 {s[f'real->{Status.UNVERIFIED.value}'] / real:.1%}")
        if s["mismatch_total"]:
            hit = s[f"mismatch->{Status.METADATA_MISMATCH.value}"]
            print(f"  不一致检出率 {hit / s['mismatch_total']:.1%}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else str(Path(__file__).parent / "data" / "seed.jsonl"))
