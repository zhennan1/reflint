"""核查流程编排。

每条参考文献的处理流程：
  1. 有标识符就先按标识符精确查询（DOI → Crossref/OpenAlex，都没有记录时再查 doi.org
     注册信息和万方；arXiv ID → arXiv）；
  2. 按语言选数据源，用标题检索；
  3. 没找到可信匹配时改写检索式重查（去副标题、加第一作者）；
     一旦找到题名一致、没有严重字段差异的记录就停止，不再查其余数据源；
  4. 收集到的证据交给 verdict.decide() 做确定性判定；
  5. 标题相近但不确定时，可选地请 LLM 判断是否同一文献；判断只写进依据，不改变结论。

Agent 的自主决策点（开题方案第 6 节）：选哪些数据源、何时改写检索式、何时停止。
TODO(agent): 回退到网页检索找出版证据（需要另行设计白名单，暂不做）。
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Callable, Iterable, List, Optional, Tuple

from .llm import LLM, LLMError, NullLLM
from .matching import SAME_TITLE, compare, is_homonym
from .models import AttemptStatus, CheckResult, FieldDiff, LLMUse, Reference, SourceAttempt, Status
from .net import EgressDenied, SafeClient
from .sources import Source, SourceError, default_sources
from .verdict import Evidence, best_match, decide, is_clean_match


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
        uses: List[LLMUse] = []
        from_llm = False
        if not ref.title and not ref.has_identifier and self._llm_on:
            ok, parsed = self._call_llm("extract", uses, self.llm.extract, ref.raw)
            if ok and parsed is not None:
                parsed.raw, parsed.key = ref.raw, ref.key
                ref, from_llm = parsed, True
                uses.append(LLMUse("extract", self._llm_model, "parsed"))
            elif ok:
                uses.append(LLMUse("extract", self._llm_model, "no_result"))

        ev = Evidence()
        self._resolve_identifiers(ref, ev)

        self._search_titles(ref, ev)
        result = decide(ref, ev)
        if from_llm:
            _cap_llm_parsed(result)
        self._llm_adjudicate(ref, result, uses)
        result.llm = uses
        return result

    def check_all(
        self, refs: Iterable[Reference], on_progress: Optional[Callable[[int], None]] = None
    ) -> List[CheckResult]:
        """on_progress 每完成一条调用一次，参数是已完成条数；它抛出异常时，还没开始的条目不再核查。"""
        pool = ThreadPoolExecutor(max_workers=self.max_workers)
        try:
            futures = [pool.submit(self.check, ref) for ref in refs]
            for done, future in enumerate(as_completed(futures), 1):
                future.result()
                if on_progress is not None:
                    on_progress(done)
            return [future.result() for future in futures]
        finally:
            pool.shutdown(cancel_futures=True)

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

    def _search_titles(self, ref: Reference, ev: Evidence) -> None:
        def best() -> Tuple[float, List[FieldDiff]]:
            pool = ev.identifier_hits + ev.search_hits
            _, sim, diffs = best_match(ref, [c for c in pool if not is_homonym(ref, c)])
            return sim, diffs

        if is_clean_match(*best()):
            return  # 按标识符已经核实
        for query in query_variants(ref):
            for src in self.plan_sources(ref):
                self._search(src, ref, query, ev)
                if is_clean_match(*best()):
                    return  # 结论已定，不再消耗其余数据源的额度
            if best()[0] >= SAME_TITLE:
                return  # 题名已对上，只是字段有出入，不再改写检索式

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

    def _llm_adjudicate(self, ref: Reference, result: CheckResult, uses: List[LLMUse]) -> None:
        # LLM 的裁决只写进判定依据，不改变结论，这里用代码限死
        if not self._llm_on or not ref.title:
            return
        if result.status != Status.METADATA_MISMATCH or result.best is None:
            return
        sim, _ = compare(ref, result.best)
        if sim >= SAME_TITLE:
            return  # 不一致来自其他字段，LLM 不参与
        ok, verdict = self._call_llm("same_work", uses, self.llm.same_work, ref, result.best)
        if not ok:
            return
        if verdict is False:
            result.reasons.append("LLM 认为相近记录并非同一文献，请人工确认")
            uses.append(LLMUse("same_work", self._llm_model, "different"))
        elif verdict is True:
            result.reasons.append("LLM 认为是同一文献，标题写法有出入")
            uses.append(LLMUse("same_work", self._llm_model, "same"))
        else:
            uses.append(LLMUse("same_work", self._llm_model, "unsure"))

    # ---- LLM ----
    @property
    def _llm_on(self) -> bool:
        return not isinstance(self.llm, NullLLM)

    @property
    def _llm_model(self) -> str:
        return getattr(self.llm, "model", "") or type(self.llm).__name__

    def _call_llm(self, task: str, uses: List[LLMUse], fn: Callable[..., Any], *args: Any) -> Tuple[bool, Any]:
        """调用 LLM。失败只记一笔，不影响结论；返回（是否拿到结果，结果）。"""
        try:
            return True, fn(*args)
        except EgressDenied as e:
            uses.append(LLMUse(task, self._llm_model, "skipped", f"请求未通过出网检查：{e}"))
        except LLMError as e:
            uses.append(LLMUse(task, self._llm_model, "error", str(e)))
        return False, None


def _cap_llm_parsed(result: CheckResult) -> None:
    """字段由 LLM 提取的条目不判"疑似虚构"：LLM 可能把字段放错位置，不能让它促成这项结论。"""
    if result.status == Status.SUSPECTED_FABRICATED:
        result.status = Status.UNVERIFIED
        result.best, result.title_similarity, result.diffs = None, None, []
        result.reasons.append("条目字段由 LLM 从原文提取，按约定不判为疑似虚构，请人工核对")


def _add_unique(xs: List[str], x: str) -> None:
    if x not in xs:
        xs.append(x)
