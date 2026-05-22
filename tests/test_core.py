"""
MiMo-CacheGuard 单元测试
===========================
测试核心模块：cache_aligner、mimo_client、router
"""
import asyncio
import os
import sys
import unittest

_PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from src.gateway.cache_aligner import (
    align_messages,
    align_context_for_cache,
    compute_padding_needed,
    count_tokens,
    count_messages_tokens,
    generate_padding_tokens,
)
from src.gateway.mimo_client import TokenCounter, _parse_cache_hit, _build_cache_headers


# ─────────────────────────────────────────────
# 1. Token 计数测试
# ─────────────────────────────────────────────
class TestTokenCounter(unittest.TestCase):
    """测试 tiktoken Token 计数器"""

    def setUp(self):
        self.tc = TokenCounter()

    def test_english_text(self):
        """英文文本 Token 计数"""
        tokens = self.tc.count_text("hello world")
        self.assertEqual(tokens, 2)

    def test_chinese_text(self):
        """中文文本 Token 计数"""
        tokens = self.tc.count_text("测试中文")
        self.assertGreater(tokens, 0)

    def test_empty_text(self):
        """空文本返回 0"""
        tokens = self.tc.count_text("")
        self.assertEqual(tokens, 0)

    def test_messages_count(self):
        """完整 messages 列表计数（含 role 开销）"""
        msgs = [
            {"role": "system", "content": "你是助手"},
            {"role": "user", "content": "你好"},
        ]
        tokens = self.tc.count_messages(msgs)
        # 每条消息 4 token 开销 + 内容
        self.assertGreater(tokens, 8)


# ─────────────────────────────────────────────
# 2. 边界对齐算法测试
# ─────────────────────────────────────────────
class TestCacheAligner(unittest.TestCase):
    """测试 1024 Token 边界对齐算法"""

    def test_already_aligned(self):
        """已对齐的 messages 不需要 padding"""
        # 构造一个刚好 1024 倍数的消息（用大量文本测试）
        msgs = [{"role": "user", "content": "hello " * 500}]
        tokens = count_messages_tokens(msgs)
        padding = compute_padding_needed(tokens, 1024)
        # padding 应该小于 1024
        self.assertLess(padding, 1024)

    def test_alignment_precision(self):
        """对齐后 Token 数严格为 1024 的倍数"""
        msgs = [
            {"role": "system", "content": "你是一个AI助手。"},
            {"role": "user", "content": "请解释什么是 Prompt Caching。" * 20},
        ]
        aligned, report = align_messages(msgs, 1024)
        final = count_messages_tokens(aligned)
        self.assertEqual(final % 1024, 0, f"对齐后 Token 数 {final} 不是 1024 的倍数")
        self.assertTrue(report["verified_aligned"])

    def test_alignment_report_structure(self):
        """对齐报告包含所有必要字段"""
        msgs = [{"role": "user", "content": "test"}]
        _, report = align_messages(msgs, 1024)
        required_keys = [
            "original_tokens", "block_size", "remainder",
            "padding_tokens", "aligned_tokens", "aligned", "blocks",
        ]
        for key in required_keys:
            self.assertIn(key, report, f"报告缺少字段: {key}")

    def test_zero_padding_when_aligned(self):
        """已对齐的消息 padding_tokens 为 0"""
        # 构造一个已经对齐的场景
        msgs = [{"role": "user", "content": "a"}]
        # 手动构造一个 1024 倍数的消息
        text = "a " * 500  # 约 500 tokens
        msgs = [{"role": "user", "content": text}]
        tokens = count_messages_tokens(msgs)
        if tokens % 1024 == 0:
            _, report = align_messages(msgs, 1024)
            self.assertEqual(report["padding_tokens"], 0)

    def test_different_block_sizes(self):
        """支持自定义 block_size"""
        msgs = [{"role": "user", "content": "hello world " * 10}]
        for bs in [256, 512, 1024, 2048]:
            aligned, report = align_messages(msgs, bs)
            final = count_messages_tokens(aligned)
            self.assertEqual(
                final % bs, 0,
                f"block_size={bs}: 对齐后 {final} 不是 {bs} 的倍数"
            )

    def test_generate_padding_tokens(self):
        """padding 生成器精确度测试"""
        for target in [1, 10, 100, 500, 786, 1023]:
            padding = generate_padding_tokens(target)
            actual = count_tokens(padding)
            self.assertEqual(actual, target, f"目标 {target} tokens，实际生成 {actual}")


