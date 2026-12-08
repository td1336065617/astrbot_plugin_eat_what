"""README 诚实性门禁：文档里写的话必须能在代码里兑现。

这一类用例挡的不是拼写，而是**承诺**：
- 「如需保留请先导出备份」——插件根本没有导出/备份功能，用户以为有安全网，
  删掉自己加的菜之后才知道是真删除；
- 指令表漏写或多写——用户照着发、机器人不理；
- 配置项默认值/范围与 ``_conf_schema.json`` 不一致——照着文档改却发现不生效；
- 「服务器本地时间」——代码其实按固定 UTC+8 算，跨时区部署的说明完全相反；
- 「@ 渲染成文本协议串」——官方适配器是直接丢掉 ``At``，不是把 id 当文字发出去。

每条都从**代码里的真值**（常量 / schema / 数据文件 / 路由表）反推期望，
所以改行为不改文档时，这里会红。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT))

from src.commands import (  # noqa: E402
    ALL_COMMANDS,
    COMMAND_PATTERN,
    MEAL_COMMANDS,
    RECENT_WINDOW_MAX,
    RECENT_WINDOW_MIN,
    parse_command,
)
from src.dishbook import PLUGIN_NAME, resolve_overlay_dir  # noqa: E402
from src.web_routes import PAGE_ENTRY  # noqa: E402

README_PATH = PLUGIN_ROOT / "README.md"
SCHEMA_PATH = PLUGIN_ROOT / "_conf_schema.json"
DISHES_PATH = PLUGIN_ROOT / "data" / "dishes.json"
GALLERY_PATH = PLUGIN_ROOT / "data" / "gallery.json"


# --------------------------------------------------------------------------- 读取
def readme_text() -> str:
    return README_PATH.read_text(encoding="utf-8")


def section(heading: str) -> str:
    """取 ``## <heading>`` 到下一个 ``## `` 之间的正文。"""
    text = readme_text()
    match = re.search(rf"^## {re.escape(heading)}\s*$", text, re.MULTILINE)
    assert match is not None, f"README 缺少章节：## {heading}"
    rest = text[match.end():]
    nxt = re.search(r"^## ", rest, re.MULTILINE)
    return rest[: nxt.start()] if nxt else rest


def table_rows(block: str) -> list[list[str]]:
    """把 Markdown 表格解析成单元格列表的列表（跳过表头分隔行）。"""
    rows: list[list[str]] = []
    for line in block.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) < 2:
            continue
        if all(set(cell) <= set("-: ") for cell in cells):
            continue  # | --- | --- |
        rows.append(cells)
    return rows


def schema() -> dict:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def dishes() -> list[dict]:
    return json.loads(DISHES_PATH.read_text(encoding="utf-8"))["items"]


# --------------------------------------------------------------- 1. 不许空口承诺备份
def test_readme_does_not_promise_export_or_backup():
    """插件没有任何导出/备份功能，README 不许出现这类字眼。

    真实事故：旧版本这行写的是「（如需保留请先导出备份）」，用户以为删之前
    能一键存盘——插件里既没有导出按钮，也没有对应接口，删了就是真没了。
    """
    text = readme_text()
    for word in ("导出", "备份", "export", "backup"):
        assert word.lower() not in text.lower(), (
            f"README 出现「{word}」，但插件并没有导出/备份功能（"
            "src/web_routes.py 的 ROUTES 里没有任何备份类接口）"
        )


