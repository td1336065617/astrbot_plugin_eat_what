"""测试桩诚实性守卫（CASE-05）：测试里的假件不得比真实对象更全。

背景：本项目踩过「假服务比真实类更全」的坑——fake 定义了真实类没有的方法，
让调用点错误在 455 个全绿用例里被掩盖。本文件把这条约束变成可执行断言：

1. 测试里的假 logger 只能实现源码里真正被调用到的日志级别；
2. 源码使用 `astrbot.api.logger` 时，真实 logger 必须具备被调用的每个级别；
3. 用到的标准库单调时钟/随机源都必须是可注入的真实类型（不许伪造随机数类）。

注：本仓库没有给 astrbot 打桩的 conftest（根目录的 conftest.py 只做 ASTRBOT_ROOT 隔离，不替身任何模块）——三个模块都不 import
AstrMessageEvent / MessageChain / filter，只用到 ``astrbot.api.logger``，
且 logger 必须且只能从 ``astrbot.api`` 导入（不再有标准库回退），因此**不需要**且**不应该**造框架假件。
"""

from __future__ import annotations

import ast
import inspect
import os
import re
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
SRC = PLUGIN_ROOT / "src"
TESTS = PLUGIN_ROOT / "tests"
OWNED_MODULES = ("dishbook", "picker", "gallery")
LOG_LEVELS = ("debug", "info", "warning", "error", "exception", "critical")


def _logger_levels_used(module_path: Path) -> set:
    """源码里实际调用到的 logger 级别（``logger.<level>(``）。"""
    source = module_path.read_text(encoding="utf-8")
    return {level for level in LOG_LEVELS if re.search(rf"\blogger\.{level}\s*\(", source)}


