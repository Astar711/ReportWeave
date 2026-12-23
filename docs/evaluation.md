# 评估入口

## 系统 v1.0.0 回归

先按下节设置 PowerShell 中的 `$py` 和环境变量。明确使用 V2 题库，确认当前索引覆盖 12 份原件。第一条评估命令只做本地检索，第二条会产生真实 DeepSeek 费用。3,000 是请求上限。

```powershell
$index = (Get-Content artifacts/indexes/active.txt -Raw).Trim()
& $py -m reportweave.evaluation search artifacts/evaluation/candidate-search --dataset evaluation_data_v2 --index $index --k 5
& $py -m reportweave.evaluation agent artifacts/evaluation/candidate-agent --dataset evaluation_data_v2 --index $index --budget 3000
```

## 年报问答回归

当前系统优化以 [v1.0.0 首跑](baseline-v2.md) 为准。[历史题库 V1](baseline-v1.md) 已完成 80 题、88 轮，含延迟、费用、失败复核和复现条件。下文的五题抽测为早期联调记录。

在 ReportWeave 根目录运行。只用本机公开基准，独立于工作台和 PostgreSQL。真实检索要求本机 Qdrant、归档、已发布索引和两套 BGE 模型可用。以下沿用项目的 Windows CUDA 环境，在单独的 PowerShell 窗口执行。

```powershell
$env:PYTHONUTF8 = '1'
$env:HF_HOME = "$PWD/artifacts/models/cache"
$env:PYTHONPATH = "$PWD/src;$PWD/.venv/Lib/site-packages"
$env:TEMP = "$PWD/artifacts"
$env:TMP = $env:TEMP
$py = '../.venv-reportweave-cuda/Scripts/python.exe'
& $py -m reportweave.evaluation search artifacts/evaluation/rrf-v1 --no-rerank
& $py -m reportweave.evaluation search artifacts/evaluation/bge-v1
& $py -m reportweave.evaluation compare artifacts/evaluation/rrf-v1 artifacts/evaluation/bge-v1
& $py -m reportweave.evaluation rescore artifacts/evaluation/bge-v1
```

每次使用新输出目录。可加 `--ids single-01 text-01`、`--kind calc`、`--split dev`、`--reviewed`、`--index 版本`。检索默认每报告 K=5，可用 `--k` 调整。原参数追加 `--resume` 只补尚未落盘的题，代码、预算、题库和发布版本须一致。若付费请求中途被打断，无法核实用量时拒绝续跑。已有异常题保留原记录，另开目录复跑。重评和比较只读本地快照与题库，使用项目 .venv 即可。

以下四个操作会调用 DeepSeek。Agent 使用现有 .env 配置，发送问题和命中材料。预算指整个实验允许的物理请求数，包含需求提取和评审。出题、改写、语义复核各限一次。复核只用于已有交付答案的 text 或 analysis 题，输出独立建议，不更改评分。

```powershell
& $py -m reportweave.evaluation agent artifacts/evaluation/live-v1 --ids single-01 text-01 access-03 --budget 24
& $py -m reportweave.evaluation draft artifacts/evaluation/analysis.json single-01 --dataset evaluation_data
& $py -m reportweave.evaluation rewrite artifacts/evaluation/draft.json single-01
& $py -m reportweave.evaluation review artifacts/evaluation/live-v1 text-01
```

### 扩容步骤

保留 `evaluation_data` 和原始基线。复制 `configs/evaluation` 为同级新目录，在 `templates.json` 中提升 version 到 2 或更高。新版清单会保存企业信息。规则顺序或报告范围变化可能改变题号。

| 文件 | 修改内容 |
|---|---|
| `configs/companies.json` | 企业代码、名称、行业。保留旧企业 |
| `reports.jsonl` | 每份原件的相对路径、公司、财年、章节页码和指标列表 |
| `metrics.json` | 指标名称、章节、单位、口径或文本提取表达式，可指定 split |
| `templates.json` | 原件目录、出题范围、指标组合、问题模板、难度、标签和划分 |

