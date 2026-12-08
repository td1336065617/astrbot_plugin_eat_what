"""平台兼容层测试：官方通道自发送、OneBot 通道必须 yield 结果。

背景（真实事故）：菜单插件 1.5.2 在 QQ 官方通道发不出图——官方适配器不接受
「返回结果」这条路径，管道会在结果前插 ``At`` 段，官方渲染成文本协议串。

这里用**真实的** ``AstrMessageEvent``（``core/platform/astr_message_event.py``）
造事件，只替换 ``send`` 这一处真正会打网络的出口，符合 CASE-05
「测试假件不得比真实类更全」：

- ``send`` 记录被发的消息链（真实基类 ``send`` 只置 ``_has_send_oper``）；
- 其余方法一律用真实实现，不额外伪造。
"""

from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT))

from astrbot.api.event import MessageChain  # noqa: E402
from astrbot.api.message_components import Image, Plain  # noqa: E402
from astrbot.core.platform.astr_message_event import AstrMessageEvent  # noqa: E402
from astrbot.core.platform.astrbot_message import AstrBotMessage, MessageMember  # noqa: E402
from astrbot.core.platform.message_type import MessageType  # noqa: E402
from astrbot.core.platform.platform_metadata import PlatformMetadata  # noqa: E402

from src.platform_compat import (  # noqa: E402
    CHANNEL_OFFICIAL,
    CHANNEL_ONEBOT,
    CHANNEL_UNKNOWN,
    LOG_FIELD_LIMIT,
    OFFICIAL_PLATFORMS,
    build_chain,
    build_result,
    deliver,
    is_official_channel,
    resolve_channel,
    stay_silent,
    suppress_llm,
    truncate_for_log,
)

OFFICIAL_NAMES = ("qq_official", "qq_official_webhook")


def _event(
    platform_name: str = "aiocqhttp",
    message_str: str = "吃点什么",
    group_id: str = "10086",
    user_id: str = "42",
    message_type: MessageType = MessageType.GROUP_MESSAGE,
) -> AstrMessageEvent:
    """造一个真实的 AstrMessageEvent（不用假类）。"""
    message = AstrBotMessage()
    message.type = message_type
    message.self_id = "bot-1"
    message.session_id = group_id if message_type == MessageType.GROUP_MESSAGE else user_id
    message.message_id = "msg-1"
    message.group_id = group_id if message_type == MessageType.GROUP_MESSAGE else ""
    message.sender = MessageMember(user_id=user_id, nickname="测试")
    message.message = [Plain(message_str)]
    message.message_str = message_str
    meta = PlatformMetadata(name=platform_name, description="test", id=f"{platform_name}-1")
    return AstrMessageEvent(message_str, message, meta, message.session_id)


class _SendRecorder:
    """替换 ``event.send``：记录消息链并复刻真实基类的 ``_has_send_oper`` 副作用。"""

    def __init__(self, event: AstrMessageEvent) -> None:
        self.event = event
        self.chains: list[MessageChain] = []
        self.error: Exception | None = None

    async def __call__(self, chain: MessageChain) -> None:
        self.chains.append(chain)
        self.event._has_send_oper = True
        if self.error is not None:
            raise self.error

    @property
    def text(self) -> str:
        parts: list[str] = []
        for chain in self.chains:
            for comp in chain.chain:
                if isinstance(comp, Plain):
                    parts.append(comp.text)
        return "".join(parts)


def _install_sender(event: AstrMessageEvent) -> _SendRecorder:
    recorder = _SendRecorder(event)
    event.send = recorder  # type: ignore[method-assign]
    return recorder


def _run(coro):
    return asyncio.run(coro)


IMAGE_NAME = "hongshaorou.jpg"


@pytest.fixture
def image_file(tmp_path: Path) -> Path:
    """一张真实存在的假图片文件（只要路径能读，Image.fromFileSystem 不校验内容）。"""
    path = tmp_path / IMAGE_NAME
    path.write_bytes(b"\xff\xd8\xff\xe0fakejpeg")
    return path


# --------------------------------------------------------------- 通道判定


def test_resolve_channel_maps_official_and_onebot():
    for name in OFFICIAL_NAMES:
        assert resolve_channel(name) == CHANNEL_OFFICIAL
        assert is_official_channel(name) is True
    assert resolve_channel("aiocqhttp") == CHANNEL_ONEBOT
    assert is_official_channel("aiocqhttp") is False


