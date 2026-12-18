"""指令路由层：把一条消息解析成动作，并组织回复内容。

冻结的指令契约（见任务 task-3）：

1. ``吃点什么``                —— 按配置 ``default_meal`` 决定时段
2. ``早餐吃点什么`` / ``午餐吃点什么`` / ``晚餐吃点什么`` / ``夜宵吃点什么``
                              —— 锁定该时段
3. ``吃什么菜单``              —— 图库统计 + 指令提示（``menu_command`` 可关）
4. ``食物图`` / ``来个食物图`` / ``食物图片``
                              —— 只发一张随机图 + 一句短话，不带菜名

前缀容忍：只剥一个 ``/``（半角或全角），全角空格 ``\\u3000`` 视同空格，
首尾空白（含尾随的中文标点）一律忽略。不命中的消息本插件完全不管。

变体（2026-12-09）：吃啥 / 中午吃啥 / 食乜嘢 / 吃啥子 / 整点啥 这类短语与方言走 _VARIANT_SOURCE 的整句语法（见 PERIOD_WORDS）；闸门 COMMAND_PATTERN 与 parse_command 都要放行，缺一个都等于没实现。

本模块只依赖数据层（dishbook / gallery / picker），不碰平台对象，
所以能脱离 astrbot 单测；平台差异全部在 :mod:`src.platform_compat`。
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping, Optional

from astrbot.api import logger

from .dishbook import MEALS, MEAL_LABELS, advice_line, normalize_text
from .gallery import Gallery
from .picker import Cooldown, RecentTracker, normalize_session_key, pick, pick_and_remember

#: 北京时间（东八区，无夏令时）
BEIJING_TZ = timezone(timedelta(hours=8))

#: 配置缺键时的默认值（与 ``_conf_schema.json`` 保持一致）
DEFAULTS: dict[str, Any] = {
    "enable_images": True,
    "cooldown_seconds": 3,
    "avoid_repeat": True,
    "recent_window": 5,
    "default_meal": "smart",
    "show_blurb": True,
    "menu_command": True,
}

#: ``recent_window`` 的合法区间。
#: 以 ``_conf_schema.json`` 的 hint「1~20」为准 —— 页面 ``min/max=1..20`` 与
#: README「1–20」也是这个范围。三处必须一致，否则会出现「存进 30、页面显示 20、
#: 用户一保存就静默变 20」这种骗人的往返。
RECENT_WINDOW_MIN = 1
RECENT_WINDOW_MAX = 20

#: ``default_meal`` 的合法取值
DEFAULT_MEAL_CHOICES = ("smart", "all") + MEALS

#: 允许出现在指令首尾的标点（用户常带问号/感叹号/波浪号）
_TRAILING_PUNCT = "。．.！!？?～~…、,，；;：: \u3000"

#: 指令总表：解析后得到 (kind, meal)。``meal=None`` 表示「按配置决定」或「全时段」
COMMAND_DISH = "dish"
COMMAND_MENU = "menu"
COMMAND_IMAGE = "image"

#: 锁定时段的指令写法 → 时段
MEAL_COMMANDS: dict[str, str] = {
    "早餐吃点什么": "breakfast",
    "午餐吃点什么": "lunch",
    "晚餐吃点什么": "dinner",
    "夜宵吃点什么": "latenight",
}

#: 只发图的指令写法
IMAGE_COMMANDS = ("食物图", "来个食物图", "食物图片")

#: 查询菜单的指令写法
MENU_COMMANDS = ("吃什么菜单",)

#: 「吃点什么」（时段由配置决定）
DISH_COMMANDS = ("吃点什么",)

#: 指令名全集（供过滤器与自检用）
ALL_COMMANDS = tuple(
    list(DISH_COMMANDS) + list(MEAL_COMMANDS) + list(MENU_COMMANDS) + list(IMAGE_COMMANDS),
)

# ---------------------------------------------------------------------------
# 变体匹配：方言 / 短语 / 多关键词（2026-12-09 新增）
# ---------------------------------------------------------------------------
#: 口语里的时段词 → 时段；``None`` 表示「说了个不限定时段的口语前缀」，
#: 交给 ``default_meal`` 决定（和光说「吃点什么」一样）。
#: 「晚上」归晚餐：「晚上吃啥」在中文里就是问晚饭；真半夜的问法另有「夜宵/宵夜/深夜」。
PERIOD_WORDS: dict[str, Optional[str]] = {
    "早餐": "breakfast",
    "早饭": "breakfast",
    "早上": "breakfast",
    "早晨": "breakfast",
    "清早": "breakfast",
    "早点": "breakfast",
    "午餐": "lunch",
    "午饭": "lunch",
    "中饭": "lunch",
    "中午": "lunch",
    "晚餐": "dinner",
    "晚饭": "dinner",
    "傍晚": "dinner",
    "晚上": "dinner",
    "夜宵": "latenight",
    "宵夜": "latenight",
    "半夜": "latenight",
    "深夜": "latenight",
    "今天": None,
    "今日": None,
    "今儿": None,
    "现在": None,
}

#: 方言里的「吃」：吃 / 食（粤）/ 呷（闽、湘）/ 咥（陕）/ 啖（粤）
_EAT_VERBS = "吃|食|呷|咥|啖"
#: 东北话「整」只在「整点（儿）啥」这种说法里成立；光杆「整啥」太容易误伤
_DONGBEI_VERB = r"整(?=点)"
#: 可重叠的量词：吃点啥 / 吃点儿什么 / 吃些啥
_FILLER = r"(?:一点儿|一点|点儿|点个|点|些|个)?"
#: 疑问词（长词在前，避免「什么」被拆成「什」+「么」）
_QUESTION = r"(?:啥子|什么|乜嘢|乜野|咩嘢|么子|啥|乜|咩|哪样)"
#: 句末语气词：「吃什么呢」「吃啥呀」「吃啥子嘛」
_PARTICLES = r"[啊呀呢吧嘛呗喔哦噢呐咯啦咧哇哟呦哒]*"

#: 变体语法的源码片段（不带锚点；给 ``COMMAND_PATTERN`` 与 ``_VARIANT_RE`` 共用一份）。
#: 整句锚定 → 「我想吃点什么」「吃点什么吧好不好」仍然不命中。
_VARIANT_SOURCE = (
    "(?:(?P<period>"
    + "|".join(sorted(PERIOD_WORDS, key=len, reverse=True))
    + "))?"
    + "(?:"
    + _EAT_VERBS
    + "|"
    + _DONGBEI_VERB
    + ")"
    + _FILLER
    + _QUESTION
    + r"好?"
    + _PARTICLES
)

_VARIANT_RE = re.compile(_VARIANT_SOURCE)

#: 只发图的变体写法（口语）
IMAGE_COMMAND_VARIANTS = (
    "来张食物图",
    "来一张食物图",
    "发张食物图",
    "发一张食物图",
    "随机食物图",
    "看食物图",
    "来张食物图片",
)

#: 严格匹配用的正则源码：可选一个 ``/``，词面精确，允许尾随标点与空白。
#: 用 ``re.search`` + 两端锚点，保证「我想吃点什么」这类闲聊不会命中。
#: **变体语法也进闸门**：否则 ``@filter.regex`` 先把「吃啥」拦在外面，
#: ``parse_command`` 再能解析也没机会跑（两道门必须同时放行）。
COMMAND_PATTERN = (
    r"^[\s\u3000]*(?:[/／][\s\u3000]*)?(?:"
    + "|".join(sorted(ALL_COMMANDS, key=len, reverse=True))
    + "|"
    + "|".join(sorted(IMAGE_COMMAND_VARIANTS, key=len, reverse=True))
    + "|"
    + _VARIANT_SOURCE
    + r")[\s\u3000。．.！!？?～~…、,，；;：:]*$"
)


@dataclass(frozen=True)
class ParsedCommand:
    """一条被识别的指令。"""

    kind: str
    meal: Optional[str] = None

    @property
    def label(self) -> str:
        """时段中文名；``None`` 表示全时段。"""
        if self.meal is None:
            return "全时段"
        return MEAL_LABELS.get(self.meal, self.meal)


def strip_prefix(raw: Any) -> str:
    """归一化指令文本：换全角空格、剥一个 ``/``、去首尾空白与尾随标点。"""
    text = str(raw or "")
    text = text.replace("\u3000", " ")
    text = text.strip()
    for prefix in ("/", "／"):
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
            break
    # 只剥尾随标点：闸门只容「前导空白 + 可选斜杠」，若这里连前导标点也剥，
    # 就会出现「parse 能解但闸门拦掉」的不一致（审计实测 6084/22264 组合）。
    return text.rstrip(_TRAILING_PUNCT)


def parse_command(raw: Any) -> Optional[ParsedCommand]:
    """把消息解析成指令；不命中返回 ``None``（调用方必须完全不响应）。"""
    text = strip_prefix(raw)
    if not text:
        return None
    if text in DISH_COMMANDS:
        return ParsedCommand(COMMAND_DISH, None)
    if text in MEAL_COMMANDS:
        return ParsedCommand(COMMAND_DISH, MEAL_COMMANDS[text])
    if text in MENU_COMMANDS:
        return ParsedCommand(COMMAND_MENU, None)
    if text in IMAGE_COMMANDS or text in IMAGE_COMMAND_VARIANTS:
        return ParsedCommand(COMMAND_IMAGE, None)
    # 方言 / 短语 / 多关键词变体：整句匹配，命中后按时段词定餐次
    match = _VARIANT_RE.fullmatch(text)
    if match:
        period = match.group("period") or ""
        return ParsedCommand(COMMAND_DISH, PERIOD_WORDS.get(period))
    return None


def recognizes(raw: Any) -> bool:
    """消息是否是本插件的指令（供过滤器使用，零副作用）。"""
    return parse_command(raw) is not None


# ---------------------------------------------------------------------------
# 配置读取
# ---------------------------------------------------------------------------
def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"1", "true", "yes", "on", "是", "开"}:
            return True
        if text in {"0", "false", "no", "off", "否", "关"}:
            return False
        logger.warning("配置项布尔值无法解析（%r），回落默认 %s", value, default)
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    if value is None:
        return default
    logger.warning("配置项布尔值类型不支持（%r），回落默认 %s", value, default)
    return default


def _as_int(value: Any, default: int, minimum: int, maximum: int) -> int:
    if value is None or value == "":
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        logger.warning("配置项整数无法解析（%r），回落默认 %s", value, default)
        return default
    if parsed < minimum or parsed > maximum:
        clamped = max(minimum, min(maximum, parsed))
        logger.warning("配置项 %r 超出范围 [%d, %d]，取 %d", parsed, minimum, maximum, clamped)
        return clamped
    return parsed


def normalize_default_meal(value: Any) -> str:
    """校验 ``default_meal``；非法值 ``logger.warning`` 后回落 ``smart``。"""
    if value is None or value == "":
        return "smart"
    text = str(value).strip().lower()
    if text in DEFAULT_MEAL_CHOICES:
        return text
    logger.warning(
        "default_meal 配置非法（%r），回落 smart（合法值：%s）",
        value,
        "、".join(DEFAULT_MEAL_CHOICES),
    )
    return "smart"


def normalize_settings(raw: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """把插件配置字典归一成 7 个字段，缺键/坏值一律回默认。"""
    source: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
    if raw is not None and not isinstance(raw, Mapping):
        logger.warning("插件配置不是映射（%r），全部使用默认值", type(raw).__name__)
    return {
        "enable_images": _as_bool(source.get("enable_images"), DEFAULTS["enable_images"]),
        "cooldown_seconds": _as_int(
            source.get("cooldown_seconds"), DEFAULTS["cooldown_seconds"], 0, 3600
        ),
        "avoid_repeat": _as_bool(source.get("avoid_repeat"), DEFAULTS["avoid_repeat"]),
        "recent_window": _as_int(
            source.get("recent_window"),
            DEFAULTS["recent_window"],
            RECENT_WINDOW_MIN,
            RECENT_WINDOW_MAX,
        ),
        "default_meal": normalize_default_meal(source.get("default_meal")),
        "show_blurb": _as_bool(source.get("show_blurb"), DEFAULTS["show_blurb"]),
        "menu_command": _as_bool(source.get("menu_command"), DEFAULTS["menu_command"]),
    }


# ---------------------------------------------------------------------------
# 时段判定
# ---------------------------------------------------------------------------
def smart_meal(hour: int) -> str:
    """北京时间小时数 → 时段（05–10 早餐 / 10–15 午餐 / 15–21 晚餐 / 其余夜宵）。"""
    try:
        value = int(hour) % 24
    except (TypeError, ValueError):
        logger.warning("小时数非法（%r），按 0 点处理", hour)
        value = 0
    if 5 <= value < 10:
        return "breakfast"
    if 10 <= value < 15:
        return "lunch"
    if 15 <= value < 21:
        return "dinner"
    return "latenight"


def resolve_meal(default_meal: Any, hour: Optional[int] = None) -> Optional[str]:
    """把 ``default_meal`` 配置解析成本次要用的时段；``None`` 表示全时段。"""
    value = normalize_default_meal(default_meal)
    if value == "all":
        return None
    if value == "smart":
        return smart_meal(beijing_hour() if hour is None else hour)
    if value in MEALS:
        return value
    logger.warning("时段 %r 不在合法集合内，回落 smart", value)
    return smart_meal(beijing_hour() if hour is None else hour)


def beijing_hour(now: Optional[datetime] = None) -> int:
    """当前北京时间的小时数。"""
    moment = now or datetime.now(BEIJING_TZ)
    try:
        return moment.astimezone(BEIJING_TZ).hour
    except (ValueError, OSError) as exc:  # 极端情况下 tz 数据异常
        logger.warning("北京时间换算失败（%s），按本地时间取小时", exc)
        return moment.hour


# ---------------------------------------------------------------------------
# 菜单文案
# ---------------------------------------------------------------------------
def render_dish_reply(meal: Optional[str], name: str, blurb: str = "") -> str:
    """推荐一道菜时的文本。"""
    label = MEAL_LABELS.get(meal, "") if meal else ""
    head = f"{label}就吃「{name}」吧" if label else f"就吃「{name}」吧"
    blurb_text = str(blurb or "").strip()
    return f"{head}\n{blurb_text}" if blurb_text else head


def render_menu(
    total: int,
    by_meal: Mapping[str, int],
    gallery_total: int,
    gallery_available: int,
    image_enabled: bool = True,
    menu_enabled: bool = True,
) -> str:
    """``吃什么菜单`` 的正文：图库/菜品统计 + 可用指令提示。"""
    counts = [f"{MEAL_LABELS[meal]} {int(by_meal.get(meal, 0) or 0)}" for meal in MEALS]
    lines = [
        "🍽 吃点什么 · 吃什么菜单",
        f"📚 菜品：共 {int(total)} 道（{' · '.join(counts)}）",
        f"🖼 图库：{int(gallery_available)} 张可用 / {int(gallery_total)} 张在册",
        "━" * 12,
        "👥 所有人可用",
        "• 吃点什么 ─ 按时段随机推荐一道菜",
        "• 早餐吃点什么 ─ 从早餐里抽（豆浆油条、小笼包、肠粉…）",
        "• 午餐吃点什么 ─ 从午餐里抽（红烧肉、宫保鸡丁、黄焖鸡…）",
        "• 晚餐吃点什么 ─ 从晚餐里抽（火锅、北京烤鸭、清蒸鲈鱼…）",
        "• 夜宵吃点什么 ─ 从夜宵里抽（烤冷面、关东煮、花甲粉…）",
        "• 食物图 ─ 随机一张实拍图（食物图 / 来个食物图 同义）",
        "• 口语 / 方言也行 ─ 吃啥 / 中午吃啥 / 食乜嘢 / 吃啥子 / 整点啥 / 今天吃什么",
    ]
    if menu_enabled:
        lines.append("• 吃什么菜单 ─ 查看这份菜单")
    if not image_enabled:
        lines.append("ℹ️ 当前已关闭配图，只推荐菜名")
    lines.append("━" * 12)
    lines.append("⚙️ 图库浏览 / 添加菜品 / 开关：WebUI「吃点什么」页")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 路由器
# ---------------------------------------------------------------------------
class CommandRouter:
    """把指令变成回复内容。

    依赖都可注入，测试无需真实平台对象：

    - ``dishbook`` / ``gallery``：数据层
    - ``recent`` / ``cooldown``：会话语义层
    - ``config_provider``：返回插件配置字典的可调用对象
    - ``rng`` / ``now``：随机源与时钟（固定种子即可复现）
    """

    def __init__(
        self,
        dishbook: Any,
        gallery: Gallery,
        recent: Optional[RecentTracker] = None,
        cooldown: Optional[Cooldown] = None,
        config_provider: Any = None,
        rng: Optional[random.Random] = None,
        now: Any = None,
    ) -> None:
        self.dishbook = dishbook
        self.gallery = gallery
        self.recent = recent if recent is not None else RecentTracker()
        self.cooldown = cooldown if cooldown is not None else Cooldown()
        self.config_provider = config_provider
        self.rng = rng if rng is not None else random.Random()
        self.now = now

    # -- 配置 ----------------------------------------------------------
    def settings(self) -> dict[str, Any]:
        """读一次归一化后的配置；读不到就用默认值。"""
        raw: Any = None
        # 先绑定到局部变量再调用：`self.config_provider(...)` 会被静态扫描误判成
        # 「调用了 self 上不存在的方法」（它其实是实例属性里放的可调用对象）。
        provider = self.config_provider
        if provider is not None:
            try:
                raw = provider()
            except Exception as exc:  # noqa: BLE001 - 配置读取失败必须留痕
                logger.warning("读取插件配置失败，使用默认值：%s", exc)
                raw = None
        return normalize_settings(raw)

    # -- 主入口 --------------------------------------------------------
    def reply_for(self, event: Any, command: ParsedCommand) -> Optional[dict[str, Any]]:
        """算出一条指令该回什么。

        返回 ``{"text": str, "image": str|None}``；返回 ``None`` 表示
        「本次不回复」（冷却中、菜单指令被关闭等），调用方必须静默。
        """
        if command.kind == COMMAND_IMAGE:
            return self._image_reply()
        if command.kind == COMMAND_MENU:
            return self._menu_reply()
        if command.kind == COMMAND_DISH:
            return self._dish_reply(event, command)
        logger.warning("未知指令类型 %r，忽略", command.kind)
        return None

    # -- 各指令 --------------------------------------------------------
    def _image_reply(self) -> Optional[dict[str, Any]]:
        try:
            path = self.gallery.pick_random(self.rng)
        except Exception as exc:  # noqa: BLE001 - 图库异常不能让管道崩
            logger.error("随机取图失败：%s", exc, exc_info=True)
            return {"text": "图库里暂时没有可用的图片，先在 WebUI 里补几张吧。", "image": None}
        if path is None:
            return {"text": "图库里暂时没有可用的图片，先在 WebUI 里补几张吧。", "image": None}
        return {"text": "今天给你看这张 👀", "image": str(path)}

    def _menu_reply(self) -> Optional[dict[str, Any]]:
        settings = self.settings()
        if not settings["menu_command"]:
            logger.debug("menu_command 已关闭，静默忽略「吃什么菜单」")
            return None
        try:
            counts = self.dishbook.counts_by_meal()
            total = len(self.dishbook.all_dishes())
        except Exception as exc:  # noqa: BLE001 - 统计失败不能让管道崩
            logger.error("统计菜品失败：%s", exc, exc_info=True)
            counts, total = {}, 0
        try:
            stats = self.gallery.stats()
        except Exception as exc:  # noqa: BLE001
            logger.error("统计图库失败：%s", exc, exc_info=True)
            stats = {"total": 0, "available": 0, "missing": []}
        text = render_menu(
            total=total,
            by_meal=counts,
            gallery_total=int(stats.get("total") or 0),
            gallery_available=int(stats.get("available") or 0),
            image_enabled=settings["enable_images"],
            menu_enabled=settings["menu_command"],
        )
        return {"text": text, "image": None}

    def _dish_reply(self, event: Any, command: ParsedCommand) -> Optional[dict[str, Any]]:
        settings = self.settings()
        meal = command.meal if command.meal is not None else resolve_meal(
            settings["default_meal"], self._hour()
        )
        if meal is not None and meal not in MEALS:
            logger.warning("解析出的时段 %r 非法，按全时段处理", meal)
            meal = None

        platform_id = _safe_get(event, "get_platform_id", "")
        group_id = _safe_get(event, "get_group_id", "")
        user_id = _safe_get(event, "get_sender_id", "")
        session_key = normalize_session_key(platform_id, group_id, user_id)

        # 冷却粒度必须**同时含群和用户**（audit-picker 严重 1）：
        #   - 只按 platform+user：同一个人在不同群会互相压制（A 群吃完 B 群问就静默）；
        #   - 只用 session_key：同群多人共用一个冷却（甲吃完，乙再问也静默）。
        # 所以是「会话 + 用户」两段叠加。
        cooldown_key = f"{session_key}:uid:{user_id}" if user_id else session_key
        if not self.cooldown.allow(cooldown_key, settings["cooldown_seconds"]):
            logger.debug("冷却中，静默忽略（%s）", cooldown_key)
            return None

        try:
            if settings["avoid_repeat"]:
                chosen = pick_and_remember(
                    self.dishbook,
                    meal,
                    session_key,
                    self.recent,
                    settings["recent_window"],
                    rng=self.rng,
                )
            else:
                chosen = pick(self.dishbook, meal, session_key, None, rng=self.rng)
        except Exception as exc:  # noqa: BLE001 - 抽取异常必须留痕并给用户兜底
            logger.error("抽取菜品失败（meal=%r）：%s", meal, exc, exc_info=True)
            return {"text": "抽菜时出了点问题，稍后再试一次吧。", "image": None}

        if not chosen:
            label = MEAL_LABELS.get(meal, "") if meal else ""
            where = f"{label}的菜单" if label else "菜单"
            return {"text": f"{where}还空着，先在 WebUI 里加几道菜吧。", "image": None}

        name = str(chosen.get("name") or "").strip() or "这道菜"
        blurb = ""
        if settings["show_blurb"]:
            blurb = _blurb_for(meal, chosen, name)
        text = render_dish_reply(meal, name, blurb)
        image = self._dish_image(chosen) if settings["enable_images"] else None
        return {"text": text, "image": image}

    # -- 小工具 --------------------------------------------------------
    def _hour(self) -> int:
        # 同样先落局部变量：`self.now()` 会被扫描器当成「未定义的方法」。
        moment = self.now
        if callable(moment):
            try:
                moment = moment()
            except Exception as exc:  # noqa: BLE001 - 时钟异常回落系统时间
                logger.warning("时钟读取失败，改用系统时间：%s", exc)
                moment = None
        if isinstance(moment, datetime):
            return beijing_hour(moment)
        if isinstance(moment, int):
            return moment % 24
        return beijing_hour()

    def _dish_image(self, chosen: Mapping[str, Any]) -> Optional[str]:
        """菜品配图路径；``Gallery.image_path`` 是唯一合法路径来源。"""
        filename = str(chosen.get("image") or "").strip()
        if not filename:
            logger.debug("菜品 %r 没有配图", chosen.get("id"))
            return None
        try:
            path = self.gallery.image_path(filename)
        except Exception as exc:  # noqa: BLE001 - 路径校验失败按无图处理
            logger.warning("菜品配图路径非法（%s）：%s", filename, exc)
            return None
        if path is None:
            logger.debug("菜品配图缺失（%s）", filename)
            return None
        return str(path)


def _blurb_for(meal: Optional[str], chosen: Mapping[str, Any], name: str) -> str:
    """推荐语；时段缺失时用菜品自身第一个合法时段兜底。"""
    candidate = meal
    if candidate not in MEALS:
        raw_meals = chosen.get("meals")
        first = ""
        if isinstance(raw_meals, (list, tuple)) and raw_meals:
            first = str(raw_meals[0] or "").strip()
        candidate = first if first in MEALS else "lunch"
    try:
        return advice_line(candidate, name)
    except ValueError as exc:
        logger.warning("推荐语生成失败（meal=%r, name=%r）：%s", candidate, name, exc)
        return ""


def _safe_get(event: Any, method: str, default: Any) -> Any:
    """安全调用事件方法：替身或缺方法时回默认值。"""
    func = getattr(event, method, None)
    if not callable(func):
        return default
    try:
        value = func()
    except Exception as exc:  # noqa: BLE001 - 平台对象取值失败必须留痕
        logger.warning("调用 %s 失败：%s", method, exc)
        return default
    return default if value is None else value


__all__ = [
    "ALL_COMMANDS",
    "COMMAND_DISH",
    "COMMAND_IMAGE",
    "COMMAND_MENU",
    "COMMAND_PATTERN",
    "CommandRouter",
    "DEFAULTS",
    "IMAGE_COMMANDS",
    "PERIOD_WORDS",
    "MEAL_COMMANDS",
    "ParsedCommand",
    "RECENT_WINDOW_MAX",
    "RECENT_WINDOW_MIN",
    "beijing_hour",
    "normalize_default_meal",
    "normalize_settings",
    "parse_command",
    "recognizes",
    "render_dish_reply",
    "render_menu",
    "resolve_meal",
    "smart_meal",
    "strip_prefix",
]
