#!/usr/bin/env python3
"""版本一致 + 审计行门禁（fail-closed：看不懂一律不给过）。

口径（三处必须一致）：
  - metadata.yaml 的 `version:`
  - main.py 的 `VERSION`——支持两种写法：
        VERSION = "0.1.0"                 # 字面量
        VERSION = __version__             # 间接引用（本仓库实际写法）
    间接引用只解析到「模块级、字面量赋值」为止；链条里任何一环看不懂就红。
  - CHANGELOG.md 最新版本段

另外：
  - 最新版本段必须有 `> 审计：… · <结论>` 行；
  - 结论里出现「需先修」→ 红（正确行为，保留）；
  - 结论里既没有「可发布」也没有「需先修」→ 红（不看懂的结论不算通过）；
  - 版本号必须形如 X.Y.Z，main.py 内部 VERSION 与 __version__ 不得互相矛盾。

用法：python tools/check_version.py .
退出码：0 = 一致；1 = 不一致/无法解析（含 fail-closed）；2 = 用法错误。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

#: 版本段标题。日期是**必填**的：规范 §6.3 要求「手写日期前先看系统当前日期」，
#: 而旧正则只认版本号，`## [0.1.1] - 08/12/2026`、`## [0.1.1] - 2026-13-45`、
#: 甚至完全没有日期的 `## [0.1.1]` 全都能过（audit-gate 一般 7 实测三种都是 exit 0）。
VER_RE = re.compile(
    r"^##\s*\[?(?P<version>\d+\.\d+\.\d+)\]?(?:\s*-\s*(?P<date>\S+))?\s*$",
    re.MULTILINE,
)
#: 合法日期格式（ISO 8601 日期）
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")

#: 模块级赋值（行首无缩进）。注释在解析时单独剥掉。
ASSIGN_RE = re.compile(
    r"^(?P<name>VERSION|__version__)\s*(?::\s*[^=\n]+)?=\s*(?P<expr>.+?)\s*$", re.MULTILINE
)
#: 纯字符串字面量
LITERAL_RE = re.compile(r"""^(?P<q>["'])(?P<val>[^"']*)(?P=q)$""")
IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

#: 间接引用最多跟几跳（防止 A = B, B = C … 的死循环）
MAX_HOPS = 4


def _strip_comment(expr: str) -> str:
    """剥掉行尾注释；引号内的 # 不当作注释。"""
    quote = ""
    for i, ch in enumerate(expr):
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "#":
            return expr[:i].rstrip()
    return expr.strip()


def _module_assignments(text: str, name: str) -> list[tuple[int, str]]:
    """模块级 ``name = expr`` 的全部出现（行号, 已剥注释的 expr）。"""
    out: list[tuple[int, str]] = []
    for m in ASSIGN_RE.finditer(text):
        if m.group("name") != name:
            continue
        line = text.count("\n", 0, m.start()) + 1
        out.append((line, _strip_comment(m.group("expr"))))
    return out


def _resolve(text: str, name: str) -> tuple[str | None, str, str | None]:
    """解析模块级变量到字符串字面量。

    返回 (值, 来源说明, 问题)。解析不出来时值为 None、问题非空。
    """
    seen: list[str] = []
    cur = name
    for _ in range(MAX_HOPS):
        assigns = _module_assignments(text, cur)
        if not assigns:
            return None, "", f"main.py 里有 `{seen[-1] if seen else name}` 的引用，但找不到 `{cur} = \"x.y.z\"` 这一行"
        if len({expr for _, expr in assigns}) > 1:
            lines = ", ".join(str(l) for l, _ in assigns)
            return None, "", f"main.py 里 `{cur}` 被赋值多次且取值不同（第 {lines} 行），无法确定版本"
        line, expr = assigns[0]
        lit = LITERAL_RE.match(expr)
        if lit:
            value = lit.group("val")
            if seen:
                chain = " → ".join(seen) + f' → {cur} = "{value}"'
                note = f"{chain}（第 {line} 行）"
            else:
                note = f'{cur} = "{value}"（第 {line} 行，字面量）'
            return value, note, None
        if IDENT_RE.match(expr):
            seen.append(f"{cur} = {expr}")
            cur = expr
            continue
        return None, "", f"main.py 第 {line} 行 `{cur} = {expr}` 的形态无法静态解析（既不是字面量也不是变量名）"
    return None, "", f"main.py 里 `{name}` 的间接引用超过 {MAX_HOPS} 跳（{' → '.join(seen)}），拒绝猜测"


def read_meta_version(root: Path) -> tuple[str | None, str | None]:
    """返回 (版本, 问题)。"""
    path = root / "metadata.yaml"
    if not path.exists():
        return None, "metadata.yaml 不存在"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, f"metadata.yaml 读不了：{exc}"
    for line in text.splitlines():
        m = re.match(r"^version:\s*(\S+)\s*$", line)
        if m:
            value = m.group(1).strip("\"'")
            if not SEMVER_RE.match(value):
                return None, f"metadata.yaml 的 version 格式非法：{value!r}（要求 X.Y.Z）"
            return value, None
    return None, "metadata.yaml 里找不到 version"


def read_main_version(root: Path) -> tuple[str | None, str | None, str | None]:
    """返回 (版本, 来源说明, 问题)。"""
    path = root / "main.py"
    if not path.exists():
        return None, None, "main.py 不存在"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, None, f"main.py 读不了：{exc}"

    has_version = bool(_module_assignments(text, "VERSION"))
    has_dunder = bool(_module_assignments(text, "__version__"))

    if has_version:
        value, note, problem = _resolve(text, "VERSION")
        if problem:
            return None, None, problem
    elif has_dunder:
        # 回落：没有 VERSION 时按 __version__ 解析（要求里明确允许的第二种口径）
        value, note, problem = _resolve(text, "__version__")
        if problem:
            return None, None, problem
        note = f"main.py 没有 VERSION，回落 {note}"
    else:
        return None, None, "main.py 里找不到 VERSION（也没有 __version__ 字面量声明）"

    # main.py 内部两处声明不得互相矛盾（fail-closed：有矛盾就不猜哪个对）
    literals = []
    for name in ("VERSION", "__version__"):
        v, n, p = _resolve(text, name)
        if v:
            literals.append((name, v, n))
    distinct = {v for _, v, _ in literals}
    if len(distinct) > 1:
        detail = "；".join(f"{name} = {v}" for name, v, _ in literals)
        return None, None, f"main.py 内部版本号不一致：{detail}"

    if not SEMVER_RE.match(value):
        return None, None, f"main.py 解析到的版本号格式非法：{value!r}（要求 X.Y.Z）"
    return value, note, None


def read_changelog(root: Path) -> tuple[str | None, str, str | None]:
    """返回 (版本, 该版本段正文, 问题)。"""
    path = root / "CHANGELOG.md"
    if not path.exists():
        return None, "", "CHANGELOG.md 不存在"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return None, "", f"CHANGELOG.md 读不了：{exc}"
    m = VER_RE.search(text)
    if not m:
        return None, "", "CHANGELOG.md 里找不到形如 `## [X.Y.Z] - YYYY-MM-DD` 的版本段"
    version = m.group("version")
    date_raw = (m.group("date") or "").strip()
    rest = text[m.end():]
    nxt = VER_RE.search(rest)
    section = rest[: nxt.start()] if nxt else rest

    # 日期必须存在、格式合法、且不是未来日期（fail-closed，看不懂就红）
    if not date_raw:
        return version, section, (
            "CHANGELOG.md 最新版本段没有日期：要求 `## [X.Y.Z] - YYYY-MM-DD`"
        )
    if not DATE_RE.match(date_raw):
        return version, section, (
            f"CHANGELOG.md 最新版本段日期格式非法：{date_raw!r}（要求 YYYY-MM-DD）"
        )
    try:
        import datetime as _dt

        segment_date = _dt.date.fromisoformat(date_raw)
    except ValueError:
        return version, section, (
            f"CHANGELOG.md 最新版本段日期不是真实日期：{date_raw!r}"
        )
    today = _dt.date.today()
    if segment_date > today:
        return version, section, (
            f"CHANGELOG.md 最新版本段日期 {date_raw} 晚于今天 {today.isoformat()}"
        )
    return version, section, None


def read_prev_auditor(root: Path) -> str | None:
    """上一版本段的审计者名（没有上一段 / 上一段没有审计行 → None）。

    用来拦「把上一轮的 `audit-4 · 可发布` 原样抄进新版本段」这种自盖章做法。
    """
    path = root / "CHANGELOG.md"
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    matches = list(VER_RE.finditer(text))
    if len(matches) < 2:
        return None
    # 第二个版本段 = 上一版
    rest = text[matches[1].end():]
    nxt = VER_RE.search(rest)
    section = rest[: nxt.start()] if nxt else rest
    found = None
    for line in section.splitlines():
        m = re.match(r"^>\s*审计[:：]\s*(?P<name>[^·\n]+)", line)
        if m:
            found = m.group("name").strip()
    return found


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("用法: check_version.py <插件根目录>", file=sys.stderr)
        return 2
    root = Path(argv[1]).resolve()

    problems: list[str] = []
    meta, meta_problem = read_meta_version(root)
    main_ver, main_note, main_problem = read_main_version(root)
    cl_ver, cl_section, cl_problem = read_changelog(root)
    prev_auditor = read_prev_auditor(root)
    for p in (meta_problem, main_problem, cl_problem):
        if p:
            problems.append(p)

    print(f"metadata.yaml : {meta}")
    print(f"main.py       : {main_ver}" + (f"（{main_note}）" if main_note else ""))
    print(f"CHANGELOG.md  : {cl_ver}")

    values = {v for v in (meta, main_ver, cl_ver) if v}
    if len(values) > 1:
        problems.append(f"版本不一致：{sorted(values)}")

    if cl_section:
        # 审计行可能折行：把从 "> 审计：" 起、连续的 ">" 引用行拼成一段再判结论。
        # 只吃首行会让「结论写在续行」被误报成「看不懂」——第二轮复审踩过这个坑。
        lines = cl_section.splitlines()
        # 取**最后**一个审计段：把新结论追加在旧结论后面是最自然的写法，
        # 取第一个会让「旧的可发布」把「新的需先修」盖住（假绿）。
        starts = [
            idx for idx, line in enumerate(lines) if re.match(r"^>\s*审计[:：]", line)
        ]
        start = starts[-1] if starts else None
        # 但「取最后一个」本身是自盖章通道：先写一段「需先修」，再追加一段
        # 「> 审计：自测 · 可发布」，最后一段就把红灯洗白了（audit-gate 严重 2
        # 实测 V8 场景 exit 0）。所以：**同一版本段内只允许一个审计段**。
        # 多段本身合法：第一轮审出「需先修」→ 修完 → 第二轮审出「可发布」是正常流程。
        # 该拦的是**最后一段复用前面出现过的审计者名**——那是把上一轮结论抄过来
        # 给新改动背书（规范 §7.2-4），而不是又审了一轮。
        if len(starts) > 1:
            seen_names = []
            for idx in starts[:-1]:
                m = re.match(r"^>\s*审计[:：]\s*([^·\n]+)", lines[idx])
                if m:
                    seen_names.append(m.group(1).strip())
            last_name = None
            m = re.match(r"^>\s*审计[:：]\s*([^·\n]+)", lines[starts[-1]])
            if m:
                last_name = m.group(1).strip()
            if last_name and last_name in seen_names:
                problems.append(
                    f"CHANGELOG 当前版本段最后一段审计的审计者名「{last_name}」"
                    "与前面某一段相同：追加同名结论等于自盖章，修完必须派新审计"
                    "（或明确写成「自测 + 变异检验（未独立审计）」）"
                )
        if start is None:
            problems.append("CHANGELOG 当前版本段缺少审计行（> 审计：<审计者> · 可发布）")
        else:
            block = [lines[start]]
            for line in lines[start + 1:]:
                if not line.lstrip().startswith(">"):
                    break
                block.append(line)
            conclusion = " ".join(
                re.sub(r"^>\s*", "", item).strip() for item in block
            ).strip()
            conclusion = re.sub(r"^审计[:：]\s*", "", conclusion).strip()
            tokens_raw = [item.strip() for item in conclusion.split("·") if item.strip()]
            # 只解析结论词元：把「·」按出现顺序切成词元，取**第一个**以「可发布」
            # 或「需先修」开头的词元。不能用 rsplit("·", 1) 取最后一段——结论的
            # 括号补充说明里常再出现「·」（例如
            # 「可发布（4 项严重 · 4 项一般均真修复）」），按最后一个「·」切会把
            # 「可发布」切到上一段，判成「看不懂」→ 假红（audit-4 实测三种真实写法）。
            # 取**最后一个**符合条件的词元，而不是第一个：
            #   「需先修项已全部修复 · 可发布」→ 结论是可发布（取第一个会假红）
            #   「可发布（3 项）· 需先修（2 项未修）」→ 结论是需先修（取第一个会假绿）
            # 两种写法都是真实会出现的，只看第一个必然一边判错。
            # 审计者名必须写、且不得复用上一版的：`> 审计：audit-4 · 可发布`
            # 这种「把上一轮结论抄进新版本段」的做法（audit-gate 严重 2 V4）
            # 门禁原本完全看不见，等于用旧结论给新改动背书（规范 §7.2-4）。
            name_part = tokens_raw[0] if tokens_raw else ""
            if not name_part:
                problems.append(
                    "CHANGELOG 当前版本段审计行缺少审计者名："
                    "要求 `> 审计：<本轮审计者> · <结论>`"
                )
            tokens = [item.strip() for item in conclusion.split("·")]
            candidates = [
                t for t in tokens if t.startswith("可发布") or t.startswith("需先修")
            ]
            verdict = candidates[-1] if candidates else None
            # 同一段里「需先修」和「可发布」并存 = 自盖章，不再靠「取最后一个」
            # 猜哪个是结论（audit-gate 严重 2 实测 V4/V7 两种写法都 exit 0）。
            #
            # 但「需先修项已全部修复 · 可发布」是**合法**写法：审计者说的是
            # 「要修的都修完了，所以可发布」。判据是这个词元有没有带「已完成」标记
            # ——带了就是过程叙述，不带才是并列的两个结论。
            _DONE = ("已修复", "已全部修复", "已闭环", "均已修", "已处理", "已修")
            has_bad = any(
                item.startswith("需先修") and not any(k in item for k in _DONE)
                for item in candidates
            )
            has_ok = any(item.startswith("可发布") for item in candidates)
            if has_bad and has_ok:
                problems.append(
                    "CHANGELOG 当前版本段审计结论自相矛盾：同时出现「需先修」与"
                    f"「可发布」——{conclusion}"
                )
                verdict = "__conflict__"
            # 审计者名复用上一版本段的同名 → 红（规范 §7.2-4 的判据：
            # 名字必须是**针对这批改动**派出去的）。
            if name_part and prev_auditor is not None and name_part == prev_auditor:
                problems.append(
                    f"CHANGELOG 当前版本段的审计者名「{name_part}」与上一版本段相同："
                    "复用旧结论不能给新改动背书；要么派新审计，要么写成"
                    "「自测 + 变异检验（未独立审计）」"
                )
            if verdict == "__conflict__":
                pass  # 已在上面记过问题
            elif verdict is not None and verdict.startswith("需先修"):
                problems.append(f"CHANGELOG 当前版本审计结论为「需先修」：{conclusion}")
            elif verdict is None:
                problems.append(
                    "CHANGELOG 当前版本审计结论看不懂（结论词元须以「可发布」或「需先修」开头）；"
                    f"已取最后一个审计段（{len(block)} 行），按「·」切成 {len(tokens)} 个词元，"
                    f"其中没有一个以这两个词开头：{tokens}"
                )

    if problems:
        for p in problems:
            print("  ✗", p)
        return 1
    print(f"✓ 实际解析到的版本：{next(iter(values))}（metadata.yaml / main.py / CHANGELOG.md 三处一致）")
    print("✓ 审计行存在且结论为「可发布」")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