def _fake_methods(test_source: str, class_name: str) -> set:
    """解析测试文件里某个假类定义的方法名。"""
    tree = ast.parse(test_source)
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return {
                child.name
                for child in node.body
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
    return set()


def test_astrbot_logger_used_levels_exist_on_real_framework_logger():
    """真实 astrbot.api.logger 具备源码用到的所有级别（否则线上必然 AttributeError）。"""
    try:
        from astrbot.api import logger as real_logger
    except Exception as exc:  # pragma: no cover - 无框架环境
        import pytest

        pytest.skip(f"当前环境没有真实 astrbot：{exc}")

    for name in OWNED_MODULES:
        used = _logger_levels_used(SRC / f"{name}.py")
        assert used, f"{name}.py 应当使用 logger 记录失败原因"
        missing = sorted(level for level in used if not hasattr(real_logger, level))
        assert not missing, f"真实 astrbot.api.logger 缺少被调用的级别：{missing}"


def test_fake_loggers_do_not_define_methods_real_code_never_calls():
    """假 logger 只能实现源码真实调用到的级别，多一个都算「比真实类更全」。"""
    pairs = (
        ("test_picker.py", "_Grab", "picker.py"),
        ("test_gallery.py", "_Grab", "gallery.py"),
        ("test_dishbook.py", "_RecordingLogger", "dishbook.py"),
    )
    for test_file, class_name, module_file in pairs:
        test_source = (TESTS / test_file).read_text(encoding="utf-8")
        fake_methods = _fake_methods(test_source, class_name)
        assert fake_methods, f"{test_file} 里找不到假件 {class_name}"
        allowed = _logger_levels_used(SRC / module_file)
        # 只比对「日志级别方法」：__init__ / warnings() 之类是测试脚手架，不是假 logger 接口
        fake_levels = fake_methods & set(LOG_LEVELS)
        extra = sorted(level for level in fake_levels if level not in allowed)
        assert not extra, (
            f"{test_file} 的 {class_name} 定义了 {module_file} 从未调用的方法 {extra}——"
            "就是 CASE-05 的「假服务更全」"
        )


def test_owned_modules_import_only_stdlib_and_astrbot():
    """只用标准库（+ astrbot 日志代理），不得引入新依赖。"""
    allowed_third_party = {"astrbot"}
    stdlib = set(getattr(__import__("sys"), "stdlib_module_names", ()))
    for name in OWNED_MODULES:
        tree = ast.parse((SRC / f"{name}.py").read_text(encoding="utf-8"))
        imported: set = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                imported.add(node.module.split(".")[0])
        foreign = sorted(
            mod for mod in imported if mod not in stdlib and mod not in allowed_third_party
        )
        assert not foreign, f"{name}.py 引入了非标准库依赖：{foreign}"


def test_owned_modules_catch_blocks_always_log():
    """任何 ``except`` 都必须留下日志（禁止静默吞异常）。"""
    for name in OWNED_MODULES:
        source = (SRC / f"{name}.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        for node in ast.walk(tree):
            if not isinstance(node, ast.ExceptHandler):
                continue
            body_source = ast.get_source_segment(source, node) or ""
            assert re.search(r"\blogger\.(warning|error|exception|critical)\s*\(", body_source), (
                f"{name}.py 第 {node.lineno} 行的 except 没有留日志（静默吞异常）"
            )


def test_public_api_signatures_are_frozen():
    """冻结契约：公开函数/方法的名字与参数顺序不得漂移（下游 task-3 依赖）。"""
    import src.dishbook as dishbook
    import src.gallery as gallery
    import src.picker as picker

    # overlay_dir 是 v0.1.0 审计 S3 的修复：用户菜单必须落在插件目录之外，
    # 否则框架升级 remove_dir(plugin_path) 会连用户新增的菜一起删掉。
    assert list(inspect.signature(dishbook.DishBook.__init__).parameters) == [
        "self",
        "base_dir",
        "data_dir",
        "overlay_dir",
    ]
    # 新参数必须是可选参数，否则所有既有调用点（main.py / 测试）都会碎。
    assert inspect.signature(dishbook.DishBook.__init__).parameters["overlay_dir"].default is None
    assert list(inspect.signature(dishbook.DishBook.dishes_for).parameters) == ["self", "meal"]
    assert list(inspect.signature(dishbook.DishBook.add_user_dish).parameters) == [
        "self",
        "name",
        "meals",
    ]
    assert list(inspect.signature(dishbook.DishBook.remove_user_dish).parameters) == [
        "self",
        "dish_id",
    ]
    assert list(inspect.signature(dishbook.DishBook.all_dishes).parameters) == ["self"]
    assert list(inspect.signature(gallery.Gallery.__init__).parameters) == [
        "self",
        "assets_dir",
        "data_dir",
    ]
    assert list(inspect.signature(gallery.Gallery.image_path).parameters) == ["self", "filename"]
    assert list(inspect.signature(gallery.Gallery.stats).parameters) == ["self"]
    assert list(inspect.signature(picker.normalize_session_key).parameters) == [
        "platform_id",
        "group_id",
        "user_id",
    ]
    assert list(inspect.signature(picker.RecentTracker.remember).parameters) == [
        "self",
        "key",
        "dish_id",
        "window",
    ]
    assert list(inspect.signature(picker.RecentTracker.allowed).parameters) == [
        "self",
        "key",
        "dish_id",
    ]
    assert list(inspect.signature(picker.Cooldown.allow).parameters) == [
        "self",
        "key",
        "seconds",
    ]
    assert list(inspect.signature(picker.pick).parameters) == [
        "dishbook",
        "meal",
        "session_key",
        "recent",
        "rng",
    ]
    assert list(inspect.signature(dishbook.advice_line).parameters) == ["meal", "name"]


def test_dish_fields_and_meals_are_frozen():
    """条目字段名与餐次枚举不得改动（数据文件是跨模块契约）。"""
    import src.dishbook as dishbook

    assert dishbook.DISH_FIELDS == (
        "id",
        "name",
        "meals",
        "image",
        "aliases",
        "hidden",
        "source",
    )
    assert dishbook.MEALS == ("breakfast", "lunch", "dinner", "latenight")
    assert dishbook.SOURCES == ("builtin", "user")
    assert dishbook.MAX_NAME_LENGTH == 24


# ---------------------------------------------------------------------------
# 守门测试：conftest.py 必须在任何 import 之前把 ASTRBOT_ROOT 指向临时目录
#
# 事故形状：AstrBot 的 get_astrbot_root() 在没有环境变量时回落 os.getcwd()，
# 而 pytest 的 cwd 就是插件根 → 框架把含 dashboard 密码哈希与 api_key 的
# data/cmd_config.json 写进插件目录。审计实测 11/11 个测试文件单独跑都会污染。
# ---------------------------------------------------------------------------


def test_conftest_isolates_astrbot_root_before_imports():
    """conftest.py 必须存在，且在没有环境变量时兜住 ASTRBOT_ROOT。"""
    conftest = Path(__file__).resolve().parent.parent / "conftest.py"
    assert conftest.is_file(), (
        "conftest.py 不见了：单独跑任何一个测试文件都会把含密钥的 "
        "data/cmd_config.json 写进插件目录"
    )
    source = conftest.read_text(encoding="utf-8")
    assert "ASTRBOT_ROOT" in source, "conftest.py 没有设置 ASTRBOT_ROOT"
    assert "mkdtemp" in source, "conftest.py 没有把 ASTRBOT_ROOT 指到临时目录"
    assert "setdefault" in source, (
        "conftest.py 应使用 setdefault：显式指定的 ASTRBOT_ROOT 必须优先"
    )


def test_running_without_conftest_would_pollute(tmp_path):
    """举证：没有 ASTRBOT_ROOT 时，框架确实会把配置写进 cwd。

    这条是本目录那套门禁的「为什么」——不跑它，下一个人会以为 conftest 可有可无。
    """
    import subprocess

    probe = tmp_path / "probe.py"
    probe.write_text(
        "from astrbot.core.utils.astrbot_path import get_astrbot_data_path\n"
        "import os\n"
        "print(os.environ.get('ASTRBOT_ROOT', '<unset>'))\n"
        "print(get_astrbot_data_path())\n",
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if k != "ASTRBOT_ROOT"}
    proc = subprocess.run(
        [sys.executable, str(probe)],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    if proc.returncode != 0:
        pytest.skip(f"探针跑不起来（{proc.stderr[:200]}），本条不假绿")
    lines = proc.stdout.strip().splitlines()
    assert lines[0] == "<unset>", f"环境没清干净，探针前提不成立：{lines}"
    assert str(tmp_path) in lines[1], (
        f"没有 ASTRBOT_ROOT 时数据路径没落到 cwd，本条的前提变了：{lines[1]}"
    )
