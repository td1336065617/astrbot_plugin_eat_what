"""页面 JS 门禁：app.js / 内联脚本必须过 `node --check`。

找不到 node 时 **skip 而不是假绿**，并且 skip 的理由要写清楚（报告里也要说明）。
除了 app.js，还会把 index.html 里的每一段内联 <script> 抽出来单独检查——
用户给的硬要求里「内联/外部 JS 过 node --check」是两件事。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
PAGE_DIR = PLUGIN_ROOT / "pages" / "manage"
INDEX_HTML = PAGE_DIR / "index.html"
STYLE_CSS = PAGE_DIR / "style.css"
APP_JS = PAGE_DIR / "app.js"

INLINE_SCRIPT_RE = re.compile(
    r"<script(?P<attrs>[^>]*)>(?P<body>.*?)</script>",
    re.IGNORECASE | re.DOTALL,
)


@pytest.fixture(scope="module")
def node_binary() -> str:
    node = shutil.which("node")
    if not node:
        pytest.skip(
            "找不到 node 可执行文件：node --check 门禁未执行（这是 skip，不是通过）。"
            "装好 Node.js 后重跑本文件即可补齐。"
        )
    return node


def _node_check(node: str, source: str, name: str) -> subprocess.CompletedProcess:
    """把脚本写到临时文件再 node --check（node 不接受 stdin 做 --check）。"""
    with tempfile.NamedTemporaryFile(
        "w", suffix=".js", prefix="pagecheck_", delete=False, encoding="utf-8"
    ) as handle:
        handle.write(source)
        temp_path = Path(handle.name)
    try:
        return subprocess.run(
            [node, "--check", str(temp_path)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    finally:
        temp_path.unlink(missing_ok=True)


# --------------------------------------------------------------- 文件存在性


def test_page_files_exist():
    for path in (INDEX_HTML, APP_JS, STYLE_CSS):
        assert path.is_file(), f"缺少页面文件：{path}"


# --------------------------------------------------------------- 外部 JS


def test_app_js_passes_node_check(node_binary: str):
    """app.js 必须过 node --check（语法错会让整页脚本不执行）。"""
    result = _node_check(node_binary, APP_JS.read_text(encoding="utf-8"), "app.js")
    assert result.returncode == 0, (
        f"node --check app.js 失败：\nstdout={result.stdout}\nstderr={result.stderr}"
    )


def test_node_check_gate_is_not_a_no_op(node_binary: str):
    """反向验证：门禁必须能抓到语法错，否则 `node --check` 这关是摆设。

        真实事故：`--check` 参数位置写错 / 喂了空 stdin，命令退出码 0，
        门禁永远绿。所以这里主动构造一个语法错，要求它必须非 0。
    """
    broken = "function broken( { return 1 }"
    result = _node_check(node_binary, broken, "broken.js")
    assert result.returncode != 0, "node --check 对语法错返回了 0，门禁失效"
    # 同时确认正常脚本仍然返回 0（不是环境坏掉）
    ok_result = _node_check(node_binary, "var a = 1;", "ok.js")
    assert ok_result.returncode == 0, f"node --check 对正常脚本返回非 0：{ok_result.stderr}"


def test_app_js_is_strict_mode_module_scope():
    """app.js 用 IIFE + strict，避免污染宿主的全局命名空间。"""
    source = APP_JS.read_text(encoding="utf-8")
    assert '"use strict"' in source or "'use strict'" in source
    assert source.lstrip().startswith("/*") or source.lstrip().startswith("(function")


def test_app_js_has_no_esm_import_export():
    """页面以普通 <script src> 加载（不是 type=module），不能出现 import/export。"""
    source = APP_JS.read_text(encoding="utf-8")
    assert not re.search(r"^\s*import\s+", source, flags=re.MULTILINE), "app.js 里有 ESM import"
    assert not re.search(r"^\s*export\s+", source, flags=re.MULTILINE), "app.js 里有 ESM export"


# --------------------------------------------------------------- 数字区间收口（行为验证）


def _function_source(code: str, name: str) -> str:
    """按缩进粗抓 `function <name>(...) { ... }` 的源码（够用于纯函数抽取）。"""
    start = re.search(rf"^  function {re.escape(name)}\(", code, flags=re.MULTILINE)
    assert start is not None, f"app.js 里找不到 function {name}()，收口逻辑被删或改名了"
    index = code.find("\n  }", start.end())
    assert index >= 0, f"function {name}() 的函数体抓不到（格式变了？先修解析）"
    return code[start.start(): index + 4]


def test_recent_window_clamp_reads_html_min_max(node_binary: str):
    """行为验证：范围必须跟着 index.html 的 min/max 属性走，不是页面里的固定数字。

    真实事故：页面曾写 ``Math.min(20, Math.max(1, rawWindow))``，等于把
    ``src/commands.py`` 的 RECENT_WINDOW_MIN/MAX 又抄了一份（第 5 处真值源）。
    改成读 ``#setRecentWindow`` 自己的 ``min``/``max`` 属性后，这里把 app.js 里
    真正在用的 ``numericAttr`` / ``clampToOwnRange`` 抽出来在 node 里跑一遍，
    用不同属性值证明：上限来自 DOM（40 就是 40），属性缺失时不收口也不猜默认值。
    """
    code = APP_JS.read_text(encoding="utf-8")
    numeric_src = _function_source(code, "numericAttr")
    clamp_src = _function_source(code, "clampToOwnRange")
    # 静态那一半：收口函数里不许出现写死的 20
    assert not re.search(r"\b20\b", clamp_src), f"clampToOwnRange 里出现写死的 20：\n{clamp_src}"
    assert not re.search(r"\b20\b", numeric_src), f"numericAttr 里出现写死的 20：\n{numeric_src}"

    script = """
