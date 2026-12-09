"""新增数据源在核查流程里的行为：兜底查询、按语言选源、中文条目的判定限制。"""

from reflint.agent import Checker
from reflint.models import AttemptStatus, Candidate, Reference, Status
from reflint.sources.base import Resolution

from conftest import ATTENTION, FakeSource


class Registry(FakeSource):
    """模拟 doi.org：只回答 DOI 是否注册，不返回元数据。"""

    fallback_resolver = True

    def __init__(self, registered=(), name="registry"):
        super().__init__(name=name)
        self.registered = set(registered)
        self.resolved = []

    def search(self, ref, query, limit=5):
        raise NotImplementedError

    def resolve_doi(self, doi):
        self.resolved.append(doi)
        if doi in self.registered:
            return Resolution(found=True, authoritative=True, note="注册机构：CNKI")
        return Resolution(found=False, authoritative=True, note="DOI 未注册")


class ChineseOnly(FakeSource):
    """模拟万方：按调用计费，只为中文文献检索。"""

    search_languages_only = True
    fallback_resolver = True

    def __init__(self, **kw):
        super().__init__(name="zh-only", languages=frozenset({"zh"}), authoritative=False, **kw)
        self.resolved = []

    def resolve_doi(self, doi):
        self.resolved.append(doi)
        return super().resolve_doi(doi)


def test_fallback_resolvers_skip_dois_already_found():
    registry = Registry()
    ref = Reference(raw="", title=ATTENTION.title, doi=ATTENTION.doi)
    r = Checker(sources=[FakeSource(records=[ATTENTION], dois={ATTENTION.doi: ATTENTION}), registry]).check(ref)
    assert r.status == Status.VERIFIED
    assert registry.resolved == []


def test_fallback_resolvers_skip_dois_known_missing():
    zh_only = ChineseOnly()
    ref = Reference(raw="", title="一篇 DOI 未注册的中文论文", doi="10.9999/fake", lang="zh")
    Checker(sources=[FakeSource(authoritative=False), Registry(), zh_only]).check(ref)
    assert zh_only.resolved == []


def test_disabled_sources_are_not_queried():
    off = FakeSource(name="off", records=[ATTENTION], dois={ATTENTION.doi: ATTENTION})
    off.enabled = False
    r = Checker(sources=[off]).check(Reference(raw="", title=ATTENTION.title, doi=ATTENTION.doi))
    assert r.attempts == [] and off.queries == []


def test_language_restricted_source_only_searches_its_language():
    zh_only = ChineseOnly()
    Checker(sources=[FakeSource(), zh_only]).check(Reference(raw="", title="An English Paper Title"))
    assert zh_only.queries == []
    Checker(sources=[FakeSource(), zh_only]).check(Reference(raw="", title="一篇中文论文的题名", lang="zh"))
    assert zh_only.queries


def test_registered_doi_without_metadata_is_unverified_with_reason():
    doi = "10.13328/j.cnki.jos.000001"
    ref = Reference(raw="", title="一篇只在知网注册了 DOI 的论文", doi=doi, lang="zh")
    r = Checker(sources=[FakeSource(authoritative=False), Registry(registered={doi})]).check(ref)
    assert r.status == Status.UNVERIFIED
    assert any("已注册" in reason and "CNKI" in reason for reason in r.reasons)
    assert [a.status for a in r.attempts if a.source == "registry"] == [AttemptStatus.REGISTERED]


def test_unregistered_doi_and_title_miss_is_fabricated_for_english():
    ref = Reference(raw="", title="Quantum Transformers for Everything", doi="10.9999/fake.2024")
    r = Checker(sources=[FakeSource(authoritative=False, records=[ATTENTION]), Registry()]).check(ref)
    assert r.status == Status.SUSPECTED_FABRICATED
    assert "registry" in r.reasons[0]


def test_unregistered_doi_is_not_fabricated_for_chinese():
    """中文文献的标题检索覆盖不完整，DOI 不存在只提示核对。"""
    ref = Reference(raw="", title="一篇题名查不到的中文论文", doi="10.9999/fake.2024", lang="zh")
    r = Checker(sources=[FakeSource(authoritative=False), Registry()]).check(ref)
    assert r.status == Status.UNVERIFIED
    assert any("不存在，请核对" in reason for reason in r.reasons)


def test_chinese_doi_pointing_to_english_record_is_not_fabricated():
    """中文期刊在 Crossref 里常只登记英文题名，题名对不上不能当作造假的证据。"""
    record = Candidate(source="fake", title="Survey on Key Technologies of Pre-training Systems", doi="10.1/zh")
    ref = Reference(raw="", title="预训练系统关键技术综述", doi="10.1/zh", lang="zh")
    r = Checker(sources=[FakeSource(dois={"10.1/zh": record})]).check(ref)
    assert r.status == Status.UNVERIFIED
    assert any("指向另一篇文献" in reason for reason in r.reasons)
