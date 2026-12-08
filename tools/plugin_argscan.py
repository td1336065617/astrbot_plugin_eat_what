#!/usr/bin/env python3
"""插件「调用点 ↔ 定义」一致性扫描（2026-09-27 事故教训的自动化防线）。

背景：当天两次线上事故都源于调用点与定义不一致——
  1) next_poll_delay_minutes 是模块级函数，却写成 self.settlement.next_poll_delay_minutes(...)
     → AttributeError，tick 每 30 秒崩一次，持续 9 小时（469 次）；
  2) _pillow_settlement 的位置参数顺序与 _render 的调用契约不一致（输出路径永远在最后）
     → 渲染静默失败，赛果卡全变纯文字且没有任何错误日志。

本脚本覆盖 (1) 这类「名字/参数个数对不上」；
(2) 这类「顺序错位」必须靠契约用例覆盖（见 docs/开发规范.md §5）。

判定规则（避免假阳性）：
  - 被调方有 *args / **kwargs → 放行；
  - 调用点含 *x / **y 解包 → 视为「无法静态判定」，单独计数、不算问题；
  - 关键字实参若命中位置参数名，计入「已提供参数」；
  - getattr(obj, "name") 动态取到的名字 → 自动加入忽略集；
  - staticmethod 经属性调用时不额外计 self。

用法：
    python3 tools/plugin_argscan.py --plugin acmer_qq_group_bot
    python3 tools/plugin_argscan.py --plugin X --ignore read,tags
退出码：0 = 无可疑点；1 = 存在需人工判定的可疑点；2 = 用法/路径错误。
"""
from __future__ import annotations

import argparse
import ast
import pathlib
import sys

DEFAULT_IGNORE = {"read", "configure", "get", "set", "update", "send", "close", "write"}
#: 由框架基类提供（不在插件内定义）的方法名白名单，避免误报
# AstrBot 的 Star 基类混入 PluginKVStoreMixin（put/get/delete 三个方法齐全，
# 见 astrbot/core/star/base.py: class Star(CommandParserMixin, PluginKVStoreMixin)）
BASE_ALLOW = {"get_kv_data", "put_kv_data", "delete_kv_data"}


def _iter_defs(node, *, in_class=False):
    """产出 (函数节点, 是否定义在类体内)：类内定义（含 staticmethod/classmethod）都算方法。"""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.ClassDef):
            yield from _iter_defs(child, in_class=True)
        elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield child, in_class
            yield from _iter_defs(child, in_class=in_class)
        else:
            yield from _iter_defs(child, in_class=in_class)


def collect_defs(files):
    defs = {}
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node, in_class in _iter_defs(tree):
            if node.name.startswith("__"):
                continue
            args = node.args
            decorators = {d.id for d in node.decorator_list if isinstance(d, ast.Name)}
            pos = [a.arg for a in args.posonlyargs + args.args]
            defs.setdefault(node.name, []).append({
                "pos": pos,
                "kwonly": [a.arg for a in args.kwonlyargs],
                "required_pos": len(pos) - len(args.defaults),
                "required_kwonly": [
                    a.arg for a, d in zip(args.kwonlyargs, args.kw_defaults) if d is None
                ],
                "varargs": args.vararg is not None,
                "kwargs": args.kwarg is not None,
                "static": "staticmethod" in decorators,
                "in_class": in_class,
                "file": str(path),
                "line": node.lineno,
            })
    return defs


def collect_dynamic_names(files):
    """收集 getattr(obj, "name") 里的字符串名：这类调用无法静态判定，直接忽略。"""
    names = set()
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if isinstance(func, ast.Name) and func.id == "getattr" and len(node.args) >= 2:
                arg = node.args[1]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    names.add(arg.value)
    return names


def collect_self_attrs(files):
    """收集 `self.<name> = ...` 形式的实例属性名。

    没有这一步时，`self._clock = rng` 之后再 `self._clock()` 会被误报成
    「调用了 self 上不存在的方法」——属性可能是可调用对象（时钟、rng、回调），
    这属于扫描器的假阳性，会让人习惯性忽略这条本该致命的告警。
    """
    attrs = set()
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            targets = []
            if isinstance(node, ast.Assign):
                targets = node.targets
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
                targets = [node.target]
            for target in targets:
                if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
                    if target.value.id == "self":
                        attrs.add(target.attr)
    return attrs


def scan_undefined_self_calls(files, defs, base_allow, self_attrs=frozenset()):
    """规则：self.<name>(...) 但插件里从未定义过 name（且不在基类白名单里）。

    这类调用一定抛 AttributeError。2026-09-27 的测试推送故障正是它：
    build_test_text 调用了 1.11.0 就被移除的 build_weekly_boards_text，
    还被 try/except 吞成一条 warning，用户侧表现为「点了没反应」。
    """
    findings = []
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not isinstance(func, ast.Attribute):
                continue
            if not (isinstance(func.value, ast.Name) and func.value.id == "self"):
                continue
            name = func.attr
            if name in defs or name in base_allow or name in self_attrs:
                continue
            findings.append((str(path), node.lineno, name))
    return findings


