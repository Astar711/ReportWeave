# ReportWeave 后端源码导读

[目录总览](#源码目录总览) · [问答链路](#一次问答如何走完) · [服务装配](#服务在哪里创建) · [Agent 目录](#手写-agent-与业务核验) · [在线检索目录](#rag-在线检索) · [API 目录](#fastapi账户与权限) · [接口](#前端可以调用什么) · [运行与测试](#配置迁移与测试)

范围为手写 Agent、RAG 在线检索、FastAPI 与账户授权。离线部分只交代在线依赖的发布产物。目录按功能归类，共用文件只列一次。每个文件名都可点击。设计取舍见 [SPEC](SPEC.md)，进度、启动命令与验收记录见 [TASKS](TASKS.md)。

## 源码目录总览

下图按磁盘路径展示，后面的逐文件说明按业务模块组织。比如排查“为何搜不到年报”，可从 application/knowledge/report_scope.py 看授权版本，再到 agent/tools/report_tools.py 看工具参数，最后到 rag/online/report_search.py 看检索结果。

```text
src/reportweave/
├── interfaces/                 CLI、运行时装配和 Web 入口
│   └── api/routes/             登录、员工、知识库、问答、年报
├── application/                业务编排
│   ├── identity/               登录认证与员工管理
│   ├── authorization/          角色、知识库授权与访问策略
│   ├── knowledge/              知识库、年报访问与授权范围构造
│   ├── conversation/           会话、轮次编排、执行与提交
│   ├── execution/              后台任务控制、资源调度与进度回放
│   ├── verification/           需求提取、证据核验、评审与待核验材料
│   ├── answering/              交付组装与图表配置
│   └── workflows/cross_period_check/  跨期比较规则
├── agent/                      手写 Agent
│   ├── runtime/                循环、状态、中间件、事件和执行保护
│   ├── tools/                  工具契约、注册与年报工具
│   ├── context/                Token 预算与上下文构建
│   ├── memory/                 会话存储协议和内存实现
│   └── prompts/                系统提示词
├── rag/online/                 线上检索编排与阶段契约
│   ├── query/                  查询处理
│   ├── retrieval/              双路召回、融合与精排
│   └── context/                原块回取、邻块扩展和证据组装
├── domain/                     各层共用的业务类型
├── infrastructure/             模型、归档、FTS5 和 Qdrant 适配
│   ├── security/               密码与令牌
│   └── database/               PostgreSQL 连接和会话存储
│       ├── models/             ORM 表结构
│       └── repositories/       数据库读写及事务内检查
├── observability/              CLI 运行轨迹
└── evaluation/online.py        在线检索抽查
```

## 一次问答如何走完

以“贵州茅台 2024 年合并利润表中的营业收入是多少？请给出出处”为例。用户先登录、创建会话，再向该会话提交问题。下面是一次需要查年报的典型路径，模型也可以直接回答、澄清或多次查证。

```text
工作台 → POST /api/v1/chat-tasks → JobControl.submit_job
旧入口 → POST /api/v1/conversations/{key}/messages[/stream]
  │
  ├─ HTTP 入口：检查写请求来源、提取登录 Cookie、校验问题字段
  ├─ JobScheduler.submit → TurnWorkflow.register_job → JobQueueRepository.register
  │    ├─ 校验身份、CHAT 权限与会话归属，检查幂等键与容量
  │    └─ 创建 Job 和调度 Task，后台入口返回任务 ID，旧入口等待结果或直接推送进度
  └─ JobScheduler._run
       ├─ 已完成的重试 → ConversationHistory.replay → 按当前权限重放
       └─ 新请求 → claim 取得名额 → 工作线程 _execute，调度协程同时续租
            └─ TurnWorkflow.execute_turn → AccessPolicy.execute_authorized_turn → TurnExecutor.execute_turn
                 ├─ 解析 ReportScope，加载可见历史，提取任务要求
                 ├─ run_agent ↔ DeepSeek
                 │    ├─ list_reports → 当前可见目录
                 │    ├─ search_report_content → ReportSearch → 证据回执
                 │    └─ 候选答案 → Review → 通过 / 有界补查 / 拒绝
                 └─ Delivery → SessionTurn → PostgresSessionStore.append_delivery
                      └─ 提交回调：复核权限和来源，写轮次，校验租约并标记完成
                           └─ 普通 JSON 或 SSE final
```

### 沿着同一问题追踪数据

| 环节 | 输入变成什么 | 应该在哪里看 |
| --- | --- | --- |
| 登录与授权 | 管理员先建员工、分配角色和知识库。浏览器带登录 Cookie，服务端解析员工身份。角色决定能做什么，库授权决定能读哪些资料。 | [登录路由](../src/reportweave/interfaces/api/routes/authentication.py) → [Authentication](../src/reportweave/application/identity/authentication.py) → [AccessPolicy](../src/reportweave/application/authorization/access_policy.py) |
| 确定范围 | 合并授权有效库中的文档版本，与发布清单中有块的版本取交集，核对归档身份。模型只能在该范围内把 600519 和报告年度解析为唯一版本。 | [范围构造](../src/reportweave/application/knowledge/report_scope.py) → [工具入口](../src/reportweave/agent/tools/report_tools.py) |
| 组织一轮问答 | API 默认先取最近 20 轮，再过滤索引版本和资料权限。历史问答、当前问题和可用工具进入本轮上下文；旧检索块不会被自动逐块重放。 | [会话存储](../src/reportweave/infrastructure/database/session_store.py) → [TurnExecutor](../src/reportweave/application/conversation/turn_execution.py) |
| 模型决策 | 提取要核对的公司、财年、口径和指标。每次模型调用前重建预算内视图。模型提出工具参数，程序解析版本、校验范围和预算。 | [主循环](../src/reportweave/agent/runtime/loop.py) |
| 检索取证 | 同一版本内，FTS5 词法召回与 BGE-M3 编码后查 Qdrant 并行。RRF 融合 → 回取原块 → BGE 精排 → 邻块和证据组装。工具按调用 ID 把命中及出处送回模型。 | [在线服务](../src/reportweave/rag/online/report_search.py) |
| 核验交付 | 从实际工具回执核对引用和金额，检查缺项声明。规则通过后可再做语义评审。可修复缺项反馈给 Loop。需人工检查的材料单列，不能参与计算或绘图。 | [核验](../src/reportweave/application/verification/verifier.py) → [交付](../src/reportweave/application/answering/assembler.py) |
| 写入与回看 | 成功时轮次和请求完成状态同事务提交。之后看历史或点击原页仍要复核权限。混合依赖中有一个版本失权，整轮不可见，原数据保留。 | [提交回调](../src/reportweave/application/conversation/turn_persistence.py) → [原页](../src/reportweave/application/knowledge/report_reader.py) |

**追问“那上一年呢？”** 使用相同的会话 ID 和新的幂等键。后一轮等前一轮结束后再加载历史。当前会保守继承已加载可见历史的文档依赖，换题后可能多继承。结构化状态和相关历史选择仍在 [实验清单](SPEC.md#todo-历史上下文与记忆)。

**失败与取消**　未获得执行资格时，调度协程异步等待。断连通知 Job 取消，阻塞调用可能稍后才退出。失权、租约失效或事务失败时不能成功交付。事务已提交后才断连，保留已保存的轮次。SSE 的进度来自 Job 的单槽队列，最终结果从任务读取，模型候选正文不直接推送。

## 服务在哪里创建

启动路径为 [api.ps1](../scripts/api.ps1) → [create_app](../src/reportweave/interfaces/api/app.py) → [production 与 Services](../src/reportweave/interfaces/api/lifespan.py) → [共享运行时](../src/reportweave/interfaces/runtime.py)。默认一个 Uvicorn Worker。下表的 Service 是 Python 对象，多数运行在同一个进程中。

| 对象 | 创建位置和生命周期 | 职责与调用者 |
| --- | --- | --- |
| UserManagement | 本地 accounts 命令按需创建 | 可信运维开户、启停、重置密码。 |
| EmployeeManagement | admin 路由按操作创建，绑定当前凭证 | 继承 UserManagement，增加管理权限与目标检查。 |
| Authentication | Services 初始化时创建 | 登录、身份解析、改密和退出。 |
| AccessPolicy | Services 和 ConversationHistory 各自持有，管理操作也可按需创建 | 角色与库授权、运行范围、复核身份。chat 方法为 TurnExecutor 绑定本轮授权解析器。 |
| LibraryManagement | Services 持有，注入 AccessPolicy 和 DocumentStore | 维护库与归档版本的对应关系。 |
| ReportReader | Services 持有，另注入发布清单提供函数 | 查询授权年报与渲染原页，供 reports 路由调用。 |
| ConversationHistory | Services 持有，注入数据库、归档与清单 | 管理会话、历史分页与可见结果重放。
| TurnWorkflow | Services 持有，注入历史服务与执行器工厂 | 登记任务，为新问答创建提交回调。 |
| JobControl / ProgressReplay | 在 FastAPI 生命周期内装配 | 分开处理任务指令与跨进程进度订阅。 |
| TurnExecutor | 新问答进入 execute_turn 后通过 factory → build_chat 创建 | 组织单轮问答。每轮独立的存储适配器、模型调用计数和事件接收器，共享底层检索资源及会话协调器。 |
| ReportSearch | search_runtime → open_search，在 API 生命周期内复用 | 负责单版本检索。API 用 guarded_search 包住共享检索入口。 |
| JobScheduler | 应用 lifespan 初始化，关闭时取消并等待未完成 Job | 维护专用线程池，调度、续租和清理。短数据库操作使用 asyncio 默认线程池。 |

**容易混淆的名称**　SearchService 是工具要求的可调用协议，ReportSearch 是实际检索实现。Services 是应用依赖容器。JobQueueRepository 是数据库仓储，决定能否入队、能否执行。JobScheduler 依据返回值安排等待和执行。

**三种存储**　PostgreSQL 保存员工、登录会话、授权、对话和请求状态。归档 PDF、原块文件与 SQLite 提供原件、元数据、词法检索及 CLI 轨迹。Qdrant 保存稠密向量。浏览器登录会话、对话 ID、单次请求 ID 和成功运行 run_id 各有用途。

| 标识 | 作用 |
| --- | --- |
| 登录 Cookie | 找到服务端登录会话。登录凭证不进入模型提示词。 |
| conversation_id | 区分对话，约束所有者与同一会话内的执行顺序。 |
| Idempotency-Key / chat_requests.id | 前者由客户端标识同一次提交，后者由数据库标识排队记录。 |
| run_id | 标识一次 Agent 运行，成功后关联请求与对话轮次。 |
| document_version_id / chunk_id / pdf_page | 依次定位年报版本、证据块和原页。文档依赖决定历史可见性，最终引用只是展示给用户的出处。 |

## 手写 Agent 与业务核验

以下路径相对 `src/reportweave/`。

**`agent/runtime/`**

- [`loop.py`](../src/reportweave/agent/runtime/loop.py)　run_agent 绑定工具，循环调用模型、执行工具、回填结果，按核验反馈补查或结束。
- [`state.py`](../src/reportweave/agent/runtime/state.py)　RunContext 保存身份、授权版本和预算。RunState 记录运行状态、调用数与终止原因。
- [`middleware.py`](../src/reportweave/agent/runtime/middleware.py)　用 Invocation 表示一次运行、模型或工具调用，intercept 统一包裹前后处理。
- [`events.py`](../src/reportweave/agent/runtime/events.py)　EventRecorder 将调用转成脱敏 RunEvent，交给 EventSink，包含核验、补查和交付事件。
- [`guards.py`](../src/reportweave/agent/runtime/guards.py)　RunGuards 检查截止时间、取消、调用预算与重复请求，对只读检索做有限重试。

**`agent/tools/`**

- [`contracts.py`](../src/reportweave/agent/tools/contracts.py)　定义目录和正文搜索的参数、成功回执、命中结构与 ToolError。
- [`registry.py`](../src/reportweave/agent/tools/registry.py)　build_report_tools 将工具绑定到本轮 ReportScope 和检索实现，生成模型可见的工具。
- [`report_tools.py`](../src/reportweave/agent/tools/report_tools.py)　list_reports 返回授权目录。search_report_content 解析唯一版本，调用 SearchService 并复查结果的版本、数量与长度。

**`agent/context/`**

- [`budget.py`](../src/reportweave/agent/context/budget.py)　ContextBudget 分配输入与输出空间，TiktokenCounter 估算消息及工具定义用量。
- [`builder.py`](../src/reportweave/agent/context/builder.py)　build_context 在每次模型调用前整理历史、工具请求与回执，按预算去重、裁剪并保护必要消息。

**`agent/memory/`**

- [`session.py`](../src/reportweave/agent/memory/session.py)　SessionTurn 记录问答、索引版本、资料依赖和证据引用。定义 SessionStore 及有界内存实现。

**`agent/prompts/`**

- [`system.py`](../src/reportweave/agent/prompts/system.py)　build_system_prompt 构造年报工具使用、证据与回答约束。

**`application/conversation/`**

- [`turn_execution.py`](../src/reportweave/application/conversation/turn_execution.py)　TurnExecutor.execute_turn 装配单轮上下文、提取需求、调用 Loop、复核权限并写入已交付轮次。SessionCoordinator 管理进程内会话顺序。

**`application/knowledge/`**

- [`report_scope.py`](../src/reportweave/application/knowledge/report_scope.py)　build_report_scope 将可读版本、清单和归档元数据核对为本轮 ReportScope。

**`domain/`**

- [`report_scope.py`](../src/reportweave/domain/report_scope.py)　ScopedReport 与 ReportScope 表示可见目录，resolve 解析版本并检测同公司同年度冲突，不查询数据库。

**`application/verification/`**

- [`requirements.py`](../src/reportweave/application/verification/requirements.py)　extract_requirements 提取原问中的事实与比较要求，revise 处理探索目标修订。
- [`contracts.py`](../src/reportweave/application/verification/contracts.py)　VerificationIssue 和 VerificationResult 约定核验问题及后续处理结果。
- [`evidence.py`](../src/reportweave/application/verification/evidence.py)　从本轮工具回执收集证据，校验引用、金额与缺项声明。
- [`manual.py`](../src/reportweave/application/verification/manual.py)　resolve_materials 将待人工复核项绑定到本轮可见的定位材料和原页。
- [`llm.py`](../src/reportweave/application/verification/llm.py)　make_extractor 和 make_judge 把模型 JSON 调用适配为需求提取和评审函数。
- [`judge.py`](../src/reportweave/application/verification/judge.py)　ModelJudge 对独立语义评审的输入与结果进行约束。
- [`verifier.py`](../src/reportweave/application/verification/verifier.py)　DefaultAnswerVerifier 先做规则核验，再按配置进行语义评审。Review 保存本轮候选、反馈和可交付结果。

**`application/answering/`**

- [`assembler.py`](../src/reportweave/application/answering/assembler.py)　assemble 生成 Delivery，去重引用，重算派生值，分别组织正文、表格、图表和待复核项。
- [`charts.py`](../src/reportweave/application/answering/charts.py)　chart_option 根据已校验的结构化数据生成图表配置，供前端渲染。

**`application/workflows/cross_period_check/`**

- [`rules.py`](../src/reportweave/application/workflows/cross_period_check/rules.py)　compare 校验可比条件并计算差额或增长率，缺失事实不能当零。

**`domain/`**

- [`requirements.py`](../src/reportweave/domain/requirements.py)　定义 TaskRequirements、事实约束、跨期比较要求及目标修订。
- [`answers.py`](../src/reportweave/domain/answers.py)　定义 Answer、Fact、Citation、ChartSpec 和人工复查请求。

**`infrastructure/`**

- [`deepseek.py`](../src/reportweave/infrastructure/deepseek.py)　DeepSeekChat 适配工具调用和 JSON 输出，限制模型调用次数和网络超时。

**`observability/`**

- [`run_store.py`](../src/reportweave/observability/run_store.py)　定义运行记录存取协议。
- [`sqlite_run_store.py`](../src/reportweave/observability/sqlite_run_store.py)　SQLiteRunStore 为 CLI 保存和回查脱敏运行轨迹，按调用者与运行 ID 隔离。

**`interfaces/`**

- [`chat_demo.py`](../src/reportweave/interfaces/chat_demo.py)　用模拟资料、工具和可替换模型运行演示场景，复现追问、撤权、裁剪与取消。

## RAG 在线检索

以下路径相对 `src/reportweave/`。

**`rag/online/`**

- [`report_search.py`](../src/reportweave/rag/online/report_search.py)　open_search 检查清单与后端的一致性，装配 ReportSearch。每次调用只搜索一个指定文档版本。
- [`contracts.py`](../src/reportweave/rag/online/contracts.py)　SearchRequest、ProcessedQuery、RetrievalHit、FusionCandidate 和 RankedCandidate 定义各阶段数据。

**`rag/online/query/`**

- [`processor.py`](../src/reportweave/rag/online/query/processor.py)　process_query 将问题规范化，为词法召回和语义编码准备不同表示。

**`rag/online/retrieval/`**

- [`hybrid.py`](../src/reportweave/rag/online/retrieval/hybrid.py)　hybrid_retrieve 在独立线程查 FTS5，同时编码并查 Qdrant，两路使用同一文档版本过滤。
- [`fusion.py`](../src/reportweave/rag/online/retrieval/fusion.py)　reciprocal_rank_fusion 按各路名次做 RRF 融合，以块 ID 汇合候选。
- [`reranker.py`](../src/reportweave/rag/online/retrieval/reranker.py)　BgeReranker 对问题和原文候选精排，rerank 统一组织排序结果。

**`rag/online/context/`**

- [`chunk_reader.py`](../src/reportweave/rag/online/context/chunk_reader.py)　ChunkReader 读取发布版本对应的原块，校验来源和标识，在指定报告内按块 ID 回取。
- [`expansion.py`](../src/reportweave/rag/online/context/expansion.py)　expand_neighbors 为正文补充相邻上下文，限制跨章节拼接。
- [`assembler.py`](../src/reportweave/rag/online/context/assembler.py)　assemble_evidence 按排序、邻块、返回条数及工具 JSON 长度组织证据组。

**`infrastructure/`**

- [`document_store.py`](../src/reportweave/infrastructure/document_store.py)　DocumentStore 查归档版本、身份和原件位置，供授权目录与原页使用。
- [`fts_store.py`](../src/reportweave/infrastructure/fts_store.py)　FtsStore 在 SQLite FTS5 中执行带过滤的词法查询和 BM25 排名。
- [`vector_store.py`](../src/reportweave/infrastructure/vector_store.py)　VectorStore 封装 Qdrant 集合检查、版本过滤和向量相似度查询。
- [`settings.py`](../src/reportweave/infrastructure/settings.py)　从配置构造 IndexSettings、OnlineSettings 等，提供检索路径、模型与预算参数。

**`domain/`**

- [`documents.py`](../src/reportweave/domain/documents.py)　定义 ReportIdentity、DocumentVersion 等，区分公司、报告年度、报告类型与具体版本。
- [`indexes.py`](../src/reportweave/domain/indexes.py)　IndexManifest 描述发布版本、输入文档、索引策略、两路索引位置和记录数。
- [`chunks.py`](../src/reportweave/domain/chunks.py)　Chunk、TableChunkContent 和 RowEvidence 描述原文、表格、已核验行及证据用途。
- [`parsed_documents.py`](../src/reportweave/domain/parsed_documents.py)　提供 SourceLocation、页内位置、表头与单元格等共享类型，供在线证据定位使用。

**`interfaces/`**

- [`runtime.py`](../src/reportweave/interfaces/runtime.py)　CLI 与 API 共享装配入口。search_runtime 选择发布清单，build_chat 组装模型、预算、提取器、核验器和 TurnExecutor。
- [`online.py`](../src/reportweave/interfaces/online.py)　local_search 和 chat_online 提供本机单用户检索与问答，使用演示身份和内存会话。
- [`cli.py`](../src/reportweave/interfaces/cli.py)　注册命令行入口，包括 chat-demo、chat-live、search、search-audit、chat-online 和 trace。

**`evaluation/`**

- [`online.py`](../src/reportweave/evaluation/online.py)　audit_search 和 audit_rows 用定位题与表格行样例抽查检索结果。

## FastAPI、账户与权限

以下路径相对 `src/reportweave/`。

**`interfaces/api/`**

- [`__init__.py`](../src/reportweave/interfaces/api/__init__.py)　API 包入口。
- [`app.py`](../src/reportweave/interfaces/api/app.py)　create_app 创建应用，注册路由、写请求防护、健康检查和异常映射，在 lifespan 中创建并关闭调度器。
- [`lifespan.py`](../src/reportweave/interfaces/api/lifespan.py)　production 加载数据库、归档、模型和检索资源。Services 聚合共享服务，ready 校验迁移和索引。
- [`settings.py`](../src/reportweave/interfaces/api/settings.py)　ApiSettings 管理可信来源、登录频率、问答容量、排队时间、总时限与租约。
- [`dependencies.py`](../src/reportweave/interfaces/api/dependencies.py)　用 Depends 从应用状态取服务、从 Cookie 取登录令牌。身份和权限由业务层进一步校验。
- [`security.py`](../src/reportweave/interfaces/api/security.py)　校验写请求来源与自定义请求头，设置登录 Cookie 并限制登录尝试。
- [`answers.py`](../src/reportweave/interfaces/api/schemas/answers.py)　定义请求字段与可公开的 AnswerView、HistoryView 等响应结构。
- [`errors.py`](../src/reportweave/interfaces/api/errors.py)　将业务、校验和依赖错误映射为脱敏 HTTP 响应。
- [`answer_stream.py`](../src/reportweave/interfaces/api/streaming/answer_stream.py)　AnswerStream 管理流式响应，events 输出进度、心跳和终态，旧 POST 断开后通知 Job 取消。工作台 GET 订阅仅关闭观察。
- [jobs.py](../src/reportweave/interfaces/api/routes/jobs.py) → [job_control.py](../src/reportweave/application/execution/job_control.py) → [progress_replay.py](../src/reportweave/application/execution/progress_replay.py) → [job_progress.py](../src/reportweave/infrastructure/database/repositories/job_progress.py)　新任务通过原调度器执行，按归属和游标读取脱敏事件，完成后再鉴权读取答案。

**`interfaces/api/routes/`**

- [`__init__.py`](../src/reportweave/interfaces/api/routes/__init__.py)　路由包入口。
- [`authentication.py`](../src/reportweave/interfaces/api/routes/authentication.py)　登录、当前身份、退出和修改密码，处理 Cookie。
- [`employees.py`](../src/reportweave/interfaces/api/routes/employees.py)　员工列表、开户、启停和重置密码。
- [permissions.py](../src/reportweave/interfaces/api/routes/permissions.py)　查看权限，管理角色和知识库授权。
- [`knowledge_bases.py`](../src/reportweave/interfaces/api/routes/knowledge_bases.py)　可读与可管理知识库查询、创建、修改、归档及已有文档版本的关联与移除。
- [`conversations.py`](../src/reportweave/interfaces/api/routes/conversations.py)　会话创建、列表、历史分页及两种问答 POST。两种问答均提交到同一调度器。
- [`reports.py`](../src/reportweave/interfaces/api/routes/reports.py)　授权年报目录、详情与原页 PNG，隐藏不可读资源。

**`interfaces/`**

- [`accounts.py`](../src/reportweave/interfaces/accounts.py)　本机账户运维命令，包括初始化首位管理员。初始化能力不开放给 Web。

**`application/identity/`**

- [`authentication.py`](../src/reportweave/application/identity/authentication.py)　Authentication 登录校验、签发和解析登录会话、退出、首次及后续改密。
- [`user_management.py`](../src/reportweave/application/identity/user_management.py)　UserManagement 提供可信本机账户操作。EmployeeManagement 继承它并把 Web 操作包在管理鉴权中。

**`application/authorization/`**

- [`access_policy.py`](../src/reportweave/application/authorization/access_policy.py)　AccessPolicy 检查操作权限，给执行器传入可重复执行的授权解析函数。
- [role_management.py](../src/reportweave/application/authorization/role_management.py)　首位管理员初始化、角色分配和撤销。
- [knowledge_grants.py](../src/reportweave/application/authorization/knowledge_grants.py)　知识库授权与撤销。

**`application/knowledge/`**

- [`library_management.py`](../src/reportweave/application/knowledge/library_management.py)　LibraryManagement 管理知识库生命周期，校验归档版本并维护关联。
- [`report_reader.py`](../src/reportweave/application/knowledge/report_reader.py)　ReportReader 复核资料权限，返回目录和详情，按归档版本读取并渲染特定 PDF 页。

**`application/conversation/`**

- [`history.py`](../src/reportweave/application/conversation/history.py)　ConversationHistory 管理会话归属、可见历史及结果重放。
- [turn_workflow.py](../src/reportweave/application/conversation/turn_workflow.py)　准入登记与单轮编排，连接 Agent 和受权存储。
- [turn_persistence.py](../src/reportweave/application/conversation/turn_persistence.py)　生成公开交付，提交前复核身份、索引和来源，轮次与任务成功同事务写入。

**application/execution/**

- [job_control.py](../src/reportweave/application/execution/job_control.py)　受理、按会话恢复、查询详情、请求取消。
- [progress_replay.py](../src/reportweave/application/execution/progress_replay.py)　按归属和游标补发事件，维护保留期。
- [`job_scheduler.py`](../src/reportweave/application/execution/job_scheduler.py)　JobScheduler 管理调度、线程池和关停。每个 Job 持有租约、取消信号、截止时间与最新进度。

**`domain/`**

- [`users.py`](../src/reportweave/domain/users.py)　用户状态、公开用户快照与内部凭据类型。
- [`auth.py`](../src/reportweave/domain/auth.py)　登录结果、认证身份、认证失败与首次改密异常。
- [`access.py`](../src/reportweave/domain/access.py)　Role、Permission、AccessScope 分别表达角色、操作权和可读范围。
- [`knowledge_bases.py`](../src/reportweave/domain/knowledge_bases.py)　知识库快照和有效、归档状态。

**`infrastructure/security/`**

- [`__init__.py`](../src/reportweave/infrastructure/security/__init__.py)　安全组件包入口。
- [`passwords.py`](../src/reportweave/infrastructure/security/passwords.py)　创建、验证 Argon2id 哈希，判断是否需要更新哈希参数。
- [`tokens.py`](../src/reportweave/infrastructure/security/tokens.py)　生成随机登录令牌，计算服务端查询使用的令牌摘要。

**`infrastructure/database/`**

- [`__init__.py`](../src/reportweave/infrastructure/database/__init__.py)　业务数据库包入口。
- [`settings.py`](../src/reportweave/infrastructure/database/settings.py)　DatabaseSettings 读取并校验 PostgreSQL 环境配置和连接参数。
- [`connection.py`](../src/reportweave/infrastructure/database/connection.py)　Database 创建同步 Engine、连接池和 Session 工厂，负责释放连接池。
- [`base.py`](../src/reportweave/infrastructure/database/base.py)　ORM 声明基类和数据库约束命名规则。
- [`session_store.py`](../src/reportweave/infrastructure/database/session_store.py)　PostgresSessionStore 实现 Agent 的 SessionStore，加载历史并将交付写入委托给本轮提交回调。

**`infrastructure/database/models/`**

- [`__init__.py`](../src/reportweave/infrastructure/database/models/__init__.py)　导入 ORM 表映射供 Alembic 发现完整元数据。
- [`users.py`](../src/reportweave/infrastructure/database/models/users.py)　员工资料、账号状态、密码哈希和首次改密标志。
- [`auth_sessions.py`](../src/reportweave/infrastructure/database/models/auth_sessions.py)　登录会话的令牌摘要、有效期及失效信息。
- [`access.py`](../src/reportweave/infrastructure/database/models/access.py)　角色、权限、用户角色、角色权限和员工知识库授权的映射。
- [`knowledge_bases.py`](../src/reportweave/infrastructure/database/models/knowledge_bases.py)　知识库和文档版本关联，支持同一版本属于多个库。
- [`conversations.py`](../src/reportweave/infrastructure/database/models/conversations.py)　会话归属、问答轮次、索引版本、来源依赖和交付附件。
- [`jobs.py`](../src/reportweave/infrastructure/database/models/jobs.py)　请求编号、幂等摘要、状态、租约与成功运行 ID。

**`infrastructure/database/repositories/`**

- [`__init__.py`](../src/reportweave/infrastructure/database/repositories/__init__.py)　仓储包入口。
- [`users.py`](../src/reportweave/infrastructure/database/repositories/users.py)　按用户 ID 或用户名读写员工资料、凭据、登录时间及状态。
- [`auth_sessions.py`](../src/reportweave/infrastructure/database/repositories/auth_sessions.py)　创建、查验与撤销登录会话，支持事务内锁定核验。
- [`role_assignments.py`](../src/reportweave/infrastructure/database/repositories/role_assignments.py)　角色分配与权限并集。
- [knowledge_grants.py](../src/reportweave/infrastructure/database/repositories/knowledge_grants.py)　查询有效库与修改授予关系。
- [`knowledge_bases.py`](../src/reportweave/infrastructure/database/repositories/knowledge_bases.py)　管理知识库、归档状态与文档关联，合并有效库的文档版本。
- [`conversations.py`](../src/reportweave/infrastructure/database/repositories/conversations.py)　按所有者查会话。
- [conversation_turns.py](../src/reportweave/infrastructure/database/repositories/conversation_turns.py)　过滤授权后分页，追加轮次并更新会话时间。
- [`job_queue.py`](../src/reportweave/infrastructure/database/repositories/job_queue.py)　JobQueueRepository 以短事务维护幂等、限流、队列、配额和租约，处理 register、claim、renew、complete、abandon。

## 前端可以调用什么

业务路由统一使用 `/api/v1`。写请求需要可信 Origin 和 `X-Requested-With: ReportWeave`，登录后由浏览器携带 HttpOnly Cookie。具体字段见 [answers.py](../src/reportweave/interfaces/api/schemas/answers.py) 和运行服务的 `/docs`。

| 路由组 | 对应页面与操作 |
| --- | --- |
| [auth](../src/reportweave/interfaces/api/routes/authentication.py) | 登录页和账户菜单。POST login、change-password、logout，GET me。首次改密后重新登录。 |
| [admin/users](../src/reportweave/interfaces/api/routes/employees.py) | 员工管理。列表、创建、状态、重置密码、查看权限、授予和撤销角色及库授权。 |
| [knowledge-bases](../src/reportweave/interfaces/api/routes/knowledge_bases.py) | 员工看可读库，管理员看管理列表、建库、编辑、归档和关联已归档版本。上传 PDF 与按类型自动分库尚未实现。 |
| [conversations](../src/reportweave/interfaces/api/routes/conversations.py) | POST 创建，GET 列表，GET /{key}/messages 分页回看。POST /{key}/messages 获取 JSON，或 POST /{key}/messages/stream 读取 SSE。 |
| [reports](../src/reportweave/interfaces/api/routes/reports.py) | GET 目录、/{version_id} 详情、/{version_id}/pages/{page} 指定页 PNG。页码从 1 开始，前端不接触本机 PDF 路径。 |

侧栏通过 GET /api/v1/chat-tasks/summary 批查本人任务标识和状态，不读取正文。工作台问题在运行中暂存于 pending_question，成功后在同一事务清空并由历史轮次接管。取消和失败也清空，过期租约由后台清理。

工作台使用 [jobs.py](../src/reportweave/interfaces/api/routes/jobs.py) 创建任务，按会话恢复或按任务 UUID 查询。GET 订阅走 [progress_stream.py](../src/reportweave/interfaces/api/streaming/progress_stream.py)，断开后任务继续。明确停止才调用取消接口。进度和旧回答流共用 [sse.py](../src/reportweave/interfaces/api/streaming/sse.py) 编码。

旧会话问答入口中，一条新问题只选一个 POST 入口。流式方式使用 fetch 读取 `queued`、`progress`、`final` 或 `error`，停止读取会触发断连处理。重试复用原幂等键，运行中返回 409，成功后重新鉴权并重放。终态看 `status`，区分 `completed` 和 `pending_review`。正文、引用、表格、图表、计算和待复核材料分别来自 `answer`、`citations`、`table`、`chart`、`calculations`、`pending_review`。

## 配置迁移与测试

| 文件 | 用途 |
| --- | --- |
| [pyproject.toml](../pyproject.toml) · [uv.lock](../uv.lock) | 声明依赖、命令入口与依赖锁定。 |
| [compose.yaml](../compose.yaml) · [.env.example](../.env.example) | 本机 PostgreSQL 部署和环境变量样例。 |
| [ingest.toml](../configs/ingest.toml) · [index.toml](../configs/index.toml) · [online.toml](../configs/online.toml) | 依次提供归档位置、索引及模型配置、在线召回与精排参数。当前每路召回上限 30，融合上限 20，RRF k 为 60，最终工具返回另有限制。 |
| [api.ps1](../scripts/api.ps1) · [online.ps1](../scripts/online.ps1) | 分别启动 Web API 和本机在线命令。CLI 使用 local-online 身份、内存历史与 SQLite 运行记录，不走 Web 员工会话。 |
| [alembic.ini](../alembic.ini) · [env.py](../migrations/env.py) · [script.py.mako](../migrations/script.py.mako) | 迁移配置、连接及元数据装配、新迁移模板。 |
| [0001](../migrations/versions/0001_users_and_knowledge_bases.py) → [0002](../migrations/versions/0002_auth_sessions.py) → [0003](../migrations/versions/0003_access_control.py) → [0004](../migrations/versions/0004_conversations.py) → [0005](../migrations/versions/0005_chat_requests.py) → [0006](../migrations/versions/0006_chat_task_events.py) → [0007](../migrations/versions/0007_pending_question.py) | 依次建立员工和知识库、登录会话、角色和授权、对话及轮次、调度请求、后台任务标识与事件、运行中提问。 |

### 选择一条链路复习

- **问答如何产生**　[循环](../tests/test_agent_loop.py) → [问答服务](../tests/test_turn_execution.py) → [证据核验](../tests/test_evidence_verification.py) → [交付](../tests/test_answer_assembler.py)。
- **资料如何受限**　[范围解析](../tests/test_report_scope.py) → [工具](../tests/test_report_tools.py) → [在线搜索](../tests/test_online_search.py) → [授权问答](../tests/database/test_authorized_chat.py)。
- **浏览器如何交互**　[登录](../tests/api/test_auth.py) → [管理](../tests/api/test_admin.py) → [对话](../tests/api/test_conversations.py) → [流式与断连](../tests/api/test_streaming.py) → [原页](../tests/api/test_reports.py)。
- **并发如何验证**　[跨用户与顺序](../tests/api/test_concurrency.py) → [跨进程与租约](../tests/api/test_multiworker.py)。[本地联调](../tests/api/test_local_stack.py) 用真实检索和模型替身，[外部联调](../tests/api/test_live.py) 另需真实模型调用。
