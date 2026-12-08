"""WebUI 后台接口：管理页的 8 条路由。

路由表来自 :mod:`src.web_routes`（页面与后端的唯一契约），这里只负责
把每条路由实现出来。路径前缀由 AstrBot 按插件名拼装::

    /api/v1/plugins/extensions/<插件目录名>/<endpoint>

两条真实事故换来的约束：

1. 所有响应必须走 ``json_response`` / ``error_response``。手搓
   ``JSONResponse({"code": 0, ...})`` 会让宿主桥接层取不到 ``data``，
   页面里所有数字永远是 0。
2. 缩略图必须走本模块的 ``thumb`` 接口返回 data URI。页面被
   ``sandbox`` 与 ``relative_to(page_root)`` 双重限制，跨目录的
   ``../../assets/foods/xxx.jpg`` 一律 404。

``thumb`` 的额外约定：原图等比缩到宽 ≤240px、JPEG q=70、base64 成
``data:image/jpeg;base64,...``；文件名校验只走 ``Gallery.image_path()``，
任何非法输入、缺失文件、解码失败都返回 ``error_response``（绝不放 500）。
"""

from __future__ import annotations

import base64
import io
from collections import OrderedDict
from pathlib import Path
from typing import Any, Optional

from astrbot.api import logger
from astrbot.api.web import error_response, json_response, request

try:  # 包内相对导入（正常加载）
    from .commands import DEFAULTS, normalize_settings
    from .dishbook import MEALS
    from .web_routes import ROUTES
except ImportError:  # pragma: no cover - 兼容以模块方式直接导入
    logger.debug("包内相对导入不可用，退回到顶层模块导入")
    from commands import DEFAULTS, normalize_settings
    from dishbook import MEALS
    from web_routes import ROUTES

#: 接口路径前缀（宿主会拼在 /api/v1/plugins/extensions/<插件名> 之后）
PLUGIN_NAME = "astrbot_plugin_eat_what"
ROUTE_PREFIX = f"/{PLUGIN_NAME}"

#: 缩略图最大宽度（页面格子宽度约 200px，留一点余量给高分屏）
THUMB_MAX_WIDTH = 240
#: 缩略图 JPEG 质量
THUMB_QUALITY = 70
#: 缩略图内存缓存条数上限
THUMB_CACHE_LIMIT = 64

#: 分页默认值与上限
DEFAULT_PAGE_SIZE = 12
MAX_PAGE_SIZE = 60


class _ThumbCache:
    """按 ``文件名 + mtime`` 缓存的缩略图 LRU（进程内，线程不安全但够用）。

    时间戳一起进 key 是必要的：图被替换后 mtime 变化，旧缓存自然失效，
    不需要任何显式的失效逻辑。
    """

    def __init__(self, limit: int = THUMB_CACHE_LIMIT) -> None:
        self._limit = max(1, int(limit))
        self._items: "OrderedDict[tuple, dict[str, Any]]" = OrderedDict()
        self.hits = 0
        self.misses = 0

    def get(self, key: tuple) -> Optional[dict[str, Any]]:
        try:
            value = self._items[key]
        except KeyError:
            self.misses += 1
            return None
        self._items.move_to_end(key)
        self.hits += 1
        return value

    def put(self, key: tuple, value: dict[str, Any]) -> None:
        self._items[key] = value
        self._items.move_to_end(key)
        while len(self._items) > self._limit:
            self._items.popitem(last=False)

    def clear(self) -> None:
        self._items.clear()

    def __len__(self) -> int:
        return len(self._items)