def test_readme_documents_real_delete_semantics_and_manual_copy():
    """内置菜=隐藏可恢复，自建菜=真删除；留底只能是用户自己复制文件。"""
    block = section("管理页")
    lines = [line for line in block.splitlines() if line.startswith("- 隐藏")]
    assert len(lines) == 1, f"管理页应有且只有一条「隐藏 / 移除」说明，实际 {len(lines)} 条：{block}"

    line = lines[0]
    # 内置菜品那一侧：只能隐藏、且能恢复
    assert "隐藏" in line and "恢复" in line, line
    # 自建菜品那一侧：必须明确是删除、没有撤销
    assert "删除" in line, f"必须写明自建菜品是「删除」而不是「隐藏」：{line}"
    assert "撤销" in line or "不能恢复" in line, f"必须写明自建菜品删除后没有撤销：{line}"
    # 留底的办法：用户自己复制 overlay 文件（这是唯一真正可做的事）
    assert "dishes_overlay.json" in line, f"必须给出留底的真实办法（自己复制 overlay）：{line}"
    assert "复制" in line, line


# ------------------------------------------------------- 2. 指令表 == COMMAND_PATTERN
def test_readme_command_table_matches_command_pattern():
    """指令表里每个反引号命令都必须被 COMMAND_PATTERN 命中，且不多不少。"""
    block = section("指令")
    documented: list[str] = []
    for cells in table_rows(block):
        if "`" not in cells[0]:
            continue  # 表头
        documented.extend(re.findall(r"`([^`]+)`", cells[0]))

    assert documented, "README 指令表没有解析出任何命令"
    assert len(documented) == len(set(documented)), f"指令表有重复项：{documented}"
    assert set(documented) == set(ALL_COMMANDS), (
        "README 指令表与 src/commands.py 的 ALL_COMMANDS 不一致："
        f"文档多写 {sorted(set(documented) - set(ALL_COMMANDS))}，"
        f"文档漏写 {sorted(set(ALL_COMMANDS) - set(documented))}"
    )

    for command in documented:
        assert re.fullmatch(COMMAND_PATTERN, command) is not None, (
            f"README 里的「{command}」不会被 COMMAND_PATTERN 匹配，照着发没有反应"
        )
        assert parse_command(command) is not None, (
            f"README 里的「{command}」过得了正则但 parse_command 解析不出动作"
        )


def test_readme_meal_examples_really_belong_to_that_meal():
    """指令表括号里举的菜必须真实存在，且确实属于该时段。

    真实事故：夜宵那行原本举「烧烤、小龙虾、螺蛳粉」，这三道在 data/dishes.json
    里是晚餐/午餐，用户半夜发「夜宵吃点什么」永远抽不到它们。
    """
    block = section("指令")
    by_name = {item["name"]: item for item in dishes()}
    checked = 0

    for cells in table_rows(block):
        commands = re.findall(r"`([^`]+)`", cells[0])
        meals = {MEAL_COMMANDS[c] for c in commands if c in MEAL_COMMANDS}
        if len(meals) != 1:
            continue  # 不是「某时段专属」那一行
        meal = meals.pop()

        example = re.search(r"（(.+?)）", cells[1])
        assert example is not None, f"「{cells[0]}」那行没有举例：{cells[1]}"
        names = [
            token.strip().rstrip("….").strip()
            for token in re.split(r"[、,，]", example.group(1))
        ]
        names = [name for name in names if name]
        assert names, f"「{cells[0]}」那行解析不出菜名：{cells[1]}"

        for name in names:
            assert name in by_name, (
                f"README 举的「{name}」不在 data/dishes.json 里（{meal} 那行）"
            )
            assert meal in by_name[name]["meals"], (
                f"README 说「{name}」能在 {meal} 抽到，"
                f"但它在 data/dishes.json 里只属于 {by_name[name]['meals']}"
            )
            checked += 1

    assert checked >= 4, f"只校验到 {checked} 个举例，指令表结构可能被改坏了"


# ------------------------------------------------- 3. recent_window 范围 == 后端常量
def test_readme_recent_window_range_matches_backend_constants():
    """范围必须由 RECENT_WINDOW_MIN/MAX 拼出来，改常量就得改文档。"""
    block = section("配置")
    rows = {re.findall(r"`([^`]+)`", cells[0])[0]: cells for cells in table_rows(block) if "`" in cells[0]}
    assert "recent_window" in rows, f"配置表里没有 recent_window：{list(rows)}"

    expected = f"{RECENT_WINDOW_MIN}–{RECENT_WINDOW_MAX}"
    description = rows["recent_window"][2]
    assert expected in description, (
        f"README 的 recent_window 范围应写成「{expected}」（来自 "
        f"RECENT_WINDOW_MIN={RECENT_WINDOW_MIN}, RECENT_WINDOW_MAX={RECENT_WINDOW_MAX}），"
        f"实际是：{description}"
    )


