"""Integration tests for the optional Web workbench."""

import asyncio
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import httpx
import pytest

pytest.importorskip("fastapi")

from reflint import web
from reflint.jobs import JobQueue
from reflint.models import AttemptStatus, Candidate, CheckResult, FieldDiff, Severity, SourceAttempt, Status
from reflint.agent import Checker
from reflint.net import SafeClient
from reflint.parsing import parse_text
from reflint.sources import CrossrefSource

BIB = b"@article{demo,title={An example reference},author={Example, Eve},year={2021}}"
HEADERS = {"Content-Type": "text/x-bibtex"}


@pytest.fixture(autouse=True)
def fresh_jobs(monkeypatch):
    queue = JobQueue()
    monkeypatch.setattr(web, "jobs", queue)
    yield queue
    queue.shutdown()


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
    assert http.get("/static/workbench.js").headers["Cache-Control"] == "private, no-cache"

    response = http.post("/api/preview", content=b"\xef\xbb\xbf" + BIB, headers=HEADERS)
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json()["references"] == [
        {"key": "demo", "title": "An example reference", "doi": None, "arxiv_id": None}
    ]
    assert list(Path.cwd().iterdir()) == []


@pytest.mark.parametrize("route", ["/api/preview", "/api/check", "/api/jobs"])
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
        def check_all(self, refs, on_progress=None):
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


@pytest.mark.parametrize("route", ["/api/preview", "/api/check", "/api/jobs"])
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
        def check_all(self, refs, on_progress=None):
            return [CheckResult(ref, Status.UNVERIFIED) for ref in refs]

        def close(self):
            pass

    monkeypatch.setattr(web, "Checker", OfflineChecker)
    monkeypatch.setattr(web, "_make_llm", lambda: pytest.fail("旧入口没有预览步骤，不应启用 LLM"))
    response = http.post("/check", data={"text": '[1] E. Example, "A literal title," 2021.'})
    assert response.status_code == 200
    assert "LLM" not in response.text


def test_background_job_reports_progress_then_report(http, monkeypatch, fresh_jobs):
    halfway, release = threading.Event(), threading.Event()

    class SlowChecker:
        def check_all(self, refs, on_progress=None):
            on_progress(1)
            halfway.set()
            release.wait(5)
            on_progress(2)
            return [CheckResult(ref, Status.UNVERIFIED) for ref in refs]

        def close(self):
            pass

    monkeypatch.setattr(web, "Checker", SlowChecker)
    created = http.post("/api/jobs", content=BIB * 2, headers=HEADERS)
    assert created.status_code == 202
    assert created.json()["total"] == 2
    path = "/api/jobs/" + created.json()["id"]
    assert halfway.wait(5)
    response = http.get(path)
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == {
        "state": "running", "done": 1, "total": 2, "ahead": 0, "error": None, "report": None,
    }
    release.set()
    fresh_jobs.get(created.json()["id"]).future.result(5)
    data = http.get(path).json()
    assert data["state"] == "done"
    assert len(data["report"]["results"]) == 2
    assert http.get("/api/jobs/unknown").status_code == 404


def test_cancel_and_limits_over_http(http, monkeypatch):
    release = threading.Event()

    class SlowChecker:
        def check_all(self, refs, on_progress=None):
            release.wait(5)
            on_progress(1)
            pytest.fail("已取消的任务不应继续")

        def close(self):
            pass

    monkeypatch.setattr(web, "Checker", SlowChecker)
    monkeypatch.setattr(web, "jobs", JobQueue(max_active_per_client=1))
    path = "/api/jobs/" + http.post("/api/jobs", content=BIB, headers=HEADERS).json()["id"]
    for route in ("/api/jobs", "/api/check"):  # 同步接口不能绕过限制
        response = http.post(route, content=BIB, headers=HEADERS)
        assert response.status_code == 429
        assert "同一网络" in response.json()["detail"]
    assert http.request("DELETE", path).status_code == 204
    release.set()
    for _ in range(500):
        if http.get(path).json()["state"] == "cancelled":
            break
        time.sleep(0.01)
    else:
        pytest.fail("任务没有取消")


def test_client_address_header_is_opt_in(monkeypatch):
    def key(headers, host="127.0.0.1"):
        raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
        return web._client_key(web.Request({"type": "http", "headers": raw, "client": (host, 1)}))

    spoofed = {"CF-Connecting-IP": "203.0.113.9"}
    monkeypatch.delenv("REFLINT_CLIENT_IP_HEADER", raising=False)
    assert key(spoofed) == "127.0.0.1"
    monkeypatch.setenv("REFLINT_CLIENT_IP_HEADER", "CF-Connecting-IP")
    assert key(spoofed) == "203.0.113.9"
    assert key({}) == "127.0.0.1"
    assert key({"CF-Connecting-IP": "2001:db8:1:2:3::4"}) == "2001:db8:1:2::/64"


def test_github_pages_build_and_cross_origin_access(tmp_path):
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "REFLINT_CORS_ORIGINS": "https://demo.github.io"}
    subprocess.run(
        ["bash", str(root / "deploy/build-pages.sh"), "https://api.example.com", str(tmp_path)], check=True
    )
    page = (tmp_path / "index.html").read_text(encoding="utf-8")
    assert '="/' not in page  # 页面在子路径下，不能用绝对路径
    assert 'REFLINT_API = "https://api.example.com"' in (tmp_path / "static/config.js").read_text(encoding="utf-8")

    script = """
import asyncio, httpx
from reflint import web
async def main():
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web.app), base_url="http://t") as c:
        for origin in ("https://demo.github.io", "https://other.example"):
            r = await c.options("/api/jobs/x", headers={"Origin": origin,
                "Access-Control-Request-Method": "DELETE", "Access-Control-Request-Headers": "content-type"})
            g = await c.get("/api/jobs/x", headers={"Origin": origin})
            print(r.status_code, g.status_code, g.headers.get("access-control-allow-origin"))
asyncio.run(main())
"""
    out = subprocess.run([sys.executable, "-c", script], env=env, check=True, capture_output=True, text=True).stdout
    assert out.splitlines() == ["200 404 https://demo.github.io", "400 404 None"]
