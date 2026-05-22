"""
MiMo-CacheGuard 入口模块
支持 python -m mimo_cacheguard 一键启动
"""
from __future__ import annotations

import argparse
import os
import sys

# 确保项目根目录在 sys.path 中
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)


def main():
    parser = argparse.ArgumentParser(
        prog="mimo-cacheguard",
        description="MiMo-CacheGuard: Prompt Cache 优化网关",
    )
    parser.add_argument(
        "command",
        choices=["server", "dashboard", "benchmark"],
        help="server=启动 MCP Server, dashboard=启动看板, benchmark=运行性能测试",
    )
    parser.add_argument("--port", type=int, default=9100, help="MCP Server 端口 (默认 9100)")
    parser.add_argument("--host", default="0.0.0.0", help="监听地址 (默认 0.0.0.0)")
    parser.add_argument("--dashboard-port", type=int, default=8501, help="看板端口 (默认 8501)")

    args = parser.parse_args()

    if args.command == "server":
        os.environ["MCP_HOST"] = args.host
        os.environ["MCP_PORT"] = str(args.port)
        from src.mcp_server import mcp, MCP_HOST, MCP_PORT
        print(f"启动 MiMo-CacheGuard MCP Server: {MCP_HOST}:{MCP_PORT}")
        mcp.run(transport="sse", host=MCP_HOST, port=MCP_PORT)

    elif args.command == "dashboard":
        import subprocess
        dashboard_path = os.path.join(_PROJECT_ROOT, "src", "dashboard", "app.py")
        subprocess.run([
            sys.executable, "-m", "streamlit", "run", dashboard_path,
            "--server.port", str(args.dashboard_port),
            "--server.headless", "true",
            "--server.address", "0.0.0.0",
        ])

    elif args.command == "benchmark":
        from tests.benchmark import run_benchmark
        import asyncio
        asyncio.run(run_benchmark())


if __name__ == "__main__":
    main()
