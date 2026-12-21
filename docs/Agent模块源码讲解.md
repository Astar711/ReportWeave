# ReportWeave Agent 源码学习笔记

> 阅读范围为手写同步 Agent 的第一版。本文解释代码如何协作，开发进度见 [TASKS.md](TASKS.md)，历次讨论见 [QUESTIONS.md](QUESTIONS.md)。第 9 节的实验可直接运行，第 10 节解释执行保护。

## 1. 先跟一次请求走

假设用户问“五粮液 2024 年年报中披露的营业收入是多少？请给出处。”下面的页码和数值均为测试数据。先想三个问题：谁知道用户能读哪些年报？谁决定搜索“营收”还是“利润表 营业收入”？谁决定还能不能继续查？

| 阅读顺序 | 文件 | 在这次请求中负责什么 |
|---|---|---|
| 1 | [runtime/state.py](../src/reportweave/agent/runtime/state.py) | 确定用户、授权版本和预算，定义运行状态 |
| 2 | [domain/report_scope.py](../src/reportweave/domain/report_scope.py) | 把公司代码和报告年度解析为授权版本 |
| 3 | [tools/contracts.py](../src/reportweave/agent/tools/contracts.py) | 规定输入、成功结果和安全错误 |
| 4 | [tools/report_tools.py](../src/reportweave/agent/tools/report_tools.py) | 查询目录，限定检索范围并检查返回结果 |
| 5 | [tools/registry.py](../src/reportweave/agent/tools/registry.py) | 将业务函数包装成模型能调用的工具 |
| 6 | [runtime/loop.py](../src/reportweave/agent/runtime/loop.py) | 调用模型、执行工具、回填消息和终止运行 |
| 7 | [runtime/middleware.py](../src/reportweave/agent/runtime/middleware.py) | 让扩展逻辑在运行、模型、工具调用前后执行 |
| 8 | [runtime/events.py](../src/reportweave/agent/runtime/events.py) | 生成可追溯的事件摘要，交给接收器 |

上表按理解代码的顺序排列。运行时则从 `run_agent()` 进入。调用方先准备授权范围和依赖，注册工具时不会搜索正文。

```text
应用层准备 RunContext、ReportScope、模型和检索服务
  └─ run_agent                         校验范围，组装中间件
      └─ _run_loop                      绑定工具，管理消息和预算
          ├─ _invoke_model              获得 AIMessage
          ├─ 若有 tool_calls
          │   └─ _execute_tool_calls    一个请求对应一条工具回执
          │       └─ StructuredTool.invoke
          │           └─ registry.run → 业务函数 → 授权目录或检索服务
          │   把结果加入历史，再次调用模型
          └─ 若无 tool_calls            检查文本，构建 RunResult
```

**Agentic RAG 的决策点在两次模型调用之间。** 模型看到空结果后可以换关键词、澄清公司或说明缺证。在线服务负责内部检索策略。现有测试使用模拟模型和预设的 Chunk，验证的是循环能否支持这些行为。真实模型能否选对工具、真实检索能否找对证据，需要分别验证。

## 2. state.py 与 report_scope.py：先确定谁可以查什么

### 四种容易混淆的状态

| 对象 | 回答的问题 | 示例 |
|---|---|---|
| `RunContext` | 本次运行有什么约束？ | 固定索引 idx，最多调用模型 5 次 |
| `RunState` | 执行到什么程度、为什么停止？ | 模型 3 次、工具 2 次，已生成候选答案 |
| `messages` | 下一次模型决策需要知道什么？ | 上次用“营收”搜索没有命中 |
| `RunEvent` | 程序实际经历了什么？ | 第 2 轮哪个调用命中哪些块，耗时多少 |

`RunContext` 使用 Pydantic 的 `frozen=True`、`extra="forbid"`，授权 ID 用 `frozenset`。前两者限制字段重赋值和未知字段，后者也防止原地增删授权 ID。允许工具预算为 0，因此用户仍可以直接获得解释或澄清。模型预算至少为 1。`RunState` 的校验器要求终态必须有停止原因，运行中不能提前写入原因。

当前循环用 RunGuards 计数，到 `finish()` 才构造最终状态。尽管类型定义里有 `pending`、`running` 和 `cancelled`，当前循环没有逐步持久化这些状态，取消通过 CancellationToken 传入。

### 两次筛选为什么分开

以版本 A、B、C 为例。索引包含有内容块的 A、B，用户有权读 B、C。取交集后只有 B。即使模型知道 A 的公司和年度，也不能扩大这个集合。

