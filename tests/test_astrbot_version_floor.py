"""metadata.yaml 的 ``astrbot_version`` 下限必须与实证结论一致。

背景（审计发现）：metadata.yaml 曾写 ``astrbot_version: ">=4.13.0"``，但这个下限
没有任何实证依据。2026-12-08 用 ``pip download --no-deps --only-binary :all:``
从 PyPI 拉下 27 个 ``astrbot`` wheel 逐个解包实测（拆包后查文件、查符号，不是推测）：

    版本     api/web.py  json_response  error_response  request  get_data_dir  register_web_api
    4.13.0   无          无             无              无       有            有
    4.13.1   无          无             无              无       有            有
    4.14.0   无          无             无              无       有            有
    4.16.0   无          无             无              无       有            有
    4.17.6   无          无             无              无       有            有
    4.18.0   无          无             无              无       有            有
    4.18.3   无          无             无              无       有            有
    4.19.2   无          无             无              无       有            有
    4.19.3   无          无             无              无       有            有
    4.19.4   无          无             无              无       有            有
    4.19.5   无          无             无              无       有            有
    4.20.0   无          无             无              无       有            有
    4.21.0   无          无             无              无       有            有
    4.22.0   无          无             无              无       有            有
    4.23.0   无          无             无              无       有            有
    4.24.0   无          无             无              无       有            有
    4.25.0   无          无             无              无       有            有
    4.25.1   无          无             无              无       有            有
    4.25.3   无          无             无              无       有            有
    4.25.6   无          无             无              无       有            有   ← 边界上方最后一个坏的
    4.26.0   有          有             有              有       有            有   ← 实证最低可用
    4.26.1   有          有             有              有       有            有
    4.26.2   有          有             有              有       有            有
    4.26.5   有          有             有              有       有            有
    4.26.8   有          有             有              有       有            有
    4.27.0   有          有             有              有       有            有
    4.30.3   有          有             有              有       有            有   ← 只做了文件级核对，见下

判别依据不是「文件里出现过这个词」而是符号级：

- ``src/web_api.py`` 第 31 行 ``from astrbot.api.web import error_response,
  json_response, request``——4.25.6 及更早的 wheel 里连 ``astrbot/api/web.py``
  这个文件都没有。实测把已解包的 4.25.6 挂到 ``PYTHONPATH`` 上：
  ``import src.web_api`` → ``ModuleNotFoundError: No module named 'astrbot.api.web'``；
  同理在该环境下跑全量用例，``tests/test_web_api.py`` 收集阶段即
  ``ModuleNotFoundError``（1 error，其余用例根本没开始跑）。
- ``src/dishbook.py`` 第 85 行用 ``StarTools.get_data_dir``（4.13.0 起一直有）；
- ``src/web_api.py`` 第 117 行用 ``self.plugin.context.register_web_api``
  （4.13.0 起一直有，落在 ``astrbot/core/star/context.py``）。

所以真正的下限是 **4.26.0**：api/web.py 那三个符号缺一个，插件 import 即失败。
metadata.yaml 因此声明 ``>=4.26.0``——正好是实证边界，不是往上猜的一档。

4.26.0 上的额外实证：把该 wheel 解包目录挂 ``PYTHONPATH`` 跑全量用例
（``ASTRBOT_ROOT`` 指向新建空目录）得到 **471 passed**；同一进程里
``import main``（插件入口）也成功，证明「装得上、跑得起来」而不只是「文件里有符号」。

4.30.3 的说明（诚实标注）：该版本只做了**文件级**核对——解包后确认
``astrbot/api/web.py`` 存在、``json_response``/``error_response``/``request``
三个符号在、``StarTools.get_data_dir`` 与 ``Context.register_web_api`` 在。
在 4.28.1 的 .venv 里直接 import 该目录会因缺少 ``opentelemetry`` 而失败，
那是**依赖没装**，不是符号缺失，故未计为反向证据。

本文件把结论锁成可执行断言：谁把下限改回 4.13.0（或任何 < 4.26.0 的值），
下面就有用例变红。反向实测见各用例 docstring。
"""

