# 文档切分与组织

**职责**。生成可检索、可引用的证据块，同时保留理解财务表格所需的上下文。

**接口**。输入解析块。输出带稳定证据 ID、章节路径、原文位置和可检索文本的证据块。表格证据保留相关行、列标题、单位及脚注引用。

清洗阶段生成共享的 `TableMetadata`，包括报表类型、合并口径、默认计量单位与倍率、币种代码、列角色与期间。表格切分策略可将其直接传给 `TableChunkContent.metadata`。列语义未知时保留原始标签和出处，标记为待核验。

**方案**。固定长度切分作为基线。候选方案按章节切分正文，按表格行组织财务证据，必要时保留父块用于扩展上下文。

正文入口识别年报常见的「第×节」「一、」「（一）」和数字编号。章节策略可选把路径写入检索文本，正文字符上限在加路径前计算。表格新增数据行 token 预算策略，采用 `cl100k_base` 参考编码。预算包含每行渲染时的列标签，块的总 token 数另计表题、单位和重复表头。单行或合并行组超预算时，完整保留该组。

| 文件 | 职责 |
| --- | --- |
| `domain/chunks.py` | 定义证据块、表格内容和来源。 |
| `rag/offline/chunking/text.py` | 实现正文策略，首轮比较定长和按章节切分。 |
| `rag/offline/chunking/table.py` | 实现表格策略，首轮比较整表和连续行组，保留续表上下文。 |
| `rag/offline/chunking/chunker.py` | 在内存中按配置选择策略，将 `ParsedDocument` 转为证据块。 |
| `rag/offline/chunking/chunk_builder.py` | 读取清洗后 JSON，调用切分入口并保存证据产物与统计。 |
| `interfaces/cli.py` | 提供 `chunk` 子命令，接收路径和策略配置，调用切分服务。 |

在项目根目录运行：

```powershell
reportweave chunk docs/parsing_audit/mineru_metadata/cleaned/000858_2025.json --text-strategy section --include-section-path --table-strategy tokens --data-token-budget 256
```

默认写到 `artifacts/chunks/<输入文件名>`，可用 `--output` 指定文件。默认读取 `configs/chunk.toml`，也可用 `--config` 指定其他配置。显式命令行参数优先。正文可选 `section` 或 `fixed`，两者都支持 `overlap`。重叠沿用同一批正文的前块尾部，纳入正文长度上限，设为 0 即关闭。表格可选 `rows`、`whole` 或 `tokens`。项目配置使用章节正文（500 字符、尾部重叠至多 40 字符）和固定行组（8 行）。

已确认归属的期间说明、单位文本和表题由表格块携带。表题标记仍可作为章节边界，表格行之间保留原有边界。

**验收**。同一输入和配置重复执行得到相同 ID。抽查跨页表格和比较年度列，证据块可定位原页，数值与对应年份、表头和单位可一并取回。

正式入索引前运行 `reportweave chunk <清洗后 JSON> --archive-config configs/ingest.toml`。已有正式 ID 时校验版本，实验产物要求 PDF 哈希在登记库中唯一匹配。归档原件通过哈希校验后，再生成正式 Chunk ID，产物附带报告身份。索引返回的证据块可以使用 `resolve_chunk_source` 将来源还原为归档 PDF 路径、物理页和可用坐标。
