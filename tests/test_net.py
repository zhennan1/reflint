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
