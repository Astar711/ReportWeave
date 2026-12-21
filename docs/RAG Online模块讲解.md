# ReportWeave RAG Online 模块讲解

> 与 [应用层源码讲解](应用层源码讲解.md) 共用一个跨年营收问题。本文只跟踪其中一次工具搜索。排名、块号和分数为演算示例，真实验收记录见 [TASKS.md](TASKS.md)。

## 1. 从一次工具调用看全局

用户问“五粮液 2023 年和 2024 年的营业收入分别是多少？算一下增长率，画一张柱状图。”

假设 Agent 决定先查 2024 年报，搜索“合并利润表 营收”。它可能从同一份报告中找到两期数据，也可能再查 2023 年报。**一次在线搜索只读一份已选定的报告。** 是否补查由 Agent 决定，两期数字能否比较由应用层核验。

```text
search_report_content             把股票代码、报告年度解析成授权文档版本
  └─ ReportSearch.__call__
      ├─ SearchRequest             检查请求及索引版本
      ├─ reader.read               打开本报告的块集合与位置映射
      ├─ process_query             准备关键词和语义文本
      ├─ hybrid_retrieve           FTS5 与 Qdrant 并行召回
      ├─ reciprocal_rank_fusion    按名次合并候选 ID
      ├─ doc.get                   从本报告回取原块
      ├─ rerank                    对查询和候选正文联合打分
      └─ assemble_evidence         补邻块、去重、控制长度、恢复局部顺序
  └─ 工具检查并转换为 SearchReportResult → Loop 回填工具消息
```

建议先打开 [report_search.py](../src/reportweave/rag/online/report_search.py) 里的 `ReportSearch.__call__`，带着这张图读一遍。再沿下面的文件逐步看数据如何变化。

## 2. contracts.py：一路传递的是什么？

[contracts.py](../src/reportweave/rag/online/contracts.py) 里最有用的线索是**哪一步只有 ID，哪一步才拿到正文**。

| 对象 | 在哪里产生 | 保留它的原因 |
|---|---|---|
| `SearchRequest` | 服务入口 | 绑定索引版本、文档版本、查询和最终数量上限 |
| `ProcessedQuery` | 查询预处理 | 同时保留原问、规范化文本、分词和语义文本 |
| `RetrievalHit` | 每一路粗召回 | 记录块 ID、渠道、原始分数和从 1 开始的名次 |
| `FusionCandidate` | RRF 融合 | 同一块只保留一项，可以回看两路各排第几 |
| `RankedCandidate` | 精排 | 把原块、融合记录和可选精排分数关联起来 |
| [Chunk](../src/reportweave/domain/chunks.py) | 最终组装 | 返回带用途和来源的原块，供工具转换 |

`SearchRequest` 用 Pydantic 拒绝多余字段，查询最长 512 个字符，`limit` 必须是 1 到 20 的整数。中间结果用冻结的 dataclass 表示。这里的 `limit` 包含补进来的邻块，和粗召回数量不是同一个参数。

模型看到的工具参数定义在 [agent/tools/contracts.py](../src/reportweave/agent/tools/contracts.py)。[report_tools.py](../src/reportweave/agent/tools/report_tools.py) 通过 `scope.resolve()` 确认版本后才调用服务。在线服务校验版本一致性，调用者授权仍需上游负责。

## 3. context/chunk_reader.py：如何保证拿回的是原文？

[ChunkReader](../src/reportweave/rag/online/context/chunk_reader.py) 负责读取离线切分产物，并建立仅属于当前报告的块 ID 与原文位置映射。它在一次搜索中有两个使用时机。

**召回前**，`reader.read(version)` 找到清单登记的切分文件。首次读取时，`_read()` 检查解析后的路径是否在配置目录内，核对同一份文件字节的 SHA-256，再解析并检查文档版本、块数量和重复 ID。实例上的 `lru_cache(maxsize=6)` 最多缓存六份已加载结果，重复搜索可复用。

**融合后**，`doc.get(chunk_id)` 只在当前 `DocumentChunks` 中回取原块。假设搜索 2024 年报时向量库意外返回另一份报告的 ID，这一步会在精排前失败。`neighbors()` 则用原文位置找前后块，不能对哈希 ID 做加减。

可以把它理解为两张表。`chunks` 按原文顺序保存块，`positions` 把块 ID 映射到下标。这同时解决了随机回取和顺序阅读两个问题。

## 4. query/processor.py 与 retrieval/hybrid.py：一句话，两种输入

[process_query()](../src/reportweave/rag/online/query/processor.py) 复用建库时的规范化和分词逻辑。输入“合并利润表 营收”，语义文本会保留原词并追加“营业收入”。分词器对扩展后的文本切词，`dict.fromkeys` 去重并保留首次出现顺序。