def test_resolve_channel_unknown_and_empty_values():
    for value in ("telegram", "wecom", "", None, 0, "QQ_OFFICIAL "):
        assert resolve_channel(value) == CHANNEL_UNKNOWN, value
        assert is_official_channel(value) is False
    # 前后空白会被 strip，所以带空格的官方名仍判为官方
    assert resolve_channel(" qq_official ") == CHANNEL_OFFICIAL


# --------------------------------------------------------------- 消息链组装


def test_build_chain_keeps_text_and_image_order(image_file: Path):
    chain = build_chain("今天吃这个", str(image_file))
    assert [type(comp).__name__ for comp in chain.chain] == ["Plain", "Image"]
    assert chain.chain[0].text == "今天吃这个"


def test_build_chain_skips_empty_parts(image_file: Path):
    assert len(build_chain("", None).chain) == 0
    assert len(build_chain("   ", "").chain) == 0
    only_text = build_chain("只有文字", None)
    assert [type(comp).__name__ for comp in only_text.chain] == ["Plain"]
    only_image = build_chain("", str(image_file))
    assert [type(comp).__name__ for comp in only_image.chain] == ["Image"]


def test_build_chain_degrades_to_text_when_image_component_fails(monkeypatch):
    """兜底分支：**文件校验都过了、组件构造仍然抛错**时的降级。

    这是防御性的一层（已存在的真实路径在 ``is_file()`` + 后缀检查之后再抛，
    属于极端情况，例如平台不支持 ``file://``）。它**不是** S1 的复现用例——
    S1 的复现靠下面 ``test_build_chain_skips_missing_image_file`` 等真实路径用例，
    那些用例在旧代码上是红的，这一条在旧代码上也是红的（旧代码没有校验层）。
    """
    import src.platform_compat as compat

    def _boom(path, **kwargs):
        raise OSError(f"无法读取图片：{path}")

    monkeypatch.setattr(compat.Image, "fromFileSystem", staticmethod(_boom))
    chain = build_chain("菜名还在", "/nowhere/x.jpg")
    assert [type(comp).__name__ for comp in chain.chain] == ["Plain"]
    assert chain.chain[0].text == "菜名还在"


def test_build_chain_skips_missing_image_file(tmp_path: Path):
    """**S1 回归**：文件不存在就只发文本——不用 monkeypatch。

    ``Image.fromFileSystem`` 不会因为文件不存在而抛（实测三个坏路径全部构造
    成功），所以这里必须是**真实**的不存在路径，才能锁住「组链前自己校验」
    这个行为。旧代码在这是 [Plain, Image]，用例会红。
    """
    missing = tmp_path / "根本不存在.jpg"
    assert not missing.exists()

    chain = build_chain("晚餐吃烧鹅吧", str(missing))

    kinds = [type(comp).__name__ for comp in chain.chain]
    assert kinds == ["Plain"], f"不该把不存在的文件塞进链里，实际：{kinds}"
    assert chain.chain[0].text == "晚餐吃烧鹅吧"


def test_build_chain_skips_absolute_non_image_path():
    """``/etc/passwd`` 这类不是图片的绝对路径同样只发文本。"""
    chain = build_chain("文本照发", "/etc/passwd")
    assert [type(comp).__name__ for comp in chain.chain] == ["Plain"]


def test_build_chain_skips_directory_path(tmp_path: Path):
    """目录不是文件，同样跳过。"""
    chain = build_chain("文本照发", str(tmp_path))
    assert [type(comp).__name__ for comp in chain.chain] == ["Plain"]


def test_build_result_skips_missing_image_file(tmp_path: Path):
    """非官方结果同理：坏图不能进链，否则 RespondStage 读文件失败会连文本一起丢。"""
    missing = tmp_path / "根本不存在.jpg"
    event = _event(platform_name="aiocqhttp")

    result = build_result(event, text="晚餐吃烧鹅吧", image_path=str(missing))

    kinds = [type(comp).__name__ for comp in result.chain]
    assert kinds == ["Plain"], kinds
    assert result.chain[0].text == "晚餐吃烧鹅吧"


# --------------------------------------------------------------- 抑制与静默