from __future__ import annotations

import importlib.metadata
import re
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
METADATA = PLUGIN_ROOT / "metadata.yaml"

#: 实证出来的最低可用版本（见模块 docstring 的检查表）。
PROVEN_MINIMUM = (4, 26, 0)
PROVEN_MINIMUM_STR = "4.26.0"


def _parse_version(text: str) -> tuple[int, int, int]:
    """把 ``4.26.0`` 解析成 ``(4, 26, 0)``；非 ``X.Y.Z`` 直接失败，不猜。"""
    match = re.fullmatch(r"\s*(\d+)\.(\d+)\.(\d+)\s*", text)
    assert match, f"版本号格式非法（要求 X.Y.Z）：{text!r}"
    return tuple(int(part) for part in match.groups())  # type: ignore[return-value]


def _declared_floor() -> tuple[int, int, int]:
    """读 metadata.yaml 的 ``astrbot_version``，取出下限版本。

    只认 ``">=X.Y.Z"`` 这一种写法：别的写法（空格、多余说明、区间）会在这里
    直接失败，避免「格式看不懂就默认放过」的假绿。
    """
    assert METADATA.exists(), f"metadata.yaml 不存在：{METADATA}"
    text = METADATA.read_text(encoding="utf-8")
    match = re.search(r"^astrbot_version:[ \t]*(.+)$", text, re.MULTILINE)
    assert match, "metadata.yaml 里找不到 astrbot_version"
    raw = match.group(1).strip().strip('"').strip("'")
    floor = re.fullmatch(r">=\s*(\d+\.\d+\.\d+)", raw)
    assert floor, f"astrbot_version 必须是 '>=X.Y.Z' 形式，实测是：{raw!r}"
    return _parse_version(floor.group(1))


def _installed_astrbot() -> tuple[int, int, int]:
    """读本机安装的 AstrBot 版本（importlib.metadata，不依赖 astrbot 是否可 import）。"""
    return _parse_version(importlib.metadata.version("astrbot"))


# ── 主锁：下限不得低于实证最低可用版本 ─────────────────────────────────────


def test_declared_astrbot_floor_is_not_below_proven_minimum():
    """metadata.yaml 的下限必须 >= 4.26.0。

    把 ``astrbot_version`` 改回 ``">=4.13.0"``（或 4.18/4.20/4.25 等任何
    < 4.26.0 的值）时，这条变红——那正是「装完 import 即失败」的版本区间。
    """
    floor = _declared_floor()
    assert floor >= PROVEN_MINIMUM, (
        f"astrbot_version 下限 {'.'.join(map(str, floor))} 低于实证最低可用版本 "
        f"{PROVEN_MINIMUM_STR}（4.25.6 及更早的 wheel 里没有 astrbot/api/web.py，"
        f"src/web_api.py 会 ModuleNotFoundError）"
    )


def test_declared_astrbot_floor_is_pinned_to_proven_version_not_arbitrary():
    """下限必须正好是实证版本 4.26.0，不能随手写成猜的数字。

    这条**故意**把下限钉死在实证版本上：不许只改 metadata 一行就宣布「抬高了下限」
    而不给出证据。真要把下限抬到 4.28 / 4.30，必须同步更新本文件的 PROVEN_MINIMUM
    与模块 docstring 的检查表——即补上对应版本的实测行。实测：把 metadata 改成
    ``">=4.30.0"`` 时，本条与本机版本闭环那条同时红（2 failed）。
    """
    assert _declared_floor() == PROVEN_MINIMUM, (
        f"astrbot_version 下限实测为 {'.'.join(map(str, _declared_floor()))}，"
        f"与实证结论 {PROVEN_MINIMUM_STR} 不一致；若确要抬高下限，请同步更新"
        f"本文件的 PROVEN_MINIMUM 与模块 docstring 的检查表"
    )


