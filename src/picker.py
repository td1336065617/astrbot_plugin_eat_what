"""抽取层：会话键、最近记录、冷却与随机抽取。

契约（冻结）见任务 task-1：
  normalize_session_key(platform_id, group_id, user_id) -> str  群聊用 group，私聊回落 user
  RecentTracker.remember(key, dish_id, window) / allowed(key, dish_id) -> bool
  Cooldown(rng=time.monotonic).allow(key, seconds) -> bool
  pick(dishbook, meal, session_key, recent, rng=None) -> dict | None

设计要点：
- 纯内存、只用标准库；时间源与随机源都可注入，测试可用固定种子复现。
- 任何异常都不静默：except 一律 logger.warning 且带中文原因。
"""

from __future__ import annotations

import logging
import random
import time
from collections import OrderedDict, deque
from typing import Any, Callable, Deque, Dict, Optional

try:  # 测试/纯数据层单测可在无 astrbot 环境跑
    from astrbot.api import logger
except Exception as exc:  # noqa: BLE001 - 导入失败必须留痕
    logger = logging.getLogger("astrbot_plugin_eat_what")
    logger.warning("未能从 astrbot.api 导入 logger，改用标准库 logger：%s", exc)

#: RecentTracker 最多记住的会话数（超出淘汰最久未用的）
MAX_SESSIONS = 500

#: 单个会话最近记录的上限（防止 window 传超大值把内存撑爆）
MAX_TRACKED_PER_SESSION = 200

#: 冷却表里最多保留的键数（超出淘汰最旧的）
MAX_COOLDOWN_KEYS = 2000


