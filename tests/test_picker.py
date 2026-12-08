"""抽取层测试：固定种子可复现、最近记录换菜、候选不足放宽、空集返回 None、冷却边界。"""

from __future__ import annotations

import random
import sys
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT))

from src.dishbook import DishBook  # noqa: E402
from src.picker import (  # noqa: E402
    MAX_SESSIONS,
    Cooldown,
    RecentTracker,
    normalize_session_key,
    pick,
    pick_and_remember,
)


class _Grab:
    """只实现 src.picker 里真正被调用的日志级别（实测：debug / warning）。"""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def debug(self, msg, *args, **kwargs):
        return None

    def warning(self, msg, *args, **kwargs):
        self.messages.append(msg % args if args else msg)


class _FixedDishBook:
    """只提供 ``Pick`` 用到的 ``dishes_for``（不定义真实 DishBook 没有的方法）。"""

    def __init__(self, items: list) -> None:
        self._items = list(items)

    def dishes_for(self, meal):
        if meal is None:
            return [dict(item) for item in self._items]
        return [dict(item) for item in self._items if meal in item["meals"]]


def _dish(dish_id: str, meals=("lunch",)) -> dict:
    return {
        "id": dish_id,
        "name": dish_id,
        "meals": list(meals),
        "image": "",
        "aliases": [],
        "hidden": False,
        "source": "builtin",
    }


@pytest.fixture
def book(tmp_path: Path) -> DishBook:
    import json

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    items = [_dish(f"dish{i}", ("lunch",)) for i in range(6)]
    (data_dir / "dishes.json").write_text(
        json.dumps({"version": 1, "items": items}, ensure_ascii=False), encoding="utf-8"
    )
    # 注入临时 overlay 目录：否则惰性解析会碰真实 plugin_data 目录
    book = DishBook(tmp_path, data_dir, overlay_dir=tmp_path / "overlay")
    book.load()
    return book


# ------------------------------------------------------------------ 会话键


@pytest.mark.parametrize(
    "platform, group, user, expected",
    [
        ("aiocqhttp", "123456", "42", "aiocqhttp:group:123456"),
        ("qq_official", "group_abcdef", "42", "qq_official:group:group_abcdef"),
        ("aiocqhttp", "", "42", "aiocqhttp:user:42"),
        ("aiocqhttp", None, 42, "aiocqhttp:user:42"),
        ("aiocqhttp", "0", "42", "aiocqhttp:user:42"),
        ("aiocqhttp", "-1", "42", "aiocqhttp:user:42"),
        ("aiocqhttp", "  ", " 42 ", "aiocqhttp:user:42"),
        ("", "", "", "unknown:anonymous"),
        (None, None, 42, "unknown:user:42"),
    ],
)
def test_picker_normalize_session_key_prefers_group_then_user(platform, group, user, expected):
    assert normalize_session_key(platform, group, user) == expected


def test_picker_normalize_session_key_is_stable_and_distinct():
    first = normalize_session_key("aiocqhttp", "100", "1")
    second = normalize_session_key("aiocqhttp", "100", "2")
    assert first == second  # 同群不同人共享同一轮转记忆
    assert first != normalize_session_key("aiocqhttp", "200", "1")


# ------------------------------------------------------------------ 最近记录


def test_picker_recent_tracker_window_zero_always_allows():
    tracker = RecentTracker()
    for index in range(5):
        tracker.remember("k", f"dish{index}", 0)
    assert tracker.seen("k") == []
    assert tracker.allowed("k", "dish0") is True


def test_picker_recent_tracker_respects_window_size():
    tracker = RecentTracker()
    for index in range(10):
        tracker.remember("k", f"dish{index}", 3)
    assert tracker.seen("k") == ["dish7", "dish8", "dish9"]
    assert tracker.allowed("k", "dish9") is False
    assert tracker.allowed("k", "dish6") is True


def test_picker_recent_tracker_isolates_sessions():
    tracker = RecentTracker()
    tracker.remember("a", "dish0", 5)
    assert tracker.allowed("a", "dish0") is False
    assert tracker.allowed("b", "dish0") is True


def test_picker_recent_tracker_evicts_oldest_beyond_max_sessions():
    tracker = RecentTracker(max_sessions=MAX_SESSIONS)
    for index in range(MAX_SESSIONS):
        tracker.remember(f"session{index}", "dish0", 3)
    assert tracker.session_count() == MAX_SESSIONS

    tracker.remember("session_new", "dish0", 3)
    assert tracker.session_count() == MAX_SESSIONS
    assert tracker.seen("session0") == []  # 最旧的被淘汰
    assert tracker.seen("session_new") == ["dish0"]


