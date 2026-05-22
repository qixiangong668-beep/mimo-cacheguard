"""
缓存边界对齐器（Cache Aligner）
================================
核心算法：将请求上下文的 Token 长度强制对齐到 CACHE_BLOCK_SIZE 边界，
以此最大化大模型 Prompt Cache 的命中率。

原理：
  大模型的 KV Cache 以固定长度的 Token Block 为单位存储。
  当连续两次请求的前缀 Token 序列完全一致时，第二次请求可以
  跳过对这些 Token 的重复计算，直接复用缓存的 KV 状态。
  但缓存粒度通常是 block 对齐的（如 1024 Token 为一块），
  如果请求长度不是块大小的整数倍，尾部不足一个 block 的部分
  无法被缓存复用。本模块通过在 system prompt 末尾追加不可见
  padding，使总 Token 数严格对齐到 1024 的倍数。
"""
from __future__ import annotations

import os
import sys
from typing import Any

import tiktoken
from loguru import logger

_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from config.settings import CACHE_BLOCK_SIZE

# 编码器单例
_enc = tiktoken.get_encoding("cl100k_base")

# Padding 使用的字符：零宽空格 (U+200B)，对模型不可见，不改变语义
_PADDING_CHAR = "\u200B"
# 备选：如果需要更大填充效率，使用 HTML 注释风格的无害文本
_PADDING_COMMENT_TEMPLATE = "<!-- cache_pad:{} -->"


def count_tokens(text: str) -> int:
    """计算纯文本的 Token 数"""
    return len(_enc.encode(text))


def count_messages_tokens(messages: list[dict[str, Any]]) -> int:
    """
    计算完整 messages 列表的 Token 总数。
    包含每条消息的 role/separators 开销（每条约 4 token）。
    """
    tokens_per_message = 4
    total = 0
    for msg in messages:
        total += tokens_per_message
        for value in msg.values():
            if isinstance(value, str):
                total += len(_enc.encode(value))
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, dict) and "text" in item:
                        total += len(_enc.encode(item["text"]))
    return total


def compute_padding_needed(current_tokens: int, block_size: int | None = None) -> int:
    """
    计算需要追加多少 Token 才能对齐到 block_size 的倍数。

    参数:
        current_tokens: 当前总 Token 数
        block_size:     块大小，默认使用配置中的 CACHE_BLOCK_SIZE

    返回:
        需要追加的 Token 数。如果已经对齐则返回 0。
    """
    bs = block_size or CACHE_BLOCK_SIZE
    remainder = current_tokens % bs
    if remainder == 0:
        return 0
    return bs - remainder


def generate_padding_tokens(token_count: int) -> str:
    """
    生成指定 Token 数量的不可见 padding 文本。

    核心难点：tiktoken 对连续重复字符会压缩（如 \\t×100 = 6 tokens），
    因此必须使用**变长字符序列**阻止压缩，保证每字符 = 1 token。

    算法：
    1. 预计算一组"循环种子"字符串，每个种子恰好产生 1 token
    2. 用种子循环拼接，直到接近目标 Token 数
    3. 逐字符微调到精确值

    返回:
        padding 字符串，插入到 system prompt 末尾
    """
    if token_count <= 0:
        return ""

    # 构建循环种子：一组各不相同的单字符，每个恰好 1 token
    # 用 ASCII 可见字符 + 常用标点，避免 Unicode 复杂性
    candidates = [
        "0", "1", "2", "3", "4", "5", "6", "7", "8", "9",
        "a", "b", "c", "d", "e", "f",
        " ", ".", ",", ";", ":", "-", "+", "=", "*",
    ]
    seeds = [ch for ch in candidates if len(_enc.encode(ch)) == 1]

    if not seeds:
        # 极端 fallback：用单字符逐个逼近
        seeds = ["0"]

    # 循环种子长度
    n = len(seeds)

    # 第一阶段：用种子循环填充（每 n 字符 = n tokens，不压缩）
    # 计算需要多少组完整的种子循环
    full_cycles = token_count // n
    remainder = token_count % n

    padding = "".join(seeds) * full_cycles + "".join(seeds[:remainder])

    # 第二阶段：精确验证和微调
    actual = len(_enc.encode(padding))

    # 由于 BPE 边界效应，可能差几个 token
    if actual < token_count:
        # 不够：逐个追加种子字符
        idx = 0
        while actual < token_count:
            padding += seeds[idx % n]
            idx += 1
            actual = len(_enc.encode(padding))
    elif actual > token_count:
        # 多了：逐字符截断
        while actual > token_count and len(padding) > 0:
            padding = padding[:-1]
            actual = len(_enc.encode(padding))

    return padding


