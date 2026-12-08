#!/usr/bin/env python3
"""用例数门禁：锁定基线，只许增加不许减少（fail-closed）。

为什么需要：``pytest -q`` 在 **0 收集** 时也是绿的（rootdir / 路径 / 文件名写错都会这样），
「482 passed」这种数字一旦没人核对，删掉一整片用例是看不出来的。本脚本把
用例数落成一个可 diff 的数字，并强制「本次收集数 ≥ 基线」。

用法：
    python tools/check_test_count.py [--path <插件根>] [--baseline <n>] [--update]

退出码：
    0 = 收集数 ≥ 基线
    1 = 收集数 < 基线（有用例被删/被吞），或用例收集失败
    2 = 环境问题（找不到 pytest / 解析不出数字）
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

BASELINE_FILE = "tests/.test-count-baseline.json"
COLLECT_RE = re.compile(r"(\d+)\s+tests?\s+collected")


def main() -> int:
    parser = argparse.ArgumentParser(description="用例数基线门禁")
    # 位置参数与 --path 等价：`check_test_count.py .` 与 `--path .` 都能用，
    # 这样它和 check_no_cross_plugin_imports.py / check_version.py 的调用风格一致，
    # 少一个「参数写法不同导致门禁整段跑不起来」的坑。
    parser.add_argument("root", nargs="?", default="", help="插件根目录（省略则用脚本上级目录）")
    parser.add_argument("--path", default="")
    parser.add_argument("--baseline", type=int, default=0, help="临时覆盖基线（调试用）")
    parser.add_argument("--update", action="store_true", help="把当前收集数写成新基线")
    args = parser.parse_args()

    target = args.path or args.root
    root = Path(target).resolve() if target else Path(__file__).resolve().parent.parent
    baseline_path = root / BASELINE_FILE

    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "tests", "--collect-only", "-q"],
        cwd=str(root), capture_output=True, text=True, timeout=600, check=False,
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    match = COLLECT_RE.search(output)
    if not match:
        print("[check_test_count] 无法从 pytest 输出里解析出收集数，拒绝放行")
        print(output[-2000:])
        return 2
    collected = int(match.group(1))

    if args.baseline:
        baseline = args.baseline
    elif baseline_path.is_file():
        try:
            baseline = int(json.loads(baseline_path.read_text(encoding="utf-8"))["tests"])
        except (OSError, ValueError, KeyError) as exc:
            print(f"[check_test_count] 基线文件读不了：{baseline_path}（{exc}），拒绝放行")
            return 2
    else:
        baseline = 0

    if args.update:
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(
            json.dumps({"tests": collected}, indent=2) + "\n", encoding="utf-8"
        )
        print(f"[check_test_count] 基线已更新为 {collected}：{BASELINE_FILE}")
        return 0

    if baseline <= 0:
        print(
            f"[check_test_count] 没有基线（收集到 {collected} 条）。"
            "首次使用请跑 --update 落基线。"
        )
        return 2

    if collected < baseline:
        print(
            f"[check_test_count] 拒绝：只收集到 {collected} 条用例，基线是 {baseline} 条。"
            "用例被删、被吞，或 pytest 收集路径出错（0 收集时 pytest 也是绿的）。"
        )
        return 1

    print(f"[check_test_count] OK：收集 {collected} 条 ≥ 基线 {baseline} 条")
    return 0


if __name__ == "__main__":
    sys.exit(main())
