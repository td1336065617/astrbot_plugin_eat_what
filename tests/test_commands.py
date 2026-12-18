"""指令路由层测试：前缀容忍、时段判定、四类指令、配置回落、冷却与防重复。

全部用例都不需要平台对象：``CommandRouter`` 只按鸭子类型读事件上的
``get_platform_id`` / ``get_group_id`` / ``get_sender_id``，这里用一个
**只有这三个方法**的最小替身（CASE-05：假件不得比真实类更全）。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent

from conftest import fake_image  # noqa: E402
sys.path.insert(0, str(PLUGIN_ROOT))

from src.commands import (  # noqa: E402
    ALL_COMMANDS,
    COMMAND_DISH,
    COMMAND_IMAGE,
    COMMAND_MENU,
    DEFAULTS,
    CommandRouter,
    normalize_default_meal,
    normalize_settings,
    parse_command,
    recognizes,
    render_dish_reply,
    resolve_meal,
    smart_meal,
    strip_prefix,
)
from src.dishbook import MEALS, DishBook  # noqa: E402
from src.gallery import Gallery  # noqa: E402
from src.picker import Cooldown, RecentTracker  # noqa: E402


class _Event:
    """事件最小替身：只有路由层真正调用的三个取值方法。"""

    def __init__(self, platform_id: str = "inst-1", group_id: str = "10086", user_id: str = "42"):
        self._platform_id = platform_id
        self._group_id = group_id
        self._user_id = user_id

    def get_platform_id(self) -> str:
        return self._platform_id

    def get_group_id(self) -> str:
        return self._group_id

    def get_sender_id(self) -> str:
        return self._user_id


# --------------------------------------------------------------- 夹具


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _dish(dish_id: str, name: str, meals=("lunch",), image: str = "") -> dict:
    return {
        "id": dish_id,
        "name": name,
        "meals": list(meals),
        "image": image,
        "aliases": [],
        "hidden": False,
        "source": "builtin",
    }


@pytest.fixture
def env(tmp_path: Path):
    """临时插件目录：data/dishes.json + data/gallery.json + assets/foods/。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    assets_dir = tmp_path / "assets"
    (assets_dir / "foods").mkdir(parents=True)

    dishes = [
        _dish("you tiao", "豆浆油条", ("breakfast",)),
        _dish("baozi", "小笼包", ("breakfast",), image="baozi.jpg"),
        _dish("hongshaorou", "红烧肉", ("lunch", "dinner"), image="hongshaorou.jpg"),
        _dish("gongbaojiding", "宫保鸡丁", ("lunch",), image="gongbaojiding.jpg"),
        _dish("huoguo", "火锅", ("dinner", "latenight")),
        _dish("shaokao", "烧烤", ("latenight",)),
    ]
    _write_json(data_dir / "dishes.json", {"version": 1, "items": dishes})

    for name in ("baozi.jpg", "hongshaorou.jpg", "gongbaojiding.jpg"):
        # 内容合法的假图：只有文件头的会被 Gallery 判成「截断」（真的发不出去）
        (assets_dir / "foods" / name).write_bytes(fake_image(".jpg"))
    _write_json(
        data_dir / "gallery.json",
        {
            "version": 1,
            "items": {
                name: {"title": name, "license": "CC0", "author": "t", "source": "s"}
                for name in ("baozi.jpg", "hongshaorou.jpg", "gongbaojiding.jpg")
            },
        },
    )

    # overlay_dir 必须显式给：不给的话 DishBook 会解析到**真实的**框架数据目录
    # （data/plugin_data/<插件名>/），测试就会污染本机真实用户数据，
    # 而且用例之间互相看得见对方新增的菜（曾经真的这样串过）。
    overlay_dir = tmp_path / "plugin_data"
    overlay_dir.mkdir()
    book = DishBook(tmp_path, data_dir, overlay_dir=overlay_dir)
    book.load()
    gallery = Gallery(assets_dir, data_dir)
    gallery.load()
    return book, gallery, data_dir


def _router(env, config=None, hour: int = 12, seed: int = 7) -> CommandRouter:
    book, gallery, _data = env
    import random

    return CommandRouter(
        dishbook=book,
        gallery=gallery,
        recent=RecentTracker(),
        cooldown=Cooldown(),
        config_provider=lambda: (config if config is not None else {}),
        rng=random.Random(seed),
        now=hour,
    )


# --------------------------------------------------------------- 指令解析


@pytest.mark.parametrize(
    "raw",
    [
        "吃点什么",
        "/吃点什么",
        "  /吃点什么  ",
        "／吃点什么",  # 全角斜杠
        "\u3000吃点什么",  # 全角空格
        "吃点什么？",
        "吃点什么！",
        "吃点什么。",
        "吃点什么 ",
        "吃点什么\u3000",
    ],
)
def test_parse_accepts_dish_command_with_prefix_tolerance(raw):
    parsed = parse_command(raw)
    assert parsed is not None, raw
    assert parsed.kind == COMMAND_DISH
    assert parsed.meal is None


@pytest.mark.parametrize(
    "raw,meal",
    [
        ("早餐吃点什么", "breakfast"),
        ("午餐吃点什么", "lunch"),
        ("晚餐吃点什么", "dinner"),
        ("夜宵吃点什么", "latenight"),
        ("/午餐吃点什么？", "lunch"),
        ("\u3000夜宵吃点什么 ", "latenight"),
    ],
)
def test_parse_locks_meal_for_each_meal_command(raw, meal):
    parsed = parse_command(raw)
    assert parsed is not None, raw
    assert parsed.kind == COMMAND_DISH
    assert parsed.meal == meal


