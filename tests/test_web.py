"""Integration tests for the optional Web workbench."""

import asyncio
from pathlib import Path

import httpx
import pytest

pytest.importorskip("fastapi")

from reflint import web
from reflint.models import AttemptStatus, Candidate, CheckResult, FieldDiff, Severity, SourceAttempt, Status
from reflint.agent import Checker
from reflint.net import SafeClient
from reflint.parsing import parse_text
from reflint.sources import CrossrefSource

BIB = b"@article{demo,title={An example reference},author={Example, Eve},year={2021}}"
HEADERS = {"Content-Type": "text/x-bibtex"}


@pytest.fixture
def http():
    class Client:
        def request(self, method, path, **kwargs):
            async def send():
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=web.app),
                    base_url="http://testserver",
                ) as client:
                    return await client.request(method, path, **kwargs)

            return asyncio.run(send())

        def get(self, path):
            return self.request("GET", path)

        def post(self, path, **kwargs):
            return self.request("POST", path, **kwargs)

    return Client()


def test_static_workbench_and_offline_file_preview(http, monkeypatch, tmp_path):
    def refuse_check():
        pytest.fail("Preview must not create a database checker.")

    monkeypatch.setattr(web, "Checker", refuse_check)
    monkeypatch.chdir(tmp_path)
    response = http.get("/")
    assert response.status_code == 200
    assert "Content-Security-Policy" in response.headers
    assert "解析预览" in response.text
    assert http.get("/static/workbench.css").status_code == 200
    assert http.get("/static/workbench.js").status_code == 200

    response = http.post("/api/preview", content=b"\xef\xbb\xbf" + BIB, headers=HEADERS)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json()["references"] == [
        {"key": "demo", "title": "An example reference", "doi": None, "arxiv_id": None}
    ]
    assert list(Path.cwd().iterdir()) == []


@pytest.mark.parametrize("route", ["/api/preview", "/api/check"])
def test_clear_input_errors(http, monkeypatch, route):
    monkeypatch.setattr(web, "MAX_REFS", 1)
    assert http.post(route, content=b"", headers=HEADERS).status_code == 400
    assert http.post(route, content=b"\xff", headers=HEADERS).status_code == 400
    assert http.post(route, content=BIB, headers={"Content-Type": "application/pdf"}).status_code == 415
    response = http.post(route, content=BIB * 2, headers=HEADERS)
    assert response.status_code == 413
    assert "拆分" in response.json()["detail"]
    async def streaming():
        for _ in range(5):
            yield b"z" * 100_000

    assert http.post(route, content=streaming(), headers=HEADERS).status_code == 413


def test_check_and_both_exports(http, monkeypatch):
    calls = []

    class DemoChecker:
        def check_all(self, refs):
            calls.append([ref.title for ref in refs])
            return [
                CheckResult(
                    refs[0],
                    Status.METADATA_MISMATCH,
                    best=Candidate("crossref", refs[0].title, url="https://doi.org/10.1234/example"),
                    diffs=[FieldDiff("year", "2021", "2020", Severity.MINOR)],
                    attempts=[SourceAttempt("crossref", "search", refs[0].title, AttemptStatus.HIT)],
                )
            ]

        def close(self):
            calls.append("closed")

    monkeypatch.setattr(web, "Checker", DemoChecker)
    response = http.post("/api/check", content=BIB, headers=HEADERS)
    assert response.status_code == 200
    data = response.json()
    assert calls == [["An example reference"], "closed"]
    assert len(data["statuses"]) == 4
    assert sum(status["count"] for status in data["statuses"]) == 1
    assert "https://doi.org/10.1234/example" in data["markdown"]
    assert "不应作为认定学术不端的依据" in data["notice"]
    parsed = httpx.Response(200, content=data["json_report"]).json()
    assert parsed == {"notice": data["notice"], "results": data["results"]}

    text = '[1] E. Example, "A <b>literal</b> title," 2021.'
    result = http.post("/check", data={"text": text})
    assert result.status_code == 200
    assert "&lt;b&gt;" in result.text
    assert "<b>" not in result.text


def test_crossref_miss_and_budget_limit_preserve_uncertainty():
    def database(request):
        return httpx.Response(404) if request.url.path != "/works" else httpx.Response(200, json={})

    client = SafeClient(min_interval=0, transport=httpx.MockTransport(database))
    try:
        refs = parse_text(
            "@article{real,title={大语言模型预训练系统关键技术综述},doi={10.13328/j.cnki.jos.007438}}\n"
            "@article{long,title={" + "长" * 75 + "}}",
            fmt="bibtex",
        )
        results = Checker(client=client, sources=[CrossrefSource(client)]).check_all(refs)
        assert [r.status for r in results] == [Status.UNVERIFIED, Status.UNVERIFIED]
        assert results[0].attempts[0].status == AttemptStatus.MISS
        assert results[1].attempts[0].status == AttemptStatus.SKIPPED
    finally:
        client.close()


def test_preview_discloses_llm_service(http, monkeypatch):
    pytest.importorskip("anthropic")
    assert http.post("/api/preview", content=BIB, headers=HEADERS).json()["llm"] is None
    monkeypatch.setenv("REFLINT_LLM", "anthropic")
    monkeypatch.setenv("REFLINT_LLM_API_KEY", "sk-test")
    response = http.post("/api/preview", content=BIB, headers=HEADERS)
    assert response.status_code == 200
    assert response.json()["llm"] == {"host": "api.anthropic.com", "model": "claude-opus-5-5"}


def test_preview_discloses_chat_completions_service(http, monkeypatch):
    monkeypatch.setenv("REFLINT_LLM", "openai")
    monkeypatch.setenv("REFLINT_LLM_BASE_URL", "https://llm.example.cn/v1")
    monkeypatch.setenv("REFLINT_LLM_API_KEY", "sk-test")
    monkeypatch.setenv("REFLINT_LLM_MODEL", "compat-model")
    response = http.post("/api/preview", content=BIB, headers=HEADERS)
    assert response.status_code == 200
    assert response.json()["llm"] == {"host": "llm.example.cn", "model": "compat-model"}


@pytest.mark.parametrize("route", ["/api/preview", "/api/check"])
def test_llm_misconfiguration_fails_before_any_query(http, monkeypatch, route):
    monkeypatch.setattr(web, "Checker", lambda **_: pytest.fail("LLM 配置有误时不应开始核查"))
    monkeypatch.setenv("REFLINT_LLM", "unknown")
    response = http.post(route, content=BIB, headers=HEADERS)
    assert response.status_code == 503
    assert "REFLINT_LLM" in response.json()["detail"]

    monkeypatch.setenv("REFLINT_LLM", "anthropic")
    monkeypatch.setenv("REFLINT_LLM_BASE_URL", "https://llm.example.cn")
    response = http.post(route, content=BIB, headers=HEADERS)
    assert response.status_code == 503
    assert "LLM 配置不完整" in response.json()["detail"]


def test_legacy_form_entry_never_uses_llm(http, monkeypatch):
    class OfflineChecker:
        def check_all(self, refs):
            return [CheckResult(ref, Status.UNVERIFIED) for ref in refs]

        def close(self):
            pass

    monkeypatch.setattr(web, "Checker", OfflineChecker)
    monkeypatch.setattr(web, "_make_llm", lambda: pytest.fail("旧入口没有预览步骤，不应启用 LLM"))
    response = http.post("/check", data={"text": '[1] E. Example, "A literal title," 2021.'})
    assert response.status_code == 200
    assert "LLM" not in response.text