def test_suppress_llm_sets_call_llm_on_real_event():
    event = _event()
    assert event.call_llm is False
    suppress_llm(event)
    assert event.call_llm is True


def test_stay_silent_suppresses_llm_but_leaves_event_running():
    """静默 = 压掉 LLM，**不停事件**。

    停事件会让同一事件上后续插件的 handler 一次都不执行（框架
    `star_request.py` 是 `if event.is_stopped(): break`）。旧用例名
    `..._and_stops_event` 把错误行为写成了契约（audit-deliver2 一般 1）。
    """
    event = _event()
    stay_silent(event)
    assert event.call_llm is True, "必须压掉 LLM"
    assert event.is_stopped() is False, "不许停事件：那会连累同事件上其他插件"


def test_stay_silent_does_not_block_other_plugins_handlers():
    """端到端证据：静默之后，同事件上「后续插件的 handler」仍然会执行。

    这条模拟框架的 `star_request.py` 调度循环，是本插件不能停事件的直接理由。
    """
    event = _event()
    ran = []
    handlers = [
        lambda e: (stay_silent(e), ran.append("本插件")),
        lambda e: ran.append("其他插件"),
    ]
    for handler in handlers:
        if event.is_stopped():
            break
        handler(event)
    assert ran == ["本插件", "其他插件"], (
        f"静默后其他插件的 handler 被掐了：{ran}（event.is_stopped()={event.is_stopped()}）"
    )


# --------------------------------------------------------------- 官方通道


@pytest.mark.parametrize("platform_name", OFFICIAL_NAMES)
def test_deliver_official_sends_directly_and_returns_none(platform_name, image_file: Path):
    """官方通道：必须自己 send，且不返回结果（返回结果会被插 At 段）。

    图文**分两条链分别发送**（框架自己的 RespondStage 也是逐组件发），
    所以这里断言两次 send：先文本、后图片。
    """
    event = _event(platform_name=platform_name)
    recorder = _install_sender(event)

    result = _run(deliver(event, text="官方通道也吃红烧肉", image_path=str(image_file)))

    assert result is None
    assert len(recorder.chains) == 2, [c.chain for c in recorder.chains]
    assert [type(comp).__name__ for comp in recorder.chains[0].chain] == ["Plain"]
    assert [type(comp).__name__ for comp in recorder.chains[1].chain] == ["Image"]
    # stop_event() 会塞一个 STOP 标记结果，但链是空的 —— RespondStage 见到空链
    # 直接 return，所以官方通道不会因「返回结果」被二次发送/插 At 段。
    stopped = event.get_result()
    assert stopped is not None
    assert stopped.chain == []
    assert event._has_send_oper is True
    assert event.is_stopped() is True
    assert event.call_llm is True


def test_deliver_official_text_only_chain(image_file: Path):
    event = _event(platform_name="qq_official")
    recorder = _install_sender(event)

    assert _run(deliver(event, text="只有文字", image_path=None)) is None
    assert len(recorder.chains) == 1
    assert [type(comp).__name__ for comp in recorder.chains[0].chain] == ["Plain"]


def test_deliver_official_send_failure_is_logged_and_text_kept(monkeypatch):
    """官方接口失败：留痕但不抛，也不产生返回结果（避免重复发）。"""
    import src.platform_compat as compat

    warnings: list[str] = []

    class _Log:
        def debug(self, msg, *args, **kwargs):
            return None

        def warning(self, msg, *args, **kwargs):
            warnings.append(msg % args if args else msg)

        def error(self, msg, *args, **kwargs):
            warnings.append(msg % args if args else msg)

    monkeypatch.setattr(compat, "logger", _Log())

    event = _event(platform_name="qq_official")
    recorder = _install_sender(event)
    recorder.error = RuntimeError("官方接口 500")

    assert _run(deliver(event, text="失败也要留痕")) is None
    assert recorder.chains, "至少尝试发过一次"
    assert any("官方通道发送文本失败" in msg for msg in warnings), warnings


