# ReportWeave

**面向企业知识库的 Agentic RAG 年报问答系统。** Agent 自主选择工具、检索年报并补查证据，程序负责权限控制、事实核验和财务计算。回答、表格和图表均可追溯到 PDF 原页。

[运行截图](#运行截图) · [技术亮点](#技术亮点) · [系统架构](#系统架构) · [快速启动](#快速启动) · [测试与构建](#测试与构建)

## 运行截图

**多公司年报对比**　工作台按合并营业收入排序，点击柱形图中的任一家公司，即可查看对应的年报原页。

![年报研究工作台展示美的集团、格力电器、贵州茅台和五粮液的 2024 年合并营业收入及四处原文引用](assets/screenshots/revenue-comparison.png)

<details>
<summary><strong>查看计算依据与 PDF 原页</strong> · 美的集团和五粮液的营业收入相差多少？</summary>

美的集团以千元披露，五粮液以元披露。系统将两笔金额统一换算为元，再计算差额。点击公式下方的金额，可以在右侧核对原表、单位和列名。

![展开营业收入差额公式，右侧对照美的集团 2024 年报 PDF 第 158 页的合并利润表](assets/screenshots/calculation-evidence.png)

</details>

<details>
<summary><strong>查看混合检索过程</strong> · 系统如何找到美的集团年报第 158 页？</summary>

在检索工作台输入“合并利润表 营业收入”，可以逐步查看关键词召回、向量召回、RRF 融合和 BGE 精排结果。本次检索返回 5 个证据块，首条命中第 158 页的营业收入行。

![检索工作台展示混合检索参数、各阶段候选数量和最终命中的营业收入行](assets/screenshots/hybrid-search.png)

</details>

> 截图来自本地运行的工作台。图表使用公开年报数据预置的示例会话。跨报告问答使用预设的模型响应，检索、单位换算、差额计算和证据核验均由系统实际执行。

## 技术亮点

| 技术层 | 模块与源码 | 核心设计 |
| --- | --- | --- |
| **RAG** | [文档解析](src/reportweave/rag/offline/parsing/) | PyMuPDF、可选 Docling、MinerU 结果导入、页眉清洗、跨页续表关联与表头继承 |
| | [切分与溯源](src/reportweave/rag/offline/chunking/) | 按章节切分正文、按行组切分表格、表格父块与核验行关联、PDF 页码与坐标定位 |
| | [索引构建](src/reportweave/rag/offline/indexing/) | PostgreSQL 双索引、BGE-M3 向量编码、HNSW / 精确检索、索引版本与清单校验 |
| | [财务事实检索](src/reportweave/rag/online/financial.py) | 结构化事实索引、[轻量本体](src/reportweave/domain/finance/ontology.py)与科目别名、报告年度与财年分离、[原报与重述披露核对](src/reportweave/application/verification/disclosures.py) |
| | [混合检索](src/reportweave/rag/online/report_search.py) | 指标别名扩展 → pg_search BM25 与 pgvector 并行召回 → RRF 融合 → BGE Reranker 精排 |
| | [检索并发与复用](src/reportweave/rag/online/resources.py) | GPU 推理互斥与数据库并发分离，可选按用户及授权范围隔离的排名缓存、同键并发请求合并 |
| | [证据组装](src/reportweave/rag/online/context/) | 可引用证据优先保留、同章节邻块扩展、按块 ID 去重、组内恢复原文顺序 |
| **Agent** | [问题理解（QU）](src/reportweave/application/verification/llm.py) | Pydantic / JSON Schema 任务契约、指代消解、复合需求拆解、财年与来源年报分离 |
| | [Agentic RAG](src/reportweave/agent/runtime/loop.py) | ReAct 循环、自主选工具与调整检索策略、按证据缺口补查、满足条件时提前交付 |
| | [工具调用](src/reportweave/agent/tools/) | Function Calling、参数校验、执行预算、重复调用防护，可选独立只读检索并行与有序回执 |
| | [上下文工程](src/reportweave/agent/context/) | 动态 Token 预算、工具回执长度预估、长回执按需卸载与回读、原始证据独立保留 |
| | [混合记忆](src/reportweave/agent/memory/) | 主任务与最近焦点分离、会话 BM25 与向量融合、时间衰减、MMR 多样性排序、历史按需展开 |
| | [反思与纠错](src/reportweave/application/verification/reflection.py) | 基于核验反馈调整策略、对照原问修订任务、保留已核验事实、局部补交与替换 |
| | [自主探索与程序核验](src/reportweave/application/verification/) | Agent 自主选证、增量提交，程序核对来源、口径和单位，开放式回答补充语义评审 |
| | [故障处理与预算](src/reportweave/reliability.py) | 按故障类型重试、检索通道降级、熔断与半开探测、模型用量预占、未确认调用保护 |
| **业务层** | [权限与数据隔离](src/reportweave/application/authorization/) | RBAC 功能权限与知识库 ACL 分离、文档版本级过滤、历史来源追踪、交付前复核权限 |
| | [财务计算](src/reportweave/domain/finance/) | 报表行取值、跨期可比性校验、Decimal 单位换算与公式计算、计算结果回链至原始操作数 |
| | [异步任务](src/reportweave/application/execution/) | 有界队列与抖动退避、PostgreSQL 租约与跨 Worker 接管、步骤检查点、证据回读与重新鉴权、预算接续、幂等提交、协作取消、SSE 断线重连 |
| | [问答与知识库工作台](web/src/) | Vue 3、TypeScript、ECharts、图表与原文引用联动、可视化 RAG 配置与索引管理 |
| | [可观测性](src/reportweave/observability/) | OpenTelemetry、OpenInference、Phoenix 链路追踪、Token 与费用统计、失败归因 |

## 系统架构

```mermaid
flowchart TB
    subgraph offline["年报入库"]
        PDF["年报 PDF"] --> Archive["文档登记与版本归档"]
        Archive --> Parse["解析与表格校验"]
        Parse --> Chunks["证据块与原页定位"]
        Chunks --> Index[("PostgreSQL · 词法、向量与财务事实索引")]
    end
    subgraph online["授权问答"]
        UI["Vue 3 工作台"] --> API["FastAPI · 认证和知识库授权"]
        API --> Jobs["后台问答 · 幂等受理与租约调度"]
        Jobs --> QU["授权记忆选择与问题理解"]
        Jobs -.->|SSE 进度与重连| UI
        QU --> Agent["ReAct Agent · 自主选择工具"]
        Agent --> Search["关键词与向量检索 · 融合与重排"]
        Search --> Agent
        Agent -->|增量提交证据| Verify["程序核验与财务计算"]
        Verify -->|缺证或冲突| Agent
        Verify -->|按需语义评审| Commit["再次鉴权与原子提交"]
        Commit --> Answer["回答、表格、图表与原页引用"]
        Answer -->|鉴权读回| UI
    end
    Index --> Search
    Chunks --> Verify
    Jobs <--> DB[("业务库 · 任务、检查点与会话记录")]
    DB --> QU
    Agent -.->|预占与回执| DB
    Commit --> DB
```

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

默认从检索到的原文和表格行取证。对包含财务事实索引的清单，可在 `.env` 将 `RW_FINANCIAL_MODE` 设为 `facts` 或 `ontology`，分别启用结构化查行或加入科目概念匹配。排名缓存与同批只读工具并行默认关闭，配置见 [.env.example](.env.example)。

### 4. 启动问答工作台

在第一个终端启动服务。下例关闭可选的 Phoenix 追踪。

```powershell
$env:RW_API_ORIGIN = "http://127.0.0.1:5173"
$env:RW_TRACE_ENABLED = "0"
uv run --no-sync uvicorn reportweave.interfaces.api.app:app --env-file .env --host 127.0.0.1 --port 8000 --workers 1
```

服务就绪后，在第二个终端启动前端。

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health/ready
npm.cmd --prefix web run dev -- --host 127.0.0.1
```

打开 [问答工作台](http://127.0.0.1:5173)，使用管理员账号登录并按提示改密。创建知识库、关联年报并为员工授权。浏览器使用的地址须和 `RW_API_ORIGIN` 一致。

使用 [RAG 工作台](http://127.0.0.1:5173/rag) 提交新的索引构建时，另开终端运行 `uv run --no-sync reportweave index-worker`。日常问答可复用已有索引。

**已有部署升级**　先暂停受理并排空旧 Worker，备份业务库，运行 `uv run --no-sync alembic upgrade head` 后再启动同版本服务。后台问答支持租约到期后的有限接管。已确认的步骤可复用，结果未知的模型调用会停止自动重发。

## 测试与构建

```powershell
uv run --no-sync pytest -q
npm.cmd --prefix web test
npm.cmd --prefix web run build
```

依赖真实数据库、模型或专用环境的测试按配置启用。