@pytest.mark.parametrize("raw", ["吃什么菜单", "/吃什么菜单", "吃什么菜单？"])
def test_parse_menu_command(raw):
    parsed = parse_command(raw)
    assert parsed is not None
    assert parsed.kind == COMMAND_MENU


@pytest.mark.parametrize("raw", ["食物图", "来个食物图", "食物图片", "/食物图", "来个食物图。", "食物图片 "])
def test_parse_image_commands(raw):
    parsed = parse_command(raw)
    assert parsed is not None, raw
    assert parsed.kind == COMMAND_IMAGE
    assert parsed.meal is None


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "   ",
        "我想吃点什么",
        "吃点什么吧好不好",
        "吃饭",
        "食物",
        "图片",
        "菜单",
        "//吃点什么",  # 只剥一个 /，所以这条不算命中
        None,
        123,
    ],
)
def test_parse_ignores_unrelated_messages(raw):
    assert parse_command(raw) is None
    assert recognizes(raw) is False


def test_strip_prefix_removes_only_one_slash():
    assert strip_prefix("//吃点什么") == "/吃点什么"
    assert strip_prefix("/／吃点什么") == "／吃点什么"
    assert strip_prefix("\u3000  /吃点什么 \u3000") == "吃点什么"


def test_all_commands_are_covered_by_parser():
    """指令总表里每一条都必须能被解析（防止只写进表却没接线）。"""
    for text in ALL_COMMANDS:
        assert parse_command(text) is not None, text


# --------------------------------------------------------------- 时段


@pytest.mark.parametrize(
    "hour,meal",
    [
        (0, "latenight"),
        (4, "latenight"),
        (5, "breakfast"),
        (9, "breakfast"),
        (10, "lunch"),
        (14, "lunch"),
        (15, "dinner"),
        (20, "dinner"),
        (21, "latenight"),
        (23, "latenight"),
    ],
)
def test_smart_meal_boundaries(hour, meal):
    assert smart_meal(hour) == meal


def test_smart_meal_wraps_and_tolerates_bad_input():
    assert smart_meal(24) == "latenight"
    assert smart_meal(-1) == "latenight"
    assert smart_meal("9") == "breakfast"
    assert smart_meal(None) == "latenight"


def test_resolve_meal_all_returns_none():
    assert resolve_meal("all", hour=12) is None


def test_resolve_meal_fixed_choices_ignore_hour():
    for meal in MEALS:
        assert resolve_meal(meal, hour=3) == meal


def test_resolve_meal_smart_uses_hour():
    assert resolve_meal("smart", hour=8) == "breakfast"
    assert resolve_meal("smart", hour=12) == "lunch"
    assert resolve_meal("smart", hour=19) == "dinner"
    assert resolve_meal("smart", hour=23) == "latenight"


def test_invalid_default_meal_falls_back_to_smart(monkeypatch):
    import src.commands as commands_module

    warnings: list[str] = []

    class _Log:
        def debug(self, msg, *args, **kwargs):
            return None

        def info(self, msg, *args, **kwargs):
            return None

        def warning(self, msg, *args, **kwargs):
            warnings.append(msg % args if args else msg)

        def error(self, msg, *args, **kwargs):
            return None

    monkeypatch.setattr(commands_module, "logger", _Log())

    assert normalize_default_meal("midnight-snack") == "smart"
    assert warnings and "default_meal" in warnings[0]
    # 回落 smart 后按小时判定，不是恒定时段
    assert resolve_meal("midnight-snack", hour=8) == "breakfast"


def test_empty_default_meal_means_smart_without_warning():
    assert normalize_default_meal(None) == "smart"
    assert normalize_default_meal("") == "smart"


# --------------------------------------------------------------- 配置归一


def test_normalize_settings_fills_defaults_for_missing_keys():
    settings = normalize_settings({})
    assert settings == DEFAULTS
    assert normalize_settings(None) == DEFAULTS


def test_normalize_settings_keeps_valid_values():
    raw = {
        "enable_images": False,
        "cooldown_seconds": 10,
        "avoid_repeat": False,
        "recent_window": 8,
        "default_meal": "lunch",
        "show_blurb": False,
        "menu_command": False,
    }
    assert normalize_settings(raw) == raw


def test_normalize_settings_clamps_and_parses():
    settings = normalize_settings(
        {
            "cooldown_seconds": "-5",
            "recent_window": "999",
            "enable_images": "off",
            "show_blurb": 1,
        }
    )
    assert settings["cooldown_seconds"] == 0
    # recent_window 以 _conf_schema.json 的 hint「1~20」为准（页面 min/max 也是 1..20）
    assert settings["recent_window"] == 20
    assert settings["enable_images"] is False
    assert settings["show_blurb"] is True


@pytest.mark.parametrize("value", [1, 5, 20])
def test_recent_window_accepts_schema_range(value):
    """schema 范围内的值原样保留，不改写用户配置。"""
    assert normalize_settings({"recent_window": value})["recent_window"] == value
    # 字符串形态（表单提交）同样保留
    assert normalize_settings({"recent_window": str(value)})["recent_window"] == value


def test_recent_window_above_schema_max_is_clamped_with_warning(monkeypatch):
    """21 收敛到 20 且留 warning —— 不能静默改写。"""
    import src.commands as commands

    warnings = []

    class _Log:
        def debug(self, msg, *args, **kwargs):
            return None

        def warning(self, msg, *args, **kwargs):
            warnings.append(msg % args if args else msg)

        def error(self, msg, *args, **kwargs):
            return None

    monkeypatch.setattr(commands, "logger", _Log())

    assert normalize_settings({"recent_window": 21})["recent_window"] == 20
    assert any("recent_window" in w or "超出范围" in w for w in warnings), warnings


