"""LLM 后端的约束：只发单条参考文献、字段必须出自原文、不能产生"疑似虚构"。全部离线。"""

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import List

import httpx
import pytest

from reflint.agent import Checker
from reflint.cli import main
from reflint.llm import MAX_REFERENCE_CHARS, LLMConfigError, LLMError, from_env, ground_extraction
from reflint.llm_chat import ChatCompletionsLLM
from reflint.models import Reference, Status
from reflint.net import LLM_MAX_BODY_BYTES, EgressDenied, LLMEgressGuard
from reflint.report import to_markdown

from conftest import ATTENTION, OTHER, FakeSource

RAW = "Vaswani A, Shazeer N. Attention is all you need. NeurIPS 2017. doi: 10.5555/ 3295222.3295349"
# 与 ATTENTION 的题名相似度约 0.926，落在"相近但不确定"的区间
CLOSE_TITLE_REF = Reference(raw="r", title="Attention Is All You Need Now", authors=["Vaswani"], year=2017)


class FakeLLM:
    model = "fake-model"
    host = "llm.example"

    def __init__(self, extracted=None, verdict=None, error=None):
        self.extracted, self.verdict, self.error = extracted, verdict, error
        self.seen: List[str] = []

    def extract(self, raw):
        self.seen.append(raw)
        if self.error:
            raise self.error
        return self.extracted

    def same_work(self, ref, cand):
        self.seen.append(ref.raw)
        if self.error:
            raise self.error
        return self.verdict