class WebApi:
    """把插件状态暴露给管理页。

    只读 ``plugin`` 上已经装好的数据层，不自己 new 一份，避免管理页
    看到的菜品与指令抽到的菜品不是同一份。
    """

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin
        self.thumb_cache = _ThumbCache()

    # ------------------------------------------------------------------ 注册
    def register(self) -> None:
        """按 :data:`src.web_routes.ROUTES` 注册全部接口。"""
        registered = 0
        for name, method, handler_name in ROUTES:
            handler = getattr(self, handler_name, None)
            if handler is None or not callable(handler):
                logger.error("路由 %s 的处理函数 %s 不存在，跳过", name, handler_name)
                continue
            route = f"{ROUTE_PREFIX}/{name}"
            try:
                self.plugin.context.register_web_api(
                    route, handler, [method], self._describe(name, method)
                )
                registered += 1
            except Exception as exc:  # noqa: BLE001 - 单条失败不该拖垮其余路由
                logger.error("注册 Web API %s 失败：%s", route, exc)
        logger.debug("吃点什么：已注册 %d/%d 个 Web API 路由", registered, len(ROUTES))

    @staticmethod
    def _describe(name: str, method: str) -> str:
        titles = {
            "summary": "概览统计",
            "dishes": "菜品列表",
            "settings": "读取设置" if method == "GET" else "保存设置",
            "dishes/add": "添加菜品",
            "dishes/remove": "隐藏/恢复菜品",
            "roll": "试抽一次",
            "thumb": "菜品缩略图",
        }
        return f"吃点什么：{titles.get(name, name)}"

    # ------------------------------------------------------------------ 数据层
    @property
    def dishbook(self) -> Any:
        book = getattr(self.plugin, "dishbook", None)
        if book is None:
            raise RuntimeError("菜品数据层尚未初始化")
        return book

    @property
    def gallery(self) -> Any:
        gallery = getattr(self.plugin, "gallery", None)
        if gallery is None:
            raise RuntimeError("图库数据层尚未初始化")
        return gallery

    def _settings(self) -> dict[str, Any]:
        """当前生效的设置（归一化后，正好 7 个字段）。"""
        raw = getattr(self.plugin, "config", None)
        return normalize_settings(raw)

    def _config_obj(self) -> Any:
        obj = getattr(self.plugin, "_config_obj", None)
        if isinstance(obj, dict):
            return obj
        raw = getattr(self.plugin, "config", None)
        return raw if isinstance(raw, dict) else {}

    # ------------------------------------------------------------------ 只读
    async def _summary(self):
        """概览：菜品总数/可见数/按时段分布 + 图库可用情况。"""
        try:
            book = self.dishbook
            gallery = self.gallery
            items = book.all_dishes()
            total = len(items)
            visible = sum(1 for item in items if not item.get("hidden"))
            by_meal = book.counts_by_meal()
            stats = gallery.stats()
        except Exception as exc:  # noqa: BLE001 - 数据层未就绪给出可读错误
            logger.error("读取概览数据失败：%s", exc, exc_info=True)
            return error_response(f"读取概览失败：{exc}", status_code=500)

        return ok(
            {
                # 版本号的唯一出口：页面左下的版本标记读这个字段，不再写死。
                # 取不到就给空串，页面自己隐藏——绝不在这里再抄一份版本字面量。
                "version": str(getattr(self.plugin, "version", "") or ""),
                "total": int(total),
                "visible": int(visible),
                "by_meal": {meal: int(by_meal.get(meal, 0) or 0) for meal in MEALS},
                "gallery": {
                    "total": int(stats.get("total") or 0),
                    "available": int(stats.get("available") or 0),
                    "missing": list(stats.get("missing") or []),
                },
            }
        )

    async def _dishes(self):
        """菜品分页列表；``meal`` 可选，按可见性不过滤（隐藏项也要显示）。"""
        page = _int_arg("page", 1, minimum=1, maximum=100000)
        size = _int_arg("size", DEFAULT_PAGE_SIZE, minimum=1, maximum=MAX_PAGE_SIZE)
        meal_raw = (request.query.get("meal", "") or "").strip()
        if meal_raw and meal_raw not in MEALS:
            return error_response(f"未知时段：{meal_raw}（合法值：{'、'.join(MEALS)}）")
        meal = meal_raw or None

        try:
            items = self.dishbook.all_dishes()
            gallery = self.gallery
        except Exception as exc:  # noqa: BLE001
            logger.error("读取菜品列表失败：%s", exc, exc_info=True)
            return error_response(f"读取菜品失败：{exc}", status_code=500)

        if meal is not None:
            items = [item for item in items if meal in (item.get("meals") or [])]

        total = len(items)
        start = (page - 1) * size
        window = items[start : start + size] if start < total else []

        payload = []
        for item in window:
            filename = item.get("image") or ""
            payload.append(
                {
                    "id": item.get("id", ""),
                    "name": item.get("name", ""),
                    "meals": list(item.get("meals") or []),
                    "image": filename,
                    "hidden": bool(item.get("hidden")),
                    "source": item.get("source", ""),
                    # has_image 口径：image 非空 且 Gallery.image_path() 能解析出真实文件
                    "has_image": bool(filename) and _has_image(gallery, filename),
                }
            )

        return ok({"items": payload, "total": total, "page": page, "size": size})

    async def _settings_get(self):
        """读取 7 个设置项（页面按扁平字段读）。"""
        try:
            return ok(self._settings())
        except Exception as exc:  # noqa: BLE001
            logger.error("读取设置失败：%s", exc, exc_info=True)
            return error_response(f"读取设置失败：{exc}", status_code=500)

    # ------------------------------------------------------------------ 写
    async def _settings_set(self):
        """保存设置：只接受认识的键，非法值一律回 400（不悄悄落盘）。"""
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("请求体必须是 JSON 对象")
        if not payload:
            return error_response("请求体为空，没有可保存的设置")

        unknown = sorted(set(payload) - set(DEFAULTS))
        if unknown:
            return error_response(f"未知设置项：{'、'.join(unknown)}")

        config = self._config_obj()
        merged = dict(config)
        merged.update(payload)
        settings = normalize_settings(merged)

        # 回读校验：用户填的非法值被归一化成了别的数，说明这次提交不合法
        rejected = []
        for key, value in payload.items():
            if _same_value(settings.get(key), value):
                continue
            rejected.append(f"{key}={value!r}（应为 {settings.get(key)!r}）")
        if rejected:
            return error_response("设置值非法： " + "；".join(rejected))

        try:
            config.update(settings)
            save_config = getattr(self.plugin, "_config_obj", None)
            saver = getattr(save_config, "save_config", None)
            if callable(saver):
                saver()
            else:
                logger.warning("配置对象没有 save_config()，本次修改仅内存生效")
        except Exception as exc:  # noqa: BLE001 - 落盘失败必须让页面看到
            logger.error("保存设置失败：%s", exc, exc_info=True)
            return error_response(f"保存设置失败：{exc}", status_code=500)

        logger.info("管理页更新设置：%s", "、".join(sorted(payload)))
        return ok(self._settings())

    async def _dishes_add(self):
        """添加用户菜品：``{name, meals}``。"""
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("请求体必须是 JSON 对象")
        name = payload.get("name")
        meals = payload.get("meals")
        if not isinstance(meals, list) or not meals:
            return error_response("至少勾选一个时段")
        try:
            created = self.dishbook.add_user_dish(name, [str(meal) for meal in meals])
        except ValueError as exc:
            logger.info("添加菜品被拒绝：%s", exc)
            return error_response(str(exc))
        except Exception as exc:  # noqa: BLE001 - 落盘失败
            logger.error("添加菜品失败：%s", exc, exc_info=True)
            return error_response(f"添加菜品失败：{exc}", status_code=500)
        return ok(created)

    async def _dishes_remove(self):
        """隐藏 / 恢复 / 删除：页面所有按钮都走这一条。

        语义（与 DishBook 对齐）：用户项物理删除，内置项只置 ``hidden``。
        页面「恢复」按钮对已隐藏的项调用本接口，这里识别成「取消隐藏」。
        """
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            return error_response("请求体必须是 JSON 对象")
        dish_id = str(payload.get("id") or "").strip()
        if not dish_id:
            return error_response("缺少菜品 id")

        try:
            current = self.dishbook.get(dish_id)
            if current is None:
                return error_response(f"菜品不存在：{dish_id}", status_code=404)
            if current.get("hidden"):
                # 恢复：内置项与用户项都只是清 hidden 标记
                updated = self.dishbook.set_hidden(dish_id, False)
                logger.info("管理页恢复菜品：%s（%s）", updated.get("name"), dish_id)
                return ok(updated)
            self.dishbook.remove_user_dish(dish_id)
            return ok({"id": dish_id, "removed": True})
        except ValueError as exc:
            logger.info("隐藏/删除菜品被拒绝：%s", exc)
            return error_response(str(exc))
        except Exception as exc:  # noqa: BLE001 - 落盘失败
            logger.error("隐藏/删除菜品失败：%s", exc, exc_info=True)
            return error_response(f"操作失败：{exc}", status_code=500)

    async def _roll(self):
        """试抽一次：``{meal?}``，不写冷却、不动近期记忆。"""
        payload = await request.json(default={})
        if not isinstance(payload, dict):
            payload = {}
        meal_raw = str(payload.get("meal") or "").strip()
        if meal_raw and meal_raw not in MEALS:
            return error_response(f"未知时段：{meal_raw}（合法值：{'、'.join(MEALS)}）")
        meal = meal_raw or None

        try:
            dishes = self.dishbook.dishes_for(meal)
        except ValueError as exc:
            logger.info("试抽时段非法：%s", exc)
            return error_response(str(exc))
        except Exception as exc:  # noqa: BLE001
            logger.error("试抽失败：%s", exc, exc_info=True)
            return error_response(f"试抽失败：{exc}", status_code=500)

        if not dishes:
            label = "全时段" if meal is None else meal
            return error_response(f"{label}还没有可抽的菜品，先在下面加几道吧")
        router = getattr(self.plugin, "router", None)
        rng = getattr(router, "rng", None)
        chosen = rng.choice(dishes) if rng is not None else dishes[0]
        return ok(
            {
                "id": chosen.get("id", ""),
                "name": chosen.get("name", ""),
                "meal": meal,
                "image": chosen.get("image", ""),
            }
        )

    # ------------------------------------------------------------------ 缩略图
    async def _thumb(self):
        """``GET thumb?f=<filename>`` → ``{data_url, width, height}``。

        文件名校验只交给 ``Gallery.image_path()``：绝对路径、``..`` 上跳、
        非图片扩展名、不存在的文件，它一律返回 ``None``。
        """
        filename = (request.query.get("f", "") or "").strip()
        if not filename:
            return error_response("缺少图片文件名参数 f")

        try:
            path = self.gallery.image_path(filename)
        except Exception as exc:  # noqa: BLE001 - 校验本身异常也按非法处理
            logger.warning("缩略图文件名校验失败（%r）：%s", filename, exc)
            return error_response("图片文件名非法", status_code=400)
        if path is None:
            return error_response(f"图片不存在或不可用：{filename}", status_code=404)

        try:
            mtime = Path(path).stat().st_mtime_ns
        except OSError as exc:
            logger.warning("读取图片状态失败（%s）：%s", path, exc)
            return error_response(f"图片不可读取：{filename}", status_code=404)

        key = (filename, mtime)
        cached = self.thumb_cache.get(key)
        if cached is not None:
            return ok(cached)

        try:
            encoded = _make_thumbnail(path)
        except _ThumbUnavailable as exc:
            logger.warning("生成缩略图不可用（%s）：%s", filename, exc)
            return error_response(f"缩略图不可用：{exc}", status_code=503)
        except Exception as exc:  # noqa: BLE001 - 解码/编码失败一律 400 级，绝不放 500
            logger.warning("生成缩略图失败（%s）：%s", filename, exc)
            return error_response(f"缩略图生成失败：{filename}", status_code=400)

        self.thumb_cache.put(key, encoded)
        return ok(encoded)


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def ok(data: Any = None):
    """成功响应：``{"status": "success", "data": ...}``。

    这是本仓库（以及周边插件）的既定外壳：页面桥接会把 ``data`` 剥出来，
    同时靠 ``status`` 区分成功/失败。直接用 ``json_response(payload)``
    会把字段摊平到顶层，页面的 ``unwrap()`` 就分辨不出错误了。
    """
    return json_response({"status": "success", "data": data})


