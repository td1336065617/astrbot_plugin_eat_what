"""菜品数据层：内置菜单 + 用户 overlay 的加载、合并、校验、抽取辅助与文案。

契约（冻结，字段名不得改动）见任务 task-1：
  data/dishes.json         内置菜单：{"version": 1, "items": [...]}
  data/dishes_overlay.json 用户增删：运行时与内置菜单合并
  条目的键固定为 id / name / meals / image / aliases / hidden / source。

设计要点：
- 纯数据层，只用标准库；astrbot 只在导入成功时提供 logger 代理，
  缺失时回落标准库 logger 并留痕（不为框架造假件，CASE-05）。
- 任何读取失败都不抛：logger.warning 带具体原因，降级为空列表。
- 写入一律原子写（临时文件 + os.replace），写前写后都做 JSON 自检。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import tempfile
import unicodedata
import zlib
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:  # 测试/纯数据层单测可在无 astrbot 环境跑
    from astrbot.api import logger
except Exception as exc:  # noqa: BLE001 - 导入失败必须留痕，不允许静默
    logger = logging.getLogger("astrbot_plugin_eat_what")
    logger.warning("未能从 astrbot.api 导入 logger，改用标准库 logger：%s", exc)

#: 合法餐次（顺序即展示顺序）
MEALS: Tuple[str, ...] = ("breakfast", "lunch", "dinner", "latenight")

#: 餐次中文名（供文案与日志使用）
MEAL_LABELS: Dict[str, str] = {
    "breakfast": "早餐",
    "lunch": "午餐",
    "dinner": "晚餐",
    "latenight": "夜宵",
}

#: 数据文件里的条目键顺序（同时也是对外输出顺序）
DISH_FIELDS: Tuple[str, ...] = (
    "id",
    "name",
    "meals",
    "image",
    "aliases",
    "hidden",
    "source",
)

#: 菜名长度上限（按去除首尾空白后的字符数）
MAX_NAME_LENGTH = 24

#: 来源枚举
SOURCE_BUILTIN = "builtin"
SOURCE_USER = "user"
SOURCES: Tuple[str, ...] = (SOURCE_BUILTIN, SOURCE_USER)

BUILTIN_FILENAME = "dishes.json"
OVERLAY_FILENAME = "dishes_overlay.json"

#: 迁移完成标记的文件名（落在新位置目录里，**独立于** overlay 文件本身）。
#:
#: 为什么必须是独立文件：用户「直接删掉新位置 overlay」是合法的清空操作。
#: 若把 migrated_at 记在 overlay 内部，删文件时标记跟着一起没了，load() 又会把
#: 旧位置的数据搬回来 —— 删了又回来，用户只会当成 bug（audit-4 整改项 2）。
#: 语义只看「文件是否存在」，内容只供人查看，所以写坏一半也不会翻转状态。
OVERLAY_MIGRATED_MARKER = ".dishes_overlay.migrated.json"

DATA_VERSION = 1

#: 本插件名（用于向框架申请独立的数据目录）
PLUGIN_NAME = "astrbot_plugin_eat_what"


def _framework_plugin_data_dir() -> Path:
    """向框架要本插件的数据目录（独立成函数，便于单测替换/模拟失败）。"""
    from astrbot.core.star.star_tools import StarTools

    return Path(StarTools.get_data_dir(PLUGIN_NAME))


def resolve_overlay_dir(plugin_data_dir: Path, data_dir: Path) -> Path:
    """决定用户 overlay 的落盘目录：优先框架数据目录，失败回落插件内 data/。

    为什么不能放插件目录内：框架升级用 remove_dir(plugin_path) 再解包
    （``astrbot/core/updater.py`` 与 ``core/star/updater.py``），几无保留逻辑，
    用户新增的菜品会随目录一起消失。框架给的正确落点是
    ``StarTools.get_data_dir(插件名)`` → ``<AstrBot 数据目录>/plugin_data/<插件名>``。

    用 ``plugin_data_dir`` 作为「框架数据目录」的注入点：不传则现取
    ``StarTools.get_data_dir()``；导入失败/抛异常时回落 ``data_dir`` 并留痕，
    保证离线单测环境也能跑。
    """
    if plugin_data_dir is not None:
        return Path(plugin_data_dir)
    try:
        resolved = Path(_framework_plugin_data_dir())
    except Exception as exc:  # noqa: BLE001 - 取不到框架目录必须留痕并降级
        logger.warning(
            "取框架数据目录失败（%s：%s），用户菜单回落到插件内 %s；"
            "注意插件升级会删除该目录，用户新增菜品可能丢失",
            type(exc).__name__,
            exc,
            data_dir,
        )
        return Path(data_dir)
    logger.info("用户菜单落盘目录：%s", resolved)
    return resolved

#: 推荐语模板（每套 >= 4 句，纯函数按菜品稳定选取）
_ADVICE_TEMPLATES: Dict[str, Tuple[str, ...]] = {
    "breakfast": (
        "早上来份{name}，胃和心情一起开工。",
        "刚起来的胃，最想要的就是{name}。",
        "{name}配清晨刚刚好，趁热吃。",
        "今天的叫醒服务：{name}。",
        "早饭没想法的话，{name}不会出错。",
    ),
    "lunch": (
        "中午就定{name}了，吃饱下午才有劲。",
        "{name}，午间最稳的一票。",
        "干饭时间到，{name}走起。",
        "午饭选{name}，简单又满足。",
        "纠结半天不如直接{name}。",
    ),
    "dinner": (
        "晚饭交给{name}，给一天好好收尾。",
        "忙完一天，{name}值得。",
        "{name}上桌，今天的句号就算圆了。",
        "晚上吃份{name}，踏实。",
        "晚饭别凑合，来份{name}。",
    ),
    "latenight": (
        "夜宵吃{name}，馋虫和困意一起解决。",
        "深夜的胃只惦记{name}。",
        "{name}，熬夜人的小小奖励。",
        "这个点还醒着，就吃{name}吧。",
        "睡前来点{name}，明天再说减肥。",
    ),
}


def normalize_text(value: Any) -> str:
    """归一化比较用文本：NFKC + 全角空格 + 大小写 + 连续空白。

    NFKC 会把全角字符折成半角（含全角空格 U+3000），再统一去首尾空白、
    压缩中间空白、转小写，用于「重名」判定。仅用于比较，不用于展示。
    """
    text = unicodedata.normalize("NFKC", str(value if value is not None else ""))
    text = text.replace("\u3000", " ")
    return " ".join(text.split()).lower()


def normalize_slug(value: Any) -> str:
    """把任意文本折成 slug：只保留字母数字与 ``-``/``_``，空白折成 ``_``。"""
    text = unicodedata.normalize("NFKC", str(value if value is not None else "")).lower()
    out: List[str] = []
    prev_sep = False
    for char in text:
        if char.isalnum() or char in "-_":
            out.append(char)
            prev_sep = False
        elif char.isspace():
            if out and not prev_sep:
                out.append("_")
                prev_sep = True
    return "".join(out).strip("_-")


def _as_bool(value: Any) -> bool:
    """严格布尔化：只有真值语义的写法才算 True，避免 ``bool("false")`` 这类陷阱。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return normalize_text(value) in ("true", "1", "yes", "on")
    return False


