"""LLM 接口。LLM 只做两件事：把解析失败的条目结构化、对模糊匹配做裁决。

硬约束（由调用方 agent.py 保证）：
  - LLM 只会收到单条参考文献文本和数据库记录，不会收到稿件正文；
  - LLM 的裁决只能把"元数据不一致"和"已核实"互相调整，不能产生"疑似虚构"；
  - 默认使用 NullLLM，不调用任何模型，整个流水线可以离线跑通。

TODO(llm): 实现一个真正的 LLM 后端（如 Claude API），实现下面两个方法。
  - API key 从环境变量读取，不写进代码和仓库；
  - 模型 API 的域名要加进 net.ALLOWED_HOSTS，并走 SafeClient 或同等限制；
  - 在报告中注明哪些结论经过了 LLM 裁决。
"""

from __future__ import annotations

from typing import Optional, Protocol

from .models import Candidate, Reference


class LLM(Protocol):
    def extract(self, raw: str) -> Optional[Reference]:
        """把一条参考文献文本解析成结构化字段；失败返回 None。"""

    def same_work(self, ref: Reference, cand: Candidate) -> Optional[bool]:
        """判断两条记录是否为同一文献；无法判断返回 None。"""


class NullLLM:
    def extract(self, raw: str) -> Optional[Reference]:
        return None

    def same_work(self, ref: Reference, cand: Candidate) -> Optional[bool]:
        return None