@pytest.fixture
def clean_env(monkeypatch, tmp_path):
    """去掉本机的 Anthropic 凭据和登录信息（ant auth login 存在 ~/.config/anthropic），让 SDK 只看到测试给的配置。"""
    for name in (
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_PROFILE",
        "ANTHROPIC_CONFIG_DIR",
        "ANTHROPIC_CUSTOM_HEADERS",
        "ANTHROPIC_IDENTITY_TOKEN",
        "ANTHROPIC_IDENTITY_TOKEN_FILE",
        "ANTHROPIC_FEDERATION_RULE_ID",
        "ANTHROPIC_ORGANIZATION_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("APPDATA", str(home))


# ---- 字段必须出自原文 ----


def test_extraction_keeps_only_fields_found_in_raw():
    data = {
        "is_reference": True,
        "title": "Attention Is All You Need",
        "authors": ["Vaswani A", "Hinton G"],
        "year": 2017,
        "venue": "NeurIPS",
        "doi": "10.5555/3295222.3295349",
        "arxiv_id": "1706.03762",
    }
    ref = ground_extraction(RAW, data)
    assert ref.title == "Attention Is All You Need"
    assert ref.authors == ["Vaswani A"]  # Hinton 不在原文里
    assert ref.year == 2017 and ref.venue == "NeurIPS"
    assert ref.doi == "10.5555/3295222.3295349"  # 原文的 DOI 断成两段，去掉空白后能对上
    assert ref.arxiv_id is None  # 原文没有 arXiv ID


def test_extraction_drops_et_al_from_authors():
    # 兼容服务的模型会把 "Vaswani et al." 当成一个作者，比对时姓会被取成 "al"
    raw = "Attention is all you need (Vaswani et al., NeurIPS 2017)"
    data = {"title": "Attention is all you need", "authors": ["Vaswani et al.", "et al."]}
    assert ground_extraction(raw, data).authors == ["Vaswani"]
    raw = "何恺明，张祥雨等. 用于图像识别的深度残差学习. 2016."
    data = {"title": "用于图像识别的深度残差学习", "authors": ["何恺明", "张祥雨等"]}
    assert ground_extraction(raw, data).authors == ["何恺明", "张祥雨"]


def test_extraction_rejects_invented_fields_and_non_references():
    assert ground_extraction(RAW, {"is_reference": False, "title": "Attention is all you need"}) is None
    assert ground_extraction(RAW, {"title": "Deep Residual Learning", "doi": "10.1109/cvpr.2016.90"}) is None
    assert ground_extraction(RAW, {"title": "Attention is all you need", "year": 0}).year is None


# ---- LLM 不能产生"疑似虚构"，裁决不改结论 ----


def test_llm_parsed_entry_is_never_fabricated():
    # 同样的字段由解析器给出时会判"疑似虚构"（见 test_verdict.py），由 LLM 提取时只能到"未能核实"
    parsed = Reference(raw="", title="Graph Neural Prompting for Robots", doi=OTHER.doi)
    llm = FakeLLM(extracted=parsed)
    r = Checker(sources=[FakeSource(dois={OTHER.doi: OTHER})], llm=llm).check(Reference(raw="unparsed entry"))
    assert r.status == Status.UNVERIFIED
    assert r.best is None
    assert r.reference.raw == "unparsed entry"
    assert [u.outcome for u in r.llm] == ["parsed"]
    assert any("LLM" in reason for reason in r.reasons)


@pytest.mark.parametrize(
    "verdict,outcome,reason",
    [(True, "same", "LLM 认为是同一文献"), (False, "different", "并非同一文献"), (None, "unsure", None)],
)
def test_same_work_verdict_only_adds_reason(verdict, outcome, reason):
    base = Checker(sources=[FakeSource(records=[ATTENTION])]).check(CLOSE_TITLE_REF)
    llm = FakeLLM(verdict=verdict)
    r = Checker(sources=[FakeSource(records=[ATTENTION])], llm=llm).check(CLOSE_TITLE_REF)
    assert base.status == r.status == Status.METADATA_MISMATCH
    assert (r.best, r.diffs) == (base.best, base.diffs)
    assert [u.outcome for u in r.llm] == [outcome]
    assert r.reasons[: len(base.reasons)] == base.reasons
    added = r.reasons[len(base.reasons):]
    if reason is None:
        assert added == []
    else:
        assert len(added) == 1 and reason in added[0]


def test_llm_failure_is_recorded_and_verdict_kept():
    r = Checker(sources=[FakeSource(records=[ATTENTION])], llm=FakeLLM(error=LLMError("模型服务响应超时"))).check(
        CLOSE_TITLE_REF
    )
    assert r.status == Status.METADATA_MISMATCH
    assert [(u.outcome, u.note) for u in r.llm] == [("error", "模型服务响应超时")]

    r = Checker(sources=[FakeSource()], llm=FakeLLM(error=EgressDenied("条目过长"))).check(Reference(raw="x"))
    assert r.status == Status.UNVERIFIED
    assert r.llm[0].outcome == "skipped" and "条目过长" in r.llm[0].note


def test_llm_receives_one_reference_per_call():
    llm = FakeLLM(extracted=None)
    refs = [Reference(raw="第一条：无法解析的条目"), Reference(raw="第二条：另一条无法解析的条目")]
    results = Checker(sources=[FakeSource()], llm=llm).check_all(refs)
    assert sorted(llm.seen) == sorted(ref.raw for ref in refs)
    assert [u.outcome for r in results for u in r.llm] == ["no_result", "no_result"]


def test_report_marks_llm_and_withholds_fix_when_records_differ():
    different = Checker(sources=[FakeSource(records=[ATTENTION])], llm=FakeLLM(verdict=False)).check(CLOSE_TITLE_REF)
    md = to_markdown([different])
    assert "其中 1 条调用了 LLM" in md
    assert "LLM 参与：同一文献判断（fake-model）：不是同一文献" in md
    assert "```bibtex" not in md  # 记录可能是另一篇文献，不给替换建议

    same = Checker(sources=[FakeSource(records=[ATTENTION])], llm=FakeLLM(verdict=True)).check(CLOSE_TITLE_REF)
    assert "```bibtex" in to_markdown([same])

    plain = Checker(sources=[FakeSource(records=[ATTENTION])]).check(CLOSE_TITLE_REF)
    assert plain.llm == [] and "LLM" not in to_markdown([plain])


# ---- 出网限制 ----


def test_llm_egress_guard():
    guard = LLMEgressGuard("https://api.anthropic.com")
    guard.check("POST", "https://api.anthropic.com/v1/messages?beta=true", b"{}")
    denied = [
        ("POST", "http://api.anthropic.com/v1/messages", b""),
        ("POST", "https://evil.example.com/v1/messages", b""),
        ("POST", "https://api.anthropic.com.evil.com/v1/messages", b""),
        ("GET", "https://api.anthropic.com/v1/messages", b""),
        ("POST", "https://api.anthropic.com/v1/files", b""),
        ("POST", "https://api.anthropic.com/v1/messages", b"x" * (LLM_MAX_BODY_BYTES + 1)),
    ]
    for method, url, body in denied:
        with pytest.raises(EgressDenied):
            guard.check(method, url, body)
    with pytest.raises(EgressDenied):
        LLMEgressGuard("http://api.anthropic.com")
    assert LLMEgressGuard("https://llm.example.cn/api/anthropic/").path == "/api/anthropic/v1/messages"

    # 本机服务的数据不出本机，可以用 http；远程服务不行
    local = LLMEgressGuard("http://localhost:11434/v1", "/chat/completions")
    assert local.loopback and local.path == "/v1/chat/completions"
    local.check("POST", "http://localhost:11434/v1/chat/completions", b"{}")
    with pytest.raises(EgressDenied):
        local.check("POST", "http://localhost:8080/v1/chat/completions", b"{}")
    with pytest.raises(EgressDenied):
        LLMEgressGuard("http://llm.example.cn/v1", "/chat/completions")
    assert LLMEgressGuard("http://[::1]:8000", "/chat/completions").loopback


def test_cli_llm_without_credentials_exits_before_checking(clean_env, tmp_path, capsys):
    refs = tmp_path / "refs.txt"
    refs.write_text('[1] A. Vaswani, "Attention is all you need," 2017.\n', encoding="utf-8")
    assert main(["check", str(refs), "--llm"]) == 2
    assert "无法启用 LLM" in capsys.readouterr().err


# ---- Anthropic 后端：用 MockTransport 检查实际发出的请求 ----


def api_response(payload, stop_reason="end_turn", text=None):
    return {
        "id": "msg_test",
        "type": "message",
        "role": "assistant",
        "model": "claude-opus-5-5",
        "content": [
            {"type": "thinking", "thinking": "", "signature": "sig"},
            {"type": "text", "text": json.dumps(payload, ensure_ascii=False) if text is None else text},
        ],
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 10, "output_tokens": 5},
    }


