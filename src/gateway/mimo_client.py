"""
MiMo API 异步客户端
====================
基于 httpx.AsyncClient 对接小米 MiMo 系列大模型 API。
- 兼容 OpenAI Chat Completions 协议
- 内置 Prompt Caching 请求头配置
- tiktoken 真实 Token 计数
- 完善的异常处理：网络抖动重试、速率限制退避、超时保护
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from typing import Any

import httpx
import tiktoken
from loguru import logger

# ── 路径修正：确保无论以何种方式启动都能找到 config 包 ──
_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from config.settings import MIMO_BASE_URL, MIMO_MODEL, MIMO_API_KEY


# ──────────────────────────────────────────────
# Token 计数器（tiktoken）
# ──────────────────────────────────────────────
class TokenCounter:
    """
    基于 tiktoken 的 Token 计数器。
    MiMo 系列兼容 cl100k_base 编码（与 GPT-4 / Claude 一致）。
    """

    def __init__(self, encoding_name: str = "cl100k_base"):
        self._enc = tiktoken.get_encoding(encoding_name)

    def count_text(self, text: str) -> int:
        """计算纯文本的 Token 数"""
        return len(self._enc.encode(text))

    def count_messages(self, messages: list[dict[str, Any]]) -> int:
        """
        计算完整 messages 列表的 Token 数。
        每条消息额外计入 role 标记的 ~4 token 开销。
        """
        tokens_per_message = 4  # role + separators
        total = 0
        for msg in messages:
            total += tokens_per_message
            for value in msg.values():
                if isinstance(value, str):
                    total += self.count_text(value)
                elif isinstance(value, list):
                    # 多模态消息中的 content 数组
                    for item in value:
                        if isinstance(item, dict) and "text" in item:
                            total += self.count_text(item["text"])
        return total


# 模块级单例，避免重复初始化编码器
_token_counter = TokenCounter()


# ──────────────────────────────────────────────
# 自定义异常
# ──────────────────────────────────────────────
class MiMoAPIError(Exception):
    """MiMo API 调用基础异常"""

    def __init__(self, message: str, status_code: int | None = None, body: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.body = body


class RateLimitError(MiMoAPIError):
    """速率限制 429 异常，携带 Retry-After 信息"""

    def __init__(self, retry_after: float | None = None):
        super().__init__("MiMo API 速率限制，请稍后重试", status_code=429)
        self.retry_after = retry_after


class MiMoTimeoutError(MiMoAPIError):
    """请求超时异常（网络读写超时均归入此类）"""

    def __init__(self, detail: str = ""):
        super().__init__(f"MiMo API 请求超时: {detail}", status_code=408)


class AuthError(MiMoAPIError):
    """认证失败 401 异常"""

    def __init__(self):
        super().__init__("MiMo API 认证失败，请检查 API Key", status_code=401)


# ──────────────────────────────────────────────
# Prompt Caching 辅助
# ──────────────────────────────────────────────
def _build_cache_headers(api_key: str) -> dict[str, str]:
    """
    构造用于触发 Prompt Caching 的标准请求头。

    Prompt Caching 原理：
    大模型推理时会根据请求内容的前缀哈希判断是否命中缓存。
    以下头部声明告知服务端：本请求希望启用缓存语义。
    服务端会对 messages 中连续的、与历史请求相同前缀部分
    跳过重复计算，直接复用 KV Cache，从而降低延迟和费用。
    """
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
        # 声明启用 Prompt Caching（OpenAI 兼容语义）
        "X-Prompt-Cache-Opt-In": "true",
        # 请求服务端返回缓存命中状态，便于监控统计
        "X-Prompt-Cache-Debug": "true",
    }


def _build_chat_payload(
    messages: list[dict[str, Any]],
    model: str | None = None,
    temperature: float = 0.7,
    max_tokens: int = 4096,
    stream: bool = False,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    构造标准的 Chat Completions 请求体。
    """
    payload: dict[str, Any] = {
        "model": model or MIMO_MODEL,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": stream,
    }
    if extra:
        payload.update(extra)
    return payload


# ──────────────────────────────────────────────
# 缓存命中率解析
# ──────────────────────────────────────────────
def _parse_cache_hit(response_data: dict) -> dict[str, Any]:
    """
    从响应体中提取 Prompt Cache 命中信息。

    返回:
        {
            "cache_hit": bool,
            "cached_tokens": int,
            "total_tokens": int,
            "cache_hit_rate": float,
            "credits_saved": float
        }
    """
    usage = response_data.get("usage", {})
    prompt_tokens = usage.get("prompt_tokens", 0)

    # OpenAI 兼容格式：usage.prompt_tokens_details.cached_tokens
    prompt_details = usage.get("prompt_tokens_details", {})
    cached_tokens = prompt_details.get("cached_tokens", 0)

    # 备用字段：部分服务端直接返回 cache_hit_tokens
    if cached_tokens == 0:
        cached_tokens = usage.get("cache_hit_tokens", 0)

    total_tokens = prompt_tokens or 1
    hit_rate = cached_tokens / total_tokens if total_tokens > 0 else 0.0

    # 缓存命中的 Token 通常按半价计费，节省 50%
    credits_saved = cached_tokens * 0.5

    return {
        "cache_hit": cached_tokens > 0,
        "cached_tokens": cached_tokens,
        "total_tokens": prompt_tokens,
        "cache_hit_rate": round(hit_rate, 4),
        "credits_saved": credits_saved,
    }


