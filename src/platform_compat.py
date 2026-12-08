"""QQ 双通道兼容层。

只处理本插件真正需要的平台差异：

- **通道判定**：官方族（``qq_official`` / ``qq_official_webhook``）与
  OneBot v11（``aiocqhttp``）。未知平台按「非官方」处理但会留痕。
- **两条发送路径**（来源于真实事故：1.5.2 版菜单插件在官方通道发不出图）：
  官方通道必须 ``await event.send(...)`` 自己发——返回结果会被
  ``ResultDecorateStage`` 在前面插 ``At``、官方适配器处理不了；
  非官方通道则把结果交回管道（``yield event.image_result(...)``）。

管道事实（已核对源码）：非官方路径必须由 handler **yield** 出结果，
``RespondStage`` 才会在挂起点把它发出去；只 ``set_result`` 不会发。
官方路径 ``send()`` 会把 ``_has_send_oper`` 置真，自动压掉默认 LLM。

**图片路径必须自己校验**：``Image.fromFileSystem()`` 只做
``Path(path).resolve(strict=False)`` 再 ``as_uri()``，**完全不检查文件是否存在**
（实测 ``/tmp/不存在.jpg``、``/etc/passwd``、``/nonexistent/a/b/c.jpg`` 都能构造成功）。
真正的读取发生在适配器发消息时，那时抛的 ``FileNotFoundError`` 会把**整条消息链**
（包括本该送达的文本）一起带走。所以本模块在把路径塞进组件前先
``Path(path).is_file()``，不存在就只发文本。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, List, Optional

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, MessageChain, MessageEventResult
from astrbot.api.message_components import Image, Plain

try:  # 允许的图片后缀以图库为准，避免两处各写一份
    from .gallery import IMAGE_SUFFIXES
except ImportError:  # pragma: no cover - 兼容以模块方式直接导入
    logger.debug("包内相对导入不可用，退回到顶层模块导入（gallery）")
    from gallery import IMAGE_SUFFIXES

#: 官方族平台名（raw 为 botpy 消息对象，``send`` 走官方 HTTP 接口）
OFFICIAL_PLATFORMS = frozenset({"qq_official", "qq_official_webhook"})

#: 非官方族平台名（OneBot v11，raw 为 aiocqhttp Event）
ONEBOT_PLATFORMS = frozenset({"aiocqhttp"})

CHANNEL_OFFICIAL = "official"
CHANNEL_ONEBOT = "onebot"
CHANNEL_UNKNOWN = "unknown"


def resolve_channel(platform_name: Any) -> str:
    """按平台适配器名解析通道，返回 ``official`` / ``onebot`` / ``unknown``。"""
    name = str(platform_name or "").strip()
    if name in OFFICIAL_PLATFORMS:
        return CHANNEL_OFFICIAL
    if name in ONEBOT_PLATFORMS:
        return CHANNEL_ONEBOT
    return CHANNEL_UNKNOWN


def is_official_channel(platform_name: Any) -> bool:
    """是否官方族通道（这类通道不能返回结果，只能自己发）。"""
    return resolve_channel(platform_name) == CHANNEL_OFFICIAL


#: 日志里最多展示多少个字符（用户可控路径/文件名可能长达数百字符，
#: 整条打进去会把日志冲成噪音，也会把控制字符原样带进日志行）
LOG_FIELD_LIMIT = 80

#: 异常文本的展示上限：异常里常常回显整条路径（实测 ``File name too long``
#: 会把 300+ 字符路径带进来），和路径字段同时打满会把日志行顶到 200 字符以上。
#: 实测这一对上限（80 / 40）让本模块最长的模板
#: 「文本与图片都没发出去……text=%r image=%r」落在 192 字符。
LOG_EXC_LIMIT = 40

#: 截断后追加的说明里要用到的「共 N 字符」后缀（与 gallery/dishbook 同款措辞）
_LOG_TRUNCATED_TEMPLATE = "...(共 {total} 字符)"


def truncate_for_log(value: Any, limit: int = LOG_FIELD_LIMIT) -> str:
    """把用户可控的路径/文件名压到 ``limit`` 字符内，并注明原始长度。

    与 :mod:`src.gallery` / :mod:`src.dishbook` 的处理保持一致（那儿是
    ``name[:80] + "...(共 N 字符)"``），但本模块内部只此一份实现，平台层的
    所有日志都走这里，避免同一类问题三处各写一套。

    **只给 ``%s`` 用**：调用方想保留 ``%r`` 语义时，应写成
    ``logger.warning("... %r", truncate_for_log(x))`` —— 先把字符串截短，
    再由 repr 统一转义控制字符（换行、ANSI 序列都会被 ``\\n`` / ``\\x1b``
    这样的可见形式取代），既截了长度又不会让控制字符污染日志行。

    非字符串输入（``None``、路径对象等）先 ``str()`` 再按同一规则处理；
    截断只作用于展示，绝不影响真正传给 ``Image.fromFileSystem`` 的路径。
    """
    text = value if isinstance(value, str) else str(value)
    if len(text) <= limit:
        return text
    return text[:limit] + _LOG_TRUNCATED_TEMPLATE.format(total=len(text))


def truncate_exc(exc: Any) -> str:
    """异常文本同样截断：异常消息里常回显整条用户路径（会二次撑爆日志行）。"""
    return truncate_for_log(exc, LOG_EXC_LIMIT)


def _readable_image(path: str) -> Optional[Image]:
    """把路径变成图片组件；**不存在/不可读就返回 None 并留痕**。

    ``Image.fromFileSystem`` 不校验文件存在（只 resolve 一次），必须在调用前
    自己判。否则坏路径会一路活到适配器，那边读文件失败会把整条链（含文本）丢掉。
    """
    clean = str(path or "").strip()
    if not clean:
        return None
    try:
        target = Path(clean)
        if not target.is_file():
            logger.warning("图片文件不存在（%r），本次只发文本", truncate_for_log(clean))
            return None
        if target.suffix.lower() not in IMAGE_SUFFIXES:
            logger.warning("不是受支持的图片格式（%r），本次只发文本", truncate_for_log(clean))
            return None
        if not os.access(target, os.R_OK):
            logger.warning("图片文件不可读（%r），本次只发文本", truncate_for_log(clean))
            return None
        return Image.fromFileSystem(clean)
    except Exception as exc:  # noqa: BLE001 - 组装失败必须留痕，且不能连带丢文本
        logger.warning(
            "图片组件组装失败（%r），本次只发文本：%s",
            truncate_for_log(clean),
            truncate_exc(exc),
        )
        return None


def build_chain(text: str = "", image_path: Optional[str] = None) -> MessageChain:
    """按需拼一条消息链：先文本后图片，空内容不入链。

    - 文本去首尾空白后为空则跳过；
    - 图片路径为空 / 文件不存在 / 不可读 → 跳过图片，**文本照常入链**。
    """
    components: List[Any] = []
    clean_text = str(text or "").strip()
    if clean_text:
        components.append(Plain(clean_text))
    image = _readable_image(image_path) if image_path else None
    if image is not None:
        components.append(image)
    return MessageChain(components)


def suppress_llm(event: AstrMessageEvent) -> None:
    """压掉 AstrBot 默认 LLM 链路；替身对象缺该方法时只记 debug。"""
    try:
        event.should_call_llm(True)
    except AttributeError:
        logger.debug("事件对象没有 should_call_llm，跳过 LLM 抑制")


def stay_silent(event: AstrMessageEvent) -> None:
    """本插件有意不回复时调用：只压掉 LLM，**不停事件**。

    这里曾经调用 ``event.stop_event()``，那是错的：框架
    ``pipeline/process_stage/method/star_request.py`` 是
    ``for handler in activated_handlers: if event.is_stopped(): break``——
    停事件会让**同一事件上后续插件的 handler 一次都不执行**（audit-deliver2 一般 1
    实测 ``is_stopped()=True``）。而压 LLM 本来就不需要停事件：
    ``ProcessStage`` 的 LLM 闸门只要求 ``not event.call_llm``，
    ``suppress_llm()`` 已经置上了；本插件「不回复」的语义是「我不发结果」，
    不是「这条事件归我独占」。
    """
    suppress_llm(event)


def build_result(
    event: AstrMessageEvent,
    text: str = "",
    image_path: Optional[str] = None,
) -> MessageEventResult:
    """非官方通道要 yield 出去的结果：有图给图文，无图给纯文本。

    图片文件不存在/不可读时只返回文本——不能把一个指向不存在文件的 ``Image``
    交给 ``RespondStage``，那边读文件失败会连文本一起发不出去。
    """
    clean_text = str(text or "").strip()
    result = event.plain_result(clean_text)
    image = _readable_image(image_path) if image_path else None
    if image is not None:
        result.chain.append(image)
    return result


async def _send_official(
    event: AstrMessageEvent,
    text: str = "",
    image_path: Optional[str] = None,
) -> None:
    """官方通道发送：**逐组件分别发送**，一段失败不影响另一段。

    框架自己在 ``RespondStage`` 里也是这么做的（``respond/stage.py`` 的
    ``for comp in result.chain`` 逐段 try/except）：官方接口读文件失败会抛，
    如果图文组成一条链发，一张坏图就能把本该送达的菜名一起带走。

    顺序固定为「先文本、后图片」：即使图片彻底发不出去，用户也已经看到文字了。
    """
    sent_text = False
    sent_image = False
    image: Optional[Image] = None

    clean_text = str(text or "").strip()
    if clean_text:
        try:
            await event.send(MessageChain([Plain(clean_text)]))
            sent_text = True
        except Exception as exc:  # noqa: BLE001 - 文本失败也要继续尝试发图
            logger.error(
                "官方通道发送文本失败（%r）：%s",
                truncate_for_log(clean_text),
                truncate_exc(exc),
                exc_info=True,
            )

    image = _readable_image(image_path) if image_path else None
    if image is not None:
        try:
            await event.send(MessageChain([image]))
            sent_image = True
        except Exception as exc:  # noqa: BLE001 - 图片失败不能连带丢文本
            logger.error(
                "官方通道发送图片失败（%r）：%s",
                truncate_for_log(image_path),
                truncate_exc(exc),
                exc_info=True,
            )

    if not clean_text and image is None:
        if str(image_path or "").strip():
            logger.warning(
                "官方通道只有一张发不出去的图（%r），本次零响应：%s",
                truncate_for_log(image_path),
                "见上一条图片校验告警",
            )
        else:
            logger.warning("官方通道待发内容为空，跳过发送")
        return
    if clean_text and not sent_text and image is not None and not sent_image:
        logger.error(
            "官方通道文本与图片都没发出去（用户零响应）：text=%r image=%r",
            truncate_for_log(clean_text),
            truncate_for_log(image_path),
        )
    elif clean_text and not sent_text:
        logger.error(
            "官方通道文本发送失败，仅图片可能送达：text=%r",
            truncate_for_log(clean_text),
        )
    elif image is not None and not sent_image:
        if clean_text:
            logger.warning(
                "官方通道图片未能送达，文本已发送：%r",
                truncate_for_log(image_path),
            )
        else:
            # clean_text 为空时上面那句是假话：一个字节都没尝试发（audit-deliver2
            # 一般 2 实测日志写着「文本已发送」，实际文本为空、用户零响应）。
            logger.warning(
                "官方通道只有一张发不出去的图（%r），本次零响应：没有文本可兜底",
                truncate_for_log(image_path),
            )


async def deliver(
    event: AstrMessageEvent,
    text: str = "",
    image_path: Optional[str] = None,
) -> Optional[MessageEventResult]:
    """把一条消息送到用户手上。

    - 官方通道：``await event.send(...)`` 自行发送，返回 ``None``（handler 不用 yield）。
    - 非官方通道：返回待 yield 的结果对象，由 handler ``yield`` 出去。
    - 两条路径都会压掉默认 LLM 并停事件：本插件命中即接管，不再让模型续话。

    返回 ``None`` 表示「已经发过了」，调用方无需再 yield。
    """
    platform_name = ""
    try:
        platform_name = event.get_platform_name()
    except Exception as exc:  # noqa: BLE001 - 取不到平台名按非官方处理，留痕
        logger.warning("读取平台名失败，按非官方通道处理：%s", exc)

    channel = resolve_channel(platform_name)

    if channel == CHANNEL_OFFICIAL:
        suppress_llm(event)
        await _send_official(event, text, image_path)
        event.stop_event()
        return None

    if channel == CHANNEL_UNKNOWN:
        logger.debug(
            "未知平台 %r，按非官方通道返回结果",
            truncate_for_log(platform_name),
        )

    # 非官方通道：结果必须由 handler ``yield`` 出去，RespondStage 才会发送。
    # 这里**不能** stop_event()：调度器在挂起点看到 is_stopped() 会直接 break，
    # 后续 RespondStage 根本不会执行，图就永远发不出去。压 LLM 就够了。
    suppress_llm(event)
    return build_result(event, text, image_path)
