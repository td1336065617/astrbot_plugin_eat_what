"""页面契约门禁：index.html 与 app.js 必须与 src/web_routes.py 的接口契约一致。

这份用例拦的是两类真实事故：
1. app.js 里出现 `#xxx` 选择器、HTML 里却没有这个 id —— 整段脚本在
   `document.getElementById(...).addEventListener` 处中断，页面白屏。
2. 前端按接口契约读字段，但读的层级/名字不对（例如多读一层 `.data`
   导致数字永远显示 0）。

另外用 tests/page_render_stub.js 在没有浏览器的环境里把 app.js 真跑一遍，
断言「缩略图确实是 thumb 接口返回的 data URI 塞进 img.src」这种运行时事实，
而不只是「文件里有这个字符串」。
"""

from __future__ import annotations

import json
import re
import shutil
import asyncio
import subprocess
import sys
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
PAGE_DIR = PLUGIN_ROOT / "pages" / "manage"
INDEX_HTML = PAGE_DIR / "index.html"
APP_JS = PAGE_DIR / "app.js"
STYLE_CSS = PAGE_DIR / "style.css"
STUB_JS = Path(__file__).resolve().parent / "page_render_stub.js"

sys.path.insert(0, str(PLUGIN_ROOT))
from src.web_routes import PAGE_ENTRY, ROUTES  # noqa: E402

#: 契约规定的 8 条 endpoint（含 task-4 补充的 thumb）
REQUIRED_ENDPOINTS = {
    "summary",
    "dishes",
    "settings",
    "dishes/add",
    "dishes/remove",
    "roll",
    "thumb",
}

#: 页面里 7 个设置项对应的字段名，前端必须原样使用
SETTINGS_FIELDS = (
    "enable_images",
    "cooldown_seconds",
    "avoid_repeat",
    "recent_window",
    "default_meal",
    "show_blurb",
    "menu_command",
)

#: app.js 里每种 endpoint 都被真正调用过（不是只出现在注释里）
ENDPOINT_CALL_RE = re.compile(r"""api(?:Get|Post)\(\s*["']([^"']+)["']""")


def strip_js_comments(source: str) -> str:
    """去掉 JS 的 // 与 /* */ 注释（保留字符串里的内容与换行）。

    门禁必须只看代码：app.js 顶部注释里写着「不许 localStorage / 不许
    ../../assets 相对路径」，如果不剥注释，这些自我说明会把门禁全部打红，
    于是有人就会去删注释而不是守规则。
    """
    out: list[str] = []
    i = 0
    n = len(source)
    quote: str | None = None
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if quote is not None:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(nxt)
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "/" and nxt == "/":
            while i < n and source[i] != "\n":
                i += 1
            continue
        if ch == "/" and nxt == "*":
            i += 2
            while i + 1 < n and not (source[i] == "*" and source[i + 1] == "/"):
                if source[i] == "\n":
                    out.append("\n")
                i += 1
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


@pytest.fixture(scope="module")
def app_code(app_js: str) -> str:
    """剥掉注释后的 app.js —— 所有静态门禁都对着它跑。"""
    code = strip_js_comments(app_js)
    assert len(code) > 1000, "剥注释后代码过短，剥注释函数可能把代码也吃掉了"
    return code


def test_comment_stripper_actually_strips(app_js: str, app_code: str):
    """自检：剥注释函数真的生效，否则下面所有门禁都变成空测。

    用合成片段自检（不依赖 app.js 当前写了什么注释），
    否则有人删掉某句注释就能让这条自检无声失效。
    """
    sample = (
        'var a = 1; // localStorage 在注释里\n'
        'var b = "// 字符串里的不算注释";\n'
        '/* alert(1) 也不该出现在代码里 */\n'
        "var c = 3;\n"
    )
    stripped = strip_js_comments(sample)
    assert "localStorage" not in stripped, "剥注释没生效"
    assert "alert(1)" not in stripped, "块注释没被剥掉"
    assert "// 字符串里的不算注释" in stripped, "剥注释误伤了字符串"
    assert "var c = 3;" in stripped, "剥注释把代码吃掉了"
    # 真实文件的兜底检查
    assert len(stripped) > 0
    assert "function" in app_code, "剥注释把 app.js 的代码吃掉了"
    assert "apiGet" in app_code, "剥注释把 app.js 的代码吃掉了"
    assert app_code.count("\n") > 100, "剥注释后行数异常，可能把代码整段吞掉"


def _read(path: Path) -> str:
    assert path.is_file(), f"缺少文件：{path}"
    return path.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def html_text() -> str:
    return _read(INDEX_HTML)


@pytest.fixture(scope="module")
def app_js() -> str:
    return _read(APP_JS)


@pytest.fixture(scope="module")
def style_css() -> str:
    return _read(STYLE_CSS)


# --------------------------------------------------------------- 静态契约


def test_page_entry_matches_routes_contract():
    """web_routes.PAGE_ENTRY 声明的入口必须真的存在（宿主按它找页面）。"""
    assert PAGE_ENTRY == "pages/manage/index.html"
    assert (PLUGIN_ROOT / PAGE_ENTRY).is_file()


def test_html_references_bridge_sdk(html_text: str):
    """页面必须引宿主的桥接脚本，否则 window.AstrBotPluginPage 不存在。"""
    assert '<script src="/api/plugin/page/bridge-sdk.js"></script>' in html_text