@pytest.fixture
def backend(clean_env):
    httpx2 = pytest.importorskip("httpx2")
    llm_anthropic = pytest.importorskip("reflint.llm_anthropic")
    sent = []
    created = []

    def make(reply, **options):
        def handler(request):
            sent.append(request)
            return reply(request) if callable(reply) else reply

        options.setdefault("api_key", "sk-test")
        llm = llm_anthropic.AnthropicLLM(transport=httpx2.MockTransport(handler), max_retries=0, **options)
        created.append(llm)
        return llm

    make.httpx2, make.sent = httpx2, sent
    yield make
    for llm in created:
        llm.close()


def test_anthropic_extract_request(backend):
    httpx2 = backend.httpx2
    reply = httpx2.Response(
        200,
        json=api_response(
            {
                "is_reference": True,
                "title": "Attention is all you need",
                "authors": ["A. Vaswani"],
                "year": 2017,
                "venue": "NeurIPS",
                "doi": "10.9999/invented",
                "arxiv_id": "",
            }
        ),
    )
    raw = "A. Vaswani — Attention is all you need — NeurIPS 2017"
    ref = backend(reply).extract(raw)
    assert (ref.title, ref.authors, ref.year, ref.doi) == ("Attention is all you need", ["A. Vaswani"], 2017, None)

    (request,) = backend.sent
    assert request.method == "POST"
    assert (request.url.host, request.url.path) == ("api.anthropic.com", "/v1/messages")
    assert request.headers["authorization"] == "Bearer sk-test"
    assert "server-side-fallback-2026-07-01" in request.headers["anthropic-beta"]
    body = json.loads(request.content)
    assert body["model"] == "claude-opus-5-5"
    assert body["fallbacks"] == "default"
    assert body["output_config"]["effort"] == "low"
    assert body["output_config"]["format"]["type"] == "json_schema"
    assert not {"temperature", "top_p", "top_k", "tool_choice", "tools"} & body.keys()
    # 模型只收到这一条参考文献
    assert body["messages"] == [{"role": "user", "content": f"<reference>\n{raw}\n</reference>"}]


