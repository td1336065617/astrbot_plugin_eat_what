"""图库层测试：4 种路径穿越输入全部拒绝、缺图标 available=False、真实清单自检。"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT))

from src.gallery import (  # noqa: E402
    GALLERY_VERSION,
    Gallery,
    IMAGE_SUFFIXES,
)


class _Grab:
    """只实现 src/gallery.py 真实调用到的级别（实测：info / warning）。"""

    def __init__(self) -> None:
        self.messages: list[str] = []

    def info(self, msg, *args, **kwargs):
        return None

    def warning(self, msg, *args, **kwargs):
        self.messages.append(msg % args if args else msg)


@pytest.fixture
def gallery_env(tmp_path: Path, monkeypatch) -> tuple[Path, Path, _Grab]:
    """临时 assets/foods + data/ 目录，并把 logger 换成可断言的收集器。"""
    import src.gallery as gallery_module

    grab = _Grab()
    monkeypatch.setattr(gallery_module, "logger", grab)
    assets_dir = tmp_path / "assets"
    (assets_dir / "foods").mkdir(parents=True)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    return assets_dir, data_dir, grab


def _write_gallery(data_dir: Path, items: dict, version: int = GALLERY_VERSION) -> None:
    (data_dir / "gallery.json").write_text(
        json.dumps({"version": version, "items": items}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


#: 一个「内容自洽」的最小假图：文件头 + 结尾标记都合法。
#: 只写文件头的话，Gallery 的内容校验会判它「被截断」——那不是误杀，
#: 截断的图真发不出去。所以夹具必须造假得像样。
FAKE_JPEG = b"\xff\xd8\xff\xe0fakejpeg-payload" + b"\x00" * 8 + b"\xff\xd9"
FAKE_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16 + b"IEND\xaeB`\x82"
FAKE_WEBP = b"RIFF" + b"\x00" * 4 + b"WEBP" + b"\x00" * 8
FAKE_BY_SUFFIX = {
    ".jpg": FAKE_JPEG,
    ".jpeg": FAKE_JPEG,
    ".png": FAKE_PNG,
    ".webp": FAKE_WEBP,
}


def _fake_image(suffix: str = ".jpg") -> bytes:
    """按后缀给出内容合法的假图（Gallery 会校验文件头与结尾标记）。"""
    return FAKE_BY_SUFFIX.get(suffix, FAKE_JPEG)


def _touch(path: Path, payload: bytes | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if payload is None:
        payload = _fake_image(path.suffix.lower())
    path.write_bytes(payload)
    return path


# --------------------------------------------------------------- 路径安全


def test_gallery_image_path_accepts_normal_filename(gallery_env):
    assets_dir, data_dir, grab = gallery_env
    target = _touch(assets_dir / "foods" / "hongshaorou.jpg")
    gallery = Gallery(assets_dir, data_dir)

    assert gallery.image_path("hongshaorou.jpg") == target.resolve()
    assert grab.messages == []


@pytest.mark.parametrize(
    "evil",
    [
        "../hongshaorou.jpg",  # 1) 含 ..
        "../../etc/passwd.jpg",
        "..\\hongshaorou.jpg",
        "/etc/passwd.jpg",  # 2) 绝对路径
        "/home/fsptd/文档/ChatGPT/astrbot_plugin_eat_what/assets/foods/hongshaorou.jpg",
        "sub/hongshaorou.jpg",  # 3) 带子目录（只允许 assets/foods 下的扁平文件）
        "notes.txt",  # 4) 非图片扩展名
        "exploit.jpg.exe",
        "hongshaorou.jpg\x00.png",
        "",
        "   ",
        None,
        123,
        ["hongshaorou.jpg"],
    ],
)
def test_gallery_image_path_rejects_unsafe_inputs(gallery_env, evil):
    assets_dir, data_dir, grab = gallery_env
    _touch(assets_dir / "foods" / "hongshaorou.jpg")
    gallery = Gallery(assets_dir, data_dir)

    assert gallery.image_path(evil) is None
    assert grab.messages, f"{evil!r} 被拒绝但没有留下告警"


def test_gallery_image_path_rejects_symlink_escape(gallery_env):
    """3) 符号链接：assets/foods 里的链接指向目录外时必须拒绝。"""
    assets_dir, data_dir, grab = gallery_env
    outside = _touch(assets_dir.parent / "outside_secret.jpg")
    link = assets_dir / "foods" / "sneaky.jpg"
    try:
        os.symlink(outside, link)
    except (OSError, NotImplementedError) as exc:  # pragma: no cover - 平台限制
        pytest.skip(f"当前环境不支持符号链接：{exc}")

    gallery = Gallery(assets_dir, data_dir)
    assert gallery.image_path("sneaky.jpg") is None
    assert any("不在 assets/foods 内" in msg for msg in grab.messages)


def test_gallery_image_path_rejects_missing_file_with_warning(gallery_env):
    assets_dir, data_dir, grab = gallery_env
    gallery = Gallery(assets_dir, data_dir)

    assert gallery.image_path("not_here.jpg") is None
    assert any("不存在" in msg for msg in grab.messages)


def test_gallery_image_path_rejects_directory(gallery_env):
    assets_dir, data_dir, grab = gallery_env
    (assets_dir / "foods" / "weird.jpg").mkdir()
    gallery = Gallery(assets_dir, data_dir)

    assert gallery.image_path("weird.jpg") is None
    assert any("不是普通文件" in msg for msg in grab.messages)


@pytest.mark.parametrize("suffix", IMAGE_SUFFIXES)
def test_gallery_image_path_accepts_every_allowed_suffix(gallery_env, suffix):
    assets_dir, data_dir, grab = gallery_env
    name = f"dish{suffix}"
    upper = f"dish{suffix.upper()}"
    target = _touch(assets_dir / "foods" / name)
    target_upper = _touch(assets_dir / "foods" / upper)
    gallery = Gallery(assets_dir, data_dir)

    assert gallery.image_path(name) == target.resolve()
    # 扩展名白名单大小写不敏感：.JPG 也必须放行（文件按 Unix 大小写真实存在）
    assert gallery.image_path(upper) == target_upper.resolve()


# --------------------------------------------------------------- 加载


def test_gallery_load_marks_missing_files_unavailable(gallery_env):
    assets_dir, data_dir, grab = gallery_env
    _touch(assets_dir / "foods" / "hongshaorou.jpg")
    _write_gallery(
        data_dir,
        {
            "hongshaorou.jpg": {
                "title": "File:Red braised pork.jpg",
                "license": "CC BY-SA 4.0",
                "author": "Someone",
                "source": "https://commons.wikimedia.org/wiki/File:Red_braised_pork.jpg",
                "width": 960,
                "height": 720,
            },
            "queque.jpg": {
                "title": "File:Missing.jpg",
                "license": "unknown",
                "author": "unknown",
                "source": "",
                "width": 0,
                "height": 0,
            },
        },
    )
    gallery = Gallery(assets_dir, data_dir)
    items = gallery.load()

    assert items["hongshaorou.jpg"]["available"] is True
    assert items["hongshaorou.jpg"]["license"] == "CC BY-SA 4.0"
    assert items["hongshaorou.jpg"]["size_bytes"] > 0
    assert items["queque.jpg"]["available"] is False
    assert items["queque.jpg"]["title"] == "File:Missing.jpg"
    assert gallery.available_files() == ["hongshaorou.jpg"]
    assert gallery.missing_files() == ["queque.jpg"]
    assert any("不可用" in msg for msg in grab.messages)


def test_gallery_load_missing_file_degrades_to_empty(gallery_env):
    assets_dir, data_dir, grab = gallery_env
    gallery = Gallery(assets_dir, data_dir)

    assert gallery.load() == {}
    assert gallery.stats() == {"total": 0, "available": 0, "missing": []}
    assert any("图库清单缺失" in msg for msg in grab.messages)


def test_gallery_load_corrupt_json_degrades_to_empty(gallery_env):
    assets_dir, data_dir, grab = gallery_env
    (data_dir / "gallery.json").write_text("{坏掉的 JSON", encoding="utf-8")
    gallery = Gallery(assets_dir, data_dir)

    assert gallery.load() == {}
    assert any("不是合法 JSON" in msg for msg in grab.messages)


def test_gallery_load_wrong_items_type_degrades_to_empty(gallery_env):
    assets_dir, data_dir, grab = gallery_env
    (data_dir / "gallery.json").write_text(
        json.dumps({"version": 1, "items": ["不是对象"]}), encoding="utf-8"
    )
    gallery = Gallery(assets_dir, data_dir)

    assert gallery.load() == {}
    assert any("缺少 items 对象" in msg for msg in grab.messages)


def test_gallery_load_rejects_traversal_entry_without_crashing(gallery_env):
    """清单里混进穿越文件名时：条目记为不可用，不抛、不读盘外文件。"""
    assets_dir, data_dir, grab = gallery_env
    _write_gallery(data_dir, {"../secret.jpg": {"title": "evil"}})
    gallery = Gallery(assets_dir, data_dir)
    items = gallery.load()

    assert items["../secret.jpg"]["available"] is False
    assert gallery.available_files() == []
    assert any("不可用" in msg for msg in grab.messages)


def test_gallery_stats_counts_total_available_missing(gallery_env):
    assets_dir, data_dir, grab = gallery_env
    _touch(assets_dir / "foods" / "a.jpg")
    _touch(assets_dir / "foods" / "b.png")
    _write_gallery(
        data_dir,
        {
            "a.jpg": {"title": "A"},
            "b.png": {"title": "B"},
            "c.webp": {"title": "C"},
            "d.jpg": {"title": "D"},
        },
    )
    gallery = Gallery(assets_dir, data_dir)
    gallery.load()

    assert gallery.stats() == {"total": 4, "available": 2, "missing": ["c.webp", "d.jpg"]}


def test_gallery_pick_random_returns_only_available(gallery_env):
    import random

    assets_dir, data_dir, grab = gallery_env
    _touch(assets_dir / "foods" / "a.jpg")
    _write_gallery(data_dir, {"a.jpg": {"title": "A"}, "b.jpg": {"title": "B"}})
    gallery = Gallery(assets_dir, data_dir)
    gallery.load()

    for seed in range(10):
        chosen = gallery.pick_random(random.Random(seed))
        assert chosen is not None
        assert chosen.name == "a.jpg"


def test_gallery_pick_random_returns_none_when_empty(gallery_env):
    assets_dir, data_dir, grab = gallery_env
    gallery = Gallery(assets_dir, data_dir)
    gallery.load()

    assert gallery.pick_random() is None
    assert any("没有可用图片" in msg for msg in grab.messages)


def test_gallery_allows_empty_image_directory_placeholder(gallery_env):
    """图片由另一队友下载：assets/foods 为空时图库必须能正常加载（不抛）。"""
    assets_dir, data_dir, grab = gallery_env
    _write_gallery(data_dir, {})
    gallery = Gallery(assets_dir, data_dir)

    assert gallery.load() == {}
    assert gallery.stats()["available"] == 0


# --------------------------------------------------------------- 真实仓库数据


def test_gallery_repo_data_dir_is_consistent():
    """仓库里 data/gallery.json 存在时：结构与 stats 必须自洽（允许无图，因图片另有人下）。"""
    data_dir = PLUGIN_ROOT / "data"
    gallery_json = data_dir / "gallery.json"
    if not gallery_json.exists():
        pytest.skip("data/gallery.json 尚未落地（由图库队友产出），先跳过真实数据自检")

    payload = json.loads(gallery_json.read_text(encoding="utf-8"))
    assert payload["version"] == GALLERY_VERSION
    items = payload["items"]
    assert isinstance(items, dict)

    gallery = Gallery(PLUGIN_ROOT / "assets", data_dir)
    items_loaded = gallery.load()
    assert set(items_loaded) == set(items)
    stats = gallery.stats()
    assert stats["total"] == len(items)
    assert stats["available"] + len(stats["missing"]) == stats["total"]
    for name in items:
        assert Path(name).suffix.lower() in IMAGE_SUFFIXES, f"{name} 不是图片扩展名"


def test_gallery_dishes_image_filenames_would_be_safe():
    """dishes.json 里将来填的 image 值必须都能通过路径校验（防止有人写 ../）。"""
    dishes = json.loads((PLUGIN_ROOT / "data" / "dishes.json").read_text(encoding="utf-8"))
    gallery = Gallery(PLUGIN_ROOT / "assets", PLUGIN_ROOT / "data")
    for item in dishes["items"]:
        image = item["image"]
        if not image:
            continue
        assert "/" not in image and "\\" not in image and ".." not in image, (
            f"{item['id']} 的 image 含路径片段：{image}"
        )
        assert gallery.foods_dir is not None


# ---------------------------------------------------------------------------
# 审计 G1 回归：单条坏数据不得拖垮整库
# ---------------------------------------------------------------------------
def _write_gallery(data_dir, items):
    (data_dir / "gallery.json").write_text(
        json.dumps({"version": 1, "items": items}, ensure_ascii=False), encoding="utf-8"
    )


def test_load_survives_overlong_filename_entry(tmp_path):
    """300 字符的键会让 os.stat 抛 OSError(Errno 36)，必须被收敛成「不可用」。"""
    assets = tmp_path / "assets"
    (assets / "foods").mkdir(parents=True)
    (assets / "foods" / "good.jpg").write_bytes(_fake_image(".jpg"))
    _write_gallery(
        tmp_path,
        {
            "good.jpg": {"title": "正常图"},
            "a" * 300 + ".jpg": {"title": "超长名"},
        },
    )
    gallery = Gallery(assets, tmp_path)
    gallery.load()  # 不得抛异常
    stats = gallery.stats()
    assert stats["total"] == 2
    assert stats["available"] == 1, "坏键之外的合法图必须仍然可用"
    assert gallery.image_path("good.jpg") is not None
    assert stats["missing"] == ["a" * 300 + ".jpg"] or len(stats["missing"]) == 1


def test_load_survives_entries_with_any_bad_value(tmp_path):
    """多种坏条目同时存在：扩展名非法、空名、元数据非对象，全部跳过且不影响合法图。"""
    assets = tmp_path / "assets"
    (assets / "foods").mkdir(parents=True)
    (assets / "foods" / "ok.jpg").write_bytes(_fake_image(".jpg"))
    _write_gallery(
        tmp_path,
        {
            "ok.jpg": {"title": "合法"},
            "not_image.txt": {"title": "非图片"},
            "missing.jpg": {"title": "文件不存在"},
            "": {"title": "空名"},
            "weird.jpg": "不是对象",
        },
    )
    gallery = Gallery(assets, tmp_path)
    gallery.load()
    stats = gallery.stats()
    assert stats["available"] == 1
    assert gallery.image_path("ok.jpg") is not None


@pytest.mark.parametrize(
    "bad",
    [
        "a" * 300 + ".jpg",      # 超长名 -> 历史 OSError
        "not_image.txt",         # 扩展名非法
        "/etc/passwd",           # 绝对路径
        "../evil.jpg",           # 上跳
        "sub/dir.jpg",           # 含分隔符
        "\x00.jpg",              # NUL 字节
        "",                      # 空
        None,                    # None
        123,                     # 非字符串
    ],
)
def test_image_path_never_raises(tmp_path, bad):
    """契约：image_path() 对任何输入都返回 None 而不抛（审计 G1 的不一致点）。"""
    assets = tmp_path / "assets"
    (assets / "foods").mkdir(parents=True)
    (assets / "foods" / "real.jpg").write_bytes(_fake_image(".jpg"))
    _write_gallery(tmp_path, {"real.jpg": {"title": "真图"}})
    gallery = Gallery(assets, tmp_path)
    gallery.load()
    assert gallery.image_path(bad) is None


# ------------------------------------------------- 文件内容校验（audit-picker 一般 4/5）


@pytest.mark.parametrize(
    "payload, why",
    [
        (b"", "0 字节文件"),
        (b"this is not a jpeg at all", "纯文本冒充图片"),
        (b"\xff\xd8\xff\xe0" + b"\x00" * 20, "截断到只剩文件头的 JPEG"),
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 8, "没有 IEND 的 PNG"),
        (b"RIFF\x00\x00\x00\x00NOPE" + b"\x00" * 8, "RIFF 头但第 8~12 字节不是 WEBP"),
    ],
)
def test_load_rejects_files_that_are_not_really_images(gallery_env, payload: bytes, why: str):
    """后缀对但内容不是图：必须判不可用。

    改之前这三种全部 ``available=True``——用户点进去看到的是破图，
    而日志里写着「图库加载完成：3 条，可用 3 条」。
    """
    assets_dir, data_dir, _grab = gallery_env
    suffix = ".png" if payload.startswith(b"\x89PNG") else (
        ".webp" if payload.startswith(b"RIFF") else ".jpg"
    )
    (assets_dir / "foods" / f"bad{suffix}").write_bytes(payload)
    _write_gallery(data_dir, {f"bad{suffix}": {"title": why}})

    gallery = Gallery(assets_dir, data_dir)
    gallery.load()

    assert gallery.all()[f"bad{suffix}"]["available"] is False, f"{why} 被判成可用了"
    assert gallery.image_path(f"bad{suffix}") is None, f"{why} 仍能解析出路径"


def test_load_accepts_well_formed_images(gallery_env):
    """对照：文件头与结尾标记都合法的图必须仍然可用（防矫枉过正）。"""
    assets_dir, data_dir, _grab = gallery_env
    for suffix, payload in FAKE_BY_SUFFIX.items():
        (assets_dir / "foods" / f"ok{suffix}").write_bytes(payload)
    _write_gallery(data_dir, {f"ok{s}": {"title": "合法"} for s in FAKE_BY_SUFFIX})

    gallery = Gallery(assets_dir, data_dir)
    gallery.load()

    assert gallery.stats()["available"] == len(FAKE_BY_SUFFIX), (
        f"合法图被误杀：{[n for n, v in gallery.all().items() if not v['available']]}"
    )


def test_real_gallery_is_fully_available():
    """真实 88 张图必须全部通过内容校验（误杀的最终防线）。"""
    gallery = Gallery(PLUGIN_ROOT / "assets", PLUGIN_ROOT / "data")
    gallery.load()
    stats = gallery.stats()
    assert stats["available"] == stats["total"], (
        f"真实图库被误杀：{[n for n, v in gallery.all().items() if not v['available']][:5]}"
    )
    assert stats["total"] == 88, f"图库条目数变了：{stats['total']}"


def test_load_warns_when_whitespace_variants_collide(gallery_env):
    """``"good.jpg"`` 与 ``" good.jpg"`` 折成同一键时必须留痕。

    不加告警的话，两条元数据里后者静默覆盖前者，而清单读起来像有两条
    （audit-picker 一般 5）。这里只要求「可见」，不改变既有合并行为。
    """
    assets_dir, data_dir, grab = gallery_env
    (assets_dir / "foods" / "good.jpg").write_bytes(_fake_image(".jpg"))
    _write_gallery(
        data_dir,
        {"good.jpg": {"title": "前一条"}, " good.jpg": {"title": "后一条"}},
    )

    gallery = Gallery(assets_dir, data_dir)
    gallery.load()

    assert any("去掉首尾空格后是同一条目" in msg for msg in grab.messages), (
        f"空白变体合并没有告警，日志里只有：{grab.messages}"
    )
    assert gallery.stats()["total"] == 1, "合并后应只有 1 条（既有行为，不顺带改）"


def test_load_does_not_warn_for_normal_entries(gallery_env):
    """对照：键里没有多余空白时不许刷告警。"""
    assets_dir, data_dir, grab = gallery_env
    (assets_dir / "foods" / "a.jpg").write_bytes(_fake_image(".jpg"))
    (assets_dir / "foods" / "b.jpg").write_bytes(_fake_image(".jpg"))
    _write_gallery(data_dir, {"a.jpg": {"title": "A"}, "b.jpg": {"title": "B"}})

    gallery = Gallery(assets_dir, data_dir)
    gallery.load()

    assert not any("去掉首尾空格后是同一条目" in msg for msg in grab.messages)
    assert gallery.stats()["total"] == 2