例如在新版 rules 中加入以下规则，按真实金额加一元构造错误前提，保留原始事实作评分依据，自动标记 hard_negative。必含短语会漏掉同义表达，需人工检查。

```json
{"scope":"mutation","kind":"analysis","metrics":["0"],"level":3,"delta":"1.00","question":"{name}{year}年{section}的{metric}是{wrong}元吗？如有误请指出并引用原页。","required":["有误"]}
```

以下命令用现有配置演示，扩容时替换配置、原件与输出目录。输出使用新目录。

```powershell
& $py -m reportweave.evaluation build artifacts/evaluation/rebuilt --config configs/evaluation --reports data/reports/2023-2025
& $py -m reportweave.evaluation verify artifacts/evaluation/rebuilt-audit --dataset artifacts/evaluation/rebuilt
```

search 和 agent 可用 `--dataset` 切换题库，用 `--level`、`--tag`、`--split` 筛选。draft 只产生待审文件。新增公司和已有格式的指标可以改配置，金额抽取当前依赖指定原页、当年与上年双列格式。遇到新表格结构或新的推理操作，需要扩展抽取或评分代码。

### 题库和判分

[`evaluation_data/`](../evaluation_data/) 中 manifest 记录六份 PDF 的 SHA-256。facts 存 22 条目标事实、公司、财年、科目、页码、原文和允许的比较列。cases 有 72 道单轮题，scenarios 有 6 道追问、2 道撤权多轮题。程序提取后全部待人工审核。用 `python -m reportweave.evaluation build artifacts/evaluation/new-bank` 从原件重建至新目录，核对 PDF、问题和答案后再修改正式题库的 reviewed。DeepSeek 改写只产生草稿，须复核意图和标签并保留原划分。dev 55 题，holdout 25 题，营业总收入与缺报告题留作保留集。两组题型分布不同，不能用分差估计泛化能力。当前基线已跑过保留集，后续正式验收需另留盲测样本。

检索实验选 58 道有标准出处的单轮题，预先指定报告范围。每条事实在各报告的前 K 个块中取最佳名次，比较列仅在金额核对一致时等价。Hit 为至少一项命中，Recall 为命中事实比例，完整率要求全部命中，MRR 使用首个命中名次的倒数。对各题取平均。BM25 和 Dense 是并行召回排名诊断，未分别运行单路端到端。Agent 只收到问题和授权，使用应用层 TurnExecutor、真实工具和核验器，每题新会话；多轮题逐轮验收。撤权在本地模拟移除对应公司的所有报告，防止从其他报告比较列合法读取。数据库授权与 HTTP 另由集成测试覆盖。

财务数值按元精确换算，增长率按百分数保留两位，检查计算顺序、表格来源和折线图点位。结构化金额与引用分别按已执行轮次的必要事实计分。目录和拒答使用规则近似检查，文本同义改写、未标注出处及额外结论可能误判。先看失败原文，再决定是否补标签。Agent 排名采用末轮实际搜索，未搜索不纳入阶段指标，任务失败仍纳入整题分母。

### 读取结果

先看 report.md，再用 failures.jsonl 的题号定位单题 JSON。快照含公开年报片段、候选回答、工具轨迹、修复和交付决定，只保存在本机 artifacts 下。请勿将真实用户对话放入这套基准。results.jsonl 和 cases.csv 提供逐题结果，metrics.json 包含分组、延迟、Token、费用区间和统计覆盖数。缺测、执行异常、评分异常单列，不能配对。执行或重评遇阻断项或不完整结果返回非零，比较出现新增退步或阻断项返回非零。比较前用同一评分器重评两组。

首轮 K=5，关闭精排找全 51/58，启用后 54/58，改善 text-01、02、07，未出现整题退步。MRR 从 0.820 降到 0.783。剩余 text-04、05、06、08 的茅台负责人原文在 BM25 前二，未进 RRF 和精排前五。这里只能确认排名变化，尚未证明在融合候选池中完全丢失。真实 Agent 抽测 single-01、directory-01、calc-01、access-03 通过，text-01 找到证据后将姓名填入数值字段，未交付。抽测不能代表全题库通过率。

## 核验器与 Agent 行为