def test_deliver_official_empty_content_does_not_send(monkeypatch):
    """空内容不发空消息，但事件仍要停住（不能落到 LLM）。"""
    import src.platform_compat as compat

    warnings: list[str] = []

    class _Log:
        def debug(self, msg, *args, **kwargs):
            return None

        def warning(self, msg, *args, **kwargs):
            warnings.append(msg % args if args else msg)

        def error(self, msg, *args, **kwargs):
            warnings.append(msg % args if args else msg)

    monkeypatch.setattr(compat, "logger", _Log())

    event = _event(platform_name="qq_official")
    recorder = _install_sender(event)

    assert _run(deliver(event, text="", image_path=None)) is None
    assert recorder.chains == []
    assert event.is_stopped() is True
    assert any("待发内容为空" in msg for msg in warnings), warnings


# ---- S1 回归：图片文件不存在时，文本必须照常送达（旧代码在这里会全丢）


def test_official_missing_image_file_still_delivers_text(tmp_path: Path):
    """**S1 的核心回归用例**：真实 Image 组件 + 真实不存在的路径。

    旧代码把 ``/tmp/不存在.jpg`` 直接塞进链里（``Image.fromFileSystem`` 不校验
    存在），官方 send 到适配器读文件时抛 FileNotFoundError，被 except 吞掉，
    文本和图片一起丢——用户零响应。新代码在组链前就判 ``is_file()``，
    所以只有文本入链，且 send 不抛。
    """
    missing = tmp_path / "根本不存在.jpg"
    assert not missing.exists()

    event = _event(platform_name="qq_official")
    recorder = _install_sender(event)

    result = _run(deliver(event, text="晚餐吃烧鹅吧", image_path=str(missing)))

    assert result is None
    assert len(recorder.chains) == 1, "图片不存在时只该发一条纯文本链"
    kinds = [type(comp).__name__ for comp in recorder.chains[0].chain]
    assert kinds == ["Plain"], f"不该出现指向不存在文件的 Image，实际：{kinds}"
    assert recorder.chains[0].chain[0].text == "晚餐吃烧鹅吧"
    assert recorder.text == "晚餐吃烧鹅吧"
    assert event._has_send_oper is True
    assert event.is_stopped() is True


def test_official_image_send_failure_keeps_text(tmp_path: Path):
    """官方逐组件发送：文本成功 + 图片失败 → 文本已经送达。"""
    image = tmp_path / "good.jpg"
    image.write_bytes(b"\xff\xd8\xff\xe0fakejpeg")

    event = _event(platform_name="qq_official")
    recorder = _install_sender(event)

    calls: list[list[str]] = []

    async def _send(chain: MessageChain) -> None:
        kinds = [type(comp).__name__ for comp in chain.chain]
        calls.append(kinds)
        event._has_send_oper = True
        if "Image" in kinds:
            raise FileNotFoundError("适配器读不到这张图")

    event.send = _send  # type: ignore[method-assign]

    assert _run(deliver(event, text="文本必须先到", image_path=str(image))) is None

    assert calls == [["Plain"], ["Image"]], "必须先发文本、再试着发图片"
    assert recorder.chains == []
    assert event.is_stopped() is True


def test_official_both_segments_failing_is_logged_as_error(monkeypatch, tmp_path: Path):
    """两段都失败 → 必须有一条 error 级日志说清「全丢」，不能静默。"""
    import src.platform_compat as compat

    errors: list[str] = []
    warnings: list[str] = []

    class _Log:
        def debug(self, msg, *args, **kwargs):
            return None

        def warning(self, msg, *args, **kwargs):
            warnings.append(msg % args if args else msg)

        def error(self, msg, *args, **kwargs):
            errors.append(msg % args if args else msg)

    monkeypatch.setattr(compat, "logger", _Log())

    async def _boom(chain):
        raise RuntimeError("官方通道全挂")

    event = _event(platform_name="qq_official")
    event.send = _boom  # type: ignore[method-assign]

    real_image = tmp_path / "good.jpg"
    real_image.write_bytes(b"fake")

    assert _run(deliver(event, text="两段都失败", image_path=str(real_image))) is None
    assert any("文本与图片都没发出去" in msg for msg in errors), errors


# --------------------------------------------------------------- OneBot 通道