def _clean_id(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def normalize_session_key(
    platform_id: Any, group_id: Any, user_id: Any
) -> str:
    """把「平台 + 群 + 用户」折成会话键：群聊用 group，私聊回落 user。"""
    platform = _clean_id(platform_id) or "unknown"
    group = _clean_id(group_id)
    user = _clean_id(user_id)
    if group and group not in ("0", "-1"):
        # 群号可能带来源前缀（如 ``group_123456``），保留原样即可，语义仍是「这个群」
        return f"{platform}:group:{group}"
    if user:
        return f"{platform}:user:{user}"
    logger.warning(
        "会话键缺少群号与用户号（platform=%r, group=%r, user=%r），回落为 anonymous",
        platform_id,
        group_id,
        user_id,
    )
    return f"{platform}:anonymous"


class RecentTracker:
    """按会话记住最近出现过的菜品 id（纯内存，有上限）。"""

    def __init__(self, max_sessions: int = MAX_SESSIONS) -> None:
        self._max_sessions = max(1, int(max_sessions))
        self._windows: "OrderedDict[str, Deque[str]]" = OrderedDict()

    def __len__(self) -> int:
        return len(self._windows)

    def session_count(self) -> int:
        return len(self._windows)

    def seen(self, key: str) -> list:
        """返回该会话当前的最近记录（从旧到新，副本）。"""
        window = self._windows.get(str(key))
        return list(window) if window else []

    def remember(self, key: str, dish_id: Any, window: int) -> None:
        """记录一次推荐；``window<=0`` 表示不做记忆（清空该会话）。"""
        session = _clean_id(key)
        if not session:
            logger.warning("remember 收到空会话键，已忽略（dish_id=%r）", dish_id)
            return
        dish = _clean_id(dish_id)
        if not dish:
            logger.warning("remember 收到空菜品 id，已忽略（会话=%s）", session)
            return
        try:
            size = int(window)
        except (TypeError, ValueError):
            logger.warning("window 不是整数（%r），按 0 处理（不记忆）", window)
            size = 0
        if size <= 0:
            self._windows.pop(session, None)
            return
        size = min(size, MAX_TRACKED_PER_SESSION)
        bucket = self._windows.get(session)
        if bucket is None:
            bucket = deque(maxlen=size)
            self._windows[session] = bucket
            self._evict_if_needed(protect=session)
        else:
            # 先刷新 LRU 顺序（OrderedDict 末尾 = 最近使用）
            self._windows.move_to_end(session)
            if bucket.maxlen != size:
                bucket = deque(bucket, maxlen=size)
                self._windows[session] = bucket
        bucket.append(dish)

    def allowed(self, key: str, dish_id: Any) -> bool:
        """该菜品是否不在最近记录里（``window<=0`` 时记录为空，恒 True）。"""
        session = _clean_id(key)
        dish = _clean_id(dish_id)
        if not session or not dish:
            logger.warning(
                "allowed 收到空参数（会话=%r, 菜品=%r），按允许处理", key, dish_id
            )
            return True
        bucket = self._windows.get(session)
        if not bucket:
            return True
        return dish not in bucket

    def clear(self, key: Optional[str] = None) -> None:
        if key is None:
            self._windows.clear()
        else:
            self._windows.pop(_clean_id(key), None)

    def _evict_if_needed(self, protect: Optional[str] = None) -> None:
        """会话数超限时淘汰最久未用的会话；刚创建的会话（protect）优先保留。"""
        while len(self._windows) > self._max_sessions:
            victim = next(
                (key for key in self._windows if key != protect),
                None,
            )
            if victim is None:
                break  # 只剩保护对象本身，不再淘汰
            self._windows.pop(victim, None)
            logger.debug("会话数超过 %d，淘汰最旧会话：%s", self._max_sessions, victim)


class Cooldown:
    """按会话的冷却表（单调时钟，字典清理过期项）。"""

    def __init__(self, rng: Callable[[], float] = time.monotonic) -> None:
        self._clock = rng
        self._last: Dict[str, float] = {}

    def __len__(self) -> int:
        return len(self._last)

    def now(self) -> float:
        try:
            return float(self._clock())
        except Exception as exc:  # noqa: BLE001 - 时间源异常必须留痕
            logger.warning("冷却时钟读取失败（%s），回落到 time.monotonic：%s", type(exc).__name__, exc)
            return time.monotonic()

    def allow(self, key: str, seconds: Any) -> bool:
        """是否放行；``seconds<=0`` 恒放行（不限制）。放行时刷新时间戳。"""
        session = _clean_id(key)
        try:
            span = float(seconds)
        except (TypeError, ValueError):
            logger.warning("冷却秒数不是数字（%r），按不限制处理", seconds)
            span = 0.0
        if not session or span <= 0:
            return True
        now = self.now()
        last = self._last.get(session)
        if last is not None and now - last < span:
            return False
        self._last[session] = now
        self._prune(now, span)
        return True

    def _prune(self, now: float, span: float) -> None:
        """清理已过期项；键太多时按最旧淘汰，避免无限增长。"""
        expired = [key for key, stamp in self._last.items() if now - stamp >= span]
        for key in expired:
            self._last.pop(key, None)
        while len(self._last) > MAX_COOLDOWN_KEYS:
            oldest = min(self._last, key=self._last.get)
            self._last.pop(oldest, None)


def pick(
    dishbook: Any,
    meal: Optional[str],
    session_key: str,
    recent: Optional[RecentTracker] = None,
    rng: Optional[random.Random] = None,
) -> Optional[Dict[str, Any]]:
    """从 ``dishbook`` 的候选里随机抽一道菜。

    逐级放宽：先排除最近记录的候选；若为空（候选不足）则允许重复；
    整个时段没有任何可见菜品时返回 None（明确表示「无结果」，不是失败）。
    非法 meal 原样抛 ValueError（由 DishBook.dishes_for 判定）。
    """
    chooser = rng if rng is not None else random
    candidates = dishbook.dishes_for(meal)
    if not candidates:
        logger.warning("时段 %r 没有任何可用菜品（可能全部被隐藏），返回 None", meal)
        return None

    if recent is not None:
        fresh = [item for item in candidates if recent.allowed(session_key, item["id"])]
        if fresh:
            candidates = fresh
        else:
            logger.debug(
                "会话 %s 在时段 %r 的候选都被最近记录覆盖，放宽为允许重复",
                session_key,
                meal,
            )
    return chooser.choice(candidates)


def _effective_window(dishbook: Any, meal: Optional[str], window: int) -> int:
    """把回收窗口收敛到「候选池大小 - 1」，至少为 1。

    读不到池大小时原样返回 ``window``（不做猜测，失败留给上层兜）。
    """
    try:
        pool = len(dishbook.dishes_for(meal))
    except Exception as exc:  # noqa: BLE001 - 读不到就按用户配置来
        logger.warning(
            "读取时段 %r 的候选数失败，按原配置的窗口 %r 处理：%s", meal, window, exc
        )
        return max(1, int(window))
    if pool <= 0:
        return max(1, int(window))
    allowed_max = max(1, pool - 1)
    if int(window) > allowed_max:
        # 这条告警每次抽菜都会命中，必须去重，否则日志被刷满（实测 60 次抽菜
        # 打出 60 条同样的 WARNING）。同一个 (meal, window, 收敛值) 只报一次。
        _warn_window_once(meal, int(window), allowed_max, pool)
        return allowed_max
    return max(1, int(window))


_WARNED_WINDOWS: set = set()


def _warn_window_once(
    meal: Optional[str], configured: int, effective: int, pool: int
) -> None:
    """同一组参数只告警一次。"""
    key = (meal, configured, effective)
    if key in _WARNED_WINDOWS:
        return
    _WARNED_WINDOWS.add(key)
    logger.warning(
        "recent_window=%s 超过时段 %r 的候选池（%d 道），已收敛为 %d："
        "窗口不小于池大小时避重会退化成允许重复（同一组合只提示一次）",
        configured,
        meal,
        pool,
        effective,
    )


def pick_and_remember(
    dishbook: Any,
    meal: Optional[str],
    session_key: str,
    recent: RecentTracker,
    window: int,
    rng: Optional[random.Random] = None,
) -> Optional[Dict[str, Any]]:
    """抽一次并记入最近记录（抽不到时什么都不记）。

    ``window`` 会先按候选池大小收敛到 ``len(candidates) - 1``：窗口 >= 池大小时，
    「最近记录」会把整个池子都覆盖掉，避重逻辑退化成「允许重复」，用户看到的是
    「避重开关像是没生效」（audit-picker 严重 2：``RECENT_WINDOW_MAX = 20``，
    而 latenight 池只有 14 道）。收敛到池大小减一，才能保证「连抽 N 次不重复」
    这件事一直成立到最后。
    """
    window = _effective_window(dishbook, meal, window)
    chosen = pick(dishbook, meal, session_key, recent, rng=rng)
    if chosen is None:
        return None
    try:
        recent.remember(session_key, chosen["id"], window)
    except Exception as exc:  # noqa: BLE001 - 记忆失败不影响本次推荐，但要留痕
        logger.warning("记录最近菜品失败（会话=%s）：%s", session_key, exc)
    return chosen