def _copy_item(item: Dict[str, Any]) -> Dict[str, Any]:
    """复制条目，避免调用方改到内部状态。"""
    copied: Dict[str, Any] = {}
    for key in DISH_FIELDS:
        value = item.get(key)
        if isinstance(value, list):
            copied[key] = list(value)
        elif key == "hidden":
            copied[key] = bool(value)
        elif key == "source":
            copied[key] = str(value or SOURCE_BUILTIN)
        elif key in ("meals", "aliases"):
            copied[key] = list(value or [])
        else:
            copied[key] = "" if value is None else value
    return copied


def _finalize_item(raw: Dict[str, Any], *, source: str) -> Dict[str, Any]:
    """补齐条目字段并固定键顺序（来源以调用方裁定为准）。"""
    meals: List[str] = []
    for meal in raw.get("meals") or []:
        key = str(meal or "").strip()
        if key in MEALS and key not in meals:
            meals.append(key)
    aliases: List[str] = []
    for alias in raw.get("aliases") or []:
        text = str(alias or "").strip()
        if text and text not in aliases:
            aliases.append(text)
    return {
        "id": str(raw["id"]),
        "name": str(raw["name"]).strip(),
        "meals": meals,
        "image": str(raw.get("image") or "").strip(),
        "aliases": aliases,
        "hidden": _as_bool(raw.get("hidden", False)),
        "source": SOURCE_USER if source == SOURCE_USER else SOURCE_BUILTIN,
    }


def _clean_meal_list(meals: Any) -> List[str]:
    """校验并归一化餐次列表；非法值抛 ValueError（中文原因）。"""
    if isinstance(meals, (str, bytes)) or not isinstance(meals, (list, tuple)):
        raise ValueError(
            f"餐次必须是列表，收到 {type(meals).__name__}：{meals!r}"
            f"（合法值：{'、'.join(MEALS)}）"
        )
    cleaned: List[str] = []
    for raw in meals:
        key = str(raw or "").strip()
        if not key:
            raise ValueError("餐次里存在空值，请至少选择一个餐次")
        if key not in MEALS:
            raise ValueError(f"非法餐次：{key}（合法值：{'、'.join(MEALS)}）")
        if key not in cleaned:
            cleaned.append(key)
    if not cleaned:
        raise ValueError("至少选择一个餐次")
    return cleaned