def test_deliver_onebot_returns_result_and_never_sends(image_file: Path):
    """OneBot：绝不能自己 send，必须把结果交回 handler 去 yield。"""
    event = _event(platform_name="aiocqhttp")
    recorder = _install_sender(event)

    result = _run(deliver(event, text="OneBot 吃红烧肉", image_path=str(image_file)))

    assert result is not None
    assert recorder.chains == [], "非官方通道不该自己发送"
    assert event._has_send_oper is False
    assert event.call_llm is True
    # 关键：不能停事件，否则调度器 break，RespondStage 永远拿不到结果
    assert event.is_stopped() is False
    assert [type(comp).__name__ for comp in result.chain] == ["Plain", "Image"]
    assert result.chain[0].text == "OneBot 吃红烧肉"
    image_comp = result.chain[1]
    assert isinstance(image_comp, Image)


def test_deliver_onebot_text_only_result():
    event = _event(platform_name="aiocqhttp")
    recorder = _install_sender(event)

    result = _run(deliver(event, text="没有配图", image_path=None))

    assert result is not None
    assert [type(comp).__name__ for comp in result.chain] == ["Plain"]
    assert recorder.chains == []


def test_deliver_onebot_degrades_to_text_when_image_component_fails(monkeypatch):
    """图片组件构造抛错时，OneBot 路径降级成纯文本（不能整条消息发不出去）。"""
    import src.platform_compat as compat

    def _boom(path, **kwargs):
        raise OSError(f"无法读取图片：{path}")

    monkeypatch.setattr(compat.Image, "fromFileSystem", staticmethod(_boom))

    event = _event(platform_name="aiocqhttp")
    _install_sender(event)

    result = _run(deliver(event, text="图没了但菜名在", image_path="/nowhere/x.jpg"))

    assert result is not None
    assert [type(comp).__name__ for comp in result.chain] == ["Plain"]
    assert result.chain[0].text == "图没了但菜名在"


# --------------------------------------------------------------- 未知通道


def test_deliver_unknown_platform_falls_back_to_onebot_path():
    """未知平台按非官方处理（返回结果），并留 debug 痕迹。"""
    event = _event(platform_name="telegram")
    recorder = _install_sender(event)

    result = _run(deliver(event, text="未知平台", image_path=None))

    assert result is not None
    assert recorder.chains == []
    assert event.is_stopped() is False


def test_deliver_handles_missing_platform_name_gracefully(monkeypatch):
    """事件对象取不到平台名时按非官方处理，且必须留痕。"""
    import src.platform_compat as compat

    warnings: list[str] = []

    class _Log:
        def debug(self, msg, *args, **kwargs):
            return None

        def warning(self, msg, *args, **kwargs):
            warnings.append(msg % args if args else msg)

        def error(self, msg, *args, **kwargs):
            warnings.append(msg % args if args else msg)

    monkeypatch.setattr(compat, "logger", _Log())

    event = _event(platform_name="aiocqhttp")

    def _boom():
        raise RuntimeError("没有平台元数据")

    event.get_platform_name = _boom  # type: ignore[method-assign]
    recorder = _install_sender(event)

    result = _run(deliver(event, text="兜底", image_path=None))

    assert result is not None
    assert recorder.chains == []
    assert any("读取平台名失败" in msg for msg in warnings), warnings


# --------------------------------------------------------------- build_result


def test_build_result_uses_real_event_helpers(image_file: Path):
    event = _event(platform_name="aiocqhttp")
    result = build_result(event, text="文本", image_path=str(image_file))
    assert isinstance(result.chain[0], Plain)
    assert isinstance(result.chain[1], Image)


def test_build_result_without_text_yields_empty_plain_then_image(image_file: Path):
    """只有图片时的真实形状：``plain_result("")`` 会带一个空 Plain。

    这里如实记录框架行为而不是断言「不该出现空 Plain」——空 Plain 在真实
    RespondStage 里只是不发文字，不影响图片；真实用例见下面的纯图片用例。
    """
    event = _event(platform_name="aiocqhttp")
    result = build_result(event, text="", image_path=str(image_file))
    assert [type(comp).__name__ for comp in result.chain] == ["Plain", "Image"]
    assert result.chain[0].text == ""


# ---- S1 补充：图片通道与「只有一张坏图」的边界


