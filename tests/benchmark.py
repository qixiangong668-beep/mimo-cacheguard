"""
MiMo-CacheGuard 性能基准测试
===============================
模拟多轮请求，量化缓存对齐带来的 Token 节省效果。
无需真实 API Key，使用 mock 数据完成统计。

用法:
    python -m tests.benchmark
    # 或
    python -m mimo_cacheguard benchmark
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from datetime import datetime

_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from src.gateway.cache_aligner import (
    align_messages,
    count_messages_tokens,
    compute_padding_needed,
)


# ── 模拟场景 ──

SCENARIOS = [
    {
        "name": "短对话（单轮问答）",
        "messages": [
            {"role": "system", "content": "你是一个编程助手。"},
            {"role": "user", "content": "什么是快速排序？"},
        ],
    },
    {
        "name": "中等上下文（代码审查）",
        "messages": [
            {"role": "system", "content": "你是一个代码审查专家。请仔细检查代码质量、安全漏洞和性能问题。"},
            {"role": "user", "content": "请审查以下代码：\n\ndef fibonacci(n):\n    if n <= 1:\n        return n\n    return fibonacci(n-1) + fibonacci(n-2)\n\nprint(fibonacci(10))"},
        ],
    },
    {
        "name": "长上下文（大段代码库）",
        "messages": [
            {"role": "system", "content": "你是一个高级 Python 开发工程师，精通异步编程、设计模式和性能优化。请根据用户的代码库上下文提供专业的建议和改进方案。" * 5},
            {"role": "user", "content": "以下是我的项目代码，请帮我 review：\n\n" + "class Service:\n    async def process(self, data):\n        result = await self.fetch(data)\n        return self.transform(result)\n" * 30},
        ],
    },
    {
        "name": "超长上下文（完整文件注入）",
        "messages": [
            {"role": "system", "content": "你是项目架构师。以下是项目的完整代码库，请基于此回答问题。" + "import asyncio\nimport json\nfrom typing import Any\n\nclass BaseHandler:\n    def __init__(self, config):\n        self.config = config\n        self._cache = {}\n\n    async def handle(self, request):\n        key = self._cache_key(request)\n        if key in self._cache:\n            return self._cache[key]\n        result = await self._process(request)\n        self._cache[key] = result\n        return result\n" * 20},
            {"role": "user", "content": "请分析这个架构的优缺点，并给出重构建议。同时请帮我检查是否有潜在的并发问题。"},
        ],
    },
    {
        "name": "多轮对话（5 轮历史）",
        "messages": [
            {"role": "system", "content": "你是一个 AI 助手。"},
            {"role": "user", "content": "帮我写一个 FastAPI 项目"},
            {"role": "assistant", "content": "好的，我来帮你创建一个 FastAPI 项目结构。"},
            {"role": "user", "content": "需要加入数据库支持"},
            {"role": "assistant", "content": "我建议使用 SQLAlchemy + asyncpg。"},
            {"role": "user", "content": "还需要加入用户认证"},
            {"role": "assistant", "content": "可以用 JWT + OAuth2 实现。"},
            {"role": "user", "content": "现在请帮我写完整的代码，包含所有之前的讨论。"},
        ],
    },
]


async def run_benchmark():
    """运行完整的基准测试"""
    print("=" * 60)
    print("  MiMo-CacheGuard 缓存对齐基准测试")
    print("=" * 60)
    print()

    results = []
    total_original = 0
    total_aligned = 0
    total_padding = 0

    for i, scenario in enumerate(SCENARIOS, 1):
        name = scenario["name"]
        messages = scenario["messages"]

        # 原始 Token 数
        original_tokens = count_messages_tokens(messages)

        # 对齐
        start = time.perf_counter()
        aligned, report = align_messages(messages, 1024)
        elapsed_ms = (time.perf_counter() - start) * 1000

        aligned_tokens = report["aligned_tokens"]
        padding = report["padding_tokens"]
        blocks = report["blocks"]

        # 统计
        total_original += original_tokens
        total_aligned += aligned_tokens
        total_padding += padding

        result = {
            "scenario": name,
            "original_tokens": original_tokens,
            "aligned_tokens": aligned_tokens,
            "padding_tokens": padding,
            "blocks": blocks,
            "align_time_ms": round(elapsed_ms, 2),
            "verified": report.get("verified_aligned", False),
        }
        results.append(result)

        # 输出
        status = "✅" if result["verified"] else "❌"
        print(f"场景 {i}: {name}")
        print(f"  原始: {original_tokens:>6} tokens")
        print(f"  对齐: {aligned_tokens:>6} tokens (padding {padding}, {blocks} blocks)")
        print(f"  耗时: {elapsed_ms:.2f} ms  验证: {status}")
        print()

    # 汇总
    print("-" * 60)
    print("汇总统计")
    print("-" * 60)
    print(f"  测试场景数:       {len(SCENARIOS)}")
    print(f"  总原始 Token:     {total_original:,}")
    print(f"  总对齐 Token:     {total_aligned:,}")
    print(f"  总 Padding:       {total_padding:,}")
    print(f"  Padding 占比:     {total_padding / total_aligned * 100:.1f}%")
    print()

    # 模拟缓存命中效果
    print("缓存命中模拟（假设连续请求共享 system prompt 前缀）")
    print("-" * 60)

    # 模拟：同一个 system prompt 发送 10 次
    base_messages = [
        {"role": "system", "content": "你是一个高级 Python 开发工程师。" * 10},
        {"role": "user", "content": ""},  # placeholder
    ]

    user_prompts = [
        "写一个排序算法",
        "解释装饰器",
        "优化数据库查询",
        "设计 REST API",
        "实现 WebSocket",
        "编写单元测试",
        "配置 CI/CD",
        "部署到 Docker",
        "监控和日志",
        "安全最佳实践",
    ]

    # 不对齐的 Token 数
    raw_tokens_per_request = []
    for prompt in user_prompts:
        base_messages[1]["content"] = prompt
        raw_tokens_per_request.append(count_messages_tokens(base_messages))

    # 对齐后的 Token 数
    aligned_tokens_per_request = []
    for prompt in user_prompts:
        base_messages[1]["content"] = prompt
        aligned, _ = align_messages(base_messages, 1024)
        aligned_tokens_per_request.append(count_messages_tokens(aligned))

    raw_total = sum(raw_tokens_per_request)
    aligned_total = sum(aligned_tokens_per_request)

    # 缓存命中模拟：对齐后，除第一次外的请求中，与前缀匹配的 block 可以命中缓存
    system_aligned, _ = align_messages(
        [{"role": "system", "content": base_messages[0]["content"]}],
        1024,
    )
    system_blocks = count_messages_tokens(system_aligned) // 1024

    print(f"  10 次请求（共享 system prompt 前缀）")
    print(f"  未对齐总 Token:   {raw_total:,}")
    print(f"  对齐后总 Token:   {aligned_total:,}")
    print(f"  System 前缀块数:  {system_blocks} blocks ({system_blocks * 1024:,} tokens)")
    print(f"  可缓存 Token:     {system_blocks * 1024 * 9:,} (9 次后续请求复用)")
    print()

    # 保存结果
    output_dir = os.path.join(_PROJECT_ROOT, "logs")
    os.makedirs(output_dir, exist_ok=True)
    output_file = os.path.join(output_dir, "benchmark_result.json")
    with open(output_file, "w", encoding="utf-8") as f:
        json.dump({
            "timestamp": datetime.utcnow().isoformat(),
            "scenarios": results,
            "summary": {
                "total_original_tokens": total_original,
                "total_aligned_tokens": total_aligned,
                "total_padding_tokens": total_padding,
                "cache_simulation": {
                    "requests": 10,
                    "raw_total_tokens": raw_total,
                    "aligned_total_tokens": aligned_total,
                    "cacheable_prefix_tokens": system_blocks * 1024 * 9,
                },
            },
        }, f, ensure_ascii=False, indent=2)

    print(f"详细结果已保存: {output_file}")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(run_benchmark())
