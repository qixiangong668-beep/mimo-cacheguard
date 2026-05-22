"""
MiMo-CacheGuard 统一配置
所有参数支持环境变量覆盖，同时自动加载 .env 文件
"""
import os
from pathlib import Path

# 自动加载项目根目录的 .env 文件
try:
    from dotenv import load_dotenv
    _project_root = Path(__file__).resolve().parent.parent
    load_dotenv(_project_root / ".env")
except ImportError:
    pass

# --- MiMo API 配置 ---
MIMO_BASE_URL: str = os.getenv("MIMO_BASE_URL", "https://api.xiaomimimo.com/v1")
MIMO_MODEL: str = os.getenv("MIMO_MODEL", "mimo-v2.5-pro")
MIMO_API_KEY: str = os.getenv("MIMO_API_KEY", "")

# --- 缓存对齐配置 ---
CACHE_BLOCK_SIZE: int = int(os.getenv("CACHE_BLOCK_SIZE", "1024"))

# --- MCP 服务配置 ---
MCP_HOST: str = os.getenv("MCP_HOST", "0.0.0.0")
MCP_PORT: int = int(os.getenv("MCP_PORT", "9100"))

# --- 日志配置 ---
LOG_DIR: str = os.getenv("LOG_DIR", "./logs")
