#!/usr/bin/env python3
"""插件零耦合门禁：本插件不得从其它插件目录 import 代码。

用法：
    python3 tools/check_no_cross_plugin_imports.py .

退出码：0 = 干净；1 = 发现跨插件导入；2 = 路径错误。
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", ".ruff_cache", "data", "assets"}


def iter_py(root: Path):
    for path in root.rglob("*.py"):
        if any(part in SKIP_DIRS for part in path.parts):
            continue
        yield path


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("用法: check_no_cross_plugin_imports.py <插件根目录>", file=sys.stderr)
        return 2
    root = Path(argv[1]).resolve()
    if not root.is_dir():
        print(f"路径不存在: {root}", file=sys.stderr)
        return 2

    own = root.name
    bad: list[str] = []
    scanned = 0
    for path in iter_py(root):
        scanned += 1
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError as exc:
            bad.append(f"{path}: 语法错误 {exc}")
            continue
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                head = name.split(".")[0]
                if head.startswith("astrbot_plugin_") and head != own:
                    bad.append(f"{path}:{node.lineno}: 跨插件导入 {name}")

    print(f"扫描 {scanned} 个文件（插件 {own}）")
    if bad:
        for line in bad:
            print("  ✗", line)
        return 1
    print("✓ 无跨插件导入")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