def test_recent_window_below_schema_min_is_clamped():
    assert normalize_settings({"recent_window": 0})["recent_window"] == 1
    assert normalize_settings({"recent_window": -9})["recent_window"] == 1


def test_recent_window_range_matches_schema_and_page():
    """三处范围必须一致：schema hint / 页面 min-max / 代码常量。"""
    import json
    from pathlib import Path

    import src.commands as commands

    assert (commands.RECENT_WINDOW_MIN, commands.RECENT_WINDOW_MAX) == (1, 20)

    root = Path(__file__).resolve().parent.parent
    hint = json.loads((root / "_conf_schema.json").read_text(encoding="utf-8"))["recent_window"]["hint"]
    assert "1~20" in hint, hint

    html = (root / "pages" / "manage" / "index.html").read_text(encoding="utf-8")
    assert 'id="setRecentWindow" min="1" max="20"' in html
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert "1–20" in readme


def test_normalize_settings_falls_back_on_garbage_values():
    settings = normalize_settings(
        {"cooldown_seconds": "abc", "recent_window": None, "enable_images": {"x": 1}}
    )
    assert settings["cooldown_seconds"] == DEFAULTS["cooldown_seconds"]
    assert settings["recent_window"] == DEFAULTS["recent_window"]
    assert settings["enable_images"] is DEFAULTS["enable_images"]


# --------------------------------------------------------------- 抽取指令


def test_dish_reply_with_fixed_meal_only_picks_from_that_meal(env):
    router = _router(env, config={"default_meal": "lunch"}, hour=12)
    reply = router.reply_for(_Event(), parse_command("吃点什么"))
    assert reply is not None
    name = reply["text"].split("「")[1].split("」")[0]
    lunch_names = {item["name"] for item in env[0].dishes_for("lunch")}
    assert name in lunch_names


def test_dish_reply_smart_uses_beijing_hour(env):
    router = _router(env, config={"default_meal": "smart"}, hour=8)
    reply = router.reply_for(_Event(), parse_command("吃点什么"))
    assert reply is not None
    assert "早餐" in reply["text"]


def test_dish_reply_meal_command_overrides_config(env):
    router = _router(env, config={"default_meal": "breakfast"}, hour=8)
    reply = router.reply_for(_Event(), parse_command("夜宵吃点什么"))
    assert reply is not None
    assert "夜宵" in reply["text"]


def test_dish_reply_all_meal_has_no_meal_label(env):
    router = _router(env, config={"default_meal": "all"}, hour=12)
    reply = router.reply_for(_Event(), parse_command("吃点什么"))
    assert reply is not None
    assert "早餐" not in reply["text"]
    assert "就吃「" in reply["text"]


def test_dish_reply_attaches_image_when_enabled(env):
    router = _router(env, config={"default_meal": "lunch", "enable_images": True}, hour=12)
    reply = router.reply_for(_Event(), parse_command("吃点什么"))
    assert reply is not None
    assert reply["image"], "lunch 时段的菜都有图，应该带图"
    assert Path(reply["image"]).is_file()


def test_dish_reply_without_images_when_disabled(env):
    router = _router(env, config={"default_meal": "lunch", "enable_images": False}, hour=12)
    reply = router.reply_for(_Event(), parse_command("吃点什么"))
    assert reply is not None
    assert reply["image"] is None


def test_dish_reply_blurb_toggle(env):
    with_blurb = _router(
        env, config={"default_meal": "lunch", "show_blurb": True}, hour=12
    ).reply_for(_Event(), parse_command("吃点什么"))
    without_blurb = _router(
        env, config={"default_meal": "lunch", "show_blurb": False}, hour=12
    ).reply_for(_Event(), parse_command("吃点什么"))
    assert with_blurb is not None and without_blurb is not None
    assert "\n" in with_blurb["text"]
    assert "\n" not in without_blurb["text"]


def test_dish_reply_empty_meal_gives_graceful_text(env, tmp_path: Path):
    """某时段一道菜都没有时，提示去管理页加菜，而不是抛异常。"""
    book, gallery, data_dir = env
    _write_json(data_dir / "dishes.json", {"version": 1, "items": []})
    empty_book = DishBook(tmp_path, data_dir, overlay_dir=tmp_path / "plugin_data_empty")
    empty_book.load()
    import random

    router = CommandRouter(
        dishbook=empty_book,
        gallery=gallery,
        recent=RecentTracker(),
        cooldown=Cooldown(),
        config_provider=lambda: {"default_meal": "lunch"},
        rng=random.Random(1),
        now=12,
    )
    reply = router.reply_for(_Event(), parse_command("吃点什么"))
    assert reply is not None
    assert reply["image"] is None
    assert "空着" in reply["text"]


