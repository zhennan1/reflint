"""命令行入口：reflint check refs.bib"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .agent import Checker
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

    sub.add_parser("parse", help="只解析不联网，检查解析结果").add_argument("file")

    args = p.parse_args(argv)
    refs = parse_text(sys.stdin.read()) if args.file == "-" else parse_file(Path(args.file))

    if args.cmd == "parse":
        for i, r in enumerate(refs, 1):
            print(f"{i:>3}. [{r.lang}] {r.title!r} | {r.authors[:3]} | {r.year} | doi={r.doi} arxiv={r.arxiv_id}")
        return 0

    if args.limit:
        refs = refs[: args.limit]
    print(f"共解析出 {len(refs)} 条参考文献，开始核查……", file=sys.stderr)
    checker = Checker()
    try:
        results = checker.check_all(refs)
    finally:
        checker.close()
    out = to_json(results) if args.format == "json" else to_markdown(results)
    if args.output:
        Path(args.output).write_text(out, encoding="utf-8")
        print(f"报告已写入 {args.output}", file=sys.stderr)
    else:
        print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
