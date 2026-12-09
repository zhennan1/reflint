"""LLM 接口与约束。LLM 只做两件事：把解析失败的条目结构化、对模糊匹配做裁决。

硬约束（由代码保证）：
  - LLM 只会收到单条参考文献文本和数据库记录，不会收到稿件正文：条目超过
    MAX_REFERENCE_CHARS 不发送，每个请求还要通过 net.LLMEgressGuard；
  - LLM 提取的字段必须能在原文中找到，找不到的丢弃（ground_extraction）；
  - LLM 不能产生"疑似虚构"：同一文献裁决只写进判定依据，不改结论；字段由 LLM
    提取的条目，结论最多到"未能核实"（agent.py）；
  - 默认使用 NullLLM，不调用任何模型，整个流水线可以离线跑通。

后端用 from_env() 按环境变量 REFLINT_LLM 创建：
  anthropic（默认）  Anthropic Messages API，见 llm_anthropic.py
  openai             OpenAI 兼容的 Chat Completions 接口，见 llm_chat.py
两个后端共用 llm_tasks.py 里的提示词和任务逻辑。
"""

from __future__ import annotations

import os
import re
from typing import Any, List, Mapping, Optional, Protocol

from .matching import normalize
from .models import Candidate, Reference
from .parsing.common import CJK_RE, detect_lang, find_arxiv, find_doi

# 单条参考文献很少超过 1000 字符；超过上限的输入不发给模型
MAX_REFERENCE_CHARS = 2000
# REFLINT_LLM 的取值 → 后端
BACKENDS = {"anthropic": "anthropic", "claude": "anthropic", "openai": "openai", "chat": "openai"}
# "et al." 和"等"不是作者姓名，留着会被比对当成姓（规则解析同样会去掉）
ET_AL = re.compile(r"[\s,，]*(?:\bet\.?\s*al\b\.?|等人?)\s*$", re.I)


class LLMError(RuntimeError):
    """LLM 调用失败。只说明这次没拿到 LLM 的意见，结论照常由规则给出。"""


class LLMConfigError(ValueError):
    """LLM 后端缺少依赖或配置。"""


class LLM(Protocol):
    model: str

    def extract(self, raw: str) -> Optional[Reference]:
        """把一条参考文献文本解析成结构化字段；没有结果返回 None，调用失败抛出 LLMError。"""

    def same_work(self, ref: Reference, cand: Candidate) -> Optional[bool]:
        """判断两条记录是否为同一文献；无法判断返回 None，调用失败抛出 LLMError。"""


class NullLLM:
    model = ""

    def extract(self, raw: str) -> Optional[Reference]:
        return None

    def same_work(self, ref: Reference, cand: Candidate) -> Optional[bool]:
        return None


def from_env(env: Optional[Mapping[str, str]] = None) -> LLM:
    """按环境变量创建 LLM 后端，各后端的变量说明见 llm_anthropic.py、llm_chat.py。"""
    env = os.environ if env is None else env
    name = (env.get("REFLINT_LLM") or "anthropic").strip().lower()
    backend = BACKENDS.get(name)
    if backend is None:
        raise LLMConfigError(f"REFLINT_LLM 只支持 anthropic 或 openai，当前为 {name}")
    if backend == "openai":
        from .llm_chat import ChatCompletionsLLM

        return ChatCompletionsLLM.from_env(env)
    try:
        from .llm_anthropic import AnthropicLLM
    except ImportError as e:
        raise LLMConfigError(
            "Anthropic 后端需要 Python 3.10+ 和可选依赖：uv sync --extra llm；"
            "也可以设置 REFLINT_LLM=openai，改用 Chat Completions 接口"
        ) from e
    return AnthropicLLM.from_env(env)


def ground_extraction(raw: str, data: Mapping[str, Any]) -> Optional[Reference]:
    """把 LLM 提取的字段落回原文：每个字段都必须能在原文中找到，找不到就丢弃。

    LLM 只用来摘录，不能补全、改写或编造。标识符尤其不能编造，它会影响"疑似虚构"的判定。
    题名和标识符都没有留下时返回 None。
    """
    if data.get("is_reference") is False:
        return None
    raw_norm, raw_compact = normalize(raw), _compact(raw)

    title = _grounded_text(data.get("title"), raw_norm, min_chars=4)
    venue = _grounded_text(data.get("venue"), raw_norm, min_chars=2)
    names = (ET_AL.sub("", a).strip() for a in _strings(data.get("authors"))[:50])
    authors = [a for a in names if a and _grounded_name(a, raw_norm)]
    year = data.get("year")
    # 模型按约定用 0 表示没有年份；"0" 在原文里几乎总能找到，先排除
    if isinstance(year, bool) or not isinstance(year, int) or not 1000 <= year <= 2100 or str(year) not in raw:
        year = None
    doi = find_doi(_string(data.get("doi")))
    if doi and _compact(doi) not in raw_compact:
        doi = None
    arxiv_id = _string(data.get("arxiv_id"))
    arxiv_id = find_arxiv("arxiv:" + arxiv_id) if arxiv_id else None
    if arxiv_id and _compact(arxiv_id) not in raw_compact:
        arxiv_id = None

    if not title and not doi and not arxiv_id:
        return None
    return Reference(
        raw=raw,
        title=title,
        authors=authors,
        year=year,
        venue=venue,
        doi=doi,
        arxiv_id=arxiv_id,
        lang=detect_lang(raw),
    )


def _string(value: Any, limit: int = 500) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


def _strings(value: Any) -> List[str]:
    if not isinstance(value, list):
        return []
    return [s for s in (_string(v, 200) for v in value) if s]


def _compact(s: str) -> str:
    # PDF 抽出的文本常把 DOI 断在行尾，比较标识符时忽略空白
    return re.sub(r"\s+", "", s).lower()


def _grounded_text(value: Any, raw_norm: str, min_chars: int) -> Optional[str]:
    text = _string(value)
    norm = normalize(text)
    return text if len(norm) >= min_chars and norm in raw_norm else None


def _grounded_name(name: str, raw_norm: str) -> bool:
    # 名字缩写（"A."）在原文里到处都有，不作为依据；中文姓名整体比较
    tokens = [t for t in normalize(name).split() if len(t) > 1 or CJK_RE.search(t)]
    return bool(tokens) and all(t in raw_norm for t in tokens)