# ──────────────────────────────────────────────
# 核心客户端
# ──────────────────────────────────────────────
class MiMoClient:
    """
    小米 MiMo API 异步客户端

    使用方式:
        async with MiMoClient() as client:
            result = await client.chat(
                messages=[{"role": "user", "content": "你好"}]
            )
            print(result["choices"][0]["message"]["content"])
    """

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float = 120.0,
        max_retries: int = 3,
        retry_base_delay: float = 2.0,
    ):
        self.api_key = api_key or MIMO_API_KEY
        self.base_url = (base_url or MIMO_BASE_URL).rstrip("/")
        self.model = model or MIMO_MODEL
        self.timeout = timeout
        self.max_retries = max_retries
        self.retry_base_delay = retry_base_delay

        # 统计指标（供看板读取）
        self.total_requests: int = 0
        self.total_cached_tokens: int = 0
        self.total_prompt_tokens: int = 0
        self.total_credits_saved: float = 0.0
        self._start_time: float = time.time()

        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> "MiMoClient":
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            headers=_build_cache_headers(self.api_key),
            timeout=httpx.Timeout(self.timeout, connect=10.0),
            limits=httpx.Limits(
                max_connections=50,
                max_keepalive_connections=20,
                keepalive_expiry=30,
            ),
        )
        logger.info("MiMoClient 已连接: base_url={}", self.base_url)
        return self

    async def __aexit__(self, *exc):
        if self._client:
            await self._client.aclose()
            self._client = None
        logger.info("MiMoClient 已关闭")

    # ---- Token 预计算 ----

    def count_tokens(self, messages: list[dict[str, Any]]) -> int:
        """
        使用 tiktoken 预计算 messages 的真实 Token 数。
        可在发送前调用，用于配合 cache_aligner 做边界对齐。
        """
        return _token_counter.count_messages(messages)

    # ---- 核心非流式调用 ----

    async def chat(
        self,
        messages: list[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
        stream: bool = False,
        extra: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """
        发送 Chat Completions 请求，带自动重试和缓存统计。

        返回:
            原始响应 JSON + 注入的 _cache_info 字段
        """
        if not self._client:
            raise RuntimeError("MiMoClient 未初始化，请使用 async with 语句")

        # 预计算 Token 数并记录日志
        estimated_tokens = self.count_tokens(messages)
        logger.debug("预估 Token 数: {}", estimated_tokens)

        payload = _build_chat_payload(
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=stream,
            extra=extra,
        )
        url = "/v1/chat/completions"

        # --- 带指数退避的重试循环 ---
        last_exc: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                logger.debug(
                    "请求 MiMo API (第{}次): model={}, msgs={}",
                    attempt,
                    payload["model"],
                    len(messages),
                )

                response = await self._client.post(url, json=payload)

                # 认证失败不重试
                if response.status_code == 401:
                    raise AuthError()

                # 速率限制：读取 Retry-After 并等待
                if response.status_code == 429:
                    retry_after = _extract_retry_after(response)
                    logger.warning(
                        "MiMo API 429 限流，等待 {} 秒后重试", retry_after
                    )
                    raise RateLimitError(retry_after=retry_after)

                # 服务端 5xx 可重试
                if response.status_code >= 500:
                    raise MiMoAPIError(
                        f"MiMo 服务端错误: HTTP {response.status_code}",
                        status_code=response.status_code,
                        body=response.text,
                    )

                # 其他非 200 直接抛出
                response.raise_for_status()

                data = response.json()

                # 解析缓存命中信息并注入
                cache_info = _parse_cache_hit(data)
                data["_cache_info"] = cache_info

                # 更新统计
                self._update_stats(cache_info)

                logger.info(
                    "MiMo 调用成功: cached={}/{} hit_rate={} saved={}",
                    cache_info["cached_tokens"],
                    cache_info["total_tokens"],
                    cache_info["cache_hit_rate"],
                    cache_info["credits_saved"],
                )
                return data

            except RateLimitError as e:
                last_exc = e
                wait = e.retry_after or self._calc_backoff(attempt)
            except (httpx.ConnectError, httpx.ReadTimeout, httpx.WriteTimeout) as e:
                # httpx.ReadTimeout / WriteTimeout 是 httpx 内置异常，继承自 httpx.TimeoutException
                last_exc = MiMoTimeoutError(str(e))
                logger.warning("网络异常 (第{}次): {}", attempt, type(e).__name__)
                wait = self._calc_backoff(attempt)
            except AuthError:
                raise  # 认证失败直接终止，不重试
            except MiMoAPIError as e:
                last_exc = e
                wait = self._calc_backoff(attempt)

            if attempt < self.max_retries:
                logger.info("等待 {:.1f} 秒后重试...", wait)
                await asyncio.sleep(wait)

        raise last_exc or MiMoAPIError("MiMo API 调用失败，已耗尽重试次数")

    # ---- 流式调用（带末尾 usage 解析）----

    async def chat_stream(
        self,
        messages: list[dict[str, Any]],
        model: str | None = None,
        temperature: float = 0.7,
        max_tokens: int = 4096,
    ) -> dict[str, Any]:
        """
        流式 Chat Completions。

        返回:
            {
                "text": str,            # 完整拼接的回复文本
                "_cache_info": dict     # 缓存命中统计（从最后一个 chunk 的 usage 解析）
            }

        用法:
            result = await client.chat_stream(messages)
            print(result["text"])
            print(result["_cache_info"])
        """
        if not self._client:
            raise RuntimeError("MiMoClient 未初始化，请使用 async with 语句")

        estimated_tokens = self.count_tokens(messages)
        logger.debug("流式请求预估 Token 数: {}", estimated_tokens)

        payload = _build_chat_payload(
            messages=messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
        )
        # 请求流式 usage：部分 OpenAI 兼容服务端支持 stream_options
        payload["stream_options"] = {"include_usage": True}

        url = "/v1/chat/completions"
        full_text = ""
        last_usage: dict = {}

        async with self._client.stream("POST", url, json=payload) as response:
            response.raise_for_status()
            async for line in response.aiter_lines():
                if not line.startswith("data: "):
                    continue
                data_str = line[6:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    chunk = json.loads(data_str)
                except json.JSONDecodeError:
                    continue

                # 流式文本片段
                choices = chunk.get("choices", [])
                if choices:
                    delta = choices[0].get("delta", {})
                    content = delta.get("content", "")
                    if content:
                        full_text += content

                # 最后一个 chunk 可能携带 usage 统计
                if "usage" in chunk and chunk["usage"]:
                    last_usage = chunk["usage"]

        # 构造与非流式一致的缓存统计
        cache_info = _parse_cache_hit({"usage": last_usage})
        self._update_stats(cache_info)

        logger.info(
            "流式调用完成: text_len={} cached={}/{} hit_rate={}",
            len(full_text),
            cache_info["cached_tokens"],
            cache_info["total_tokens"],
            cache_info["cache_hit_rate"],
        )

        return {"text": full_text, "_cache_info": cache_info}

    # ---- 统计导出 ----

    def get_stats(self) -> dict[str, Any]:
        """返回当前客户端的缓存统计快照"""
        elapsed = max(time.time() - self._start_time, 1.0)
        total = max(self.total_prompt_tokens, 1)
        return {
            "total_requests": self.total_requests,
            "total_prompt_tokens": self.total_prompt_tokens,
            "total_cached_tokens": self.total_cached_tokens,
            "overall_hit_rate": round(self.total_cached_tokens / total, 4),
            "total_credits_saved": round(self.total_credits_saved, 2),
            "uptime_seconds": round(elapsed, 1),
        }

    # ---- 内部方法 ----

    def _update_stats(self, cache_info: dict) -> None:
        self.total_requests += 1
        self.total_cached_tokens += cache_info["cached_tokens"]
        self.total_prompt_tokens += cache_info["total_tokens"]
        self.total_credits_saved += cache_info["credits_saved"]

    def _calc_backoff(self, attempt: int) -> float:
        """指数退避：2s, 4s, 8s ... 加随机抖动"""
        import random
        base = self.retry_base_delay * (2 ** (attempt - 1))
        jitter = random.uniform(0, base * 0.3)
        return round(base + jitter, 2)


# ──────────────────────────────────────────────
# 工具函数
# ──────────────────────────────────────────────
def _extract_retry_after(response: httpx.Response) -> float:
    """从响应头提取 Retry-After 秒数"""
    raw = response.headers.get("Retry-After", "")
    try:
        return max(float(raw), 1.0)
    except (ValueError, TypeError):
        return 5.0


# ──────────────────────────────────────────────
# 模块级便捷函数
# ──────────────────────────────────────────────
async def quick_chat(
    prompt: str,
    system: str | None = None,
    model: str | None = None,
) -> tuple[str, dict]:
    """
    快速单轮对话（适合脚本和测试）。

    返回: (回复文本, 缓存统计字典)
    """
    msgs: list[dict[str, Any]] = []
    if system:
        msgs.append({"role": "system", "content": system})
    msgs.append({"role": "user", "content": prompt})

    async with MiMoClient(model=model) as client:
        result = await client.chat(messages=msgs)
        text = result["choices"][0]["message"]["content"]
        return text, result.get("_cache_info", {})