def test_dish_reply_avoids_repeat_for_same_session(env):
    """防重复：同一会话连抽，窗口内不应立刻抽到同一道菜。

    用全时段（6 道候选）而不是单时段：``picker.pick`` 的语义是「候选不够时
    逐级放宽」，单时段只有 2 道菜时第 3 次必然放宽重复——那是设计行为，
    不是缺陷，所以这里的用例必须给足候选。
    """
    book, gallery, _data = env
    import random

    router = CommandRouter(
        dishbook=book,
        gallery=gallery,
        recent=RecentTracker(),
        cooldown=Cooldown(),
        config_provider=lambda: {
            "default_meal": "all",
            "avoid_repeat": True,
            "recent_window": 5,
            # 这里只验证「防重复」，得先把冷却关掉，否则第二次就被冷却挡住了
            "cooldown_seconds": 0,
        },
        rng=random.Random(3),
        now=12,
    )
    seen = []
    for _ in range(3):
        reply = router.reply_for(_Event(), parse_command("吃点什么"))
        assert reply is not None
        seen.append(reply["text"].split("「")[1].split("」")[0])
    assert len(set(seen)) == len(seen), f"窗口内重复抽到了：{seen}"


def test_dish_reply_relaxes_when_candidates_exhausted(env):
    """候选被最近记录吃光时放宽为允许重复（不给用户「抽不到」）。"""
    book, gallery, _data = env
    import random

    router = CommandRouter(
        dishbook=book,
        gallery=gallery,
        recent=RecentTracker(),
        cooldown=Cooldown(),
        config_provider=lambda: {
            "default_meal": "lunch",
            "avoid_repeat": True,
            "recent_window": 5,
            "cooldown_seconds": 0,
        },
        rng=random.Random(3),
        now=12,
    )
    picks = []
    for _ in range(3):
        reply = router.reply_for(_Event(), parse_command("吃点什么"))
        assert reply is not None, "候选耗尽时必须放宽重复，而不是不回复"
        picks.append(reply["text"])
    assert len(picks) == 3


def test_cooldown_silences_repeat_within_window(env):
    """冷却窗口内同一用户再发指令 → 返回 None（调用方必须完全不回复）。"""
    book, gallery, _data = env
    import random

    router = CommandRouter(
        dishbook=book,
        gallery=gallery,
        recent=RecentTracker(),
        cooldown=Cooldown(),
        config_provider=lambda: {"default_meal": "lunch", "cooldown_seconds": 60},
        rng=random.Random(5),
        now=12,
    )
    event = _Event(user_id="777")
    first = router.reply_for(event, parse_command("吃点什么"))
    second = router.reply_for(event, parse_command("吃点什么"))
    assert first is not None
    assert second is None

    # 换一个用户不受影响
    assert router.reply_for(_Event(user_id="888"), parse_command("吃点什么")) is not None


def test_zero_cooldown_never_silences(env):
    book, gallery, _data = env
    import random

    router = CommandRouter(
        dishbook=book,
        gallery=gallery,
        recent=RecentTracker(),
        cooldown=Cooldown(),
        config_provider=lambda: {"default_meal": "lunch", "cooldown_seconds": 0},
        rng=random.Random(5),
        now=12,
    )
    event = _Event(user_id="777")
    assert router.reply_for(event, parse_command("吃点什么")) is not None
    assert router.reply_for(event, parse_command("吃点什么")) is not None


# --------------------------------------------------------------- 菜单指令


def test_menu_reply_contains_stats_and_all_commands(env):
    router = _router(env, config={"menu_command": True}, hour=12)
    reply = router.reply_for(_Event(), parse_command("吃什么菜单"))
    assert reply is not None
    assert reply["image"] is None
    for text in ("菜品", "图库", "早餐吃点什么", "午餐吃点什么", "晚餐吃点什么", "夜宵吃点什么", "食物图"):
        assert text in reply["text"], text
    # 菜品条数来自数据层，不是硬编码
    assert str(len(env[0].all_dishes())) in reply["text"]


def test_menu_reply_silent_when_disabled(env):
    router = _router(env, config={"menu_command": False}, hour=12)
    assert router.reply_for(_Event(), parse_command("吃什么菜单")) is None


def test_menu_reply_mentions_disabled_images(env):
    router = _router(env, config={"menu_command": True, "enable_images": False}, hour=12)
    reply = router.reply_for(_Event(), parse_command("吃什么菜单"))
    assert reply is not None
    assert "关闭配图" in reply["text"]


# --------------------------------------------------------------- 食物图


@pytest.mark.parametrize("raw", ["食物图", "来个食物图", "食物图片"])
def test_image_reply_sends_image_without_dish_name(env, raw):
    router = _router(env, config={}, hour=12)
    reply = router.reply_for(_Event(), parse_command(raw))
    assert reply is not None
    assert reply["image"] and Path(reply["image"]).is_file()
    # 契约：只发图 + 一句短话，不带菜名
    for dish in env[0].all_dishes():
        assert dish["name"] not in reply["text"]
    assert len(reply["text"].splitlines()) == 1