1. `build_report_scope(context, manifest, store)` 检查索引 ID，取有块的版本集合与服务端授权集合的交集。只读取交集中的登记记录，校验版本身份，排除年报摘要。登记缺失或不一致时直接报错。
2. `scope.resolve("000858", 2024)` 在该清单内匹配。无匹配返回 `None`，外部无法据此区分未收录和无权限。若同公司同年度有两份授权全文，抛出 `ReportVersionConflict`，避免默默混用修订版和原版。

目录查询只需要第一步。搜索需要两步。目录会把同一年度去重，因此“能列出某年度”不保证“该年度只有一个可搜索版本”。应用层负责选择可信清单，`run_agent()` 入口再核对索引 ID 和授权子集。调用方应从归档登记构建清单，不接受模型构造的 `ReportScope`。

## 3. contracts.py：模型和程序怎样约定数据

把输入模型类比为 Java 的 Request DTO。Pydantic 既能检查运行时传入的数据，也能生成工具说明用的 JSON Schema。

| 模型 | 约束和意义 |
|---|---|
| `ListReportsInput` | 空对象 `{}`，拒绝额外字段，模型不能传用户身份 |
| `CompanyReports`、`ListReportsResult` | 按证券代码返回年度，名称允许缺失。无可查年报时公司列表为空 |
| `SearchReportInput` | 非空查询最多 512 字符，六位代码保留前导零，报告年度为严格整数，返回数量默认 5、范围 1–20 |
| `ReportSearchHit`、`SearchReportResult` | 命中文本、版本、块 ID、出处、章节和可用表格上下文。无命中时 hits 为空 |
| `ToolError` | 只返回错误分类和脱敏说明。错误类别包括参数、权限、版本冲突、超时、执行失败 |

`model_json_schema()` 给出允许的输入形状，`model_validate()` 检查实际数据，`model_dump_json()` 把结果编码为 JSON 文本。三者分别用于声明、校验、传输。

**格式合法仍需检查权限。** `"000858"` 是合法的证券代码，但能否读其 2024 年报由服务端决定。报告年度也不等于指标所属期。例如 2025 年报可能列示 2024 年比较值，回答时必须看列头。`usage="reference_only"` 的材料只供定位；即使标记为 `evidence`，也要核实它是否支持具体结论。

## 4. report_tools.py：工具如何访问年报

### list_reports

`list_reports()` 遍历 `scope.reports`，用证券代码作为字典键、年度集合作为值。集合去重后，代码和年度分别排序，输出稳定。公司名称仅从服务端传入的映射中按已授权代码取值。映射里额外的公司不会出现在目录。没有名称时保留代码，工具不根据文件名猜名称。

### search_report_content

```text
输入已校验 → resolve 唯一授权版本 → 调用 search_service
  → 检查整批返回数量和版本 → _to_hit → 检查 JSON 总字符数 → 返回
```

为什么查前和查后都检查？假设用户有权读两家公司，但本次只查 B。即使服务错误地返回了另一份也授权的 A，也违反了本次请求范围。工具拒绝整批结果，防止跨公司证据进入回答。

`_to_hit()` 保留表名、单位、币种、表头、章节和原页，避免重复传入整张表的数据单元格。当前 32,000 是整份搜索结果 JSON 的字符上限，超限会返回错误。它和模型 Token 预算是两个不同的量，多轮历史仍可能超长。

### SearchService 与依赖注入

`SearchService(Protocol)` 描述一个可调用对象的参数和返回类型。它要求按关键字传入索引版本、文档版本、查询和数量限制，返回一组 `Chunk`。Python 通过 `__call__` 描述“像函数一样被调用”的能力。实现者可以是函数或实现了调用行为的对象，无需显式继承这个协议。

```python
# 测试中，第一次查询为空，第二次返回预设的块。
service = Mock(side_effect=[[], [hit]])
```

这是依赖注入的实际价值。搜索工具只知道如何调用服务，测试可以替换数据来源，并检查服务到底收到了什么参数。Mock 没有执行 BM25、向量召回或重排。类似 Java 中用一个接口接收不同实现，只是这里直接传入可调用对象。

## 5. registry.py：怎样让模型看见工具，又看不见服务端依赖

`build_report_tools()` 为当前运行创建两个 `StructuredTool`。每个工具都由 `StructuredTool.from_function()` 组装。

| 注册参数 | 含义 |
|---|---|
| `func` | 真正执行的 Python 函数 |
| `name` | 调度时使用的工具名 |
| `description` | 说明适用场景、字段语义和限制 |
| `args_schema` | 模型可提交的参数结构 |
| `handle_validation_error` | 将参数错误转换成安全提示，不回显原始输入 |

