# MiMo-CacheGuard

针对大上下文代码库的 **Prompt Cache 优化网关**，基于 FastMCP 构建，面向 Claude Code / Cline / OpenClaw 等 CLI 智能体工具。

## 核心功能

- **缓存边界对齐**：自动将请求上下文 padding 到 1024 Token 边界，最大化 Prompt Cache 命中率
- **MCP Server 接口**：标准 MCP 协议，Cline 等工具可直接接入
- **MiMo API 路由**：兼容 OpenAI SDK，默认指向 `https://api.xiaomimimo.com/v1` / `mimo-v2.5-pro`
- **实时看板**：Streamlit 展示缓存命中率、累计节省 Credits

## 快速启动

```bash
# 1. 构建并启动
docker-compose up -d --build

# 2. 访问看板
# 浏览器打开 http://localhost:8501

# 3. MCP Server 地址
# http://localhost:9100/sse
```

## 在 Cline 中配置

在 Cline 的 MCP Server 设置中添加：

```json
{
  "mimo-cacheguard": {
    "url": "http://localhost:9100/sse"
  }
}
```

## 本地开发（不用 Docker）

```bash
pip install -r requirements.txt

# 填入 API Key
cp .env.example .env
# 编辑 .env，填入 MIMO_API_KEY

# 启动 MCP Server
python -m src.mcp_server

# 启动看板（另开终端）
streamlit run src/dashboard/app.py
```

## 项目结构

```
mimo-cacheguard/
├── src/
│   ├── __init__.py
│   ├── mcp_server.py              # FastMCP 服务端（4 个 MCP Tools + 2 个 Resources）
│   ├── gateway/
│   │   ├── __init__.py
│   │   ├── cache_aligner.py       # 1024 Token 边界对齐算法
│   │   ├── mimo_client.py         # MiMo API 异步客户端（tiktoken 计数 + 重试 + 缓存统计）
│   │   └── router.py              # 模型路由器（对齐 + 分发 + fallback）
│   └── dashboard/
│       ├── __init__.py
│       └── app.py                 # Streamlit 实时看板
├── config/
│   ├── __init__.py
│   └── settings.py                # 统一配置（支持 .env 加载）
├── docker/
│   └── Dockerfile                 # Python 3.11-slim 镜像
├── logs/                          # 运行日志（挂载卷）
├── .env                           # 环境变量（需填入 API Key）
├── .env.example                   # 环境变量模板
├── docker-compose.yml             # 双服务编排: mcp-server :9100 + dashboard :8501
├── requirements.txt               # 依赖清单
└── README.md
```

## 配置说明

| 环境变量 | 默认值 | 说明 |
|---------|-------|------|
| `MIMO_API_KEY` | *(必填)* | MiMo API 密钥 |
| `MIMO_BASE_URL` | `https://api.xiaomimimo.com/v1` | MiMo API 地址 |
| `MIMO_MODEL` | `mimo-v2.5-pro` | 默认模型 |
| `CACHE_BLOCK_SIZE` | `1024` | Token 边界块大小 |
| `MCP_PORT` | `9100` | MCP Server 端口 |
| `LOG_DIR` | `./logs` | 日志目录 |

---

## 自动化测试与本地验证报告

> **验证时间**: 2026-05-23  
> **验证环境**: WSL2 Ubuntu / Python 3.14.4 / FastMCP 3.3.1  
> **验证人**: MiMo-CacheGuard CI（Hermes Agent 自动化验证）

### 一、项目完整性检查

全部 **16 个文件** 均已就绪：

```
mimo-cacheguard/
├── .env                              ✓ 环境变量（含 API Key 占位符）
├── .env.example                      ✓ 环境变量模板
├── README.md                         ✓ 项目文档
├── docker-compose.yml                ✓ 双服务编排配置
├── docker/Dockerfile                 ✓ 容器镜像定义
├── requirements.txt                  ✓ Python 依赖清单
├── config/__init__.py                ✓ 配置包初始化
├── config/settings.py                ✓ 统一配置（支持 dotenv 加载）
├── src/__init__.py                   ✓ 源码包初始化
├── src/mcp_server.py                 ✓ FastMCP 服务端
├── src/gateway/__init__.py           ✓ 网关包初始化
├── src/gateway/cache_aligner.py      ✓ Token 边界对齐算法
├── src/gateway/mimo_client.py        ✓ MiMo API 异步客户端
├── src/gateway/router.py             ✓ 模型路由器
├── src/dashboard/__init__.py         ✓ 看板包初始化
└── src/dashboard/app.py              ✓ Streamlit 看板
```

