"""图库层：data/gallery.json 的加载、可见性判定与路径安全校验。

契约（冻结）见任务 task-1：
  data/gallery.json = {"version": 1, "items": {"<filename>": {title, license, author, source, width, height}}}
  图片目录 = assets/foods/<filename>

安全要点（真实事故：新读取入口绕过校验导致路径穿越）：
``image_path()`` 是取图片路径的唯一入口，必须同时满足
  1) 不是绝对路径；
  2) 不含 ``..`` 等上跳片段；
  3) 扩展名在白名单内（图片）；
  4) ``Path.resolve()`` 后仍在 ``assets/foods`` 之内（可挡住符号链接逃逸）。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional

try:  # 测试/纯数据层单测可在无 astrbot 环境跑
    from astrbot.api import logger
except Exception as exc:  # noqa: BLE001 - 导入失败必须留痕
    logger = logging.getLogger("astrbot_plugin_eat_what")
    logger.warning("未能从 astrbot.api 导入 logger，改用标准库 logger：%s", exc)

#: 允许的图片扩展名（小写）
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")

#: 图库数据文件名与版本
GALLERY_FILENAME = "gallery.json"
GALLERY_VERSION = 1

#: 图片子目录名
FOODS_DIRNAME = "foods"


class Gallery:
    """assets/foods 下图片 + data/gallery.json 元数据的只读视图。"""

    def __init__(self, assets_dir: Path, data_dir: Path) -> None:
        self.assets_dir = Path(assets_dir)
        self.data_dir = Path(data_dir)
        self._items: Dict[str, Dict[str, Any]] = {}
        self._loaded = False

    # ------------------------------------------------------------------ 路径

    @property
    def foods_dir(self) -> Path:
        return self.assets_dir / FOODS_DIRNAME

    @property
    def gallery_path(self) -> Path:
        return self.data_dir / GALLERY_FILENAME

    def image_path(self, filename: Any) -> Optional[Path]:
        """把图库文件名解析成安全路径；任何不安全的输入一律返回 None 并留痕。"""
        reason, path = self._resolve_image(filename)
        if path is None:
            shown = filename if not isinstance(filename, str) or len(filename) <= 80 else (
                filename[:80] + f"...(共 {len(filename)} 字符)"
            )
            logger.warning("拒绝图片路径 %r：%s", shown, reason)
        return path

    def _resolve_image(self, filename: Any) -> tuple:
        """返回 (拒绝原因, 路径)；成功时原因为空串。"""
        if filename is None:
            return "文件名为空", None
        if not isinstance(filename, str):
            return f"文件名类型非法（{type(filename).__name__}）", None
        raw = filename.strip()
        if not raw:
            return "文件名为空", None
        if "\x00" in raw:
            return "文件名含 NUL 字节", None
        candidate = Path(raw)
        if candidate.is_absolute() or raw.startswith(("/", "\\")):
            return "文件名是绝对路径", None
        if ".." in candidate.parts or ".." in raw:
            return "文件名含上跳片段 '..'", None
        if candidate.suffix.lower() not in IMAGE_SUFFIXES:
            return f"扩展名不是允许的图片类型（{candidate.suffix or '无'}）", None
        if candidate.name != raw:
            return "文件名含目录分隔符", None

        try:
            foods_root = self.foods_dir.resolve()
        except OSError as exc:  # noqa: BLE001 - resolve 失败必须留痕
            logger.warning("图片目录解析失败（%s）：%s（目录 %s）", type(exc).__name__, exc, self.foods_dir)
            return f"图片目录解析失败（{type(exc).__name__}: {exc}）", None

        target = self.foods_dir / candidate.name
        try:
            resolved = target.resolve()
        except OSError as exc:  # noqa: BLE001 - resolve 失败必须留痕
            logger.warning("目标图片路径解析失败（%s）：%s（目标 %s）", type(exc).__name__, exc, target)
            return f"目标路径解析失败（{type(exc).__name__}: {exc}）", None
        try:
            inside = resolved.is_relative_to(foods_root)
        except (AttributeError, ValueError) as exc:  # noqa: BLE001 - 旧解释器兜底
            logger.warning("is_relative_to 不可用（%s），改用字符串前缀判定", exc)
            inside = str(resolved).startswith(str(foods_root) + "/")
        if not inside:
            return f"解析后路径不在 assets/foods 内（{resolved}）", None
        # 注意：exists()/is_file() 对超长文件名会抛 OSError（Errno 36 等），
        # 必须在这里收敛成「拒绝」而不是让它冒泡——否则一个坏键会让整库不可用。
        try:
            if not resolved.exists():
                return f"图片文件不存在（{resolved}）", None
            if not resolved.is_file():
                return f"目标不是普通文件（{resolved}）", None
        except OSError as exc:  # noqa: BLE001 - 超长名/无权限等按不可用处理
            # 这里必须留痕：静默吞掉会让「图莫名不可用」无从排查，
            # 而 300 字符的坏键正是靠这条日志才定位得到。
            logger.warning(
                "图片文件状态探测失败（%s）：%s（目标 %s）",
                type(exc).__name__,
                exc,
                resolved,
            )
            return f"文件状态探测失败（{type(exc).__name__}: {exc}）", None
        return "", resolved

    # ------------------------------------------------------------------ 读取

    def load(self) -> Dict[str, Any]:
        """读取 gallery.json 并标出每个条目的 available 状态（不抛异常）。"""
        items: Dict[str, Dict[str, Any]] = {}
        if not self.gallery_path.exists():
            logger.warning("图库清单缺失：%s，按空图库处理", self.gallery_path)
            self._items = items
            self._loaded = True
            return self._items
        try:
            text = self.gallery_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            logger.warning(
                "图库清单读取失败（%s）：%s，按空图库处理", type(exc).__name__, exc
            )
            self._items = items
            self._loaded = True
            return self._items
        try:
            payload = json.loads(text)
        except (ValueError, TypeError) as exc:
            logger.warning("图库清单不是合法 JSON（%s）：%s，按空图库处理", exc, self.gallery_path)
            self._items = items
            self._loaded = True
            return self._items

        raw_items = payload.get("items") if isinstance(payload, dict) else None
        version = payload.get("version") if isinstance(payload, dict) else None
        if version is not None and version != GALLERY_VERSION:
            logger.warning(
                "图库清单版本号是 %r（期望 %d），仍按 v1 结构解析", version, GALLERY_VERSION
            )
        if not isinstance(raw_items, dict):
            logger.warning(
                "图库清单缺少 items 对象（实际 %s），按空图库处理：%s",
                type(raw_items).__name__,
                self.gallery_path,
            )
            self._items = items
            self._loaded = True
            return self._items

        for filename, meta in raw_items.items():
            name = str(filename or "").strip()
            if not name:
                logger.warning("图库清单里有空文件名条目，已跳过")
                continue
            try:
                reason, path = self._resolve_image(name)
            except Exception as exc:  # noqa: BLE001 - 单条坏数据不得拖垮整库
                logger.warning(
                    "图库条目解析异常（%s）：%s（文件名 %r）",
                    type(exc).__name__,
                    exc,
                    name[:80],
                )
                reason, path = f"条目解析异常（{type(exc).__name__}: {exc}）", None
            available = path is not None
            if not available:
                logger.warning("图库条目 %s 不可用：%s", name, reason)
            record = dict(meta) if isinstance(meta, dict) else {}
            if not isinstance(meta, dict):
                logger.warning("图库条目 %s 的元数据不是对象（%r），按空对象处理", name, meta)
            record["available"] = available
            if available:
                try:
                    record["size_bytes"] = path.stat().st_size
                except OSError as exc:  # noqa: BLE001 - 统计失败不影响可用性判定
                    logger.warning("图库条目 %s 大小探测失败：%s", name, exc)
            items[name] = record

        self._items = items
        self._loaded = True
        logger.info(
            "图库加载完成：%d 条，可用 %d 条", len(items), sum(1 for v in items.values() if v["available"])
        )
        return self._items

    # ------------------------------------------------------------------ 查询

    @property
    def loaded(self) -> bool:
        return self._loaded

    def all(self) -> Dict[str, Dict[str, Any]]:
        return {name: dict(meta) for name, meta in self._items.items()}

    def available_files(self) -> List[str]:
        """所有「文件真实存在且安全」的图片文件名（稳定排序）。"""
        return sorted(name for name, meta in self._items.items() if meta.get("available"))

    def missing_files(self) -> List[str]:
        """清单里登记了但图片缺失的文件名（稳定排序）。"""
        return sorted(name for name, meta in self._items.items() if not meta.get("available"))

    def pick_random(self, rng: Any = None) -> Optional[Path]:
        """随机取一张可用图片的路径；没有可用图时返回 None。"""
        chooser = rng
        files = self.available_files()
        if not files:
            logger.warning("图库里没有可用图片（清单 %d 条），返回 None", len(self._items))
            return None
        name = chooser.choice(files) if chooser is not None else __import__("random").choice(files)
        return self.image_path(name)

    def stats(self) -> Dict[str, Any]:
        """总计 / 可用 / 缺失清单（缺失清单按文件名排序，供页面直接展示）。"""
        total = len(self._items)
        available = sum(1 for meta in self._items.values() if meta.get("available"))
        return {
            "total": total,
            "available": available,
            "missing": self.missing_files(),
        }