### 为什么要在函数里再定义函数

```python
# 从搜索工具注册逻辑中抽出的最小示意
def make_search(scope, search_service):
    def run(**kwargs):
        params = SearchReportInput.model_validate(kwargs)
        return search_report_content(params, scope, search_service).model_dump_json()
    return run
```

外层函数运行结束后，内部 `run` 仍能访问创建它时绑定的 `scope` 和 `search_service`。这就是闭包。`**kwargs` 收集模型给出的关键字参数；服务端依赖来自外层。每次运行都重新创建工具，避免把上一位用户的授权范围带到下一次调用。闭包负责持有依赖，真正的权限检查仍在范围解析与搜索工具里。

搜索工具传入 Pydantic 类作为 Schema。目录工具有一个特殊处理。项目测试发现当前 LangChain 版本对空 Pydantic 输入模型会跳过参数解析，因此这里传入 JSON Schema 字典，并在 `run` 中显式调用 `ListReportsInput.model_validate(kwargs)`。可以在 [注册测试](../tests/test_tool_registry.py) 中看到伪造 `scope` 被拒绝的用例。

### 注册、绑定和执行是三个时刻

1. `build_report_tools()` 创建对象，尚未检索。
2. `model.bind_tools(tools)` 让后续模型调用携带工具定义。模型可以生成调用请求，Python 函数仍在服务端。
3. `tool.invoke(...)` 真正执行。只传参数字典时本项目返回 JSON 字符串。传入带 `type="tool_call"`、`id`、`name`、`args` 的完整调用时，LangChain 包装出带对应 ID 的 `ToolMessage`。

## 6. loop.py：从第一次调用到候选答案

### 系统提示词从哪里来

[system.py](../src/reportweave/agent/prompts/system.py) 的 `build_system_prompt()` 按角色、工具选择、补查、证据、安全、交付六段组装固定规则。调用方不传 `system_prompt` 或传 None 时使用默认文本，自定义字符串替换全文，空串用于关闭提示词的对照实验。用户问题和检索资料分别保留在 HumanMessage 和 ToolMessage 中。

在初始化消息时只追加一次 SystemMessage。三轮模型调用都能看到同一份规则，因为每次都传入已有历史。[模拟测试](../tests/test_system_prompt.py) 验证了消息的角色和证据配对。要判断真实模型能否抵抗年报中的诱导指令，还需要单独的行为评测。

### 运行入口

先读 `run_agent()`，再进入 `_run_loop()`。前者处理入口校验、运行 ID 和中间件，后者负责真正的循环。这样整次运行只进入一次运行级中间件，每轮模型和每个工具又分别进入自己的中间件。

### 一次补查怎样发生

以下是第 9 节实验的完整消息顺序。前两列是消息历史，最后一列是程序和模型各自获得的信息。

| 次序 | 消息 | 作用 |
|---|---|---|
| 1 | SystemMessage | 提示模型缺证时补查 |
| 2 | HumanMessage | 用户询问营业收入和出处 |
| 3 | AIMessage，请求 q1 | 模型请求搜索“营收” |
| 4 | ToolMessage，回执 q1 | 检索正常执行，返回空列表 |
| 5 | AIMessage，请求 q2 | 模型把关键词改成“利润表 营业收入” |
| 6 | ToolMessage，回执 q2 | 命中一个可核验块，含 PDF 页码 |
| 7 | AIMessage，无工具请求 | 得到候选答案，结束本轮 |

`_invoke_model()` 把当前消息列表的浅拷贝传给 `invoke()`，要求响应为 `AIMessage`，拒绝解析失败的工具调用以及同轮缺失、空白或重复的调用 ID。列表拷贝只隔离容器，内部消息对象仍是同一批对象。

**为什么要同时保存请求与结果？** 假设一轮中同时请求茅台和五粮液的数据，两个返回结果都只有数字。`AIMessage.tool_calls` 保存每个 ID 与公司、查询参数的映射，`ToolMessage.tool_call_id` 再指回请求。只保留回执既丢失查询语义，也可能破坏模型接口要求的消息配对。日后压缩历史时，应保护未完成的调用对。

`_execute_tool_calls()` 用工具名查找本次注册的对象，逐个执行。模型说出一个未注册的名字，只会得到错误回执。当前同轮多个请求串行处理。未来要并行时，需要检查数据依赖、并发额度和调用 ID 的对应关系。例如两家公司各自的查询可独立执行，而根据目录结果选择公司就必须等待目录返回。

### 为什么循环能自主决定下一步

