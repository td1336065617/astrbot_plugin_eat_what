#!/usr/bin/env python3
"""读 PROGRESS.md，报告还剩哪些 `[ ]`。中断后恢复用的第一站。

用法：
    python tools/progress.py          # 列出未完成项（带所属小节）
    python tools/progress.py --count  # 只输出未完成条数，便于脚本判断

退出码：0 = 全部完成；1 = 还有未完成项；2 = 找不到 PROGRESS.md
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PROGRESS = ROOT / "PROGRESS.md"

TODO_RE = re.compile(r"^\s*-\s*\[ \]\s*(?P<text>.+?)\s*$")
DONE_RE = re.compile(r"^\s*-\s*\[x\]\s*(?P<text>.+?)\s*$", re.IGNORECASE)
HEAD_RE = re.compile(r"^#{2,3}\s+(?P<title>.+?)\s*$")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="报告 PROGRESS.md 里未完成的项")
    parser.add_argument("--count", action="store_true", help="只输出未完成条数")
    args = parser.parse_args(argv[1:])

    if not PROGRESS.is_file():
        print(f"[progress] 找不到 {PROGRESS}（全部完成时该文件应已删除）")
        return 2

    section = ""
    todos = []
    done = 0
    for line in PROGRESS.read_text(encoding="utf-8").splitlines():
        head = HEAD_RE.match(line)
        if head:
            section = head.group("title")
            continue
        if DONE_RE.match(line):
            done += 1
            continue
        match = TODO_RE.match(line)
        if match:
            todos.append((section, match.group("text")))

    if args.count:
        print(len(todos))
        return 0 if not todos else 1

    print(f"已完成 {done} 项，未完成 {len(todos)} 项")
    if not todos:
        print("✓ 全部完成，可以删除 PROGRESS.md 了")
        return 0

    current = None
    for sec, text in todos:
        if sec != current:
            print(f"\n## {sec}")
            current = sec
        print(f"  [ ] {text}")
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
