# ReportWeave 开发记录

[后端源码导读](BACKEND_GUIDE.md) · [重构映射](#业务命名与职责重构) · [联调与复测](#联调与复测) · [FastAPI 五阶段](#fastapi-与用户登录开发记录) · [工作台三阶段](#前端工作台开发计划) · [可观测性](#agent-可观测性) · [年报问答评估](#年报问答评估) · [离线 RAG](#rag-离线任务与完成记录) · [Agent](#agent-工具与运行时) · [在线 RAG](#rag-在线实现与学习顺序) · [待办](#待办)

设计约束见 [SPEC](SPEC.md)。本页记录文件变更与验收证据。源码路径相对 `src/reportweave/`，配置、测试与迁移路径相对项目根目录。

## 项目进度

| 顺序 | 阶段 | 交付与验收 | 状态 |
| --- | --- | --- | --- |
| 1 | RAG 离线 | 完成资料接入、解析、切分和索引构建。六份目标年报可重复入库，检索记录可回链原页。 | 首轮完成 |
| 2 | Agent | 实现 Loop、工具协议、上下文、运行状态及事件。以模拟工具验收连续调用、失败和预算终止。 | 模拟验收完成 |
| 3 | RAG 在线 | 六份年报正文检索、重排对照、真实问答与跨年引用。 | 首版完成 |
| 4 | FastAPI | 接入登录、授权、限流、并发隔离与 SSE。 | 五阶段已实现 |
| 5 | 前端 | Vue 工作台支持多会话、计算和图表追溯、原文阅读、员工与知识库管理。 | 3/3 完成 |
| 6 | Agent 可观测性 | 问答链路、失败归因、用量与评估样本。 | 3/3 首版已实现 |
| 7 | 年报问答评估 | 共享原页事实，检索与 Agent 分层评分、对照回归。 | 3/3 首版已实现 |
| 8 | 按需优化 | 根据失败样例和消融实验选择增强方案。 | 待开发 |
| 9 | LangChain 迁移 | 保留手写基线，同题回归。 | 待开发 |

## 年报问答评估

目录为 `src/reportweave/evaluation/`，保留已有 online.py 小样本审计。

- [x] 第一阶段。题库 `dataset.py` 的 extract_facts、build_cases、build、load，`assist.py` 的 paraphrase。执行 `runners.py` 的 capture、run_search、run_agent，`rag/online/report_search.py` 增加可选排名采集。题库放在 evaluation_data/。
- [x] 第二阶段。`grading.py` 的 supports、retrieval_scores、cited、derived_errors、grade_turn、invalid_candidate、grade，独立核对证据、金额、计算、展示、权限及多轮。`assist.py` 的 judge 辅助定性复核。
- [x] 第三阶段。`experiment.py` 的 run、rescore 固定版本与断点，`report.py` 的 summarize、write_report、compare 输出分组与回归，`__main__.py` 的 main 提供命令行。`tests/test_annual_evaluation.py` 覆盖评分与执行边界。

验收记录见[评估指南](evaluation.md)。默认 pytest 316 通过、66 跳过，其中新增 20 项通过。六份 PDF 重建与已存标注一致。58 题真实检索对照已跑完，K=5 时完整命中从 51 题上升到 54 题。另用 DeepSeek 验证一条待审改写及 5 道 Agent 题，4 题通过。已验证离线重评与配对比较。语义复核仅做模拟测试。

- [x] 核验器与行为评估。新增 `evaluation/verifier_audit.py` 的 probes、confusion、audit 及 verify 命令。新增 `trajectory.py` 的 inspect_calls、assess_turn、aggregate。由 grading.grade 和 report.summarize 接入运行与重评，runners.measure_judge 隔离评审费用。新测试 `tests/test_trajectory_audit.py`，默认回归 323 通过、66 跳过。
- [x] 首轮受控核验误拦 0/16，误放 0/144。已有 agent-scenarios 快照共四轮，里程碑 12/13，修复成功 2/3。旧 agent-smoke 两轮缺动作明细，不纳入参数分母。
- [x] [全量 DeepSeek 基线 V1](baseline-v1.md)。80 题、88 轮、487 次真实模型请求，68 题通过，12 题未交付。快照副本离线重评结果一致。
- [ ] 人工复核 80 题及等价原页，补充独立盲测题。优化前优先核对非数值问题契约和单金额题多次修复，保留原始 V1。
- [ ] 回归 text-01 的人名误入金额字段问题；排查 text-04、05、06、08 的茅台负责人原文排名。保留当前基线，修复后再同题比较。

### 评估配置与扩容准备

- [x] `infrastructure/companies.py` 的 companies、company_names 读取企业注册表，`interfaces/runtime.py` 的 build_chat 支持注入题库企业名称。
- [x] `evaluation/sources.py` 的 inputs、extract_facts 读取清单并核对原页和比较列。`generation.py` 的 build_cases 展开规则和数值变异。`dataset.py` 的 build、load、validate_bank 管理版本、来源与事实划分。
- [x] `experiment.py` 的 select_versions 限定报告范围，`runners.py` 传递权限和来源，`grading.py` 按题库检查目录、事实和分析题，`report.py` 按标签汇总，`verifier_audit.py` 从事实构建探针。
- [x] `__main__.py` 支持指定配置、题库与筛选条件，`assist.py` 支持生成待审分析题草稿。DeepSeek 草稿仅做模拟测试。
- [x] `tests/test_evaluation_configuration.py` 覆盖新企业、指标、年份缺口和索引变化等。默认测试 328 通过、66 跳过。V1 重建文件逐字节一致，核验探针 160 条。原快照副本离线重评 68 通过、12 失败，逐题状态与错误一致，原件校验和未变。
- [ ] 按[扩容步骤](evaluation.md#扩容步骤)准备新原件和标注，单独生成并审核新版题库，再跑真实评估。

### V2 首轮扩容

- [x] 系统 v1.0.0 冻结 300 题优化基线。检索与 Agent 的清单、指标和精简逐题结果见 [baselines/v1.0.0](../baselines/v1.0.0/)，80 题旧基线保留。

- [x] 从巨潮资讯网新增美的集团和格力电器 2023 至 2025 年年报共 6 份，原件共 12 份。出处及哈希见 configs/evaluation-v2/downloads.json。sources.py、grading.py 和 verifier_audit.py 适配合并与公司四列千元表、人民币元及附注编号。
- [x] 运行 `python -m reportweave.evaluation build evaluation_data_v2 --config configs/evaluation-v2`。57 条事实，300 题（L1 73、L2 114、L3 113，含 45 道数值变异题）。450 条受控核验探针通过，32 项评估测试通过。
- [x] MinerU 新增 6 份、1,578 页。登记 6 份新原件并复用原有 6 份，使用 evaluation/parsing/audit.py 清洗巡检，报告在 artifacts/expansion/clean/report.md。按 section:500、overlap:40、rows:8 切分。
- [x] 首轮 verify-rows 在新增资料上未提取到金额行。parsing/table_provenance.py 保留可选文字坐标，chunking/rows.py 的 income_rows 复核编制单位双列和合并、公司并列四列表。原表保留为定位用途，千元原值和元换算值同时保留。tests/test_row_evidence.py 覆盖错列、缺列、年度、单位和口径。artifacts/chunks/rows-v5 共 14,997 块，含 138 条核验行，45 个金额事实均匹配对应原页。
- [x] 已切换默认索引 9152279c12f046caa8cdd63be02fe84a，保留旧版本 b1b1d32e1df3448491e06898a4bddf58。SQLite FTS5、Qdrant 各 14,997 条，24 组过滤和 24 条回链抽检通过。逐份营业收入检索 Top 5 最终上下文 12/12 通过。见 artifacts/expansion/audit.json 与 search/metrics.json。默认回归 334 通过、66 跳过。
- [x] [V2 全量真实评估](baseline-v2.md) 已完成首跑，独立检索 233/248，Agent 210/300，含 3 个执行异常。原始快照及校验和已核对。
- [ ] 人工审核题库和千元四列表引用，复核 6 个金额阻断项，单独复测 3 个异常，优先处理错误前提判断和负责人题未交付。

## 业务命名与职责重构

2026-12-20。承接 12 月 19 日的应用层分组，本轮进一步拆开授权、问答与执行控制。下文开发记录按现有路径索引，旧名只用于迁移对照。数据库表、历史迁移和前端 HTTP 契约不变，旧 Python 导入路径不再保留。

| 原入口 | 当前文件与职责 |
| --- | --- |
| `identity/auth_service.py`、`user_service.py` | `application/identity/authentication.py` 验证登录，`user_management.py` 处理账户运维与员工管理。 |
| `identity/access_service.py` | `application/authorization/access_policy.py` 鉴权与授权范围，`role_management.py` 角色分配及最后管理员保护，`knowledge_grants.py` 处理库授权。 |
| `knowledge/knowledge_base_service.py`、`report_service.py` | `application/knowledge/library_management.py` 管理资料归属，`report_reader.py` 读取原文，`report_scope.py` 构建可用范围。 |
| `chat/chat_service.py`、`conversation_service.py` | `application/conversation/history.py` 会话与重放，`turn_workflow.py` 串联准入和执行，`turn_execution.py` 负责单轮推理，`turn_persistence.py` 复核与写回。 |
| `chat/request_scheduler.py`、`task_service.py` | `application/execution/job_scheduler.py` 调度和续租，`job_control.py` 受理、查询及显式取消，`progress_replay.py` 分页补发和过期清理。 |
| 数据库 `repositories/access.py`、`conversations.py` | `role_assignments.py` 与 `knowledge_grants.py` 分管角色和授权。`conversations.py` 保留会话元数据，`conversation_turns.py` 处理轮次存取。 |
| `chat_requests.py`、`chat_events.py` | `models/jobs.py` 映射旧表，`repositories/job_queue.py` 管理准入、执行权和任务定位，`repositories/job_progress.py` 追加与读取公开阶段。 |
| API `routes/auth.py`、`admin.py`、`chat_tasks.py` | `routes/authentication.py`、`employees.py`、`permissions.py`、`jobs.py` 分别处理认证、员工、授权、后台任务。 |
| API `schemas.py`、`task_schemas.py` | `schemas/` 下的 `base.py`、`authentication.py`、`employees.py`、`knowledge_bases.py`、`conversations.py`、`answers.py`、`jobs.py` 分开维护输入及响应。 |
| API `streaming.py` | `streaming/sse.py` 编码，`answer_stream.py` 管理旧 POST 回答流，`progress_stream.py` 订阅可重连的后台任务。 |
| RAG 目录下的五个 `service.py` | 离线 `ingest/report_import.py`、`parsing/document_parser.py`、`chunking/chunk_builder.py`、`indexing/index_builder.py`，在线 `online/report_search.py`。 |
| 前端各 `api.ts` 与 `taskManager.ts` | `authenticationApi.ts`、`conversationApi.ts`、`jobApi.ts` 封装各自接口，`jobProgress.ts` 负责订阅、重连与去重。 |

**验收**。隔离 PostgreSQL 和 Chrome 全量 331 通过、2 项可选测试跳过。另跑本地 CUDA、BGE、Qdrant 和真实年报索引 1 通过，生成模型使用替身。前端 5 项通过，类型检查和生产构建通过。新旧 OpenAPI JSON 结构一致。对照 [SPEC](SPEC.md#业务命名与职责边界) 与 [后端导读](BACKEND_GUIDE.md)。

## 联调与复测

目录证据传递已修复。verification/evidence.py 的 collect_directory 核对本轮成功回执与授权范围，verifier.py、judge.py 和 llm.py 单独传递并解释 report_directory。diagnosis.py 读取目录条数。test_answer_verifier.py 覆盖重复、空、缺失、异常和越权目录。默认测试 296 通过，66 跳过，未调用真实模型。

### 本轮结果

| 范围 | 验证结果 |
| --- | --- |
| 迁移 | 本地开发库由 `0004` 升至 `0005`，`alembic check` 无差异。隔离库另测旧用户保留和重复升级。 |
| 回归 | 开启 `RW_DB_TEST=1`，326 项通过、2 项可选联调跳过。本地检索联调另行通过。 |
| HTTP | 真实 Uvicorn 连接在模型返回前收到进度。主动关闭连接后触发取消，阻塞线程退出才释放名额，历史无迟到答案。 |
| 跨进程 | 独立 Python 子进程连接同一临时库，验证重复请求、会话队首、租约过期、接管与旧执行者拒写。未做多 GPU Worker 长时压测。 |
| 本地全链路 | `tests/api/test_local_stack.py` 单独通过。开户、首次改密、重新登录、角色与库授权、真实 BGE / FTS5 / Qdrant 检索、SSE、普通接口重放、撤权和退出。生成模型和交付判定为测试替身。 |
| 外部模型 | 第五阶段未调用 DeepSeek。单独启用的 `tests/api/test_live.py` 需要外部模型授权与费用，不能把本地联调当成真实回答质量验收。 |

### 启动与检查

首次部署参考 `.env.example` 设置本地凭据。已有卷沿用初始化密码，禁止把令牌写入脚本或日志。启动 API 前确认本地 Qdrant、发布清单、CUDA 模型和模型服务配置可用。

```powershell
docker compose up -d --wait postgres
.venv\Scripts\alembic.exe upgrade head
.venv\Scripts\alembic.exe check
.\scripts\api.ps1
```

默认单进程监听 `127.0.0.1:8000`。访问 `/docs` 和 `/health/ready`。写请求携带匹配的 Origin 与 `X-Requested-With: ReportWeave`。HTTPS 同源部署设置 `RW_API_ORIGIN`。切换发布版本后重启进程。

### 隔离数据库测试

在项目根目录执行。数据库账号需要创建临时库的权限，夹具结束时清理随机测试库。两个可选联调默认关闭。

```powershell
$env:RW_DB_TEST = '1'
.venv\Scripts\python.exe -m pytest -q --tb=short -p no:cacheprovider
```

本地检索联调使用与 `scripts/api.ps1` 相同的 CUDA 解释器、缓存和导入路径，设置 `RW_LOCAL_STACK=1`、`HF_HUB_OFFLINE=1`，单独运行 `tests/api/test_local_stack.py`。不需要外部生成模型。

## FastAPI 与用户登录开发记录

[设计总表](SPEC.md#fastapi-与用户登录五阶段计划) · [数据库](#第一阶段单企业业务数据库) · [账户](#第二阶段账户与登录) · [授权](#第三阶段角色与数据授权) · [普通问答](#第四阶段-fastapi-接入-agent) · [调度与 SSE](#第五阶段并发与流式问答)

| 阶段 | 迁移 | 当时的回归记录 |
| --- | --- | --- |
| 1 | `0001` | 281 项通过，含 7 项 PostgreSQL 测试，验证容器重启保留数据。 |
| 2 | `0002` | 292 项通过，含 15 项数据库测试，覆盖改密、禁用与并发登录。 |
| 3 | `0003` | 308 项通过，覆盖角色、授权、原页渲染及最后管理员保护。 |
| 4 | `0004` | 318 项通过。真实茅台年报问答曾返回 503，复测通过，原因未定位。验证非空引用、原页 PNG 与历史一致性，未校验金额。 |
| 5 | `0005` | 见[本轮结果](#本轮结果)。 |

首次管理员通过本机 `reportweave accounts create 用户名 显示名` 建立，再执行 `reportweave accounts bootstrap-admin <用户UUID>`。密码在交互提示中输入。后续账户管理支持启用、禁用和重置密码。

### 第一阶段单企业业务数据库

#### 部署与连接管理

- [x] **本地部署**。新增 `compose.yaml`，PostgreSQL 16 仅绑定本机端口，配置健康检查和持久化卷。用 `.env.example` 声明参数，在 `pyproject.toml` 和 `uv.lock` 记录依赖。
- [x] **配置与连接**。建立 `infrastructure/database/__init__.py`。`infrastructure/database/settings.py` 的 `DatabaseSettings.load` 合并本地配置和进程环境，校验端口、连接数和超时。`infrastructure/database/connection.py` 的 `Database` 创建 Engine 和 Session 工厂，限制连接池上限，关闭时释放空闲连接。

#### 领域对象、表映射与首次迁移

- [x] **账户**。`domain/users.py` 将只读 `User` 与认证专用 `Credentials` 分开。`infrastructure/database/models/users.py` 定义 `UserModel`，约束用户名唯一、哈希非空及账户状态。
- [x] **知识库**。`domain/knowledge_bases.py` 定义知识库快照和状态。`infrastructure/database/models/knowledge_bases.py` 映射知识库与文档关联，创建人和添加人引用用户表。用库 ID 和文档版本 ID 作联合主键，支持同一版本跨库复用。
- [x] **注册模型**。`infrastructure/database/base.py` 统一声明基类和约束命名。`infrastructure/database/models/__init__.py` 导入三个模型，确保 Alembic 能读取完整元数据。
- [x] **迁移 0001**。配置 `alembic.ini` 和 `migrations/script.py.mako`。`migrations/env.py` 使用项目连接或测试注入的连接。生成并审查 `migrations/versions/0001_users_and_knowledge_bases.py`，先建用户表，再建知识库和关联表。文档版本沿用现有清单，未建 `documents` 表。

#### 仓储与事务

- [x] **员工数据访问**。建立 `infrastructure/database/repositories/__init__.py`。`infrastructure/database/repositories/users.py` 实现账号创建、按 ID 或用户名查询、分页、凭据读取、状态与密码哈希更新及登录时间记录。创建时用 `flush()` 取得主键，外层事务统一提交。
- [x] **知识库数据访问**。`infrastructure/database/repositories/knowledge_bases.py` 实现创建、查询、编辑、归档和文档关联增删。`_active` 用行锁协调归档和添加操作。`list_document_version_ids` 仅合并指定有效库的版本，空范围返回空集。

#### PostgreSQL 集成验收

- [x] **隔离与迁移**。`tests/conftest.py` 创建随机测试库，注入隔离连接，结束后清理。`tests/database/test_migrations.py` 验证三张表、重复升级保留已提交用户和模型差异检查。
- [x] **用户约束**。`tests/database/test_users.py` 验证用户快照不含哈希、凭据更新、分页、禁用状态、重名和非法状态。
- [x] **关联与回滚**。`tests/database/test_knowledge_bases.py` 验证同库去重、跨库复用、移除隔离、空范围与归档保护。`test_atomic` 用无效创建者触发外键失败，再开会话确认此前创建的用户也已回滚。归档测试按顺序执行，尚未模拟双连接竞争。

### 第二阶段账户与登录

先通过可信管理终端和应用服务验收账户生命周期。管理命令依赖部署环境限制访问，CLI 自身不校验角色，普通员工无管理入口。第三阶段接入 RBAC 后再开放在线管理，第四阶段绑定 FastAPI、Cookie 和 CSRF 防护。首版不开放注册。

#### 凭据与登录会话

- [x] **密码与令牌**。新增 `infrastructure/security/passwords.py`，用 Argon2id 生成和校验密码哈希，统一处理错误凭据，支持校验后按需升级哈希。新增 `infrastructure/security/tokens.py`，生成高熵随机令牌，用 SHA-256 摘要查询。原始令牌只交给调用端，不入库、不写日志。更新 `pyproject.toml` 和 `uv.lock`。
- [x] **会话模型**。新增 `domain/auth.py` 定义可信身份、首次改密限制和认证错误。`infrastructure/database/models/auth_sessions.py` 映射登录会话 ID、用户外键、唯一令牌摘要、创建时间、绝对过期时间与撤销时间，建立按用户撤销所需索引。更新 `models/__init__.py`，新增 `migrations/versions/0002_auth_sessions.py`，验证从 0001 升级保留旧用户。
- [x] **数据访问**。新增 `infrastructure/database/repositories/auth_sessions.py`，支持创建、按摘要查询有效会话、撤销当前会话和用户全部会话。扩展同目录 `users.py`，支持锁定账户行后复核状态、密码哈希和首次改密标志。仓储不提交事务。

#### 应用服务与管理入口

- [x] **员工管理**。新增 `application/identity/user_management.py`，创建员工、重置临时密码、禁用和启用。重置后强制改密，重置或禁用与撤销全部登录会话同事务提交。启用不恢复旧凭证。新增 `interfaces/accounts.py`，在 `interfaces/cli.py` 注册受信任运维命令，隐藏输入密码，不通过命令行参数传入密码。
- [x] **认证流程**。新增 `application/identity/authentication.py`，实现登录、解析当前身份、改密、退出。先读凭据，释放连接后执行昂贵的密码校验，再用短事务锁定账户并复核凭据，更新登录时间并创建会话。每次解析都检查过期、撤销和账户状态。首次登录仅允许改密和退出，改密后撤销全部会话并重新登录。统一登录失败提示。通过 resolve_identity 单条关联查询检查会话和账户状态，认证通过才返回 caller_id。

#### 验收范围

- [x] `tests/test_auth_security.py` 验证密码哈希、错误密码和令牌摘要。`tests/database/test_auth_sessions.py` 验证过期边界、单会话退出、全量撤销和摘要唯一性。扩展 `tests/database/test_migrations.py` 验证增量迁移。
- [x] `tests/database/test_user_management.py` 验证重名、禁用与撤销原子性、启用后旧令牌失效。`tests/database/test_authentication.py` 验证首次改密、多端登录、错误凭据、伪造令牌及登录与禁用并发。`tests/test_accounts_cli.py` 验证管理命令不会回显密码或哈希。

### 第三阶段角色与数据授权

从有效登录会话解析允许的操作与文档版本。管理身份不自动获得资料读取权。

#### 权限模型与迁移

- [x] **权限契约**。新增 `domain/access.py`，定义操作码、内置角色、授权拒绝和只读授权结果。员工可问答及读原页，资料管理员可管理知识库和资料归属，系统管理员可管理用户及授权。用户可兼任多个角色，功能取并集。管理角色不自动获得资料阅读权。
- [x] **数据模型**。新增 `infrastructure/database/models/access.py`，更新同目录 `__init__.py`。新增 `migrations/versions/0003_access_control.py`，创建 roles、permissions、user_roles、role_permissions、knowledge_base_grants。首版固定内置角色映射，角色和权限码唯一，关联表用联合主键与外键。知识库授权记录授予人及时间，首版仅支持用户对库的读取许可。预置角色与权限映射，存量用户不自动提权。
- [x] **仓储**。新增 `infrastructure/database/repositories/role_assignments.py` 与 `knowledge_grants.py`，查询用户操作集合、显式授权库、角色及成员，支持幂等分配与撤销。复用 `repositories/knowledge_bases.py` 的有效库版本查询，新增事务内校验授权目标和操作者的方法。

#### 管理与鉴权服务

- [x] **授权服务**。新增 `application/authorization/access_policy.py`，从可信会话重新解析身份，检查账户、操作、有效库与文档范围。扩展 `application/identity/authentication.py` 的 authenticate_in，复用 `infrastructure/database/repositories/auth_sessions.py` 的事务内校验。只传 caller_id 无法检查当前登录是否已撤销。令牌不得进入模型、运行事件和日志。
- [x] **管理入口**。扩展 `interfaces/accounts.py` 提供受信任的首位管理员初始化命令，串行检查并拒绝重复初始化。扩展 `application/identity/user_management.py` 区分本机运维与在线操作。授权管理先验证操作者，再在同一事务改角色或知识库授权。防止并发移除或禁用最后一名有效系统管理员。记录操作者、目标、变更及结果，禁止自行扩大资料范围。
- [x] **资料管理**。新增 `application/knowledge/library_management.py`，检查管理权限，创建、编辑、归档知识库，校验现有文档版本并维护归属。复用既有归档和索引，不复制向量。本阶段显式指定有效库，资料管理员不得向自己可读的库加入自己不可见的文档。新增版本继承库授权，移除关联只影响该库。
- [x] **引用原页**。新增 `application/knowledge/report_reader.py`，按版本与页码重新验证当前可见范围、归档和页码边界，由服务端定位文件。禁止直接使用客户端路径。HTTP 交付留待第四阶段。

#### 接入现有问答链路

- [x] **运行范围**。在 `application/authorization/access_policy.py` 提供请求级解析器，绑定本次登录和实际检索器使用的 manifest。扩展 `application/conversation/turn_execution.py` 支持请求级校验，避免共享服务保存当前用户。出队后校验问答权限并生成 RunContext，复用 `application/knowledge/report_scope.py` 与有效索引取交集。复用 `agent/tools/report_tools.py` 按范围解析公司和年份，`rag/online/retrieval/hybrid.py` 向两路检索传入同一版本过滤条件。保留 `interfaces/online.py` 本地演示隔离，禁止线上回退到全量授权。
- [x] **运行中撤权**。在 `application/conversation/turn_execution.py` 通过请求级中间件包围模型和工具调用，执行前后复核授权，避免工具层把撤权当作普通错误继续推理，变更导致原范围缩小时中止本轮。写历史和交付前再次检查会话、操作、索引和来源，覆盖历史、工具结果、引用及待核验材料。来源不全时保守拒绝，失败不写记忆、不返回敏感状态。数据库短事务不得跨模型推理。

#### 验收

- [x] **检索前授权**。在 `tests/test_report_scope.py` 覆盖已授权但未索引、零块、已索引但未授权及版本不一致。在 `tests/database/test_authorized_chat.py` 断言越权目标不触发检索，合法目标的两路过滤条件一致，未授权高相关块不占召回名额。
- [x] 扩展 `tests/database/test_migrations.py`，新增 `tests/database/test_access_policy.py`，验证 0002 升级不提权、首位管理员初始化、角色叠加、默认拒绝、无权授权、最后管理员保护及撤权。
- [x] 新增 `tests/database/test_library_management.py`、`tests/database/test_report_reader.py`，覆盖跨库复用、归档、新增版本继承、旧引用重放、非法页码、跨用户原页访问。
- [x] 扩展 `tests/test_turn_execution.py`，复用 `tests/test_report_scope.py`，新增 `tests/database/test_authorized_chat.py`。两名员工使用同名会话，覆盖伪造身份、空授权、排队期间退出、工具调用间撤权、交付前撤权与索引切换，断言未授权资料不进入检索、返回值和后续历史。

### 第四阶段 FastAPI 接入 Agent

#### 服务装配与 HTTP 边界

- [x] 在 `pyproject.toml`、`uv.lock` 增加 FastAPI、Uvicorn 和测试客户端依赖。新增 `interfaces/api/app.py` 创建应用、注册路由和异常处理，`settings.py` 配置允许来源、Cookie 和部署环境，`lifespan.py` 负责启动与关闭。提供存活和就绪检查，依赖缺失不得回退到演示模式。
- [x] 从 `interfaces/online.py` 提取 `interfaces/runtime.py`，复用清单选择、open_search、模型、预算、提取器和核验器装配。确保检索器和清单版本一致。CLI 保留 local-online 与内存会话。API 使用 PostgreSQL、共享会话协调器及默认拒绝的授权入口。同步问答通过同步路由在线程池执行，避免事件循环阻塞，本地检索用进程锁串行访问，DeepSeek 的调用计数按轮隔离。
- [x] 新增 `interfaces/api/dependencies.py` 获取服务与请求凭证，`security.py` 管理 HttpOnly、生产 Secure、SameSite、过期和退出清理，以及写请求的来源和 CSRF 防护。登录入口按来源限制每分钟 10 次尝试（含成功请求）。新增 `errors.py` 映射认证、授权、资源不可见、校验、超时和依赖异常，避免回显令牌、密码、路径或内部轨迹。包目录补充 `__init__.py`。

#### 持久化与交付

- [x] 新增 `infrastructure/database/models/conversations.py`，注册到 `models/__init__.py`，新增 `migrations/versions/0004_conversations.py`。conversations 保存所有者与会话元数据，conversation_turns 按提交顺序保存问答、唯一 run_id、索引版本、授权来源、证据引用和可展示交付字段。复用现有 SessionTurn，区分来源未知与明确无来源。
- [x] 新增 `infrastructure/database/repositories/conversations.py` 按所有者查询会话，`conversation_turns.py` 分页和追加轮次；`infrastructure/database/session_store.py` 适配 SessionStore；`application/conversation/history.py` 管理会话创建、列表、历史和可见性。模型上下文有界加载，历史接口独立分页。旧授权失效时不得通过标题、预览、图表或待核验材料泄露内容。
- [x] 扩展 `application/conversation/turn_execution.py`、`application/authorization/access_policy.py`，让已核验回答和结构化交付一次落库。提交短事务内复核本次登录、所有权、权限与来源，协调并发撤权。持久化失败不返回成功，推理期间不占连接。历史读取复用同一可见性规则。

#### 路由与响应

- [x] 新增 `interfaces/api/schemas/` 下的 `base.py`、`authentication.py`、`conversations.py` 和 `answers.py`，定义请求与响应白名单，拒绝额外身份、权限和路径字段。新增 `interfaces/api/routes/authentication.py` 支持登录、当前身份、改密和退出，兼容临时密码会话。原始令牌只经 Cookie 交付。
- [x] 新增 `interfaces/api/routes/conversations.py`，实现创建、列出、查看历史和发送问题。调用 AccessPolicy.execute_authorized_turn，返回 run_id、交付状态、正文、引用、表格、图表、计算与脱敏待核验材料。新增 `routes/reports.py` 查询授权目录、详情和指定原页，复用 ReportReader，敏感响应禁用缓存。
- [x] 新增 `interfaces/api/routes/employees.py`、`routes/permissions.py` 与 `routes/knowledge_bases.py`，复用 EmployeeManagement、AccessPolicy 和 LibraryManagement 管理员工、角色、授权及已有归档版本。补齐受权限控制的管理列表查询，禁止暴露本机初始化入口。上传和资料类型映射作为独立入库任务跟踪。

#### 验收

- [x] 新增 `tests/api/conftest.py`、`test_lifespan.py`、`test_auth.py`、`test_admin.py`，验证依赖替换、资源关闭、Cookie、CSRF、首次改密、退出、禁用与越权。
- [x] 扩展 `tests/database/test_migrations.py`，新增 `tests/database/test_session_store.py`、`tests/api/test_conversations.py`、`tests/api/test_reports.py`。使用隔离 PostgreSQL 和两个客户端验证重启后追问、跨用户访问、运行中撤权、旧引用、提交失败与脱敏。模拟后端测试和真实模型、Qdrant 联调分开记录。

### 第五阶段并发与流式问答

建议按下面的调用顺序学习。对照 [SPEC 的请求生命周期](SPEC.md#第五阶段并发与流式问答) 和右侧测试，在同一条请求上观察每个边界。

| 顺序 | 文件与实现 | 对照测试 |
| --- | --- | --- |
| 1. HTTP 入口 | `interfaces/api/routes/conversations.py` 接受普通和流式 POST，解析可选幂等键。`interfaces/api/errors.py` 区分 409、429、503 与 504。 | `tests/api/test_concurrency.py` |
| 2. 应用生命周期 | `interfaces/api/settings.py` 设置限额和时间。`app.py` 创建调度器并在关停时等待任务退出。`lifespan.py` 校验迁移并在等待检索锁时检查取消。 | `tests/api/test_lifespan.py` |
| 3. 请求调度 | `application/execution/job_scheduler.py` 管理 Job、异步等待、专用线程池、定期续租、进度合并和取消。复用 `agent/runtime/guards.py` 的 CallControl，取入口与 Agent 截止时间的较小值。 | `tests/api/test_concurrency.py` |
| 4. 共享队列 | `infrastructure/database/models/jobs.py`、`models/__init__.py`、`migrations/versions/0005_chat_requests.py` 定义请求记录。`infrastructure/database/repositories/job_queue.py` 串行化准入、检查会话顺序与配额、拒绝过期写入。 | `tests/database/test_migrations.py`、`tests/api/test_multiworker.py` |
| 5. 业务交付 | `application/conversation/turn_workflow.py` 复核归属并注入取消信号与事件接收器，`turn_persistence.py` 原子写入轮次和任务状态，`history.py` 重放前重新鉴权。复用 AccessPolicy、TurnExecutor 和原有检索检查点。 | `tests/api/test_conversations.py`、`tests/api/test_local_stack.py` |
| 6. 客户端事件 | `interfaces/api/streaming/answer_stream.py` 编码白名单 SSE、发送心跳、断连取消。最终响应复用 `AnswerView`。 | `tests/api/test_streaming.py`、`tests/api/test_live.py` |

## 前端工作台开发计划

对应 [SPEC 三阶段与验收场景](SPEC.md#工作台三阶段计划)。三个阶段均已实现。Python 文件相对 `src/reportweave/`，下表中 `api/` 指 `interfaces/api/`，`db/` 指 `infrastructure/database/`。前端源码相对 `web/src/`，同一行同目录的文件省略重复前缀。

### 第一阶段 · 工程基础、身份与后台任务

已完成。原普通问答和 POST SSE 保持原有行为。工作台使用独立任务接口，首次改密前 me 仍返回 403，改密并登录后返回最新有效权限。

| 顺序 | Python 文件 | 职责 |
| --- | --- | --- |
| 1. 身份契约 | 修改 `api/routes/authentication.py`、`api/schemas/authentication.py`，复用 `db/repositories/role_assignments.py` | 为 me 声明响应模型，返回有效权限，区分首次改密与正常会话。 |
| 2. 任务存储 | 修改 `db/models/jobs.py`、`db/models/__init__.py`，新增 `migrations/versions/0006_chat_task_events.py` | 在原请求上增加公开任务标识和取消标记，定义事件表、任务与序号唯一约束及清理索引。兼容已有请求。 |
| 3. 共享读写 | 修改 `db/repositories/job_queue.py`，新增 `db/repositories/job_progress.py` | 登记任务时按会话和幂等键去重，续租检查取消，提交拒绝已取消任务。校验租约后追加脱敏事件，按游标分页读取和过期清理，答案沿用轮次存储。 |
| 4. 执行与订阅 | 修改 `application/execution/job_scheduler.py`、`application/conversation/turn_workflow.py`，新增 `application/execution/job_control.py`、`application/execution/progress_replay.py` | 调度器持有后台执行并检查取消。会话服务复核资料权限、原子提交。任务服务负责幂等提交、活动任务查找、结果鉴权、续订和停止。 |
| 5. HTTP 与 SSE | 新增 `api/routes/jobs.py`、`api/schemas/jobs.py`，修改 `api/streaming/progress_stream.py`，复用 `api/errors.py` | 创建、按会话找回、查状态与结果、订阅和取消。定义事件序号、心跳、终态、过期游标响应。新订阅断连仅释放订阅资源。 |
| 6. 装配 | 修改 `api/app.py`、`api/dependencies.py`、`api/settings.py`、`api/lifespan.py` | 注册路由、注入服务、配置保留期、启动清理与关停回收。复用 `api/routes/conversations.py` 原有问答入口。 |

- [x] **工程**。新增 `web/package.json`、`web/vite.config.ts`、`web/tsconfig.json`、`web/index.html`。用 `main.ts`、`app/App.vue`、`app/plugins.ts` 挂载 Router、Pinia 和 TanStack Query。
- [x] **网络与身份**。`shared/api/schema.d.ts` 由 OpenAPI 生成，`shared/api/http.ts` 处理凭据、CSRF 和错误，`shared/api/sse.ts` 解析事件。`features/auth/authenticationApi.ts`、`useSession.ts`、`LoginPage.vue`、`ChangePasswordPage.vue` 管理身份流程，`router/index.ts`、`router/guards.ts` 控制访问。
- [x] **最小闭环**。`features/conversation/conversationApi.ts` 创建会话，`features/chat/jobApi.ts` 封装任务接口，`jobProgress.ts` 管理游标、重连、去重与主动停止，`ChatPage.vue` 提交问题并展示终态。
- [x] **测试**。新增 `tests/api/test_jobs.py`、`tests/database/test_job_progress.py`，扩展 `tests/database/test_migrations.py`、`tests/api/test_multiworker.py`，回归 `tests/api/test_streaming.py`。用 `web/tests/jobProgress.spec.ts`、`web/tests/sse.spec.ts` 验证分片、刷新续订、重复提交、过期游标、跨进程取消与越权拒绝。

- [x] **补充文件**。`scripts/export_openapi.py` 离线导出 `web/openapi.json`，`web/src/styles.css` 提供共用样式。`tests/api/test_auth.py` 验证权限字段，`tests/api/test_workbench_browser.py` 与 `web/tests/browser.mjs` 驱动真实 Chrome，`tests/api/test_local_stack.py` 验证真实索引上的任务恢复及撤权。

#### 第一阶段验收与运行

- 本机开发库 `0005 → 0006`，`alembic check` 无差异。隔离 PostgreSQL 开启 `RW_DB_TEST=1` 和 `RW_BROWSER_TEST=1` 后全量 331 通过、2 跳过。Chrome 实测临时账号首次改密、重新登录、执行中刷新、恢复结果、第二轮停止及退出，两次提问仅调用模型两次。
- 单独启用 `RW_LOCAL_STACK=1`，本地 CUDA、BGE、Qdrant 与年报检索联调 1 通过。生成模型使用模拟响应，未启用外部模型测试。前端 `npm.cmd --prefix web test` 5 通过，`npm.cmd --prefix web run build` 类型检查与生产构建通过。
- 项目根目录两个 PowerShell 终端分别运行下列命令。开发来源必须精确匹配浏览器地址，Vite 代理 `/api` 至 8000。新环境先执行 `.venv/Scripts/python.exe -m alembic upgrade head` 和 `npm.cmd --prefix web ci`。

```powershell
# 终端一
$env:RW_API_ORIGIN = 'http://127.0.0.1:5173'
./scripts/api.ps1

# 终端二
npm.cmd --prefix web run dev
```

浏览器打开 http://127.0.0.1:5173 ，使用管理员创建的员工账号。接口变更后依次执行 `.venv/Scripts/python.exe scripts/export_openapi.py` 和 `npm.cmd --prefix web run schema`。浏览器测试需先构建，测试单独以随机本地端口托管打包产物。

### 第二阶段 · 多会话问答与证据阅读

| 顺序 | Python 文件 | 职责 |
| --- | --- | --- |
| 1. 会话与历史 | 复用 `api/routes/conversations.py`、`application/conversation/history.py`、`db/repositories/conversations.py` | 接入列表与分页历史，以 conversation_id 隔离会话、run_id 合并终态与历史。 |
| 2. 进度与回答 | 复用第一阶段 `api/routes/jobs.py`、`api/streaming/progress_stream.py` 及 `api/schemas/answers.py` | 进度来自事件流，已核验回答与待复核材料取自终态或历史。 |
| 3. 证据定位 | 复用领域类型，更新接口契约。`domain/answers.py`、`api/routes/reports.py`、`application/knowledge/report_reader.py` | 沿 Fact.citation 定位版本、块、页和摘录。按权限取 PNG，年报详情通过已有 ScopedReport 生成 OpenAPI 类型，报告年度从版本元数据取得，不用财年代替。 |
| 4. 后台任务摘要 | 扩展 `api/routes/jobs.py`、`api/schemas/jobs.py`、`application/execution/job_control.py`、`db/repositories/job_queue.py` | 一次查询本人相关会话的状态，避免后台会话各自建立 SSE。 |
| 5. 原问题恢复 | 扩展 `db/models/jobs.py`、`db/repositories/job_queue.py`、`application/execution/job_control.py`、`api/schemas/jobs.py` 和迁移 `migrations/versions/0007_pending_question.py` | 使用 pending_question 临时保存工作台问题，按任务归属恢复，完成、取消、失败及租约失效后清理，不写入进度事件。 |

- [x] **会话与布局**。`layouts/WorkbenchLayout.vue`、`stores/workbench.ts` 管理分栏和选中引用。`features/conversation/` 下扩展 `conversationApi.ts`，新增 `useConversations.ts`、`useMessageHistory.ts`、`ConversationList.vue`。进入时重新鉴权加载，沿用已有分页，不轮询历史。
- [x] **问答与进度**。`features/chat/` 下扩展 `ChatPage.vue`、`jobApi.ts`、`jobProgress.ts`，新增 `MessageList.vue`、`QuestionInput.vue`、`ExecutionTimeline.vue`、`AnswerView.vue`、`PendingReview.vue`。当前会话单订阅，后台摘要按需批查。乐观展示问题，切换保留，终态按 run_id 合并。
- [x] **上下文核验**。复核 `application/conversation/turn_execution.py` 的历史过滤和 `turn_persistence.py` 的提交检查，回归旧索引及撤权过滤。agent/prompts/system.py 增加最新年度、修订及跨期追问重新取证要求，真实模型执行效果待评估。
- [x] **证据阅读**。`features/visualization/FactTable.vue` 在轮次内选择事实。`features/evidence/` 新增 `CitationList.vue`、`EvidencePanel.vue`、`reportApi.ts`、`useReportPage.ts`、`ReportPage.vue`。按版本取摘录和授权 PNG，取消旧请求、拒收迟到结果、释放 Blob URL。
- [x] **测试**。扩展 `tests/api/test_reports.py`、`tests/api/test_jobs.py`、`tests/database/test_job_progress.py`、`web/tests/jobProgress.spec.ts`，新增 `web/tests/conversations.spec.ts`、`web/tests/evidence.spec.ts`。覆盖切换与刷新恢复提问、去重、授权隔离、过期清理、跨年同值和迟到图片。

- [x] **装配与兼容**。`api/lifespan.py` 校验迁移版本，`application/execution/progress_replay.py` 定期清理租约过期的原问题，`application/conversation/history.py` 从已授权轮次恢复成功提问。`web/src/app/App.vue`、`styles.css` 接入响应式分栏，`features/auth/useSession.ts` 在账号切换时清除草稿、订阅和选中证据。重新生成 `web/openapi.json` 与 `shared/api/schema.d.ts`。
- [x] **联调**。`tests/api/test_workbench_browser.py` 与 `web/tests/browser.mjs` 使用隔离库、模拟模型、21 条样本历史和两页测试 PDF。验证分页、从 2023 财年金额定位到 2024 年报第 2 页、刷新保留原问题、两个会话并发切换、结果不重复和主动停止。`tests/api/test_concurrency.py` 只匹配最新用户消息，避免系统提示词影响首问阻塞条件。

#### 第二阶段验收结果

2026-12-20。本地开发库升级至 0007，Alembic 检查无模型差异。沿用第一阶段运行命令。开启 RW_DB_TEST 与 RW_BROWSER_TEST 后 332 通过、2 个可选用例跳过。另行运行本地 CUDA、BGE、Qdrant 及真实年报索引联调 1 通过，未调用外部生成模型。前端 Vitest 10 通过，vue-tsc 与 Vite 生产构建通过。

### 第三阶段 · 财务追溯与企业管理

| 顺序 | Python 文件 | 职责 |
| --- | --- | --- |
| 1. 计算契约 | 新增 `domain/calculations.py`，修改 `application/answering/assembler.py`、`charts.py`、`application/workflows/cross_period_check/rules.py` | 定义计算 ID、运算、操作数事实 ID、结果与单位。计算时同步生成记录和兼容文字，图表按序列及点位输出来源 ID。 |
| 2. 核验与回放 | 修改 `application/verification/evidence.py`、`verifier.py`、`application/conversation/turn_persistence.py`、`api/schemas/answers.py` | 核验操作数、单位、结果与点位引用。实时和历史共用扩展契约，旧轮次缺少结构化记录时按空列表读取。 |
| 3. 员工与权限 | 为 `api/routes/employees.py`、`api/routes/permissions.py` 补充响应类型，复用 `application/identity/user_management.py`、`application/authorization/access_policy.py` | 连接员工管理、角色分配与库授权。测试管理权限和阅读权限相互独立。 |
| 4. 库与资料 | 修改 `api/routes/knowledge_bases.py`、`api/schemas/knowledge_bases.py`、`application/knowledge/library_management.py`、`db/repositories/knowledge_bases.py` | 补齐管理详情、归档状态和关联版本分页查询。授权选择器只取必要字段。复用创建、修改、归档、关联与移除接口。 |

- [x] **财务追溯**。`features/visualization/FinancialChart.vue`、`CalculationDetail.vue`、`resolveSource.ts` 将点位映射至本轮事实或计算，复用第二阶段证据面板。
- [x] **企业管理**。`features/administration/employeeApi.ts`、`UsersPage.vue`、`AccessEditor.vue` 管理员工及授权。`features/knowledge/libraryApi.ts`、`KnowledgeBasesPage.vue`、`DocumentBindings.vue` 管理库与版本关联。
- [x] **关键节点权限检查**。`features/auth/useSession.ts`、`pageAccess.ts`、`app/App.vue`、`router/guards.ts`、`router/index.ts`、`features/chat/ChatPage.vue` 复用任务与工作台状态清理。重新聚焦时刷新权限，联调重新打开会话、重新订阅任务、读取结果及访问原页时的后端鉴权。确认失权后清理相关缓存、关闭对应订阅和证据预览，验证仍有其他授权路径的资料可正常访问。
- [x] **测试**。扩展 `tests/test_answer_assembler.py`、`tests/test_charts.py`、`tests/api/test_workbench_browser.py`、`web/tests/browser.mjs`，新增 `tests/api/test_workbench_access.py`、`web/tests/traceability.spec.ts`、`web/tests/access.spec.ts`。覆盖增长率双向追溯、旧轮次兼容、多库授权和跨账号隔离。

- [x] **公共能力**。`features/administration/useManagement.ts`、`PageControls.vue` 共用提交、刷新与分页。`shared/api/http.ts` 为 PATCH、PUT、DELETE 补齐防跨站请求头。`features/chat/AnswerView.vue` 按需加载 ECharts。通过 `scripts/export_openapi.py` 与 `npm run schema` 同步契约。
- [x] **存储兼容**。复用已有轮次交付 JSON，保留计算说明。即使没有表格也可按事实 ID 找回两个操作数。无需数据库迁移，旧轮次不补猜来源。

#### 第三阶段验收结果

2026-12-20，开启 `RW_DB_TEST=1`、`RW_BROWSER_TEST=1` 运行全量 pytest，335 通过，2 跳过（本地 BGE / Qdrant 索引与 CUDA 真实模型）。隔离 PostgreSQL、FastAPI 和无头 Chrome 联调使用预置历史及模拟模型，验证增长率点位到基期 PDF、创建知识库、关联版本、创建员工、授撤权、停用账号及原有多会话流程。浏览器用例退出时撤销临时管理员角色，避免影响最后管理员保护测试。前端 `npm test` 15 项通过，`npm run build` 通过。按需加载的图表包约 521 kB，触发 Vite 体积提示。

#### 工作台回答与展示优化

- `agent/prompts/system.py`、`application/conversation/turn_execution.py` 与 `application/verification/llm.py` 约束回答结构和业务提示。`application/answering/reader_text.py` 在交付组装与历史读取时清理内部术语，保留原始记录。`application/verification/evidence.py` 在金额核验时处理 Markdown 强调符号。
- `web/src/features/chat/answerMarkdown.ts` 与 `AnswerView.vue` 渲染受限 Markdown，兼容旧年报目录，禁用模型提供的 HTML、外链和图片。通过前端单测检查历史样例与安全边界，浏览器联调检查强调、列表和原页回链。

## Agent 可观测性

| 阶段 | 实现位置与主要函数 | 功能 |
| --- | --- | --- |
| 1 | `observability/tracing.py` 的 `configure`、`shutdown`、`span`、`observed`、`begin_task`、`finish_task`，`job_scheduler.py` 的 `submit`、`_run`，`hybrid.py` 的 `hybrid_retrieve` | 本地 Phoenix、批量导出、任务与线程上下文传播和故障隔离 |
| 2 | `observability/tracing.py` 的 `decision`、`failure`，`job_queue.py` 的 `register`、`abandon`，`agent/runtime/loop.py` 的 `run_agent`，核验器、检索器、交付及工作台 | 任务关联、规则事件、归因、终态与安全提示 |
| 3 | `observability/usage.py` 的 `record_usage`、`model_call`，`infrastructure/deepseek.py` 的 `_request`，`scripts/trace_cases.py` 的 `export_case`、`compare` | 按请求计费、人工复核样本、离线对照与回归 |

按 [六项设计决策](SPEC.md#六项设计决策) 分三阶段验收，实现顺序与复测命令见 [可观测性学习与排障](OBSERVABILITY.md)。

- [x] **追踪基础与任务生命周期**。部署 Phoenix，接入脱敏导出和任务关联。覆盖 job_scheduler.py、hybrid.py 两处线程池，验证两会话并发不串链，重连不重复执行，平台离线仍可交付。核对脱敏导出和 14 天默认策略。
- [x] **业务链路与失败定位**。覆盖模型、工具、检索、核验、修复与交付。以“我能查看哪些年报”为回归题，分别模拟评审拒绝、评审异常和核验通过后写入失败。验证三种原因可区分，权限提示准确，修复成功保留前序失败。
- [x] **用量与评估衔接**。模拟缓存、失败重试、用量缺失和分时价格边界。使用模拟目录题对照两份回答并验证授权范围变化时阻止回放。

### 逐文件学习顺序与验收

| 阶段 | 具体入口 | 阅读重点 |
| --- | --- | --- |
| 1 | `compose.yaml`、`scripts/setup_phoenix.py` 的 `setup/provision`、`interfaces/api/lifespan.py` 的 `production` | 独立库、凭据、镜像锁定、Provider 生命周期 |
| 1 | `observability/tracing.py` 的 `task_scope/cli_task`、`application/execution/job_scheduler.py` 的 `_submit/_admit/_execute` | 提交协程与后台根节点，线程切换和排队时间 |
| 1 | `interfaces/api/routes/jobs.py` 的 `subscribe`、`application/execution/progress_replay.py` 的 `read_after`、`application/conversation/history.py` 的 `replay` | 订阅和重放均关联原运行，不重复执行 |
| 2 | `migrations/versions/0008_task_trace.py`、`infrastructure/database/models/jobs.py`、`infrastructure/database/repositories/job_queue.py` | 原运行与失败尝试独立关联，入队和终态事务 |
| 2 | `application/conversation/turn_workflow.py` 的 `register_job/execute_turn`、`turn_execution.py` 的 `_load_history/recheck`、`application/verification/requirements.py` 的 `extract_requirements` | 登录、权限、上下文与需求提取 |
| 2 | `agent/runtime/loop.py` 的 `_run_loop/_execute_tool_calls`、`rag/online/report_search.py` 的 `__call__`、`rag/online/retrieval/hybrid.py` | 模型逻辑轮次、工具回执、双路召回、融合、重排与证据 |
| 2 | `application/verification/evidence.py` 的 `check_evidence/check_lineage/check_amounts`、`judge.py` 的 `ModelJudge.__call__`、`application/conversation/turn_persistence.py` 的 `commit` | 规则与独立评审、失败修复和交付事务 |
| 2 | `application/execution/job_control.py` 的 `failure_hint/snapshot`、`interfaces/api/schemas/jobs.py`、`web/src/features/chat/ChatPage.vue`、`observability/diagnosis.py` 的 `diagnose/read_spans` | 工作台安全提示、任务编号与维护人员只读排障 |
| 3 | `infrastructure/deepseek.py` 的 `_send`、`observability/usage.py` 的 `estimate`、`scripts/trace_cases.py` 的 `report_scope/publish/run_case` | 实际 usage、价格上下界、Phoenix 数据集、隔离实验 |

2026-12-21，Alembic 已升级至 0008，check 无漂移。全量运行启用数据库、浏览器和 Phoenix 测试，358 通过，3 跳过。另用 CUDA 环境单独启用本地索引测试，1 通过。剩余两项真实 DeepSeek 付费测试未运行。前端 18 通过，生产构建通过。新增 `tests/api/test_task_tracing.py`、`tests/test_trace_usage.py`。本地 Phoenix 23.2.0 收到并返回模拟完整问答 Trace，已核对数据库默认保留规则，未等待实际到期。成功上传一条独立空授权模拟题并读回数据集计数。离线归因不推断接入前的历史失败。

## RAG 离线任务与完成记录

- [x] [资料接入](modules/ingestion.md)。自动发现并识别六份年报，已验证识别冲突处理、重复导入和版本保留。
- [x] [数据解析](modules/parsing.md)。首轮完成，后续完善见[待办](#待办)。
- [x] [文档切分](modules/chunking.md)。六份年报已生成首轮证据块。表格待核验项保留定位用途，切分策略的检索效果随后续索引对照评估。
- [x] [索引构建](modules/indexing.md)。首版 6,533 条，后续增加 117 行证据，合计 6,650 条。

### 资料接入

- [x] **准备项目和配置**。创建 `pyproject.toml`、生成 `uv.lock`，用 `configs/ingest.toml` 配置首批扫描目录、SQLite 和原件归档位置。
- [x] **定义身份并验证识别**。实现 `domain/documents.py` 和 `rag/offline/ingest/identify.py`。六份 PDF 的证券代码、报告年度和文档类型已核对。文件名与正文冲突时会返回待核实。
- [x] **登记版本和归档原件**。实现 `infrastructure/document_store.py`。已验证相同内容复用版本、内容变化新增版本、旧版本原件仍可读取。
- [x] **串联接入服务**。实现按哈希查版本和 `rag/offline/ingest/report_import.py`。六份真实年报首次新增六份，重跑全部复用，正文识别调用为零。测试覆盖改名冲突、内容更新和归档恢复。
- [x] **提供命令入口**。通过 `interfaces/cli.py` 读取配置、调用接入服务并展示结果。使用实际命令入口验证首轮新增六份、重跑复用六份。

首轮交付给解析模块的是**文档版本 ID 和归档 PDF 路径**。

### 数据解析

- [x] **定义输出和接口**。已实现 `domain/parsed_documents.py` 和 `rag/offline/parsing/parser.py`。手工样例已验证块结构可从 JSON 读回，PyMuPDF 基线可读取实际 PDF 并返回文本块和表格块。
- [x] **跑通解析服务**。实现 `rag/offline/parsing/document_parser.py`，用手工解析器验证归档校验、JSON 保存与读回，以及解析失败时保留已有产物。
- [x] **实现基础清洗和通用巡检**。实现 `cleaning.py` 和 `inspection.py`。五粮液 2025 年报第 6、56、57 页已串跑「解析 → 巡检 → 清洗 → 复查」，清洗移除 3 个重复页眉，8 个表格块逐项一致。
- [x] **串联批量清洗与巡检**。MinerU 2.7.6 和 Docling 已完成六份年报批次。首轮采用 MinerU 的[清洗巡检结果](parsing_audit/mineru_continuations/report.md)，解析缺口见[问题页索引](parsing_audit/mineru_continuations/findings/index.html)。
- [x] **接入命令入口**。在 `interfaces/cli.py` 增加 `parse` 子命令，支持 PyMuPDF 基线和导入 MinerU 结构化结果。已使用五粮液 2023 年报的归档版本验证 JSON 写出及读回，并验证未知版本返回失败。

交付给切分模块的是**带文档版本 ID 和原文位置的结构化 JSON**。

### 文档切分

- [x] **定义统一证据块**。已在 `src/reportweave/domain/chunks.py` 定义 Chunk 和表格内容。用真实年报验证正文及跨页续表可写入并读回 JSON，继承表头和数据单元格可分别回到原页，并校验数据单元格与证据块来源页一致。
- [x] **实现切分入口**。在 `src/reportweave/rag/offline/chunking/chunker.py` 提供 `chunk_document()`，接收清洗后的 `ParsedDocument` 和策略配置，按文档顺序组织正文与表格。已用五粮液 2025 年报及测试策略验证顺序、续表上下文传递和 ID 稳定性。
- [x] **实现正文候选策略**。在 `src/reportweave/rag/offline/chunking/text.py` 实现定长切分和章节内切分。用跨页片段与五粮液 2025 年报验证来源、块长上限和重复切分稳定性。
- [x] **实现表格候选策略**。已实现整表与连续行组，携带校准后的表格元数据、检索文本和原页。六份年报分别生成 1,418 个整表块和 2,484 个行组块，行组默认按 8 行，遇跨行合并格可延长。五粮液 2025 年报第 57 页续表的表头和数据页分别核验。
- [x] **实现切分服务**。在 `src/reportweave/rag/offline/chunking/chunk_builder.py` 读取并校验清洗后 JSON，调用切分入口并原子写出产物。已用六份年报验证产物读回和重复运行稳定性，并模拟写入失败验证旧产物保留。
- [x] **接入命令入口**。已在 `interfaces/cli.py` 增加 `chunk`，可选择正文和表格策略。用五粮液 2025 年报验证产物读回、两种策略组合及无效参数提示。
- [x] **运行首轮切分对照与人工抽检**。抽检正文与表格的粒度，核对年度、金额、单位、原页和跨页续表关系。
  - 已提供六份年报的[切分抽检 HTML](chunking_audit/samples.html)，可在同一原页切换正文和表格策略。[评估入口](evaluation.md)
  - 已加入年报标题层级、检索文本附章节路径和表格 token 预算候选。在 256 数据行 token 预算下，六份年报产生 2,756 个表格块，其中 41 个不可分行组超预算。继续对照证据完整性和检索效果。
  - 已接入解析及切分 TOML、同章节正文重叠、确认归属的表格说明合并，并用 PDF 文字层核验 MinerU 合并表的部分行出处。见[来源复核抽检](chunking_audit/source_review.html)。
- [x] **绑定归档版本并验证回链**。切分时用登记库验证正式版本 ID 或唯一匹配 PDF 哈希。六份年报的 6,533 个块已写入 `artifacts/chunks/`，全部来源页在归档 PDF 范围内，并用两条已核验金额验证坐标能够回查原文。

语义切分和父子块随后续对照实验接入。Late Chunking 在向量编码阶段评估。切分模块向索引交付带来源的统一证据块。

### 索引构建

- [x] **定义索引版本和构建清单**。已实现 `domain/indexes.py`，记录输入产物、策略快照、两路索引位置和覆盖量。已验证 JSON 往返及记录数不一致时拒绝生成清单。
- [x] **跑通关键词索引**。已实现 `rag/offline/indexing/lexical.py` 和 `infrastructure/fts_store.py`。用五粮液 2024 年报的 1,063 个证据块验证关键词命中、BM25 排序、公司及版本范围过滤、批量回滚和归档原页回链。
- [x] **跑通向量索引**。已实现 `rag/offline/indexing/embedding.py` 和 `infrastructure/vector_store.py`。BGE-M3 权重位于 `artifacts/models/bge-m3/5617a9f61b028005a4858fdac845db406aefb181/`，通过 `.venv-reportweave-cuda` 在 RTX 5050 上编码。Qdrant v1.20.3 通过容器 `reportweave-qdrant` 监听 `127.0.0.1:6333`，数据持久化至 `artifacts/qdrant/storage/`。已用五粮液 2024 年报的 9 个抽样块验证入库、重试、范围过滤和原页回链。
- [x] **串联构建和版本发布**。已实现 `rag/offline/indexing/index_builder.py`。两路 ID 和记录数均核对后才发布清单。已用同一切分产物验证重复构建生成独立版本，并注入编码失败验证旧清单保留。
- [x] **接入命令入口并验收六份年报**。扩展 `infrastructure/settings.py` 和 `interfaces/cli.py`，接入 `configs/index.toml` 和 `index` 命令。在 RTX 5050 上构建全量索引，并重新打开索引核对六份报告的过滤和回链。见[首轮构建清单](../artifacts/indexes/24a51d7caa88434fbaf38ff548baf1c8/manifest.json)。
- [x] **提供只读索引巡检**。`index-audit` 以构建清单为输入，校验两路覆盖、报告过滤和 PDF 回链。首轮两路各 6,533 条、12 个过滤分组和 12 个回链样本均通过。见[本地巡检报告](../artifacts/index_audit/24a51d7caa88434fbaf38ff548baf1c8.json)。

构建服务同时供 CLI 和后续实验台调用。记录实际输入范围、策略参数、耗时和产物位置，供样本与全量运行复现。

## Agent 工具与运行时

### 工具与运行状态

- [x] **定义运行上下文和状态**。已在 `agent/runtime/state.py` 定义 `RunContext` 和 `RunState`。授权按归档版本 ID 表达。已验证上下文不可修改、非法预算和计数被拒绝、结束状态必须有原因，以及模型可从 JSON 读回。
- [x] **定义搜索工具契约**。已在 `agent/tools/contracts.py` 定义搜索参数、带出处的返回结果和错误格式，验证了空结果、JSON 往返及非法参数拒绝。
- [x] **统一解析授权范围**。在 `application/knowledge/report_scope.py` 取固定索引版本内的文档与授权版本的交集，复用 `DocumentStore` 读取身份。仅纳入有索引块的年报全文，同公司同年多份授权全文报冲突。6 项单测通过，真实目录按全量、单份、空授权分别返回 6、1、0 份。
- [x] **实现目录查询**。在 `agent/tools/contracts.py` 补充目录契约，在 `agent/tools/report_tools.py` 实现 `list_reports`。按公司汇总授权年度，验证无需搜索正文即可列全公司，空目录不泄露未授权信息。
- [x] **实现正文搜索**。在同一模块实现 `search_report_content`，查询最多 512 字符，序列化结果最多 32,000 字符。只向检索服务传入授权版本和查询参数，复核返回版本。保留已有章节、表头、单位和出处，区分可引用证据与仅供定位的材料。
- [x] **注册和测试**。在 `agent/tools/registry.py` 按运行绑定授权和服务，验证两个工具的模型可见 Schema、跨运行隔离和调用 ID 回填。覆盖正常命中、空结果、非法参数、越权、返回越界和服务异常。越权不触发检索，错误只返回分类和脱敏说明。

### Agent Loop 的文件开发顺序

- [x] **实现执行循环**。在 `agent/runtime/loop.py` 用 LangChain Core 实现 `run_agent()`，复用 `runtime/state.py` 和 `tools/registry.py`。绑定工具后，由 `_invoke_model()` 调用模型，`_execute_tool_calls()` 执行已注册的工具。每次调用前检查预算，按调用 ID 回填结果，模型不再请求工具时返回候选答案。
- [x] **验证多轮决策**。在 `tests/test_agent_loop.py` 定义根据工具结果响应的模拟模型。覆盖直接回答、仅查目录、连续调用、失败后调整策略和预算耗尽。同题分别提供完整与缺项证据，验证停止、定向补查及仍缺证时说明局限。

### 运行事件、执行控制与提示词

- [x] **接入同步中间件**。在 `agent/runtime/middleware.py` 定义调用上下文和中间件链，覆盖整次运行、模型调用与单次工具调用。按注册顺序进入，逆序退出。
- [x] **记录运行事件**。在 `agent/runtime/events.py` 定义模型调用、工具执行与运行结束事件。用 `run_id` 串联事件，按轮次与调用 ID 关联工具、耗时、命中文档和块 ID。通过 `tests/test_runtime_events.py` 验证异常、预算终止、事件脱敏和运行隔离。
- [x] **统一执行控制**。在 `agent/runtime/guards.py` 集中管理循环里的预算检查，补充有限重试、取消、超时和重复调用保护。同步客户端仍需配合超时与取消。
- [x] **组织系统提示词**。在 `agent/prompts/system.py` 定义工具选择、按需补查、引用和缺证说明规则。模拟测试验证默认注入、覆盖和多轮证据传递。真实模型的工具选择与抗注入效果待评估。

### 上下文工程与会话记忆的文件开发顺序

会话记忆决定下一次提问可以继承哪些信息，上下文构建决定每次调用模型实际发送什么。先解决单次运行中的历史增长，再接入跨轮追问。
- [x] **计算输入预算**。新增 `agent/context/budget.py`。由调用方提供模型窗口、输出预留、安全余量和可替换的 Token 计数方法。计入消息格式与工具 Schema 开销。用 `tests/test_context_budget.py` 覆盖临界值、中文长表和必需内容超限。参考编码计数标为估算，预估增长仅用于预警。目标模型计数和动态分配见 [SPEC](SPEC.md#上下文预算与压缩策略)。
- [x] **组装模型上下文**。新增 `agent/context/builder.py`。接收完整历史和可选会话记录，返回独立的消息列表。优先保留当前系统指令、用户问题、最近完整工具交互和相关证据。按一条 AIMessage 及其全部 ToolMessage 成组取舍，压缩时保留调用 ID、版本、页码、表头、单位和用途。必需信息仍超限时明确停止，禁止静默截断财务数据。
- [x] **接入手写循环**。修改 `agent/runtime/loop.py`，每次调用模型前构建输入视图，保留 `RunResult.messages` 的本次原始轨迹。用 `tests/test_context_builder.py` 和已有循环测试验证短历史无损、长历史不越界、多工具回执不拆散、早期关键证据可追溯及超限时不调用模型。
- [x] **定义会话存储**。新增 `agent/memory/session.py`，先集中定义会话轮次、存储接口和有界内存实现。按 `caller_id + session_id` 隔离，每轮关联独立 `run_id`，记录用户问题、可交付回答及证据引用与授权来源。排除旧系统指令、原始工具消息和异常堆栈。用 `tests/test_session_memory.py` 验证归属、容量、清空、并发写入及重复提交。
- [x] **串联多轮问答**。新增 `application/conversation/turn_execution.py`。每次提问重新构建授权范围，读取会话并复核权限和索引版本，无法确认可见性的旧问答整轮排除。调用 Loop 后仅提交可交付轮次，失败或取消不写入有效记忆。用 `tests/test_turn_execution.py` 验证“查五粮液 2024 年营收 → 那上一年呢？”、切换公司、撤权、换索引和跨用户隔离。同一协调器内按会话排队，核验函数由应用注入。模拟模型验证上下文传递，真实指代消解另行评估。

首版采用确定性选择和内存存储。确需跨进程恢复时再实现 SQLite 存储；长会话评估显示关键事实持续丢失时，再比较模型摘要与按需检索记忆。暂不建立跨会话用户画像。

### 应用层验收

#### 业务核验与反馈机制

- [x] **任务要求契约**。新增 `domain/requirements.py`，定义 `TaskRequirements`。保留用户原话，分别记录事实、比较、交付要求、开放式语义和歧义。用 `tests/test_requirements.py` 验证公司、期间与指标正确绑定，Agent 可修订探索子目标但不能覆盖用户约束。
- [x] **基础回答契约**。新增 `domain/answers.py`，定义候选回答、关键结论与逐项引用。用 `tests/test_answers.py` 验证普通回答、带证据的回答与缺证说明。
- [x] **核验结果契约**。新增 `application/verification/contracts.py`，定义通过、补查、拒绝及具体缺项。用 `tests/test_verification_contracts.py` 验证状态与反馈一致。
- [x] **需求提取与动态修订**。新增 `application/verification/requirements.py`，从原问和已授权历史按需提取并归一化要求，记录来源与修订理由。在 `tests/test_requirements.py` 覆盖追问、歧义和新增、撤销子目标。
- [x] **证据核验**。新增 `application/verification/evidence.py`，复用 `RunResult.tool_exchanges()` 核对文档版本、块 ID、出处与用途。用 `tests/test_evidence_verification.py` 覆盖伪造引用、越权、仅供定位和引用存在但无法支撑结论的情形。
- [x] **综合核验**。新增 `application/verification/verifier.py`，定义 `AnswerVerifier` 接口与默认实现，按任务组合检查。用 `tests/test_answer_verifier.py` 验证可选项未完成仍可交付、关键结论缺证需补查、完成子目标却遗漏原问。
- [x] **同一运行内补查**。修改 `application/conversation/turn_execution.py` 注入核验器并控制交付与记忆提交。修改 `agent/runtime/loop.py`、`agent/runtime/guards.py`、`agent/runtime/state.py`，保留运行 ID、截止时间、调用预算和重复保护，限制补查轮数并检测无进展。更新 `tests/test_turn_execution.py`、`tests/test_agent_loop.py`、`tests/test_guards.py`，覆盖补查成功、拒绝、无进展、预算耗尽和取消。未通过的回答不得写入记忆。
- [x] **反馈上下文**。修改 `agent/context/builder.py` 和 `agent/prompts/system.py`，保留必要候选内容、缺项与工具配对，由模型自主决定补查路径。更新 `tests/test_context_builder.py` 和 `tests/test_system_prompt.py`，验证裁剪后仍能识别缺项，缺证时说明局限。
- [x] **跨期专项规则**。新增 `application/workflows/cross_period_check/rules.py`，仅在相关任务中核对财年、期间、单位、报表口径及重述。用 `tests/test_cross_period_rules.py` 验证可比、不可比与缺证情形。
- [x] **独立模型评审（按需）**。新增 `application/verification/judge.py`，综合原问、动态子目标、回答和证据评审开放式分析。用 `tests/test_answer_verifier.py` 验证模拟评审及调用条件。
- [x] **DeepSeek 接入**。在 `infrastructure/deepseek.py` 适配聊天与工具调用，`application/verification/llm.py` 提供结构化需求提取和独立评审。运行 `reportweave chat-live` 使用真实 API 与模拟年报，按调用阶段报告用量。可通过 `--no-extract`、`--no-judge` 分别关闭。默认测试用 `tests/test_deepseek.py` 模拟 HTTP，不消耗 API 额度。

#### 结构化回答与图表

- [x] **回答组装**。扩展 `domain/answers.py` 的表格与图表契约，新增 `application/answering/assembler.py`，在 `application/conversation/turn_execution.py` 交付经核验的文本、表格和引用。更新 `tests/test_answers.py`，新增 `tests/test_answer_assembler.py`，验证结论可回链至年报版本、页码和原块。
- [x] **图表配置**。新增 `application/answering/charts.py`，模型遵循用户指定图型或自主选图，程序校验字段、单位和来源，用同一份表格数据生成 ECharts 配置。用 `tests/test_charts.py` 验证字段缺失、单位冲突与数据不足。

#### 运行记录与审计追溯

- [x] **事件与查询接口**。扩展 `agent/runtime/events.py`，复用 `EventSink` 记录核验、补查与交付结果。新增 `observability/run_store.py`，定义按调用者与 `run_id` 查询轨迹的接口。更新 `tests/test_runtime_events.py` 验证事件顺序、关联和脱敏。
- [x] **持久化**。新增 `observability/sqlite_run_store.py`，保存脱敏轨迹及证据引用。用 `tests/test_run_store.py` 验证重启后可回查、不同调用者相互隔离。

### 手写 Agent 验收

在项目虚拟环境执行 `reportweave chat-demo`，用 `reportweave trace <run_id>` 回查本地演示轨迹。可加 `--scenario trim`、`revoke`、`timeout` 或 `cancel`，后两种预期返回非零退出码。数据均为模拟值。
- [x] **CLI 联调与手写版验收**。扩展已有 `interfaces/cli.py`，新增 `interfaces/chat_demo.py`，新增 `tests/test_chat_cli.py`。用模拟模型和检索服务跑通多轮提问、选工具、补查、交付和按 `run_id` 回查。覆盖上下文裁剪、撤权、超时和取消，保留正常与异常用例作为迁移基线。

## RAG 在线实现与学习顺序

- [x] **契约与原文**。`rag/online/contracts.py`、`context/chunk_reader.py`。校验清单、目录、摘要、版本、数量与块 ID。
- [x] **查询与召回**。`query/processor.py`、`retrieval/hybrid.py`、`fusion.py`。复用建库分词和编码，FTS5 与 Qdrant 同范围并行召回，按名次融合。
- [x] **精排与组装**。`retrieval/reranker.py`、`context/expansion.py`、`assembler.py`。本地 BGE 精排、正文邻块、证据用途与工具 JSON 预算。
- [x] **应用接入**。`report_search.py`、`interfaces/online.py`、`interfaces/cli.py`。注入现有 SearchService，支持真实检索、问答和轨迹回查。
- [x] **首轮验证**。`tests/test_online_search.py` 与 `evaluation/online.py`。六道明确给出章节或口径的定位题，两种配置均首位命中 6/6。DeepSeek 跨年样例两次搜索、一次修正，引用五粮液 2023、2024 年报 PDF 第 22、21 页。
- [x] **表格行证据**。`rag/offline/chunking/rows.py` 从归档 PDF 复核同页行，保留原定位块。六份年报新增 117 行，234 个年度金额通过结构校验。合并利润表营业收入六题前两名内均命中，DeepSeek 单题验证通过。回归用例见 `tests/test_row_evidence.py`。
- [x] **人工核验基础机制**。Agent 选取本轮定位块，应用层复核并生成待核验材料，隔离计算、图表与历史，记录交付状态。

## 待办

### 前端与管理

- [ ] 授权版本号与按需缓存失效，见 [工作台后续 TODO](SPEC.md#工作台后续-todo)。后续评估，非第二阶段前置条件。

本轮范围见[工作台三阶段](#前端工作台开发计划)。以下为后续扩展。

- [ ] 方案 C 的任务检查点与故障恢复、PDF 坐标高亮和跨文档并排复核见 [SPEC](SPEC.md#工作台后续-todo)。
- [ ] 年报上传与资料类型映射。目标库缺失或归档时拒绝写入，新增资料继承知识库 ACL。
- [ ] 支持人工确认、纠正和审计，管理入口不绕过原页授权。

### 数据与评估

2026-12-20 修复后回归。pytest 344 通过、3 项按开关跳过。独立开启 DeepSeek 四组最终均通过，已验证成功落库的跨库混合轮次在撤销部分资料权限后整轮隐藏。前端 15 项通过，构建成功。见[逐组验收结果](deepseek-live-2026-12-20.md#修复与回归)。

- [ ] **测评解析器并建立抽检回归样例**。对同批样页运行候选解析器，按页输出可疑差异，优先复用已核对的年度列错位、表题单位未关联和续表误判样例。自动检查金额、符号和来源位置是否保留，疑难差异列为待复核。
- [ ] **处理跨页财务表格**。结合相邻页的表题、列布局、年度和单位确认续表关系，保留逐页出处，纠正被误标为表头的续表数据行。用五粮液 2025 年报第 56–57 页做回归。
- [ ] **切分策略对照**。固定题集、Embedding 和检索配置，对照正文与表格策略的证据命中、来源正确性及块大小。
- [x] **真实追问复测**。2026-12-20，茅台 2024 年合并利润表营收后追问“那上一年呢？”，DeepSeek 只交付 2023 年事实，引用 2024 年报第 63 页比较列，评审通过。
- [x] **评估前真实联调**。新增 `tests/api/test_deepseek_journey.py` 与 `web/tests/deepseek.mjs`。覆盖六份年报、并发、追问、Chrome 刷新及引用、撤权和取消。已执行，存在失败，详见[逐项结果及复跑命令](deepseek-live-2026-12-20.md)。
- [x] **真实联调修复**。详见[回归记录](deepseek-live-2026-12-20.md#修复与回归)。`domain/answers.py`、`application/conversation/turn_execution.py`、`application/verification/{llm,requirements,verifier}.py` 明确 ID 数组、字段反馈、原问来源和两列财年校正。`application/verification/evidence.py`、`application/workflows/cross_period_check/rules.py`、`domain/calculations.py`、`application/answering/assembler.py` 增加本期比较行核对和受限交付。同步 OpenAPI、`CalculationDetail.vue` 和 `ChatPage.vue`。取消后迟到的进度由 `db/repositories/job_progress.py` 和 `application/execution/job_scheduler.py` 识别，过期租约仍报错。
- [x] **回归用例**。扩展 `tests/test_{row_evidence,requirements,answer_verifier,answer_assembler,deepseek}.py`、`tests/database/test_job_progress.py`，加入金额冲突、跨公司同值、缺少比较依据、提取格式修复、取消和错误正文丢弃。真实用例 `tests/api/test_deepseek_journey.py` 与 `web/tests/deepseek.mjs` 增加表格行数、计算记录、图表和原页验证。
- [ ] **真实评审对照**。对照开放问题的遗漏、误判、延迟和调用成本。
- [ ] **扩展检索验收**。加入模糊问法、经营分析、指标混淆、空结果与跨期缺证，比较固定检索和自主补查。继续覆盖跨页续表、多级表头、非期间表格与复杂单位。
- [ ] **历史上下文实验**。按 [SPEC](SPEC.md#todo-历史上下文与记忆) 对照近期窗口、结构化状态和混合方案，覆盖换题、追问和撤权。
- [ ] 建立六份年报的固定标注集，逐题对照检索、补查、事实和引用，再按失败样例优化。

### 部署与扩展

- [ ] [异步 Agent 对照实验](SPEC.md#异步-agent-对照实验)。先验证模型等待期间能否释放工作线程，再用相同并发负载对照现有实现。
- [ ] 测量并发下排队时间、首个进度和总耗时，验证多 Worker 接管与资源占用，制定过期调度记录清理规则。
- [ ] [依赖容错](SPEC.md#依赖故障与恢复)独立验证降级、熔断和故障转移。
- [ ] 按 [企业资料与部署](SPEC.md#企业资料与部署) 分别评估多企业隔离和 pgvector。
- [ ] **LangChain 迁移**。评估与优化后，对照循环、消息状态和中间件接入 `create_agent`、`AgentState` 和 `AgentMiddleware`。复用年报工具及授权规则，用同一组用例核对权限、预算、异常恢复、事件追溯和回答结果。

## 附录 · 应用层学习顺序

| 阶段 | 阅读顺序 | 学习重点 |
| --- | --- | --- |
| 1. 任务建模与结构化输出 | ① `domain/requirements.py` → ② `domain/answers.py` → ③ `application/verification/contracts.py` → ④ `application/verification/requirements.py` | 区分用户约束与探索目标，理解要求、回答与核验结果的关联。对照 `tests/test_requirements.py`。 |
| 2. 业务核验与自主补查 | ⑤ `application/verification/evidence.py` → ⑥ `application/verification/verifier.py` → ⑦ `agent/runtime/loop.py` → ⑧ `agent/runtime/guards.py` → ⑨ `application/conversation/turn_execution.py` | 沿候选回答追踪证据验证、反馈、预算与交付。已学模块重点看新分支，对照 `tests/test_answer_verifier.py` 和 `tests/test_turn_execution.py`。 |
| 3. 真实模型与独立评审 | ⑩ `infrastructure/deepseek.py` → ⑪ `application/verification/llm.py` → ⑫ `application/verification/judge.py` → ⑬ `tests/test_deepseek.py` | 跟踪工具调用、JSON 提取、独立评审和用量，复盘“上一年”被误解成两期比较的案例。 |
| 4. 可观测性与审计 | ⑭ `agent/runtime/events.py` → ⑮ `observability/run_store.py` → ⑯ `observability/sqlite_run_store.py` | 用运行 ID 回查脱敏事件与交付状态。 |
| 5. 业务规则与结果交付 | ⑰ `application/workflows/cross_period_check/rules.py` → ⑱ `application/answering/assembler.py` → ⑲ `application/answering/charts.py` | 核对报表口径、数值计算及表格和图表的数据来源。 |
| 6. 整体联调与复盘 | ⑳ `interfaces/chat_demo.py` → ㉑ `interfaces/cli.py` → ㉒ `tests/test_turn_execution.py` | 串联依赖注入、多轮追问、异常退出与审计回查。 |