```python
# 简化控制流，略去预算、校验和中间件
while True:
    response = model.invoke(messages)
    messages.append(response)
    if not response.tool_calls:
        return response.text
    for request in response.tool_calls:
        messages.append(tools_by_name[request["name"]].invoke(request))
```

循环只负责把观察结果交回模型。第 9 节实验里的关键词调整写在模拟模型中。将第一次检索改为命中，模拟模型会直接作答，循环代码完全不用改。可以用这个对照判断是否真的根据结果分支。

### 退出、预算和 finish 闭包

`finish()` 定义在 `_run_loop()` 中，读取外层的 `run_id`、`messages`、`guards` 中的调用计数。定义时计数为零，调用时读取最新值。它与注册层闭包使用同一个 Python 机制，一个绑定服务依赖，一个统一收集结束信息。

| 条件 | 当前处理 | 设计含义 |
|---|---|---|
| 无工具请求且有文本 | completed | 有候选答案，也可能只是请求用户澄清 |
| 空文本且无请求、非法模型响应 | failed | 无法继续正常交互 |
| 工具未命中 | 追加空结果 | 模型可补查，空列表不是异常 |
| 搜索服务抛出超时 | 工具返回 timeout 错误 | 只要总预算允许，模型仍可调整策略 |
| 剩余工具预算不足 | budget_exhausted | 拒绝整批，避免执行半批 |
| 模型次数已用尽且要求调用工具 | budget_exhausted | 没有后续模型调用可解释结果 |
| 超过总截止时间 | timed_out | 调用边界停止，迟到的模型答案会被丢弃 |

模型调用在发起前计数，工具按获准处理的逻辑请求计数，检索按实际尝试另计。这里的次数与真实后端请求数可能不同，例如未知工具会得到回执，却从未访问检索服务。

