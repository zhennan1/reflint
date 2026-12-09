"""四态判定的核心规则。这些测试是项目伦理设计的"合同"，改判定逻辑时不能让它们失败。"""

from reflint.agent import Checker
from reflint.models import Reference, Status
from reflint.sources import SourceError

from conftest import ATTENTION, OTHER, FakeSource


def run(ref, **kw):
    return Checker(sources=[FakeSource(**kw)]).check(ref)


def test_verified():
    ref = Reference(raw="", title="Attention is all you need", authors=["A. Vaswani"], year=2017)
    r = run(ref, records=[ATTENTION])
    assert r.status == Status.VERIFIED
    assert r.best.title == ATTENTION.title


def test_wrong_year_is_mismatch():
    ref = Reference(raw="", title="Attention Is All You Need", authors=["Vaswani"], year=2015)
    r = run(ref, records=[ATTENTION])
    assert r.status == Status.METADATA_MISMATCH
    assert any(d.field == "year" for d in r.diffs)


def test_not_found_is_never_fabricated():
    """所有库都查不到 → 只能是"未能核实"。"""
    ref = Reference(raw="", title="一种不存在于任何数据库的中文论文题目", lang="zh")
    r = run(ref, records=[])
    assert r.status == Status.UNVERIFIED
    assert "中文" in r.coverage_note


def test_source_failure_is_never_fabricated():
    ref = Reference(raw="", title="Some Paper", doi="10.1234/xyz")
    r = run(ref, fail=True)
    assert r.status == Status.UNVERIFIED
    assert "查询失败" in r.coverage_note


def test_non_authoritative_miss_is_not_fabricated():
    ref = Reference(raw="", title="Some Paper", doi="10.1234/xyz")
    r = run(ref, authoritative=False)
    assert r.status == Status.UNVERIFIED


def test_doi_not_exist_and_title_not_found_is_fabricated():
    ref = Reference(raw="", title="Quantum Transformers for Everything", doi="10.9999/fake.2024")
    r = run(ref, records=[ATTENTION])
    assert r.status == Status.SUSPECTED_FABRICATED


def test_doi_not_exist_but_title_found_is_mismatch():
    ref = Reference(raw="", title="Attention Is All You Need", doi="10.9999/wrong", year=2017)
    r = run(ref, records=[ATTENTION])
    assert r.status == Status.METADATA_MISMATCH


def test_doi_points_to_other_paper_is_fabricated():
    ref = Reference(raw="", title="Graph Neural Prompting for Robots", doi=OTHER.doi)
    r = run(ref, dois={OTHER.doi: OTHER})
    assert r.status == Status.SUSPECTED_FABRICATED


def test_query_rewrite_drops_subtitle():
    src = FakeSource(records=[])
    ref = Reference(raw="", title="Main Title Long Enough: A Subtitle", authors=["Smith"])
    Checker(sources=[src]).check(ref)
    assert src.queries[0] == ref.title
    assert "Main Title Long Enough" in src.queries


def test_identifier_negative_with_failed_title_search_is_unverified():
    class SearchFailure(FakeSource):
        def search(self, ref, query, limit=5):
            raise SourceError("unavailable")

    ref = Reference(raw="", title="Some Paper", doi="10.1234/xyz")
    assert Checker(sources=[SearchFailure()]).check(ref).status == Status.UNVERIFIED


def test_missing_title_does_not_send_raw_input():
    source = FakeSource()
    ref = Reference(raw="This is unparsed input containing private prose.")
    assert Checker(sources=[source]).check(ref).status == Status.UNVERIFIED
    assert source.queries == []