def test_official_text_with_only_a_broken_image_is_logged(tmp_path: Path, monkeypatch):
    """只有一张发不出去的图、又没有文本 → 必须留痕，不能静默零响应。"""
    import src.platform_compat as compat

    warnings: list[str] = []

    class _Log:
        def debug(self, msg, *args, **kwargs):
            return None

        def warning(self, msg, *args, **kwargs):
            warnings.append(msg % args if args else msg)

        def error(self, msg, *args, **kwargs):
            warnings.append(msg % args if args else msg)

    monkeypatch.setattr(compat, "logger", _Log())

    missing = tmp_path / "根本没有.jpg"
    event = _event(platform_name="qq_official")
    recorder = _install_sender(event)

    assert _run(deliver(event, text="", image_path=str(missing))) is None

    assert recorder.chains == []
    assert event.is_stopped() is True
    assert any("没有可发内容" in w or "发不出去" in w or "不存在" in w for w in warnings), warnings


def test_onebot_missing_image_keeps_text_in_result(tmp_path: Path):
    """非官方：坏图不进 result.chain，文本仍在（RespondStage 才不会连文本一起丢）。"""
    missing = tmp_path / "根本没有.jpg"
    event = _event(platform_name="aiocqhttp")
    _install_sender(event)

    result = _run(deliver(event, text="宫保鸡丁", image_path=str(missing)))

    assert result is not None
    assert [type(comp).__name__ for comp in result.chain] == ["Plain"]
    assert result.chain[0].text == "宫保鸡丁"
    assert event.is_stopped() is False, "非官方路径不能停事件，否则 RespondStage 不跑"


# --------------------------------------------------------------- 日志截断层
#
# 第二轮复审建议 2：``_readable_image`` / ``_send_official`` 里的日志把用户可控
# 路径**整条**打进去（实测 300 字符路径 → 316 字符日志行，且原串完整出现）。
# 同类处理在 gallery.py:61-65（截 80 + 共 N 字符）与 dishbook 的 name[:80]
# 已有先例，平台层现在也有自己的一份（``truncate_for_log``）。

#: 复现用的超长路径长度（复审给的就是 300 字符这一档）
LONG_PATH_LEN = 300

#: 单段文件名的安全上限（Linux NAME_MAX=255；超了 ``is_file()`` 直接抛
#: ``OSError: File name too long``，路径就落不到「文件不存在」那条分支上）
_SEGMENT_MAX = 200