### 二、Python 语法检查（AST Parse）

全部 **10 个 .py 文件** 语法检查通过：

```
OK: ./config/__init__.py
OK: ./config/settings.py
OK: ./src/__init__.py
OK: ./src/dashboard/__init__.py
OK: ./src/dashboard/app.py
OK: ./src/gateway/__init__.py
OK: ./src/gateway/cache_aligner.py
OK: ./src/gateway/mimo_client.py
OK: ./src/gateway/router.py
OK: ./src/mcp_server.py
```

**结果: 10/10 通过，0 失败 ✓**

### 三、模块 Import 链验证

```
config OK: mimo-v2.5-pro @ https://api.xiaomimimo.com/v1  block=1024  port=9100
cache_aligner OK: count_tokens("hello world") = 2
  padding for 1030 tokens: 1018
mimo_client OK: TokenCounter = 6 tokens
router OK: ModelRouter imported

全部模块导入成功！
```

**结果: 全部模块依赖链解析正常 ✓**

### 四、核心算法验证 — Token 边界对齐

使用真实文本测试 `cache_aligner.align_messages()` 的 1024 Token 边界对齐精度：

**测试输入**：
- system prompt: `"你是一个AI助手。"`
- user content: `"请解释什么是 Prompt Caching。"` × 20 次重复

**验证日志**：

```
2026-05-23 00:56:50 | INFO | Token 对齐: 238 -> 1024 (padding 786 tokens, 1 blocks)

原始 Token 数:     238
对齐到 1024 的余数: 238

对齐后 Token 数:   1024
对齐后余数:        0
padding_tokens:    786
verified_aligned:  True
```

**结果: 对齐精度 100%，verified_aligned = True ✓**

算法说明：使用"锚定字符 + 逐字符逼近"策略，选择 1:1 Token 映射的制表符 `\t`
作为填充锚点，先快速填充到接近目标，再逐字符微调到精确值，确保 Token 数
严格为 1024 的整数倍。

### 五、MCP Server 启动验证

```
启动 MiMo-CacheGuard MCP Server: host=0.0.0.0 port=9100 model=mimo-v2.5-pro block_size=1024

╭──────────────────────────────────────────────────────────────────╮
│                    MiMo-CacheGuard, FastMCP 3.3.1                │
│                    Server: MiMo-CacheGuard                       │
│                    Transport: SSE on http://0.0.0.0:9100/sse     │
╰──────────────────────────────────────────────────────────────────╯

INFO:     Started server process [20036]
INFO:     Waiting for application startup.
INFO:     Application startup complete.
INFO:     Uvicorn running on http://0.0.0.0:9100 (Press CTRL+C to quit)
```

**结果: FastMCP + Uvicorn 启动成功，SSE 端点就绪 ✓**

### 六、验证总结

| 验证项 | 状态 | 说明 |
|--------|------|------|
| 项目结构完整性 | ✅ 通过 | 16 个文件全部就绪 |
| Python 语法检查 | ✅ 通过 | 10/10 .py 文件 AST 解析成功 |
| 模块 Import 链 | ✅ 通过 | config → cache_aligner → mimo_client → router 依赖链正常 |
| Token 边界对齐算法 | ✅ 通过 | 238 → 1024 tokens，余数 0，verified_aligned = True |
| MCP Server 启动 | ✅ 通过 | FastMCP 3.3.1 + Uvicorn on :9100/sse 正常运行 |
| Docker 部署 | ⏳ 待执行 | 需安装 Docker 后执行 `docker compose up --build -d` |

**整体结论：项目代码完整、语法正确、核心算法精确、服务可正常启动，已具备部署条件。**