@pytest.mark.parametrize("verdict,expected", [("same", True), ("different", False), ("unsure", None)])
def test_anthropic_same_work_on_compatible_service(backend, verdict, expected):
    reply = backend.httpx2.Response(200, json=api_response({"verdict": verdict}))
    llm = backend(reply, model="compat-model", base_url="https://llm.example.cn/api/anthropic")
    assert llm.host == "llm.example.cn"
    assert llm.same_work(Reference(raw="r", title="Attention is all you need"), ATTENTION) is expected
    (request,) = backend.sent
    assert request.url.path == "/api/anthropic/v1/messages"
    assert "anthropic-beta" not in request.headers  # 备用模型只对官方接口开启
    body = json.loads(request.content)
    assert body["model"] == "compat-model" and "fallbacks" not in body
    assert ATTENTION.title in body["messages"][0]["content"]


def test_anthropic_does_not_send_oversized_requests(backend, monkeypatch):
    llm = backend(backend.httpx2.Response(500))
    with pytest.raises(EgressDenied):
        llm.extract("长" * (MAX_REFERENCE_CHARS + 1))
    # 挂在 HTTP 客户端上的检查对每个实际请求生效
    monkeypatch.setattr("reflint.net.LLM_MAX_BODY_BYTES", 10)
    with pytest.raises(EgressDenied):
        llm.extract("A short reference")
    assert backend.sent == []


@pytest.mark.parametrize(
    "status,payload,message",
    [
        (401, {"type": "error", "error": {"type": "authentication_error", "message": "bad key"}}, "认证失败"),
        (529, {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}, "HTTP 529"),
        (200, api_response({}, stop_reason="refusal"), "拒绝"),
        (200, api_response({}, text="not json"), "JSON"),
    ],
)
def test_anthropic_failures_raise_llm_error(backend, status, payload, message):
    llm = backend(backend.httpx2.Response(status, json=payload))
    with pytest.raises(LLMError, match=message):
        llm.extract("A. Vaswani. Attention is all you need. 2017.")


def test_anthropic_does_not_follow_redirects(backend):
    redirect = backend.httpx2.Response(307, headers={"location": "https://evil.example.com/v1/messages"})
    with pytest.raises(LLMError):
        backend(redirect).extract("A. Vaswani. Attention is all you need. 2017.")
    assert [r.url.host for r in backend.sent] == ["api.anthropic.com"]


def test_anthropic_config_from_env(clean_env, monkeypatch, tmp_path):
    llm_anthropic = pytest.importorskip("reflint.llm_anthropic")
    from_env = llm_anthropic.AnthropicLLM.from_env
    with pytest.raises(LLMConfigError, match="没有找到 Anthropic 凭据"):
        from_env({})
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "missing"))
    with pytest.raises(LLMConfigError, match="凭据配置有误"):
        from_env({})  # 指定了配置目录却读不到配置
    monkeypatch.delenv("ANTHROPIC_CONFIG_DIR")
    for env in (
        {"REFLINT_LLM_BASE_URL": "https://llm.example.cn"},
        {"REFLINT_LLM_BASE_URL": "https://llm.example.cn", "REFLINT_LLM_API_KEY": "k"},
        {"REFLINT_LLM_BASE_URL": "http://llm.example.cn", "REFLINT_LLM_API_KEY": "k", "REFLINT_LLM_MODEL": "m"},
    ):
        with pytest.raises(LLMConfigError):
            from_env(env)

    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://gateway.example.com")
    llm = from_env({"REFLINT_LLM_API_KEY": "k"})
    assert llm.host == "api.anthropic.com"  # REFLINT_LLM_API_KEY 不发给 ANTHROPIC_BASE_URL 指向的服务
    llm.close()

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-env")
    llm = from_env({})  # 不设 REFLINT_LLM_API_KEY 时，按 SDK 默认方式取凭据和地址
    assert (llm.host, llm.model) == ("gateway.example.com", "claude-opus-5-5")
    llm.close()