def test_html_has_no_absolute_resource_urls(html_text: str):
    """不允许硬编码 http(s):// 外链资源（iframe 沙箱里外链常常直接失败）。"""
    offenders = re.findall(
        r"""(?:src|href)\s*=\s*["']\s*(?:https?:)?//[^"']*""",
        html_text,
        flags=re.IGNORECASE,
    )
    assert offenders == [], f"index.html 里有外链资源：{offenders}"


def test_html_loads_local_app_js_and_css(html_text: str):
    """app.js / style.css 必须同目录相对引用（宿主会把相对路径改写成受管 URL）。"""
    assert re.search(r'<script\s+src="\./app\.js"></script>', html_text), "缺少 ./app.js"
    assert re.search(r'<link\s+rel="stylesheet"\s+href="\./style\.css">', html_text), "缺少 ./style.css"


def test_every_js_selector_id_exists_in_html(app_js: str, html_text: str):
    """app.js 里出现的每个 #id 都必须在 index.html 里真实存在。

    反例（真实事故）：漏一个控件，`byId('x').addEventListener` 直接抛
    TypeError，后面所有绑定都不执行，页面看起来「点了没反应」。
    """
    html_ids = set(re.findall(r"""\bid\s*=\s*["']([^"']+)["']""", html_text))
    # 只抓「貌似 CSS 选择器 / 字符串 id」的用法：#xxx 与 getElementById('xxx')
    selector_ids = set(re.findall(r"""["']#([A-Za-z][\w-]*)["']""", app_js))
    getter_ids = set(re.findall(r"""getElementById\(\s*["']([^"']+)["']""", app_js))
    # app.js 里 id 是经 byId(...) 间接传进去的，所以再抓一遍 byId('xxx')
    byid_ids = set(re.findall(r"""\bbyId\(\s*["']([^"']+)["']""", app_js))

    referenced = selector_ids | getter_ids | byid_ids
    assert referenced, "app.js 里没有解析到任何 id 引用，用例本身失效，先修解析"
    missing = sorted(referenced - html_ids)
    assert missing == [], f"app.js 引用了 HTML 里不存在的 id：{missing}"


def test_html_ids_are_unique(html_text: str):
    """重复 id 会让 getElementById 拿到错误节点，绑定到不存在的元素上。"""
    ids = re.findall(r"""\bid\s*=\s*["']([^"']+)["']""", html_text)
    duplicates = sorted({value for value in ids if ids.count(value) > 1})
    assert duplicates == [], f"index.html 里有重复 id：{duplicates}"


def test_app_js_uses_every_required_endpoint(app_js: str):
    """8 条 endpoint 必须都出现在 app.js 里。"""
    for endpoint in sorted(REQUIRED_ENDPOINTS):
        assert f'"{endpoint}"' in app_js or f"'{endpoint}'" in app_js, (
            f"app.js 没有用到 endpoint：{endpoint}"
        )


def test_app_js_actually_calls_every_required_endpoint(app_js: str):
    """更进一步：endpoint 必须是 apiGet/apiPost 的实参，而不是写在注释里。"""
    called = set(ENDPOINT_CALL_RE.findall(app_js))
    missing = sorted(REQUIRED_ENDPOINTS - called)
    assert missing == [], f"这些 endpoint 只出现却没被真正调用：{missing}"


def test_app_js_endpoint_set_covers_routes_module(app_js: str):
    """app.js 调用的 endpoint 必须是 src/web_routes.py 里注册过的子集（防拼错）。"""
    registered = {name for name, _method, _handler in ROUTES}
    called = set(ENDPOINT_CALL_RE.findall(app_js))
    unknown = sorted(called - registered)
    assert unknown == [], f"app.js 调用了后端没注册的 endpoint：{unknown}"


def test_page_contract_endpoint_set_is_superset_of_frozen_list(app_js: str):
    """任务要求：app.js 中出现的 endpoint 字符串集合 ⊇ 冻结的 8 条。"""
    called = set(ENDPOINT_CALL_RE.findall(app_js))
    frozen = {"summary", "dishes", "settings", "dishes/add", "dishes/remove", "roll", "thumb"}
    assert frozen.issubset(called), f"缺少 endpoint：{sorted(frozen - called)}"


def test_thumb_uses_bridge_params_not_relative_asset_path(app_code: str):
    """缩略图必须走 thumb 接口 / 桥接 params。

    宿主 astrbot/dashboard/services/plugin_page_service.py:564-580 用
    `target_path.relative_to(page_root)` 把页面资源强制限制在 pages/manage/ 内，
    跨目录的 ../../assets/foods/xxx.jpg 一律 404。所以这里断言：
      - 调了 apiGet('thumb', {f: ...})
      - 没有出现 ../../assets 这类跨目录相对路径
    """
    assert re.search(r"""apiGet\(\s*["']thumb["']\s*,\s*\{\s*f\s*:""", app_code), (
        "app.js 没有通过 apiGet('thumb', {f: ...}) 取缩略图"
    )
    assert "../../assets" not in app_code, "app.js 里出现了跨目录的 ../../assets 相对路径"
    assert "/assets/foods/" not in app_code, "app.js 里出现了宿主不托管的 /assets/foods/ 路径"
    assert "assets/foods" not in app_code, "代码里仍在用 assets/foods 路径取图"