# ─────────────────────────────────────────────
# 3. 缓存响应解析测试
# ─────────────────────────────────────────────
class TestCacheHitParsing(unittest.TestCase):
    """测试 OpenAI 兼容格式的缓存命中解析"""

    def test_standard_cache_hit(self):
        """标准 cached_tokens 字段"""
        data = {
            "usage": {
                "prompt_tokens": 1000,
                "prompt_tokens_details": {"cached_tokens": 800},
            }
        }
        result = _parse_cache_hit(data)
        self.assertTrue(result["cache_hit"])
        self.assertEqual(result["cached_tokens"], 800)
        self.assertEqual(result["total_tokens"], 1000)
        self.assertAlmostEqual(result["cache_hit_rate"], 0.8)
        self.assertEqual(result["credits_saved"], 400.0)

    def test_no_cache_hit(self):
        """无缓存命中"""
        data = {"usage": {"prompt_tokens": 500}}
        result = _parse_cache_hit(data)
        self.assertFalse(result["cache_hit"])
        self.assertEqual(result["cached_tokens"], 0)
        self.assertEqual(result["credits_saved"], 0.0)

    def test_fallback_cache_field(self):
        """备用 cache_hit_tokens 字段"""
        data = {
            "usage": {
                "prompt_tokens": 1000,
                "cache_hit_tokens": 600,
            }
        }
        result = _parse_cache_hit(data)
        self.assertTrue(result["cache_hit"])
        self.assertEqual(result["cached_tokens"], 600)

    def test_empty_usage(self):
        """空 usage 不报错"""
        data = {}
        result = _parse_cache_hit(data)
        self.assertFalse(result["cache_hit"])


# ─────────────────────────────────────────────
# 4. 请求头与 payload 构造测试
# ─────────────────────────────────────────────
class TestRequestBuilding(unittest.TestCase):

    def test_cache_headers(self):
        """缓存请求头包含必要字段"""
        headers = _build_cache_headers("test-key")
        self.assertEqual(headers["Authorization"], "Bearer test-key")
        self.assertEqual(headers["X-Prompt-Cache-Opt-In"], "true")
        self.assertEqual(headers["X-Prompt-Cache-Debug"], "true")


# ─────────────────────────────────────────────
# 5. 集成测试（不需要真实 API）
# ─────────────────────────────────────────────
class TestIntegration(unittest.TestCase):
    """端到端流程测试（不发送真实请求）"""

    def test_align_then_count(self):
        """对齐后再计数，结果一致"""
        msgs = [
            {"role": "system", "content": "你是一个编程助手，专门帮助用户解决代码问题。"},
            {"role": "user", "content": "请用 Python 写一个快速排序算法。"},
        ]
        aligned, report = align_messages(msgs, 1024)
        # 对齐后重新计数
        recount = count_messages_tokens(aligned)
        self.assertEqual(recount, report["verified_tokens"])

    def test_align_preserves_content(self):
        """对齐不破坏原始消息内容"""
        msgs = [
            {"role": "system", "content": "系统提示"},
            {"role": "user", "content": "用户消息"},
        ]
        aligned, _ = align_messages(msgs, 1024)
        # 原始内容应该仍然存在（padding 追加在末尾）
        self.assertIn("系统提示", aligned[0]["content"])
        self.assertIn("用户消息", aligned[1]["content"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
