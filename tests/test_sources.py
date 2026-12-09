"""doi.org 和万方适配器：用 MockTransport 模拟接口返回，不联网。"""

import json

import httpx
import pytest

from reflint.models import Reference
from reflint.net import MAX_QUERY_CHARS, SafeClient
from reflint.sources.base import SourceError
from reflint.sources.doiorg import DoiOrgSource
from reflint.sources.wanfang import WanfangSource


def fake_api(source_cls, body, status=200, content_type="application/json", seen=None, **kw):
    def handler(request):
        if seen is not None:
            seen.append(request)
        text = body if isinstance(body, str) else json.dumps(body)
        return httpx.Response(status, content=text.encode(), headers={"content-type": content_type})

    source = source_cls(SafeClient(transport=httpx.MockTransport(handler), min_interval=0), **kw)
    source.max_retries = 0
    return source


# ---- doi.org ----


def test_doiorg_registered_without_metadata():
    seen = []
    body = [{"DOI": "10.13328/j.cnki.jos.007438", "RA": "CNKI"}]
    res = fake_api(DoiOrgSource, body, seen=seen).resolve_doi("10.13328/j.cnki.jos.007438")
    assert res.found and res.candidate is None and "CNKI" in res.note
    assert str(seen[0].url) == "https://doi.org/doiRA/10.13328/j.cnki.jos.007438"


def test_doiorg_not_exist_is_authoritative():
    body = [{"DOI": "10.9999/fake", "status": "DOI does not exist"}]
    res = fake_api(DoiOrgSource, body).resolve_doi("10.9999/fake")
    assert not res.found and res.authoritative


@pytest.mark.parametrize(
    "item", [{"DOI": "abc", "status": "Invalid DOI"}, {"DOI": "10.1234", "RA": "Unknown"}]
)
def test_doiorg_unclear_answers_are_not_authoritative(item):
    res = fake_api(DoiOrgSource, [item]).resolve_doi(item["DOI"])
    assert not res.found and not res.authoritative


@pytest.mark.parametrize(
    "body,content_type",
    [
        ("<html>请完成验证</html>", "text/html"),
        ([], "application/json"),
        ([{"DOI": "10.1/x", "status": "Some new status"}], "application/json"),
    ],
)
def test_doiorg_unexpected_answers_are_errors(body, content_type):
    with pytest.raises(SourceError):
        fake_api(DoiOrgSource, body, content_type=content_type).resolve_doi("10.1/x")


# ---- 万方 ----

ZH_TITLE = "面向中文参考文献的自动核查方法研究"
ZH_DOC = {
    "resourceType": "Periodical",
    "fields": {
        "Id": "jsjxb209901001",
        "Title": [ZH_TITLE, "Automatic Verification of Chinese References"],
        "Creator": ["张三", "李四"],
        "PublishDate": "2099-01-15",
        "PeriodicalTitle": ["计算机学报", "Jisuanji Xuebao", "Chinese Journal of Computers"],
        "DOI": "10.11897/SP.J.1016.2099.00001",
    },
}


def wanfang(body, **kw):
    kw.setdefault("app_key", "test-key")
    return fake_api(WanfangSource, body, **kw)


def zh_ref(title=ZH_TITLE, **kw):
    return Reference(raw="", title=title, lang="zh", **kw)


def test_wanfang_needs_key(monkeypatch):
    monkeypatch.delenv("WFDATA_APP_KEY", raising=False)
    assert not WanfangSource(client=None).enabled
    monkeypatch.setenv("WFDATA_APP_KEY", " k1 ")
    source = WanfangSource(client=None)
    assert source.enabled and source.app_key == "k1"


