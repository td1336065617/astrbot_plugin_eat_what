"""菜品数据层测试：合并、隐藏、非法餐次、重名、原子写与失败留痕。"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT))

#: image 字段的合法形态：空串（无图）或 assets/foods 下的扁平纯文件名
IMAGE_NAME_RE = re.compile(r"^[a-z0-9_]+\.(jpg|jpeg|png)$")

from src.dishbook import (  # noqa: E402
    MEALS,
    PLUGIN_NAME,
    DishBook,
    advice_line,
    normalize_slug,
    normalize_text,
)


class _RecordingLogger:
    """只实现 src/dishbook.py 真实调用到的级别（实测：info / warning）。"""

    def __init__(self) -> None:
        self.records: list[tuple[str, str, tuple]] = []

    def info(self, msg, *args, **kwargs):
        self.records.append(("info", msg, args))

    def warning(self, msg, *args, **kwargs):
        self.records.append(("warning", msg, args))

    def warnings(self) -> list[str]:
        """测试侧辅助方法（不是 logger 接口）：取出全部 warning 的成品文本。"""
        return [
            msg % args if args else msg
            for level, msg, args in self.records
            if level == "warning"
        ]


@pytest.fixture
def plugin(tmp_path: Path, monkeypatch) -> tuple[Path, Path, Path]:
    """临时插件目录：base_dir + data/ + 独立的框架侧 overlay 目录。

    overlay 目录必须每个用例一份，否则用户新增菜品会跨用例互相污染
    （框架数据目录是真实存在的全局路径）。
    """
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    overlay_dir = tmp_path / "plugin_data" / PLUGIN_NAME
    overlay_dir.mkdir(parents=True)  # 读侧用例要预置 overlay，目录先建好
    return tmp_path, data_dir, overlay_dir


def _write_items(path: Path, items: list, version: int = 1) -> None:
    path.write_text(
        json.dumps({"version": version, "items": items}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def _builtin(dish_id: str, name: str, meals=("lunch",), **extra) -> dict:
    item = {
        "id": dish_id,
        "name": name,
        "meals": list(meals),
        "image": "",
        "aliases": [],
        "hidden": False,
        "source": "builtin",
    }
    item.update(extra)
    return item


# --------------------------------------------------------------- 加载与合并


def test_dishbook_load_merges_overlay_over_builtin_by_id(plugin, monkeypatch):
    base_dir, data_dir, overlay_dir = plugin
    log = _RecordingLogger()
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", log)
    _write_items(data_dir / "dishes.json", [_builtin("hongshaorou", "红烧肉", ("lunch",))])
    _write_items(
        overlay_dir / "dishes_overlay.json",
        [{"id": "hongshaorou", "name": "红烧肉（改良）"}],
    )
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()

    items = book.all_dishes()
    assert [item["id"] for item in items] == ["hongshaorou"]
    assert items[0]["name"] == "红烧肉（改良）"
    assert items[0]["source"] == "builtin"  # 同 id 覆盖不改变来源
    assert items[0]["meals"] == ["lunch"]  # overlay 未提供的字段保留内置值
    assert not log.warnings()


def test_dishbook_load_appends_user_item_from_overlay(plugin, monkeypatch):
    base_dir, data_dir, overlay_dir = plugin
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", _RecordingLogger())
    _write_items(data_dir / "dishes.json", [_builtin("hongshaorou", "红烧肉")])
    _write_items(
        overlay_dir / "dishes_overlay.json",
        [
            {
                "id": "user_abc12345",
                "name": "自制盖饭",
                "meals": ["dinner"],
                "image": "",
                "aliases": [],
                "hidden": False,
                "source": "user",
            }
        ],
    )
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()

    items = {item["id"]: item for item in book.all_dishes()}
    assert set(items) == {"hongshaorou", "user_abc12345"}
    assert items["user_abc12345"]["source"] == "user"
    assert items["user_abc12345"]["meals"] == ["dinner"]


def test_dishbook_missing_overlay_degrades_to_builtin_with_warning(plugin, monkeypatch):
    base_dir, data_dir, overlay_dir = plugin
    log = _RecordingLogger()
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", log)
    _write_items(data_dir / "dishes.json", [_builtin("hongshaorou", "红烧肉")])
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()  # overlay 不存在：不抛

    assert len(book.all_dishes()) == 1
    assert any("用户菜单缺失" in msg for msg in log.warnings())


def test_dishbook_corrupt_overlay_degrades_to_empty_with_reason(plugin, monkeypatch):
    base_dir, data_dir, overlay_dir = plugin
    log = _RecordingLogger()
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", log)
    _write_items(data_dir / "dishes.json", [_builtin("hongshaorou", "红烧肉")])
    (overlay_dir / "dishes_overlay.json").write_text("{不是 JSON", encoding="utf-8")
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()  # 损坏：不抛

    assert [item["id"] for item in book.all_dishes()] == ["hongshaorou"]
    assert any("不是合法 JSON" in msg for msg in log.warnings())


def test_dishbook_missing_builtin_degrades_to_empty_list(plugin, monkeypatch):
    base_dir, data_dir, overlay_dir = plugin
    log = _RecordingLogger()
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", log)
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()

    assert book.all_dishes() == []
    assert book.dishes_for(None) == []
    assert any("内置菜单缺失" in msg for msg in log.warnings())


def test_dishbook_overlay_hidden_flag_hides_builtin(plugin, monkeypatch):
    base_dir, data_dir, overlay_dir = plugin
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", _RecordingLogger())
    _write_items(data_dir / "dishes.json", [_builtin("hongshaorou", "红烧肉")])
    _write_items(overlay_dir / "dishes_overlay.json", [{"id": "hongshaorou", "hidden": True}])
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()

    assert len(book.all_dishes()) == 1  # 管理页仍能看到
    assert book.all_dishes()[0]["hidden"] is True
    assert book.dishes_for(None) == []  # 抽取时看不到
    assert book.dishes_for("lunch") == []


def test_dishbook_bad_records_are_skipped_with_reason(plugin, monkeypatch):
    base_dir, data_dir, overlay_dir = plugin
    log = _RecordingLogger()
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", log)
    _write_items(
        data_dir / "dishes.json",
        [
            _builtin("ok_dish", "好菜"),
            {"name": "没有 id"},
            {"id": "no_meals", "name": "没餐次", "meals": []},
            "不是对象",
        ],
    )
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()

    assert [item["id"] for item in book.all_dishes()] == ["ok_dish"]
    assert any("条记录被跳过" in msg for msg in log.warnings())


# --------------------------------------------------------------- 查询口径


def test_dishbook_dishes_for_filters_meal_and_hidden(plugin, monkeypatch):
    base_dir, data_dir, overlay_dir = plugin
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", _RecordingLogger())
    _write_items(
        data_dir / "dishes.json",
        [
            _builtin("a", "早餐菜", ("breakfast",)),
            _builtin("b", "午餐菜", ("lunch",), hidden=True),
            _builtin("c", "通吃菜", ("breakfast", "lunch")),
        ],
    )
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()

    assert {item["id"] for item in book.dishes_for("breakfast")} == {"a", "c"}
    assert [item["id"] for item in book.dishes_for("lunch")] == ["c"]
    assert {item["id"] for item in book.dishes_for(None)} == {"a", "c"}
    assert book.dishes_for("dinner") == []


@pytest.mark.parametrize("bad_meal", ["brunch", "", "BREAKFAST", "  lunch  ", 123, ["lunch"]])
def test_dishbook_dishes_for_rejects_illegal_meal(plugin, monkeypatch, bad_meal):
    base_dir, data_dir, overlay_dir = plugin
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", _RecordingLogger())
    _write_items(data_dir / "dishes.json", [_builtin("a", "菜", ("lunch",))])
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()

    with pytest.raises(ValueError) as excinfo:
        book.dishes_for(bad_meal)
    assert "非法餐次" in str(excinfo.value)


def test_dishbook_returned_items_are_copies(plugin, monkeypatch):
    base_dir, data_dir, overlay_dir = plugin
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", _RecordingLogger())
    _write_items(data_dir / "dishes.json", [_builtin("a", "菜", ("lunch",), aliases=["x"])])
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()

    snapshot = book.all_dishes()
    snapshot[0]["name"] = "被改了"
    snapshot[0]["meals"].append("dinner")
    snapshot[0]["aliases"].append("y")
    assert book.all_dishes()[0]["name"] == "菜"
    assert book.all_dishes()[0]["meals"] == ["lunch"]
    assert book.all_dishes()[0]["aliases"] == ["x"]


def test_dishbook_counts_by_meal_excludes_hidden(plugin, monkeypatch):
    base_dir, data_dir, overlay_dir = plugin
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", _RecordingLogger())
    _write_items(
        data_dir / "dishes.json",
        [
            _builtin("a", "早餐", ("breakfast",)),
            _builtin("b", "隐藏早餐", ("breakfast",), hidden=True),
            _builtin("c", "通吃", ("breakfast", "lunch")),
        ],
    )
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()

    assert book.counts_by_meal() == {"breakfast": 2, "lunch": 1, "dinner": 0, "latenight": 0}


# --------------------------------------------------------------- 新增/删除


def test_dishbook_add_user_dish_persists_and_returns_item(plugin, monkeypatch):
    base_dir, data_dir, overlay_dir = plugin
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", _RecordingLogger())
    _write_items(data_dir / "dishes.json", [_builtin("hongshaorou", "红烧肉")])
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()

    created = book.add_user_dish("  自制盖饭  ", ["dinner", "latenight"])

    assert created["name"] == "自制盖饭"
    assert created["meals"] == ["dinner", "latenight"]
    assert created["source"] == "user"
    assert created["image"] == ""
    assert created["hidden"] is False
    assert created["id"].startswith("user_")

    overlay = json.loads((overlay_dir / "dishes_overlay.json").read_text(encoding="utf-8"))
    assert overlay["version"] == 1
    assert [item["id"] for item in overlay["items"]] == [created["id"]]
    assert overlay["items"][0]["name"] == "自制盖饭"


@pytest.mark.parametrize(
    "name, meals, reason",
    [
        ("", ["lunch"], "菜名不能为空"),
        ("   ", ["lunch"], "菜名不能为空"),
        ("超" * 25, ["lunch"], "菜名过长"),
        ("正常菜", [], "至少选择一个餐次"),
        ("正常菜", ["brunch"], "非法餐次"),
        ("正常菜", "lunch", "餐次必须是列表"),
    ],
)
def test_dishbook_add_user_dish_rejects_invalid_input(plugin, monkeypatch, name, meals, reason):
    base_dir, data_dir, overlay_dir = plugin
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", _RecordingLogger())
    _write_items(data_dir / "dishes.json", [_builtin("hongshaorou", "红烧肉")])
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()

    with pytest.raises(ValueError) as excinfo:
        book.add_user_dish(name, meals)
    assert reason in str(excinfo.value)
    assert [item["name"] for item in book.all_dishes()] == ["红烧肉"]  # 未写入任何记录
    assert not (overlay_dir / "dishes_overlay.json").exists()


@pytest.mark.parametrize("dup_name", ["红烧肉", "  红烧肉 ", "红烧肉\u3000"])
def test_dishbook_add_user_dish_rejects_duplicate_name(plugin, monkeypatch, dup_name):
    base_dir, data_dir, overlay_dir = plugin
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", _RecordingLogger())
    _write_items(data_dir / "dishes.json", [_builtin("hongshaorou", "红烧肉")])
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()

    with pytest.raises(ValueError) as excinfo:
        book.add_user_dish(dup_name, ["lunch"])
    assert "菜名重复" in str(excinfo.value)


def test_dishbook_duplicate_check_normalizes_case_and_fullwidth(plugin, monkeypatch):
    base_dir, data_dir, overlay_dir = plugin
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", _RecordingLogger())
    _write_items(data_dir / "dishes.json", [_builtin("pizza", "Pizza")])
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()

    with pytest.raises(ValueError) as excinfo:
        book.add_user_dish("ｐｉｚｚａ", ["dinner"])  # 全角 + 大小写归一后同名
    assert "菜名重复" in str(excinfo.value)


def test_dishbook_remove_builtin_only_hides(plugin, monkeypatch):
    base_dir, data_dir, overlay_dir = plugin
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", _RecordingLogger())
    _write_items(data_dir / "dishes.json", [_builtin("hongshaorou", "红烧肉")])
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()

    book.remove_user_dish("hongshaorou")

    assert len(book.all_dishes()) == 1
    assert book.all_dishes()[0]["hidden"] is True
    assert book.dishes_for(None) == []
    overlay = json.loads((overlay_dir / "dishes_overlay.json").read_text(encoding="utf-8"))
    assert overlay["items"] == [{"id": "hongshaorou", "hidden": True}]


def test_dishbook_remove_user_dish_deletes_physically(plugin, monkeypatch):
    base_dir, data_dir, overlay_dir = plugin
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", _RecordingLogger())
    _write_items(data_dir / "dishes.json", [_builtin("hongshaorou", "红烧肉")])
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()
    created = book.add_user_dish("自制盖饭", ["dinner"])

    book.remove_user_dish(created["id"])

    assert [item["id"] for item in book.all_dishes()] == ["hongshaorou"]
    overlay = json.loads((overlay_dir / "dishes_overlay.json").read_text(encoding="utf-8"))
    assert overlay["items"] == []


def test_dishbook_remove_unknown_id_raises(plugin, monkeypatch):
    base_dir, data_dir, overlay_dir = plugin
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", _RecordingLogger())
    _write_items(data_dir / "dishes.json", [_builtin("hongshaorou", "红烧肉")])
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()

    with pytest.raises(ValueError) as excinfo:
        book.remove_user_dish("不存在")
    assert "菜品不存在" in str(excinfo.value)


def test_dishbook_set_hidden_and_restore(plugin, monkeypatch):
    base_dir, data_dir, overlay_dir = plugin
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", _RecordingLogger())
    _write_items(data_dir / "dishes.json", [_builtin("hongshaorou", "红烧肉")])
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()

    book.set_hidden("hongshaorou", True)
    assert book.dishes_for(None) == []
    book.set_hidden("hongshaorou", False)
    assert len(book.dishes_for(None)) == 1


# --------------------------------------------------------------- 原子写


def test_dishbook_overlay_remains_parsable_and_leaves_no_temp_file(plugin, monkeypatch):
    base_dir, data_dir, overlay_dir = plugin
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", _RecordingLogger())
    _write_items(data_dir / "dishes.json", [_builtin("hongshaorou", "红烧肉")])
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()
    for index in range(3):
        book.add_user_dish(f"测试菜{index}", ["dinner"])

    overlay_path = overlay_dir / "dishes_overlay.json"
    payload = json.loads(overlay_path.read_text(encoding="utf-8"))
    assert payload["version"] == 1
    assert len(payload["items"]) == 3
    leftovers = [p.name for p in overlay_dir.iterdir() if p.name.startswith(".dishes_overlay.json.")]
    assert leftovers == []


def test_dishbook_write_failure_rolls_back_and_warns(plugin, monkeypatch):
    base_dir, data_dir, overlay_dir = plugin
    log = _RecordingLogger()
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", log)
    _write_items(data_dir / "dishes.json", [_builtin("hongshaorou", "红烧肉")])
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()

    def boom(*args, **kwargs):
        raise OSError("磁盘已满（模拟）")

    monkeypatch.setattr(book, "_atomic_write", boom)
    with pytest.raises(OSError):
        book.add_user_dish("写不进去的菜", ["lunch"])

    assert [item["name"] for item in book.all_dishes()] == ["红烧肉"]
    assert any("新增菜品写入失败，已回滚" in msg for msg in log.warnings())


def test_dishbook_save_overlay_self_check_refuses_broken_json(plugin, monkeypatch):
    base_dir, data_dir, overlay_dir = plugin
    log = _RecordingLogger()
    import src.dishbook as dishbook_module

    monkeypatch.setattr(dishbook_module, "logger", log)
    _write_items(data_dir / "dishes.json", [_builtin("hongshaorou", "红烧肉")])
    book = DishBook(base_dir, data_dir, overlay_dir=overlay_dir)
    book.load()
    book.add_user_dish("正常菜", ["lunch"])
    before = (overlay_dir / "dishes_overlay.json").read_text(encoding="utf-8")

    def broken_dumps(*args, **kwargs):
        return "{ 坏掉的 JSON"

    monkeypatch.setattr(dishbook_module.json, "dumps", broken_dumps)
    with pytest.raises(ValueError):
        book.save_overlay()

    assert (overlay_dir / "dishes_overlay.json").read_text(encoding="utf-8") == before
    assert any("序列化自检失败" in msg for msg in log.warnings())


# --------------------------------------------------------------- 文案


def test_dishbook_advice_line_covers_four_meals_without_ai_cliches():
    banned = ("首先", "其次", "综上")
    for meal in MEALS:
        lines = {advice_line(meal, name) for name in ("红烧肉", "小笼包", "烧烤", "盖饭", "粥")}
        assert len(lines) >= 4, f"{meal} 模板不足 4 句：{lines}"
        for line in lines:
            assert "红烧肉" in line or any(word in line for word in ("小笼包", "烧烤", "盖饭", "粥"))
            for word in banned:
                assert word not in line


def test_dishbook_advice_line_is_pure_and_rejects_bad_meal():
    first = advice_line("lunch", "红烧肉")
    assert first == advice_line("lunch", "红烧肉")
    assert "{name}" not in first
    with pytest.raises(ValueError):
        advice_line("brunch", "红烧肉")


# --------------------------------------------------------------- 归一化


def test_dishbook_normalizers_fold_fullwidth_and_case():
    assert normalize_text("　红烧 肉　") == "红烧 肉"
    assert normalize_text("Pizza") == normalize_text("ｐｉｚｚａ")
    assert normalize_slug("tieban niurou") == "tieban_niurou"
    assert normalize_slug("铁板牛肉") == "铁板牛肉"
    assert normalize_slug("  ..///  ") == ""


# --------------------------------------------------------------- 真实数据


def test_dishbook_builtin_menu_shape_is_frozen_contract():
    data = json.loads((PLUGIN_ROOT / "data" / "dishes.json").read_text(encoding="utf-8"))
    assert data["version"] == 1
    items = data["items"]
    assert len(items) == 96
    ids = [item["id"] for item in items]
    assert len(set(ids)) == len(ids)
    for item in items:
        assert set(item) == {"id", "name", "meals", "image", "aliases", "hidden", "source"}
        assert item["source"] == "builtin"
        assert item["hidden"] is False
        # image 允许为空串（无图）或纯文件名（有图），但绝不允许路径片段
        assert isinstance(item["image"], str)
        assert item["image"] == "" or IMAGE_NAME_RE.match(item["image"]), item["image"]
        assert item["meals"] and set(item["meals"]) <= set(MEALS)
        assert isinstance(item["aliases"], list)
        assert item["id"] == normalize_slug(item["id"])


def test_dishbook_builtin_menu_matches_plan_counts(tmp_path):
    plan = json.loads((PLUGIN_ROOT / "tests" / "fixtures" / "dish_plan.json").read_text(encoding="utf-8"))
    # 必须注入临时 overlay 目录：否则会写进仓库的真实 plugin_data
    book = DishBook(PLUGIN_ROOT, PLUGIN_ROOT / "data", overlay_dir=tmp_path / "overlay")
    book.load()

    assert len(book.all_dishes()) == len(plan["items"]) == 96
    counts = book.counts_by_meal()
    assert counts == {"breakfast": 28, "lunch": 31, "dinner": 23, "latenight": 14}
    assert {item["name"] for item in book.dishes_for(None)} == {
        item["name"] for item in plan["items"]
    }


# --------------------------------------------------------------- 图片映射


def _loaded_dishes_and_gallery() -> tuple[list, dict]:
    dishes = json.loads((PLUGIN_ROOT / "data" / "dishes.json").read_text(encoding="utf-8"))
    gallery_path = PLUGIN_ROOT / "data" / "gallery.json"
    gallery = (
        json.loads(gallery_path.read_text(encoding="utf-8"))
        if gallery_path.exists()
        else {"version": 1, "items": {}}
    )
    return dishes["items"], gallery["items"]


def test_dishbook_image_count_equals_gallery_entries():
    """① 内置菜单里有图的条数必须等于 gallery.json 登记的条数（一一对应，不多不少）。"""
    items, gallery_items = _loaded_dishes_and_gallery()
    if not gallery_items:
        pytest.skip("data/gallery.json 尚未落地（由图库队友产出），先跳过图片映射自检")

    with_image = [item for item in items if item["image"]]
    assert len(with_image) == len(gallery_items), (
        f"有图菜品 {len(with_image)} 条，gallery 登记 {len(gallery_items)} 条"
    )

    # 双向一射：每条 image 都在 gallery 里登记，每条 gallery 条目都被某道菜用上
    assert {item["image"] for item in with_image} == set(gallery_items)
    # 文件名与 gallery 的 dish 字段必须指向同一道菜（防止张冠李戴）
    by_name = {item["name"]: item["image"] for item in items}
    for filename, meta in gallery_items.items():
        assert meta.get("dish") in by_name, f"{filename} 的 dish 字段不是菜单里的菜：{meta.get('dish')!r}"
        assert by_name[meta["dish"]] == filename, (
            f"{meta['dish']} 映射到 {by_name[meta['dish']]!r}，但 gallery 记的是 {filename!r}"
        )


def test_dishbook_image_files_exist_on_disk():
    """② 每条非空 image 指向的文件必须在 assets/foods/ 下真实存在且非空。"""
    items, gallery_items = _loaded_dishes_and_gallery()
    if not gallery_items:
        pytest.skip("data/gallery.json 尚未落地（由图库队友产出），先跳过图片映射自检")

    missing = []
    empty_files = []
    for item in items:
        image = item["image"]
        if not image:
            continue
        path = PLUGIN_ROOT / "assets" / "foods" / image
        if not path.is_file():
            missing.append(f"{item['id']}:{image}")
        elif path.stat().st_size <= 0:
            empty_files.append(f"{item['id']}:{image}")
    assert missing == [], f"这些菜品声明的图片文件不存在：{missing}"
    assert empty_files == [], f"这些图片文件是空文件：{empty_files}"


def test_dishbook_image_values_are_empty_or_plain_filename():
    """③ image 值只能是空串或纯文件名（正则 `^[a-z0-9_]+\\.(jpg|jpeg|png)$`）。"""
    items, _gallery = _loaded_dishes_and_gallery()

    for item in items:
        image = item["image"]
        assert isinstance(image, str), f"{item['id']} 的 image 不是字符串：{image!r}"
        if image == "":
            continue  # 无图菜品，合法
        assert IMAGE_NAME_RE.match(image), f"{item['id']} 的 image 不合命名规范：{image!r}"
        assert "/" not in image and "\\" not in image and ".." not in image, (
            f"{item['id']} 的 image 含路径片段：{image!r}"
        )


def test_dishbook_empty_image_dishes_are_not_in_has_image_branch(tmp_path):
    """④ 空 image 的菜品不得进入「有图」分支（dishes.json 侧口径，供 task-3 的 has_image 对齐）。"""
    items, _gallery = _loaded_dishes_and_gallery()

    has_image = [item["id"] for item in items if item["image"]]
    no_image = [item["id"] for item in items if not item["image"]]
    assert len(has_image) + len(no_image) == 96
    assert set(has_image) & set(no_image) == set()
    assert len(no_image) == 96 - len(_gallery), (
        f"无图菜品应为 96 - {len(_gallery)} 道，实际 {len(no_image)} 道：{no_image}"
    )

    # 空 image 的条目在 DishBook 里也必须原样是空串，不得被补成 None 或文件名
    # 同样注入临时 overlay 目录，避免污染仓库真实数据目录
    book = DishBook(PLUGIN_ROOT, PLUGIN_ROOT / "data", overlay_dir=tmp_path / "overlay")
    book.load()
    for item in book.all_dishes():
        if item["id"] in no_image:
            assert item["image"] == "", f"{item['id']} 的空 image 被改写成 {item['image']!r}"


# --------------------------------------------------------------- 失败留痕

def test_logger_comes_only_from_astrbot_api():
    """日志记录器必须且只能从 astrbot.api 导入：src/ 与 main.py 禁止 import logging / logging.getLogger。"""
    import ast

    offenders = []
    for path in [PLUGIN_ROOT / "main.py", *sorted((PLUGIN_ROOT / "src").glob("*.py"))]:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "logging" or alias.name.startswith("logging."):
                        offenders.append(f"{path.name}:{node.lineno} import logging")
            elif isinstance(node, ast.ImportFrom) and node.module == "logging":
                offenders.append(f"{path.name}:{node.lineno} from logging import ...")
            elif isinstance(node, ast.Attribute) and node.attr == "getLogger":
                offenders.append(f"{path.name}:{node.lineno} .getLogger")
    assert not offenders, offenders


def test_logger_is_the_real_astrbot_api_logger():
    """三个 src 模块的 logger 就是 astrbot.api.logger 本身（不是标准库 logger 代理）。"""
    from astrbot.api import logger as real_logger
    import src.dishbook as dishbook
    import src.gallery as gallery
    import src.picker as picker

    assert dishbook.logger is real_logger
    assert gallery.logger is real_logger
    assert picker.logger is real_logger


# --------------------------------------------------- 未加载实例不得写盘（数据安全）
def test_save_overlay_refuses_when_not_loaded(tmp_path):
    """没 load() 的实例保存 = 用空内存态覆盖盘上用户菜单。

    audit-dishbook 严重 1 的最小复现：main.py 的 load() 兜底分支拿到一个
    未加载的 DishBook，管理页再调一次 add_user_dish，2 道用户菜被抹成 1 道。
    """
    overlay = tmp_path / "overlay"
    overlay.mkdir()
    target = overlay / "dishes_overlay.json"

    # 先造一个「用户已有 2 道菜」的真实落盘
    seeded = DishBook(PLUGIN_ROOT, PLUGIN_ROOT / "data", overlay_dir=overlay)
    seeded.load()
    seeded.add_user_dish(name="用户真菜甲", meals=["lunch"])
    seeded.add_user_dish(name="用户真菜乙", meals=["dinner"])
    before = json.loads(target.read_text(encoding="utf-8"))["items"]
    assert len(before) == 2

    # 未加载的实例：写入必须被拒绝，且盘上文件一个字节都不能变
    raw_text = target.read_text(encoding="utf-8")
    blind = DishBook(PLUGIN_ROOT, PLUGIN_ROOT / "data", overlay_dir=overlay)
    assert blind.loaded is False
    with pytest.raises(RuntimeError):
        blind.save_overlay()
    assert target.read_text(encoding="utf-8") == raw_text, "被拒绝的写入仍然改了盘上文件"
    assert len(json.loads(target.read_text(encoding="utf-8"))["items"]) == 2


def test_add_user_dish_on_unloaded_book_never_reaches_disk(tmp_path):
    """写入路径整条链：未加载实例哪怕被 add/remove/set_hidden 调用也不会落盘。"""
    overlay = tmp_path / "overlay"
    overlay.mkdir()
    target = overlay / "dishes_overlay.json"

    seeded = DishBook(PLUGIN_ROOT, PLUGIN_ROOT / "data", overlay_dir=overlay)
    seeded.load()
    seeded.add_user_dish(name="老菜甲", meals=["lunch"])
    on_disk = json.loads(target.read_text(encoding="utf-8"))["items"]

    blind = DishBook(PLUGIN_ROOT, PLUGIN_ROOT / "data", overlay_dir=overlay)
    with pytest.raises(RuntimeError):
        blind.add_user_dish(name="兜底实例加的菜", meals=["lunch"])
    assert json.loads(target.read_text(encoding="utf-8"))["items"] == on_disk, (
        "未加载实例的写入落到了盘上"
    )


# --------------------------------------- 结构合法但字段全废的 overlay 必须判不可用
@pytest.mark.parametrize(
    "payload",
    [
        {"version": 1, "items": [{}]},
        {"version": 1, "items": [{"id": "x"}]},
        {"version": 1, "items": [{"id": ""}, {"name": ""}]},
        {"version": 1, "items": [{"id": "y", "meals": ["不存在"]}]},
        [{"id": "w"}],
        [{}],
    ],
)
def test_structurally_valid_but_empty_after_clean_is_not_usable(tmp_path, payload):
    """audit-dishbook 严重 2：元素都是 dict，但一条都清洗不出菜，旧数据被永久挡掉。"""
    target = tmp_path / "dishes_overlay.json"
    target.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    book = DishBook(
        PLUGIN_ROOT,
        PLUGIN_ROOT / "data",
        overlay_dir=tmp_path,
    )
    assert book._overlay_is_usable(target) is False, (
        f"{payload} 被判成可用，旧位置用户菜将永久读不到"
    )


def test_overlay_with_any_usable_record_stays_usable(tmp_path):
    """反向：只要有一条真能清洗出来，就必须判可用（不能矫枉过正挡掉好数据）。"""
    target = tmp_path / "dishes_overlay.json"
    target.write_text(
        json.dumps(
            {"version": 1, "items": [{"id": "x"}, {"id": "ok_1", "name": "好菜", "meals": ["lunch"]}]},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    book = DishBook(PLUGIN_ROOT, PLUGIN_ROOT / "data", overlay_dir=tmp_path)
    assert book._overlay_is_usable(target) is True
