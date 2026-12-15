"""Web workbench. Reference input is bounded and processed in memory."""

from __future__ import annotations

import asyncio
import html
import ipaddress
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable, List, Optional
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from .agent import Checker
from .jobs import DONE, FAILED, Job, JobCancelled, JobQueue, JobRejected
from .llm import BACKENDS as LLM_BACKENDS, LLMConfigError, from_env as llm_from_env
from .models import CheckResult, Reference, Status
from .parsing import parse_text
from .report import USAGE_NOTICE, summarize, to_json, to_markdown

MAX_INPUT_CHARS = 100_000
MAX_REFS = 200
STATIC = Path(__file__).with_name("static")
INPUT_FORMATS = {"text/plain": "auto", "text/x-bibtex": "bibtex"}
# 部署者设置 REFLINT_LLM=anthropic 或 openai 才启用 LLM 辅助，默认不启用

logger = logging.getLogger(__name__)


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    value = os.environ.get(name, "").strip()
    if not value:
        return default
    if not value.isdigit() or int(value) < minimum:
        raise RuntimeError(f"环境变量 {name} 应为不小于 {minimum} 的整数")
    return int(value)


jobs = JobQueue(
    max_running=_env_int("REFLINT_MAX_RUNNING_JOBS", 2),
    max_queued=_env_int("REFLINT_MAX_QUEUED_JOBS", 20, 0),
    max_active_per_client=_env_int("REFLINT_MAX_ACTIVE_PER_IP", 3),
    refs_per_hour=_env_int("REFLINT_REFS_PER_HOUR", 600, 0),
    ttl=_env_int("REFLINT_JOB_TTL_MINUTES", 30) * 60,
)


@asynccontextmanager
async def _lifespan(_: FastAPI):
    yield
    jobs.shutdown()


app = FastAPI(title="reflint", lifespan=_lifespan)
# 页面放在其他网站（如 GitHub Pages）时，把它的来源写进 REFLINT_CORS_ORIGINS，多个用逗号分隔
CORS_ORIGINS = [o.strip() for o in os.environ.get("REFLINT_CORS_ORIGINS", "").split(",") if o.strip()]
if CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=CORS_ORIGINS,
        allow_methods=["GET", "POST", "DELETE"],
        allow_headers=["Content-Type"],
    )
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def response_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    )
    if request.method != "GET" or request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    else:  # 每次校验版本，更新后不会新旧混用；private 让 Cloudflare 等 CDN 不缓存
        response.headers["Cache-Control"] = "private, no-cache"
    return response


@app.get("/", response_class=HTMLResponse)
def index():
    return FileResponse(STATIC / "index.html", media_type="text/html; charset=utf-8")


async def _read_text(request: Request, max_bytes: int) -> str:
    # Read the raw file stream. Multipart parsing can spool an upload to disk.
    payload = bytearray()
    async for chunk in request.stream():
        if len(payload) + len(chunk) > max_bytes:
            raise HTTPException(413, "输入超过大小限制，请拆分后重试。")
        payload.extend(chunk)
    try:
        return payload.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise HTTPException(400, "无法读取文件，请把参考文献保存为 UTF-8 后重试。") from exc


def _parse(text: str, fmt: str = "auto") -> List[Reference]:
    if len(text) > MAX_INPUT_CHARS:
        raise HTTPException(413, "输入最多 100,000 字符，请拆分后重试。")
    refs = parse_text(text, fmt=fmt)
    if not refs or not any(ref.title or ref.has_identifier for ref in refs):
        raise HTTPException(400, "没有识别到带题名或标识符的引用，请检查内容和格式。")
    if len(refs) > MAX_REFS:
        raise HTTPException(413, "一次最多核查 200 条参考文献，请拆分后重试。")
    return refs


async def _read_references(request: Request) -> List[Reference]:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type not in INPUT_FORMATS:
        raise HTTPException(415, "请选择 UTF-8 的 .bib 文件，或直接粘贴参考文献。")
    text = await _read_text(request, MAX_INPUT_CHARS * 4 + 3)
    return await run_in_threadpool(_parse, text, INPUT_FORMATS[content_type])


def _make_llm():
    choice = os.environ.get("REFLINT_LLM", "").strip().lower()
    if not choice:
        return None
    if choice not in LLM_BACKENDS:
        raise HTTPException(503, "服务端 LLM 配置有误：REFLINT_LLM 只支持 anthropic 或 openai。")
    try:
        return llm_from_env()
    except LLMConfigError as exc:
        # 原因里可能有服务器上的路径，只写进服务端日志
        logger.warning("LLM 配置不完整：%s", exc)
        raise HTTPException(503, "服务端 LLM 配置不完整，请联系部署者查看服务日志。") from exc


