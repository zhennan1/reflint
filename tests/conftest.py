"""测试用的假数据源：不联网，行为完全可控。"""

from __future__ import annotations

from typing import Dict, List, Optional

import pytest

from reflint.models import Candidate, Reference
from reflint.sources.base import Resolution, Source, SourceError


class FakeSource(Source):
    def __init__(
        self,
        name: str = "fake",
        records: Optional[List[Candidate]] = None,
        dois: Optional[Dict[str, Candidate]] = None,
        authoritative: bool = True,
        fail: bool = False,
        languages=frozenset({"en", "zh"}),
    ) -> None:
        self.client = None
        self.name = name
        self.records = records or []
        self.dois = dois or {}
        self.authoritative = authoritative
        self.fail = fail
        self.languages = languages
        self.identifiers = frozenset({"doi"})
        self.queries: List[str] = []

    def search(self, ref: Reference, query: str, limit: int = 5) -> List[Candidate]:
        if self.fail:
            raise SourceError("模拟网络错误")
        self.queries.append(query)
        q = query.lower()
        return [c for c in self.records if c.title.lower()[:20] in q or q[:20] in c.title.lower()]

    def resolve_doi(self, doi: str) -> Resolution:
        if self.fail:
            raise SourceError("模拟网络错误")
        if doi in self.dois:
            return Resolution(found=True, candidate=self.dois[doi])
        return Resolution(found=False, authoritative=self.authoritative)


ATTENTION = Candidate(
    source="fake",
    title="Attention Is All You Need",
    authors=["Ashish Vaswani", "Noam Shazeer"],
    year=2017,
    venue="NeurIPS",
    doi="10.5555/3295222.3295349",
)

OTHER = Candidate(source="fake", title="Deep Residual Learning for Image Recognition",
                  authors=["Kaiming He"], year=2016, doi="10.1109/cvpr.2016.90")


@pytest.fixture
def attention():
    return ATTENTION


@pytest.fixture
def other():
    return OTHER


@pytest.fixture(autouse=True)
def _no_llm_env(monkeypatch):
    """测试不受本机 LLM 配置影响，需要时由测试自己设置。"""
    for name in ("REFLINT_LLM", "REFLINT_LLM_API_KEY", "REFLINT_LLM_BASE_URL", "REFLINT_LLM_MODEL"):
        monkeypatch.delenv(name, raising=False)
