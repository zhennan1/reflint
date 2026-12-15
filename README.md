# reflint（溯引）

投稿前的参考文献自查工具。逐条核实参考文献是否真实存在、元数据是否写对，每条结论都附上数据库记录作为证据。

它是给**作者自己**在提交前用的，不是给老师或审稿人"抓人"用的检测器。

## 四态结论

| 结论 | 含义 |
|---|---|
| ✅ 已核实 | 在数据库中找到匹配记录，关键字段一致 |
| ⚠️ 元数据不一致 | 文献存在，但标题、作者、年份或 DOI 写错了，附修正建议 |
| ❔ 未能核实 | 在已查询的数据源中没找到，或只找到作者对不上的同名文献。**不代表文献不存在**，报告会写明查了哪些库 |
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

Web 单次最多处理 200 条、100,000 字符。核查在后台排队进行，页面显示进度，可以取消。输入和报告只存在内存中，报告在核查结束 30 分钟后删除；预览阶段不请求外部数据库。确认核查后，从引用中提取题名、作者和标识符，按白名单发出只读查询。请仅提交参考文献列表；报告用于作者自查，不应作为学术不端认定依据。

公开部署的步骤和访问限制见 [deploy/README.md](deploy/README.md)。

部署时建议设置 `REFLINT_MAILTO=<联系邮箱>`，Crossref 会把带联系方式的请求分到更稳定的"礼貌池"。不设置时，Crossref 限速为每秒 1 次。

