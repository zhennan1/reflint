"""姓名写法、同名文献、提前停止和网络重试的回归测试。不联网。"""

import httpx
import pytest

from reflint import net
from reflint.agent import Checker
from reflint.matching import compare_authors, same_person
from reflint.models import Candidate, Reference, Severity, Status
from reflint.net import SafeClient
from reflint.parsing.plaintext import parse_item
from reflint.report import to_markdown
from reflint.sources.base import SourceError
from reflint.sources.crossref import CrossrefSource

from conftest import ATTENTION, OTHER, FakeSource

ZH_BOOK = Candidate(source="fake", title="机器学习", authors=["丰 郭"], year=2018, url="https://example.org/w1")


# ---- 姓名写法 ----


@pytest.mark.parametrize(
    "ours,theirs",
    [
        ("Vaswani A", "Ashish Vaswani"),
        ("VASWANI A", "Ashish Vaswani"),
        ("Kingma D P", "Diederik P. Kingma"),
        ("Kingma D. P.", "Diederik P. Kingma"),
        ("Kingma DP", "Kingma, Diederik P."),
        ("He K", "Kaiming He"),
        ("K. He", "Kaiming He"),
        ("LI X", "Xiang Li"),
        ("Kaiming HE", "He, Kaiming"),
        ("Zhu J-Y", "Jun-Yan Zhu"),
        ("O'Brien T", "Tim O'Brien"),
        ("Lopez-Paz D", "David Lopez-Paz"),
        ("Van Der Maaten L", "Laurens van der Maaten"),
        ("Schmidhuber J", "Jürgen Schmidhuber"),
        ("Muller K R", "Klaus-Robert Müller"),
        ("Kaiser L", "Łukasz Kaiser"),
        ("Zhang Wei", "Wei Zhang"),
        ("周志华", "志华 周"),
    ],
)
def test_same_person_across_name_styles(ours, theirs):
    assert same_person(ours, theirs) and same_person(theirs, ours)


@pytest.mark.parametrize(
    "ours,theirs",
    [("Hinton G", "Ashish Vaswani"), ("Vaswani A", "Alex A"), ("Li A", "Ang Wang"), ("周志华", "丰 郭")],
)
def test_different_people(ours, theirs):
    assert not same_person(ours, theirs)


def test_wrong_first_author_is_still_major_in_gbt_style():
    assert compare_authors(["Hinton G", "Shazeer N"], ATTENTION.authors)[0] == Severity.MAJOR


def test_gbt_style_english_reference_is_verified():
    ref = parse_item("Vaswani A, Shazeer N, Parmar N, et al. Attention is all you need[C]//NeurIPS. 2017: 5998-6008.")
    assert Checker(sources=[FakeSource(records=[ATTENTION])]).check(ref).status == Status.VERIFIED


# ---- 同名文献 ----


def test_homonym_is_unverified_without_fix_suggestion():
    ref = parse_item("周志华. 机器学习[M]. 北京: 清华大学出版社, 2016.")
    r = Checker(sources=[FakeSource(records=[ZH_BOOK])]).check(ref)
    assert r.status == Status.UNVERIFIED and r.best is None
    assert any("题名相同或相近的记录" in reason and "丰 郭" in reason for reason in r.reasons)
    assert "```bibtex" not in to_markdown([r])


def test_homonym_does_not_hide_the_right_record():
    right = Candidate(source="fake", title="机器学习", authors=["周志华"], year=2016)
    ref = parse_item("周志华. 机器学习[M]. 北京: 清华大学出版社, 2016.")
    r = Checker(sources=[FakeSource(records=[ZH_BOOK, right])]).check(ref)
    assert r.status == Status.VERIFIED and r.best is right


def test_homonym_is_never_evidence_of_fabrication():
    """DOI 不存在、但检索到同名文献：题名检索有结果，不能判"疑似虚构"。"""
    record = Candidate(source="fake", title="Deep Learning", authors=["Jane Roe"], year=2010)
    ref = Reference(raw="", title="Deep Learning", authors=["Smith J"], year=2020, doi="10.9999/none")
    r = Checker(sources=[FakeSource(records=[record])]).check(ref)
    assert r.status == Status.UNVERIFIED
    assert any("不存在，请核对" in reason for reason in r.reasons)


def test_matching_doi_overrides_homonym_rule():
    ref = Reference(raw="", title=ATTENTION.title, authors=["Hinton G"], year=2010, doi=ATTENTION.doi)
    r = Checker(sources=[FakeSource(records=[ATTENTION], dois={ATTENTION.doi: ATTENTION})]).check(ref)
    assert r.status == Status.METADATA_MISMATCH


def test_specific_title_with_wrong_authors_is_still_mismatch():
    """题名具体、年份也对，只有作者写错：仍提示修改。"""
    ref = Reference(raw="", title=ATTENTION.title, authors=["Hinton G"], year=2017)
    r = Checker(sources=[FakeSource(records=[ATTENTION])]).check(ref)
    assert r.status == Status.METADATA_MISMATCH