class _ThumbUnavailable(RuntimeError):
    """运行环境缺少 Pillow 之类的外部依赖（不是用户输入的错）。"""


def _has_image(gallery: Any, filename: Any) -> bool:
    """``image`` 字段是否指向一张真实存在的图。"""
    if not filename:
        return False
    try:
        return gallery.image_path(filename) is not None
    except Exception as exc:  # noqa: BLE001 - 单个坏文件名不影响整页
        logger.warning("校验菜品配图失败（%r）：%s", filename, exc)
        return False


def _make_thumbnail(path: Any) -> dict[str, Any]:
    """把一张图缩成 JPEG data URI；Pillow 缺失或解码失败都抛异常。"""
    try:
        from PIL import Image  # 延迟导入：没装 Pillow 的部署仍能用其它接口
    except ImportError as exc:  # pragma: no cover - 取决于运行环境
        raise _ThumbUnavailable(f"未安装 Pillow（{exc}）") from exc

    with Image.open(path) as image:
        image.load()
        width, height = image.size
        if width <= 0 or height <= 0:
            raise ValueError(f"图片尺寸非法：{width}x{height}")
        if image.mode not in ("RGB", "L"):
            image = image.convert("RGB")
        if width > THUMB_MAX_WIDTH:
            ratio = THUMB_MAX_WIDTH / float(width)
            target = (THUMB_MAX_WIDTH, max(1, int(round(height * ratio))))
            image = image.resize(target, Image.LANCZOS)
            width, height = image.size
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=THUMB_QUALITY)

    payload = base64.b64encode(buffer.getvalue()).decode("ascii")
    return {
        "data_url": f"data:image/jpeg;base64,{payload}",
        "width": int(width),
        "height": int(height),
    }


