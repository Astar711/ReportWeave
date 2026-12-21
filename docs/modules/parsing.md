# 数据解析与清洗

**职责**。提取正文、标题和财务表格，保留证据位置及数值语义。

| 文件 | 职责 |
| --- | --- |
| `src/reportweave/domain/parsed_documents.py` | 定义解析文档、正文块、表格块和单元格，保留文档版本 ID、PDF 页序和可用坐标。 |
| `src/reportweave/rag/offline/parsing/parser.py` | 定义解析器接口，实现逐页提取文本块和表格块的 PyMuPDF 基线。候选解析器使用同一接口。 |
| `src/reportweave/rag/offline/parsing/document_parser.py` | 按文档版本 ID 读取归档原件，调用解析器和清洗逻辑，将结构化 JSON 保存至 `artifacts/parsed/`，记录解析器及配置。 |
| `src/reportweave/rag/offline/parsing/cleaning.py` | 按样页验收发现的问题清理重复页眉页脚和多余空白，保留原文位置、负号、单位及脚注。 |
| `src/reportweave/rag/offline/parsing/inspection.py` | 对任意解析器生成的 `ParsedDocument` 运行质量巡检，输出原页位置和待复核问题。 |
| `tests/test_parsing.py` | 验证解析结果保存与读回，以及表格行列、数值、单位和来源位置的保留。 |
| `src/reportweave/interfaces/cli.py` | 在现有 CLI 中提供 `parse` 子命令，调用解析服务并报告结果。 |

**接口**。输入已登记的文档版本和归档 PDF 路径。项目加载入口调用选定的解析器，输出带文档版本 ID、PDF 页序、位置、内容类型和文本或表格结构的解析块，按报告保存为结构化 JSON，供不同切分策略复用。

在项目根目录运行 `reportweave parse <version-id>`，使用 PyMuPDF 基线。要导入首轮采用的 MinerU 结果，添加 `--mineru-json <content-list.json>`，文件需来自该归档版本对应的 PDF。结果默认写到 `artifacts/parsed/<version-id>.json`，可用 `--output-dir` 指定目录。该命令保存解析阶段产物，清洗和巡检通过评估脚本独立运行。

解析策略默认从 `configs/parse.toml` 读取，可用 `--parse-config` 更换。可配置引擎、Docling OCR 和 MinerU 逐行出处的候选后续页数。MinerU 模型批量导出由 `configs/mineru.toml` 配置页窗口、文本/OCR 模式及公式识别；命令行显式参数可覆盖文件值。只有行名和至少两个不同的金额在候选原页唯一匹配时才记录行坐标，其他行保留导出表区出处供复核。

**方案**。先用手工构造的解析结果验证接口及 JSON 保存。随后在同一批标注样页上评估 PyMuPDF、Docling、PaddleOCR PP-StructureV3 等候选，根据表头、行列、单位和页码的对齐结果选型，并针对实际错误补充清洗规则。

**验收**。人工标注样页覆盖正文、财务表格和附注，并纳入跨页表格及负数等边界样例。逐项核对年份列、金额、单位、原页位置，记录缺失和错配。