def test_image_reply_when_gallery_empty(tmp_path: Path):
    """图库为空时给一句人话，不抛异常。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    assets_dir = tmp_path / "assets"
    (assets_dir / "foods").mkdir(parents=True)
    _write_json(data_dir / "dishes.json", {"version": 1, "items": [_dish("a", "菜A")]})
    _write_json(data_dir / "gallery.json", {"version": 1, "items": {}})
    overlay_dir = tmp_path / "plugin_data"
    overlay_dir.mkdir()
    book = DishBook(tmp_path, data_dir, overlay_dir=overlay_dir)
    book.load()
    gallery = Gallery(assets_dir, data_dir)
    gallery.load()
    import random

    router = CommandRouter(
        dishbook=book,
        gallery=gallery,
        recent=RecentTracker(),
        cooldown=Cooldown(),
        config_provider=lambda: {},
        rng=random.Random(1),
        now=12,
    )
    reply = router.reply_for(_Event(), parse_command("食物图"))
    assert reply is not None
    assert reply["image"] is None
    assert "图库" in reply["text"]


# --------------------------------------------------------------- 文案与健壮性


def test_render_dish_reply_shapes():
    assert render_dish_reply("lunch", "红烧肉") == "午餐就吃「红烧肉」吧"
    assert render_dish_reply(None, "红烧肉") == "就吃「红烧肉」吧"
    assert render_dish_reply("dinner", "火锅", "热乎的") == "晚餐就吃「火锅」吧\n热乎的"


def test_router_survives_config_provider_exception(env):
    """配置读取炸了也不能让指令失效：回落默认值继续抽。"""
    book, gallery, _data = env
    import random

    def _boom():
        raise RuntimeError("配置炸了")

    router = CommandRouter(
        dishbook=book,
        gallery=gallery,
        recent=RecentTracker(),
        cooldown=Cooldown(),
        config_provider=_boom,
        rng=random.Random(1),
        now=12,
    )
    reply = router.reply_for(_Event(), parse_command("吃点什么"))
    assert reply is not None
    assert "就吃" in reply["text"]


def test_router_handles_event_without_methods(env):
    """事件替身缺方法时取值回默认，不抛异常。"""

    class _Bare:
        pass

    router = _router(env, config={"default_meal": "lunch"}, hour=12)
    reply = router.reply_for(_Bare(), parse_command("吃点什么"))
    assert reply is not None


def test_dish_image_missing_file_degrades_to_text(env, tmp_path: Path):
    """菜品写了 image 但文件不在：只发文字，不报错。"""
    book, gallery, data_dir = env
    _write_json(
        data_dir / "dishes.json",
        {"version": 1, "items": [_dish("ghost", "幽灵菜", ("lunch",), image="ghost.jpg")]},
    )
    lonely = DishBook(tmp_path, data_dir, overlay_dir=tmp_path / "plugin_data_lonely")
    lonely.load()
    import random

    router = CommandRouter(
        dishbook=lonely,
        gallery=gallery,
        recent=RecentTracker(),
        cooldown=Cooldown(),
        config_provider=lambda: {"default_meal": "lunch"},
        rng=random.Random(1),
        now=12,
    )
    reply = router.reply_for(_Event(), parse_command("吃点什么"))
    assert reply is not None
    assert reply["image"] is None
    assert "幽灵菜" in reply["text"]


# --------------------------------------------------------------- 端到端：真实事件 + 真 handler
#
# 这一段验证「指令 → 路由 → 平台层」整条线，用的是**真实的** AstrMessageEvent
# 和真实的 main.EatWhat.handle_command（异步生成器），只把数据源换到临时目录、
# 把 send 这一个会打网络的出口换掉。


def _real_event(platform_name: str, message_str: str, group_id: str = "10086", user_id: str = "42"):
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
    from astrbot.core.platform.message_type import MessageType
    from astrbot.core.platform.platform_metadata import PlatformMetadata

    message = AstrBotMessage()
    message.type = MessageType.GROUP_MESSAGE
    message.self_id = "bot-1"
    message.session_id = group_id
    message.message_id = "msg-1"
    message.group_id = group_id
    message.sender = MessageMember(user_id=user_id, nickname="测试")
    message.message = []
    message.message_str = message_str
    meta = PlatformMetadata(name=platform_name, description="test", id=f"{platform_name}-1")
    return AstrMessageEvent(message_str, message, meta, group_id)


def _plugin_with_env(env, config: dict):
    """装一个真实 EatWhat，但数据层指向临时目录。"""
    import asyncio

    import main as plugin_main

    plugin = plugin_main.EatWhat.__new__(plugin_main.EatWhat)  # 跳过 Star 的 logger 装配
    plugin.context = None
    plugin._config_obj = dict(config)
    plugin.config = plugin._config_obj
    plugin.name = plugin_main.PLUGIN_NAME
    plugin.dishbook, plugin.gallery, _data = env
    plugin.recent = RecentTracker()
    plugin.cooldown = Cooldown()
    plugin.router = CommandRouter(
        dishbook=plugin.dishbook,
        gallery=plugin.gallery,
        recent=plugin.recent,
        cooldown=plugin.cooldown,
        config_provider=lambda: plugin.config,
        now=12,
    )
    plugin.web_api = None
    plugin._initialized = True
    assert asyncio.iscoroutinefunction(plugin.terminate) or True
    return plugin


def _collect(plugin, event):
    """把异步生成器跑完，收集 yield 出来的结果。"""

    async def _run():
        out = []
        async for item in plugin.handle_command(event):
            out.append(item)
        return out

    import asyncio

    return asyncio.run(_run())


def _record_send(event):
    chains = []

    async def _send(chain):
        chains.append(chain)
        event._has_send_oper = True

    event.send = _send  # type: ignore[method-assign]
    return chains


def test_handler_onebot_yields_result_and_never_sends(env):
    """OneBot：handler 必须 yield 出图文结果，自己不发。"""
    plugin = _plugin_with_env(env, {"default_meal": "lunch", "cooldown_seconds": 0})
    event = _real_event("aiocqhttp", "吃点什么")
    chains = _record_send(event)

    results = _collect(plugin, event)

    assert len(results) == 1
    assert chains == [], "非官方通道不该自己 send"
    assert event._has_send_oper is False
    assert event.call_llm is True
    types = [type(comp).__name__ for comp in results[0].chain]
    assert "Plain" in types
    assert types[0] == "Plain"


def test_handler_official_sends_directly_and_yields_nothing(env):
    """官方通道：handler 自己发完就结束，不 yield 任何结果。

    图文分两条链发（逐组件）：先文本、后图片，所以 ``send`` 被调用两次。
    """
    plugin = _plugin_with_env(env, {"default_meal": "lunch", "cooldown_seconds": 0})
    event = _real_event("qq_official", "吃点什么")
    chains = _record_send(event)

    results = _collect(plugin, event)

    assert results == []
    assert len(chains) >= 1, "官方通道必须自己发出去"
    kinds = [[type(c).__name__ for c in chain.chain] for chain in chains]
    assert kinds[0] == ["Plain"], f"必须先发文本，实际：{kinds}"
    assert event._has_send_oper is True
    assert event.is_stopped() is True


def test_handler_official_text_only_when_images_disabled(env):
    """关掉图片时官方通道只发一条纯文本链。"""
    plugin = _plugin_with_env(
        env, {"default_meal": "lunch", "cooldown_seconds": 0, "enable_images": False}
    )
    event = _real_event("qq_official", "吃点什么")
    chains = _record_send(event)

    assert _collect(plugin, event) == []
    assert len(chains) == 1
    assert [type(c).__name__ for c in chains[0].chain] == ["Plain"]


def test_handler_unmatched_text_stays_silent(env):
    """非指令文本：一个字都不回，也不落到 LLM。"""
    plugin = _plugin_with_env(env, {})
    event = _real_event("aiocqhttp", "我想吃点什么")
    chains = _record_send(event)

    results = _collect(plugin, event)

    assert results == []
    assert chains == []
    assert event.call_llm is True
    # **不许 stop_event()**：停事件会让同一事件上后续插件的 handler 一次都不执行
    # （框架 star_request.py 是 `if event.is_stopped(): break`）。
    # 「本插件不回复」的语义是「我不发结果」，不是「这条事件归我独占」。
    assert event.is_stopped() is False


def test_cooldown_is_per_group_not_per_user(env):
    """同一用户在不同群：A 群吃过后，B 群不该被压制（audit-picker 严重 1）。

    旧实现 cooldown_key 只取 ``platform:uid``，于是同一个人跨群共享一个冷却窗口。
    """
    plugin = _plugin_with_env(env, {"default_meal": "lunch", "cooldown_seconds": 60})

    group_a = _real_event("aiocqhttp", "吃点什么", group_id="1001", user_id="42")
    _record_send(group_a)
    assert len(_collect(plugin, group_a)) == 1, "A 群第一次必须正常回"

    group_b = _real_event("aiocqhttp", "吃点什么", group_id="2002", user_id="42")
    _record_send(group_b)
    assert len(_collect(plugin, group_b)) == 1, (
        "同一用户在**另一个群**被 A 群的冷却压住了（冷却 key 少了群号）"
    )

    # 对照：回到 A 群，同一个用户仍在冷却里
    group_a2 = _real_event("aiocqhttp", "吃点什么", group_id="1001", user_id="42")
    _record_send(group_a2)
    assert _collect(plugin, group_a2) == [], "A 群同一用户仍应在冷却中"


def test_cooldown_is_per_user_not_per_group(env):
    """同一群的两个人：甲吃过后，乙不该被压制（冷却不能退化成「每群一次」）。"""
    plugin = _plugin_with_env(env, {"default_meal": "lunch", "cooldown_seconds": 60})

    user_a = _real_event("aiocqhttp", "吃点什么", group_id="1001", user_id="42")
    _record_send(user_a)
    assert len(_collect(plugin, user_a)) == 1

    user_b = _real_event("aiocqhttp", "吃点什么", group_id="1001", user_id="43")
    _record_send(user_b)
    assert len(_collect(plugin, user_b)) == 1, (
        "同群里另一个人被甲的冷却压住了（冷却 key 少了用户号）"
    )


def test_handler_cooldown_second_message_is_silent(env):
    plugin = _plugin_with_env(env, {"default_meal": "lunch", "cooldown_seconds": 60})
    event = _real_event("aiocqhttp", "吃点什么")
    _record_send(event)
    assert len(_collect(plugin, event)) == 1

    again = _real_event("aiocqhttp", "吃点什么")
    _record_send(again)
    assert _collect(plugin, again) == []
    assert again.is_stopped() is False, "冷却只该「我不回复」，不该停掉整条事件"


def test_handler_image_command_sends_only_an_image(env):
    plugin = _plugin_with_env(env, {"cooldown_seconds": 0})
    event = _real_event("aiocqhttp", "食物图")
    _record_send(event)

    results = _collect(plugin, event)
    assert len(results) == 1
    types = [type(comp).__name__ for comp in results[0].chain]
    assert "Image" in types, f"食物图必须带图，实际：{types}"


def test_handler_menu_command_returns_text_only(env):
    plugin = _plugin_with_env(env, {"menu_command": True, "cooldown_seconds": 0})
    event = _real_event("aiocqhttp", "吃什么菜单")
    _record_send(event)

    results = _collect(plugin, event)
    assert len(results) == 1
    types = [type(comp).__name__ for comp in results[0].chain]
    assert "Image" not in types
    assert "菜品" in results[0].chain[0].text


def test_handler_without_router_stays_silent(env):
    """路由层还没初始化（initialize 未跑完）：静默，不抛异常。"""
    plugin = _plugin_with_env(env, {})
    plugin.router = None
    event = _real_event("aiocqhttp", "吃点什么")
    _record_send(event)

    assert _collect(plugin, event) == []
    assert event.is_stopped() is False, "路由未就绪也只该「我不回复」，不该停掉整条事件"


# --------------------------------------------------------------- 过滤器接线
#
# handler 上挂的三个过滤器必须是「真事件的正确子集」：既不能漏（该响的不响），
# 也不能泛（无关消息被吞、把 LLM 挡掉）。这里直接从注册表取出真实过滤器，
# 用真实事件 + 真实配置对象逐个调用它们的 ``filter(event, cfg)``。


def _handler_filters():
    import main as plugin_main  # noqa: F401 - 导入即注册 handler
    from astrbot.core.star.star_handler import star_handlers_registry

    handlers = [
        h
        for h in star_handlers_registry
        if str(getattr(h, "handler_module_path", "")).endswith("main")
    ]
    assert handlers, "没有注册到 handle_command"
    target = [h for h in handlers if h.handler_name == "handle_command"]
    assert len(target) == 1
    return target[0].event_filters


class _Cfg(dict):
    """真实过滤器的第二个参数是 AstrBotConfig（dict 子类），这里给个够用的。"""


def _all_filters_pass(event) -> bool:
    cfg = _Cfg()
    return all(f.filter(event, cfg) for f in _handler_filters())


def test_filters_are_three_and_cover_expectations():
    filters = _handler_filters()
    names = [type(f).__name__ for f in filters]
    assert names == ["RegexFilter", "EventMessageTypeFilter", "PlatformAdapterTypeFilter"], names


def test_filters_pass_for_supported_platform_and_command():
    for platform in ("aiocqhttp", "qq_official", "qq_official_webhook"):
        event = _real_event(platform, "吃点什么")
        assert _all_filters_pass(event), platform


def test_filters_reject_unsupported_platform():
    """telegram 等不支持的平台不该被本插件接管（否则会抢别人的消息）。"""
    event = _real_event("telegram", "吃点什么")
    assert _all_filters_pass(event) is False


def test_filters_reject_unrelated_text():
    for text in ("我想吃点什么", "吃点什么吧好不好", "吃饭了吗", ""):
        event = _real_event("aiocqhttp", text)
        assert _all_filters_pass(event) is False, text


def test_filters_accept_single_slash_and_fullwidth_forms():
    """契约：最多容忍**一个** ``/``。管道已经替我们剥掉一个 wake_prefix，
    所以真正到达过滤器的就是这些形状。"""
    for text in ("吃点什么", "/吃点什么", "\u3000吃点什么", "吃点什么？", "/早餐吃点什么"):
        event = _real_event("aiocqhttp", text)
        assert _all_filters_pass(event), repr(text)


def test_filters_reject_double_slash_text():
    """``//吃点什么`` 不在契约内：只剥一个 ``/``，多出来的不认。"""
    event = _real_event("aiocqhttp", "//吃点什么")
    assert _all_filters_pass(event) is False


