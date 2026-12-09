# reflint（溯引）

投稿前的参考文献自查工具。逐条核实参考文献是否真实存在、元数据是否写对，每条结论都附上数据库记录作为证据。

它是给**作者自己**在提交前用的，不是给老师或审稿人"抓人"用的检测器。

## 四态结论

| 结论 | 含义 |
|---|---|
| ✅ 已核实 | 在数据库中找到匹配记录，关键字段一致 |
| ⚠️ 元数据不一致 | 文献存在，但标题、作者、年份或 DOI 写错了，附修正建议 |
| ❔ 未能核实 | 在已查询的数据源中没找到。**不代表文献不存在**，报告会写明查了哪些库 |
| ❌ 疑似虚构 | 有正面证据：所给 DOI / arXiv ID 不存在，或指向别的文献，且按标题也搜不到 |

"查不到"永远不会被判成"疑似虚构"。这条规则写在代码里（`src/reflint/verdict.py`），有测试守着，不依赖提示词。

中文文献在现有数据源里的标题覆盖不完整，"按标题也搜不到"不能当作证据，所以中文条目暂不判"疑似虚构"。所给 DOI 不存在或指向别的文献时，报告会提示核对。

## 快速开始

需要 [uv](https://docs.astral.sh/uv/)。

```bash
uv sync
uv run reflint check examples/sample_refs.txt
```

支持的输入：`.bib`、`.tex` / `.bbl`（`\bibitem`）、`.txt`（GB/T 7714、APA、IEEE 格式的参考文献列表）、`.pdf`（需要先 `uv sync --extra pdf`）。

```bash
uv run reflint parse refs.bib                      # 只解析不联网，先看解析结果对不对
uv run reflint check refs.bib --format json -o out.json
```

Web 工作台（Python 3.9 或更新版本）：

```bash
uv sync --extra web
uv run uvicorn reflint.web:app --reload            # 打开 http://127.0.0.1:8000
```

在同一页面粘贴参考文献，或上传 UTF-8 的 `.bib`。先预览条数和题名，再确认发起核查。报告支持按四态筛选、展开证据和字段差异，并下载完整 Markdown 或 JSON。可用 [发布演示样例](examples/release-demo.bib) 体验，其中 ResNet 引用的年份特意写错。Web 的 PDF 上传列入后续开发，文本型 PDF 仍可使用 CLI 核查。

Web 单次最多处理 200 条、100,000 字符。应用在内存中读取上传文件，预览阶段不请求外部数据库。确认核查后，从引用中提取题名、作者和标识符，按白名单发出只读查询。请仅提交参考文献列表；报告用于作者自查，不应作为学术不端认定依据。

部署时建议设置 `REFLINT_MAILTO=<联系邮箱>`，Crossref 会把带联系方式的请求分到更稳定的"礼貌池"。

有万方数据开放平台的 key 时，设置 `WFDATA_APP_KEY=<key>`，中文文献会多查万方的期刊、学位论文和会议论文。key 在 [ai.wfdata.com](https://ai.wfdata.com/) 登录后创建，只从环境变量读取。

## 流程

```
输入 → 本地解析（parsing/）
     → 按标识符精确查询（DOI / arXiv ID）
     → 按语言选数据源，标题检索；查不到就改写检索式重查（agent.py）
     → 确定性字段比对（matching.py）
     → 四态判定（verdict.py）
     → 报告：结论 + 证据链接 + 修复建议（report.py）
```

当前接入的数据源：

- Crossref、OpenAlex：DOI 查询和标题检索；
- doi.org：Crossref、OpenAlex 都没有某个 DOI 时，查它的注册机构，确认 DOI 是否存在。知网（CNKI）和中文 DOI（ISTIC）注册的 DOI 也能确认，但拿不到题名等元数据；
- 万方数据开放平台：设置 `WFDATA_APP_KEY` 后启用，只用于中文文献的标题检索和 DOI 查询；
- arXiv：arXiv ID 查询和标题检索；
- DBLP：已写好但默认关闭（在线 API 返回人机验证页）。

知网、百度学术等中文数据库的调研结论见 [docs/zh-sources.md](docs/zh-sources.md)。

## 由代码强制的限制

| 限制 | 位置 | 测试 |
|---|---|---|
| 只访问白名单里的学术数据库域名，只发 GET，不跟随重定向；只接受 POST 的检索接口（万方）逐个登记 | `net.py` | `tests/test_net.py` |
| 单次请求长度有上限，防止把稿件正文发出去 | `net.py` | `tests/test_net.py` |
| 查不到或查询失败不能判为"疑似虚构" | `verdict.py` | `tests/test_verdict.py` |
| 中文条目暂不判"疑似虚构" | `verdict.py` | `tests/test_agent_sources.py` |
| LLM 只收到单条参考文献；LLM 不能产生"疑似虚构" | `agent.py`、`llm.py` | （LLM 后端接入后补测试） |
| 报告带用途声明；不提供"一键替换成真文献" | `report.py` | `tests/test_matching_report.py` |
| Web 输入在内存中处理，预览不触发数据库查询 | `web.py` | `tests/test_web.py` |

## 开发

```bash
uv run --extra web pytest      # 单元测试与 Web 接口测试，不联网
uv run python eval/run_eval.py # 评测，会联网查询
```

分工和待办见 [TODO.md](TODO.md)。

## 目录

```
src/reflint/
  models.py      数据模型与四态定义
  net.py         受限出网客户端
  parsing/       BibTeX / LaTeX / 纯文本 / PDF 解析
  sources/       数据源适配器（crossref, openalex, doiorg, wanfang, arxiv, dblp）
  matching.py    字段比对
  verdict.py     四态判定
  agent.py       核查流程编排
  llm.py         LLM 接口（默认不调用模型）
  report.py      Markdown / JSON 报告
  cli.py         命令行
  web.py         Web 界面
  static/        Web 工作台 HTML、CSS 和 JavaScript
tests/           单元测试（用假数据源，不联网）
eval/            评测脚本与数据
docs/            调研记录
```

## 许可证

MIT
