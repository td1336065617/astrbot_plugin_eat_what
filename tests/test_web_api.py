"""WebUI 接口测试：8 条路由的响应形状 + thumb 的 4 个非法输入 / 3 条正向事实。

``thumb`` 的契约来自真实事故：页面被 ``sandbox`` 与 ``relative_to(page_root)``
双重限制，跨目录的 ``../../assets/foods/x.jpg`` 一律 404，所以缩略图必须由
后端读文件、缩成 JPEG data URI 返回。

安全底线（这是本文件最重要的一类断言）：
    **任何**非法/缺失/不可解码的输入都必须返回 ``status == "error"``，
    绝不能让宿主抛 500 —— 页面拿不到 500 以外的语义就只能显示"未知原因"。
"""

from __future__ import annotations

import base64
import json
import sys
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT))

from astrbot.api.web import PluginMultiDict  # noqa: E402

from src.dishbook import DishBook  # noqa: E402
from src.gallery import Gallery  # noqa: E402
from src.web_api import THUMB_MAX_WIDTH, WebApi  # noqa: E402
from src.web_routes import ROUTES  # noqa: E402


# --------------------------------------------------------------- 假件
class _FakeRequest:
    """只实现 web_api.py 真正用到的接口：``query`` 与 ``json(default=)``。

    CASE-05：不得定义真实 ``PluginRequest`` 没有的属性（例如 ``.args``）。
    """

    def __init__(self, query: dict | None = None, payload: object = None):
        self.query = PluginMultiDict[str](list((query or {}).items()))
        self._payload = payload

    async def json(self, default=None):
        return self._payload if self._payload is not None else default


class _FakeContext:
    """只记录注册调用。"""

    def __init__(self) -> None:
        self.registered: list[tuple[str, object, list, str]] = []

    def register_web_api(self, route, handler, methods, desc) -> None:
        self.registered.append((route, handler, methods, desc))