def test_app_js_reads_data_uri_into_img_src(app_code: str):
    """thumb 返回的是 data URI，必须直接赋给 img.src（不再解码/再请求）。"""
    assert "data_url" in app_code, "app.js 没读 thumb 返回的 data_url 字段"
    assert re.search(r"\.src\s*=\s*src\b", app_code) or re.search(
        r"\.src\s*=\s*dataUrl\b", app_code
    ), "app.js 没有把 thumb 的 data URI 直接赋给 img.src"


def test_app_js_does_not_double_unwrap_bridge_payload(app_code: str):
    """桥接已经剥过一层，不许再写 `(await apiGet(...)).data` 这类两层读取。

    注意 `data_url` / `dataUrl` / `dataset` 不是「剥壳」，用词边界排除掉，
    否则这个断言会被缩略图字段名误伤（也就测不出真问题）。
    """
    assert ".data.data" not in app_code, "app.js 出现了 .data.data 双层读取"

    # 只允许两处 `.data`：unwrap() 里兜底剥壳、reasonOf() 里读 axios 的 error.response.data。
    # 其余任何 `.data` 都说明有人在渲染路径上又剥了一层。
    allowed_regions = ("unwrap", "reasonOf")
    remaining = app_code
    for name in allowed_regions:
        body = _function_body(remaining, name)
        assert body is not None, f"找不到 {name}()，剥壳/取错因逻辑被绕开或改名了"
        remaining = remaining.replace(body, "")

    stray = re.findall(r"\.data(?![\w$])", remaining)
    assert stray == [], (
        f"渲染路径上有 {len(stray)} 处多余的 `.data` 读取；桥接返回的已经是 data，"
        "再读一层就会永远显示 0"
    )


def _function_body(code: str, name: str) -> str | None:
    """粗粒度抓 `function <name>(...) { ... }` 的函数体（靠缩进收尾，够用）。"""
    start = re.search(rf"function {re.escape(name)}\(", code)
    if start is None:
        return None
    index = code.find("\n  }", start.end())
    if index < 0:
        return None
    return code[start.start(): index + 4]


def test_unwrap_gate_actually_catches_double_read():
    """反向验证：这条门禁必须能抓到「再多读一层」的写法（否则它是摆设）。"""
    bad = 'function unwrap(payload) { return payload; }\nvar r = apiGet("summary");\nvar n = r.data;'
    stripped = bad.replace(_function_body(bad, "unwrap") or "", "")
    assert re.findall(r"\.data(?![\w$])", stripped), "门禁抓不到 `r.data` 这种双层读取"


def test_app_js_uses_text_content_for_dish_names(app_code: str):
    """菜品名可能含 <>&，渲染必须用 textContent，不允许 innerHTML 拼接。"""
    assert "innerHTML" not in app_code, "app.js 使用了 innerHTML，有 XSS/标签泄漏风险"
    assert "textContent" in app_code, "app.js 没有用 textContent 渲染文本"


def test_app_js_has_loading_and_failure_states(app_js: str, html_text: str):
    """首屏必须有加载态与失败态，失败时展示后端中文原因。"""
    for token in ("showLoading", "showError", "bootBar", "bootError"):
        assert token in app_js, f"app.js 缺少 {token}"
    for element_id in ("bootBar", "bootError", "bootErrorText", "btnBootRetry"):
        assert f'id="{element_id}"' in html_text, f"index.html 缺少 {element_id}"


def test_app_js_never_uses_forbidden_sandbox_apis(app_code: str):
    """页面在 sandbox="allow-scripts allow-forms allow-downloads" 下运行：
    没有 localStorage/sessionStorage，也不允许 alert/confirm/prompt 弹窗。"""
    for forbidden in ("localStorage", "sessionStorage", "alert(", "confirm(", "prompt("):
        assert forbidden not in app_code, f"app.js 使用了沙箱里不可用的 {forbidden}"


def test_page_reads_settings_fields_verbatim(app_js: str):
    """7 个设置字段名必须与 _conf_schema.json 完全一致（拼错就是死键）。"""
    for field in SETTINGS_FIELDS:
        assert field in app_js, f"app.js 没有使用设置字段 {field}"


# --------------------------------------------------- 数字区间的单一真值源（recent_window）

#: 「页面自己又写死一份 recent_window 区间」的两种写法：
#:   1. 直接 `Math.min(20, ...)`；
#:   2. 老写法 `Math.max(1, rawWindow)`（把 1 也写死）。
RECENT_WINDOW_HARDCODE_RE = re.compile(r"Math\.min\(\s*20\b|Math\.max\(\s*1\s*,\s*rawWindow\b")


