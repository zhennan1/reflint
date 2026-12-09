"""核心数据模型。所有模块之间只传递这些结构，便于测试和序列化。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import List, Optional


class Status(str, Enum):
    """四态结论。"未能核实"不等于造假，这是整个项目的基本立场。"""

    VERIFIED = "verified"
    METADATA_MISMATCH = "metadata_mismatch"
    UNVERIFIED = "unverified"
    SUSPECTED_FABRICATED = "suspected_fabricated"

    @property
    def label_zh(self) -> str:
        return {
            Status.VERIFIED: "已核实",
            Status.METADATA_MISMATCH: "元数据不一致",
            Status.UNVERIFIED: "未能核实",
            Status.SUSPECTED_FABRICATED: "疑似虚构",
        }[self]


@dataclass
class Reference:
    """用户稿件里的一条参考文献（解析后）。"""

    raw: str
    key: Optional[str] = None
    title: Optional[str] = None
    authors: List[str] = field(default_factory=list)
    year: Optional[int] = None
    venue: Optional[str] = None
    doi: Optional[str] = None
    arxiv_id: Optional[str] = None
    url: Optional[str] = None
    lang: str = "en"  # "zh" / "en"

    @property
    def has_identifier(self) -> bool:
        return bool(self.doi or self.arxiv_id)


@dataclass
class Candidate:
    """数据源返回的一条记录。"""

    source: str
    title: str
    authors: List[str] = field(default_factory=list)
    year: Optional[int] = None
    venue: Optional[str] = None
    doi: Optional[str] = None
    url: Optional[str] = None
    record_id: Optional[str] = None
    other_titles: List[str] = field(default_factory=list)  # 同一记录的其他语种题名


class Severity(str, Enum):
    OK = "ok"
    MINOR = "minor"  # 大小写、标点、缩写之类，不影响定位文献
    MAJOR = "major"  # 年份错、作者错、出处错


@dataclass
class FieldDiff:
    field: str
    ours: Optional[str]
    theirs: Optional[str]
    severity: Severity


class AttemptStatus(str, Enum):
    HIT = "hit"
    MISS = "miss"
    NOT_FOUND = "not_found"  # 标识符查询返回"不存在"（权威否定）
    REGISTERED = "registered"  # 标识符已注册，但来源不提供题名等元数据
    ERROR = "error"
    SKIPPED = "skipped"


@dataclass
class SourceAttempt:
    """一次数据源查询的记录，写进报告，供作者复核和问责。"""

    source: str
    action: str  # "resolve_doi" / "resolve_arxiv" / "search"
    query: str
    status: AttemptStatus
    note: str = ""


@dataclass
class LLMUse:
    """LLM 参与核查的一次记录，写进报告，标明哪些结论经过了 LLM。"""

    task: str  # "extract"：解析失败的条目交给 LLM 提取字段；"same_work"：题名相近时判断是否同一文献
    model: str
    # extract：parsed / no_result；same_work：same / different / unsure；两者都可能是 error / skipped
    outcome: str
    note: str = ""


@dataclass
class CheckResult:
    reference: Reference
    status: Status
    best: Optional[Candidate] = None
    title_similarity: Optional[float] = None
    diffs: List[FieldDiff] = field(default_factory=list)
    attempts: List[SourceAttempt] = field(default_factory=list)
    reasons: List[str] = field(default_factory=list)
    coverage_note: str = ""
    llm: List[LLMUse] = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["status_label"] = self.status.label_zh
        return d