# ---- Chat Completions 后端：只依赖 httpx，Python 3.9 上也会运行 ----


def chat_response(content, finish_reason="stop", **message):
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "model": "compat-model",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content, **message},
                "finish_reason": finish_reason,
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


@pytest.fixture
def chat():
    sent = []
    created = []

    def make(*replies, base_url="https://llm.example.cn/v1", api_key="sk-test", **options):
        queue = list(replies)

        def handler(request):
            sent.append(request)
            return queue.pop(0)

        options.setdefault("max_retries", 0)
        llm = ChatCompletionsLLM(
            "compat-model", base_url, api_key, transport=httpx.MockTransport(handler), retry_delay=0, **options
        )
        created.append(llm)
        return llm

    make.sent = sent
    yield make
    for llm in created:
        llm.close()


def test_chat_extract_request(chat):
    # 兼容服务常把 JSON 包在代码块里；本地推理模型还会先输出 <think> 思考过程
    content = (
        '<think>先判断是不是参考文献 {"is_reference": false}</think>\n```json\n'
        '{"is_reference": true, "title": "Attention is all you need", "authors": ["A. Vaswani"], '
        '"year": 2017, "venue": "NeurIPS", "doi": "10.9999/invented", "arxiv_id": ""}\n```'
    )
    raw = "A. Vaswani — Attention is all you need — NeurIPS 2017"
    ref = chat(httpx.Response(200, json=chat_response(content))).extract(raw)
    assert (ref.title, ref.authors, ref.year, ref.venue, ref.doi) == (
        "Attention is all you need", ["A. Vaswani"], 2017, "NeurIPS", None,
    )

    (request,) = chat.sent
    assert request.method == "POST"
    assert str(request.url) == "https://llm.example.cn/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer sk-test"
    body = json.loads(request.content)
    assert set(body) == {"model", "messages"}  # 不发各家支持不一的参数
    assert body["model"] == "compat-model"
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    # 模型只收到这一条参考文献
    assert body["messages"][1]["content"] == f"<reference>\n{raw}\n</reference>"


@pytest.mark.parametrize("verdict,expected", [("same", True), ("different", False), ("unsure", None)])
def test_chat_same_work(chat, verdict, expected):
    llm = chat(httpx.Response(200, json=chat_response(json.dumps({"verdict": verdict}))))
    assert llm.same_work(Reference(raw="r", title="Attention is all you need"), ATTENTION) is expected
    assert ATTENTION.title in json.loads(chat.sent[0].content)["messages"][1]["content"]


@pytest.mark.parametrize(
    "reply,message",
    [
        (httpx.Response(401, json={"error": {"message": "bad key"}}), "认证失败"),
        (httpx.Response(404, json={"error": {"message": "no such model"}}), "找不到"),
        (httpx.Response(400, json={"error": {"message": "bad request"}}), "HTTP 400"),
        (httpx.Response(200, json=chat_response("", finish_reason="length")), "长度上限"),
        (httpx.Response(200, json=chat_response(None, finish_reason="content_filter")), "拒绝"),
        (httpx.Response(200, json=chat_response(None, refusal="I can't help with that")), "拒绝"),
        (httpx.Response(200, json=chat_response("not json")), "JSON"),
        (httpx.Response(200, json={"error": {"message": "余额不足"}}), "无法解析"),
        (httpx.Response(200, text="<html>gateway</html>"), "无法解析"),
        (httpx.Response(307, headers={"location": "https://evil.example.com/v1/chat/completions"}), "HTTP 307"),
    ],
)
def test_chat_failures_raise_llm_error(chat, reply, message):
    with pytest.raises(LLMError, match=message):
        chat(reply).extract("A. Vaswani. Attention is all you need. 2017.")
    assert [r.url.host for r in chat.sent] == ["llm.example.cn"]  # 不重试，不跟随重定向