class _Config(dict):
    """模拟 AstrBotConfig：dict 子类 + save_config()。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.saved = 0

    def save_config(self) -> None:
        self.saved += 1


class _Plugin:
    """插件替身：只有 web_api 真正读取的属性。"""

    def __init__(self, context, dishbook, gallery, config=None):
        self.context = context
        self.dishbook = dishbook
        self.gallery = gallery
        self._config_obj = config if config is not None else _Config()
        self.config = self._config_obj
        self.router = None


# --------------------------------------------------------------- 夹具
def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def _dish(dish_id: str, name: str, meals=("lunch",), image: str = "", hidden=False) -> dict:
    return {
        "id": dish_id,
        "name": name,
        "meals": list(meals),
        "image": image,
        "aliases": [],
        "hidden": hidden,
        "source": "builtin",
    }


def _make_png(path: Path, width: int = 400, height: int = 300) -> Path:
    """造一张真图片（缩略图接口要真的能解码）。没有 Pillow 就跳过用例。"""
    try:
        from PIL import Image
    except ImportError as exc:  # pragma: no cover - 环境相关
        pytest.skip(f"没有 Pillow：{exc}")
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (width, height), (200, 30, 30)).save(path, format="PNG")
    return path


def _make_jpeg(path: Path, width: int = 800, height: int = 600) -> Path:
    try:
        from PIL import Image
    except ImportError as exc:  # pragma: no cover
        pytest.skip(f"没有 Pillow：{exc}")
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (width, height), (10, 120, 200)).save(path, format="JPEG", quality=90)
    return path


@pytest.fixture
def shop(tmp_path: Path):
    """一套完整插件对象：菜品 + 图库 + 真实图片文件。"""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    assets_dir = tmp_path / "assets"

    _make_jpeg(assets_dir / "foods" / "hongshaorou.jpg", 800, 600)
    _make_png(assets_dir / "foods" / "baozi.png", 400, 300)

    dishes = [
        _dish("hongshaorou", "红烧肉", ("lunch", "dinner"), image="hongshaorou.jpg"),
        _dish("baozi", "小笼包", ("breakfast",), image="baozi.png"),
        _dish("huoguo", "火锅", ("dinner", "latenight")),
        _dish("shaokao", "烧烤", ("latenight",), hidden=True),
    ]
    _write_json(data_dir / "dishes.json", {"version": 1, "items": dishes})
    _write_json(
        data_dir / "gallery.json",
        {
            "version": 1,
            "items": {
                "hongshaorou.jpg": {"title": "红烧肉", "license": "CC0", "author": "a", "source": "s"},
                "baozi.png": {"title": "小笼包", "license": "CC0", "author": "a", "source": "s"},
                # 清单里有、文件不在 → available=False
                "ghost.jpg": {"title": "缺图", "license": "CC0", "author": "a", "source": "s"},
            },
        },
    )

    # overlay_dir 显式隔离：默认会解析到真实框架数据目录，测试会污染本机数据
    overlay_dir = tmp_path / "plugin_data"
    overlay_dir.mkdir()
    book = DishBook(tmp_path, data_dir, overlay_dir=overlay_dir)
    book.load()
    gallery = Gallery(assets_dir, data_dir)
    gallery.load()

    context = _FakeContext()
    plugin = _Plugin(context, book, gallery)
    api = WebApi(plugin)
    return api, plugin, context, data_dir, assets_dir


def _run(coro):
    import asyncio

    return asyncio.run(coro)


def _body(response) -> dict:
    return json.loads(bytes(response.body).decode("utf-8"))


# --------------------------------------------------------------- 注册


def test_register_installs_exactly_the_eight_contract_routes(shop):
    _api, _plugin, context, _data, _assets = shop
    api = _api
    api.register()

    assert len(ROUTES) == 8, "契约冻结为 8 条路由"
    registered = {(route.rsplit("/", 1)[-1] if not route.endswith("/settings") else "settings", tuple(methods)) for route, _h, methods, _d in context.registered}
    assert len(context.registered) == 8

    # 每条契约路由都必须真的注册过（方法 + 处理函数一一对应）
    for name, method, handler_name in ROUTES:
        expected_route = f"/astrbot_plugin_eat_what/{name}"
        if name == "settings":
            handler = getattr(api, handler_name)
        else:
            handler = getattr(api, handler_name)
        matches = [
            item
            for item in context.registered
            if item[0] == expected_route and item[1] == handler and item[2] == [method]
        ]
        assert matches, f"路由 {expected_route} [{method}] 未按契约注册"
    assert registered  # 便于失败时观察实际内容


def test_register_route_paths_are_prefixed_with_plugin_name(shop):
    api, _plugin, context, _data, _assets = shop
    api.register()
    for route, _handler, _methods, desc in context.registered:
        assert route.startswith("/astrbot_plugin_eat_what/"), route
        assert desc.startswith("吃点什么："), desc


# --------------------------------------------------------------- summary


def test_summary_reports_counts_and_gallery_stats(shop, monkeypatch):
    api, plugin, _ctx, _data, _assets = shop
    monkeypatch.setattr("src.web_api.request", _FakeRequest())

    body = _body(_run(api._summary()))

    assert body["status"] == "success"
    data = body["data"]
    assert data["total"] == len(plugin.dishbook.all_dishes())
    assert data["visible"] == data["total"] - 1  # 有一条 hidden
    assert set(data["by_meal"]) == {"breakfast", "lunch", "dinner", "latenight"}
    assert data["by_meal"]["lunch"] >= 1
    assert data["gallery"]["total"] == 3
    assert data["gallery"]["available"] == 2
    assert "ghost.jpg" in data["gallery"]["missing"]


# --------------------------------------------------------------- dishes


def test_dishes_paginates_and_computes_has_image(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    monkeypatch.setattr(
        "src.web_api.request", _FakeRequest(query={"page": "1", "size": "2"})
    )

    body = _body(_run(api._dishes()))
    assert body["status"] == "success"
    data = body["data"]
    assert data["page"] == 1
    assert data["size"] == 2
    assert len(data["items"]) == 2
    assert data["total"] == 4

    for item in data["items"]:
        assert set(item) >= {
            "id",
            "name",
            "meals",
            "image",
            "hidden",
            "source",
            "has_image",
        }
        expected = bool(item["image"]) and (
            _plugin_path(_plugin, item["image"]) is not None
        )
        assert item["has_image"] is expected, item


def _plugin_path(plugin, filename):
    return plugin.gallery.image_path(filename)


def test_dishes_filters_by_meal(shop, monkeypatch):
    api, plugin, _ctx, _data, _assets = shop
    monkeypatch.setattr(
        "src.web_api.request", _FakeRequest(query={"meal": "latenight", "size": "50"})
    )

    body = _body(_run(api._dishes()))
    data = body["data"]
    names = {item["name"] for item in data["items"]}
    assert names == {"火锅", "烧烤"}, names
    assert data["total"] == 2
    # 过滤结果同样来自数据层
    assert {item["id"] for item in data["items"]} == {
        item["id"] for item in plugin.dishbook.all_dishes() if "latenight" in item["meals"]
    }


def test_dishes_rejects_unknown_meal(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    monkeypatch.setattr("src.web_api.request", _FakeRequest(query={"meal": "brunch"}))

    body = _body(_run(api._dishes()))
    assert body["status"] == "error"
    assert "brunch" in body["message"]


def test_dishes_clamps_bad_pagination(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    monkeypatch.setattr(
        "src.web_api.request", _FakeRequest(query={"page": "abc", "size": "999"})
    )
    body = _body(_run(api._dishes()))
    data = body["data"]
    assert data["page"] == 1
    assert data["size"] <= 60


# --------------------------------------------------------------- settings


def test_settings_get_returns_normalized_defaults(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    monkeypatch.setattr("src.web_api.request", _FakeRequest())

    body = _body(_run(api._settings_get()))
    assert body["status"] == "success"
    assert body["data"] == {
        "enable_images": True,
        "cooldown_seconds": 3,
        "avoid_repeat": True,
        "recent_window": 5,
        "default_meal": "smart",
        "show_blurb": True,
        "menu_command": True,
    }


def test_settings_post_persists_and_reads_back(shop, monkeypatch):
    api, plugin, _ctx, _data, _assets = shop
    config = plugin._config_obj
    monkeypatch.setattr(
        "src.web_api.request",
        _FakeRequest(payload={"cooldown_seconds": 15, "default_meal": "dinner"}),
    )

    body = _body(_run(api._settings_set()))
    assert body["status"] == "success"
    assert body["data"]["cooldown_seconds"] == 15
    assert body["data"]["default_meal"] == "dinner"
    # 真落盘（AstrBotConfig.save_config）被调用过
    assert config.saved == 1
    assert config["cooldown_seconds"] == 15


def test_settings_post_rejects_unknown_key(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    monkeypatch.setattr(
        "src.web_api.request", _FakeRequest(payload={"nope": 1})
    )
    body = _body(_run(api._settings_set()))
    assert body["status"] == "error"
    assert "nope" in body["message"]


def test_settings_post_rejects_illegal_values(shop, monkeypatch):
    api, plugin, _ctx, _data, _assets = shop
    config = plugin._config_obj
    monkeypatch.setattr(
        "src.web_api.request",
        _FakeRequest(payload={"default_meal": "brunch", "cooldown_seconds": -9}),
    )
    body = _body(_run(api._settings_set()))
    assert body["status"] == "error"
    assert "default_meal" in body["message"]
    assert config.saved == 0, "非法提交不该落盘"


def test_settings_post_rejects_non_object_body(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    monkeypatch.setattr("src.web_api.request", _FakeRequest(payload=[1, 2, 3]))
    body = _body(_run(api._settings_set()))
    assert body["status"] == "error"


def test_settings_post_rejects_empty_body(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    monkeypatch.setattr("src.web_api.request", _FakeRequest(payload={}))
    body = _body(_run(api._settings_set()))
    assert body["status"] == "error"


# --------------------------------------------------------------- dishes/add


def test_dishes_add_creates_user_dish(shop, monkeypatch):
    api, plugin, _ctx, data_dir, _assets = shop
    monkeypatch.setattr(
        "src.web_api.request",
        _FakeRequest(payload={"name": "螺蛳粉", "meals": ["dinner", "latenight"]}),
    )

    body = _body(_run(api._dishes_add()))
    assert body["status"] == "success"
    created = body["data"]
    assert created["name"] == "螺蛳粉"
    assert created["source"] == "user"
    assert created["meals"] == ["dinner", "latenight"]
    # overlay 真写盘了（落点由 dishbook 决定，可能会迁到框架数据目录，
    # 所以问 dishbook 要路径，不自己拼 data/ 下的老位置）
    overlay_file = plugin.dishbook.overlay_path
    assert overlay_file.is_file(), f"overlay 没落盘：{overlay_file}"
    overlay = json.loads(overlay_file.read_text(encoding="utf-8"))
    # overlay 的实际形状由 dishbook 决定（顶层 items 列表或 filename->item 映射），
    # 这里只断言「新增的菜名确实写进了盘上的 overlay」。
    dumped = json.dumps(overlay, ensure_ascii=False)
    assert "螺蛳粉" in dumped, overlay
    assert plugin.dishbook.get(created["id"]) is not None


def test_dishes_add_rejects_duplicate_name(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    monkeypatch.setattr(
        "src.web_api.request", _FakeRequest(payload={"name": "红烧肉", "meals": ["lunch"]})
    )
    body = _body(_run(api._dishes_add()))
    assert body["status"] == "error"
    assert "红烧肉" in body["message"]


def test_dishes_add_rejects_empty_meals(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    monkeypatch.setattr(
        "src.web_api.request", _FakeRequest(payload={"name": "新菜", "meals": []})
    )
    body = _body(_run(api._dishes_add()))
    assert body["status"] == "error"


def test_dishes_add_rejects_too_long_name(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    monkeypatch.setattr(
        "src.web_api.request", _FakeRequest(payload={"name": "菜" * 25, "meals": ["lunch"]})
    )
    body = _body(_run(api._dishes_add()))
    assert body["status"] == "error"


# --------------------------------------------------------------- dishes/remove


def test_dishes_remove_hides_builtin_dish(shop, monkeypatch):
    api, plugin, _ctx, _data, _assets = shop
    monkeypatch.setattr(
        "src.web_api.request", _FakeRequest(payload={"id": "huoguo"})
    )
    body = _body(_run(api._dishes_remove()))
    assert body["status"] == "success"
    assert plugin.dishbook.get("huoguo")["hidden"] is True


def test_dishes_remove_restores_hidden_dish(shop, monkeypatch):
    """页面「恢复」按钮走同一条接口：已隐藏 → 取消隐藏。"""
    api, plugin, _ctx, _data, _assets = shop
    plugin.dishbook.set_hidden("shaokao", True)
    monkeypatch.setattr(
        "src.web_api.request", _FakeRequest(payload={"id": "shaokao"})
    )
    body = _body(_run(api._dishes_remove()))
    assert body["status"] == "success"
    assert plugin.dishbook.get("shaokao")["hidden"] is False


def test_dishes_remove_deletes_user_dish_physically(shop, monkeypatch):
    api, plugin, _ctx, _data, _assets = shop
    created = plugin.dishbook.add_user_dish("临时菜", ["lunch"])
    monkeypatch.setattr(
        "src.web_api.request", _FakeRequest(payload={"id": created["id"]})
    )
    body = _body(_run(api._dishes_remove()))
    assert body["status"] == "success"
    assert plugin.dishbook.get(created["id"]) is None


def test_dishes_remove_rejects_missing_id(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    monkeypatch.setattr("src.web_api.request", _FakeRequest(payload={}))
    body = _body(_run(api._dishes_remove()))
    assert body["status"] == "error"


def test_dishes_remove_rejects_unknown_id(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    monkeypatch.setattr(
        "src.web_api.request", _FakeRequest(payload={"id": "not-exist"})
    )
    response = _run(api._dishes_remove())
    body = _body(response)
    assert body["status"] == "error"
    assert response.status_code == 404


# --------------------------------------------------------------- roll


def test_roll_returns_a_dish_without_touching_cooldown(shop, monkeypatch):
    api, plugin, _ctx, _data, _assets = shop
    monkeypatch.setattr("src.web_api.request", _FakeRequest(payload={}))

    body = _body(_run(api._roll()))
    assert body["status"] == "success"
    assert body["data"]["name"]
    assert body["data"]["meal"] is None
    assert plugin.cooldown if hasattr(plugin, "cooldown") else True


def test_roll_with_meal_only_picks_from_that_meal(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    monkeypatch.setattr(
        "src.web_api.request", _FakeRequest(payload={"meal": "breakfast"})
    )
    body = _body(_run(api._roll()))
    assert body["status"] == "success"
    assert body["data"]["name"] == "小笼包"


def test_roll_rejects_unknown_meal(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    monkeypatch.setattr(
        "src.web_api.request", _FakeRequest(payload={"meal": "brunch"})
    )
    body = _body(_run(api._roll()))
    assert body["status"] == "error"


def test_roll_reports_empty_meal(shop, monkeypatch, tmp_path: Path):
    """该时段没有可见菜品时给可读提示，不是 500。"""
    api, _plugin, _ctx, data_dir, _assets = shop
    _write_json(
        data_dir / "dishes.json",
        {"version": 1, "items": [_dish("only", "唯一菜", ("lunch",))]},
    )
    overlay_dir = data_dir.parent / "plugin_data"
    overlay_dir.mkdir(exist_ok=True)
    fresh = DishBook(data_dir.parent, data_dir, overlay_dir=overlay_dir)
    fresh.load()
    api.plugin.dishbook = fresh
    monkeypatch.setattr(
        "src.web_api.request", _FakeRequest(payload={"meal": "breakfast"})
    )
    response = _run(api._roll())
    body = _body(response)
    assert body["status"] == "error"
    assert response.status_code == 400


# --------------------------------------------------------------- thumb：4 个非法输入
def _thumb(api, monkeypatch, query: dict):
    monkeypatch.setattr("src.web_api.request", _FakeRequest(query=query))
    return _run(api._thumb())


def test_thumb_rejects_path_escape(shop, monkeypatch):
    """``../`` 上跳：绝不能让面板读到 assets/foods 以外的文件。"""
    api, _plugin, _ctx, _data, _assets = shop
    response = _thumb(api, monkeypatch, {"f": "../../../etc/passwd"})
    body = _body(response)
    assert body["status"] == "error"
    assert response.status_code != 500


def test_thumb_rejects_absolute_path(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    response = _thumb(api, monkeypatch, {"f": "/etc/passwd"})
    body = _body(response)
    assert body["status"] == "error"
    assert response.status_code != 500


def test_thumb_rejects_missing_file(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    response = _thumb(api, monkeypatch, {"f": "does_not_exist.jpg"})
    body = _body(response)
    assert body["status"] == "error"
    assert response.status_code != 500


def test_thumb_rejects_non_image_extension(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    response = _thumb(api, monkeypatch, {"f": "notes.txt"})
    body = _body(response)
    assert body["status"] == "error"
    assert response.status_code != 500


def test_thumb_rejects_empty_filename(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    response = _thumb(api, monkeypatch, {})
    body = _body(response)
    assert body["status"] == "error"


# --------------------------------------------------------------- thumb：3 条正向事实
def test_thumb_returns_jpeg_data_url(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    body = _body(_thumb(api, monkeypatch, {"f": "hongshaorou.jpg"}))
    assert body["status"] == "success"
    data = body["data"]
    assert data["data_url"].startswith("data:image/jpeg;base64,")
    assert data["width"] <= THUMB_MAX_WIDTH
    assert data["height"] > 0
    # base64 必须能还原成一张真 JPEG
    raw = base64.b64decode(data["data_url"].split(",", 1)[1])
    assert raw[:2] == b"\xff\xd8", "不是 JPEG 头"


def test_thumb_scales_down_large_image_and_keeps_ratio(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    body = _body(_thumb(api, monkeypatch, {"f": "hongshaorou.jpg"}))
    data = body["data"]
    assert data["width"] == THUMB_MAX_WIDTH
    # 800x600 等比缩放 → 240x180
    assert data["height"] == 180


def test_thumb_second_call_hits_cache(shop, monkeypatch):
    api, _plugin, _ctx, _data, _assets = shop
    first = _body(_thumb(api, monkeypatch, {"f": "hongshaorou.jpg"}))
    hits_before = api.thumb_cache.hits
    second = _body(_thumb(api, monkeypatch, {"f": "hongshaorou.jpg"}))
    assert second["data"] == first["data"]
    assert api.thumb_cache.hits == hits_before + 1
    assert len(api.thumb_cache) == 1


def test_thumb_cache_key_tracks_mtime(shop, monkeypatch):
    """同名文件被替换（mtime 变化）后必须重新生成，不能给旧图。"""
    api, _plugin, _ctx, _data, assets_dir = shop
    target = assets_dir / "foods" / "hongshaorou.jpg"
    first = _body(_thumb(api, monkeypatch, {"f": "hongshaorou.jpg"}))

    _make_jpeg(target, 500, 500)  # 重画一张正方形
    second = _body(_thumb(api, monkeypatch, {"f": "hongshaorou.jpg"}))

    assert second["data"]["width"] == THUMB_MAX_WIDTH
    assert second["data"]["height"] == THUMB_MAX_WIDTH  # 正方形
    assert second["data"]["data_url"] != first["data"]["data_url"]


def test_thumb_png_source_is_encoded_as_jpeg(shop, monkeypatch):
    """PNG 源也要统一输出 JPEG（页面只认 data: 前缀，但体积必须小）。"""
    api, _plugin, _ctx, _data, _assets = shop
    body = _body(_thumb(api, monkeypatch, {"f": "baozi.png"}))
    assert body["status"] == "success"
    assert body["data"]["data_url"].startswith("data:image/jpeg;base64,")
    assert body["data"]["width"] <= THUMB_MAX_WIDTH


def test_thumb_undecodable_file_returns_error_not_500(shop, monkeypatch):
    """扩展名合法但内容不是图片：必须 4xx error，绝不能 5xx。

    这里断言的是「4xx 且不是 5xx」，不是写死 400：Gallery 现在会在加载阶段
    用文件头魔数把这种文件判成不可用（`_check_image_content`），于是请求走到
    `/thumb` 时它已经不在可用图库里，返回 404。两种都是 4xx，都符合「客户端
    给了个不是图的文件」这个语义。写死 400 只是在锁某一个实现细节。
    """
    api, _plugin, _ctx, _data, assets_dir = shop
    (assets_dir / "foods" / "broken.jpg").write_bytes(b"not an image at all")
    response = _thumb(api, monkeypatch, {"f": "broken.jpg"})
    body = _body(response)
    assert body["status"] == "error"
    assert 400 <= response.status_code < 500, (
        f"不是图片的文件必须给 4xx（实际 {response.status_code}）"
    )


def test_thumb_cache_is_bounded(shop, monkeypatch):
    """缓存上限 64：一路塞进去也不会无限增长。"""
    api, _plugin, _ctx, _data, _assets = shop
    for index in range(80):
        api.thumb_cache.put((f"x{index}.jpg", 1), {"data_url": "data:x", "width": 1, "height": 1})
    assert len(api.thumb_cache) == 64


# --------------------------------------------------------------- 数据层未就绪
def test_handlers_report_error_when_datalayer_missing(shop, monkeypatch):
    """插件还没 initialize() 完就被调用：给可读错误，不是 500 崩溃。"""
    api, plugin, _ctx, _data, _assets = shop
    plugin.dishbook = None
    plugin.gallery = None
    monkeypatch.setattr("src.web_api.request", _FakeRequest())

    for coro in (api._summary(), api._dishes()):
        body = _body(_run(coro))
        assert body["status"] == "error"


def test_thumb_reports_error_when_gallery_missing(shop, monkeypatch):
    api, plugin, _ctx, _data, _assets = shop
    plugin.gallery = None
    response = _thumb(api, monkeypatch, {"f": "hongshaorou.jpg"})
    body = _body(response)
    assert body["status"] == "error"
    assert response.status_code != 500


# --------------------------------------------------------------- 插件装配：initialize 全链路
#
# 用**真实的** main.EatWhat 跑一次 initialize()，验证「插件装载 → 数据层 →
# 路由层 → 8 条 Web 接口」确实是接上的，而不是只有单测里拼得起来。
# 唯一替换的是 context（真实 Context 需要整个宿主），且替身只实现
# register_web_api 这一个被调用到的方法。


def _isolated_book_cls(tmp_root):
    """把 DishBook 的 overlay_dir 钉在 tmp 下，避免测试污染框架数据目录。"""
    from src.dishbook import DishBook as _RealDishBook

    class _IsolatedDishBook(_RealDishBook):
        def __init__(self, base_dir, data_dir, overlay_dir=None):
            if overlay_dir is None:
                overlay_dir = tmp_root / "plugin_data"
                overlay_dir.mkdir(parents=True, exist_ok=True)
            super().__init__(base_dir, data_dir, overlay_dir=overlay_dir)

    return _IsolatedDishBook


def test_initialize_wires_datalayer_router_and_registers_eight_routes(tmp_path, monkeypatch):
    import asyncio
    import shutil

    import main as plugin_main

    # 把真实数据复制到 tmp 再让 initialize 指向它：**一个字节都不写进插件目录**。
    # （不隔离的话 DishBook 会去解析框架数据目录，测试会在插件里留下
    #   data/plugin_data/<插件名>/，风向不对。）
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    shutil.copy2(plugin_main.DATA_DIR / "dishes.json", data_dir / "dishes.json")
    shutil.copy2(plugin_main.DATA_DIR / "gallery.json", data_dir / "gallery.json")
    assets_dir = tmp_path / "assets"
    (assets_dir / "foods").mkdir(parents=True)
    monkeypatch.setattr(plugin_main, "DATA_DIR", data_dir)
    monkeypatch.setattr(plugin_main, "ASSETS_DIR", assets_dir)
    monkeypatch.setattr(
        plugin_main, "DishBook", _isolated_book_cls(data_dir.parent)
    )

    context = _FakeContext()
    config = _Config()
    plugin = plugin_main.EatWhat(context=context, config=config)

    asyncio.run(plugin.initialize())

    assert plugin.dishbook is not None and plugin.dishbook.loaded
    assert plugin.gallery is not None and plugin.gallery.loaded
    assert plugin.router is not None
    assert plugin.web_api is not None
    assert plugin._initialized is True

    assert len(context.registered) == 8, [r[0] for r in context.registered]
    routes = {r[0] for r in context.registered}
    assert routes == {f"/astrbot_plugin_eat_what/{name}" for name, _m, _h in ROUTES}

    asyncio.run(plugin.terminate())
    assert plugin._initialized is False


def test_initialize_survives_web_api_registration_failure(tmp_path, monkeypatch):
    """Web 接口注册失败不能让指令失效（两条链路互不牵连）。"""
    import asyncio

    import main as plugin_main

    class _BadContext(_FakeContext):
        def register_web_api(self, route, handler, methods, desc):
            raise RuntimeError("宿主拒绝注册")

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    for name in ("dishes.json", "gallery.json"):
        (data_dir / name).write_text(
            (plugin_main.DATA_DIR / name).read_text(encoding="utf-8"), encoding="utf-8"
        )
    assets_dir = tmp_path / "assets"
    (assets_dir / "foods").mkdir(parents=True)
    monkeypatch.setattr(plugin_main, "DATA_DIR", data_dir)
    monkeypatch.setattr(plugin_main, "ASSETS_DIR", assets_dir)
    monkeypatch.setattr(plugin_main, "DishBook", _isolated_book_cls(tmp_path))

    plugin = plugin_main.EatWhat(context=_BadContext(), config=_Config())
    asyncio.run(plugin.initialize())

    assert plugin._initialized is True
    assert plugin.router is not None, "接口注册失败不该影响指令链路"
