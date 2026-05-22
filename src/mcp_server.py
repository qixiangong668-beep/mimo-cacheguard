"""
MiMo-CacheGuard MCP Server
============================
基于 FastMCP 框架暴露缓存优化工具为标准 MCP Server 接口。
Cline / Claude Code 等工具可通过 MCP 协议直接接入。

暴露的工具:
  - chat_with_cache:  带缓存对齐的 Chat 请求
  - count_tokens:     计算文本的 Token 数
  - align_text:       对齐文本到 Token 边界
  - get_cache_stats:  获取缓存命中统计
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from loguru import logger

# ── 路径修正 ──
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from config.settings import MCP_HOST, MCP_PORT, LOG_DIR, CACHE_BLOCK_SIZE, MIMO_MODEL
from src.gateway.cache_aligner import (
    align_messages,
    count_tokens,
    count_messages_tokens,
    compute_padding_needed,
    align_context_for_cache,
)
from src.gateway.router import ModelRouter, router_stats
from src.gateway.mimo_client import MiMoClient, MiMoAPIError

# ── FastMCP ──
from fastmcp import FastMCP

# ── 日志配置 ──
log_dir = Path(LOG_DIR)
log_dir.mkdir(parents=True, exist_ok=True)
logger.add(
    log_dir / "mcp_server.log",
    rotation="10 MB",
    retention="7 days",
    level="INFO",
    encoding="utf-8",
)
logger.add(
    log_dir / "metrics.jsonl",
    rotation="5 MB",
    retention="30 days",
    level="INFO",
    encoding="utf-8",
    format="{message}",
    filter=lambda record: record["extra"].get("metrics", False),
)

# ── 创建 MCP 应用 ──
mcp = FastMCP(
    name="MiMo-CacheGuard",
    instructions=(
        "MiMo-CacheGuard 缓存优化网关。"
        "提供 Token 边界对齐、缓存感知的 Chat API、以及缓存统计查询。"
        "所有模型调用通过 https://api.xiaomimimo.com/v1 的 mimo-v2.5-pro 模型。"
    ),
)

# ── 路由器单例 ──
router = ModelRouter()


# ═══════════════════════════════════════════════
# MCP Tools
# ═══════════════════════════════════════════════


@mcp.tool()
async def chat_with_cache(
    messages: list[dict[str, Any]],
    model: str | None = None,
    temperature: float = 0.7,
    max_tokens: int = 4096,
    align: bool = True,
) -> str:
    """
    带缓存边界对齐的 Chat Completions 请求。

    此工具会：
    1. 使用 tiktoken 精确计算 messages 的 Token 数
    2. 如果 Token 数不是 1024 的倍数，自动追加不可见 padding 对齐
    3. 通过对齐后的请求触发 Prompt Cache 命中
    4. 返回模型回复和缓存命中统计

    参数:
        messages:    对话消息列表，格式 [{"role": "user", "content": "..."}]
        model:       模型名称，默认 mimo-v2.5-pro
        temperature: 采样温度，默认 0.7
        max_tokens:  最大生成 Token 数，默认 4096
        align:       是否启用缓存边界对齐，默认 True

    返回:
        JSON 格式：{"reply": "...", "cache_info": {...}, "alignment_report": {...}}
    """
    try:
        result = await router.route(
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            align=align,
        )

        # 提取回复文本
        reply = ""
        if "choices" in result and result["choices"]:
            reply = result["choices"][0].get("message", {}).get("content", "")
        elif "text" in result:
            # 流式模式拼接结果
            reply = result["text"]

        response = {
            "reply": reply,
            "model": result.get("model", model or MIMO_MODEL),
            "cache_info": result.get("_cache_info", {}),
            "alignment_report": result.get("_alignment_report", {}),
        }

        # 写入指标日志
        _log_metrics("chat_with_cache", response)

        return json.dumps(response, ensure_ascii=False, indent=2)

    except MiMoAPIError as e:
        logger.error("MiMo API 错误: {}", e)
        return json.dumps(
            {"error": str(e), "error_type": type(e).__name__},
            ensure_ascii=False,
        )
    except Exception as e:
        logger.exception("chat_with_cache 调用异常")
        return json.dumps(
            {"error": str(e), "error_type": type(e).__name__},
            ensure_ascii=False,
        )


@mcp.tool()
async def count_tokens_tool(text: str) -> str:
    """
    计算文本的 Token 数量（使用 cl100k_base 编码）。

    参数:
        text: 需要计算 Token 数的文本

    返回:
        JSON 格式：{"text_length": 123, "token_count": 45}
    """
    token_count = count_tokens(text)
    return json.dumps(
        {"text_length": len(text), "token_count": token_count},
        ensure_ascii=False,
    )


@mcp.tool()
async def align_text_tool(text: str, block_size: int = 1024) -> str:
    """
    将文本对齐到指定 Token 边界。追加不可见 padding 使 Token 数
    严格成为 block_size 的倍数，用于最大化 Prompt Cache 命中率。

    参数:
        text:       原始文本
        block_size: 边界块大小，默认 1024

    返回:
        JSON 格式：{"aligned_text": "...", "report": {...}}
    """
    aligned_text, report = align_context_for_cache(text, block_size)
    return json.dumps(
        {"aligned_text": aligned_text, "report": report},
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
async def get_cache_stats() -> str:
    """
    获取 MiMo-CacheGuard 的缓存命中统计快照。

    返回:
        JSON 格式：{
            "total_requests": 42,
            "total_input_tokens": 100000,
            "total_cached_tokens": 85000,
            "overall_cache_hit_rate": 0.85,
            "total_credits_saved": 42500.0,
            "alignment_rate": 0.95,
            "uptime_seconds": 3600.0
        }
    """
    snapshot = await router_stats.snapshot()
    return json.dumps(snapshot, ensure_ascii=False, indent=2)


# ═══════════════════════════════════════════════
# MCP Resources（可选：暴露统计信息为资源）
# ═══════════════════════════════════════════════


@mcp.resource("cacheguard://stats")
async def stats_resource() -> str:
    """缓存统计资源，Cline 等工具可通过 MCP Resource 协议读取。"""
    snapshot = await router_stats.snapshot()
    return json.dumps(snapshot, ensure_ascii=False, indent=2)


@mcp.resource("cacheguard://config")
async def config_resource() -> str:
    """当前网关配置资源"""
    from config.settings import MIMO_BASE_URL, MIMO_MODEL, CACHE_BLOCK_SIZE

    return json.dumps(
        {
            "base_url": MIMO_BASE_URL,
            "model": MIMO_MODEL,
            "block_size": CACHE_BLOCK_SIZE,
            "align_enabled": True,
        },
        ensure_ascii=False,
        indent=2,
    )


# ═══════════════════════════════════════════════
# 指标日志
# ═══════════════════════════════════════════════


def _log_metrics(tool_name: str, data: dict) -> None:
    """将指标追加写入 metrics.jsonl（供看板读取）"""
    try:
        cache_info = data.get("cache_info", {})
        alignment = data.get("alignment_report", {})
        record = {
            "timestamp": datetime.utcnow().isoformat(),
            "tool": tool_name,
            "cached_tokens": cache_info.get("cached_tokens", 0),
            "total_tokens": cache_info.get("total_tokens", 0),
            "cache_hit": cache_info.get("cache_hit", False),
            "cache_hit_rate": cache_info.get("cache_hit_rate", 0.0),
            "credits_saved": cache_info.get("credits_saved", 0.0),
            "aligned": alignment.get("aligned", False),
            "padding_tokens": alignment.get("padding_tokens", 0),
        }
        logger.bind(metrics=True).info(json.dumps(record, ensure_ascii=False))
    except Exception:
        pass


# ═══════════════════════════════════════════════
# 启动入口
# ═══════════════════════════════════════════════

if __name__ == "__main__":
    logger.info(
        "启动 MiMo-CacheGuard MCP Server: host={} port={} model={} block_size={}",
        MCP_HOST,
        MCP_PORT,
        MIMO_MODEL,
        CACHE_BLOCK_SIZE,
    )
    mcp.run(transport="sse", host=MCP_HOST, port=MCP_PORT)