def test_wanfang_search_request_and_parsing():
    seen = []
    cands = wanfang({"documents": [ZH_DOC], "numFound": 1}, seen=seen).search(zh_ref(), ZH_TITLE)
    request = seen[0]
    assert request.method == "POST"
    assert str(request.url) == "https://api.wfdata.com/openwanfang/getQuery"
    assert request.headers["x-app-key"] == "test-key"
    body = json.loads(request.content)
    assert body["query"] == f"Title:({ZH_TITLE})"
    assert body["collections"] == ["OpenPeriodical", "OpenThesis", "OpenConference"]

    c = cands[0]
    assert (c.source, c.title, c.year, c.venue) == ("wanfang", ZH_TITLE, 2099, "计算机学报")
    assert c.other_titles == ["Automatic Verification of Chinese References"]
    assert c.authors == ["张三", "李四"]
    assert c.doi == "10.11897/sp.j.1016.2099.00001"
    assert c.url == "https://doi.org/10.11897/sp.j.1016.2099.00001"


def test_wanfang_query_strips_search_syntax_and_uses_author_field():
    seen = []
    title = '基于"深度学习"的方法: AND (综述)'
    wanfang({}, seen=seen).search(zh_ref(title, authors=["王五"]), f"{title} 王五")
    query = json.loads(seen[0].content)["query"]
    assert query == "Title:(基于 深度学习 的方法 and 综述) AND CreatorForSearch:(王五)"


def test_wanfang_fields_entry_shape():
    doc = {
        "resource_type": "Thesis",
        "fields": [
            {"key": "Id", "value": "D0123456"},
            {"key": "Title", "value": {"listValue": {"values": [{"stringValue": "某学位论文题目"}]}}},
            {"key": "Creator", "value": ["赵六"]},
            {"key": "PublishYear", "value": 2021},
        ],
    }
    c = wanfang({"documents": [doc]}).search(zh_ref("某学位论文题目"), "某学位论文题目")[0]
    assert (c.title, c.authors, c.year, c.doi) == ("某学位论文题目", ["赵六"], 2021, None)
    assert c.url == "https://d.wanfangdata.com.cn/thesis/D0123456"


@pytest.mark.parametrize("body", [{}, {"numFound": 0}, {"num_found": "0"}, {"documents": []}])
def test_wanfang_empty_results(body):
    assert wanfang(body).search(zh_ref(), ZH_TITLE) == []


@pytest.mark.parametrize(
    "body",
    [
        {"code": "QUOTA_EXCEEDED", "message": "调用额度不足"},
        {"numFound": 3},  # 报告有结果却没有给出文献，不能当成"没查到"
        {"documents": "unexpected"},
        {"documents": [{"resourceType": "Periodical"}]},
    ],
)
def test_wanfang_malformed_answers_are_errors(body):
    with pytest.raises(SourceError):
        wanfang(body).search(zh_ref(), ZH_TITLE)


def test_wanfang_rejected_key_is_an_error():
    body = {"code": "APPKEY_INVALID", "message": "AppKey 无效"}
    with pytest.raises(SourceError, match="WFDATA_APP_KEY"):
        wanfang(body, status=401).search(zh_ref(), ZH_TITLE)


def test_wanfang_resolve_doi_requires_exact_match():
    seen = []
    other = {"resourceType": "Periodical", "fields": {"Title": ["另一篇论文"], "DOI": "10.11897/SP.J.1016.2099.00002"}}
    res = wanfang({"documents": [other, ZH_DOC]}, seen=seen).resolve_doi("10.11897/sp.j.1016.2099.00001")
    assert res.found and res.candidate.title == ZH_TITLE
    query = json.loads(seen[0].content)["query"]
    assert 'DOI:"10.11897/SP.J.1016.2099.00001"' in query
    assert 'DOI:"10.11897/sp.j.1016.2099.00001"' in query


def test_wanfang_doi_miss_is_not_authoritative():
    res = wanfang({"documents": []}).resolve_doi("10.11897/sp.j.1016.2099.00003")
    assert not res.found and not res.authoritative


def test_wanfang_request_fits_size_limit_for_long_titles():
    seen = []
    title = "面向" * 60  # 120 字，远长于常见的中文题名
    wanfang({}, seen=seen).search(zh_ref(title, authors=["欧阳某某"]), f"{title} 欧阳某某")
    sent = len("/openwanfang/getQuery") + len(seen[0].content.decode("utf-8"))
    assert sent <= MAX_QUERY_CHARS
