# ReportWeave

面向 A 股年报跨期核验的 Agentic RAG 项目。首批语料是贵州茅台（600519）和五粮液（000858）2023–2025 年年报。每条证据块绑定归档版本和 PDF 原页，便于核验金额、年度、单位及报表口径。

## 当前进度

离线首轮已贯通资料登记、PDF 解析与清洗、正文与表格切分、关键词和向量索引。六份年报生成 6,533 个证据块。关键词路线使用 Jieba、SQLite FTS5 和 BM25，向量路线使用本地 BGE-M3 和 Qdrant。Agent、在线检索编排和实验台按 [TASKS.md](docs/TASKS.md) 推进。

## 本地运行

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