def test_similar_title_by_authors_in_another_script_is_homonym():
    record = Candidate(source="fake", title="GAN（Generative Adversarial Nets）", authors=["柴田 淳司"], year=2017)
    ref = Reference(raw="", title="Generative adversarial nets", authors=["I. Goodfellow"], year=2014)
    r = Checker(sources=[FakeSource(records=[record])]).check(ref)
    assert r.status == Status.UNVERIFIED and r.best is None


def test_similar_title_with_other_first_author_is_not_the_same_work():
    record = Candidate(
        source="fake", title="Conditional Generative Adversarial Nets", authors=["Mehdi Mirza", "Simon Osindero"], year=2014
    )
    ref = Reference(raw="", title="Generative adversarial nets", authors=["I. Goodfellow", "M. Mirza"], year=2014)
    r = Checker(sources=[FakeSource(records=[record])]).check(ref)
    assert r.status == Status.UNVERIFIED and r.best is None


# ---- 标识符写成了别的文献的 ----


def test_right_title_with_doi_of_another_paper_is_mismatch():
    """匹配记录本身没有 DOI（如 arXiv）时，也要指出 DOI 写错了。"""
    preprint = Candidate(source="arxiv", title=OTHER.title, authors=OTHER.authors, year=2015)
    ref = Reference(raw="", title=OTHER.title, authors=["He K"], year=2016, doi=ATTENTION.doi)
    r = Checker(sources=[FakeSource(records=[preprint], dois={ATTENTION.doi: ATTENTION})]).check(ref)
    assert r.status == Status.METADATA_MISMATCH
    assert any("指向另一篇文献" in reason and ATTENTION.title in reason for reason in r.reasons)


def test_doi_record_in_another_language_is_not_a_wrong_target():
    english = Candidate(source="fake", title="Survey on Pre-training Systems", authors=["Li Si"], year=2022, doi="10.1/zh")
    chinese = Candidate(source="fake", title="预训练系统关键技术综述", authors=["李四"], year=2022)
    ref = Reference(raw="", title=chinese.title, authors=["李四"], year=2022, doi="10.1/zh", lang="zh")
    r = Checker(sources=[FakeSource(records=[chinese], dois={"10.1/zh": english})]).check(ref)
    assert r.status == Status.VERIFIED


# ---- 提前停止 ----


def test_clean_match_stops_querying_other_sources():
    second = FakeSource(name="second", records=[ATTENTION])
    ref = Reference(raw="", title=ATTENTION.title, authors=["Vaswani A"], year=2017)
    r = Checker(sources=[FakeSource(records=[ATTENTION]), second]).check(ref)
    assert r.status == Status.VERIFIED and second.queries == []


def test_field_mismatch_still_checks_other_sources():
    right = Candidate(source="second", title=ATTENTION.title, authors=ATTENTION.authors, year=2023)
    second = FakeSource(name="second", records=[right])
    ref = Reference(raw="", title=ATTENTION.title, authors=["Vaswani A"], year=2023)
    r = Checker(sources=[FakeSource(records=[ATTENTION]), second]).check(ref)
    assert r.status == Status.VERIFIED and r.best is right


# ---- 重试与限速 ----


def crossref(*answers):
    """依次返回 answers 里的状态码、响应或异常；用完后重复最后一个。"""
    calls = []

    def handler(request):
        answer = answers[min(len(calls), len(answers) - 1)]
        calls.append(request)
        if isinstance(answer, Exception):
            raise answer
        return answer

    source = CrossrefSource(SafeClient(transport=httpx.MockTransport(handler), min_interval=0))
    source.retry_delay = 0
    return source, calls


OK = httpx.Response(200, json={"message": {"items": [{"title": ["T"]}]}})
REF = Reference(raw="", title="T")


@pytest.mark.parametrize(
    "failure",
    [httpx.ReadTimeout("The read operation timed out"), httpx.ConnectError("SSL EOF"), httpx.Response(502)],
)
def test_transient_failures_are_retried(failure):
    source, calls = crossref(failure, OK)
    assert [c.title for c in source.search(REF, "T")] == ["T"]
    assert len(calls) == 2


def test_persistent_timeout_is_an_error_after_limited_retries():
    source, calls = crossref(httpx.ReadTimeout("timed out"))
    with pytest.raises(SourceError, match="timed out"):
        source.search(REF, "T")
    assert len(calls) == 3


def test_long_retry_after_fails_immediately():
    source, calls = crossref(httpx.Response(429, headers={"retry-after": "30000"}))
    with pytest.raises(SourceError, match="限流"):
        source.search(REF, "T")
    assert len(calls) == 1


def test_throttle_spaces_requests_per_host(monkeypatch):
    slept = []
    monkeypatch.setattr(net, "_shared_next", {})
    monkeypatch.setattr(net.time, "monotonic", lambda: 100.0)
    monkeypatch.setattr(net.time, "sleep", slept.append)
    monkeypatch.delenv("REFLINT_MAILTO", raising=False)
    first, second = SafeClient(), SafeClient()  # 两个同时运行的任务共用限速
    first._throttle("api.crossref.org")
    second._throttle("api.crossref.org")
    second._throttle("api.openalex.org")
    first.close()
    second.close()
    assert slept == [1.0]  # Crossref 第二次请求等 1 秒，OpenAlex 不受影响