def scan_module_as_method(files, defs):
    """针对性规则：self.<obj>.<name>(...) 而 name 只作为「模块级函数」存在。

    这正是 1.20.5 事故的形状：next_poll_delay_minutes 是模块级函数，
    却被写成 self.settlement.next_poll_delay_minutes(...) → AttributeError。
    """
    findings = []
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if not isinstance(func, ast.Attribute):
                continue
            inner = func.value
            if not (
                isinstance(inner, ast.Attribute)
                and isinstance(inner.value, ast.Name)
                and inner.value.id == "self"
            ):
                continue
            name = func.attr
            if name not in defs:
                continue
            # 只要该名字在任一类的类体内定义过（含 staticmethod/classmethod），
            # 就认为它是合法方法，不算"模块级函数被当方法调用"。
            has_method = any(d["in_class"] for d in defs[name])
            only_module = all(not d["in_class"] for d in defs[name])
            if only_module and not has_method:
                findings.append((str(path), node.lineno, name, [d["file"] + ":" + str(d["line"]) for d in defs[name]]))
    return findings


def scan(files, defs, ignore):
    issues = []
    skipped = 0
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if any(isinstance(a, ast.Starred) for a in node.args) or any(
                k.arg is None for k in node.keywords
            ):
                skipped += 1  # *args / **kwargs 解包：静态不可判定
                continue
            func = node.func
            is_attr = isinstance(func, ast.Attribute)
            name = func.attr if is_attr else (func.id if isinstance(func, ast.Name) else None)
            if not name or name in ignore or name not in defs:
                continue
            kws = {k.arg for k in node.keywords if k.arg}
            base = len(node.args)
            matched = False
            for d in defs[name]:
                allowed = set(d["pos"]) | set(d["kwonly"])
                if d["kwargs"]:
                    matched = True
                    break
                if kws - allowed:
                    continue
                if d["varargs"]:
                    matched = True
                    break
                kw_filled = len([k for k in kws if k in d["pos"]])
                for extra in ((0, 1) if is_attr else (0,)):
                    if d["static"] and extra:
                        continue
                    npos = base + extra
                    if npos > len(d["pos"]):
                        continue
                    if npos + kw_filled < d["required_pos"]:
                        continue
                    if set(d["required_kwonly"]) - kws:
                        continue
                    matched = True
                    break
                if matched:
                    break
            if not matched:
                issues.append((str(path), node.lineno, name, base, sorted(kws), defs[name]))
    return issues, skipped


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plugin", required=True, help="插件目录名（相对工作区根目录）")
    parser.add_argument("--root", default=".", help="工作区根目录（默认当前目录）")
    parser.add_argument("--ignore", default="", help="逗号分隔的函数名，跳过判定")
    parser.add_argument(
        "--base-allow",
        default="",
        help="框架基类提供的 self 方法名（逗号分隔），默认 get_kv_data,put_kv_data",
    )
    args = parser.parse_args()

    root = pathlib.Path(args.root)
    plugin_dir = root / args.plugin
    if not plugin_dir.is_dir():
        print(f"插件目录不存在：{plugin_dir}", file=sys.stderr)
        return 2
    files = [
        p for p in plugin_dir.rglob("*.py")
        if "__pycache__" not in str(p) and not str(p.relative_to(plugin_dir)).startswith("tests/")
    ]
    ignore = set(DEFAULT_IGNORE) | {x.strip() for x in args.ignore.split(",") if x.strip()}
    ignore |= collect_dynamic_names(files)
    defs = collect_defs(files)
    issues, skipped = scan(files, defs, ignore)
    module_as_method = scan_module_as_method(files, defs)
    base_allow = set(BASE_ALLOW) | {x.strip() for x in args.base_allow.split(",") if x.strip()}
    self_attrs = collect_self_attrs(files)
    undefined = scan_undefined_self_calls(files, defs, base_allow, self_attrs)

    print(f"扫描 {len(files)} 个文件 / {len(defs)} 个函数；无法静态判定 {skipped} 处（*args/**kwargs 解包）")
    for path, line, name in undefined:
        print(f"  ❌ 调用了 self 上不存在的方法（必然 AttributeError）：{path}:{line}  self.{name}(...)")
    for path, line, name, where in module_as_method:
        print(f"  ⚠ 疑似把模块级函数当方法调用：{path}:{line}  self.<obj>.{name}(...)")
        print(f"      该名字只作为模块级函数定义于：{where}")
    if module_as_method or undefined:
        issues = list(issues) + [("module-as-method", 0, "", 0, [], [])]
    for path, line, name, npos, kws, candidates in issues:
        print(f"  可疑：{path}:{line} 调用 {name}（位置 {npos}，关键字 {kws}）")
        for d in candidates[:2]:
            print(f"        定义 {d['file']}:{d['line']} pos={d['pos']} kwonly={d['kwonly']}")
    if issues:
        print("→ 需人工判定（同名函数可能造成假阳性；可用 --ignore 收敛）")
        return 1
    print("→ 未发现调用点/定义不一致")
    return 0


if __name__ == "__main__":
    sys.exit(main())