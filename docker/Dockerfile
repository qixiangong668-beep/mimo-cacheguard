FROM python:3.11-slim

WORKDIR /app

# 安装 Python 依赖
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# 复制源码
COPY src/ ./src/
COPY config/ ./config/

# 创建日志目录
RUN mkdir -p /app/logs

# 暴露 MCP Server 端口
EXPOSE 9100

# 默认启动 MCP Server
CMD ["python", "-m", "src.mcp_server"]
