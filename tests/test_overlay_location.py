"""S3 回归：用户菜单必须落在插件目录之外，且迁移必须原子、幂等、可重试。

第二轮复审指出：这些行为原先零用例覆盖，把 resolve_overlay_dir 改回
插件内目录，379 个用例仍全绿。本文件专门锁住该行为。
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT))

import src.dishbook as dishbook  # noqa: E402
from src.dishbook import DishBook, resolve_overlay_dir  # noqa: E402


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_resolve_overlay_dir_prefers_framework_data_dir(monkeypatch, tmp_path):
    """StarTools 可用时，overlay 必须落在框架数据目录，而不是插件内 data/。"""
    fake_plugin_data = tmp_path / "plugin_data" / "astrbot_plugin_eat_what"
    fake_plugin_data.mkdir(parents=True)

    monkeypatch.setattr(
        dishbook, "_framework_plugin_data_dir", lambda: fake_plugin_data, raising=False
    )
    resolved = resolve_overlay_dir(None, tmp_path / "plugin_data_inner")
    assert Path(resolved) == fake_plugin_data, (
        "用户菜单落在插件目录内会让框架升级 remove_dir 把用户新增的菜一起删掉"
    )


def test_resolve_overlay_dir_falls_back_with_warning(monkeypatch, tmp_path, caplog):
    """拿不到框架目录时必须回落插件内 data/，且必须留下 warning（不能静默）。"""
    def boom():
        raise RuntimeError("模拟 StarTools 不可用")

    monkeypatch.setattr(dishbook, "_framework_plugin_data_dir", boom, raising=False)
    inner = tmp_path / "inner"
    inner.mkdir()
    import logging

    with caplog.at_level(logging.WARNING):
        resolved = resolve_overlay_dir(None, inner)
    assert Path(resolved) == inner
    assert any("回落" in r.message or "回落" in str(r.msg) for r in caplog.records), (
        "回落必须留 warning，否则线上无从得知用户数据会随升级丢失"
    )


def test_explicit_overlay_dir_wins(tmp_path):
    """显式传入 overlay_dir 时不得去问框架（测试隔离依赖这一点）。"""
    inner = tmp_path / "inner"
    explicit = tmp_path / "explicit"
    inner.mkdir()
    explicit.mkdir()
    assert resolve_overlay_dir(explicit, inner) == explicit


def test_migrate_is_idempotent_and_keeps_legacy(tmp_path):
    """连跑两次：第二次不再迁移，新位置内容不变，旧文件保留。"""
    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()

    legacy = data_dir / dishbook.OVERLAY_FILENAME
    legacy.write_text(
        json.dumps({"version": 1, "items": [{"id": "user_1", "name": "用户珍视的菜", "meals": ["lunch"], "image": "", "hidden": False, "source": "user"}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    legacy_sha = _sha(legacy)

    book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    assert book.migrate_overlay() is True
    target = new_dir / dishbook.OVERLAY_FILENAME
    assert target.exists()
    first_sha = _sha(target)

    book2 = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    assert book2.migrate_overlay() is False, "第二次迁移必须返回 False（幂等）"
    assert _sha(target) == first_sha, "新位置数据不得被二次迁移改写"
    assert legacy.exists() and _sha(legacy) == legacy_sha, "旧文件必须保留"


def test_migrate_does_not_overwrite_existing_new_data(tmp_path):
    """新位置已有合法数据时，绝不能拿旧文件覆盖。"""
    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()

    (data_dir / dishbook.OVERLAY_FILENAME).write_text(
        json.dumps({"version": 1, "items": []}), encoding="utf-8"
    )
    target = new_dir / dishbook.OVERLAY_FILENAME
    target.write_text(
        json.dumps({"version": 1, "items": [{"id": "user_9", "name": "新位置已有", "meals": ["dinner"], "image": "", "hidden": False, "source": "user"}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    before = _sha(target)

    book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    assert book.migrate_overlay() is False
    assert _sha(target) == before


def test_migrate_retries_when_target_is_corrupt(tmp_path):
    """上次迁移被中断留下坏文件时，必须能重试成功，而不是永久放弃。"""
    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()

    (data_dir / dishbook.OVERLAY_FILENAME).write_text(
        json.dumps({"version": 1, "items": [{"id": "user_1", "name": "用户珍视的菜", "meals": ["lunch"], "image": "", "hidden": False, "source": "user"}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    target = new_dir / dishbook.OVERLAY_FILENAME
    target.write_text('{"version": 1, "items": [{"id": "user_1"', encoding="utf-8")  # 截断的坏 JSON

    book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    assert book.migrate_overlay() is True, "坏目标必须允许重试，否则用户的菜永久消失"
    parsed = json.loads(target.read_text(encoding="utf-8"))
    assert parsed["items"], "重试后新位置应是完整数据"
    assert not (new_dir / (dishbook.OVERLAY_FILENAME + ".migrating")).exists(), (
        "迁移临时文件必须清理干净"
    )


def test_user_data_survives_plugin_dir_deletion(tmp_path):
    """模拟框架升级删掉插件目录：用户新增的菜必须还在。"""
    import shutil as _shutil

    plugin_dir = tmp_path / "astrbot_plugin_eat_what"
    (plugin_dir / "data").mkdir(parents=True)
    _shutil.copy(PLUGIN_ROOT / "data" / "dishes.json", plugin_dir / "data" / "dishes.json")

    framework_data = tmp_path / "plugin_data" / "astrbot_plugin_eat_what"
    book = DishBook(plugin_dir, plugin_dir / "data", overlay_dir=framework_data)
    book.load()
    before = len(book.all_dishes())
    added = book.add_user_dish("审计升级验证菜", ["lunch"])

    names_before = {d["name"] for d in book.all_dishes()}
    assert added["name"] in names_before

    # 框架升级：整个插件目录被删
    _shutil.rmtree(plugin_dir)
    assert not plugin_dir.exists()

    # 模拟重新解包插件（内置数据回来），用户数据处理在新位置
    (plugin_dir / "data").mkdir(parents=True)
    _shutil.copy(PLUGIN_ROOT / "data" / "dishes.json", plugin_dir / "data" / "dishes.json")
    book2 = DishBook(plugin_dir, plugin_dir / "data", overlay_dir=framework_data)
    book2.load()
    names_after = {d["name"] for d in book2.all_dishes()}
    assert added["name"] in names_after, (
        "升级删掉插件目录后用户菜品必须仍在（这正是 S3 要防的）"
    )
    assert len(book2.all_dishes()) == before + 1


def test_migrate_overwrites_empty_target_file(tmp_path):
    """空目标文件必须被视为「上次没写成」并重试，否则用户菜静默消失。

    这是第三轮复审抓到的丢数据路径：_overlay_is_usable 曾把空文件判成可用，
    迁移永久跳过，load() 只读新位置 → 用户旧菜单一条都读不到。
    """
    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()

    (data_dir / dishbook.OVERLAY_FILENAME).write_text(
        json.dumps({"version": 1, "items": [{"id": "user_1", "name": "用户珍视的菜", "meals": ["lunch"], "image": "", "hidden": False, "source": "user"}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    target = new_dir / dishbook.OVERLAY_FILENAME
    target.write_bytes(b"")  # 0 字节

    book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    assert book.migrate_overlay() is True, "空目标必须触发重新迁移"
    assert target.stat().st_size > 0
    book.load()
    assert "用户珍视的菜" in {d["name"] for d in book.all_dishes()}, "用户菜品不能消失"


def test_migrate_overwrites_whitespace_only_target(tmp_path):
    """只含空白的 3 字节目标文件同样是坏文件，必须重试。"""
    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()

    (data_dir / dishbook.OVERLAY_FILENAME).write_text(
        json.dumps({"version": 1, "items": [{"id": "user_1", "name": "空白目标菜", "meals": ["dinner"], "image": "", "hidden": False, "source": "user"}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    target = new_dir / dishbook.OVERLAY_FILENAME
    target.write_text("   \n", encoding="utf-8")

    book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    assert book.migrate_overlay() is True
    book.load()
    assert "空白目标菜" in {d["name"] for d in book.all_dishes()}


def test_load_falls_back_to_legacy_when_new_location_missing(tmp_path, caplog, monkeypatch):
    """迁移没成功（新位置没有文件）时，load() 必须回落读旧位置，不能丢用户菜。"""
    import logging

    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()

    (data_dir / dishbook.OVERLAY_FILENAME).write_text(
        json.dumps({"version": 1, "items": [{"id": "user_1", "name": "回落可见菜", "meals": ["lunch"], "image": "", "hidden": False, "source": "user"}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    # load() 内部会先尝试迁移；这里让迁移必然失败，才能走到回落分支。
    def boom(src, dst):
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(dishbook.os, "replace", boom)
    with caplog.at_level(logging.WARNING):
        book.load()
    assert "回落可见菜" in {d["name"] for d in book.all_dishes()}, (
        "新位置缺失时必须回落旧位置，否则用户的菜凭空消失"
    )
    assert any("回落" in r.getMessage() for r in caplog.records), (
        "回落必须留 warning，否则线上无从得知读的是旧位置"
    )


def test_migration_uses_atomic_replace(tmp_path, monkeypatch):
    """迁移必须走 os.replace（原子），否则中途被杀会留下半个文件且永不再迁移。"""
    calls = {"n": 0}
    real_replace = dishbook.os.replace

    def counting_replace(src, dst):
        calls["n"] += 1
        return real_replace(src, dst)

    monkeypatch.setattr(dishbook.os, "replace", counting_replace)

    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()
    (data_dir / dishbook.OVERLAY_FILENAME).write_text(
        json.dumps({"version": 1, "items": []}), encoding="utf-8"
    )

    book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    assert book.migrate_overlay() is True
    assert calls["n"] == 1, "迁移必须经 os.replace 原子落盘"


def test_migration_failure_keeps_user_data_readable(tmp_path, monkeypatch):
    """迁移抛异常时，用户数据仍必须能被读到（走回落路径）。"""
    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()
    (data_dir / dishbook.OVERLAY_FILENAME).write_text(
        json.dumps({"version": 1, "items": [{"id": "user_1", "name": "迁移失败也要能吃的菜", "meals": ["dinner"], "image": "", "hidden": False, "source": "user"}]}, ensure_ascii=False),
        encoding="utf-8",
    )

    def boom(src, dst):
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(dishbook.os, "replace", boom)
    book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    assert book.migrate_overlay() is False
    book.load()
    assert "迁移失败也要能吃的菜" in {d["name"] for d in book.all_dishes()}, (
        "迁移失败不能导致用户菜品消失"
    )


# =====================================================================
# audit-4 整改：迁移失败时仍丢数据（问题 1）+ 删文件等于清空却会复活（问题 2）
#
# 问题 1 的成因：load() 的回落条件只判 `not overlay_source.exists()`。
# 「新位置是 0 字节 / 纯空白 / 坏 JSON，且迁移失败（只读盘/权限不足/磁盘满）」
# 这三种组合下，新位置存在但不可用，load() 于是照读那个坏文件 → 用户 overlay 0 条
# → 用户菜静默消失。修法：回落条件改成「新位置不存在 **或** 不可用」，
# 并复用同一个 _overlay_is_usable() 判定。
# =====================================================================

#: 问题 1 的三种「新位置存在但不可用」形态，与 audit-4 实测矩阵一一对应
UNUSABLE_OVERLAY_CONTENT = (
    ("0字节", b""),
    ("纯空白", b"   \n"),
    ("坏JSON", b'{"version": 1, "items": ['),
)


def _write_legacy_user_dish(data_dir: Path, name: str) -> Path:
    """在插件目录旧位置写一条用户菜，返回旧文件路径。"""
    legacy = data_dir / dishbook.OVERLAY_FILENAME
    legacy.write_text(
        json.dumps(
            {
                "version": 1,
                "items": [
                    {
                        "id": "user_1",
                        "name": name,
                        "meals": ["lunch"],
                        "image": "",
                        "hidden": False,
                        "source": "user",
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return legacy


def _break_migration(monkeypatch):
    """让迁移必然失败（模拟只读盘 / 权限不足 / 磁盘满）。"""

    def boom(src, dst):
        raise OSError(13, "Permission denied")

    monkeypatch.setattr(dishbook.os, "replace", boom)


@pytest.mark.parametrize(
    "label,content", UNUSABLE_OVERLAY_CONTENT, ids=[c[0] for c in UNUSABLE_OVERLAY_CONTENT]
)
def test_load_falls_back_when_new_overlay_unusable_and_migration_failed(
    tmp_path, monkeypatch, caplog, label, content
):
    """问题 1：新位置存在但不可用 + 迁移失败 → 用户菜必须仍然可见。

    audit-4 实测：这三种组合修复前用户菜全为空（合并后 0 道）。
    只判 exists() 的回落条件会把这个坏文件当成权威数据源。
    """
    import logging

    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()

    _write_legacy_user_dish(data_dir, "用户珍视的菜")
    (new_dir / dishbook.OVERLAY_FILENAME).write_bytes(content)
    _break_migration(monkeypatch)

    book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    with caplog.at_level(logging.WARNING):
        book.load()

    names = {d["name"] for d in book.all_dishes()}
    assert "用户珍视的菜" in names, (
        f"新位置{label}且迁移失败时，load() 仍读了坏的新位置，用户的菜静默消失"
    )
    assert any("回落" in r.getMessage() for r in caplog.records), (
        "走到回落路径必须留 warning，否则线上无从得知读的是旧位置"
    )
    # 回落是「本次读取」的事，不能顺手把旧数据或坏文件改写掉
    assert (new_dir / dishbook.OVERLAY_FILENAME).read_bytes() == content, (
        "回落读取不得改写新位置文件（否则下次启动无从重试迁移）"
    )
    assert not (new_dir / dishbook.OVERLAY_MIGRATED_MARKER).exists(), (
        "迁移未成功时不得写迁移完成标记，否则重试路径会被自己关掉"
    )


@pytest.mark.parametrize(
    "label,content", UNUSABLE_OVERLAY_CONTENT, ids=[c[0] for c in UNUSABLE_OVERLAY_CONTENT]
)
def test_migration_failure_then_restart_keeps_user_data(
    tmp_path, monkeypatch, label, content
):
    """问题 1 延伸：迁移失败后重启（不再注入故障）应能自愈，用户菜不丢。"""
    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()

    _write_legacy_user_dish(data_dir, "重启后仍在的菜")
    (new_dir / dishbook.OVERLAY_FILENAME).write_bytes(content)

    with monkeypatch.context() as patch:
        _break_migration(patch)
        first = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
        first.load()
        assert "重启后仍在的菜" in {d["name"] for d in first.all_dishes()}

    # 故障解除后重启：迁移重试成功，新位置变成权威
    second = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    second.load()
    assert "重启后仍在的菜" in {d["name"] for d in second.all_dishes()}, (
        f"故障解除后重启仍读不到用户菜（新位置{label}）"
    )
    assert (new_dir / dishbook.OVERLAY_FILENAME).stat().st_size > 0
    assert (new_dir / dishbook.OVERLAY_MIGRATED_MARKER).exists(), (
        "迁移成功后必须落标记，否则用户删掉新位置后旧数据会复活"
    )


def test_valid_empty_overlay_does_not_fall_back_to_legacy(tmp_path, monkeypatch):
    """合法但 items 为空的 overlay 是「用户真的清空了」，绝不能被当成不可用。

    这是问题 1 的过度回落防线：若把「空 items」也算不可用，
    用户在管理页清空菜单后重启，旧数据会全部复活。
    """
    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()

    _write_legacy_user_dish(data_dir, "本该被清空的菜")
    (new_dir / dishbook.OVERLAY_FILENAME).write_text(
        json.dumps({"version": 1, "items": []}), encoding="utf-8"
    )

    book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    book.load()

    assert "本该被清空的菜" not in {d["name"] for d in book.all_dishes()}, (
        "新位置是合法空 items（用户清空），不得回落到旧位置把旧菜搬回来"
    )
    assert book.all_dishes() == []
    assert json.loads((new_dir / dishbook.OVERLAY_FILENAME).read_text(encoding="utf-8"))[
        "items"
    ] == [], "合法空 overlay 不得被回落逻辑改写"


def test_empty_items_survive_restart(tmp_path):
    """合法空 overlay 连跑两次启动都必须保持为空（回落不能延迟到第二次启动才发生）。"""
    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()

    _write_legacy_user_dish(data_dir, "不该复活的菜")
    (new_dir / dishbook.OVERLAY_FILENAME).write_text(
        json.dumps({"version": 1, "items": []}), encoding="utf-8"
    )

    for round_index in (1, 2):
        book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
        book.load()
        assert book.all_dishes() == [], f"第 {round_index} 次启动时旧菜复活了"


# =====================================================================
# 问题 2：删掉新位置 overlay 应该等于清空，且不得在下次启动被旧数据顶回来。
#
# 选方案 (a)：迁移成功后在**新位置目录**写独立标记文件 OVERLAY_MIGRATED_MARKER。
# 为什么独立文件而不是写进 overlay 内部：用户删的就是 overlay 文件本身，
# 标记若在同一文件里会跟着一起消失，删了又回来 —— 正是要修的行为。
# 为什么不用临时文件 + os.replace：标记语义是「存在即成立」的幂等事实，
# 独占创建天然防覆盖，也不搅乱迁移自身的原子写次数。
# =====================================================================


def test_migration_writes_marker_after_success(tmp_path):
    """迁移成功后必须落标记；失败时不得落（否则重试路径被关掉）。"""
    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()
    _write_legacy_user_dish(data_dir, "要被迁移的菜")

    book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    assert book.migrate_overlay() is True
    marker = new_dir / dishbook.OVERLAY_MIGRATED_MARKER
    assert marker.exists(), "迁移成功必须落标记"
    payload = json.loads(marker.read_text(encoding="utf-8"))
    assert payload["legacy_path"] == str(data_dir / dishbook.OVERLAY_FILENAME)
    assert payload["reason"] == "迁移成功"


def test_migration_failure_leaves_no_marker(tmp_path, monkeypatch):
    """迁移失败绝不能落标记：落了就等于宣布一个坏位置是权威。"""
    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()
    _write_legacy_user_dish(data_dir, "迁移失败菜")
    _break_migration(monkeypatch)

    book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    assert book.migrate_overlay() is False
    assert not (new_dir / dishbook.OVERLAY_MIGRATED_MARKER).exists()


def test_deleting_new_overlay_after_migration_clears_menu(tmp_path):
    """问题 2 核心：迁移成功 → 用户删掉新位置 overlay → 旧数据不得回来。

    修复前：load() 先 migrate_overlay() 重建新位置，再从旧位置搬回旧数据，
    表现为「删掉的菜又回来了」，只能连旧文件一起删才能清干净。
    """
    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()
    _write_legacy_user_dish(data_dir, "迁移后被删掉的菜")

    first = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    first.load()
    assert "迁移后被删掉的菜" in {d["name"] for d in first.all_dishes()}, "迁移本身要成功"

    # 用户直接删掉新位置的 overlay（不是走 API）
    (new_dir / dishbook.OVERLAY_FILENAME).unlink()

    second = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    second.load()
    assert "迁移后被删掉的菜" not in {d["name"] for d in second.all_dishes()}, (
        "删掉新位置 overlay 是合法的清空操作，旧数据不得被搬回来"
    )
    assert second.all_dishes() == []
    assert not (new_dir / dishbook.OVERLAY_FILENAME).exists(), (
        "迁移成功后不得再重建新位置 overlay（否则删了等于没删）"
    )


def test_deleted_overlay_stays_empty_across_restarts(tmp_path):
    """删掉后连跑三次启动都必须为空（不能延迟到某次启动才复活）。"""
    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()
    _write_legacy_user_dish(data_dir, "不该复活的菜")

    DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir).load()
    (new_dir / dishbook.OVERLAY_FILENAME).unlink()

    for round_index in (1, 2, 3):
        book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
        book.load()
        assert book.all_dishes() == [], f"第 {round_index} 次启动旧菜复活了"


def test_add_dish_after_deletion_is_persisted(tmp_path):
    """删清空之后再通过 API 加菜必须正常落盘、重启后还在（清空不等于禁用写入）。"""
    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()
    _write_legacy_user_dish(data_dir, "旧的菜")

    book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    book.load()
    (new_dir / dishbook.OVERLAY_FILENAME).unlink()

    reopening = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    reopening.load()
    added = reopening.add_user_dish("清空后新加的菜", ["dinner"])

    restarted = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    restarted.load()
    names = {d["name"] for d in restarted.all_dishes()}
    assert added["name"] in names, "清空后新加的菜必须在重启后仍在"
    assert "旧的菜" not in names, "旧数据不得借新写入的机会复活"


def test_corrupt_overlay_after_migration_recovers_from_legacy(tmp_path):
    """新位置被写坏（不是被删除）时仍要从旧位置救回一次，并留 warning。

    区分「文件不存在 = 用户删了 = 清空意图」与「文件还在但坏了 = 事故」：
    后者宁可读旧数据也不能丢用户的菜。救援成功后应重新落回可用状态。
    """
    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()
    _write_legacy_user_dish(data_dir, "被写坏前就有的菜")

    DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir).load()
    target = new_dir / dishbook.OVERLAY_FILENAME
    target.write_bytes(b"")  # 磁盘满/进程被杀留下的 0 字节

    book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    book.load()
    assert "被写坏前就有的菜" in {d["name"] for d in book.all_dishes()}, (
        "新位置被写坏不是用户清空意图，必须从旧位置救回一次"
    )
    assert target.stat().st_size > 0, "救援后新位置应恢复为可用数据"


def test_no_marker_means_fallback_still_works(tmp_path, monkeypatch):
    """没有标记（老版本升级上来的用户）时，回落行为保持原样，不得提前锁死。"""
    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()
    _write_legacy_user_dish(data_dir, "老用户不可见的菜")
    _break_migration(monkeypatch)

    book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    book.load()
    assert "老用户不可见的菜" in {d["name"] for d in book.all_dishes()}
    assert not (new_dir / dishbook.OVERLAY_MIGRATED_MARKER).exists()


# ---------------------------------------------------------------------------
# 第五轮复审 N1：结构合法但 items 不可解析的新位置，不得被钉成权威
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "bad_content",
    [
        '{"version": 1, "items": "oops"}',
        '{"items": {}}',
        '{"items": 123}',
        '{"version": 1, "items": [1, 2, 3]}',
        '[1, 2, 3]',
        '{"version": 1, "items": [{"id": 1}, "str"]}',
    ],
)
def test_structurally_valid_but_unparseable_overlay_is_not_usable(tmp_path, bad_content):
    """能 json.loads 但读不出菜品的新位置必须判不可用，否则会被钉成权威且关死自愈路线。"""
    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()

    (data_dir / dishbook.OVERLAY_FILENAME).write_text(
        json.dumps({"version": 1, "items": [{"id": "user_1", "name": "旧位置好菜", "meals": ["lunch"], "image": "", "hidden": False, "source": "user"}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    target = new_dir / dishbook.OVERLAY_FILENAME
    target.write_text(bad_content, encoding="utf-8")

    book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    assert book._overlay_is_usable(target) is False, f"应判不可用：{bad_content}"
    book.load()
    assert "旧位置好菜" in {d["name"] for d in book.all_dishes()}, (
        f"用户菜被结构非法的数据挡住而丢失：{bad_content}"
    )


@pytest.mark.parametrize(
    "good_content",
    [
        '{"version": 1, "items": []}',
        '{"version": 1}',
        '{"version": 1, "items": null}',
        '[]',
    ],
)
def test_legit_empty_overlay_is_usable_and_never_falls_back(tmp_path, good_content):
    """合法空菜单（用户真的清空了）必须算可用，绝不能回落把旧菜搬回来。"""
    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()

    (data_dir / dishbook.OVERLAY_FILENAME).write_text(
        json.dumps({"version": 1, "items": [{"id": "user_1", "name": "旧位置好菜", "meals": ["lunch"], "image": "", "hidden": False, "source": "user"}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    target = new_dir / dishbook.OVERLAY_FILENAME
    target.write_text(good_content, encoding="utf-8")

    book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    assert book._overlay_is_usable(target) is True, f"应判可用：{good_content}"
    book.load()
    assert "旧位置好菜" not in {d["name"] for d in book.all_dishes()}, (
        f"用户已清空的菜单被旧数据复活：{good_content}"
    )


def test_migration_does_not_mark_when_legacy_is_corrupt(tmp_path, caplog):
    """旧位置是坏 JSON 时，不得把不可解析的产物钉成权威（不写迁移标记）。

    M7 回归：删掉「迁移产物不可解析则不写标记」的守卫后原本全绿，无测试锁。
    """
    import logging

    data_dir = tmp_path / "plugin_inner_data"
    data_dir.mkdir()
    new_dir = tmp_path / "framework_data"
    new_dir.mkdir()

    (data_dir / dishbook.OVERLAY_FILENAME).write_text(
        '{"version": 1, "items": [{"id": "user_1"', encoding="utf-8"  # 截断的坏 JSON
    )
    book = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    with caplog.at_level(logging.WARNING):
        book.migrate_overlay()
    marker = new_dir / dishbook.OVERLAY_MIGRATED_MARKER
    assert not marker.exists(), (
        "旧位置是坏数据时不得写迁移完成标记，否则会把坏数据钉成权威、关死自愈路线"
    )

    # 修好旧位置后应能真正迁移成功（证明没有被坏数据永久锁死）
    (data_dir / dishbook.OVERLAY_FILENAME).write_text(
        json.dumps({"version": 1, "items": [{"id": "user_1", "name": "修好后的旧菜", "meals": ["lunch"], "image": "", "hidden": False, "source": "user"}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    book2 = DishBook(PLUGIN_ROOT, data_dir, overlay_dir=new_dir)
    book2.load()
    assert "修好后的旧菜" in {d["name"] for d in book2.all_dishes()}
