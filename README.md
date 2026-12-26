# ReportWeave

ReportWeave 是面向企业知识库的 A 股年报问答系统。员工可以按公司、年度和报表口径查询财务数据，比较不同时期的指标，并从回答、表格和图表回到年报原页核对依据。

例如，先问“五粮液 2025 年合并营业收入是多少？”，再追问“按这份年报的比较列算同比，列成表格”。系统会在同一份年报中寻找两个财年的金额，核对科目、口径和单位，再计算增长率。缺少可比依据时，回答会说明哪些数据仍需核实。

## 系统架构

```mermaid
flowchart TB
    subgraph offline["年报入库"]
        PDF["年报 PDF"] --> Archive["文档登记与版本归档"]
        Archive --> Parse["解析与表格校验"]
        Parse --> Chunks["证据块与原页定位"]
        Chunks --> Index[("PostgreSQL · pg_search + pgvector")]
    end
    subgraph online["授权问答"]
        UI["Vue 3 工作台"] --> API["FastAPI · 认证和知识库授权"]
        API --> QU["问题理解与会话上下文"]
        QU --> Agent["Agent · 选择工具和补查证据"]
        Agent --> Search["关键词与向量检索 · 融合与重排"]
        Search --> Agent
        Agent --> Verify["证据核验与财务计算"]
        Verify --> Answer["回答、表格、图表与原页引用"]
        Answer --> UI
    end
    Index --> Search
    Chunks --> Verify
    API --> DB[("业务数据与会话记录")]
    DB --> QU
    Answer --> DB
```

### 核心设计

- **按授权范围检索。** 管理员创建员工、管理知识库并分配访问权限。查询只使用当前索引中已获授权的文档，读取历史和交付结果时复核来源权限。
- **区分财年与来源年报。** 例如 2025 年报中的 2024 年比较列与 2024 年原报分别保留出处。金额按十进制换算，证据不足时限制计算和图表交付。
- **按需使用上下文。** 问题理解提取目标、来源限制和交付要求。Agent 可以在预算内搜索历史、查询年报和补查附注。财务数据由报表证据核验。

### 模块导航

| 模块 | 职责 |
| --- | --- |
| [离线处理](src/reportweave/rag/offline/) | PDF 解析、清洗、分块、表格行校验与索引构建 |
| [在线检索](src/reportweave/rag/online/) | 关键词与向量召回、RRF 融合、BGE 重排和证据组装 |
| [Agent](src/reportweave/agent/) | ReAct 工具调用、对话记忆、执行预算和纠错 |
| [应用层](src/reportweave/application/) | 会话编排、知识库授权、任务核验与答案交付 |
| [领域模型](src/reportweave/domain/) | 财务事实、比较口径、计算规则和引用契约 |
| [服务入口](src/reportweave/interfaces/) | FastAPI、流式进度、命令行和后台任务 |
| [前端](web/) | 员工与知识库管理、对话、证据查看、RAG 配置与索引管理 |

## 快速启动

以下命令使用 Windows PowerShell，在仓库根目录运行。准备 Python 3.12、uv、Node.js 22.12+、npm 和 Docker Desktop。仓库不含年报 PDF、模型权重、数据库、账号或密钥。

### 1. 安装依赖

```powershell
uv sync --locked --inexact
npm.cmd ci --prefix web
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

在本地 `.env` 填写 `RW_DB_PASSWORD`。真实问答还需 `DEEPSEEK_API_KEY`，会向模型服务发送问题及相关上下文并产生费用。请先确认资料允许外发。仅运行离线测试时可直接跳至末尾。

### 2. 初始化数据库与管理员

默认使用 [Compose](compose.yaml) 中的 `searchdb`，宿主机端口为 55433。下面的命令使用示例配置中的数据库名和用户名。若更改映射端口，请同步更新 `RW_SEARCH_PORT` 与 `RW_DB_PORT`。

```powershell
docker compose up -d --wait searchdb
docker compose exec searchdb psql -U reportweave -d reportweave -v ON_ERROR_STOP=1 -c "CREATE EXTENSION IF NOT EXISTS vector" -c "CREATE EXTENSION IF NOT EXISTS pg_search"
uv run --no-sync alembic upgrade head
uv run --no-sync reportweave accounts create admin 管理员
$adminId = Read-Host "输入上一条命令返回的用户 UUID"
uv run --no-sync reportweave accounts bootstrap-admin $adminId
```

### 3. 准备模型和首份年报

在项目虚拟环境安装与设备匹配的 PyTorch 和 Transformers。下面给出单一 Python 环境的示例。使用 GPU 时请按本机 CUDA 环境选择对应的 PyTorch 发行包。

```powershell
uv pip install --python .venv/Scripts/python.exe torch transformers
```

将本地 `BAAI/bge-m3` 和 `BAAI/bge-reranker-v2-m3` 模型目录分别填入 [index.toml](configs/index.toml) 的 `model_directory` 和 [online.toml](configs/online.toml) 的 `reranker_directory`。无 GPU 时将 `device` 改为 `cpu`。

把年报全文 PDF 放入 [入库配置](configs/ingest.toml) 指定的 `data/reports/2023-2025/`。先登记文档，再对每份年报执行解析和切分。所有文件切分完成后构建一次索引。

```powershell
uv run --no-sync reportweave ingest
$versionId = Read-Host "输入登记成功的文档版本 ID"
uv run --no-sync reportweave parse $versionId
$parsed = Read-Host "输入解析命令输出的 JSON 文件路径"
uv run --no-sync reportweave chunk $parsed --archive-config configs/ingest.toml
uv run --no-sync reportweave index --postgres
```

首次启动使用唯一的索引清单。保留 `artifacts/` 下的归档、切片和索引清单。切换索引后重启 API。

### 4. 启动问答工作台

在第一个终端启动服务。下例关闭可选的 Phoenix 追踪。

```powershell
$env:RW_API_ORIGIN = "http://127.0.0.1:5173"
$env:RW_TRACE_ENABLED = "0"
uv run --no-sync uvicorn reportweave.interfaces.api.app:app --host 127.0.0.1 --port 8000 --workers 1
```

服务就绪后，在第二个终端启动前端。

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health/ready
npm.cmd --prefix web run dev -- --host 127.0.0.1
```

打开 [问答工作台](http://127.0.0.1:5173)，使用管理员账号登录并按提示改密。创建知识库、关联年报并为员工授权。浏览器使用的地址须和 `RW_API_ORIGIN` 一致。

使用 [RAG 工作台](http://127.0.0.1:5173/rag) 提交新的索引构建时，另开终端运行 `uv run --no-sync reportweave index-worker`。日常问答可复用已有索引。

## 测试与构建

```powershell
uv run --no-sync pytest -q
npm.cmd --prefix web test
npm.cmd --prefix web run build
```

依赖真实数据库、模型或专用环境的测试按配置启用。