# ── 闭环：本机安装的 AstrBot 必须满足自己声明的下限 ───────────────────────


def test_installed_astrbot_satisfies_declared_floor():
    """本机（.venv）安装的 AstrBot 版本 >= metadata.yaml 声明的下限。

    下限一旦被抬到比实验环境更高的版本，这条就红：声明不许脱离实测环境。
    """
    installed = _installed_astrbot()
    floor = _declared_floor()
    assert installed >= floor, (
        f"本机 AstrBot {'.'.join(map(str, installed))} 不满足 metadata.yaml 声明的 "
        f">={'.'.join(map(str, floor))}"
    )


def test_installed_astrbot_is_within_proven_range():
    """本机安装的 AstrBot 必须落在已实测版本里（>= 4.26.0），否则结论过期。"""
    installed = _installed_astrbot()
    assert installed >= PROVEN_MINIMUM, (
        f"本机 AstrBot {'.'.join(map(str, installed))} 低于实证最低可用版本 "
        f"{PROVEN_MINIMUM_STR}"
    )


# ── 证据侧：下限依赖的符号在本机安装里真的存在 ─────────────────────────────
#
# 注意：这里**不做模块级 importorskip**。三条「下限/本机版本」硬锁在任何环境都
# 必须执行；只有依赖真实框架对象的那几条在没有 AstrBot 时才 skip，避免整文件
# 被一句 skip 掉、把「改回 4.13.0」的假绿也一起放过。


def _require_real_astrbot() -> None:
    """本机没有真实 AstrBot 时跳过（仅限「查符号」这类必须真框架的用例）。"""
    try:
        import astrbot  # noqa: F401
    except Exception as exc:  # pragma: no cover - 无框架环境
        pytest.skip(f"当前环境没有真实 astrbot：{exc}")


def test_installed_astrbot_api_web_exports_all_three_symbols():
    """``astrbot.api.web`` 必须导出插件用到的三个符号。

    这就是 4.13–4.25 装不上的原因，也是本下限唯一的硬依据。
    """
    _require_real_astrbot()
    from astrbot.api import web as real_web

    missing = [
        name
        for name in ("json_response", "error_response", "request")
        if not hasattr(real_web, name)
    ]
    joined = "、".join(missing)
    assert not missing, f"astrbot.api.web 缺少符号：{joined}"
    assert callable(real_web.json_response)
    assert callable(real_web.error_response)


def test_installed_astrbot_has_star_tools_get_data_dir():
    """``StarTools.get_data_dir`` 必须存在（``src/dishbook.py`` 依赖）。"""
    _require_real_astrbot()
    from astrbot.core.star.star_tools import StarTools

    assert callable(getattr(StarTools, "get_data_dir", None)), (
        "StarTools.get_data_dir 不存在：src/dishbook.py 第 85 行会 AttributeError"
    )


def test_installed_astrbot_has_register_web_api_on_context():
    """``Context.register_web_api`` 必须存在（``src/web_api.py`` 注册路由依赖）。"""
    _require_real_astrbot()
    from astrbot.core.star.context import Context

    assert callable(getattr(Context, "register_web_api", None)), (
        "Context.register_web_api 不存在：src/web_api.py 的 WebUI 路由全部注册不上"
    )


def test_plugin_modules_import_against_installed_astrbot():
    """真正的失败形态是「装完 import 即失败」，所以直接 import 插件模块。

    ``src/web_api.py`` 顶部就是 ``from astrbot.api.web import ...``——在
    4.13.0–4.25.6 上这一行直接 ``ModuleNotFoundError``。
    """
    _require_real_astrbot()
    import src.web_api  # noqa: F401  # 导入成功即为通过
    import src.dishbook  # noqa: F401
