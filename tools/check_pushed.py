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


#: 单次 git 调用的超时。没有超时的 fetch 在 DNS 被污染或线路抖动时会**永久挂住**，
#: 门禁看起来还在跑，其实早就该判红了（实测卡到 60s+ 无输出）。
_GIT_TIMEOUT = float(os.environ.get("CHECK_PUSHED_TIMEOUT", "45"))


def _git(*args: str, cwd: Path) -> tuple:
    """返回 (code, stdout, stderr)。git 不存在时抛 FileNotFoundError，由调用方兜住。

    所有调用都带超时并强制 HTTP/1.1：本机实测 HTTP/2 下 `git fetch` 会卡在
    TLS 握手上直到超时，改成 HTTP/1.1 立即通过。
    """
    try:
        proc = subprocess.run(
            ["git", "-c", "http.version=HTTP/1.1", *args],
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        return 124, "", f"git {args[0]} 超过 {_GIT_TIMEOUT:.0f}s 未返回（网络不可达）"
    return proc.returncode, proc.stdout.strip(), proc.stderr.strip()


def _gh_api(path: str) -> tuple:
    """用已鉴权的 gh CLI 查 GitHub API，返回 (code, stdout)。

    ``git fetch`` 在某些线路上会永久挂住（本机实测 90s 超时都没返回），
    但 push 能成功、``gh`` 也能通。所以 fetch 失败时用 gh 兜一层：
    拿得到远端真实 sha 就按它判断，拿不到才拒绝放行（fail-closed 不变）。
    """
    try:
        proc = subprocess.run(
            ["gh", "api", path, "--jq", ".object.sha // .sha"],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT,
        )
    except (FileNotFoundError, OSError, subprocess.TimeoutExpired):
        return 2, ""
    if proc.returncode != 0:
        return 2, ""
    return 0, proc.stdout.strip()


def _gh_remote_head(slug: str, branch: str) -> tuple:
    """返回 (code, 远端分支 sha)。slug 形如 owner/repo。"""
    return _gh_api(f"repos/{slug}/commits/{branch}")


def _gh_tag_sha(slug: str, tag: str) -> tuple:
    return _gh_api(f"repos/{slug}/git/ref/tags/{tag}")


def _tag_on_ancestor(tag: str, cwd: Path) -> str | None:
    """tag 指向的提交若是 HEAD 或其祖先，返回该 sha；否则返回 None。"""
    code, out, _ = _git("rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}", cwd=cwd)
    if code != 0 or not out:
        return None
    code, _, _ = _git("merge-base", "--is-ancestor", out, "HEAD", cwd=cwd)
    if code != 0:
        return None
    return out


def _release_whitelist(root: Path) -> list:
    """从 ``tools/release.sh`` 解析出随包发布的路径白名单。

    **不在这里另抄一份**：抄一份就会和 ``release.sh`` 漂，漂了之后这条判据就会
    误放行「改了 src/ 但 tag 落在旧提交」这种情况。解析不出来就返回空列表，
    调用方据此判红（fail-closed）。
    """
    script = root / "tools" / "release.sh"
    try:
        text = script.read_text(encoding="utf-8")
    except OSError:
        return []

    paths = []
    collecting = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("REQUIRED_PATHS=(") or line.startswith("OPTIONAL_PATHS=("):
            collecting = True
            # 同一行里就有内容的写法：REQUIRED_PATHS=(main.py)
            inner = line.split("(", 1)[1]
            if ")" in inner:
                paths.extend(x.strip() for x in inner.split(")")[0].split() if x.strip())
                collecting = False
            continue
        if collecting:
            if line.startswith(")"):
                collecting = False
                continue
            item = line.split("#", 1)[0].strip()
            if item:
                paths.append(item)
    return paths


def _paths_in_whitelist(changed: list, whitelist: list) -> list:
    """changed 里有哪些**会进产物**（落在随包白名单内）。目录项按前缀匹配。

    返回空列表 = 中间只改了文档/工具，产物与 tag 那版逐字节等价。
    """
    inside = []
    for path in changed:
        for allowed in whitelist:
            if path == allowed or path.startswith(allowed + "/"):
                inside.append(path)
                break
    return inside


def _remote_slug(remote: str, cwd: Path) -> str:
    """把 remote 的 URL 折成 owner/repo；认不出就返回空串。"""
    code, out, _ = _git("remote", "get-url", remote, cwd=cwd)
    if code != 0 or not out:
        return ""
    url = out.strip()
    if url.endswith(".git"):
        url = url[:-4]
    if url.startswith("git@github.com:"):
        return url[len("git@github.com:"):]
    marker = "github.com/"
    if marker in url:
        return url.split(marker, 1)[1]
    return ""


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
    # （audit-gate 一般 8 场景 F 实测 exit 0）。fetch 失败时用 gh API 兜底，
    # 两条都不通才判「判断不了」（仍然 fail-closed）。
    # upstream 必须在两个分支之前就定义：上一次发布时 git fetch 不通，走的是 gh API 兜底，
    # 末尾的 print 引用了只在 fetch 成功分支里赋值的 upstream → UnboundLocalError。
    upstream = f"{args.remote}/{branch}"
    code, _, ferr = _git("fetch", "--quiet", args.remote, cwd=root)

    head_sha = ""
    code_h, out_h, _ = _git("rev-parse", "HEAD", cwd=root)
    if code_h == 0:
        head_sha = out_h

    if code != 0:
        slug = _remote_slug(args.remote, root)
        gh_code, gh_sha = _gh_remote_head(slug, branch) if slug else (2, "")
        if gh_code != 0 or not gh_sha:
            print(
                f"[check_pushed] 无法 fetch {args.remote}（{ferr}），"
                "gh API 也没问到远端提交，远端状态不可信，拒绝放行"
            )
            return 2
        if head_sha and gh_sha != head_sha:
            print(
                f"[check_pushed] 远端 {slug}@{branch} 是 {gh_sha[:12]}，"
                f"本地 HEAD 是 {head_sha[:12]}：还有未推送的提交"
            )
            return 1
        print(f"[check_pushed] git fetch 不通，改用 gh API 核实：远端 {slug}@{branch} == HEAD")
        ahead = 0
    else:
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
            # tag 落在 HEAD 的祖先上也算数，**但中间改过的东西必须全在发布白名单外**。
            # 为什么放宽：发版提交之后补文档/工具（HANDOFF、tools/*.py）是常态，
            # 而这些根本不进产物，产物与 tag 逐字节等价，锚点没断。
            # 只按「必须在 HEAD 上」判，会把「打包发布 → 补交接文档」这种正常流程
            # 判成没发版，逼人挪 tag（挪已发布的 tag = 禁止）。
            # 但只要中间动过白名单内的路径（src/、main.py、pages/…），
            # 产物就不等于 tag 那版，必须红——这才是这条判据真正要守的东西。
            ancestor_tag = _tag_on_ancestor(version_tag, root)
            if ancestor_tag is None:
                print(
                    f"[check_pushed] 拒绝发布：metadata.yaml 的版本是 {version}，"
                    f"但 HEAD 及其祖先上都没有 {version_tag} 这个 tag。"
                    f"版本没落地成 tag = 回滚没有锚点（打 tag 后再发布）"
                )
                return 1

            code, changed, _ = _git("diff", "--name-only", f"{ancestor_tag}..HEAD", cwd=root)
            if code != 0:
                print(f"[check_pushed] 无法比对 {ancestor_tag}..HEAD 的改动，拒绝放行")
                return 2
            changed_list = [x for x in changed.splitlines() if x.strip()]
            whitelist = _release_whitelist(root)
            if not whitelist:
                print(
                    f"[check_pushed] 解析不出 tools/release.sh 的发布白名单，"
                    f"无法确认 {ancestor_tag} 之后只改了不发布的东西，拒绝放行"
                )
                return 2
            inside = _paths_in_whitelist(changed_list, whitelist)
            if inside:
                print(
                    f"[check_pushed] 拒绝发布：{version_tag} 指向 {ancestor_tag[:12]}，"
                    f"它之后还有会进产物的改动没被这个 tag 覆盖："
                )
                for path in inside[:10]:
                    print(f"  - {path}")
                if len(inside) > 10:
                    print(f"  …另有 {len(inside) - 10} 条")
                print("  修法：把这些改动提升版本号后重新发版（不得挪动已发布的 tag）")
                return 1
            print(
                f"[check_pushed] 提示：{version_tag} 指向 {ancestor_tag[:12]}，"
                f"之后 {len(changed_list)} 处改动全部不在产物内（文档/工具），"
                "产物与 tag 等价，视为锚点有效"
            )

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
