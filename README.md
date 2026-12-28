# ReportWeave

**面向企业知识库的 A 股年报问答系统。** ReportWeave 让 Agent 在授权范围内查找年报、补查证据，由程序核对财年、口径和金额并执行计算。用户可以从回答、表格和图表回到 PDF 原页。

[技术亮点](#技术亮点) · [系统架构](#系统架构) · [模块导航](#模块导航) · [快速启动](#快速启动) · [测试与构建](#测试与构建)

## 技术亮点

### 一次同比追问，如何避免取错基期？

> **用户**　五粮液 2025 年合并营业收入是多少？
>
> **追问**　按这份年报的比较列算同比增长率，列成表格。

2024 年的营业收入可能同时出现在 2024 年原报和 2025 年报的比较列中。两份年报的列报值可能有差异。“这份年报”决定了这次计算允许使用哪一个基期。

| 待核验事实 | 指标 | 财年 `year` | 来源年报 `report_year` | 用途 |
| --- | --- | ---: | ---: | --- |
| `f1` | 合并营业收入 | 2025 | 2025 | 本期 |
| `f2` | 合并营业收入 | 2024 | 2025 | 基期 |

1. **把问题转成可校验的任务。** [问题理解（QU）](src/reportweave/application/verification/llm.py)用 Pydantic 生成的 JSON Schema 约束模型输出。[任务契约](src/reportweave/domain/requirements.py)声明两项事实、运算方向和表格要求。Agent 自主选择检索步骤，同一行的两列可以一次取齐。
2. **让模型选择证据，由程序读取金额。** 命中已核验的结构化报表行时，Agent 只需提交事实 ID 和证据编号。[证据绑定](src/reportweave/application/verification/submission.py)按财年回填金额。[行级核验](src/reportweave/application/verification/evidence.py)检查科目、口径、单位和原页定位，防止将“营业总收入”当成“营业收入”。
3. **先判可比性，再计算。** 两期重述状态均未知时，需从本期报表同一行核实两期金额，才能按该表披露口径计算同比。程序用 [Decimal](src/reportweave/domain/finance/comparison.py) 换算单位并计算增长率。若只能找到上年原报中的数值，系统保留已核实的事实并说明缺证。

**证据齐了，还需要再调一次模型吗？** 默认策略下，Agent 可以为当批年报检索指定 `if_complete`。当整批检索都明确允许提前交付、调用成功且结构化证据齐全时，[服务端可以直接组装候选答案](src/reportweave/application/verification/verifier.py#L187)，通过核验后结束本轮。若用户还追问“为什么变化”，[ReAct 循环](src/reportweave/agent/runtime/loop.py#L465)可以继续查找经营分析和附注。

### 从检索到交付的工程设计

| 工程问题 | 实现与取舍 |
| --- | --- |
| **同一科目在多份年报中反复出现，如何防止串引？** | 先将[授权文档与索引清单求交](src/reportweave/application/knowledge/report_scope.py)，再限定报告版本。PostgreSQL 上的 pg_search 与 pgvector 分别做关键词和向量召回，RRF 按名次融合，BGE 精排。候选 ID 只从[当前报告的块映射](src/reportweave/rag/online/report_search.py)回读。 |
| **多项取数中只有一项出错，是否要全部重做？** | [增量提交](src/reportweave/application/verification/submission.py)保留已通过的事实绑定，允许 Agent 补交缺项或替换错项。替换前先移除旧绑定，防止修正失败后继续沿用旧值。分析结论与补充引文每次重新提交。 |
| **长工具回执占满上下文，如何保留核验依据？** | [预算分配器](src/reportweave/agent/context/allocation.py)根据待取证来源数和已观察到的检索回执长度 P90，估算下一批输入开销。[模型视图](src/reportweave/agent/context/evidence_views.py)可缩短长回执并按需回读，核验器仍使用完整原文。 |
| **用户临时换公司，随后又说“上一年”，指的是谁？** | [指代消解](src/reportweave/agent/memory/focus.py)区分主任务和最近焦点。[历史搜索](src/reportweave/agent/memory/managed.py)逐条展示候选问题，按需读取对应回答。若最近来源已失效且没有其他明确线索，系统会要求澄清，避免把追问套到更早的公司上。 |
| **浏览器断线重试，会不会再次触发模型调用？** | 后台任务用 [幂等键](src/reportweave/application/execution/job_scheduler.py)识别重复提交。数据库写入进度前校验[执行租约与取消状态](src/reportweave/infrastructure/database/repositories/job_progress.py)，[SSE](src/reportweave/interfaces/api/streaming/progress_stream.py) 按事件序号补发进度。重连时继续观察原任务，获取结果时再次鉴权。 |

<details>
<summary>从自动化测试查看关键边界</summary>

| 场景 | 对应测试 |
| --- | --- |
| 年度列错位、合并与母公司四列并排、比较列金额冲突 | [报表行核验](tests/test_row_evidence.py) |
| 仅供定位的材料被当成数值证据、替换失败后错误复用旧值 | [增量证据提交](tests/test_submission.py) |
| 同批检索中部分调用失败、上一批的提前交付许可失效 | [结构化行快速交付](tests/test_row_delivery.py) |
| 长回执压缩后回读、原始证据保持不变 | [上下文证据视图](tests/test_evidence_views.py) |
| 来源撤权后的指代消解、按历史金额选择口径 | [记忆焦点](tests/test_memory_focus.py) · [历史回读](tests/test_history_expansion.py) |
| 任务重放、取消、结果读取前撤权 | [后台任务 API](tests/api/test_jobs.py) |

</details>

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

## 模块导航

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