OpenAlex 匿名访问按 IP 计每日额度，2026-12-13 实测约为每天 100 次检索。在 [OpenAlex](https://openalex.org/settings/api-key) 免费申请 key 并设置 `OPENALEX_API_KEY` 后，额度是匿名的 10 倍。为节省额度，某个数据源已经给出题名一致、没有严重字段差异的记录后，不再查其余数据源。额度用完时，报告会写明 OpenAlex 查询失败。

## LLM 辅助（可选）

默认关闭，不调用任何模型。启用后 LLM 只做两件事，结论仍由规则给出：

- 字段提取：规则解析拿不到题名和标识符的条目，由 LLM 摘录字段。原文里找不到的字段一律丢弃，这类条目最多判为"未能核实"。
- 同一文献判断：结论为"元数据不一致"、题名与数据库记录的相似度在 0.80–0.93 之间时，由 LLM 判断是否同一文献。判断只写进判定依据；LLM 认为不是同一文献时，报告不给修正建议。

每次请求只含一条参考文献（不超过 2,000 字符），同一文献判断时另附对应的数据库记录。报告在每条结果下写明 LLM 参与了哪一步、用的哪个模型。

支持两种接口，用环境变量 `REFLINT_LLM` 选择：

- `anthropic`（默认）：Anthropic Messages API，接 Claude 或兼容 Messages API 的服务。需要 Python 3.10 或更新版本，以及 `uv sync --extra llm`。
- `openai`：OpenAI 兼容的 Chat Completions 接口。DeepSeek、通义千问、Kimi、智谱 BigModel、OpenAI，以及 Ollama、vLLM 等本机服务都提供这个接口。不需要额外依赖。

CLI 加 `--llm` 启用；Web 端设置了 `REFLINT_LLM` 即启用，预览页会写明条目将发往的服务和模型。

### Claude

本机使用时用浏览器登录 Anthropic Console（`ant` 的安装方法见 [CLI 文档](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)），也可以改用 API key：

```bash
uv sync --extra llm
ant auth login                      # 或设置 ANTHROPIC_API_KEY
uv run reflint check refs.bib --llm
```

用量计入登录时选择的 Console 组织。同一台机器上用 Claude Code 时，如果它提示自己的 `/login` 即将过期或已失效，先运行 `/login`；否则 Claude Code 可能不经确认改用这次登录，此后的对话会发往该 Console 组织并计费。

部署到服务器时使用存放在部署平台密钥管理中的 API key，不要复制本机的登录文件。

### 其他模型服务

```bash
export REFLINT_LLM=openai
export REFLINT_LLM_BASE_URL=https://open.bigmodel.cn/api/paas/v4   # 写到 /chat/completions 的上一级
export REFLINT_LLM_MODEL=glm-5.3
export REFLINT_LLM_API_KEY=<API key>
uv run reflint check refs.bib --llm
```

本机服务（`localhost`、`127.0.0.1`）可以用 http，也可以不设 API key，例如 Ollama 用 `REFLINT_LLM_BASE_URL=http://localhost:11434/v1`。这样 LLM 请求不会离开本机。

提供 Anthropic 兼容接口的服务也可以用 `REFLINT_LLM=anthropic`，例如 BigModel 的 `https://open.bigmodel.cn/api/anthropic`。

| 环境变量 | `anthropic` | `openai` |
|---|---|---|
| `REFLINT_LLM_MODEL` | 默认 `claude-opus-5-5` | 必填 |
| `REFLINT_LLM_API_KEY` | 只发往 Anthropic 官方接口。不设时按 Anthropic SDK 的默认顺序取凭据和服务地址（`ANTHROPIC_API_KEY`、`ANTHROPIC_BASE_URL`、`ant auth login` 的登录信息等） | 远程服务必填，本机服务可以不设。不读 `OPENAI_API_KEY` |
| `REFLINT_LLM_BASE_URL` | 改用兼容服务，需同时设置 API key 和模型 | 必填 |

## 流程

```
输入 → 本地解析（parsing/）；拿不到题名和标识符时，可选由 LLM 摘录字段（llm.py）
     → 按标识符精确查询（DOI / arXiv ID）
     → 按语言选数据源，标题检索；查不到就改写检索式重查（agent.py）
     → 确定性字段比对（matching.py）
     → 排除作者对不上的同名文献，不按它给修正建议
     → 四态判定（verdict.py）；题名相近时，可选由 LLM 判断是否同一文献，只写进依据
     → 报告：结论 + 证据链接 + 修复建议 + LLM 参与记录（report.py）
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
| 查不到、查询失败或只查到同名的其他文献，不能判为"疑似虚构" | `verdict.py` | `tests/test_verdict.py` |
| LLM 只收到单条参考文献；提取的字段必须出现在原文中；LLM 不能产生"疑似虚构" | `llm.py`、`agent.py` | `tests/test_llm.py` |
| 模型服务只访问配置的一个地址（https；本机服务可用 http），只 POST 到对应接口，不跟随重定向，请求体有上限 | `net.py`、`llm_anthropic.py`、`llm_chat.py` | `tests/test_llm.py` |
| 报告带用途声明；不提供"一键替换成真文献" | `report.py` | `tests/test_matching_report.py` |
| Web 输入在内存中处理，预览不触发数据库查询；报告到期自动删除 | `web.py`、`jobs.py` | `tests/test_web.py`、`tests/test_jobs.py` |
| Web 限制每个来源地址的核查条数、同时进行的任务数和总排队数 | `jobs.py` | `tests/test_jobs.py` |

## 开发

```bash
uv run --extra web --extra llm pytest  # 单元测试与 Web 接口测试，不联网；Python 3.9 上跳过 Anthropic 后端的测试
uv run python eval/run_eval.py         # 评测，会联网查询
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
  llm.py         LLM 接口与约束（默认不调用模型）；提示词在 llm_tasks.py，后端在 llm_anthropic.py、llm_chat.py
  report.py      Markdown / JSON 报告
  cli.py         命令行
  web.py         Web 界面
  jobs.py        Web 后台任务：排队、进度、取消、访问限制
  static/        Web 工作台 HTML、CSS 和 JavaScript
tests/           单元测试（用假数据源，不联网）
eval/            评测脚本与数据
deploy/          部署脚本和说明
docs/            调研记录
```

## 许可证

MIT