项目根目录下用普通虚拟环境即可，不访问外部模型。第一条命令使用新目录。第二条命令以已有 Agent 实验为例，重写评分产物，保留原始快照。

```powershell
.venv/Scripts/python.exe -m reportweave.evaluation verify artifacts/evaluation/rules-v1
.venv/Scripts/python.exe -m reportweave.evaluation rescore artifacts/evaluation/agent-scenarios
```

**核验器**。verify 从 16 条财务标注分别构造一条正确候选和九条错误候选，模拟原文行及工具回执，经过正式 Review 与 DefaultAnswerVerifier。错误类型覆盖金额、财年、单位、口径、指标、页码、未返回的块、越权文档和非法数值。metrics.json 按错误类型汇总，results.jsonl 记录每次决策、问题码及毫秒耗时。正确候选收到 repair 或 reject 算误拦，错误候选收到 pass 算误放。存在误判时命令返回非零。这里不评价 repair 和 reject 之间的选择，也不测在线 LLM 评审的误判率。

**行为**。agent 和 rescore 自动生成 trajectory。按轮检查必要工具是否成功、每项事实的证据是否到位、计算或图表是否交付及验收是否通过。只要已标注比较列能支撑所需事实，就允许一次取齐两年。参数格式错误、意外工具、目标公司或报告年度不匹配、同轮相同参数重复请求计入无效调用，每次最多计一次。它是诊断线索，未标注的合理探索有可能被标记，不影响原有交付评分。历史数据缺参数时跳过相应指标。

**修复与成本**。以实际开始修复的对话轮次为分母，同轮多次修复仅计一次，最后放行且独立评分通过才算成功。没有未修复对照组时不能据此推断净收益。judge_* 仅统计语义评审请求的次数、Token、累计请求时间和可归集的估算费用。旧快照没有分阶段报价时不补零。

## 离线资料处理

从项目根目录运行。既有解析报告位于 `docs/parsing_audit/`，切分抽检报告位于 `docs/chunking_audit/`。

| 阶段 | 模块 | 用途 |
| --- | --- | --- |
| 解析 | `reportweave.evaluation.parsing.audit` | 批量巡检与原页抽检，生成 `report.md`、`summary.json` 和 `samples.html`。 |
| 解析 | `reportweave.evaluation.parsing.comparison` | 在同一组 PDF 样页上对照解析引擎。 |
| 解析 | `reportweave.evaluation.parsing.findings` | 根据巡检结果生成可按问题筛选的页级索引。 |
| 切分 | `reportweave.evaluation.chunking.audit` | 正文可对照定长、按章节、按章节并在检索文本附路径。表格可对照整表、固定行数和 token 预算。 |
| 索引 | `reportweave index-audit` | 读取构建清单，核对切分哈希、两路覆盖、报告与证据用途过滤，并抽查原页。可用 `--output` 写入 JSON 报告。 |
| 向量化 | `reportweave.evaluation.embedding` | 已接入 BGE-M3，模型和编码策略对照待开发。 |
| 检索与问答 | `reportweave.evaluation` | 检索排名、Agent 轨迹、证据与交付回归，命令见上文。 |

MinerU 批量导出入口位于 `reportweave.rag.offline.parsing.mineru_batch`。

```powershell
python -m reportweave.evaluation.parsing.audit --help
python -m reportweave.evaluation.parsing.findings --help
python -m reportweave.evaluation.chunking.audit
reportweave index-audit "构建清单路径" --output artifacts/index_audit/report.json
```

切分抽检默认读取 `docs/parsing_audit/mineru_row_sources/cleaned` 下的六份年报。可通过 `--cleaned`、`--source` 和 `--output` 改变路径，使用 `--overlap 0` 对照关闭正文重叠时的切分。点击卡片中的「定位本页原文」可高亮有坐标的来源。跨页表格同时展示表头出处和已核验的数据行页码。 [来源复核抽检](chunking_audit/source_review.html)

`--data-token-budget` 默认 256。报告分别展示数据行 token 和完整检索文本 token，计数使用 `cl100k_base`，首次使用需取得编码表。不可分行组超预算时会在卡片标出。
