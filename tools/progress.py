#!/usr/bin/env python3
"""读 PROGRESS.md，报告还剩哪些 `[ ]`。中断后恢复用的第一站。

用法：
    python tools/progress.py               # 列出未完成项（带所属小节）
    python tools/progress.py --count       # 只输出未完成条数
    python tools/progress.py --before-deploy
                                           # 只数「打包前必须做完」的项

``--before-deploy`` 为什么存在：表里有些项**只有拿到产物才能做**（部署、按日志
核对版本号、管理页渲染）。打包段若把那些也当阻碍，就形成死锁——要产物才能勾，
要勾完才打包。所以用 ``<!-- before-deploy -->`` 标记一条边界线：线以上的项在
打包前必须全部完成，线以下的项打包后才做。

退出码：0 = 该范围全部完成；1 = 还有未完成项；2 = 找不到 PROGRESS.md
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
    parser.add_argument(
        "--before-deploy",
        action="store_true",
        help="只数 PROGRESS.md 里 <!-- before-deploy --> 标记线以上的未完成项",
    )
    args = parser.parse_args(argv[1:])

    if not PROGRESS.is_file():
        print(f"[progress] 找不到 {PROGRESS}（全部完成时该文件应已删除）")
        return 2

    section = ""
    todos = []
    done = 0
    reached_boundary = False
    for line in PROGRESS.read_text(encoding="utf-8").splitlines():
        if "<!-- before-deploy -->" in line:
            reached_boundary = True
            continue
        if args.before_deploy and reached_boundary:
            # 边界线以下的项要等产物，打包门禁不管它们
            continue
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

    scope = "（打包前范围）" if args.before_deploy else ""
    print(f"已完成 {done} 项，未完成 {len(todos)} 项{scope}")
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
