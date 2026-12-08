#!/usr/bin/env python3
"""发布前检查：代码与 tag 必须都已经在远端。

部署 ≠ 发布。只部署不推送，远端仓库会停在旧版本：回滚没有依据、
别人 clone 拿到旧代码、tag 也不在远端。
（真实事故：1.11.1 / 1.12.0 / 1.12.1 三个版本连续积压未推）

用法：
    python tools/check_pushed.py [--remote origin] [--branch master] [--path <repo>]

退出码（fail-closed：看不懂的情况一律不给过）：
    0 = 已推送（提交与 HEAD 上的 tag 都在远端）
    1 = 有未推送的提交或 tag（不许打包上线）
    2 = 无法判断（非 git 仓库 / 没有 git / HEAD 分离 / 找不到远端分支）
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path


def _git(*args: str, cwd: Path) -> tuple:
    """返回 (code, stdout, stderr)。git 不存在时抛 FileNotFoundError，由调用方兜住。"""
    proc = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True)
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def _remote_tags(remote: str, cwd: Path) -> set | None:
    """远端 tag 名集合；**问不到远端时返回 None**（不是空 set）。

    返回空 set 会让「远端不可达 + HEAD 上本来就没有 tag」判成绿灯——
    两个空集合相等，看起来一切正常（audit-gate 一般 8 场景 H 实测 exit 0）。
    """
    code, out, err = _git("ls-remote", "--tags", remote, cwd=cwd)
    if code != 0:
        print(f"[check_pushed] 问不到远端 tag（{remote}）：{err}")
        return None
    names = set()
    for line in out.splitlines():
        ref = line.split("\t")[-1].strip()
        if not ref.startswith("refs/tags/"):
            continue
        name = ref[len("refs/tags/"):]
        names.add(name[:-3] if name.endswith("^{}") else name)
    return names


def _metadata_version(root: Path) -> str | None:
    """metadata.yaml 的 version（读不出来返回 None，不做猜测）。"""
    path = root / "metadata.yaml"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    for line in text.splitlines():
        if line.strip().startswith("version:"):
            value = line.split(":", 1)[1].strip().strip("\"'")
            return value or None
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="检查本地提交与 tag 是否都已推送到远端")
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--branch", default="")
    parser.add_argument("--path", default="")
    args = parser.parse_args()

    root = Path(args.path).resolve() if args.path else Path(__file__).resolve().parent.parent

    try:
        code, _, err = _git("rev-parse", "--is-inside-work-tree", cwd=root)
    except (FileNotFoundError, OSError) as exc:
        print(f"[check_pushed] 环境问题：无法执行 git（{exc}），不能判断是否已推送")
        return 2

    if code != 0:
        print(f"[check_pushed] 不是 git 仓库：{root} {err}")
        return 2

    branch = args.branch
    if not branch:
        code, out, _ = _git("rev-parse", "--abbrev-ref", "HEAD", cwd=root)
        branch = out if code == 0 else ""
    if not branch:
        print("[check_pushed] 无法确定当前分支，请用 --branch 指定")
        return 2
    if branch == "HEAD":
        # 分离 HEAD 时 rev-parse 返回字面量 HEAD；照此拼成 origin/HEAD 会拿被 detach
        # 的提交去比远端，出现「可以发布」的假绿（审计 P1）。
        print("[check_pushed] HEAD 处于分离状态，无法判断该与哪个远端分支比对，拒绝放行")
        return 2

    # 先 fetch：本地 origin/master 过期时，远端已被别人推进也照样报绿
    # （audit-gate 一般 8 场景 F 实测 exit 0）。fetch 失败视为「判断不了」。
    code, _, ferr = _git("fetch", "--quiet", args.remote, cwd=root)
    if code != 0:
        print(f"[check_pushed] 无法 fetch {args.remote}（{ferr}），远端状态不可信，拒绝放行")
        return 2

    upstream = f"{args.remote}/{branch}"
    code, _, err = _git("rev-parse", "--verify", upstream, cwd=root)
    if code != 0:
        print(f"[check_pushed] 找不到远端分支 {upstream}（先 fetch，或确认 remote/分支名）：{err}")
        return 2

    code, out, _ = _git("rev-list", "--count", f"{upstream}..HEAD", cwd=root)
    if code != 0:
        print("[check_pushed] 统计未推送提交失败")
        return 2
    ahead = int(out or "0")

    _, local_tags, _ = _git("tag", "--points-at", "HEAD", cwd=root)
    local_tag_list = [t for t in local_tags.splitlines() if t.strip()]
    pushed_tags = _remote_tags(args.remote, root)
    if pushed_tags is None:
        return 2
    missing_tags = [t for t in local_tag_list if t not in pushed_tags]

    # 只查 `--points-at HEAD` 有个洞：**当前版本的 tag 根本不存在**时它也报「可以发布」。
    # 仓库曾长期停在这个状态——metadata 是 0.1.1，v0.1.1 却指向旧提交 dccfe1c，
    # HEAD 上没有任何 tag，门禁照样 exit 0（audit-gate 严重 1 实测）。
    # 正确判据是：metadata.yaml 的版本必须已经落地成 `v<version>` tag，且指向 HEAD
    # （旧版本的 tag 指向旧提交是**正常**的，不在检查范围内）。
    # 环境变量 CHECK_PUSHED_LAZY_TAG=1 可用于「还没打 tag 的中间开发态」，正式发布必须去掉。
    version = _metadata_version(root)
    version_tag = f"v{version}" if version else None
    if version_tag and not os.environ.get("CHECK_PUSHED_LAZY_TAG"):
        if version_tag not in local_tag_list:
            print(
                f"[check_pushed] 拒绝发布：metadata.yaml 的版本是 {version}，"
                f"但 HEAD 上没有 {version_tag} 这个 tag。"
                f"版本没落地成 tag = 回滚没有锚点（打 tag 后再发布）"
            )
            return 1

    if ahead == 0 and not missing_tags:
        print(f"[check_pushed] OK：{branch} 与 {upstream} 一致，HEAD 上的 tag 也都在远端，可以发布")
        return 0

    if ahead:
        print(f"[check_pushed] 拒绝发布：还有 {ahead} 个提交没推到 {upstream}")
        _, log, _ = _git("log", "--oneline", f"{upstream}..HEAD", cwd=root)
        for line in log.splitlines()[:10]:
            print("  -", line)
        if ahead > 10:
            print(f"  …另有 {ahead - 10} 条")

    if missing_tags:
        print(f"[check_pushed] 拒绝发布：HEAD 上的 tag 不在 {args.remote}：{' '.join(missing_tags)}")

    print(f"  修法：git push {args.remote} {branch} --tags")
    return 1


if __name__ == "__main__":
    sys.exit(main())