def _recent_window_hardcode_offences(code: str) -> list[str]:
    """返回 app.js 里「页面自建 recent_window 区间」的违规点（空列表=合格）。

    区间唯一来源是 index.html 里 ``#setRecentWindow`` 自己的 min/max 属性：
    后端常量 ``src/commands.py:RECENT_WINDOW_MIN/MAX`` 由
    ``tests/test_commands.py::test_recent_window_range_matches_schema_and_page``
    与 HTML 锁死，页面只读属性、不再复制数字。所以这里检查两件事：
      - 源码里没有写死的 20（或老写法里写死的 1）；
      - ``renderSettings()`` 自己不做数值收口，而是交给按 DOM 属性收口的
        ``clampToOwnRange(setRecentWindow, ...)``。
    """
    offences = list(RECENT_WINDOW_HARDCODE_RE.findall(code))
    body = _function_body(code, "renderSettings")
    if body is None:
        return ["找不到 renderSettings()（收口逻辑被绕开或改名了）"] + offences
    for pattern in ("Math.min(", "Math.max("):
        if pattern in body:
            offences.append(f"renderSettings() 里自己给范围收口：{pattern}")
    if "clampToOwnRange(setRecentWindow" not in body:
        offences.append("renderSettings() 没有按 #setRecentWindow 的 min/max 属性收口")
    return offences


def test_app_js_has_no_hardcoded_recent_window_range(app_code: str):
    """app.js 里不得再出现写死的 20（recent_window 上限）。

    真实事故背景：页面曾写 ``Math.min(20, Math.max(1, rawWindow))``，与
    ``src/commands.py`` 的 RECENT_WINDOW_MIN/MAX、``_conf_schema.json`` 的 hint、
    index.html 的 min/max、README 的「1–20」并列成第 5 份真值源。改后端常量时
    网页会静默显示旧上限（存得进去、页面显示被截断），用户看不出问题在哪。

    现在的替换方式：index.html 的 ``min``/``max`` 属性是唯一真值，app.js 用
    ``clampToOwnRange()`` 读元素自己的属性收口；属性缺失就不收口（如实显示），
    不再猜默认值。
    """
    offences = _recent_window_hardcode_offences(app_code)
    assert offences == [], f"app.js 还在自己维护 recent_window 区间：{offences}"


def test_recent_window_hardcode_gate_actually_catches():
    """反向验证：这条门禁必须能抓到把 20 写回去的写法（否则它是摆设）。"""
    bad = (
        "function renderSettings() {\n"
        "    var rawWindow = toCount(settingValue(\"recent_window\", DEFAULTS.recent_window));\n"
        "    setRecentWindow.value = String(Math.min(20, Math.max(1, rawWindow)));\n"
        "  }\n"
    )
    assert _recent_window_hardcode_offences(bad), "门禁抓不到 Math.min(20, ...) 这种写法"
    # 正常写法（读 DOM 属性）必须放行，避免门禁只会红不会绿
    good = (
        "function renderSettings() {\n"
        "    setRecentWindow.value = String(clampToOwnRange(setRecentWindow, rawWindow));\n"
        "  }\n"
    )
    assert _recent_window_hardcode_offences(good) == [], _recent_window_hardcode_offences(good)


def test_recent_window_range_attribute_is_the_only_page_truth(app_code: str, html_text: str):
    """HTML 的 min/max 是页面层唯一真值：app.js 必须读属性，不许抄数字。"""
    tag = re.search(r'<input[^>]*id="setRecentWindow"[^>]*>', html_text)
    assert tag is not None, "index.html 里没有 #setRecentWindow 这个 input"
    assert re.search(r'min="\d+"', tag.group(0)), f"#setRecentWindow 缺少 min 属性：{tag.group(0)}"
    assert re.search(r'max="\d+"', tag.group(0)), f"#setRecentWindow 缺少 max 属性：{tag.group(0)}"

    clamp_body = _function_body(app_code, "clampToOwnRange")
    assert clamp_body is not None, "找不到 clampToOwnRange()，范围收口逻辑被删了"
    assert re.search(r'numericAttr\(el,\s*"min"\)', clamp_body), "clampToOwnRange 没读元素的 min 属性"
    assert re.search(r'numericAttr\(el,\s*"max"\)', clamp_body), "clampToOwnRange 没读元素的 max 属性"
    attr_body = _function_body(app_code, "numericAttr")
    assert attr_body is not None, "找不到 numericAttr()，读属性这一步被删了"
    assert 'getAttribute(name)' in attr_body, "numericAttr 没有真的调 getAttribute"
    # 页面里不应出现任何 1/20 之类的区间字面量（区间只能来自 HTML）
    assert not re.search(r"\b1\s*,\s*20\b", app_code), "app.js 里出现了 1..20 的区间字面量"


# --------------------------------------------------- 弹窗文案（隐藏 / 移除语义）

def test_hide_modal_does_not_point_at_stale_plugin_data_path(app_code: str):
    """弹窗不许再把用户指向「部署目录的 data/dishes_overlay.json」。

    真实事故：overlay 落点已改为框架数据目录
    （``<AstrBot 数据目录>/plugin_data/astrbot_plugin_eat_what/dishes_overlay.json``，
    见 ``src/dishbook.py:resolve_overlay_dir``），插件目录内已不存在该文件。
    旧文案让用户去插件目录里找一个不存在的文件，永远找不到。

    约束：只允许写到「插件数据目录 / plugin_data / 插件名」这一级，
    不许写死绝对路径或主机路径（不同机器落点不同）。
    """
    assert "部署目录" not in app_code, "app.js 仍写着「部署目录」这种旧落点"
    assert "data/dishes_overlay.json" not in app_code, "app.js 仍指向插件目录内的 data/dishes_overlay.json"
    assert "plugin_data/astrbot_plugin_eat_what/" in app_code, (
        "app.js 没有给出通用的插件数据目录路径（plugin_data/astrbot_plugin_eat_what/）"
    )
    assert "dishes_overlay.json" in app_code
    # 不许出现主机绝对路径（/home/... /root/... /Users/... C:\...）
    assert not re.search(r"/home/|/root/|/Users/|[A-Za-z]:\\\\", app_code), "app.js 里写死了主机路径"


