"""pytest 全局引导：**在做任何 import 之前**把 ASTRBOT_ROOT 指到临时目录。

为什么必须有这个文件：AstrBot 的 ``get_astrbot_root()`` 在没有 ``ASTRBOT_ROOT``
环境变量时会回落 ``os.getcwd()``。pytest 的 cwd 就是插件根，于是**每一个**测试
文件单独跑都会把框架的全局配置快照 ``data/cmd_config.json``（含 dashboard 密码
哈希与 api_key）写进插件目录。审计实测 11/11 个测试文件单独跑都会污染，
此前只有 HANDOFF 里一句口头约定「跑测试前 export ASTRBOT_ROOT」——没有门禁。

``conftest.py`` 是 pytest 在收集阶段最先 import 的东西，所以放在这里能在
``src.*`` / ``main`` 被 import 之前生效，``setdefault`` 也保留了「显式指定就用
显式值」的行为。
"""
from __future__ import annotations

import os
import tempfile

if not os.environ.get("ASTRBOT_ROOT"):
    os.environ["ASTRBOT_ROOT"] = tempfile.mkdtemp(prefix="astrbot-test-root-")


# ---------------------------------------------------------------------------
# 共享夹具：内容合法的最小假图
#
# Gallery 现在会校验文件头与结尾标记（见 src/gallery.py 的 _check_image_content
# / _check_image_tail）。只写 `b"\xff\xd8\xff\xe0fakejpeg"` 的旧夹具会被判
# 「文件被截断」——那不是误杀，截断的图真发不出去。所以夹具必须造得像样。
# ---------------------------------------------------------------------------
FAKE_JPEG = b"\xff\xd8\xff\xe0fakejpeg-payload" + b"\x00" * 8 + b"\xff\xd9"
FAKE_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16 + b"IEND\xaeB`\x82"
FAKE_WEBP = b"RIFF" + b"\x00" * 4 + b"WEBP" + b"\x00" * 8


def fake_image(suffix: str = ".jpg") -> bytes:
    """按后缀返回内容合法的假图字节。"""
    return {".jpg": FAKE_JPEG, ".jpeg": FAKE_JPEG, ".png": FAKE_PNG, ".webp": FAKE_WEBP}.get(
        suffix, FAKE_JPEG
    )
