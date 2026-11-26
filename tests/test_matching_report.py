from reflint.matching import compare, title_similarity
from reflint.models import Reference, Severity, Status
from reflint.report import USAGE_NOTICE, to_json, to_markdown
from reflint.agent import Checker

from conftest import ATTENTION, FakeSource


def test_title_similarity_normalizes_case_and_punct():
    assert title_similarity("Attention is all you need.", "ATTENTION IS ALL YOU NEED") == 1.0


def test_first_author_mismatch_is_major():
    ref = Reference(raw="", title=ATTENTION.title, authors=["Hinton"])
    _, diffs = compare(ref, ATTENTION)
    assert any(d.field == "authors" and d.severity == Severity.MAJOR for d in diffs)


def test_report_contains_notice_and_no_auto_replace_for_fabricated():
    refs = [
        Reference(raw="r1", title="Attention Is All You Need", year=2015),
        Reference(raw="r2", title="Totally Fake Paper Title", doi="10.0000/none"),
    ]
    results = Checker(sources=[FakeSource(records=[ATTENTION])]).check_all(refs)
    md = to_markdown(results)
    assert USAGE_NOTICE in md
    assert results[1].status == Status.SUSPECTED_FABRICATED
    # 疑似虚构的条目不给"替换成某篇真文献"的建议
    fabricated_section = md.split("Totally Fake Paper Title", 1)[1]
    assert "```bibtex" not in fabricated_section
    assert '"status_label": "元数据不一致"' in to_json(results)