def _long_path(length: int = LONG_PATH_LEN, tail: str = ".jpg") -> str:
    """造一个正好 ``length`` 字符、且**每段文件名都不超 255**的路径。

    路径被切成 ``/tmp/<seg>/<seg>/...``；``tail`` 是最后一段的后缀
    （要测「格式非法」就传 ``.txt``）。每段都远小于 NAME_MAX，这样
    ``Path.is_file()`` 能正常返回 False，走到目标日志分支而不是抛 OSError。
    """
    prefix = "/tmp/"
    assert length >= len(prefix) + len(tail) + 1, length
    # 渲染后每段之间多一个 "/"：n 段 = 内容字符 + (n-1) 个分隔符。
    # 先按「/tmp/a/a/.../tail」二分出最少的段数，再补齐最后一段。
    n_segments = 1
    while True:
        content = length - len(prefix) - len(tail) - (n_segments - 1)
        if content <= n_segments * _SEGMENT_MAX and content >= n_segments:
            break
        n_segments += 1
    sizes = [content // n_segments] * n_segments
    sizes[-1] += content - sum(sizes)
    assert sum(sizes) == content
    assert all(1 <= size <= _SEGMENT_MAX for size in sizes), sizes
    path = prefix + "/".join("a" * size for size in sizes) + tail
    assert len(path) == length, (len(path), length)
    return path


class _LogCapture:
    """把 logger 的各级别都收成「最终渲染好的一行」，供长度/内容断言。

    与其它用例里的 ``_Log`` 不同，这里**记录格式化后**的完整行：截断层要防的
    正是「整行太长」「原串整条出现」，所以必须看渲染结果而不是模板。
    """

    def __init__(self) -> None:
        self.lines: list[str] = []

    def _record(self, level: str, msg, *args, **kwargs) -> None:
        text = msg % args if args else msg
        self.lines.append(f"[{level}] {text}")

    def debug(self, msg, *args, **kwargs) -> None:
        self._record("debug", msg, *args, **kwargs)

    def info(self, msg, *args, **kwargs) -> None:
        self._record("info", msg, *args, **kwargs)

    def warning(self, msg, *args, **kwargs) -> None:
        self._record("warning", msg, *args, **kwargs)

    def error(self, msg, *args, **kwargs) -> None:
        self._record("error", msg, *args, **kwargs)

    def critical(self, msg, *args, **kwargs) -> None:
        self._record("critical", msg, *args, **kwargs)


@pytest.fixture
def log_capture(monkeypatch) -> _LogCapture:
    """替换 ``platform_compat.logger``，抓所有级别的成品日志行。"""
    import src.platform_compat as compat

    capture = _LogCapture()
    monkeypatch.setattr(compat, "logger", capture)
    return capture


def test_truncate_for_log_keeps_short_values_untouched():
    """短值原样返回——截断层不能把正常日志也改形。"""
    for value in ("", "a.jpg", "/tmp/红烧肉.png", "x" * LOG_FIELD_LIMIT):
        assert truncate_for_log(value) == value, value


def test_truncate_for_log_reports_original_length():
    """超长值截到 80 并带「共 N 字符」，N 是**原始**长度。"""
    long_path = _long_path(300)
    shown = truncate_for_log(long_path)

    assert shown.startswith(long_path[:LOG_FIELD_LIMIT])
    assert "共 300 字符" in shown
    assert len(shown) < 200
    # 非字符串输入走 str() 后同一套规则（路径对象、None 都不能炸）
    assert truncate_for_log(Path(long_path)).startswith(long_path[:LOG_FIELD_LIMIT])
    assert "共 300 字符" in truncate_for_log(Path(long_path))
    assert truncate_for_log(None) == "None"


def test_missing_image_log_is_truncated_and_mentions_length(log_capture: _LogCapture):
    """① 300 字符路径 → 日志行 < 200 且含「共 300 字符」。"""
    long_path = _long_path(LONG_PATH_LEN)
    assert len(long_path) == 300

    chain = build_chain("文本照发", long_path)
    assert [type(comp).__name__ for comp in chain.chain] == ["Plain"]

    assert log_capture.lines, "不存在路径必须留痕"
    line = log_capture.lines[0]
    assert "图片文件不存在" in line, line
    assert "共 300 字符" in line, line
    assert len(line) < 200, f"日志行 {len(line)} 字符，超长：{line}"


def test_missing_image_log_never_contains_the_whole_long_path(log_capture: _LogCapture):
    """② 锁死：日志里不得出现完整 300 字符连续串。"""
    long_path = _long_path(LONG_PATH_LEN)

    build_chain("文本照发", long_path)

    assert log_capture.lines
    for line in log_capture.lines:
        assert long_path not in line, f"完整 300 字符路径漏进日志：{line}"
        # 连超过截断边界（80）的连续片段都不该出现
        assert "a" * (LOG_FIELD_LIMIT + 1) not in line, line


def _long_existing_file(tmp_path: Path, tail: str, total: int = LONG_PATH_LEN) -> str:
    """在 tmp_path 下造一个**真实存在**、总长 ``total`` 的路径。

    「格式不对」「组件组装失败」两条分支都在 ``is_file()`` 之后，
    所以必须让文件真的存在，否则永远只会命中「文件不存在」。
    """
    # tmp_path + "/" + <dir> + "/" + <name> == total
    fixed = len(str(tmp_path)) + 1 + 1 + len(tail)
    name_len = total - fixed
    assert name_len > 100, (fixed, total)
    # 拆成两段名字，避开 NAME_MAX=255
    split = min(100, name_len // 2)
    directory = tmp_path / ("d" * (name_len - split))
    directory.mkdir()
    target = directory / ("f" * split + tail)
    target.write_bytes(b"fake")
    path = str(target)
    assert len(path) == total, (len(path), total)
    return path


@pytest.mark.parametrize(
    ("tail", "needle"),
    [
        (".txt", "不是受支持的图片格式"),
        (".jpg", "图片组件组装失败"),
    ],
)
def test_other_image_log_sites_are_truncated(
    tail, needle, log_capture: _LogCapture, monkeypatch, tmp_path: Path
):
    """③ 同一函数里另外两处 logger 也要截断（不止「文件不存在」那一条）。"""
    import src.platform_compat as compat

    long_path = _long_existing_file(tmp_path, tail)
    assert len(long_path) == LONG_PATH_LEN

    if tail == ".jpg":
        # 走兜底分支：文件校验都过、组件构造抛错。
        # 异常消息里**原样回显整条路径**——这是最容易把日志行撑爆的真实形态
        # （实测 ``File name too long`` 就是这么干的）。
        def _boom(path, **kwargs):
            raise OSError(f"无法读取图片：{path}")

        monkeypatch.setattr(compat.Image, "fromFileSystem", staticmethod(_boom))

    build_chain("文本照发", long_path)

    hit = [line for line in log_capture.lines if needle in line]
    assert hit, log_capture.lines
    assert "共 300 字符" in hit[0], hit[0]
    assert len(hit[0]) < 200, f"日志行 {len(hit[0])} 字符：{hit[0]}"
    assert long_path not in hit[0], "完整长串漏进日志"


def test_official_send_failure_log_truncates_long_path(log_capture: _LogCapture, tmp_path: Path):
    """``_send_official`` 的失败日志同样走截断层（那里以前用 %s 直出 image_path）。"""
    long_dir = tmp_path / ("b" * 120)
    long_dir.mkdir()
    long_image = long_dir / ("c" * 120 + ".jpg")
    long_image.write_bytes(b"fake")
    long_path = str(long_image)
    assert len(long_path) > 240, len(long_path)

    async def _boom(chain):
        raise RuntimeError("官方通道全挂")

    event = _event(platform_name="qq_official")
    event.send = _boom  # type: ignore[method-assign]

    assert _run(deliver(event, text="两段都失败", image_path=long_path)) is None

    image_lines = [line for line in log_capture.lines if "发送图片失败" in line]
    assert image_lines, log_capture.lines
    assert long_path not in image_lines[0], "完整长路径漏进日志"
    assert "c" * (LOG_FIELD_LIMIT + 1) not in image_lines[0]
    assert len(image_lines[0]) < 200, f"日志行 {len(image_lines[0])} 字符"


def test_truncation_keeps_repr_semantics_for_control_characters(log_capture: _LogCapture):
    """保留 ``%r``：控制字符（换行/ANSI）必须以转义形式出现，不能注入日志行。

    截断只压长度，转义仍交给 ``repr``：真正的换行不会出现在日志里，用户也
    无法靠 ``\\x1b[2J`` 之类把日志刷屏。
    """
    evil_path = "/tmp/" + "x" * 60 + "\n\x1b[31mINJECTED\x1b[0m" + ".jpg"

    build_chain("文本照发", evil_path)

    assert log_capture.lines, "不存在路径必须留痕"
    line = log_capture.lines[0]
    # repr 把真换行转成字面 \n：整行里不能再有真实换行符
    assert "\n" not in line, f"日志行被注入真换行：{line!r}"
    assert "\x1b" not in line, f"日志行被注入 ANSI 转义：{line!r}"
    assert "\\n" in line, line
    assert len(line) < 200, len(line)


def test_official_empty_text_and_failed_image_does_not_claim_text_sent(caplog):
    """官方通道「没有文本、图又发失败」时，日志不能说「文本已发送」。

    audit-deliver2 一般 2 实测：``deliver(event, text="", image_path=坏图)`` 且
    ``send`` 抛 500 时，日志写着「图片未能送达，文本已发送」，实际文本为空、
    一个字节都没尝试发。运维靠这条日志判断用户看到了什么，谎报会让人误判。
    """
    import logging

    event = _event(platform_name="qq_official")

    async def _boom(*args, **kwargs):
        raise RuntimeError("官方接口 500")

    async def _sender(self, *a, **kw):
        return await _boom()

    event.send = _sender.__get__(event, type(event))

    # 用一个真实存在、可读的图片路径，让流程走到「构造 Image 成功 → 发送失败」
    with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as handle:
        handle.write(b"\xff\xd8\xff\xe0fake-jpeg-payload")
        image_path = handle.name
    try:
        with caplog.at_level(logging.DEBUG):
            _run(deliver(event, text="", image_path=image_path))
    finally:
        os.unlink(image_path)

    text = caplog.text
    assert "文本已发送" not in text, (
        f"文本为空却谎报「文本已发送」，用户实际零响应。日志：\n{text}"
    )
    assert "零响应" in text or "没有文本可兜底" in text, (
        f"没有把「零响应」告诉运维。日志：\n{text}"
    )