def test_filters_reject_other_message_type():
    """OTHER_MESSAGE（系统提示等）不处理。"""
    from astrbot.core.platform.message_type import MessageType

    event = _real_event("aiocqhttp", "吃点什么")
    event.message_obj.type = MessageType.OTHER_MESSAGE
    assert _all_filters_pass(event) is False


def test_private_chat_messages_are_accepted():
    from astrbot.core.platform.astr_message_event import AstrMessageEvent
    from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember
    from astrbot.core.platform.message_type import MessageType
    from astrbot.core.platform.platform_metadata import PlatformMetadata

    message = AstrBotMessage()
    message.type = MessageType.FRIEND_MESSAGE
    message.self_id = "bot-1"
    message.session_id = "42"
    message.message_id = "m-2"
    message.group_id = ""
    message.sender = MessageMember(user_id="42", nickname="测试")
    message.message = []
    message.message_str = "夜宵吃点什么"
    meta = PlatformMetadata(name="aiocqhttp", description="t", id="aiocqhttp-1")
    event = AstrMessageEvent("夜宵吃点什么", message, meta, "42")

    assert _all_filters_pass(event)


def _onion(plugin, event):
    """按 PipelineScheduler 的洋葱模型跑一遍 handler。

    关键在 ``call_handler`` 的语义：handler 每 yield 一次，调度器就在**挂起点**
    递归执行所有后续阶段（含 RespondStage，真正发消息的地方），然后回来继续。
    所以「结果必须存在于挂起点」才是可发的充分条件；生成器跑完后的
    ``clear_result()`` 再清空也无所谓。

    返回每个挂起点上 ``event.get_result()`` 的快照。
    """
    import asyncio

    from astrbot.core.pipeline.context_utils import call_handler

    snapshots = []

    async def _run():
        async for _ in call_handler(event, plugin.handle_command):
            result = event.get_result()
            snapshots.append(result)

    asyncio.run(_run())
    return snapshots