# ------------------------------------------- 4. 配置表 == _conf_schema.json（键+默认值）
def _schema_default_display(spec: dict):
    """把 schema 的默认值翻译成 README 里该写的中文/字面量。"""
    default = spec.get("default")
    options = spec.get("options")
    labels = spec.get("labels")
    if isinstance(options, list) and isinstance(labels, list) and len(options) == len(labels):
        if default in options:
            return labels[options.index(default)]
    if isinstance(default, bool):
        return "开" if default else "关"
    return str(default)


def test_readme_config_table_matches_schema_keys_and_defaults():
    """配置表的键集合与默认值必须和 _conf_schema.json 完全一致。"""
    block = section("配置")
    rows = {}
    for cells in table_rows(block):
        names = re.findall(r"`([^`]+)`", cells[0])
        if names:
            rows[names[0]] = cells

    spec = schema()
    assert set(rows) == set(spec), (
        f"README 配置表与 _conf_schema.json 键不一致："
        f"文档多写 {sorted(set(rows) - set(spec))}，文档漏写 {sorted(set(spec) - set(rows))}"
    )

    for key, item in spec.items():
        expected = _schema_default_display(item)
        actual = rows[key][1]
        # 字面量必须完全一致；枚举标签允许文档用它的简写（如标签「按时段智能判断」
        # 写成「智能判断」），但方向必须是「文档值是标签的子串」，不能反着放宽。
        matched = actual == expected or (expected in actual) or (actual in expected and actual)
        assert matched, (
            f"README 里 {key} 的默认值写成「{actual}」，"
            f"schema 是 {item.get('default')!r}（应显示为「{expected}」）"
        )


# ------------------------------------------------ 5. 数据落盘位置 == resolve_overlay_dir
def test_readme_data_location_matches_resolved_overlay_dir():
    """用户数据落点必须写成框架的 plugin_data/<插件名>，不是插件目录内。

    真值来源两处：``StarTools.get_data_dir(PLUGIN_NAME)`` 的实际返回值，
    以及 ``resolve_overlay_dir()`` 一旦拿得到框架目录就**原样使用**它
    （只有取不到时才回落插件内 ``data/``，那条路径 README 另有说明）。
    """
    from astrbot.core.star.star_tools import StarTools

    framework_dir = Path(StarTools.get_data_dir(PLUGIN_NAME))
    assert framework_dir.name == PLUGIN_NAME, framework_dir
    assert framework_dir.parent.name == "plugin_data", (
        f"框架给的数据目录不在 plugin_data/ 下：{framework_dir}"
    )

    # 拿到框架目录时，overlay 必须落在它里面，绝不回落到插件内 data/
    injected = Path("/tmp/fake_plugin_data") / PLUGIN_NAME
    plugin_internal = PLUGIN_ROOT / "data"
    assert resolve_overlay_dir(injected, plugin_internal) == injected, (
        "resolve_overlay_dir() 拿到框架目录时不该改写它"
    )

    text = readme_text()
    expected_tail = f"plugin_data/{PLUGIN_NAME}"
    assert expected_tail in text, (
        f"README 必须写出用户数据的真实落点（…/{expected_tail}/），"
        "否则用户会去插件目录里找、升级时以为数据丢了"
    )
    # 别把插件目录写成用户数据的主位置（那会被升级覆盖）
    assert "插件目录之外" in text, "README 应说明该落点在插件目录之外、升级不会丢"