def test_hide_modal_text_matches_backend_semantics(app_code: str):
    """弹窗语义必须与后端一致：内置=隐藏且可恢复，用户添加=从列表移除。

    后端 ``src/web_api.py::_dishes_remove`` → ``DishBook.remove_user_dish``：
    用户项物理删除，内置项只置 ``hidden``，所以两者不能用同一句「隐藏」文案。
    """
    body = _function_body(app_code, "toggleDish")
    assert body is not None, "找不到 toggleDish()"
    # 按钮词按来源分开：用户项「移除」，内置项「隐藏」
    assert re.search(r'isUser\s*\?\s*"移除"\s*:\s*"隐藏"', body), (
        f"toggleDish 没有按来源区分「移除 / 隐藏」：{body[:400]}"
    )
    # 老文案：把用户项说成「隐藏后不再参与抽取」
    assert "隐藏后不再参与抽取" not in app_code, "用户菜品仍被描述成「隐藏」（实际是物理移除）"
    # 用户项：说明是移除且不能恢复
    assert "从列表里移除" in body, "用户菜品文案没有说明会从列表移除"
    assert "不能恢复" in body, "用户菜品文案没有说明移除后不能恢复"
    # 内置项：只能隐藏、可恢复
    assert "只能隐藏" in body, "内置菜品文案没有说明只能隐藏"
    assert "恢复" in body, "内置菜品文案没有说明可以恢复"



#: 后端 `_summary()` 真正返回的键（含嵌套）。audit-webui2 指出：光断言
#: 「app.js 里出现过 has_image 这个字符串」挡不住 `web_api.py` 把键名改成
#: `hasimage`——页面读 `data.has_image` 恒 undefined，渲染成「全部无图」，
#: 而子串断言照样绿。所以这里用**真 handler 的返回值**做集合比对。
SUMMARY_KEYS = {
    "version", "total", "visible", "by_meal", "gallery",
}
SUMMARY_GALLERY_KEYS = {"total", "available", "missing"}
DISH_ITEM_KEYS = {"id", "name", "meals", "image", "hidden", "source", "has_image"}
DISH_TOP_KEYS = {"items", "total", "page", "size"}


