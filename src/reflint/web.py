"""最小 Web 界面：粘贴参考文献列表 → 返回报告。

运行：uv sync --extra web && uv run uvicorn reflint.web:app --reload

隐私：输入只在内存中处理，不写磁盘、不记日志。
TODO(web): 支持上传 .bib / .pdf 文件（PDF 只取参考文献部分）
TODO(web): 前端把 Markdown 渲染成带颜色的表格，并提供"误判反馈"按钮（问责维度）
TODO(web): 匿名使用统计（只记条数和各结论数量，不记内容），用于用户采纳证明
"""

from __future__ import annotations

import html

from fastapi import FastAPI, Form
from fastapi.responses import HTMLResponse, PlainTextResponse

from .agent import Checker
from .parsing import parse_text
from .report import to_markdown

MAX_INPUT_CHARS = 100_000
MAX_REFS = 200

app = FastAPI(title="reflint")

PAGE = """<!doctype html><meta charset="utf-8"><title>reflint 溯引</title>
<h1>溯引：投稿前参考文献自查</h1>
<p>只粘贴参考文献列表即可，不需要正文。支持 BibTeX、GB/T 7714、APA/IEEE。</p>
<form method="post" action="/check">
<textarea name="text" rows="20" cols="100" placeholder="[1] ..."></textarea><br>
<button type="submit">开始核查</button></form>"""


@app.get("/", response_class=HTMLResponse)
def index() -> str:
    return PAGE


@app.post("/check")
def check(text: str = Form(...)):
    if len(text) > MAX_INPUT_CHARS:
        return PlainTextResponse("输入过长：请只粘贴参考文献列表，不要粘贴正文", status_code=413)
    refs = parse_text(text)[:MAX_REFS]
    checker = Checker()
    try:
        results = checker.check_all(refs)
    finally:
        checker.close()
    return HTMLResponse("<pre>" + html.escape(to_markdown(results)) + "</pre>")