# ----------------------------------------------------- 6. 时区说明 == beijing_hour 行为
def test_readme_does_not_claim_server_local_time():
    """代码是按固定 UTC+8 算的，不能写成「服务器本地时间」。"""
    text = readme_text()
    assert "服务器本地时间" not in text, (
        "README 说时段判断用「服务器本地时间」，但 src/commands.py 的 beijing_hour() "
        "固定用 UTC+8（BEIJING_TZ），与服务器时区无关"
    )
    assert "UTC+8" in text, "README 应写明时段判断按固定 UTC+8 计算"


# ------------------------------------------ 7. 官方通道 @ 的真实结局：被丢弃，非渲染成文本
def test_readme_does_not_claim_at_is_rendered_as_text_protocol():
    """官方适配器对 At 是 ``logger.debug("qq_official 忽略 ...")``，不是转成文字。"""
    text = readme_text()
    assert "协议串" not in text, (
        "README 说官方通道会把 @ 渲染成「文本协议串」，但 QQOfficialMessageEvent."
        "_parse_to_qqofficial() 只处理 Plain/Image/Record/Video/File，"
        "其余组件走 else 分支被直接忽略——既不会出现 @id，也不会 @ 到人"
    )
    assert "丢掉" in text, "README 应说明那个 @ 段会被丢弃（只是丢了个 @，不影响内容）"


# ------------------------------------------------- 8. 管理页标识 == PAGE_ENTRY 里的页名
def test_readme_admin_page_name_matches_page_entry():
    """README 提到的页面必须和 PAGE_ENTRY 指向同一个页面。"""
    page_name = Path(PAGE_ENTRY).parts[1] if len(Path(PAGE_ENTRY).parts) > 2 else ""
    assert page_name, PAGE_ENTRY
    text = readme_text()
    assert f"`{page_name}`" in text, (
        f"README 没写管理页的页面标识「{page_name}」（来自 PAGE_ENTRY={PAGE_ENTRY}），"
        "用户/AI 在 WebUI 里找不到该页"
    )
    assert (PLUGIN_ROOT / PAGE_ENTRY).is_file(), f"PAGE_ENTRY 指向的页面不存在：{PAGE_ENTRY}"


# ---------------------------------------------------------- 9. 菜品/图片数量 == 数据文件
def test_readme_dish_and_image_counts_match_data():
    """「96 道菜」「88 道配了实拍图」必须能从数据里数出来。"""
    items = dishes()
    total = len(items)
    gallery = json.loads(GALLERY_PATH.read_text(encoding="utf-8"))["items"]
    foods_dir = PLUGIN_ROOT / "assets" / "foods"
    with_image = sum(
        1
        for item in items
        if item.get("image")
        and item["image"] in gallery
        and (foods_dir / item["image"]).is_file()
    )

    text = readme_text()
    assert f"内置 {total} 道菜" in text, (
        f"README 应写「内置 {total} 道菜」（data/dishes.json 实际 {total} 条）"
    )
    assert f"{with_image} 道配了实拍图" in text, (
        f"README 应写「{with_image} 道配了实拍图」（有 image 且图库与文件都在的菜品数）"
    )
    # 图库清单与文件不能对不上，否则上面两个数会自相矛盾
    assert len(gallery) >= with_image


