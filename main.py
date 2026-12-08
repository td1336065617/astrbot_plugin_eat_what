"""吃点什么 · AstrBot 插件入口。

职责只有四件事：装载数据层、把指令交给路由层、把平台差异交给兼容层、
把 WebUI 接口交给 web_api。业务逻辑一概不写在这里。

平台差异（真实事故来源）：官方通道（qq_official / qq_official_webhook）
必须 ``await event.send(...)`` 自己发，返回结果会被装饰阶段插 ``At`` 段、
官方适配器处理不了；OneBot 通道则必须把结果 ``yield`` 回去，否则
``RespondStage`` 拿不到可发内容。两条路径都在 :mod:`src.platform_compat`。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, AsyncGenerator, Mapping, Optional

_PLUGIN_ROOT = Path(__file__).resolve().parent
if str(_PLUGIN_ROOT) not in sys.path:  # 允许测试直接 import main
    sys.path.insert(0, str(_PLUGIN_ROOT))

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.event.filter import EventMessageType, PlatformAdapterType
from astrbot.api.star import Context, Star

try:  # 正常加载走包内相对导入
    from .src.commands import COMMAND_PATTERN, CommandRouter, parse_command
    from .src.dishbook import DishBook
    from .src.gallery import Gallery
    from .src.picker import Cooldown, RecentTracker
    from .src.platform_compat import deliver, stay_silent
    from .src.web_api import WebApi
except ImportError:  # pragma: no cover - 兼容以模块方式直接导入
    logger.debug("包内相对导入不可用，退回到顶层模块导入")
    from src.commands import COMMAND_PATTERN, CommandRouter, parse_command
    from src.dishbook import DishBook
    from src.gallery import Gallery
    from src.picker import Cooldown, RecentTracker
    from src.platform_compat import deliver, stay_silent
    from src.web_api import WebApi

__version__ = "0.1.2"

PLUGIN_NAME = "astrbot_plugin_eat_what"
VERSION = __version__

#: 插件自带的只读资源与数据目录（随插件分发，升级覆盖）
DATA_DIR = _PLUGIN_ROOT / "data"
ASSETS_DIR = _PLUGIN_ROOT / "assets"

#: 本插件支持的平台（官方两族 + OneBot v11）
SUPPORTED_PLATFORMS = (
    PlatformAdapterType.AIOCQHTTP
    | PlatformAdapterType.QQOFFICIAL
    | PlatformAdapterType.QQOFFICIAL_WEBHOOK
)

#: 只处理群聊与私聊（系统消息一律不碰）
SUPPORTED_MESSAGE_TYPES = EventMessageType.GROUP_MESSAGE | EventMessageType.PRIVATE_MESSAGE


class EatWhat(Star):
    """发「吃点什么」就回一道菜和一张实拍图。"""

    #: 版本号对外的唯一来源：``src/web_api.py`` 的 summary 接口读它转给管理页，
    #: 页面不再硬编码（0.1.1 之前 ``pages/manage/index.html`` 写死了 v0.1.0，
    #: 每发一版就漂一次）。只在这里引 ``__version__``，不另开一份字面量，
    #: 免得 ``tools/check_version.py`` 的三处一致校验多出一个真相源。
    version = __version__

    def __init__(self, context: Context, config: Optional[Mapping[str, Any]] = None) -> None:
        super().__init__(context)
        #: 保留 AstrBot 注入的配置对象本身（``AstrBotConfig`` 是 dict 子类，
        #: 带 ``save_config()``，WebUI 改完配置要靠它落盘）
        self._config_obj: Any = config if config is not None else {}
        #: 配置字典（缺键由 commands.normalize_settings 回落默认值）
        self.config: Mapping[str, Any] = self._config_obj
        self.name = PLUGIN_NAME

        self.dishbook: Optional[DishBook] = None
        self.gallery: Optional[Gallery] = None
        self.recent: Optional[RecentTracker] = None
        self.cooldown: Optional[Cooldown] = None
        self.router: Optional[CommandRouter] = None
        self.web_api: Optional[WebApi] = None
        self._initialized = False

    # ------------------------------------------------------------------ 生命周期
    async def initialize(self) -> None:
        """装载数据层、路由层与 WebUI 接口。"""
        try:
            self.dishbook = DishBook(_PLUGIN_ROOT, DATA_DIR)
            self.dishbook.load()
        except Exception as exc:  # noqa: BLE001 - 数据层装载失败必须留痕且不阻断加载
            logger.error("装载菜品数据失败：%s", exc, exc_info=True)
            self.dishbook = DishBook(_PLUGIN_ROOT, DATA_DIR)

        try:
            self.gallery = Gallery(ASSETS_DIR, DATA_DIR)
            self.gallery.load()
        except Exception as exc:  # noqa: BLE001
            logger.error("装载图库数据失败：%s", exc, exc_info=True)
            self.gallery = Gallery(ASSETS_DIR, DATA_DIR)

        self.recent = RecentTracker()
        self.cooldown = Cooldown()
        self.router = CommandRouter(
            dishbook=self.dishbook,
            gallery=self.gallery,
            recent=self.recent,
            cooldown=self.cooldown,
            config_provider=lambda: self.config,
        )

        try:
            self.web_api = WebApi(self)
            self.web_api.register()
        except Exception as exc:  # noqa: BLE001 - 接口注册失败不该拖垮指令
            logger.error("注册 WebUI 接口失败：%s", exc, exc_info=True)

        self._initialized = True
        try:
            counts = self.dishbook.counts_by_meal()
            stats = self.gallery.stats()
            logger.info(
                "吃点什么已就绪：菜品 %d 道（%s），图库 %d/%d 可用",
                len(self.dishbook.all_dishes()),
                "、".join(f"{meal} {count}" for meal, count in counts.items()),
                int(stats.get("available") or 0),
                int(stats.get("total") or 0),
            )
        except Exception as exc:  # noqa: BLE001 - 日志失败不影响功能
            logger.warning("统计信息读取失败：%s", exc)

    async def terminate(self) -> None:
        """卸载时释放会话状态（数据已落盘，这里只清内存）。"""
        try:
            if self.recent is not None:
                self.recent.clear()
            self._initialized = False
            logger.info("吃点什么已卸载")
        except Exception as exc:  # noqa: BLE001 - 卸载异常只留痕
            logger.warning("卸载清理失败：%s", exc)

    # ------------------------------------------------------------------ 指令入口
    @filter.platform_adapter_type(SUPPORTED_PLATFORMS)
    @filter.event_message_type(SUPPORTED_MESSAGE_TYPES)
    @filter.regex(COMMAND_PATTERN)
    async def handle_command(self, event: AstrMessageEvent) -> AsyncGenerator[Any, None]:
        """唯一的事件入口：命中指令就回，不命中什么都不做。

        过滤器已经保证只有本插件的指令会进来；这里再解析一次拿到时段，
        解析不出就当无关消息静默吞掉（绝不回「没听懂」这类话）。
        """
        raw = ""
        try:
            raw = event.get_message_str()
        except Exception as exc:  # noqa: BLE001 - 取消息失败直接静默
            logger.warning("读取消息文本失败：%s", exc)
            stay_silent(event)
            return

        command = parse_command(raw)
        if command is None:
            # 正则过滤器通过了但解析不出（例如纯标点差异），不打扰用户
            logger.debug("指令文本未解析出动作，静默忽略：%r", raw)
            stay_silent(event)
            return

        router = self.router
        if router is None:
            logger.warning("路由层尚未初始化，忽略指令 %r", command.kind)
            stay_silent(event)
            return

        try:
            reply = router.reply_for(event, command)
        except Exception as exc:  # noqa: BLE001 - 兜底，绝不让管道抛异常
            logger.error("处理指令 %r 失败：%s", command.kind, exc, exc_info=True)
            stay_silent(event)
            return

        if reply is None:
            # 冷却中 / 菜单指令已关闭：按契约完全不回复
            logger.debug("指令 %r 本次不回复（冷却或功能关闭）", command.kind)
            stay_silent(event)
            return

        result = await deliver(
            event,
            text=str(reply.get("text") or ""),
            image_path=reply.get("image"),
        )
        if result is not None:
            yield result


__all__ = ["EatWhat", "PLUGIN_NAME", "SUPPORTED_PLATFORMS", "VERSION", "__version__"]