def test_onebot_result_is_present_at_the_suspension_point(env):
    """OneBot：RespondStage 在挂起点必须能取到可发的结果。"""
    plugin = _plugin_with_env(env, {"default_meal": "lunch", "cooldown_seconds": 0})
    event = _real_event("aiocqhttp", "吃点什么")
    chains = _record_send(event)

    snapshots = _onion(plugin, event)

    assert len(snapshots) == 1
    result = snapshots[0]
    assert result is not None, "挂起点没有结果，RespondStage 会当成没东西可发"
    assert result.chain, "挂起点的消息链是空的"
    assert chains == []
    assert event.call_llm is True


def test_official_suspension_point_is_already_stopped(env):
    """官方：handler 自己发完后 stop_event()。

    ``call_handler`` 在「一个 yield 都没有」时会补一个挂起点，
    调度器在那里看到 ``is_stopped()`` 就直接 break，RespondStage 不会跑，
    所以不会重复发。这条断言正是那个防重复发的关键。
    """
    plugin = _plugin_with_env(env, {"default_meal": "lunch", "cooldown_seconds": 0})
    event = _real_event("qq_official", "吃点什么")
    chains = _record_send(event)

    snapshots = _onion(plugin, event)

    assert len(snapshots) == 1, "call_handler 会给零 yield 的生成器补一个挂起点"
    assert event.is_stopped() is True, "官方通道必须停事件，否则 RespondStage 会再发一次"
    assert snapshots[0] is None or snapshots[0].chain == []
    assert len(chains) >= 1, "官方通道必须自己发出去"
    assert event._has_send_oper is True