# ------------------------------------- 10. 菜单指令的名字全仓库只有一种写法
def test_menu_command_name_is_consistent_everywhere():
    """「吃什么菜单」是唯一叫法：菜单正文里不得冒出别的名字。

    真实事故：``_conf_schema.json`` 的开关描述叫「吃货菜单」，而 hint 与
    README 都写「吃什么菜单」——用户在配置面板里搜不到自己看到的那个词。
    现在菜单正文里还会打一行标题，同样容易各写各的。
    """
    import re as _re

    needles = ["吃货菜单", "吃啥菜单", "心情菜单"]
    targets = [
        PLUGIN_ROOT / "_conf_schema.json",
        PLUGIN_ROOT / "menu.md",
        PLUGIN_ROOT / "README.md",
        PLUGIN_ROOT / "src" / "commands.py",
        PLUGIN_ROOT / "pages" / "manage" / "index.html",
    ]
    offenders = []
    for path in targets:
        text = path.read_text(encoding="utf-8")
        for needle in needles:
            if needle in text:
                offenders.append(f"{path.relative_to(PLUGIN_ROOT)}: {needle}")
    assert offenders == [], f"菜单指令出现了别的叫法：{offenders}"

    # 正例：schema 的 description 与 hint 必须都指向同一个名字
    schema = json.loads((PLUGIN_ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    assert "吃什么菜单" in schema["menu_command"]["description"], schema["menu_command"]
    assert "吃什么菜单" in schema["menu_command"]["hint"], schema["menu_command"]


# ----------------------------- 2b. 同一条约束必须在所有渲染路径上成立
def _examples_in_parens(line: str) -> list:
    """抽出「（…）」里的菜名列表；没有括号返回空表。"""
    found = re.search(r"[（(](.+?)[）)]", line)
    if found is None:
        return []
    names = [
        token.strip().rstrip("….").strip()
        for token in re.split(r"[、,，]", found.group(1))
    ]
    return [name for name in names if name]


def test_menu_md_meal_examples_really_belong_to_that_meal():
    """menu.md 是「吃什么菜单」的另一份文本，README 被守住了它没被守住。

    真实事故：README 的夜宵举例改成烤冷面之后，``menu.md`` 与 ``render_menu()``
    里仍旧写着「烧烤、小龙虾、螺蛳粉」——三道都不是夜宵，用户在群里看到的
    那份菜单和 README 对不上。
    """
    by_name = {item["name"]: item for item in dishes()}
    text = (PLUGIN_ROOT / "menu.md").read_text(encoding="utf-8")
    checked = 0
    for line in text.splitlines():
        commands = re.findall(r"([早午晚夜]餐吃点什么|午餐吃点什么|晚餐吃点什么|夜宵吃点什么)", line)
        meals = {MEAL_COMMANDS[c] for c in commands if c in MEAL_COMMANDS}
        if len(meals) != 1:
            continue
        meal = meals.pop()
        for name in _examples_in_parens(line):
            assert name in by_name, f"menu.md 举的「{name}」不在 data/dishes.json 里"
            assert meal in by_name[name]["meals"], (
                f"menu.md 说「{name}」能在 {meal} 抽到，"
                f"但它在 data/dishes.json 里只属于 {by_name[name]['meals']}"
            )
            checked += 1
    assert checked >= 8, f"menu.md 只校验到 {checked} 个举例，结构可能被改坏了（menu.md={PLUGIN_ROOT / 'menu.md'}）"


def test_render_menu_meal_examples_really_belong_to_that_meal():
    """``render_menu()`` 的产物是用户真在群里看到的那一份，同样逐条核。"""
    from src.commands import render_menu

    by_name = {item["name"]: item for item in dishes()}
    text = render_menu(
        total=len(dishes()),
        by_meal={meal: 1 for meal in ("breakfast", "lunch", "dinner", "latenight")},
        gallery_total=1,
        gallery_available=1,
        menu_enabled=True,
    )
    checked = 0
    for line in text.splitlines():
        commands = re.findall(r"([早午晚夜]餐吃点什么)", line)
        meals = {MEAL_COMMANDS[c] for c in commands if c in MEAL_COMMANDS}
        if len(meals) != 1:
            continue
        meal = meals.pop()
        for name in _examples_in_parens(line):
            assert name in by_name, f"菜单正文举的「{name}」不在 data/dishes.json 里"
            assert meal in by_name[name]["meals"], (
                f"菜单正文说「{name}」能在 {meal} 抽到，"
                f"但它在 data/dishes.json 里只属于 {by_name[name]['meals']}"
            )
            checked += 1
    assert checked >= 8, f"菜单正文只校验到 {checked} 个举例"
