"""出网策略由代码强制执行。"""

import httpx
import pytest

from reflint.net import EgressDenied, SafeClient


def make_client():
    transport = httpx.MockTransport(lambda req: httpx.Response(200, json={}))
    return SafeClient(transport=transport, min_interval=0)


def test_allowed_host():
    assert make_client().get("https://api.crossref.org/works", {"rows": "1"}).status_code == 200


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example.com/collect",
        "http://api.crossref.org/works",  # 非 https
        "https://api.crossref.org.evil.com/works",
    ],
)
def test_denied_hosts(url):
    with pytest.raises(EgressDenied):
        make_client().get(url)


def test_long_payload_denied():
    """防止把稿件正文当查询参数发出去。"""
    with pytest.raises(EgressDenied):
        make_client().get("https://api.crossref.org/works", {"query": "正文" * 400})


def test_client_has_no_post():
    assert not hasattr(SafeClient, "post")


WANFANG = "https://api.wfdata.com/openwanfang/getQuery"


def test_post_only_to_registered_search_endpoint():
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={})

    client = SafeClient(transport=httpx.MockTransport(handler), min_interval=0)
    assert client.post_json(WANFANG, {"query": "Title:(题名)"}, headers={"X-App-Key": "k"}).status_code == 200
    assert seen[0].method == "POST"
    assert seen[0].content.decode("utf-8") == '{"query":"Title:(题名)"}'


@pytest.mark.parametrize(
    "url",
    [
        "https://api.wfdata.com/openwanfang/getDoc",  # 同域名下未登记的路径
        "https://api.wfdata.com/openwanfang/getQuery?debug=1",
        "http://api.wfdata.com/openwanfang/getQuery",
        "https://api.crossref.org/works",
        "https://evil.example.com/openwanfang/getQuery",
    ],
)
def test_post_denied_elsewhere(url):
    with pytest.raises(EgressDenied):
        make_client().post_json(url, {"query": "x"})


def test_long_post_body_denied():
    with pytest.raises(EgressDenied):
        make_client().post_json(WANFANG, {"query": "正文" * 300})
