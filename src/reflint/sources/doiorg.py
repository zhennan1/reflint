"""doi.org：查 DOI 的注册机构（RA），回答"这个 DOI 是否存在"。

Crossref、OpenAlex 查不到只说明它们没收录；DOI 还可能注册在 DataCite、知网（CNKI）、
中文 DOI（ISTIC）等机构。doi.org 的 /doiRA/ 接口覆盖所有注册机构，所以它说
"DOI does not exist" 是权威否定。

这个接口只返回注册机构，不返回题名等元数据。知网和中文 DOI 也没有开放的元数据接口
（内容协商会跳转到 chndoi.org，其 robots.txt 禁止抓取），这两类 DOI 只能确认存在。
"""

from __future__ import annotations

from urllib.parse import quote

from .base import Resolution, Source, SourceError

API = "https://doi.org/doiRA"


class DoiOrgSource(Source):
    name = "doi.org"
    languages = frozenset({"en", "zh"})
    identifiers = frozenset({"doi"})
    fallback_resolver = True  # Crossref / OpenAlex 已经给出记录时不再查

    def resolve_doi(self, doi: str) -> Resolution:
        data = self._get_json(f"{API}/{quote(doi, safe='/')}")
        if not isinstance(data, list) or not data or not isinstance(data[0], dict):
            raise SourceError("doi.org 返回的注册信息格式无法识别")
        item = data[0]
        ra = item.get("RA")
        if ra and ra != "Unknown":
            return Resolution(found=True, authoritative=True, note=f"注册机构：{ra}")
        status = item.get("status") or ra
        if status == "DOI does not exist":
            return Resolution(found=False, authoritative=True, note="DOI 未注册")
        if status == "Invalid DOI":
            # 可能是解析时截错了 DOI，不当作"不存在"的证据
            return Resolution(found=False, note="DOI 格式无效")
        if status == "Unknown":
            return Resolution(found=False, note="无法确定注册机构")
        raise SourceError(f"doi.org 返回了未知状态：{status}")
