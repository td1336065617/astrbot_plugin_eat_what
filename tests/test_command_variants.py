"""方言 / 短语 / 多关键词：变体匹配的闸门与解析必须一致。

注：这里的闸门检查一律用 ``re.search`` —— 宿主 ``RegexFilter`` 用的就是
``self.regex.search(event.get_message_str().strip())``，不是 fullmatch。用 fullmatch
测不出「去掉 ^ 锚点」这类回归（实测变异时确实漏掉了）。

边界约定（和原有指令契约一致）：**整句**匹配。只改前缀/后缀的语气词能容忍，
但夹在句子里的「我想吃点什么」「吃点什么吧好不好」依旧不响应。
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import pytest

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PLUGIN_ROOT))

from src.commands import (  # noqa: E402
    COMMAND_DISH,
    COMMAND_IMAGE,
    COMMAND_PATTERN,
    PERIOD_WORDS,
    parse_command,
    recognizes,
)


@pytest.mark.parametrize(
    "raw,meal",
    [
        # 短语 / 多关键词
        ("吃啥", None),
        ("吃什么", None),
        ("吃点啥", None),
        ("吃点儿啥", None),
        ("吃点什么呢", None),
        ("吃啥呢", None),
        ("吃啥好", None),
        ("吃什么好", None),
        ("今天吃什么", None),
        ("今天吃啥", None),
        ("现在吃啥", None),
        # 时段 + 口语
        ("中午吃啥", "lunch"),
        ("午饭吃啥", "lunch"),
        ("午饭吃什么", "lunch"),
        ("中午吃什么", "lunch"),
        ("早饭吃啥", "breakfast"),
        ("早上吃啥", "breakfast"),
        ("早餐吃啥", "breakfast"),
        ("晚上吃啥", "dinner"),
        ("晚饭吃啥", "dinner"),
        ("晚上吃什么", "dinner"),
        ("夜宵吃啥", "latenight"),
        ("宵夜吃啥", "latenight"),
        ("半夜吃啥", "latenight"),
        ("深夜吃啥", "latenight"),
        # 方言：粤语（食/乜嘢/咩）、川渝（啥子）、闽湘（呷/么子）、陕西（咥）、东北（整）
        ("食乜嘢", None),
        ("食乜野", None),
        ("食咩", None),
        ("食咩嘢", None),
        ("食乜嘢啊", None),
        ("吃啥子", None),
        ("吃啥子嘛", None),
        ("吃啥子呢", None),
        ("呷么子", None),
        ("咥啥", None),
        ("整点啥", None),
        ("整点儿啥", None),
        ("午餐食乜嘢", "lunch"),
        ("宵夜食乜嘢", "latenight"),
    ],
)
def test_variants_parse_to_dish(raw, meal):
    parsed = parse_command(raw)
    assert parsed is not None, raw
    assert parsed.kind == COMMAND_DISH
    assert parsed.meal == meal, raw


@pytest.mark.parametrize(
    "raw",
    [
        "吃啥", "吃点什么呢", "今天吃什么", "中午吃啥", "食乜嘢", "吃啥子嘛",
        "整点啥", "咥啥", "呷么子", "宵夜吃啥", "/吃啥", "／中午吃啥", "吃啥？",
        " 吃啥 ", "\u3000吃啥",
    ],
)
def test_variants_pass_the_gate_too(raw):
    """必须**双门同时放行**：只改 parse_command 没用，@filter.regex 会先拦掉。"""
    assert re.search(COMMAND_PATTERN, raw) is not None, raw
    assert recognizes(raw) is True


@pytest.mark.parametrize(
    "raw",
    [
        "我想吃点什么",
        "吃点什么吧好不好",
        "吃饭",
        "食物",
        "图片",
        "菜单",
        "//吃点什么",
        "//吃啥",
        "吃饭了吗",
        "吃了",
        "吃了吗",
        "我饿了",
        "中午吃饭",
        "吃什么 随便",
        "吃啥呢 不知道",
        "随便吃点啥",
        "",
        "   ",
    ],
)
def test_sentence_context_still_silent(raw):
    assert parse_command(raw) is None, raw
    assert recognizes(raw) is False
    assert re.search(COMMAND_PATTERN, raw) is None, raw


@pytest.mark.parametrize(
    "raw", ["来张食物图", "来一张食物图", "发张食物图", "随机食物图", "看食物图"]
)
def test_image_variants_are_image_commands(raw):
    parsed = parse_command(raw)
    assert parsed is not None and parsed.kind == COMMAND_IMAGE, raw
    assert re.search(COMMAND_PATTERN, raw) is not None, raw


def test_period_words_cover_all_four_meals():
    """时段词表必须四个时段都有词；否则那个时段的方言说不出来。"""
    values = set(PERIOD_WORDS.values())
    assert {"breakfast", "lunch", "dinner", "latenight"} <= values
    assert None in values  # 「今天/现在」这类不限定时段的前缀


@pytest.mark.parametrize("raw", ["吃么", "吃么？", "食么", "食么？"])
def test_single_mo_is_not_a_question_word(raw):
    """「吃么」＝「吃吗」是非问，不是问吃什么——单字 么 已从疑问词里删掉。

    审计实测：parse_command("吃么？") 曾返回 dish，handler 会回菜名。
    保留 么子（湘语「吃么子」）。
    """
    assert re.search(COMMAND_PATTERN, raw) is None
    assert parse_command(raw) is None


def test_dialect_mozi_still_works():
    parsed = parse_command("吃么子")
    assert parsed is not None and parsed.kind == COMMAND_DISH


@pytest.mark.parametrize("raw", ["。吃啥", "。吃点什么", "？吃啥", "，吃啥", "!吃啥"])
def test_gate_and_parser_agree_on_leading_punctuation(raw):
    """前导标点：闸门与解析必须一致（不能一个放一个不放，那会是静默无响应）。"""
    gate = re.search(COMMAND_PATTERN, raw.strip()) is not None
    parsed = parse_command(raw) is not None
    assert gate == parsed, (raw, gate, parsed)


def test_long_leading_whitespace_does_not_backtrack():
    """前导空白曾是两颗歧义星号 → 10KB 空格 4.5 秒；现在必须毫秒级。"""
    import time

    text = " " * 8192 + "x"
    t0 = time.perf_counter()
    re.search(COMMAND_PATTERN, text)  # 不经 strip：这条要测的是正则本身不会回溯
    elapsed = time.perf_counter() - t0
    assert elapsed < 0.5, f"长空白消息耗时 {elapsed:.2f}s，疑似回溯退化"