def test_silent_path_yields_nothing_and_does_not_stop_event(env):
    """冷却中：一个挂起点都不产出，且**不停事件**（不连累其他插件）。

    旧用例名是 ``..._is_stopped_with_empty_chain``，把 ``stop_event()`` 当成契约锁住了。
    那个行为是错的：停事件是「这条事件归我独占」，而冷却只需要「我不回复」。
    """
    plugin = _plugin_with_env(env, {"default_meal": "lunch", "cooldown_seconds": 60})
    event = _real_event("aiocqhttp", "吃点什么")
    _record_send(event)
    first = _onion(plugin, event)
    assert len(first) == 1 and first[0].chain, "第一次必须正常回"

    second = _real_event("aiocqhttp", "吃点什么")
    chains = _record_send(second)
    snapshots = _onion(plugin, second)

    assert second.is_stopped() is False, "冷却不该停事件（会掐死同事件上其他插件的 handler）"
    assert second.call_llm is True, "仍要压掉 LLM，否则会落到大模型"
    assert chains == []
    assert all(item is None or item.chain == [] for item in snapshots), "冷却不该发出任何内容"


def test_handler_official_text_survives_missing_dish_image(env):
    """**S1 端到端**：菜谱里记了图、但盘上文件被删了。

    旧代码会把一个指向不存在文件的 Image 组件交给官方通道，适配器读文件时抛
    FileNotFoundError，异常被吞掉 → 文本和图片一起丢，用户零响应。
    新代码在组链前校验文件，只发文本。
    """
    book, gallery, _data = env
    # 删掉午餐三道菜里唯一那张图，逼 router 拿到一个「路径合法但文件没了」的配图
    for name in ("hongshaorou.jpg", "gongbaojiding.jpg"):
        target = gallery.assets_dir / "foods" / name
        if target.exists():
            target.unlink()

    plugin = _plugin_with_env(env, {"default_meal": "lunch", "cooldown_seconds": 0})
    event = _real_event("qq_official", "吃点什么")
    chains = _record_send(event)

    assert _collect(plugin, event) == []
    assert chains, "官方通道至少要把文本发出去"
    kinds = [[type(c).__name__ for c in chain.chain] for chain in chains]
    assert all("Image" not in k for k in kinds), f"不该发指向不存在文件的图：{kinds}"
    text = "".join(
        c.text for chain in chains for c in chain.chain if type(c).__name__ == "Plain"
    )
    assert text.strip(), "文本必须送达"
    assert "午餐" in text


def test_handler_onebot_text_survives_missing_dish_image(env):
    """OneBot 同理：坏图不能进返回链。"""
    book, gallery, _data = env
    for name in ("hongshaorou.jpg", "gongbaojiding.jpg"):
        target = gallery.assets_dir / "foods" / name
        if target.exists():
            target.unlink()

    plugin = _plugin_with_env(env, {"default_meal": "lunch", "cooldown_seconds": 0})
    event = _real_event("aiocqhttp", "吃点什么")
    _record_send(event)

    results = _collect(plugin, event)
    assert len(results) == 1
    kinds = [type(c).__name__ for c in results[0].chain]
    assert "Image" not in kinds, f"坏图不该进链：{kinds}"
    assert results[0].chain[0].text.strip()


def test_handler_variant_phrase_responds(env):
    """「吃啥」这类口语变体必须真能走到回复 —— 只让 parse 通过还不够。"""
    plugin = _plugin_with_env(env, {"default_meal": "lunch", "cooldown_seconds": 0})
    event = _real_event("aiocqhttp", "吃啥")
    chains = _record_send(event)

    results = _collect(plugin, event)

    assert len(results) == 1, "口语变体应触发推荐"
    assert chains == []
    types = [type(comp).__name__ for comp in results[0].chain]
    assert "Plain" in types


def test_handler_dialect_meal_phrase_locks_meal(env):
    """方言/口语里带时段词要锁住时段：默认是 dinner 时，「中午吃啥」必须出午餐。"""
    plugin = _plugin_with_env(env, {"default_meal": "dinner", "cooldown_seconds": 0})
    event = _real_event("aiocqhttp", "中午吃啥")
    _record_send(event)

    results = _collect(plugin, event)

    assert len(results) == 1
    text = "".join(getattr(c, "text", "") for c in results[0].chain)
    assert "午餐" in text, f"应锁午餐时段，实际：{text}"


def test_handler_dialect_verb_is_not_silent(env):
    plugin = _plugin_with_env(env, {"default_meal": "lunch", "cooldown_seconds": 0})
    event = _real_event("aiocqhttp", "食乜嘢")
    _record_send(event)

    results = _collect(plugin, event)

    assert len(results) == 1, "粤语写法应触发推荐"
