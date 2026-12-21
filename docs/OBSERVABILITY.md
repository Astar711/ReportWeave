# ReportWeave 可观测性学习与排障

从项目根目录运行命令。先读 [SPEC](SPEC.md#agent-可观测性) 了解边界，再按 [TASKS](TASKS.md#agent-可观测性) 的三阶段函数表阅读。工作台进度面向员工，Phoenix 面向维护人员，两者不共享数据访问权限。

## 启动与验证

已完成初始化的开发机仅需启动已有容器和 API。首次部署按以下顺序操作，保留现有业务库和 .env。密码及令牌只写入被 Git 忽略的 .env.phoenix，切勿提交或截图。

~~~powershell
uv sync --inexact
docker compose up -d postgres
.venv/Scripts/python.exe -m alembic upgrade head
.venv/Scripts/python.exe scripts/setup_phoenix.py
docker compose --env-file .env --env-file .env.phoenix --profile observability up -d --no-deps phoenix
curl.exe -fsS http://127.0.0.1:6006/healthz
# 等待上一步返回 OK 后签发独立调用凭据
.venv/Scripts/python.exe scripts/setup_phoenix.py --provision
$env:RW_API_ORIGIN = "http://127.0.0.1:5173"
.\scripts\api.ps1
~~~

打开 [本地 Phoenix](http://127.0.0.1:6006)，使用 admin@localhost 和 .env.phoenix 中 RW_PHOENIX_ADMIN_PASSWORD 的值登录。新提交一条问答，进入 ReportWeave 项目，选择 chat.task。批量导出有短暂延迟。管理员初始密码仅在建号或默认口令未改时生效。应用只使用 RW_PHOENIX_API_KEY，管理密钥只用于初始化。开发环境将多项密钥存于一个本地文件，生产部署应通过独立密钥管理按权限下发。

Phoenix 与业务库共享 PostgreSQL 实例，数据库和角色均为 rw_phoenix，端口仅绑定本机。默认 Trace 保留策略为 14 天，数据集需独立维护。RW_TRACE_ENABLED=0 可关闭导出，任务最小摘要仍可查询。不要把数据库、平台端口或该管理命令开放给员工。

## 第一阶段 · 从页面到后台任务

先读 application/execution/job_scheduler.py 的 submit → _submit → _run → _admit → _execute，再看 observability/tracing.py 的 begin_task、task_scope、span 和 finish_task。任务注册在 asyncio.to_thread 中自动继承上下文，create_task 在创建时复制上下文。提交协程退出时复原自己的绑定，后台在 finally 结束根节点。两处自建线程池显式 copy_context，一次提交复制一次。不能跨任务复用同一个 Context。

根节点从问答准入开始。HTTP 入口显式接入，避免通用中间件采集 URL、Cookie 或请求体。订阅用 progress.subscribe 和原 Trace ID，回放用 history.replay 和原 run_id。订阅轮询不逐次生成 Span。同步 CLI 的 chat-online 通过 cli_task 保留同样的模型追踪和已有 SQLite 审计。应用运行时通过独立 Provider 使用有界队列，每秒或累计 128 个 Span 导出，队列容量 2048。退出最多等待 3 秒。宕机或积压可导致轨迹缺失，业务库只保留最小摘要。

## 第二阶段 · 定位同一个“未交付”

复制工作台失败消息的排查编号。以下只读命令需要本机数据库与 Phoenix 访问权。

~~~powershell
.venv/Scripts/python.exe -m reportweave.observability.diagnosis <任务UUID>
~~~

先看 status、blocker、trace_id 和 run_id，再看 spans。旧任务可能没有 trace_id，空数组也可能表示尚未导出或已过保留期。spans 为 null 表示读取平台失败。成功任务的 run_id 关联正式轮次，失败尝试单独保存 attempted_run_id，不能强行写入指向已交付轮次的外键。

| 入口与现象 | 继续检查 |
| --- | --- |
| auth.admission 或 access.recheck | 登录、会话归属、授权、限流与索引版本 |
| agent.inference 与 deepseek.agent | 前者是逻辑轮次，后者是物理 API 请求，只给后者计费 |
| tool、rag.hybrid、rag.bm25、rag.dense | 看召回条数、重排分数和实际尝试次数，零命中不等同于系统异常 |
| answer.verify 的 verdict 为 reject | 评审拒绝，检查 issue_categories 和规则。模型分类属于待核实的判断 |
| judge_error | 评审调用或结构化响应异常，和主动拒绝分开 |
| persistence | 追查 delivery.commit，核验通过后仍可能未保存 |
| first_issue 有值但 status 为 completed | 已恢复，结合 repair.started 和 repairs 查看补查过程 |

以“我能查看哪些年报”为例，进度最后停在 verification 无法决定根因。可以在 tests/api/test_task_tracing.py 的 test_blocker 阅读三种故障注入。开发之前的历史任务不回填推测结论。敏感文本、未清洗异常、原始输入输出、密钥、财务原文不进入 Trace。

## 第三阶段 · 成本与回归

读 infrastructure/deepseek.py 的 _request 和 _send，再读 observability/usage.py。每次物理请求只有一个 LLM Span。供应商返回的输入已包含缓存命中，不再把缓存命中重复加到输入。失败调用也进入 calls，measured_calls 和 priced_calls 单独计数。根节点的 rw.* 汇总仅用于查阅。不要对根节点与 LLM 子节点重复求和。

[DeepSeek 价格表](https://api-docs.deepseek.com/quick_start/pricing/) 快照采用 deepseek-usd-2026-12-21，单位 USD。工作日高峰因节假日存在不确定性，用 cost_low_usd 和 cost_high_usd 表达范围。遇到未识别模型、缓存拆分或用量缺失，只保留已知部分，比较工具跳过不完整的成本差。估算不替代账单。

### 从失败记录形成回归题

准备一份人工复核的 reviewed.json。使用脱敏替代问题和显式断言，严禁拷贝真实员工的自由文本。以下样例仅适用于两家公司均可见的测试账号。

~~~json
{"reviewed":true,"question":"我能查看哪些年报","expected":["五粮液","贵州茅台","2023","2024","2025"],"forbidden":["list_reports","citations"]}
~~~

准备 versions.json，填写实际的 model、prompt、code 和 index 版本。通过本地受控环境为 RW_CASE_SESSION 提供有效测试会话，RW_API_ORIGIN 与服务端保持一致。只对隔离测试账号运行。run 会新建会话并可能产生真实模型费用。publish 是可选的本机数据集写入。

~~~powershell
.venv/Scripts/python.exe scripts/trace_cases.py export reviewed.json <原TraceID> --out case.json
.venv/Scripts/python.exe scripts/trace_cases.py publish case.json 目录回归
.venv/Scripts/python.exe scripts/trace_cases.py run case.json versions.json --out before.json
# 切换被测版本、更新 versions.json 后再次运行
.venv/Scripts/python.exe scripts/trace_cases.py run case.json versions.json --out after.json
.venv/Scripts/python.exe scripts/trace_cases.py compare before.json after.json
~~~

每次运行前后都重新读取当前授权目录并比较资料指纹。原始 Trace 仅作来源标识，导出人负责核对该标识及样本与当时授权场景的关系。运行结果只记录断言命中情况、版本、时长与可用指标，不存回答正文。字符串检查适合作为回归冒烟测试，不能单独证明财务数字正确。财务事实、召回质量及多样本统计由后续评估模块负责。

## 复测

~~~powershell
$env:RW_DB_TEST = "1"
$env:RW_BROWSER_TEST = "1"
$env:RW_PHOENIX_TEST = "1"
.venv/Scripts/python.exe -m pytest -q
~~~

需要已构建的 web/dist、本地 Chrome 和可用 Phoenix。测试数据库使用隔离环境，Phoenix 联调会在本地项目留下模拟 Trace。可通过 tests/test_trace_usage.py 和 tests/api/test_task_tracing.py 单独学习用量、线程传播、失败归因、故障隔离和实验对照。