`RunResult` 保存终态、消息元组和可选答案。`completed` 只说明这轮产生了文本。用户若要求两家公司和一张图，而模型只回答一家，任务仍有缺项。模型自评、程序核验和按需的独立语义评审见 [SPEC 的待讨论方案](SPEC.md#todo-任务完成度判断待讨论)，当前循环没有执行这三层业务验收。

## 7. middleware.py：如何在执行前后插入行为

可以把它与 Spring 的环绕通知对照理解。`Invocation` 携带当前调用的信息，`Middleware` 约定如何创建上下文管理器，`intercept()` 负责把多个上下文管理器套在一起。这里用的是 Python 标准库，暂未接入 LangChain 的 AgentMiddleware。

```python
from contextlib import contextmanager

@contextmanager
def observe(call):
    print("进入", call.kind)
    try:
        yield
    finally:
        print("退出", call.kind, type(call.result).__name__)
```

把 `middleware=(observe,)` 传给 `run_agent` 即可观察三个位置。单元素元组的逗号不能省略。`@contextmanager` 把生成器包装为可配合 `with` 使用的对象。进入时运行到 `yield`，随后执行 `with` 内的业务代码，退出时继续运行。若业务抛错，异常会在 `yield` 处重新抛入生成器，因此清理工作放在 `finally`。

```python
invocation = Invocation("model", run_id, model_calls)
with intercept(chain, invocation):
    response = _invoke_model(bound_model, messages)
    invocation.result = response
```

上面两行缩进很重要。如果把 `invocation.result = response` 移到 `with` 外，记录器退出时还看不到响应。这里同一个对象在前后两阶段共享，成功时能拿到结果，模型调用抛异常时结果仍为 `None`。

`ExitStack` 解决中间件数量动态变化的问题。按 A、B 顺序注册，执行顺序为 A 进入 → B 进入 → 业务调用 → B 退出 → A 退出。若 B 进入时发生异常，已经进入的 A 仍会退出。即使 `with` 内提前 `return`，也要先完成退出逻辑。

三个接入位置是 `run`、`model`、`tool`。当前内置的具体中间件只有 `EventRecorder`。增加一个观察者不要求终止循环。真正的重试还涉及重新执行调用，现有单次 `yield` 接口不能靠反复 `yield` 来重放业务。

## 8. events.py：为什么事件和中间件要分开

| 组件 | 职责 | 在本例中的动作 |
|---|---|---|
| `RunEvent` | 冻结的事件数据 | 表述 q2 命中了哪个版本的哪个块 |
| `EventRecorder` | 具体中间件 | 在调用前后读取信息并发布事件 |
| `EventSink` | 接收接口 | 约定 `emit(event)` |
| `InMemoryEventSink` | 内存实现 | 追加到当前实例的列表 |

传入 `event_sink` 后，`run_agent` 为每次请求新建记录器，并将其放在中间件链最外层。未传入时不会自动保留事件。`field(default_factory=list)` 确保不同接收器不共用一个列表。即使多次运行复用同一个接收器，每次运行的事件序号也会从 1 开始，读取时要结合 `run_id`。

记录器先发布 started，再用 `perf_counter()` 计时。退出时 `_summary()` 按返回类型提取摘要，发布 finished。UTC 时间戳用于对齐执行时间，单调计时用于计算耗时。模型轮次与工具调用 ID 一起帮助定位同一轮的多个请求。

第 9 节实验会生成 12 条事件。整次运行一对，三次模型调用三对，两次工具调用两对。消息只有 7 条，因为开始计时和结束计时等事件不会进入模型上下文。

有两个容易漏掉的边界：

- 搜索服务失败可能被包装为正常返回的 JSON。记录器会再读其中的 `code`，避免把超时误标成成功。事件保存命中文档与块 ID，不保存完整问题、检索正文或原始异常。仅凭事件不能还原模型的全部决策依据。
- 当前 `emit` 同步执行，慢接收器会增加延迟。接收器写入失败只记警告，主流程仍可继续。内存记录不能替代持久化审计。入口校验失败发生在运行事件创建之前，也需要后续在入口层单独审计。

## 9. 动手实验：同一问题为什么有时查一次、有时查两次

在 ReportWeave 项目根目录打开已安装项目依赖的 Python 环境，运行下方完整示例。它复用真实的注册、授权检查、消息回填和事件记录代码，仅替换模型和检索服务。这里直接构造测试范围，正式应用由 `build_report_scope` 从索引和归档库构建。

```python
import json
from unittest.mock import Mock

from langchain_core.messages import AIMessage, ToolMessage
from reportweave.agent.runtime.events import InMemoryEventSink
from reportweave.agent.context.budget import ContextBudget, TiktokenCounter
from reportweave.agent.runtime.loop import run_agent
from reportweave.agent.runtime.state import RunContext
from reportweave.domain.report_scope import ReportScope, ScopedReport
from reportweave.domain.chunks import Chunk

context = RunContext(
    caller_id="demo", index_version_id="idx", allowed_document_version_ids={"doc"},
    max_model_calls=5, max_tool_calls=2, timeout_seconds=30,
)
scope = ReportScope("idx", (ScopedReport("000858", 2024, "doc"),))
hit = Chunk(
    chunk_id="c1", document_version_id="doc", kind="text", text="营业收入100元（模拟）",
    sources=[{"pdf_page": 12}], usage="evidence",
)

def ask(key, query):
    args = dict(stock_code="000858", report_year=2024, query=query)
    return AIMessage(content="", tool_calls=[
        dict(name="search_report_content", args=args, id=key)
    ])

def decide(history):
    last = history[-1]
    if not isinstance(last, ToolMessage):
        return ask("q1", "营收")
    data = json.loads(last.content)
    if "code" in data:
        return AIMessage(content=data["message"])
    usable = [h for h in data["hits"] if h["usage"] == "evidence"]
    if usable:
        item = usable[0]
        page = item["sources"][0]["pdf_page"]
        return AIMessage(content=f'{item["text"]}，PDF 第 {page} 页')
    if last.tool_call_id == "q1":
        return ask("q2", "利润表 营业收入")
    return AIMessage(content="未找到足够证据")

for batches in ([[], [hit]], [[hit]], [[], []]):
    model = Mock()
    model.bind_tools.return_value.invoke.side_effect = decide
    sink = InMemoryEventSink()
    result = run_agent(
        "五粮液2024年年报中披露的营业收入是多少？请给出处。",
        model=model, context=context, scope=scope, search_service=Mock(side_effect=batches),
        budget=ContextBudget(context_window=8192, reserved_output=1024, safety_margin=256),
        counter=TiktokenCounter(),
        system_prompt="缺证时补查，无法核实则说明。", event_sink=sink,
    )
    print(result.state.status, result.state.model_calls, result.state.tool_calls,
          len(result.messages), len(sink.events), result.answer)
```

| 模拟检索返回 | 模型次数 | 工具次数 | 消息数 | 事件数 | 预期结果 |
|---|---:|---:|---:|---:|---|
| 先空后命中 | 3 | 2 | 7 | 12 | 给出模拟数值和页码 |
| 首次命中 | 2 | 1 | 5 | 8 | 直接给出模拟数值和页码 |
| 两次都空 | 3 | 2 | 7 | 12 | 说明证据不足 |

第三组也会显示 `completed`。这正好验证了运行结束和业务完成的区别。再把 `max_tool_calls` 改成 1，第一组会在第二次搜索前退出，状态为 `budget_exhausted`，答案为 `None`。

进一步阅读测试：[范围解析](../tests/test_report_scope.py) · [输入契约](../tests/test_tool_contracts.py) · [工具执行](../tests/test_report_tools.py) · [工具注册](../tests/test_tool_registry.py) · [循环决策](../tests/test_agent_loop.py) · [中间件与事件](../tests/test_runtime_events.py)。

## 10. [guards.py](../src/reportweave/agent/runtime/guards.py) 如何控制运行

`run_agent` 为每次请求建立独立的 `RunGuards`。它可以抛出 `RunStopped` 阻止调度，EventRecorder 观察调用并记录结果。循环把终止原因转换成状态，工具层必须向上转抛这个异常，否则取消可能被误报为服务失败。

### 一次搜索为什么会有两个计数

假设模型只请求了一次搜索，第一次连接中断，第二次成功。`tool_calls` 增加 1，`search_attempts` 增加 2。事件里的 `attempts` 为 `("connection_error", "ok")`。模型只收到一个与原 ID 配对的 ToolMessage。

`wrap_search` 返回一个闭包，在工具适配器将异常转成 JSON 之前处理 TimeoutError 和 ConnectionError。默认最多尝试两次（含首次），可用 `GuardPolicy(max_search_attempts=1)` 关闭自动重试。等待时间从 0 到指数增长的上限内随机取值，最大 5 秒。剩余时间不足时放弃重试。模型换关键词再查属于新的逻辑调用。

### 超时和取消怎样传播

`check_batch` 检查剩余工具数和解释结果所需的模型轮次。`attempt()` 为模型和每次检索设置时间窗口，取默认 30 秒与剩余时间的较小值。适配器通过 `current_control.get()` 取得控制对象，读取 `remaining()` 和 `token`。退出时恢复原上下文。

调用方传入 `run_agent(cancellation=token, ...)`，其他线程调用 `token.cancel()` 可唤醒退避等待。同步函数若不检查信号，运行时只能等其返回后丢弃迟到结果。接入真实服务时还要把超时传给客户端，避免 SDK 另行重试。

### 如何识别空转

按工具名和规范化参数分别跟踪结果摘要，忽略调用 ID。默认连续两次得到相同结果后，第三次相同请求返回 repeated_call 提醒，不发起检索。后续轮次仍提交该请求时停止。换词允许继续，同一查询结果发生变化时重新计数。当前无法识别措辞不同但语义等价的查询。

参见 [执行控制测试](../tests/test_guards.py) 和 [分阶段容错策略](SPEC.md)。

## 11. [budget.py](../src/reportweave/agent/context/budget.py) 如何测量一次请求

先计算输入上限。ContextBudget 从总窗口扣除 reserved_output，再与独立输入上限取较小值，最后扣除 safety_margin。输出上限仍需在实际生成请求中设置。guards.py 处理执行次数和时间，budget.py 只测输入容量。

TokenCounter 是可替换的接口。TiktokenCounter 先将 LangChain 消息和绑定的工具定义转换成紧凑 JSON，再用 cl100k_base 的 encode_ordinary 计数。这样能覆盖空文本的工具请求和年报里的特殊标记，但 JSON 与供应商的聊天模板可能不同，所以报告始终标为估算。

假设总窗口 8192，预留输出 2048，安全余量 256，可用输入为 5888。测试计数器返回 5800 时，当前剩余 88。若预计还会增长 100，projected_overflow_tokens 为 12，当前 overflow_tokens 仍为 0，require_fit() 不会抛错。等回执到达，若重算结果为 5900，当前才真正超出配置预算 12。

measure_budget() 只返回报告，不删除历史。由 builder.py 挑选消息并重算，最终必需内容仍超限才调用 require_fit() 抛出 ContextOverflowError。Loop 每轮调用构建器。参见 [预算边界测试](../tests/test_context_budget.py)。

## 12. [builder.py](../src/reportweave/agent/context/builder.py) 怎样构建独立上下文

输入分两部分。messages 只放本次运行的系统指令（可选）、当前问题以及已经闭合的工具交互。history 接收应用层已核对权限的历史问答对。输出 ContextBuildResult 包含独立深拷贝的消息、最终预算、原始用量、移除组数和保留视图内的重复引用数。原始历史仍可用于后续重新选择。

### 第一步：先检查协议，再测量

_group_messages 以一条 AIMessage 为起点，建立调用 ID 到工具名称的映射。每读取一条 ToolMessage 就删除对应 ID，直到映射为空。这样允许回执乱序，但能拒绝孤立、重复和缺失的回执。即使空间足够，也要验证协议。

### 第二步：保留完整信息，按需精简

正常输入且预计不会超限时，直接保留所有内容。预计增长导致窗口压力时，尝试精简搜索回执。_compact_tool_results 用完整的标准化命中内容判断重复，包含版本、块 ID、正文和出处。相同 ID 的正文或用途不同就分别保留。重复回执用 duplicate_of 指向视图中的原块，保留自身工具调用 ID，避免把重复误解为空命中。该格式只用于模型输入，原始工具契约不变。

### 第三步：整组裁剪并复算

当前仍超限时先删旧会话对，再优先移除无搜索证据的旧工具组。最新交互和 pinned_evidence 指定的版本与块 ID 对受保护。每次重新组装时重新计算引用关系，防止删掉原块后只留下引用。最终仍超限时 require_fit 抛错，不能直接截断金额或工具 JSON。当前没有自动判断业务相关性，调用方需要显式标记早期关键证据。

[构建器测试](../tests/test_context_builder.py) 使用可控字符计数制造精确边界，另用 TiktokenCounter 核对完整请求。当前实现优先保证正确性，逐组复算在超长历史中可能较慢，后续需测量组装延迟。

### 第四步：在主循环中构建每轮输入

沿着 [loop.py](../src/reportweave/agent/runtime/loop.py) 的 while 循环读。check_model 先拒绝已取消、超时或耗尽调用次数的请求。build_context 再用本次完整轨迹、已授权的历史问答和绑定工具计算输入。构建后再次检查取消与超时，随后才进入模型中间件并尝试调用。

例如第一轮查目录，第二轮查营收。第三轮窗口紧张时可以移除目录请求及回执，模型仍看到营收结果。finish 从 messages 返回本次完整轨迹，目录记录仍可追溯。外部传入的 history 只参与输入组装，不会重复写入本次轨迹。

主循环保证每轮必经，builder 决定保留什么，EventRecorder 把 ContextStats 附在 model_started 上。即使没有事件接收器，输入限制仍然生效。必需内容超限时返回 budget_exhausted，终止原因注明上下文超限，不产生该轮模型事件或调用计数。参见 [循环测试](../tests/test_agent_loop.py)。

## 13. [session.py](../src/reportweave/agent/memory/session.py) 如何保存会话记忆

把一次提问到一次可交付回答看成一个 SessionTurn。即使中途调用了三次模型，也只保存一轮。run_id 用于回查运行记录，index_version_id 和 document_version_ids 供下一次授权复核。EvidenceRef 只记录版本与块 ID。目录回答即使没有引用块，也可能暴露某公司有哪些年报，所以授权来源要独立记录。来源未知时，应用层不能把它伪装成不依赖年报的普通问答。

SessionStore 用 Protocol 约定 load、append、clear。InMemorySessionStore 用两层 OrderedDict 实现。外层以用户和会话为键，读取命中或新增轮次后移动到末尾，超过默认 1000 个会话时移除最久未访问的会话。内层按 run_id 保存最近提交的 20 轮，超过上限移除最早提交的一轮。两个上限均可配置，限制的是条目数，单条文本大小仍需入口控制。

append 在锁内先检查 run_id。同一轮重复写入时忽略创建时间差异，保留原记录。若问答或来源不同则报错。记录被淘汰、清空或进程重启后，这项去重保障随之消失。load 返回由冻结模型组成的元组快照，后续写入不会改变此前读取的结果。

锁只保证一次读写完整。假设请求 A 还在查营收，请求 B 就读取历史，B 仍看不到 A 的答案。turn_execution.py 在存储层外对同会话请求排队，并在读取后重新检查权限。参见 [会话测试](../tests/test_session_memory.py)。

## 14. [turn_execution.py](../src/reportweave/application/conversation/turn_execution.py) 如何串联多轮问答

从 TurnExecutor.execute_turn 读起。认证入口提供 caller_id，调用方传入 session_id 和问题。SessionCoordinator 给每个请求一个 Event 作为通行信号，以用户和会话为键加入队列。队首可以执行，其余请求在全局锁外等待。退出时 finally 负责唤醒下一位并清理空队列，即使权限解析或核验抛错也能释放位置。多个实例要共享同一个协调器才有此保证。当前排队等待不计入 Loop 超时，等待中的取消到出队后才由运行时处理。

为什么出队后才调用 resolve_access？等待期间可能已撤权。服务端提供最新 RunContext 和 IndexManifest，build_report_scope 进一步排除未入索引或没有归档全文的版本。_load_history 只放行同索引且全部授权来源仍然可见的问答，再转换为 HumanMessage 和 AIMessage 对。模型可以利用前一问的公司和年份，具体如何检索仍由模型决定。

RunResult.tool_exchanges() 从完整轨迹逐轮配对请求和回执，不同轮可以复用调用 ID。_build_turn 消费配对结果并核对业务来源。TurnExecutor 将自定义中间件和事件接收器一起传给 Loop。目录与错误保守登记全部可见版本，检索即使零命中也登记所查版本。只把 evidence 命中作为可用证据引用，不能据此断言模型实际引用了每一块。还要继承传入历史的授权来源，防止“换算成亿元”这样的衍生回答在撤权后泄露数据。代价是可能连带排除无关轮次。

默认入口现在使用结构化核验。显式传入旧版 is_deliverable 且未指定 verifier 时仍走布尔回调，供已有调用方迁移。参见 [服务测试](../tests/test_turn_execution.py)，模拟模型用来验证可见输入与执行顺序。


## 15. 从任务要求到交付的源码阅读顺序

以“比较五粮液和贵州茅台 2024 年营收差额，生成表格和柱状图”为例。[契约](../src/reportweave/domain/requirements.py) 用两个独立事实绑定公司、期间和指标，比较项与图表引用事实 ID。[提取器](../src/reportweave/application/verification/requirements.py) 只处理明确的常见表达，允许注入提取函数处理复杂问题。原问保留给评审。模型可以在 [Answer](../src/reportweave/domain/answers.py) 中追加探索项的修订理由，不能用它删除用户要求。

[核验入口](../src/reportweave/application/verification/verifier.py) 的 Review 为每个请求独立创建。解析候选后，默认核验器先核对工具回执、原文、页码、指标与显式数值，再检查要求的图表和计算条件。[证据检查](../src/reportweave/application/verification/evidence.py) 只支持直接表达的数值，不能证明任意段落的因果关系。可注入 ModelJudge 进一步检查开放式问题。服务使用的模型评审适配器需要调用方提供，模拟测试只验证反馈机制。

[Loop](../src/reportweave/agent/runtime/loop.py) 收到 repair 后保留候选 AIMessage，再追加名为 verification_feedback 的 HumanMessage。Builder 将两者成组处理，最新反馈不会因裁剪丢失。补查不重新调用 run_agent，沿用原截止时间和调用计数。重复缺项与相同证据集合、次数耗尽或取消都会停止。若事实缺失，模型可显式列出 unavailable 和 limitations，程序用可见范围或实际零命中复核。未通过的候选不会进入会话。

[组装器](../src/reportweave/application/answering/assembler.py) 以 Decimal 计算差额和增长率，生成含原文引用、表格、图表配置和限制说明的 Delivery。查看 tests/test_turn_execution.py 中的 test_verified_delivery_chart_and_audit_from_tool_batch 可追踪整个过程。回复正文保留在 ChatResult.answer，结构化内容位于 ChatResult.delivery。

## 16. 通过 CLI 检查审计轨迹

执行 `reportweave chat-demo`，复制一条 run_id 后执行 `reportweave trace <run_id>`。演示模型故意先提交缺少证据的回答，随后按反馈检索，再提交结构化事实。重点查看 verification、repair、tool_finished、run_finished 和 delivery。最后两者分别表示运行结束和应用层是否已提交记忆。

[SQLiteRunStore](../src/reportweave/observability/sqlite_run_store.py) 按运行归属和序号保存事件，读取时同时检查调用者身份与运行 ID。演示命令固定使用本地演示身份，真实 API 仍需由认证入口提供可信身份。事件写入沿用尽力记录策略，接收器失败会记录警告，不能作为强一致审计保证。

## 17. DeepSeek 真实模型联调

在项目根目录配置本地 `.env` 的 DEEPSEEK_API_KEY 和 DEEPSEEK_MODEL，系统环境变量优先。请勿提交密钥。用 `reportweave chat-live` 运行两轮固定的模拟年报问题，真实请求会计费。默认启用需求提取和独立评审，`--no-extract` 改用规则提取，`--no-judge` 只做程序核验。完全离线则使用 `reportweave chat-demo`。

[模型适配器](../src/reportweave/infrastructure/deepseek.py) 使用固定官方 HTTPS 端点。需求提取读取本轮问题与最近四轮授权问答，Agent 通过绑定工具查询模拟证据，独立评审通过单独的请求读取要求、候选和证据。三个阶段共用一次实验的 12 次请求上限，Loop 的 model_calls 仅统计 Agent 调用。API 用量按 stage 记录，避免将辅助调用漏算。独立评审与主模型使用相同模型，不能保证消除共同偏差。当前未接通真实年报在线检索。
