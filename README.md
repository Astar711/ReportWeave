# ReportWeave v1.0.0

面向 A 股年报跨期核验的 Agentic RAG 项目。当前语料覆盖贵州茅台、五粮液、美的集团和格力电器 2023–2025 年的 12 份年报。每条证据块绑定归档版本和 PDF 原页，便于核验金额、年度、单位及报表口径。

## 系统概览

ReportWeave 面向单企业知识库。管理员创建员工、管理知识库并授权。员工可以查询年报、比较跨期指标，并从回答和图表回到归档 PDF 原页核对证据。

| 模块 | 已实现能力 |
| --- | --- |
| 离线与在线 RAG | PDF 解析、表格行校验、SQLite FTS5 与 Qdrant 混合检索、RRF 融合和 BGE 重排 |
| Agent | 手写多轮工具调用、上下文预算、目录与正文证据分离、财务核验及修复 |
| FastAPI 与工作台 | PostgreSQL 会话和权限、后台调度、SSE 进度重连、Vue 3 多会话与证据追溯 |
| 可观测性 | OpenTelemetry、OpenInference、Phoenix 追踪，失败归因、Token 统计和单题回归 |

[年报评估](docs/evaluation.md)保留 80 题历史集与 300 题主评估集，可执行检索对照、Agent 回放与离线重评。详见 [设计规格](docs/SPEC.md)、[开发记录](docs/TASKS.md)、[后端导读](docs/BACKEND_GUIDE.md) 和 [可观测性指南](docs/OBSERVABILITY.md)。

## V1 优化基线

系统 **v1.0.0** 使用 [V2 题库](evaluation_data_v2/) 和 DeepSeek V4 Flash。后续优化以这次首跑为准。[基线分析](docs/baseline-v2.md) · [指标与逐题结果](baselines/v1.0.0/)

| 指标 | 首跑结果 |
| --- | --- |
| 独立检索 Top 5 | 233/248 题证据齐全（93.95%），事实召回率 96.03%，P95 0.844 秒 |
| Agent 端到端 | 210/300 通过（70.00%），87 题失败，3 题执行异常 |
| Agent 已评分样本 | 210/297 通过（70.71%），P95 34.625 秒 |
| 模型调用 | 1,799 次，291 题有完整费用统计，合计约 0.72 美元 |

题库待人工复核。6 个金额阻断项涉及补充金额误判和跨年列报差异，原分数保留。80 题历史集用于旧版回归。新实验使用单独目录，注明题库、评分器和语料版本。

## 首次配置

在仓库根目录准备 Python 3.12、uv、Node.js、npm 和 Docker Desktop。仓库不含模型权重、年报原件、现成索引、账号或密钥。

```powershell
uv sync --locked --inexact
npm.cmd ci --prefix web
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

填写本地 `.env` 的 `RW_DB_PASSWORD` 和 `DEEPSEEK_API_KEY`。按下方离线流程准备年报和索引，按 [在线检索配置](configs/online.toml) 准备精排模型。脚本默认复用仓库同级的 `.venv-reportweave-cuda`，其中需安装与本机设备匹配的 PyTorch 和 Transformers。可选的 Phoenix 初始化步骤见 [部署指南](docs/OBSERVABILITY.md)。

```powershell
docker compose up -d --wait postgres
.\.venv\Scripts\python.exe -m alembic upgrade head
uv run --no-sync reportweave accounts create admin 管理员
# 使用上一条命令返回的用户 UUID 初始化首位管理员
uv run --no-sync reportweave accounts bootstrap-admin <用户UUID>
```

首次登录后由管理员关联年报版本、创建员工并分配知识库。真实问答会向 DeepSeek 发送提问及相关上下文，请确认资料允许外发。

## 启动工作台（Windows PowerShell）

适用于本机已配置好 CUDA、DeepSeek、前端依赖、12 份年报索引和 Phoenix 的环境。日常启动无需重新解析或建索引。先打开 Docker Desktop，等引擎就绪，再从仓库根目录打开两个 PowerShell 终端。

**终端 1 · 启动数据库、检索、追踪和 FastAPI**

```powershell
# 从仓库根目录运行
docker start reportweave-qdrant
docker compose --env-file .env --env-file .env.phoenix --profile observability up -d --wait postgres phoenix
.\.venv\Scripts\python.exe -m alembic upgrade head
$env:RW_API_ORIGIN = "http://127.0.0.1:5173"
.\scripts\api.ps1
```

首次加载模型可能较慢。等终端出现 `Application startup complete` 后保留窗口。若只体验问答且尚未配置 Phoenix，将上面的 Compose 命令换成 `docker compose up -d --wait postgres`，并在启动 API 前执行 `$env:RW_TRACE_ENABLED = "0"`。

**终端 2 · 检查后端并启动前端**

```powershell
Set-Location web
Invoke-RestMethod http://127.0.0.1:8000/health/ready
npm.cmd run dev
```

确认 `ready` 为 `True` 后打开 [问答工作台](http://127.0.0.1:5173)，用已有员工账号登录。请保持浏览器地址与 `RW_API_ORIGIN` 一致，不要换成 `localhost`。真实问答会调用 DeepSeek 并产生费用。

在 [Phoenix](http://127.0.0.1:6006) 的 ReportWeave 项目中查看 `chat.task`。登录与排障见 [可观测性指南](docs/OBSERVABILITY.md)。两个终端分别按 Ctrl+C 可停止前后端，Docker 服务会继续运行。

若启动时报 Qdrant 502，可运行 `curl.exe --noproxy "*" http://127.0.0.1:6333/collections` 检查直连。项目对本机 Qdrant 自动绕过系统代理，修改后需重启后端。