| 路径 | 输入 | 检索时关注什么 |
|---|---|---|
| SQLite FTS5 / BM25 | `lexical_tokens` | 年报里是否出现“合并利润表”“营业收入”等词 |
| BGE-M3 / Qdrant | `semantic_query` 编码后的向量 | 表述不同但语义接近的内容 |
| BGE 精排 | `semantic_query` 与每个候选的正文 | 这一段对完整查询是否相关 |

这一步只做确定性处理，不自行推断年份，不生成多条新问题。Agent 可以下一轮改搜“营业收入 本期发生额”。这种自主补查和每次搜索都运行 Multi-Query、HyDE 是不同的实现。

### 两路实际怎么并行？

[hybrid_retrieve()](../src/reportweave/rag/online/retrieval/hybrid.py) 创建只有一个工作线程的线程池。工作线程执行 SQLite 搜索，调用线程同时编码查询并访问 Qdrant，最后通过 `lexical.result()` 等待词法结果。一个额外线程已经能让两条路径重叠。

两路分别传入相同的 `document_version_id` 过滤条件，各取最多 `recall_limit` 条。先在全库取前几名再过滤，可能让别的公司占满名额，导致目标年报一条也留不下。

**零命中与执行失败需要区分。** 一路正常返回空列表，另一路仍可贡献候选。任一路抛出异常，当前实现会向上传播。没有自动切换到单路降级。纯标点查询在服务层提前返回空结果。

## 5. retrieval/fusion.py：手算一次 RRF

[reciprocal_rank_fusion()](../src/reportweave/rag/online/retrieval/fusion.py) 用各自的排名解决两路原始分数不可直接比较的问题。每命中一个渠道就贡献 `1 / (k + rank)`，最后相加。这里用 `k=60` 演算。

| 块 | BM25 名次 | 向量名次 | 融合得分 |
|---|---:|---:|---:|
| A | 1 | 未命中 | 1/61 ≈ 0.01639 |
| B | 2 | 2 | 1/62 + 1/62 ≈ 0.03226 |
| C | 未命中 | 1 | 1/61 ≈ 0.01639 |

B 在两路都排第二，合并后排第一。A 和 C 同分，代码按块 ID 升序决定先后。若同一路重复返回 B 的第 2 名和第 5 名，只计第 2 名。缺席的渠道贡献零。

读代码时要分清四个参数：

| 参数 | 控制什么 | 调整后的影响 |
|---|---|---|
| `recall_limit` | 每路最多召回多少 | 太小可能错过目标块 |
| `rrf_k` | 各名次差距的平滑程度 | 越大，前后名次的贡献越接近，多路命中的优势越明显 |
| `fusion_limit` | 融合后最多保留多少 | 决定有多少候选能进入精排 |
| 请求的 `limit` | 最多交给工具多少原块 | 包括补充的上下文，还受字符预算限制 |

**为什么还需要精排？** RRF 只看名次。如果目标块在融合时已经被截掉，后面的精排模型再强也看不到它。

## 6. retrieval/reranker.py：为什么需要第二个模型？

向量召回时，文档向量已经离线计算好。在线只需编码查询，适合从大量块中筛选候选。[BgeReranker](../src/reportweave/rag/online/retrieval/reranker.py) 是 Cross-Encoder，每次把“查询 + 候选正文”成对输入模型。它能在同一次推理中比较两段文本，代价是每个候选都要参与在线计算。

继续上例。B 可能在两路都有较高排名，却只是在解释“营业收入确认政策”。A 可能正好写着合并利润表的年度金额。精排有机会把 A 提到 B 前面。相关性高仍不代表金额和年份已经核验。

`Reranker` 是协议，`BgeReranker.rerank()` 负责分批编码、截断和推理，模块级 `rerank()` 负责校验输入与排序。它先确认原块 ID 与融合候选逐项对应，再检查分数数量和有限性，最后按分数降序稳定排序。同分保留 RRF 顺序。

显式关闭精排时保留融合顺序，精排分数为 `None`。启用后返回 NaN 或少给分数会报错。两种情况应在排障时分开看。

## 7. context/expansion.py 和 assembler.py：怎样把碎片组织成证据？

### 哪些块可以补？

[expand_neighbors()](../src/reportweave/rag/online/context/expansion.py) 对具有章节路径的正文，向前、向后各看一个直接邻块。邻块也必须是正文、章节路径和用途相同，且相邻边界的 PDF 页差为 0 或 1。不会跳过中间的表格去找更远的正文，也不再用句号判断语义是否结束。

例如上一段写“以下金额单位均为万元。”即使句子完整，仍可能决定下一段数字如何理解。固定窗口保留这种信息，但也可能引入无关内容。当前没有自动恢复整张表格。

