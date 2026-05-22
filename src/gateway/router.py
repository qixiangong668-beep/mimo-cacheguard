"""
模型路由器（Router）
====================
将请求分发到 MiMo API，在发送前通过 cache_aligner 进行
Token 边界对齐，确保 Prompt Cache 命中率最大化。

支持：
- 单轮/多轮对话
- 流式/非流式
- 可指定备用模型（fallback）
- 自动统计缓存命中与节省的 Credits
"""
from __future__ import annotations

import asyncio
import os
import sys
import time
from typing import Any

from loguru import logger

_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from config.settings import CACHE_BLOCK_SIZE, MIMO_MODEL
from src.gateway.cache_aligner import align_messages, count_messages_tokens
from src.gateway.mimo_client import MiMoClient


# ──────────────────────────────────────────────
# 全局统计聚合（供看板读取）
# ──────────────────────────────────────────────
class RouterStats:
    """路由器级别的统计聚合，汇总所有请求的缓存效果"""

    def __init__(self):
        self.lock = asyncio.Lock()
        self.total_requests: int = 0
        self.total_input_tokens: int = 0
        self.total_cached_tokens: int = 0
        self.total_credits_saved: float = 0.0
        self.alignment_reports: list[dict] = []
        self._start_time: float = time.time()

    async def record(
        self,
        input_tokens: int,
        cached_tokens: int,
        credits_saved: float,
        alignment_report: dict | None = None,
    ):
        async with self.lock:
            self.total_requests += 1
            self.total_input_tokens += input_tokens
            self.total_cached_tokens += cached_tokens
            self.total_credits_saved += credits_saved
            if alignment_report:
                self.alignment_reports.append(alignment_report)
                # 只保留最近 500 条
                if len(self.alignment_reports) > 500:
                    self.alignment_reports = self.alignment_reports[-500:]

    async def snapshot(self) -> dict[str, Any]:
        async with self.lock:
            elapsed = max(time.time() - self._start_time, 1.0)
            total = max(self.total_input_tokens, 1)
            aligned_count = sum(
                1 for r in self.alignment_reports if r.get("aligned")
            )
            alignment_rate = (
                aligned_count / len(self.alignment_reports)
                if self.alignment_reports
                else 0.0
            )
            return {
                "total_requests": self.total_requests,
                "total_input_tokens": self.total_input_tokens,
                "total_cached_tokens": self.total_cached_tokens,
                "overall_cache_hit_rate": round(self.total_cached_tokens / total, 4),
                "total_credits_saved": round(self.total_credits_saved, 2),
                "alignment_rate": round(alignment_rate, 4),
                "uptime_seconds": round(elapsed, 1),
            }


# 模块级单例
router_stats = RouterStats()


# ──────────────────────────────────────────────
# 路由器
# ──────────────────────────────────────────────
class ModelRouter:
    """
    模型路由器

    用法:
        router = ModelRouter()
        result = await router.route(
            messages=[{"role": "user", "content": "解释 Prompt Caching"}],
            align=True,       # 启用缓存边界对齐
            stream=False,
        )
    """

    def __init__(
        self,
        default_model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        align_enabled: bool = True,
    ):
        self.default_model = default_model or MIMO_MODEL
        self.api_key = api_key
        self.base_url = base_url
        self.align_enabled = align_enabled

    async def route(
        self,
        messages: list[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        stream: bool = False,
        align: bool | None = None,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        路由一次 Chat 请求。

        流程:
        1. 可选：Token 边界对齐
        2. 通过 MiMoClient 发送请求
        3. 记录缓存统计

        返回:
            API 原始响应 + _cache_info + _alignment_report
        """
        do_align = align if align is not None else self.align_enabled

        # Step 1: Token 边界对齐
        alignment_report = None
        if do_align:
            messages, alignment_report = align_messages(messages, CACHE_BLOCK_SIZE)
            logger.debug(
                "对齐报告: {} -> {} tokens, padding={}, blocks={}",
                alignment_report["original_tokens"],
                alignment_report["aligned_tokens"],
                alignment_report["padding_tokens"],
                alignment_report["blocks"],
            )

        # Step 2: 调用 MiMo API
        async with MiMoClient(
            api_key=self.api_key,
            base_url=self.base_url,
            model=model or self.default_model,
        ) as client:
            if stream:
                result = await client.chat_stream(
                    messages=messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                )
            else:
                result = await client.chat(
                    messages=messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    extra=extra,
                )

        # Step 3: 记录统计
        cache_info = result.get("_cache_info", {})
        await router_stats.record(
            input_tokens=cache_info.get("total_tokens", 0),
            cached_tokens=cache_info.get("cached_tokens", 0),
            credits_saved=cache_info.get("credits_saved", 0.0),
            alignment_report=alignment_report,
        )

        # 附加对齐报告
        if alignment_report:
            result["_alignment_report"] = alignment_report

        return result

    async def route_with_fallback(
        self,
        messages: list[dict[str, Any]],
        primary_model: str,
        fallback_model: str,
        **kwargs,
    ) -> dict[str, Any]:
        """
        带降级的路由：先尝试 primary_model，失败则降级到 fallback_model。
        """
        try:
            return await self.route(messages, model=primary_model, **kwargs)
        except Exception as e:
            logger.warning(
                "主模型 {} 调用失败 ({}), 降级到 {}",
                primary_model,
                e,
                fallback_model,
            )
            return await self.route(messages, model=fallback_model, **kwargs)
