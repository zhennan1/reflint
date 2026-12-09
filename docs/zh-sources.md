# 中文数据源调研记录

每个候选源填一行。可以接入要求三条都满足：有程序化接口、使用条款或 robots.txt 允许、不需要绕过人机验证。

| 数据源 | 域名 | 接口形式 | 需要 key | 条款 / robots.txt 结论 | 覆盖范围 | 结论 | 调研人 / 日期 |
|---|---|---|---|---|---|---|---|
| 万方数据开放平台 | api.wfdata.com | POST JSON 检索接口 `/openwanfang/getQuery`，官方文档见 [wfdata-open-skills](https://github.com/wanfangdata/wfdata-open-skills) | 需要，在 [ai.wfdata.com](https://ai.wfdata.com/) 登录后自助创建；计费和额度未查明（页面需登录） | 面向开发者的官方接口；api.wfdata.com 没有 robots.txt | 期刊、学位论文、会议论文等；记录的来源库字段列有 WF、CNKI、CQVIP 等 | 已接入，设置 `WFDATA_APP_KEY` 后启用；未用真实 key 实测 | as_lky / 2026-12-09 |
| 国家哲学社会科学文献中心 | ncpssd.cn、ncpssd.org | 网页检索，未找到开放接口 | | robots.txt 禁止 `/searchHandler/`（检索接口） | 哲学社会科学期刊 | 不接入 | as_lky / 2026-12-09 |
| 中文 DOI（ISTIC） | chinadoi.cn | DOI 注册机构，未找到开放的元数据接口 | | https 无法连接；http 下没有 robots.txt | ISTIC 注册的 DOI，如计算机学报 `10.11897/` | 不接入；DOI 是否存在由 doi.org 判断 | as_lky / 2026-12-09 |
| 知网 DOI（CNKI） | chndoi.org | DOI 注册机构；doi.org 的内容协商跳转到这里 | | robots.txt `Disallow: /` | 知网注册的 DOI，如软件学报 `10.13328/j.cnki.` | 不接入；DOI 是否存在由 doi.org 判断 | as_lky / 2026-12-09 |
| 百度学术 | xueshu.baidu.com | 网页 | | robots.txt 对所有爬虫 `Disallow: /` | | 不接入 | as_lky / 2026-12-09 |
| 中国知网 | kns.cnki.net | 网页，未找到开放检索接口 | | robots.txt `Disallow: /` | | 不接入 | as_lky / 2026-12-09 |
| 维普 | cqvip.com | 网页，未找到开放接口 | | robots.txt 允许，`Crawl-delay: 20`；使用条款未核实 | | 不接入：没有结构化接口，每 20 秒只能请求 1 次 | as_lky / 2026-12-09 |
| ChinaXiv | chinaxiv.org | | | 调研时返回 HTTP 403「系统正在维护中」 | 中文预印本 | 未能访问，待复查 | as_lky / 2026-12-09 |
| 国家科技图书文献中心 | nstl.gov.cn | 开放接口未调研 | | 没有 robots.txt | | 未调研完 | as_lky / 2026-12-09 |
| doi.org | doi.org | GET `/doiRA/{doi}`，返回注册机构 | 否 | 公共解析服务 | 所有 DOI 注册机构，含 CNKI、ISTIC、DataCite | 已接入，只确认 DOI 是否存在，不提供元数据 | as_lky / 2026-12-09 |
| Crossref（中文期刊部分） | api.crossref.org | 已接入 | 否 | 允许 | 部分中文期刊注册了 DOI | 已接入 | |
| OpenAlex（中文部分） | api.openalex.org | 已接入 | 否 | CC0 | 约 37% 的中文核心期刊 | 已接入 | |

## 结论

万方数据开放平台是目前唯一能合规接入的中文元数据源，代码已接入，但需要 key，返回格式和检索式还没用真实 key 实测。知网、百度学术、知网 DOI 的 robots.txt 禁止抓取，国家哲学社会科学文献中心禁止抓取检索接口，都不接入。

知网和中文 DOI 注册的 DOI 可以经 doi.org 确认是否存在（实测 `10.13328/j.cnki.jos.007438` 返回 CNKI，`10.11897/SP.J.1016.2017.00001` 返回 ISTIC），但拿不到题名和作者，无法比对。

剩余的覆盖缺口：

- 没有万方 key 时，中文文献的标题检索只有 Crossref、OpenAlex 的部分覆盖；
- 知网、中文 DOI 注册的论文，在万方之外没有可比对的元数据来源；
- 中文条目暂不判"疑似虚构"（`verdict.py`），DOI 不存在或指向别的文献时只提示核对。