"use strict";
const vm = require("vm");
const numericSrc = %s;
const clampSrc = %s;
const sandbox = { parseInt: parseInt, isFinite: isFinite, Math: Math };
vm.createContext(sandbox);
vm.runInContext(
  numericSrc + "\\n" + clampSrc + "\\nglobalThis.__clamp = clampToOwnRange; globalThis.__attr = numericAttr;",
  sandbox
);
const clamp = sandbox.__clamp;
const attr = sandbox.__attr;

function fakeElement(attrs) {
  const map = attrs || {};
  return {
    getAttribute(name) {
      return Object.prototype.hasOwnProperty.call(map, name) ? map[name] : null;
    }
  };
}

const cases = [
  // [说明, 属性, 输入, 期望]
  ["默认 1..20：超上限压到 20", { min: "1", max: "20" }, 30, 20],
  ["默认 1..20：低于下限抬到 1", { min: "1", max: "20" }, 0, 1],
  ["默认 1..20：区间内原样", { min: "1", max: "20" }, 5, 5],
  ["HTML 改成 3..7：低于下限", { min: "3", max: "7" }, 1, 3],
  ["HTML 改成 3..7：高于上限", { min: "3", max: "7" }, 9, 7],
  ["HTML 改成 3..7：区间内原样", { min: "3", max: "7" }, 5, 5],
  ["HTML 上限改成 40：30 必须放行（证明没有写死 20）", { min: "1", max: "40" }, 30, 30],
  ["没有 min/max 属性：不收口、不猜默认", {}, 30, 30],
  ["max 不是数字：当作缺失", { min: "1", max: "abc" }, 30, 30],
  ["min 不是数字：当作缺失", { min: "", max: "20" }, 0, 0],
  ["属性缺失时 numericAttr 返回 null", { max: "20" }, null, null]
];

const results = [];
for (const item of cases) {
  const [label, attrs, input, expected] = item;
  const el = fakeElement(attrs);
  const got = label.indexOf("numericAttr") >= 0
    ? attr(el, "min")
    : clamp(el, input);
  results.push({ label: label, input: input, expected: expected, got: got, ok: got === expected });
}

// 元素为 null 时不许抛异常
let nullSafe = null;
try {
  nullSafe = clamp(null, 7);
} catch (error) {
  nullSafe = "THREW:" + String(error && error.message);
}