def test_picker_recent_tracker_ignores_empty_inputs_with_warning(monkeypatch):
    import src.picker as picker_module

    grab = _Grab()
    monkeypatch.setattr(picker_module, "logger", grab)
    tracker = RecentTracker()
    tracker.remember("", "dish0", 3)
    tracker.remember("k", "", 3)
    assert tracker.session_count() == 0
    assert len(grab.messages) == 2


# ------------------------------------------------------------------ 抽取


def test_picker_pick_is_reproducible_with_fixed_seed(book):
    # 同一个 Random 实例连抽 6 次（模拟真实连抽），换一个同种子实例重放必须完全一致
    rng_first = random.Random(2026)
    rng_second = random.Random(2026)
    first = [pick(book, "lunch", "k", None, rng=rng_first) for _ in range(6)]
    second = [pick(book, "lunch", "k", None, rng=rng_second) for _ in range(6)]
    assert [item["id"] for item in first] == [item["id"] for item in second]
    assert len({item["id"] for item in first}) > 1


def test_picker_pick_avoids_recently_used_dish(book):
    tracker = RecentTracker()
    # 把 5 道都记进最近，只留 dish5 可选
    for index in range(5):
        tracker.remember("k", f"dish{index}", 5)
    for seed in range(20):
        chosen = pick(book, "lunch", "k", tracker, rng=random.Random(seed))
        assert chosen["id"] == "dish5"


def test_picker_pick_relaxes_when_recent_covers_every_candidate(book):
    tracker = RecentTracker()
    for index in range(6):
        tracker.remember("k", f"dish{index}", 6)
    for seed in range(10):
        chosen = pick(book, "lunch", "k", tracker, rng=random.Random(seed))
        assert chosen is not None
        assert chosen["id"] in {f"dish{i}" for i in range(6)}


def test_picker_pick_returns_none_when_meal_is_empty(monkeypatch):
    import src.picker as picker_module

    grab = _Grab()
    monkeypatch.setattr(picker_module, "logger", grab)
    empty = _FixedDishBook([])
    assert pick(empty, "lunch", "k", RecentTracker(), rng=random.Random(1)) is None
    assert any("没有任何可用菜品" in msg for msg in grab.messages)


def test_picker_pick_none_meal_uses_all_visible(book):
    chosen = pick(book, None, "k", None, rng=random.Random(7))
    assert chosen["id"] in {f"dish{i}" for i in range(6)}


def test_picker_pick_propagates_illegal_meal(book):
    with pytest.raises(ValueError):
        pick(book, "brunch", "k", None, rng=random.Random(1))


def test_picker_pick_without_rng_still_works(book):
    chosen = pick(book, "lunch", "k", None)
    assert chosen["id"] in {f"dish{i}" for i in range(6)}


def test_picker_pick_and_remember_records_choice(book):
    tracker = RecentTracker()
    chosen = pick_and_remember(book, "lunch", "k", tracker, window=3, rng=random.Random(3))
    assert tracker.seen("k") == [chosen["id"]]


def test_picker_pick_and_remember_skips_when_nothing_picked():
    tracker = RecentTracker()
    assert pick_and_remember(_FixedDishBook([]), "lunch", "k", tracker, 3) is None
    assert tracker.seen("k") == []


def test_picker_pick_and_remember_survives_tracker_failure(monkeypatch):
    import src.picker as picker_module

    class _BrokenTracker(RecentTracker):
        def remember(self, key, dish_id, window):
            raise RuntimeError("记忆层坏了（模拟）")

    grab = _Grab()
    monkeypatch.setattr(picker_module, "logger", grab)
    book = _FixedDishBook([_dish("a")])
    chosen = pick_and_remember(book, "lunch", "k", _BrokenTracker(), 3, rng=random.Random(1))
    assert chosen["id"] == "a"
    assert any("记录最近菜品失败" in msg for msg in grab.messages)


# ------------------------------------------------------------------ 冷却


def test_picker_cooldown_zero_seconds_always_allows():
    cooldown = Cooldown(rng=lambda: 100.0)
    for _ in range(5):
        assert cooldown.allow("k", 0) is True
    for bad in (-1, -100, "0", 0.0):
        assert cooldown.allow("k", bad) is True


def test_picker_cooldown_rejects_within_window_and_allows_after(monkeypatch):
    now = {"t": 1000.0}
    cooldown = Cooldown(rng=lambda: now["t"])

    assert cooldown.allow("k", 5) is True
    now["t"] = 1002.0
    assert cooldown.allow("k", 5) is False
    now["t"] = 1004.999
    assert cooldown.allow("k", 5) is False
    now["t"] = 1005.0  # 恰好到边界即放行
    assert cooldown.allow("k", 5) is True


