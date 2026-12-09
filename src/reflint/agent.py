"""核查流程编排。

每条参考文献的处理流程：
  1. 有标识符就先按标识符精确查询（DOI → Crossref/OpenAlex，都没有记录时再查 doi.org
     注册信息和万方；arXiv ID → arXiv）；
  2. 按语言选数据源，用标题检索；
  3. 没找到可信匹配时改写检索式重查（去副标题、加第一作者）；
  4. 收集到的证据交给 verdict.decide() 做确定性判定；
  5. 标题相近但不确定时，可选地交给 LLM 裁决（只能在"已核实/元数据不一致"之间调整）。

Agent 的自主决策点（开题方案第 6 节）：选哪些数据源、何时改写检索式、何时停止。
TODO(agent): 回退到网页检索找出版证据（需要另行设计白名单，暂不做）。
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from typing import Iterable, List, Optional

from .llm import LLM, NullLLM
from .matching import SAME_TITLE, compare
from .models import AttemptStatus, CheckResult, Reference, SourceAttempt, Status
from .net import EgressDenied, SafeClient
from .sources import Source, SourceError, default_sources
from .verdict import Evidence, best_match, decide


def query_variants(ref: Reference) -> List[str]:
    """检索式列表，按顺序尝试。"""
    title = (ref.title or "").strip()
    if not title:
        return []
    variants = [title]
    main = re.split(r"[:：]\s", title, maxsplit=1)[0]
    if main != title and len(main) > 10:
        variants.append(main)
    if ref.authors:
        variants.append(f"{main} {ref.authors[0]}")
    return variants


class Checker:
    def __init__(
        self,
        sources: Optional[List[Source]] = None,
        llm: Optional[LLM] = None,
        client: Optional[SafeClient] = None,
        max_workers: int = 4,
    ) -> None:
        self._own_client = client is None and sources is None
        self.client = client or SafeClient()
        self.sources = sources if sources is not None else default_sources(self.client)
        self.llm = llm or NullLLM()
        self.max_workers = max_workers

    # ---- 选源 ----
    def plan_sources(self, ref: Reference) -> List[Source]:
        active = [
            s
            for s in self.sources
            if getattr(s, "enabled", True) and (ref.lang in s.languages or not s.search_languages_only)
        ]
        # 覆盖该语言的源排在前面
        return sorted(active, key=lambda s: ref.lang not in s.languages)

    # ---- 单条核查 ----
    def check(self, ref: Reference) -> CheckResult:
        if not ref.title and not ref.has_identifier:
            parsed = self.llm.extract(ref.raw)
            if parsed:
                parsed.raw, parsed.key = ref.raw, ref.key
                ref = parsed

        ev = Evidence()
        self._resolve_identifiers(ref, ev)

        for query in query_variants(ref):
            for src in self.plan_sources(ref):
                self._search(src, ref, query, ev)
            _, sim, _ = best_match(ref, ev.identifier_hits + ev.search_hits)
            if sim >= SAME_TITLE:
                break  # 已有可信匹配，不再改写检索式

        result = decide(ref, ev)
        return self._llm_adjudicate(ref, result)

    def check_all(self, refs: Iterable[Reference]) -> List[CheckResult]:
        refs = list(refs)
        with ThreadPoolExecutor(max_workers=self.max_workers) as pool:
            return list(pool.map(self.check, refs))

    def close(self) -> None:
        if self._own_client:
            self.client.close()

    # ---- 内部步骤 ----
    def _resolve_identifiers(self, ref: Reference, ev: Evidence) -> None:
        settled = set()  # 已有记录或已被权威否定的标识符类型，兜底源不再查
        for src in self.sources:
            if not getattr(src, "enabled", True):
                continue
            for kind, value in (("doi", ref.doi), ("arxiv", ref.arxiv_id)):
                if not value or kind not in src.identifiers:
                    continue
                if src.fallback_resolver and kind in settled:
                    continue
                action = f"resolve_{kind}"
                try:
                    res = getattr(src, action)(value)
                except EgressDenied:
                    ev.attempts.append(SourceAttempt(src.name, action, value, AttemptStatus.SKIPPED, "请求未通过出网检查"))
                    continue
                except SourceError as e:
                    ev.attempts.append(SourceAttempt(src.name, action, value, AttemptStatus.ERROR, str(e)))
                    _add_unique(ev.sources_failed, src.name)
                    continue
                _add_unique(ev.sources_queried, src.name)
                if res.found and res.candidate:
                    settled.add(kind)
                    ev.identifier_hits.append(res.candidate)
                    ev.attempts.append(SourceAttempt(src.name, action, value, AttemptStatus.HIT, res.note))
                elif res.found:
                    ev.identifier_registered.append(f"{src.name}，{res.note}" if res.note else src.name)
                    ev.attempts.append(SourceAttempt(src.name, action, value, AttemptStatus.REGISTERED, res.note))
                elif res.authoritative:
                    settled.add(kind)
                    ev.identifier_missing.append(src.name)
                    ev.attempts.append(SourceAttempt(src.name, action, value, AttemptStatus.NOT_FOUND, res.note))
                else:
                    ev.attempts.append(SourceAttempt(src.name, action, value, AttemptStatus.MISS, res.note))

    def _search(self, src: Source, ref: Reference, query: str, ev: Evidence) -> None:
        try:
            hits = src.search(ref, query)
        except NotImplementedError:
            return
        except EgressDenied:
            ev.attempts.append(SourceAttempt(src.name, "search", query, AttemptStatus.SKIPPED, "请求未通过出网检查"))
            return
        except SourceError as e:
            ev.attempts.append(SourceAttempt(src.name, "search", query, AttemptStatus.ERROR, str(e)))
            _add_unique(ev.sources_failed, src.name)
            return
        _add_unique(ev.sources_queried, src.name)
        ev.search_hits.extend(hits)
        status = AttemptStatus.HIT if hits else AttemptStatus.MISS
        ev.attempts.append(SourceAttempt(src.name, "search", query, status, f"{len(hits)} 条候选"))

    def _llm_adjudicate(self, ref: Reference, result: CheckResult) -> CheckResult:
        # LLM 只能在"已核实 / 元数据不一致"之间调整，这里用代码限死
        if result.status != Status.METADATA_MISMATCH or result.best is None:
            return result
        sim, _ = compare(ref, result.best)
        if sim >= SAME_TITLE:
            return result  # 不一致来自其他字段，LLM 不改
        verdict = self.llm.same_work(ref, result.best)
        if verdict is False:
            result.reasons.append("LLM 认为相近记录并非同一文献，请人工确认")
        elif verdict is True:
            result.reasons.append("LLM 认为是同一文献，标题写法有出入")
        return result


def _add_unique(xs: List[str], x: str) -> None:
    if x not in xs:
        xs.append(x)