def align_messages(
    messages: list[dict[str, Any]],
    block_size: int | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    对齐消息列表的 Token 长度到 block_size 边界。

    算法：
    1. 计算当前 messages 的总 Token 数
    2. 计算需要 padding 的 Token 数
    3. 将 padding 追加到 system prompt 末尾（如果没有 system 消息则创建一条）
    4. 返回对齐后的 messages 和对齐报告

    参数:
        messages:   原始消息列表
        block_size: 块大小，默认使用 CACHE_BLOCK_SIZE

    返回:
        (aligned_messages, alignment_report)
    """
    bs = block_size or CACHE_BLOCK_SIZE
    original_tokens = count_messages_tokens(messages)
    padding_needed = compute_padding_needed(original_tokens, bs)

    report = {
        "original_tokens": original_tokens,
        "block_size": bs,
        "remainder": original_tokens % bs,
        "padding_tokens": padding_needed,
        "aligned_tokens": original_tokens + padding_needed,
        "aligned": padding_needed == 0,
        "blocks": (original_tokens + padding_needed) // bs,
    }

    if padding_needed == 0:
        logger.debug("Token 已对齐: {} tokens ({} blocks)", original_tokens, original_tokens // bs)
        return messages, report

    logger.info(
        "Token 对齐: {} -> {} (padding {} tokens, {} blocks)",
        original_tokens,
        report["aligned_tokens"],
        padding_needed,
        report["blocks"],
    )

    # 生成 padding 文本
    padding_text = generate_padding_tokens(padding_needed)

    # 复制消息列表（不修改原始数据）
    aligned = [dict(m) for m in messages]

    # 找到 system prompt 并追加 padding
    system_idx = _find_system_message(aligned)
    if system_idx >= 0:
        original_content = aligned[system_idx].get("content", "")
        aligned[system_idx]["content"] = original_content + "\n" + padding_text
    else:
        # 没有 system 消息，创建一条
        aligned.insert(0, {"role": "system", "content": padding_text})

    # 验证对齐结果，如有偏差则微调（BPE 边界效应可能导致差几个 token）
    final_tokens = count_messages_tokens(aligned)
    report["verified_tokens"] = final_tokens
    report["verified_aligned"] = (final_tokens % bs == 0)

    if not report["verified_aligned"]:
        # 逐字符微调直到对齐
        diff = (bs - (final_tokens % bs)) % bs
        if diff > 0:
            # Token 不够，追加
            extra = generate_padding_tokens(diff)
            if system_idx >= 0:
                aligned[system_idx]["content"] += extra
            else:
                aligned[0]["content"] += extra
            final_tokens = count_messages_tokens(aligned)

        # 再次检查
        if final_tokens % bs != 0:
            # 还不对，逐字符截断
            content_key = "content"
            idx = system_idx if system_idx >= 0 else 0
            while final_tokens % bs != 0 and len(aligned[idx]["content"]) > 0:
                aligned[idx]["content"] = aligned[idx]["content"][:-1]
                final_tokens = count_messages_tokens(aligned)

        report["verified_tokens"] = final_tokens
        report["verified_aligned"] = (final_tokens % bs == 0)

    return aligned, report


def _find_system_message(messages: list[dict[str, Any]]) -> int:
    """查找 system 消息的索引，返回 -1 表示不存在"""
    for i, msg in enumerate(messages):
        if msg.get("role") == "system":
            return i
    return -1


def align_context_for_cache(
    context: str,
    block_size: int | None = None,
) -> tuple[str, dict[str, Any]]:
    """
    便捷函数：直接对一段上下文文本做 Token 边界对齐。

    参数:
        context:    原始上下文文本
        block_size: 块大小

    返回:
        (aligned_text, report)
    """
    messages = [{"role": "system", "content": context}]
    aligned, report = align_messages(messages, block_size)
    return aligned[0]["content"], report