def test_picker_cooldown_isolates_keys():
    now = {"t": 500.0}
    cooldown = Cooldown(rng=lambda: now["t"])
    assert cooldown.allow("a", 10) is True
    assert cooldown.allow("b", 10) is True
    now["t"] = 501.0
    assert cooldown.allow("a", 10) is False
    assert cooldown.allow("b", 10) is False


def test_picker_cooldown_prunes_expired_entries():
    now = {"t": 100.0}
    cooldown = Cooldown(rng=lambda: now["t"])
    for index in range(10):
        cooldown.allow(f"key{index}", 5)
    assert len(cooldown) == 10
    now["t"] = 200.0  # 全部过期
    assert cooldown.allow("fresh", 5) is True
    assert len(cooldown) == 1


def test_picker_cooldown_accepts_redis_style_seconds():
    cooldown = Cooldown(rng=lambda: 0.0)
    assert cooldown.allow("k", 3) is True


def test_picker_cooldown_bad_seconds_warns_and_allows(monkeypatch):
    import src.picker as picker_module

    grab = _Grab()
    monkeypatch.setattr(picker_module, "logger", grab)
    cooldown = Cooldown(rng=lambda: 0.0)
    assert cooldown.allow("k", "abc") is True
    assert any("冷却秒数不是数字" in msg for msg in grab.messages)


def test_picker_cooldown_clock_failure_falls_back_with_warning(monkeypatch):
    import src.picker as picker_module

    grab = _Grab()
    monkeypatch.setattr(picker_module, "logger", grab)

    def broken_clock():
        raise RuntimeError("时钟坏了（模拟）")

    cooldown = Cooldown(rng=broken_clock)
    assert cooldown.allow("k", 0.001) is True
    assert any("冷却时钟读取失败" in msg for msg in grab.messages)


def test_picker_cooldown_trims_key_table():
    now = {"t": 0.0}
    cooldown = Cooldown(rng=lambda: now["t"])
    import src.picker as picker_module

    for index in range(picker_module.MAX_COOLDOWN_KEYS + 50):
        cooldown.allow(f"key{index}", 10_000)  # 都不过期，逼出淘汰分支
    assert len(cooldown) <= picker_module.MAX_COOLDOWN_KEYS


# ------------------------------------------------- 回收窗口超过候选池（严重 2）


def test_recent_window_larger_than_pool_still_avoids_repeat(book: DishBook):
    """``recent_window`` 大于候选池时，避重不能退化成「允许重复」。

    audit-picker 严重 2：``RECENT_WINDOW_MAX = 20``，而 latenight 池只有 14 道。
    窗口 >= 池大小时「最近记录」会覆盖整个池子，``pick`` 里的 fresh 判空后
    放宽为允许重复——用户看到的是「避重开关像是没生效」。
    修法是先把窗口收敛到 ``len(candidates) - 1``。
    """
    pool_size = len(book.dishes_for("lunch"))
    assert pool_size == 6, f"夹具池大小变了：{pool_size}"

    rng = random.Random(20240101)
    recent = RecentTracker()
    picks = [
        pick_and_remember(book, "lunch", "k", recent, 20, rng=rng)["id"]
        for _ in range(pool_size)
    ]

    assert len(set(picks)) == pool_size, (
        f"窗口 20 大于池 {pool_size} 时出现重复：{picks}"
    )


def test_recent_window_larger_than_pool_warns_once(book: DishBook, monkeypatch):
    """收敛告警只报一次，不刷屏（实测未去重时 60 次抽菜打 60 条）。"""
    import src.picker as picker_module

    picker_module._WARNED_WINDOWS.clear()

    grab = _Grab()
    monkeypatch.setattr(picker_module, "logger", grab)

    rng = random.Random(1)
    recent = RecentTracker()
    for _ in range(30):
        pick_and_remember(book, "lunch", "k", recent, 20, rng=rng)

    warnings = [m for m in grab.messages if "已收敛" in m]
    assert len(warnings) == 1, f"同一组参数应只告警一次，实际 {len(warnings)} 条：{warnings[:3]}"


def test_recent_window_within_pool_is_untouched(book: DishBook):
    """窗口本来就小于池时不许被改（防止收敛逻辑把正常配置也一起压扁）。"""
    from src.picker import _effective_window

    assert _effective_window(book, "lunch", 3) == 3
    assert _effective_window(book, "lunch", 1) == 1
    # 边界：池 6 → 上限 5
    assert _effective_window(book, "lunch", 6) == 5
    assert _effective_window(book, "lunch", 5) == 5


def test_effective_window_survives_book_without_pool(book: DishBook):
    """读不到候选数时不许崩（按原配置走）。"""

    class _Broken:
        def dishes_for(self, meal):
            raise RuntimeError("数据层炸了")

    from src.picker import _effective_window

    assert _effective_window(_Broken(), "lunch", 7) == 7
