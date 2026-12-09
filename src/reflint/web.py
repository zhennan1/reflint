"""Web workbench. Reference input is bounded and processed in memory."""

from __future__ import annotations

import html
from pathlib import Path
from typing import List
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from .agent import Checker
from .models import CheckResult, Reference, Status
from .parsing import parse_text
from .report import USAGE_NOTICE, summarize, to_json, to_markdown

MAX_INPUT_CHARS = 100_000
MAX_REFS = 200
STATIC = Path(__file__).with_name("static")
INPUT_FORMATS = {"text/plain": "auto", "text/x-bibtex": "bibtex"}

app = FastAPI(title="reflint")
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.middleware("http")
async def response_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'"
    )
    if request.method == "POST":
        response.headers["Cache-Control"] = "no-store"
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


def _check(refs: List[Reference]) -> List[CheckResult]:
    checker = Checker()
    try:
        return checker.check_all(refs)
    finally:
        checker.close()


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
        ]
    }


@app.post("/api/check")
async def check_api(request: Request):
    refs = await _read_references(request)
    results = await run_in_threadpool(_check, refs)
    counts = summarize(results)
    return JSONResponse({
        "notice": USAGE_NOTICE,
        "statuses": [
            {"value": status.value, "label": status.label_zh, "count": counts[status]}
            for status in Status
        ],
        "results": [result.to_dict() for result in results],
        "markdown": to_markdown(results),
        "json_report": to_json(results),
    })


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
    results = await run_in_threadpool(_check, refs)
    return HTMLResponse("<pre>" + html.escape(to_markdown(results)) + "</pre>")