process.stdout.write(JSON.stringify({ results: results, nullSafe: nullSafe }));
""" % (
        json.dumps(numeric_src),
        json.dumps(clamp_src),
    )

    with tempfile.NamedTemporaryFile(
        "w", suffix=".js", prefix="clampcheck_", delete=False, encoding="utf-8"
    ) as handle:
        handle.write(script)
        temp_path = Path(handle.name)
    try:
        proc = subprocess.run(
            [node_binary, str(temp_path)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    finally:
        temp_path.unlink(missing_ok=True)

    assert proc.returncode == 0, (
        f"clamp 行为验证脚本退出码 {proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}"
    )
    payload = json.loads(proc.stdout)
    failures = [row for row in payload["results"] if not row["ok"]]
    assert failures == [], f"范围收口没跟着 HTML 属性走：{failures}"
    assert payload["nullSafe"] == 7, (
        f"clamp(null, 7) 应该原样返回 7（元素缺失不猜范围），实际 {payload['nullSafe']!r}"
    )
    # 反向自检：换一个上限必须真的改变结果，否则上面的用例可能全都在空转
    raised = [row for row in payload["results"] if row["label"].startswith("HTML 上限改成 40")]
    assert raised and raised[0]["got"] == 30, "上限 40 时 30 被截断，说明还在用页面里写死的 20"


# --------------------------------------------------------------- 内联 JS


def _inline_scripts(html: str) -> list[str]:
    scripts: list[str] = []
    for match in INLINE_SCRIPT_RE.finditer(html):
        attrs = match.group("attrs") or ""
        if "src=" in attrs:
            continue  # 外链脚本由 test_app_js_passes_node_check 覆盖
        if re.search(r"type\s*=\s*[\"'](?:application/json|text/template)[\"']", attrs):
            continue  # 非 JS 数据块
        body = (match.group("body") or "").strip()
        if body:
            scripts.append(body)
    return scripts


def test_index_html_inline_scripts_pass_node_check(node_binary: str):
    """index.html 里的每一段内联 <script> 也要过 node --check。

    没有内联脚本时有意义地断言「脚本都在外部文件里」并说明原因，
    而不是 skip——skip 容易被当成「这项检查过了」。
    """
    html = INDEX_HTML.read_text(encoding="utf-8")
    scripts = _inline_scripts(html)
    if not scripts:
        # 无内联脚本是设计选择：所有 JS 集中在 app.js，便于单独过 node --check。
        assert re.search(r'<script\s+src="\./app\.js">', html), (
            "既没有内联脚本，也没有引 ./app.js —— 那这个页面根本没跑 JS"
        )
        assert len(re.findall(r"<script", html, flags=re.IGNORECASE)) == 2, (
            "预期只有 bridge-sdk 与 ./app.js 两个 <script> 标签"
        )
        return
    failures = []
    for index, body in enumerate(scripts):
        result = _node_check(node_binary, body, f"inline#{index}")
        if result.returncode != 0:
            failures.append(f"内联脚本 #{index}:\n{result.stderr}")
    assert failures == [], "内联脚本 node --check 失败：\n" + "\n".join(failures)


def test_index_html_has_no_javascript_protocol_urls():
    """javascript: URL 在沙箱 iframe 里既危险又常被拦。"""
    html = INDEX_HTML.read_text(encoding="utf-8")
    assert "javascript:" not in html.lower()


# --------------------------------------------------------------- CSS


def test_style_css_braces_balanced():
    """CSS 花括号成对（漏一个右括号会把后面全部样式吞掉）。"""
    css = STYLE_CSS.read_text(encoding="utf-8")
    # 去掉注释里的花括号干扰
    stripped = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
    assert stripped.count("{") == stripped.count("}"), (
        f"style.css 花括号不配对：{stripped.count('{')} 个 '{{' vs {stripped.count('}')} 个 '}}'"
    )


def test_style_css_has_no_unresolved_syntax_typos():
    """变量声明必须是 `--name: value;` 形状（真实事故：写成 `--fg3: #7d8d a2;`）。"""
    css = STYLE_CSS.read_text(encoding="utf-8")
    bad = []
    for line in css.splitlines():
        match = re.match(r"\s*(--[\w-]+)\s*:\s*(.+?);", line)
        if not match:
            continue
        value = match.group(2).strip()
        # 颜色值里出现多余空格（#7d8d a2）说明手滑
        if re.match(r"^#[0-9a-fA-F]{3,8}\s+\S", value):
            bad.append(line.strip())
    assert bad == [], f"style.css 有可疑的颜色变量：{bad}"