def _llm_disclosure() -> Optional[dict]:
    """预览时告诉用户：确认核查后，哪些条目会发给哪个模型服务。"""
    llm = _make_llm()
    if llm is None:
        return None
    try:
        return {"host": llm.host, "model": llm.model}
    finally:
        llm.close()


def _check(
    refs: List[Reference],
    allow_llm: bool = True,
    on_progress: Optional[Callable[[int], None]] = None,
) -> List[CheckResult]:
    llm = _make_llm() if allow_llm else None
    checker = Checker(llm=llm) if llm is not None else Checker()
    try:
        return checker.check_all(refs, on_progress=on_progress)
    finally:
        checker.close()
        if llm is not None:
            llm.close()


def _client_key(request: Request) -> str:
    """用来限制访问频率的来源地址。

    经反向代理部署时，用 REFLINT_CLIENT_IP_HEADER 指定代理写入真实地址的请求头
    （Cloudflare 为 CF-Connecting-IP）。只有应用不能被绕过代理直接访问时才应设置。
    """
    header = os.environ.get("REFLINT_CLIENT_IP_HEADER", "").strip()
    value = request.headers.get(header, "").strip() if header else ""
    if not value:
        value = request.client.host if request.client else "unknown"
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return "unknown"
    if address.version == 6:  # 一个用户通常分到整个 /64
        return str(ipaddress.ip_network((address, 64), strict=False))
    return str(address)


def _submit(request: Request, refs: List[Reference], allow_llm: bool = True) -> Job:
    try:
        return jobs.submit(
            _client_key(request), len(refs), lambda progress: _check(refs, allow_llm, progress)
        )
    except JobRejected as exc:
        raise HTTPException(exc.status_code, str(exc)) from exc


async def _wait(job: Job) -> List[CheckResult]:
    try:
        return await asyncio.wrap_future(job.future)
    except (JobCancelled, asyncio.CancelledError):
        raise
    except Exception as exc:
        raise HTTPException(500, "核查过程中出现错误，请稍后重试。") from exc


def _report(results: List[CheckResult]) -> dict:
    counts = summarize(results)
    return {
        "notice": USAGE_NOTICE,
        "statuses": [
            {"value": status.value, "label": status.label_zh, "count": counts[status]}
            for status in Status
        ],
        "results": [result.to_dict() for result in results],
        "markdown": to_markdown(results),
        "json_report": to_json(results),
    }


def _job_or_404(job_id: str) -> Job:
    job = jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "任务不存在或已过期，请重新核查。")
    return job


@app.post("/api/preview")
async def preview(request: Request):
    refs = await _read_references(request)
    return {
        "references": [
            {
                "key": ref.key,
                "title": ref.title,
                "doi": ref.doi,
                "arxiv_id": ref.arxiv_id,
            }
            for ref in refs
        ],
        "llm": await run_in_threadpool(_llm_disclosure),
    }


@app.post("/api/jobs", status_code=202)
async def create_job(request: Request):
    """提交核查，立即返回任务编号；页面随后轮询进度。"""
    refs = await _read_references(request)
    await run_in_threadpool(_llm_disclosure)  # LLM 配置有误时在排队前就报错
    job = _submit(request, refs)
    return {"id": job.id, "total": job.total}


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    job = _job_or_404(job_id)
    state = job.state
    return {
        "state": state,
        "done": job.done,
        "total": job.total,
        "ahead": jobs.ahead(job),
        "error": "核查过程中出现错误，请稍后重试。" if state == FAILED else None,
        "report": _report(job.result) if state == DONE else None,
    }


@app.delete("/api/jobs/{job_id}", status_code=204)
def cancel_job(job_id: str):
    jobs.cancel(_job_or_404(job_id))


@app.post("/api/check")
async def check_api(request: Request):
    """一次请求等到全部查完，供脚本调用。与后台任务共用排队和访问限制。"""
    refs = await _read_references(request)
    await run_in_threadpool(_llm_disclosure)
    return JSONResponse(_report(await _wait(_submit(request, refs))))


@app.post("/check", response_class=HTMLResponse, include_in_schema=False)
async def check(request: Request):
    """Keep the original URL-encoded form entry point."""
    media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if media_type != "application/x-www-form-urlencoded":
        raise HTTPException(422, "缺少参考文献文本。")
    fields = parse_qs(
        await _read_text(request, MAX_INPUT_CHARS * 12 + 64),
        keep_blank_values=True,
    )
    if "text" not in fields:
        raise HTTPException(422, "缺少参考文献文本。")
    refs = await run_in_threadpool(_parse, fields["text"][0])
    # 这个入口没有预览步骤，无法事先告知用户条目会发给模型服务，所以不用 LLM
    results = await _wait(_submit(request, refs, allow_llm=False))
    return HTMLResponse("<pre>" + html.escape(to_markdown(results)) + "</pre>")