### 为什么返回的第一块可能不是精排第一名？

[assemble_evidence()](../src/reportweave/rag/online/context/assembler.py) 先决定哪些原块能进入结果，再组织阅读顺序。假设同一节原文顺序是 1 到 12，精排命中顺序为 8、3、10，窗口和字符预算充足，各块均满足扩展条件。

```text
命中 8  → [7, 8, 9]
命中 3  → [2, 3, 4]
命中 10 → [9, 10, 11]    与第一组共享 9

最终返回 [7, 8, 9, 10, 11]  [2, 3, 4]
```

第一组继承命中 8 的最高排名。组内按原文顺序排列，因此 7 排在 8 前。若对全部块按原文排序，相关性较低的第二组会跑到最前。若只按精排顺序，段落又容易读反。

还有三个常被忽略的限制：

- `add()` 每次检查块数、块 ID 和 `fits()`。同一块只入选一次，文本近似但年度不同的块不会因为相似而被合并。
- 先尝试放入精排首位。如果还没有 `evidence`，再按精排名次尝试加入可引用块，之后才扩窗口。`limit=1` 且首位是定位块时无法保证有可引用证据。只有开启扩展且 `limit >= 3` 才尝试补邻块。
- 本地入口注入的 `fits_search_result()` 按工具回执序列化后的 JSON 字符长度检查。它和 Agent 整体上下文的 token 预算分别生效。无候选时返回空元组，有候选却连一个完整块也放不下时抛错。

### 为什么保留 reference_only？

原表可能同时包含多个期间、单位和合并表头。检索能定位到表格，不代表程序能可靠确定每个数字属于哪一列。[离线 rows.py](../src/reportweave/rag/offline/chunking/rows.py) 从归档 PDF 复核符合条件的行，形成可核对的行证据。原定位块仍可帮助找到具体页面。

在线组装保留原块用途、页码和出处。`evidence` 有资格进入应用层核验，`reference_only` 可以提交[人工复查请求](../src/reportweave/application/verification/manual.py)。把后者直接改成前者不会补齐缺失的年度或列对应关系。

## 8. report_search.py、interfaces/online.py 和应用层如何分工？

| 文件 | 何时发挥作用 | 主要职责 |
|---|---|---|
| [interfaces/online.py](../src/reportweave/interfaces/online.py) | 启动本地命令 | `local_search` 选择已发布索引、准备本地访问范围，`chat_online` 接入模型与 TurnExecutor |
| [rag/online/report_search.py](../src/reportweave/rag/online/report_search.py) | 打开检索资源及每次搜索 | `open_search` 装配依赖，`ReportSearch.__call__` 运行一次固定检索流程 |
| [application/conversation/turn_execution.py](../src/reportweave/application/conversation/turn_execution.py) | 每次用户提问 | 管理会话、授权、Agent 运行、答案核验与提交 |

`open_search()` 是上下文管理器。它把本地配置和离线清单对照，检查索引目录、词典摘要、编码模型、维度和归一化方式等条件，再装配只读词法库、向量客户端与本地模型。进入上下文后多次搜索可复用这些资源，退出时在 `finally` 中关闭 Qdrant 客户端。

因此本地入口连接的是**离线已发布产物**与在线问答。每次提问不会重新解析 PDF 或重新建库。`checkpoint()` 在读取前、召回后、精排后提供检查机会，具体行为由调用端注入。它不能保证立即中断正在执行的模型推理。

## 9. 用测试定位“为什么没找到”

在 ReportWeave 根目录运行 [test_online_search.py](../tests/test_online_search.py) 和 [test_row_evidence.py](../tests/test_row_evidence.py)。

```powershell
.venv\Scripts\python.exe -m pytest -q tests/test_online_search.py tests/test_row_evidence.py
```

| 想验证的行为 | 先看哪个测试 |
|---|---|
| 两路搜索是否都限定文档 | `test_both_routes_filtered_before_rerank_and_tool_projection` |
| 同一渠道重复命中是否会重复加分 | `test_rrf_uses_rank_only_and_counts_channel_once` |
| 其他文档的块会不会进入模型 | `test_unknown_candidate_never_reaches_reranker` |
| 服务报错是否被当成零命中 | `test_empty_and_failed_retrieval_are_distinct` |
| 窗口重叠后如何排序 | `test_window_order_and_overlap` |

**排障练习**　若用户说“明明年报里有这个数”，先确认离线产物中存在目标块，再沿同一 ID 逐步检查两路召回、融合截断、精排名次、组装预算和证据用途。服务日志能看到各阶段数量与总耗时。要确认某个具体 ID 在哪里消失，还需在测试或调试器中查看中间结果。
