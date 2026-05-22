"""
MiMo-CacheGuard 可视化看板
============================
基于 Streamlit 的实时监控面板，读取 metrics.jsonl 日志，
展示缓存命中率、累计节省 Credits、Token 对齐效果等指标。
"""
from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

import streamlit as st

# ── 配置 ──
LOG_DIR = os.getenv("LOG_DIR", "./logs")
METRICS_FILE = Path(LOG_DIR) / "metrics.jsonl"


# ── 页面设置 ──
st.set_page_config(
    page_title="MiMo-CacheGuard Dashboard",
    page_icon="🛡️",
    layout="wide",
)

st.title("🛡️ MiMo-CacheGuard 实时看板")
st.caption("Prompt Cache 优化网关 · 缓存命中率 & Credits 节省监控")


# ── 数据加载 ──
@st.cache_data(ttl=5)
def load_metrics() -> list[dict]:
    """从 metrics.jsonl 加载所有指标记录（每 5 秒刷新）"""
    records = []
    if not METRICS_FILE.exists():
        return records
    try:
        with open(METRICS_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    # loguru 格式：时间 | 级别 | 消息
                    # 消息部分是 JSON
                    if "|" in line:
                        json_part = line.split("|")[-1].strip()
                    else:
                        json_part = line
                    record = json.loads(json_part)
                    records.append(record)
                except (json.JSONDecodeError, IndexError):
                    continue
    except Exception as e:
        st.warning(f"读取日志失败: {e}")
    return records


metrics = load_metrics()


# ── 无数据时的占位 ──
if not metrics:
    st.info("📭 暂无数据。请先通过 MCP Server 发起请求，日志将自动写入。")
    st.markdown(
        """
        **快速测试：**
        ```bash
        # 确认 MCP Server 已启动
        docker-compose up mcp-server

        # 通过 Cline 或 curl 发送 MCP 请求后，数据将出现在此处
        ```
        """
    )
    st.stop()


# ── 核心指标计算 ──
total_requests = len(metrics)
total_tokens = sum(r.get("total_tokens", 0) for r in metrics)
total_cached = sum(r.get("cached_tokens", 0) for r in metrics)
total_credits_saved = sum(r.get("credits_saved", 0.0) for r in metrics)
hit_count = sum(1 for r in metrics if r.get("cache_hit", False))
aligned_count = sum(1 for r in metrics if r.get("aligned", False))

overall_hit_rate = total_cached / total_tokens if total_tokens > 0 else 0.0
hit_request_rate = hit_count / total_requests if total_requests > 0 else 0.0
alignment_rate = aligned_count / total_requests if total_requests > 0 else 0.0


# ── 顶部 KPI 卡片 ──
col1, col2, col3, col4 = st.columns(4)

with col1:
    st.metric(
        label="📊 总请求数",
        value=f"{total_requests:,}",
    )

with col2:
    st.metric(
        label="🎯 缓存命中率（Token）",
        value=f"{overall_hit_rate:.1%}",
        help="命中缓存的 Token 数 / 总请求 Token 数",
    )

with col3:
    st.metric(
        label="💰 累计节省 Credits",
        value=f"{total_credits_saved:,.1f}",
        help="缓存 Token 按 50% 计费估算",
    )

with col4:
    st.metric(
        label="📐 Token 对齐率",
        value=f"{alignment_rate:.1%}",
        help="成功对齐到 1024 边界的请求占比",
    )

st.divider()


# ── 详细统计表 ──
col_left, col_right = st.columns(2)

with col_left:
    st.subheader("📈 Token 统计")
    st.markdown(
        f"""
        | 指标 | 值 |
        |------|-----|
        | 总请求 Token | {total_tokens:,} |
        | 命中缓存 Token | {total_cached:,} |
        | 未命中 Token | {total_tokens - total_cached:,} |
        | 命中请求数 | {hit_count} / {total_requests} |
        """
    )

with col_right:
    st.subheader("⚙️ 对齐统计")
    padding_tokens_list = [r.get("padding_tokens", 0) for r in metrics if r.get("aligned")]
    avg_padding = sum(padding_tokens_list) / len(padding_tokens_list) if padding_tokens_list else 0
    total_padding = sum(padding_tokens_list)
    st.markdown(
        f"""
        | 指标 | 值 |
        |------|-----|
        | 已对齐请求 | {aligned_count} / {total_requests} |
        | 平均 Padding Token | {avg_padding:.1f} |
        | 总 Padding Token | {total_padding:,} |
        | 边界块大小 | 1024 |
        """
    )

st.divider()


# ── 时序图 ──
st.subheader("📉 缓存命中率时序趋势")

if total_requests >= 2:
    # 按时间序列构建滑动窗口命中率
    window_size = min(20, total_requests)
    hit_rates = []
    timestamps = []
    for i in range(window_size - 1, total_requests):
        window = metrics[i - window_size + 1 : i + 1]
        w_cached = sum(r.get("cached_tokens", 0) for r in window)
        w_total = sum(r.get("total_tokens", 0) for r in window)
        rate = w_cached / w_total if w_total > 0 else 0.0
        hit_rates.append(round(rate, 4))
        ts = metrics[i].get("timestamp", "")
        timestamps.append(ts[:19] if ts else str(i))

    import pandas as pd

    df = pd.DataFrame({"时间": timestamps, "缓存命中率": hit_rates})
    df.index = range(1, len(df) + 1)
    st.line_chart(df.set_index("时间"), height=300)
else:
    st.info("需要至少 2 条请求记录才能绘制趋势图。")


# ── 最近请求明细 ──
st.divider()
st.subheader("📋 最近 20 条请求明细")

recent = metrics[-20:]
recent.reverse()  # 最新的在前

for i, r in enumerate(recent):
    ts = r.get("timestamp", "?")[:19]
    cached = r.get("cached_tokens", 0)
    total = r.get("total_tokens", 0)
    rate = r.get("cache_hit_rate", 0.0)
    saved = r.get("credits_saved", 0.0)
    hit_emoji = "✅" if r.get("cache_hit") else "❌"
    align_emoji = "📐" if r.get("aligned") else "  "

    with st.container():
        c1, c2, c3, c4, c5, c6 = st.columns([3, 2, 2, 2, 2, 1])
        c1.text(ts)
        c2.text(f"cached: {cached}/{total}")
        c3.text(f"rate: {rate:.1%}")
        c4.text(f"saved: {saved:.1f}")
        c5.text(hit_emoji)
        c6.text(align_emoji)


# ── 页脚 ──
st.divider()
st.caption(
    f"MiMo-CacheGuard · 数据更新间隔 5 秒 · "
    f"日志文件: {METRICS_FILE} · "
    f"最后加载: {datetime.now().strftime('%H:%M:%S')}"
)