def test_chat_retries_transient_errors(chat):
    ok = httpx.Response(200, json=chat_response('{"verdict": "same"}'))
    llm = chat(httpx.Response(503), httpx.Response(429), ok, max_retries=2)
    assert llm.same_work(Reference(raw="r", title="t"), ATTENTION) is True
    assert len(chat.sent) == 3
    with pytest.raises(LLMError, match="限流"):
        chat(httpx.Response(429), httpx.Response(429), max_retries=1).same_work(Reference(raw="r", title="t"), ATTENTION)
    assert len(chat.sent) == 5
    # 请求本身有误（400）时重试没有意义
    with pytest.raises(LLMError, match="HTTP 400"):
        chat(httpx.Response(400), max_retries=2).same_work(Reference(raw="r", title="t"), ATTENTION)
    assert len(chat.sent) == 6


def test_chat_does_not_send_oversized_requests(chat, monkeypatch):
    llm = chat(httpx.Response(500))
    with pytest.raises(EgressDenied):
        llm.extract("长" * (MAX_REFERENCE_CHARS + 1))
    # 挂在 HTTP 客户端上的检查对每个实际请求生效
    monkeypatch.setattr("reflint.net.LLM_MAX_BODY_BYTES", 10)
    with pytest.raises(EgressDenied):
        llm.extract("A short reference")
    assert chat.sent == []


def test_chat_config_from_env():
    with pytest.raises(LLMConfigError, match="REFLINT_LLM 只支持"):
        from_env({"REFLINT_LLM": "gemini"})
    remote = {"REFLINT_LLM": "openai", "REFLINT_LLM_BASE_URL": "https://llm.example.cn/v1"}
    for env in (
        {"REFLINT_LLM": "openai"},  # 没有地址
        {**remote, "REFLINT_LLM_API_KEY": "k"},  # 没有模型
        {**remote, "REFLINT_LLM_MODEL": "m", "OPENAI_API_KEY": "sk-other"},  # 不读其他工具的 key
        {**remote, "REFLINT_LLM_BASE_URL": "http://llm.example.cn/v1", "REFLINT_LLM_API_KEY": "k", "REFLINT_LLM_MODEL": "m"},
    ):
        with pytest.raises(LLMConfigError):
            from_env(env)

    llm = from_env({**remote, "REFLINT_LLM_API_KEY": "k", "REFLINT_LLM_MODEL": "m"})
    assert (type(llm), llm.host, llm.model) == (ChatCompletionsLLM, "llm.example.cn", "m")
    llm.close()
    llm = from_env({"REFLINT_LLM": "chat", "REFLINT_LLM_BASE_URL": "http://localhost:11434/v1", "REFLINT_LLM_MODEL": "m"})
    assert llm.host == "localhost"  # 本机服务可以不设 key
    llm.close()


def test_chat_local_service_over_http_skips_proxy(monkeypatch):
    # 本机起一个假的 Chat Completions 服务，代理指向不存在的地址：请求应直接到达本机
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((self.path, self.headers.get("Authorization"), json.loads(body)))
            payload = json.dumps(chat_response('{"verdict": "different"}')).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    for name in ("HTTP_PROXY", "http_proxy", "HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        llm = ChatCompletionsLLM("local-model", f"http://127.0.0.1:{server.server_port}/v1", max_retries=0)
        try:
            assert llm.same_work(Reference(raw="r", title="t"), ATTENTION) is False
        finally:
            llm.close()
    finally:
        server.shutdown()
        server.server_close()
    ((path, auth, body),) = seen
    assert (path, auth, body["model"]) == ("/v1/chat/completions", None, "local-model")