def advice_line(meal: str, name: str) -> str:
    """返回一句中文推荐语（纯函数，同一 meal+name 恒等，便于断言）。

    四套模板各 >= 4 句；按 meal+name 做稳定散列选取，避免每次刷新都换文案。
    """
    if not isinstance(meal, str) or meal not in MEALS:
        raise ValueError(f"非法餐次：{meal!r}（合法值：{'、'.join(MEALS)}）")
    templates = _ADVICE_TEMPLATES[meal]
    clean_name = str(name).strip() or "这道菜"
    index = zlib.crc32(f"{meal}:{clean_name}".encode("utf-8")) % len(templates)
    return templates[index].format(name=clean_name)


def _user_dish_id(key: str, existing: Iterable[str]) -> str:
    """由归一化菜名生成稳定的用户菜品 id（``user_<hash8>``，冲突时加序号）。"""
    digest = zlib.crc32(key.encode("utf-8")) & 0xFFFFFFFF
    taken = set(existing)
    candidate = f"user_{digest:08x}"
    suffix = 2
    while candidate in taken:
        candidate = f"user_{digest:08x}_{suffix}"
        suffix += 1
    return candidate


class DishBook:
    """内置菜单 + 用户 overlay 的合并视图。

    只读资源（``dishes.json``）留在插件目录内随包分发；用户数据
    （``dishes_overlay.json``）写进**框架数据目录**，避免插件升级时被删。
    """

    def __init__(
        self,
        base_dir: Path,
        data_dir: Path,
        overlay_dir: Optional[Path] = None,
    ) -> None:
        self.base_dir = Path(base_dir)
        self.data_dir = Path(data_dir)
        #: overlay 落盘目录；None 表示启动时现取框架数据目录（失败回落 data_dir）
        self._overlay_dir_arg = overlay_dir
        self._overlay_dir: Optional[Path] = None
        self._items: Dict[str, Dict[str, Any]] = {}
        self._loaded = False

    # ------------------------------------------------------------------ 读取

    @property
    def loaded(self) -> bool:
        return self._loaded

    @property
    def builtin_path(self) -> Path:
        return self.data_dir / BUILTIN_FILENAME

    @property
    def overlay_dir(self) -> Path:
        """用户 overlay 的目录（惰性解析，便于无框架环境回落）。"""
        if self._overlay_dir is None:
            self._overlay_dir = resolve_overlay_dir(self._overlay_dir_arg, self.data_dir)
        return self._overlay_dir

    @overlay_dir.setter
    def overlay_dir(self, value: Path) -> None:
        """替换 overlay 目录（测试或宿主显式指定用）。"""
        self._overlay_dir_arg = Path(value) if value is not None else None
        self._overlay_dir = Path(value) if value is not None else None

    @property
    def overlay_path(self) -> Path:
        return self.overlay_dir / OVERLAY_FILENAME

    @property
    def legacy_overlay_path(self) -> Path:
        """插件目录内的旧 overlay 位置（升级前的老数据）。"""
        return self.data_dir / OVERLAY_FILENAME

    @staticmethod
    def _overlay_is_usable(path: Path) -> bool:
        """新位置的 overlay 是否可解析（判断上次迁移是否写坏了）。"""
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:  # noqa: BLE001 - 读不了即不可用
            logger.warning("用户菜单读取失败（%s）：%s", path, exc)
            return False
        if not text.strip():
            # 空/纯空白 = 上次迁移没写成（进程被杀、磁盘满），必须判「不可用」
            # 以便 migrate_overlay 重试。这里若返回 True，迁移会被永久跳过，
            # 用户旧菜单留在插件目录里再没人读——这是第三轮复审抓到的丢数据路径。
            logger.warning("新位置用户菜单为空文件（%s），按不可用处理以便重新迁移", path)
            return False
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:  # noqa: BLE001 - 坏 JSON 即不可用
            logger.warning("用户菜单不是合法 JSON（%s）：%s（%s）", path, exc, exc)
            return False
        # 只判「JSON 可解析」不够：{"items": "oops"} / {"items": {}} / [1,2,3]
        # 都能解析，但读出来是 0 道菜。若判成可用，就会把坏数据钉成权威并写迁移标记，
        # 之后连「删掉新位置文件」都救不回来（第五轮复审 N1）。
        if isinstance(data, list):
            # 顶层数组是旧格式。空数组合法；含非对象元素的数组读出来是 0 道菜，
            # 属于坏数据（判成可用会把用户旧菜单档掉且写死标记）。
            bad_top = [i for i, item in enumerate(data) if not isinstance(item, dict)]
            if bad_top:
                logger.warning(
                    "用户菜单顶层数组含非对象元素（%s）：索引 %s，按不可用处理",
                    path,
                    bad_top[:5],
                )
                return False
            def _array_item_ok(item: Dict[str, Any]) -> bool:
                cleaned, _reason = _clean_record(item, partial_ok=True)
                return cleaned is not None and _record_carries_data(cleaned)

            if data and not any(_array_item_ok(item) for item in data):
                logger.warning(
                    "用户菜单顶层数组有 %d 条但一条都带不出菜品（%s），"
                    "按不可用处理以便从旧位置重新迁移",
                    len(data),
                    path,
                )
                return False
            return True
        if not isinstance(data, dict):
            return False
        items = data.get("items")
        if items is None:
            return True  # 没有 items 键：视为空菜单，属合法形态
        if not isinstance(items, list):
            logger.warning(
                "用户菜单 items 不是数组（%s）：%s，按不可用处理",
                path,
                type(items).__name__,
            )
            return False
        bad = [i for i, item in enumerate(items) if not isinstance(item, dict)]
        if bad:
            logger.warning(
                "用户菜单 items 含非对象条目（%s）：索引 %s，按不可用处理",
                path,
                bad[:5],
            )
            return False
        # 元素都是对象还不够：`{"items": [{}]}` / `{"items": [{"id": "x"}]}` 也是
        # 「结构合法、字段全废」，读出来 0 道菜。判成可用就会写死迁移标记，
        # 旧位置的数据自此永久读不到（audit-dishbook 严重 2，实测 7 种形态全漏）。
        # 所以真跑一遍 _clean_record：**非空 items 清洗后 0 条 = 不可用**。
        if items:
            usable = 0
            for raw in items:
                cleaned, _ = _clean_record(raw, partial_ok=True)
                if cleaned is not None and _record_carries_data(cleaned):
                    usable += 1
            if usable == 0:
                logger.warning(
                    "用户菜单 items 有 %d 条但一条都清洗不出菜品（%s），"
                    "按不可用处理以便从旧位置重新迁移",
                    len(items),
                    path,
                )
                return False
        return True

    @property
    def overlay_migrated_marker_path(self) -> Path:
        """迁移完成标记的位置（新位置目录内的独立文件，不在 overlay 里）。"""
        return self.overlay_dir / OVERLAY_MIGRATED_MARKER

    def _overlay_migration_done(self) -> bool:
        """新位置是否已被判定为权威（即「迁移完成标记」是否存在）。

        只判存在性：标记内容仅供人查看，写坏一半也不会翻转状态。
        读不了（权限/IO）按「没有标记」处理并留痕——宁可重试迁移，不静默丢数据。
        """
        marker = self.overlay_migrated_marker_path
        try:
            return marker.exists()
        except OSError as exc:  # noqa: BLE001 - 判不了按未迁移处理，另留痕
            logger.warning("用户菜单迁移标记检查失败（%s）：%s", marker, exc)
            return False

    def _mark_overlay_migration_done(self, reason: str) -> bool:
        """写迁移完成标记（幂等）。写失败只留痕，不影响本次读取。

        用 ``open(..., "x")`` 独占创建而不是临时文件 + ``os.replace``：
        标记是「存在即成立」的幂等事实，独占创建天然防覆盖，也不会把
        迁移的原子写次数搅乱（有用例断言迁移只经一次 os.replace）。
        """
        marker = self.overlay_migrated_marker_path
        try:
            if marker.exists():
                return True  # 幂等：已经写过
            marker.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": DATA_VERSION,
                "migrated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "legacy_path": str(self.legacy_overlay_path),
                "reason": reason,
            }
            with open(marker, "x", encoding="utf-8") as handle:
                handle.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
        except OSError as exc:  # noqa: BLE001 - 标记写不了不影响读取，但必须留痕
            logger.warning(
                "写入迁移完成标记失败（%s）：%s；"
                "本次仍按新位置读取，但删除新位置后旧数据可能再次出现",
                marker,
                exc,
            )
            # 并发下另一个进程可能恰好写成功：再确认一次，不臆断。
            return self._overlay_migration_done()
        logger.info("已写入用户菜单迁移完成标记：%s（%s）", marker, reason)
        return True

    def migrate_overlay(self) -> bool:
        """把插件目录内的旧 overlay 搬到新落点（幂等，不删旧文件）。

        只在「新位置没有可用数据、且旧位置有数据」时复制一次；重复启动不会重复迁移，
        也不会覆盖新位置已有的用户数据。返回是否真的发生了迁移。

        迁移完成标记（``OVERLAY_MIGRATED_MARKER``）的语义：**新位置此后是唯一权威**。
        用户直接删掉新位置 overlay 就是「清空菜单」这一合法操作，必须生效；
        没有这层标记时，删文件会在下次启动被 migrate_overlay 重建、load() 又从旧位置
        搬回旧数据，表现为「删掉的菜又回来了」，只能连旧文件一起删才能清干净。

        注意区分两种「新位置不可用」：
        - **文件不存在** = 用户删了 = 清空意图。有标记就尊重，绝不重建。
        - **文件存在但读不出/坏 JSON/0 字节** = 写坏了，不是用户意图。
          无论有没有标记都允许从旧位置恢复一次（恢复失败就按空菜单，并留 warning）。
        """
        try:
            target = self.overlay_path
            legacy = self.legacy_overlay_path
            if target == legacy:
                return False  # 已回落插件内（无框架环境），无需迁移
            marker_done = self._overlay_migration_done()
            if target.exists() and self._overlay_is_usable(target):
                # 新位置已有可用数据，绝不覆盖。顺手补写迁移标记：老版本迁移过、
                # 还没有标记的用户也从此获得「删掉就不再复活」的行为。
                # 合法但 items 为空的 overlay 同样算「可用」（用户真的清空了）。
                if legacy.exists() and not marker_done:
                    self._mark_overlay_migration_done("新位置已有可用数据，补写迁移完成标记")
                return False
            if marker_done and not target.exists():
                logger.info(
                    "迁移完成标记存在且新位置 overlay 已被删除（%s）：按用户清空处理，"
                    "不再从旧位置（%s）恢复",
                    target,
                    legacy,
                )
                return False
            if not legacy.exists():
                return False  # 旧位置也没有，首次全新安装
            if target.exists():
                # 新位置存在但不可解析（上一次迁移被中断/磁盘满写坏了）：
                # 不能就此放弃，否则用户的菜会永久「消失」且旧文件被忽略。
                logger.warning(
                    "新位置用户菜单不可用（%s），改用旧位置数据重新迁移", target
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            # 原子写：先写同目录临时文件再 os.replace，避免「写一半被杀」留下坏文件、
            # 而 exists() 又让后续启动永远跳过迁移。
            # 临时名必须唯一：固定名 `<target>.migrating` 在两个进程/两个实例
            # 同时迁移时会互踩——一方 copy2 到一半被另一方 os.replace 走，
            # 换来一条虚假的「迁移失败 FileNotFoundError」告警（audit-dishbook 一般 1）。
            # 与 _atomic_write 用 mkstemp 的做法保持一致。
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{target.name}.", suffix=".migrating", dir=str(target.parent)
            )
            os.close(fd)
            tmp = Path(tmp_name)
            try:
                shutil.copy2(legacy, tmp)
                os.replace(tmp, target)
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink()
                    except OSError as exc:  # noqa: BLE001 - 清理临时文件失败只留痕
                        logger.warning("迁移临时文件清理失败（%s）：%s", tmp, exc)
            # 只有迁移产物真的可解析才落标记：否则等于把一条坏数据钉成权威，
            # 下次启动的重试路径会被自己关掉。
            if not self._overlay_is_usable(target):
                logger.warning(
                    "迁移写出的新位置仍不可解析（%s），不写迁移完成标记，下次启动重试", target
                )
                return False
            self._mark_overlay_migration_done("迁移成功")
        except Exception as exc:  # noqa: BLE001 - 迁移失败必须留痕，不阻断启动
            logger.warning(
                "用户菜单迁移失败（%s：%s），本次回落到旧位置读取；"
                "旧文件保持不动，下次启动会重试",
                type(exc).__name__,
                exc,
            )
            return False
        logger.info(
            "已把用户菜单从插件目录迁移到框架数据目录：%s -> %s（旧文件保留未删）",
            legacy,
            target,
        )
        return True

    def load(self) -> None:
        """读内置菜单与用户 overlay 并合并；任何读取失败都降级为空列表 + 告警。"""
        self.migrate_overlay()
        builtin_items = self._read_items(self.builtin_path, "内置菜单", partial_ok=False)
        overlay_source = self.overlay_path
        legacy = self.legacy_overlay_path
        if overlay_source != legacy and legacy.exists():
            # 判据是「新位置不可用」，不是仅「新位置不存在」——新位置可能是上次迁移
            # 中断留下的 0 字节/纯空白/坏 JSON，只判 exists() 会读到空菜单，
            # 用户菜静默消失（audit-4 实测三种组合全丢）。
            if not overlay_source.exists():
                # 文件不存在 = 用户删了。有迁移完成标记就尊重清空意图，绝不搬回旧数据。
                if not self._overlay_migration_done():
                    logger.warning(
                        "新位置用户菜单缺失（%s），回落到旧位置读取：%s",
                        overlay_source,
                        legacy,
                    )
                    overlay_source = legacy
                else:
                    logger.info(
                        "新位置用户菜单已被删除且存在迁移完成标记，按用户清空处理（不回落 %s）",
                        legacy,
                    )
            elif not self._overlay_is_usable(overlay_source):
                # 文件还在但读不出/坏 JSON：不是清空意图，宁可读旧数据也不能丢用户的菜。
                logger.warning(
                    "新位置用户菜单不可用（空文件/坏 JSON：%s），回落到旧位置读取：%s",
                    overlay_source,
                    legacy,
                )
                overlay_source = legacy
        overlay_items = self._read_items(overlay_source, "用户菜单", partial_ok=True)

        merged: Dict[str, Dict[str, Any]] = {}
        for raw in builtin_items:
            merged[raw["id"]] = _finalize_item(raw, source=SOURCE_BUILTIN)

        for raw in overlay_items:
            dish_id = raw["id"]
            base = merged.get(dish_id)
            if base is None:
                # 新增项：必须自带菜名与餐次，否则这条记录无处可用
                if not raw.get("name") or not raw.get("meals"):
                    logger.warning(
                        "用户菜单新增项 %s 缺少菜名或餐次（name=%r, meals=%r），已跳过",
                        dish_id,
                        raw.get("name"),
                        raw.get("meals"),
                    )
                    continue
                merged[dish_id] = _finalize_item(raw, source=SOURCE_USER)
                continue
            patch = dict(raw)
            patch.pop("source", None)  # 同 id 一律沿用内置来源，避免内置项被改成用户项
            merged[dish_id] = _finalize_item({**base, **patch}, source=base["source"])

        self._items = merged
        self._loaded = True
        logger.info(
            "菜单加载完成：内置 %d 道、用户 overlay %d 条、合并后 %d 道",
            len(builtin_items),
            len(overlay_items),
            len(merged),
        )

    def _read_items(
        self, path: Path, label: str, *, partial_ok: bool = False
    ) -> List[Dict[str, Any]]:
        """读取一个菜品数据文件；缺失/损坏都返回空列表并告警。"""
        if not path.exists():
            logger.warning("%s缺失：%s，按空列表处理", label, path)
            return []
        if path.is_dir():
            logger.warning("%s路径是目录而不是文件：%s，按空列表处理", label, path)
            return []
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            logger.warning(
                "%s读取失败（%s）：%s，按空列表处理", label, type(exc).__name__, exc
            )
            return []
        try:
            payload = json.loads(text)
        except (ValueError, TypeError) as exc:
            logger.warning("%s不是合法 JSON（%s）：%s，按空列表处理", label, exc, path)
            return []

        if isinstance(payload, dict):
            version = payload.get("version")
            if version is not None and version != DATA_VERSION:
                logger.warning("%s版本号是 %r（期望 %d），仍按 v1 结构尝试解析", label, version, DATA_VERSION)
            raw_items = payload.get("items")
        elif isinstance(payload, list):
            logger.warning("%s顶层是列表而非 {version, items} 对象，按列表兼容解析：%s", label, path)
            raw_items = payload
        else:
            logger.warning(
                "%s顶层类型是 %s，既不是对象也不是列表，按空列表处理：%s",
                label,
                type(payload).__name__,
                path,
            )
            return []

        if not isinstance(raw_items, list):
            logger.warning(
                "%s缺少 items 列表（实际 %s），按空列表处理：%s",
                label,
                type(raw_items).__name__,
                path,
            )
            return []

        items: List[Dict[str, Any]] = []
        rejects: List[str] = []
        for index, raw in enumerate(raw_items, start=1):
            cleaned, reason = _clean_record(raw, partial_ok=partial_ok)
            if cleaned is None:
                rejects.append(f"第{index}条：{reason}")
            else:
                items.append(cleaned)
        if rejects:
            logger.warning(
                "%s有 %d 条记录被跳过：%s",
                label,
                len(rejects),
                "；".join(rejects[:5]),
            )
        return items

    # ------------------------------------------------------------------ 查询

    def all_dishes(self) -> List[Dict[str, Any]]:
        """全部菜品（含 hidden），供管理页使用。"""
        return [_copy_item(item) for item in self._items.values()]

    def dishes_for(self, meal: Optional[str]) -> List[Dict[str, Any]]:
        """按餐次返回未隐藏的菜品；``meal=None`` 表示全时段。

        非法餐次抛 ValueError（不静默当成 None）。
        """
        if meal is not None:
            if not isinstance(meal, str) or meal not in MEALS:
                raise ValueError(
                    f"非法餐次：{meal!r}（合法值：{'、'.join(MEALS)}，或 None 表示全时段）"
                )
        result: List[Dict[str, Any]] = []
        for item in self._items.values():
            if item["hidden"]:
                continue
            if meal is not None and meal not in item["meals"]:
                continue
            result.append(_copy_item(item))
        return result

    def find_by_name(self, name: Any) -> Optional[Dict[str, Any]]:
        """按归一化名称查重（大小写与全角空格归一）。"""
        key = normalize_text(name)
        if not key:
            return None
        for item in self._items.values():
            if normalize_text(item["name"]) == key:
                return _copy_item(item)
        return None

    def get(self, dish_id: str) -> Optional[Dict[str, Any]]:
        item = self._items.get(str(dish_id or "").strip())
        return _copy_item(item) if item is not None else None

    def counts_by_meal(self) -> Dict[str, int]:
        """可见菜品按餐次计数（管理页概览用）。"""
        counts = {meal: 0 for meal in MEALS}
        for item in self._items.values():
            if item["hidden"]:
                continue
            for meal in item["meals"]:
                if meal in counts:
                    counts[meal] += 1
        return counts

    # ------------------------------------------------------------------ 写入

    def add_user_dish(self, name: str, meals: List[str]) -> Dict[str, Any]:
        """新增用户菜品：校验 -> 落 overlay（原子写）-> 返回新条目。"""
        if not isinstance(name, str):
            raise ValueError(f"菜名必须是字符串，收到 {type(name).__name__}：{name!r}")
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("菜名不能为空")
        if len(clean_name) > MAX_NAME_LENGTH:
            raise ValueError(
                f"菜名过长：最多 {MAX_NAME_LENGTH} 个字，当前 {len(clean_name)} 个字"
            )
        key = normalize_text(clean_name)
        if not key:
            raise ValueError("菜名不能只由空白或不可见字符组成")
        clean_meals = _clean_meal_list(meals)
        existing = self.find_by_name(clean_name)
        if existing is not None:
            raise ValueError(f"菜名重复：菜单里已有「{existing['name']}」，换个名字试试")

        dish_id = _user_dish_id(key, self._items.keys())
        item = {
            "id": dish_id,
            "name": clean_name,
            "meals": clean_meals,
            "image": "",
            "aliases": [],
            "hidden": False,
            "source": SOURCE_USER,
        }
        self._items[dish_id] = item
        try:
            self.save_overlay()
        except Exception as exc:  # noqa: BLE001 - 落盘失败必须回滚并留痕
            self._items.pop(dish_id, None)
            logger.warning("新增菜品写入失败，已回滚内存状态：%s", exc)
            raise
        logger.info("新增用户菜品：%s（id=%s，餐次=%s）", clean_name, dish_id, "、".join(clean_meals))
        return _copy_item(item)

    def remove_user_dish(self, dish_id: str) -> None:
        """删除菜品：用户项物理删除，内置项只能置 hidden=true。"""
        if not isinstance(dish_id, str) or not dish_id.strip():
            raise ValueError(f"菜品 id 不能为空，收到 {dish_id!r}")
        key = dish_id.strip()
        item = self._items.get(key)
        if item is None:
            raise ValueError(f"菜品不存在：{key}")

        snapshot = {k: dict(v) for k, v in self._items.items()}
        if item["source"] == SOURCE_USER:
            del self._items[key]
            action = "删除用户菜品"
        else:
            item["hidden"] = True
            action = "隐藏内置菜品"
        try:
            self.save_overlay()
        except Exception as exc:  # noqa: BLE001 - 落盘失败回滚并留痕
            self._items = snapshot
            logger.warning("%s失败（id=%s），已回滚内存状态：%s", action, key, exc)
            raise
        logger.info("%s：%s（%s）", action, item["name"], key)

    def set_hidden(self, dish_id: str, hidden: bool) -> Dict[str, Any]:
        """显式设置隐藏状态（管理页「隐藏/恢复」用；内置项也只写 hidden 标记）。"""
        key = str(dish_id or "").strip()
        item = self._items.get(key)
        if item is None:
            raise ValueError(f"菜品不存在：{dish_id!r}")
        previous = item["hidden"]
        item["hidden"] = bool(hidden)
        try:
            self.save_overlay()
        except Exception as exc:  # noqa: BLE001
            item["hidden"] = previous
            logger.warning("设置隐藏状态失败（id=%s），已回滚：%s", key, exc)
            raise
        logger.info("%s菜品：%s（%s）", "隐藏" if hidden else "恢复", item["name"], key)
        return _copy_item(item)

    def save_overlay(self) -> None:
        """把用户改动原子写进 overlay（写前写后各做一次 JSON 自检）。

        **未 ``load()`` 的实例一律拒绝写入。** 内存里的 ``_items`` 是空的，
        写出去就等于用「一条记录」把盘上整个用户菜单抹掉——``main.py`` 的兜底
        分支（load 抛异常）恰好也拿到一个没加载的 DishBook，再被管理页加一道菜，
        用户全部自定义菜就没了（audit-dishbook 严重 1，实测 2 条 → 1 条）。
        """
        if not self._loaded:
            raise RuntimeError(
                "DishBook 尚未 load()，拒绝写入用户菜单："
                "空内存态落盘会覆盖掉磁盘上已有的用户数据"
            )
        payload = {"version": DATA_VERSION, "items": self._overlay_payload()}
        text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
        try:
            reparsed = json.loads(text)
        except (ValueError, TypeError) as exc:
            logger.warning("用户菜单序列化自检失败，已放弃写入：%s", exc)
            raise
        if not isinstance(reparsed, dict) or not isinstance(reparsed.get("items"), list):
            logger.warning("用户菜单序列化自检失败：顶层结构不是 {version, items}")
            raise ValueError("用户菜单序列化自检失败：顶层结构不是 {version, items}")
        self._atomic_write(self.overlay_path, text)

    def _overlay_payload(self) -> List[Dict[str, Any]]:
        """overlay 只存增量：用户新增项整条，内置项只存 hidden 补丁。"""
        items: List[Dict[str, Any]] = []
        for item in self._items.values():
            if item["source"] == SOURCE_USER:
                items.append(_copy_item(item))
            elif item["hidden"]:
                items.append({"id": item["id"], "hidden": True})
        return items

    def _atomic_write(self, path: Path, text: str) -> None:
        tmp_path: Optional[Path] = None
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
            )
            tmp_path = Path(tmp_name)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            # 落盘后再回读自检：确认写出去的内容仍可解析
            written = tmp_path.read_text(encoding="utf-8")
            json.loads(written)
            os.replace(tmp_path, path)
            tmp_path = None
        except Exception as exc:  # noqa: BLE001 - 写入失败必须留痕并向上抛
            logger.warning(
                "菜品数据原子写入失败（%s）：%s（目标 %s）", type(exc).__name__, exc, path
            )
            raise
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink()
                except OSError as exc:  # noqa: BLE001 - 清理失败也要留痕
                    logger.warning("清理临时文件失败（%s）：%s", tmp_path, exc)