def _int_arg(name: str, default: int, minimum: int = 0, maximum: int = 1000) -> int:
    """读一个整数 query 参数，越界夹紧、解析失败回默认。"""
    value = request.query.get(name, default, type=int)
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        logger.debug("query 参数 %s 无法解析为整数（%r），用默认值 %s", name, value, default)
        return default
    return max(minimum, min(maximum, parsed))


def _same_value(normalized: Any, submitted: Any) -> bool:
    """归一化结果与用户提交值是否等价（用于回读校验）。"""
    if isinstance(normalized, bool):
        if isinstance(submitted, bool):
            return normalized is submitted
        if isinstance(submitted, str):
            return normalized == (submitted.strip().lower() in {"1", "true", "yes", "on", "是", "开"})
        if isinstance(submitted, (int, float)):
            return normalized == bool(submitted)
        return False
    if isinstance(normalized, int):
        try:
            return normalized == int(submitted)
        except (TypeError, ValueError) as exc:
            logger.debug("设置值 %r 无法转成整数，按不合法处理：%s", submitted, exc)
            return False
    return normalized == submitted


__all__ = [
    "DEFAULT_PAGE_SIZE",
    "MAX_PAGE_SIZE",
    "PLUGIN_NAME",
    "ROUTE_PREFIX",
    "THUMB_CACHE_LIMIT",
    "THUMB_MAX_WIDTH",
    "THUMB_QUALITY",
    "WebApi",
    "ok",
]
