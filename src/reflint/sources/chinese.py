"""中文数据源：项目差异化的关键，也是最大的风险。

现状：还没有确认哪个中文源有合规、可用的接口。在接入之前，中文文献只能靠
Crossref / OpenAlex 的部分覆盖，查不到时一律给"未能核实"并写明覆盖不足。

TODO(zh-sources): 逐个验证以下候选的接口与使用条款，结论写进 docs/zh-sources.md：
  - 万方数据：是否有开放检索 API，是否允许程序化查询
  - 国家哲学社会科学文献中心（ncpssd.cn）：检索接口与条款
  - 中文 DOI（chinadoi.cn）：DOI 解析接口
  - 百度学术：robots.txt 与条款是否允许
  - 知网：目前没有查到开放接口的依据
  规则：robots.txt 或条款禁止抓取的站点一律不接；接入前把域名加进 net.ALLOWED_HOSTS。

TODO(zh-sources): 选定一个源后，照 crossref.py 的写法实现 search（以及可能的 resolve_doi），
  然后把 enabled 改成 True。
"""

from __future__ import annotations

from typing import List

from ..models import Candidate, Reference
from .base import Source


class ChinesePlaceholderSource(Source):
    name = "zh-placeholder"
    languages = frozenset({"zh"})
    enabled = False

    def search(self, ref: Reference, query: str, limit: int = 5) -> List[Candidate]:
        return []