async def _real_summary_and_dishes(tmp_path: Path, monkeypatch=None) -> tuple:
    """用真 WebApi 跑一次 _summary / _dishes，拿到后端实际返回的键。

    ``_dishes`` 会读框架的 ``request`` ContextVar，在测试进程里取不到，
    所以把 ``src.web_api.request`` 换成一个只实现 ``query`` / ``json()`` 的假件。
    """
    from src.dishbook import DishBook
    from src.gallery import Gallery
    from src.web_api import WebApi

    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    (data / "dishes.json").write_text(
        json.dumps(
            {
                "version": 1,
                "items": [
                    {
                        "id": "hongshaorou",
                        "name": "红烧肉",
                        "meals": ["lunch"],
                        "image": "",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (data / "gallery.json").write_text(
        # gallery.json 的 items 是 **对象**（文件名 → 元数据），不是列表
        json.dumps({"version": 1, "items": {}}, ensure_ascii=False), encoding="utf-8"
    )

    book = DishBook(PLUGIN_ROOT, data)
    book.load()
    gallery = Gallery(PLUGIN_ROOT / "assets", data)
    gallery.load()

    # 类体里 `gallery = gallery` 会因为类作用域看不到同名外层变量而 NameError，
    # 用不同的名字绑进去（这里踩过一次，值得留注释）。
    _book, _gallery = book, gallery

    class _Plugin:
        dishbook = _book
        gallery = _gallery
        version = "0.0.0"

    if monkeypatch is not None:
        from astrbot.api.web import PluginMultiDict

        class _FakeRequest:
            def __init__(self):
                self.query = PluginMultiDict[str]([])

            async def json(self, default=None):
                return default

        monkeypatch.setattr("src.web_api.request", _FakeRequest())

    api = WebApi(_Plugin())

    def _body(response):
        return json.loads(bytes(response.body).decode("utf-8"))["data"]

    summary = _body(await api._summary())
    dishes = _body(await api._dishes())
    return summary, dishes


def test_backend_summary_and_dishes_key_sets_are_stable(tmp_path: Path, monkeypatch):
    """后端返回的键集合必须与页面契约一致（键名漂移 = 页面显示 0/空）。"""
    summary, dishes = asyncio.run(_real_summary_and_dishes(tmp_path, monkeypatch))

    assert set(summary) == SUMMARY_KEYS, (
        f"_summary 返回的键变了：多了 {set(summary) - SUMMARY_KEYS}，"
        f"少了 {SUMMARY_KEYS - set(summary)}"
    )
    assert set(summary["gallery"]) == SUMMARY_GALLERY_KEYS, (
        f"summary.gallery 键变了：{sorted(summary['gallery'])}"
    )
    assert set(dishes) == DISH_TOP_KEYS, f"_dishes 顶层键变了：{sorted(dishes)}"
    assert dishes["items"], "夹具菜品没返回，下面的 item 键校验没有意义"
    assert set(dishes["items"][0]) == DISH_ITEM_KEYS, (
        f"dishes.items[] 键变了：多了 {set(dishes['items'][0]) - DISH_ITEM_KEYS}，"
        f"少了 {DISH_ITEM_KEYS - set(dishes['items'][0])}"
    )


def test_page_reads_summary_contract_fields(app_js: str):
    """概览必须读契约里的嵌套层级：by_meal.<meal> 与 gallery.available。"""
    assert "by_meal" in app_js, "app.js 没读 summary.by_meal"
    assert "gallery" in app_js, "app.js 没读 summary.gallery"
    for key in ("available", "missing"):
        assert key in app_js, f"app.js 没读 summary.gallery.{key}"
    # dispatches 列表字段
    for key in ("has_image", "hidden", "source", "meals", "total", "items"):
        assert key in app_js, f"app.js 没读 dishes 返回的字段 {key}"


def test_app_js_reads_exactly_the_keys_the_backend_returns(app_js: str, tmp_path: Path, monkeypatch):
    """页面读的每个 `data.xxx` / `dish.xxx` 都必须是后端真给的键（双向比对）。

    这一条是 audit-webui2 那三个存活变异的解药：
    后端改 `has_image`→`hasimage`、`total`→`total_count` 都必须红。
    """
    summary, dishes = asyncio.run(_real_summary_and_dishes(tmp_path, monkeypatch))

    # 页面里「从 summary 取」的键（data.xxx）
    summary_reads = set(re.findall(r"\bdata\.([a-z_]+)", app_js))
    # 页面里「从 dishes.items[] 取」的键（dish.xxx）
    dish_reads = set(re.findall(r"\bdish\.([a-z_]+)", app_js))

    unknown_summary = summary_reads - set(summary)
    assert not unknown_summary, (
        f"app.js 读 summary.{sorted(unknown_summary)}，但后端不返回这些键"
        f"（后端实际返回：{sorted(summary)}）——页面会永远显示空/0"
    )

    unknown_dish = dish_reads - set(dishes["items"][0])
    assert not unknown_dish, (
        f"app.js 读 dishes.items[].{sorted(unknown_dish)}，但后端不返回这些键"
        f"（后端实际返回：{sorted(dishes['items'][0])}）"
    )


def test_style_follows_host_theme(style_css: str):
    """样式要跟随宿主主题：CSS 变量 + data-theme/dark 支持 + 窄屏媒体查询。"""
    assert ":root" in style_css and "--" in style_css, "style.css 没有用 CSS 变量"
    assert re.search(r'data-theme\s*=\s*"dark"', style_css) or "data-theme" in style_css, (
        "style.css 没有适配宿主 data-theme"
    )
    assert ".dark" in style_css, "style.css 没有适配宿主 .dark 类"
    assert "@media" in style_css, "style.css 没有窄屏媒体查询"


# --------------------------------------------------------------- 运行时渲染


@pytest.fixture(scope="module")
def node_binary() -> str:
    node = shutil.which("node")
    if not node:
        pytest.skip("找不到 node，跳过页面运行时渲染验证（不假绿）")
    return node


def _run_stub(node: str, *extra: str) -> dict:
    proc = subprocess.run(
        [node, str(STUB_JS), str(PLUGIN_ROOT), *extra],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, (
        f"渲染桩退出码 {proc.returncode}\nstdout={proc.stdout[:2000]}\nstderr={proc.stderr[:2000]}"
    )
    return json.loads(proc.stdout)


@pytest.fixture(scope="module")
def render_ok(node_binary: str) -> dict:
    return _run_stub(node_binary)


def test_render_stub_runs_without_error(render_ok: dict):
    """app.js 在桩 DOM 里必须能完整跑完，不抛异常、无 console.error。"""
    assert render_ok["thrown"] is None, f"app.js 渲染时抛异常：{render_ok['thrown']}"
    assert render_ok["consoleErrors"] == [], f"console.error：{render_ok['consoleErrors']}"


def test_render_stub_loads_summary_and_dishes(render_ok: dict):
    """首屏请求了 summary 与 dishes（带 page/size 参数）。"""
    calls = render_ok["calls"]
    endpoints = [(call["method"], call["endpoint"]) for call in calls]
    assert ("GET", "summary") in endpoints
    assert ("GET", "dishes") in endpoints
    dishes_call = next(call for call in calls if call["endpoint"] == "dishes")
    assert dishes_call["params"].get("page") == 1
    assert dishes_call["params"].get("size") == 12


def test_render_stub_renders_thumbnail_as_data_uri(render_ok: dict):
    """核心断言：列表里的缩略图是 thumb 接口返回的 data URI 挂到 img.src。

    这就是「缩略图走 data URI」的实际渲染验证——不是断言字符串存在，
    而是真的跑一遍 app.js、拿桩 thumb 返回 {data_url:"data:image/jpeg;base64,..."}，
    再检查渲染出来的 <img class="thumb"> 的 src 就是这个 data URI。
    """
    calls = render_ok["calls"]
    thumb_calls = [call for call in calls if call["endpoint"] == "thumb"]
    assert thumb_calls, "渲染过程中没有调用 thumb 接口"
    assert all(call["method"] == "GET" for call in thumb_calls)
    assert all("f" in call["params"] for call in thumb_calls), "thumb 调用没有带 f 参数"

    rows = render_ok["rows"]
    assert rows, "菜品表格一行都没渲染出来"
    with_image = [row for row in rows if row["thumbs"] and row["thumbs"][0]["tag"] == "IMG"]
    assert with_image, "没有任何一行渲染出缩略图 <img>"
    for row in with_image:
        thumb = row["thumbs"][0]
        assert thumb["className"] == "thumb"
        assert thumb["src"] == render_ok["dataUrl"], (
            f"缩略图 src 不是 thumb 返回的 data URI，实际是 {thumb['src'][:80]!r}"
        )


def test_render_stub_falls_back_when_no_image(render_ok: dict):
    """has_image=false 的行降级成标记，不留空单元格、不发坏请求。"""
    no_image_rows = [row for row in render_ok["rows"] if row["thumbs"] and row["thumbs"][0]["tag"] == "DIV"]
    assert no_image_rows, "没有一行走了无图降级分支"
    for row in no_image_rows:
        assert "thumb-fallback" in row["thumbs"][0]["className"]
        assert row["thumbs"][0]["text"].strip(), "无图降级格子是空的"


def test_render_stub_escapes_dish_names(render_ok: dict):
    """菜品名含 <>& 时按纯文本渲染：名字格子零子元素、文本原样保留。"""
    tricky = render_ok["escapingName"]
    rows = [row for row in render_ok["rows"] if row["nameText"] == tricky]
    assert rows, f"没有渲染出带特殊字符的菜名 {tricky!r}，实际名字：{[r['nameText'] for r in render_ok['rows']][:5]}"
    for row in rows:
        assert row["nameChildCount"] == 0, "抬头名字格子有子元素，说明用了 innerHTML 拼字符串"


def test_render_stub_renders_summary_stats(render_ok: dict):
    """概览卡渲染了总数/可见数/图库可用 + 四个餐次（字段层级正确）。"""
    stats = render_ok["stats"]
    labels = [item["lbl"] for item in stats]
    assert labels[:3] == ["菜品总数", "可见菜品", "图库可用"], labels
    assert labels[3:] == ["早餐", "午餐", "晚餐", "夜宵"], labels
    values = {item["lbl"]: item["num"] for item in stats}
    assert values["菜品总数"] == "96"
    assert values["可见菜品"] == "93"
    assert values["图库可用"] == "78 / 80"
    assert values["午餐"] == "31"


def test_render_stub_hides_loading_bar_on_success(render_ok: dict):
    """成功加载后加载态必须收起（否则页面永远挂着转圈）。"""
    assert render_ok["bootBarHidden"] is True
    assert render_ok["bootErrorHidden"] is True


def test_render_stub_shows_failure_state(node_binary: str):
    """后端报错时首屏显示失败态与后端中文原因，不是空白页。"""
    payload = _run_stub(node_binary, "--fail")
    assert payload["thrown"] is None, f"失败态下 app.js 自己抛了异常：{payload['thrown']}"
    assert payload["bootBarHidden"] is True, "失败后加载条没有收起"
    assert payload["bootErrorHidden"] is False, "失败时没有显示失败态"
    assert "插件未加载或后端异常" in payload["bootErrorText"], payload["bootErrorText"]


# ------------------------------------------------- 版本号：页面不得自带真值源


def test_nav_version_is_not_hardcoded_in_html(html_text: str):
    """页面左下的版本标记必须留空，由 summary 接口填。

    真实事故：``index.html`` 写死 ``v0.1.0``，连着两个版本没人改，
    用户看到的版本号和 metadata.yaml 差了一个版本。
    """
    tag = re.search(r'<div[^>]*class="nav-foot"[^>]*>', html_text)
    assert tag is not None, "index.html 里没有 .nav-foot 版本标记"
    assert 'id="navVersion"' in tag.group(0), "版本标记没有 id=navVersion，app.js 填不进去"
    # 标签与闭合标签之间必须是空的（有字面量就是又写死了一份）
    body = re.search(r'<div[^>]*class="nav-foot"[^>]*>(.*?)</div>', html_text, re.S)
    assert body is not None
    assert body.group(1).strip() == "", (
        f"版本标记里写死了内容 {body.group(1).strip()!r}，应该是空标签由后端填"
    )


def test_nav_version_comes_from_backend_summary(app_code: str, html_text: str):
    """app.js 必须从 summary 的 version 字段取版本，且只认这个来源。"""
    assert 'byId("navVersion")' in app_code, "app.js 没有绑定 #navVersion"
    body = _function_body(app_code, "renderSummary")
    assert body is not None, "找不到 renderSummary()"
    assert "navVersion" in body, "renderSummary() 没有写版本标记"
    assert re.search(r"data\.version", body), "renderSummary() 没有读 summary.version"
    # 页面里不得再出现 vX.Y.Z 这种字面量
    assert not re.search(r"v\d+\.\d+\.\d+", app_code), "app.js 里写死了版本号"
    assert not re.search(r"v\d+\.\d+\.\d+", html_text), "index.html 里写死了版本号"


def test_nav_version_matches_metadata_version_through_summary():
    """版本唯一真值源是 main.__version__，summary 必须原样转出来。

    这条把「后端常量 → 接口字段」这一段锁住：改版本号只需改 main.py 一处，
    接口和页面自动跟上。
    """
    import asyncio
    import json
    import tempfile

    sys.path.insert(0, str(PLUGIN_ROOT))
    import main as plugin_main
    from src.dishbook import DishBook
    from src.gallery import Gallery
    from src.web_api import WebApi

    meta = re.search(
        r"^version:\s*(\S+)\s*$",
        (PLUGIN_ROOT / "metadata.yaml").read_text(encoding="utf-8"),
        re.M,
    )
    assert meta is not None, "metadata.yaml 里没有 version"
    assert plugin_main.__version__ == meta.group(1), (
        f"main.__version__={plugin_main.__version__!r} 与 metadata.version={meta.group(1)!r} 不一致"
    )

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        overlay = tmp_path / "plugin_data"
        overlay.mkdir()
        real_book = DishBook(PLUGIN_ROOT, PLUGIN_ROOT / "data", overlay_dir=overlay)
        real_book.load()
        real_gallery = Gallery(PLUGIN_ROOT / "assets", PLUGIN_ROOT / "data")
        real_gallery.load()

        class _Ctx:
            def register_web_api(self, *args, **kwargs):
                pass

        class _P:
            context = _Ctx()
            dishbook = real_book
            gallery = real_gallery
            _config_obj: dict = {}
            config = _config_obj
            router = None
            version = plugin_main.__version__

        response = asyncio.run(WebApi(_P())._summary())
        body = json.loads(bytes(response.body).decode("utf-8"))

    assert body["status"] == "success", body
    assert body["data"]["version"] == plugin_main.__version__, body["data"].get("version")


def test_nav_version_absent_when_backend_has_no_version(app_code: str):
    """后端没给 version（老版本/替身）时，页面不许显示半截的「v」。"""
    body = _function_body(app_code, "renderSummary")
    assert body is not None
    assert re.search(r'version\s*\?', body) or re.search(r"if\s*\(\s*version\s*\)", body), (
        "renderSummary() 没有对空 version 做判断，会渲染出一个孤零零的「v」"
    )

def test_render_stub_shows_version_from_backend(render_ok: dict):
    """运行时断言：页面左下角的版本标记 = summary.version 渲染出来的。

    这条比静态断言强一层——它证明 app.js 真的把后端字段写进了 DOM，
    而不是「代码里有个 navVersion 字符串」。
    """
    assert render_ok["navVersion"] == "v" + render_ok["summaryVersion"], (
        f"版本标记渲染成 {render_ok['navVersion']!r}，期望 v{render_ok['summaryVersion']}"
    )


# ---------------------------------------------------------------------------
# 事件绑定证据（audit-webui2 一般：门禁对「绑定失效」零检测力）
#
# 事故形状：`bind()` 里某个控件没绑上监听器 → 按钮点了没反应 → 首屏照常渲染，
# 于是所有「首屏看起来对不对」的断言全绿。实测把 bind() 里 18 处
# addEventListener 全部跳过，改之前仍是 39 passed。
# ---------------------------------------------------------------------------


def test_render_stub_binds_every_interactive_control(render_ok: dict):
    """每个交互控件都必须真绑上监听器（绑 0 条 = 那个按钮点了没反应）。"""
    bindings = render_ok.get("bindings")
    assert bindings is not None, "桩没有输出 bindings，无法验证事件绑定"

    missing = [
        b for b in bindings if b["listeners"] < 1
    ]
    assert not missing, (
        "这些控件没有绑上监听器（点了不会有任何反应）："
        f"{[(b['id'], b['event'], b['listeners']) for b in missing]}"
    )


def test_render_stub_bind_probes_are_not_empty(render_ok: dict):
    """探针清单本身不能是空的——空清单会让上一条恒真。"""
    bindings = render_ok.get("bindings") or []
    assert len(bindings) >= 10, f"绑定探针只有 {len(bindings)} 个，覆盖太窄"


def test_render_stub_click_actually_triggers_backend_request(render_ok: dict):
    """真派发一次点击，必须真的发起后端请求。

    这是「绑定存在」之外更强的证据：光有监听器、处理器体是空的，点了也没用。
    """
    interactions = render_ok.get("interactions") or []
    assert interactions, "桩没有输出 interactions"

    bad = [
        it for it in interactions if it["callsAfter"] <= it["callsBefore"]
    ]
    assert not bad, (
        "这些控件派发后没有发起任何后端请求（处理器体没起作用）："
        f"{[(it['id'], it['dispatched'], it['callsBefore'], it['callsAfter']) for it in bad]}"
    )


def test_render_stub_change_event_on_filter_is_bound(render_ok: dict):
    """下拉筛选绑的是 change 而不是 click——绑错事件类型，用户选了就不过滤。"""
    bindings = {b["id"]: b for b in (render_ok.get("bindings") or [])}
    assert "filterMeal" in bindings, "绑定探针里没有 filterMeal"
    assert bindings["filterMeal"]["event"] == "change", (
        f"filterMeal 探的是 {bindings['filterMeal']['event']} 事件"
    )
    assert bindings["filterMeal"]["listeners"] >= 1, (
        "filterMeal 没绑 change：用户换筛选条件时列表不会刷新"
    )