def _record_carries_data(cleaned: Dict[str, Any]) -> bool:
    """这条清洗后的记录是否真的「带信息」——即除了 id 之外还有任何字段。

    为什么判据是「不止 id」而不是「必须像一道完整的菜」：overlay 里合法存在
    **只覆盖内置项一部分字段**的记录，例如 ``{"id": "hongshaorou", "name": "红烧肉（改良）"}``
    （菜名改了、餐次沿用内置值），它没有 ``meals`` 但完全有效。真正该判不可用的
    是 ``{"id": "x"}`` 这种清洗后只剩 id 的空壳——它对菜单贡献为 0。
    """
    return len(cleaned) > 1


def _clean_record(raw: Any, *, partial_ok: bool) -> Tuple[Optional[Dict[str, Any]], str]:
    """校验一条原始记录；返回 (清理后的记录 | None, 跳过原因)。"""
    if not isinstance(raw, dict):
        return None, f"不是对象（{type(raw).__name__}）"
    dish_id = normalize_slug(raw.get("id"))
    if not dish_id:
        return None, f"缺少合法 id（收到 {raw.get('id')!r}）"

    cleaned: Dict[str, Any] = {"id": dish_id}

    if "name" in raw:
        name = str(raw.get("name") or "").strip()
        if not name:
            return None, f"id={dish_id} 的菜名为空"
        if len(name) > MAX_NAME_LENGTH:
            logger.warning(
                "id=%s 的菜名超过 %d 个字（%d 个字），仍保留但建议收敛：%r",
                dish_id,
                MAX_NAME_LENGTH,
                len(name),
                name,
            )
        cleaned["name"] = name
    elif not partial_ok:
        return None, f"id={dish_id} 缺少菜名"

    if "meals" in raw:
        meals: List[str] = []
        raw_meals = raw.get("meals")
        if isinstance(raw_meals, (list, tuple)):
            for meal in raw_meals:
                key = str(meal or "").strip()
                if key in MEALS and key not in meals:
                    meals.append(key)
        if not meals:
            return None, f"id={dish_id} 的餐次为空或非法（{raw_meals!r}）"
        cleaned["meals"] = meals
    elif not partial_ok:
        return None, f"id={dish_id} 缺少餐次"

    if "image" in raw:
        cleaned["image"] = str(raw.get("image") or "").strip()
    if "aliases" in raw:
        aliases: List[str] = []
        raw_aliases = raw.get("aliases")
        if isinstance(raw_aliases, (list, tuple)):
            for alias in raw_aliases:
                text = str(alias or "").strip()
                if text and text not in aliases:
                    aliases.append(text)
        else:
            logger.warning("id=%s 的 aliases 不是列表（%r），按空列表处理", dish_id, raw_aliases)
        cleaned["aliases"] = aliases
    if "hidden" in raw:
        cleaned["hidden"] = _as_bool(raw.get("hidden"))
    if "source" in raw:
        source = str(raw.get("source") or "").strip()
        if source in SOURCES:
            cleaned["source"] = source
        else:
            logger.warning("id=%s 的 source 非法（%r），按内置来源处理", dish_id, raw.get("source"))
    return cleaned, ""
