# 评估入口

从项目根目录运行。既有解析报告位于 `docs/parsing_audit/`，切分抽检报告位于 `docs/chunking_audit/`。

| 阶段 | 模块 | 用途 |
| --- | --- | --- |
| 解析 | `reportweave.evaluation.parsing.audit` | 批量巡检与原页抽检，生成 `report.md`、`summary.json` 和 `samples.html`。 |
| 解析 | `reportweave.evaluation.parsing.comparison` | 在同一组 PDF 样页上对照解析引擎。 |
| 解析 | `reportweave.evaluation.parsing.findings` | 根据巡检结果生成可按问题筛选的页级索引。 |
| 切分 | `reportweave.evaluation.chunking.audit` | 正文可对照定长、按章节、按章节并在检索文本附路径。表格可对照整表、固定行数和 token 预算。 |
| 索引 | `reportweave index-audit` | 读取构建清单，核对切分哈希、两路覆盖、报告与证据用途过滤，并抽查原页。可用 `--output` 写入 JSON 报告。 |
| 向量化 | `reportweave.evaluation.embedding` | 已接入 BGE-M3，模型和编码策略对照待开发。 |
| 检索 | `reportweave.evaluation.retrieval` | 模块位置已建立，具体评估待检索接入。 |

MinerU 批量导出入口位于 `reportweave.rag.offline.parsing.mineru_batch`。

```powershell
python -m reportweave.evaluation.parsing.audit --help
python -m reportweave.evaluation.parsing.findings --help
python -m reportweave.evaluation.chunking.audit
reportweave index-audit "构建清单路径" --output artifacts/index_audit/report.json
```

切分抽检默认读取 `docs/parsing_audit/mineru_row_sources/cleaned` 下的六份年报。可通过 `--cleaned`、`--source` 和 `--output` 改变路径，使用 `--overlap 0` 对照关闭正文重叠时的切分。点击卡片中的「定位本页原文」可高亮有坐标的来源。跨页表格同时展示表头出处和已核验的数据行页码。 [来源复核抽检](chunking_audit/source_review.html)

`--data-token-budget` 默认 256。报告分别展示数据行 token 和完整检索文本 token，计数使用 `cl100k_base`，首次使用需取得编码表。不可分行组超预算时会在卡片标出。