## 离线资料处理与索引构建

需要 Python 3.12+ 和 uv。将年报 PDF 放入 `data/reports/2023-2025/`，从项目根目录运行：

```powershell
uv sync --locked
uv run reportweave ingest
uv run reportweave parse "文档版本ID"
uv run reportweave chunk "清洗后的JSON路径" --archive-config configs/ingest.toml
```

将示例参数替换为实际值。`parse` 默认使用 PyMuPDF，首轮六份年报使用了 MinerU 的结构化输出。配置与交付格式见 [全局 Spec](docs/SPEC.md) 和 [解析方案](docs/modules/parsing.md)。

构建向量索引时，在运行 CLI 的 Python 环境准备 PyTorch 和 Transformers，并将本地 BGE-M3 模型目录及 `cpu` 或 `cuda` 设备写入 [index.toml](configs/index.toml)。启动本地 Qdrant，将 `/qdrant/storage` 挂载到工作区目录以保留索引，然后运行：

```powershell
reportweave index
reportweave index-audit "构建清单路径" --output artifacts/index_audit/report.json
```

`index` 默认读取 `artifacts/chunks/` 内的切分产物，完成后打印构建清单路径。`index-audit` 按清单只读核对输入哈希、两路索引覆盖、报告范围过滤和归档 PDF 页码。`--output` 可选，指定一个尚未存在的文件。更多入口见 [评估文档](docs/evaluation.md)。

## 测试

```powershell
uv run pytest -q
```

年报、模型权重、数据库和生成的评估报告保存在本地工作区。

## 在线检索与真实问答

在项目根目录运行。当前工作区的 PowerShell 入口复用相邻的 `.venv-reportweave-cuda` 和项目 `.venv`（均为 Python 3.12）。使用单一环境时需要项目依赖、PyTorch 与 Transformers，可直接用 `reportweave` 替换脚本。先启动建库时使用的 Qdrant，保留原版本清单、原块和本地 BGE-M3。

```powershell
./scripts/online.ps1 search "经营计划完成情况 营业总收入" 000858 2024 --limit 5
./scripts/online.ps1 search-audit
./scripts/online.ps1 chat-online "五粮液2024年年报中经营计划实际完成的营业总收入是多少亿元？"
./scripts/online.ps1 trace <run_id> --online
```

- 本机 CLI 身份可读所选清单里的全部年报，默认读取 `artifacts/indexes/active.txt`，也可传 `--index 版本ID`。无指针且多份清单时须显式选择。该身份仅用于本地演示。只有 `chat-online` 使用 .env 的 DeepSeek 配置，会向模型发送问题与检索内容并产生费用。每次启动是独立会话。
- [在线配置](configs/online.toml) 默认两路各 30、RRF 留 20、本地精排。将 BAAI/bge-reranker-v2-m3 的 safetensors、配置与分词文件放在 Git 忽略的 `artifacts/models/bge-reranker-v2-m3/`。本次权重 SHA-256 为 `d9e3e081faff1eefb84019509b2f5558fd74c1a05a2c7db22f74174fcedb5286`。模型只从本地加载。`search --no-rerank` 可做对照，运行异常不会被当成零命中。
- `search-audit` 输出逐题 JSON 行。命中要求同一可引用块含目标数值并覆盖标注 PDF 页。首轮可能包含模型预热及原文缓存开销，不能直接用先后两次耗时推断加速比。

### 表格行证据

绑定归档的切分流程会自动核验支持的报表。已有产物可用以下命令另建版本，目录须尚未存在。切换前先确认巡检结果，旧版可用 `--index` 回查。

```powershell
./scripts/online.ps1 verify-rows artifacts/chunks/rows-next
$paths = (Get-ChildItem artifacts/chunks/rows-next/*.json).FullName
./scripts/online.ps1 index @paths
./scripts/online.ps1 index-audit artifacts/indexes/<版本ID>/manifest.json
./scripts/online.ps1 search-audit --rows --index <版本ID>
```

原表格继续用于定位。通过 PDF 同页校验的年度行独立入库，保留父块 ID 和原行坐标。引文为结构化渲染的行，分隔符和年度标签由程序补入。支持明确元单位的双年度表及部分合并与公司并列的四列利润表。四列表核对列位置后保留合并列千元原值及换算元值。没有明示币种时不推定币种。跨页、歧义和不完整行继续仅供定位。
