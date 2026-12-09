"""命令行入口：reflint check refs.bib"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .agent import Checker
from .llm import LLMConfigError, from_env as llm_from_env
from .parsing import parse_file, parse_text
from .report import to_json, to_markdown


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="reflint", description="投稿前参考文献自查")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check", help="核查参考文献")
    c.add_argument("file", help=".bib / .tex / .bbl / .txt / .pdf；用 - 从标准输入读")
    c.add_argument("--format", choices=["md", "json"], default="md")
    c.add_argument("-o", "--output", help="输出文件，默认打印到终端")
    c.add_argument("--limit", type=int, default=0, help="只查前 N 条（调试用）")
    c.add_argument(
        "--llm",
        action="store_true",
        help="启用 LLM 辅助：解析不出题名的条目、题名相近的条目会单条发给模型服务（配置见 README）",
    )

    sub.add_parser("parse", help="只解析不联网，检查解析结果").add_argument("file")

    args = p.parse_args(argv)
    refs = parse_text(sys.stdin.read()) if args.file == "-" else parse_file(Path(args.file))

    if args.cmd == "parse":
        for i, r in enumerate(refs, 1):
            print(f"{i:>3}. [{r.lang}] {r.title!r} | {r.authors[:3]} | {r.year} | doi={r.doi} arxiv={r.arxiv_id}")
        return 0

    if args.limit:
        refs = refs[: args.limit]
    llm = None
    if args.llm:
        try:
            llm = llm_from_env()
        except LLMConfigError as e:
            print(f"无法启用 LLM：{e}", file=sys.stderr)
            return 2
        print(f"已启用 LLM：需要时会把单条参考文献发到 {llm.host}（模型 {llm.model}）", file=sys.stderr)
    print(f"共解析出 {len(refs)} 条参考文献，开始核查……", file=sys.stderr)
    checker = Checker(llm=llm)
    try:
        results = checker.check_all(refs)
    finally:
        checker.close()
        if llm is not None:
            llm.close()
    out = to_json(results) if args.format == "json" else to_markdown(results)
    if args.output:
        Path(args.output).write_text(out, encoding="utf-8")
        print(f"报告已写入 {args.output}", file=sys.stderr)
    else:
        print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
