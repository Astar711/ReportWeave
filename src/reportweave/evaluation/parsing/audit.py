"""评估解析链路并生成可对照原页的抽检报告。"""

import argparse
import base64
import json
from collections import Counter
from hashlib import file_digest
from html import escape
from pathlib import Path
from time import perf_counter

import pymupdf

from reportweave.domain.parsed_documents import ParsedDocument, TableBlock, TextBlock
from reportweave.rag.offline.parsing.adapters import DoclingParser, MinerUParser
from reportweave.rag.offline.parsing.cleaning import clean_document
from reportweave.rag.offline.parsing.inspection import inspect_document
from reportweave.rag.offline.parsing.parser import PyMuPdfParser


SAMPLES = {"000858_2025.pdf": (6, 56, 57), "600519_2025.pdf": (1, 4)}
MODEL_SAMPLES = {
    "000858_2023.pdf": (26, 57, 58),
    "000858_2024.pdf": (60, 61),
    "000858_2025.pdf": (6, 56, 57),
    "600519_2023.pdf": (63, 64),
    "600519_2024.pdf": (63, 64),
    "600519_2025.pdf": (1, 4, 61, 62),
}
FINDING_LABELS = {
    "repeated_edge_text": "疑似重复页眉页脚",
    "empty_columns": "疑似空列（按表格计）",
    "unlinked_table_unit": "单位未关联",
    "unlinked_table_title": "表题未关联",
    "year_column_mismatch": "年度表头与金额列疑似错位",
    "year_alignment_unchecked": "年度列缺少表头标记或坐标，无法核验",
}


def write_readable_report(output_dir: Path, totals: dict, reports: list, engine: str = "pymupdf") -> None:
    """根据已有统计生成中文报告，可独立于 PDF 解析运行。"""
    unchanged = sum(row["tables_unchanged"] for row in reports)
    pages = sum(row["before"]["observed_pages"] for row in reports)
    before_count = sum(row["before"]["text_blocks"] for row in reports)
    after_count = sum(row["after"]["text_blocks"] for row in reports)
    tables = sum(row["after"]["table_blocks"] for row in reports)
    cells = sum(row["after"]["cells"] for row in reports)
    continuations = sum(row.get("continuations", 0) for row in reports)
    lines = [
        f"# {engine} 年报解析与清洗评估报告", "",
        "续表行的表头误判需要结合前页的年度、列结构及单位判断，作为跨页表格组织问题单独评估。", "",
        f"共处理 **{len(reports)} 份 PDF**，解析块覆盖 **{pages} 页**。清洗前后文本块从 **{before_count:,}** 变为 **{after_count:,}**。",
        f"清洗后共 **{tables:,} 个表格块**、**{cells:,} 个单元格**。"
        f"**{unchanged}/{len(reports)} 份**报告的表格块清洗前后完全一致。", "",
        f"关联 **{continuations} 个**相邻页续表，表格块保留各自的原页位置。", "",
        "## 分阶段耗时", "",
        "下表单位为秒，统计各阶段的实际运行时间。", "",
        "| 年报 | 覆盖页数 | 解析 | 清洗前巡检 | 清洗 | 清洗后巡检 |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for name, count, seconds in [
        *((row["file"], row["before"]["observed_pages"], row["seconds"]) for row in reports),
        ("**合计**", pages, totals),
    ]:
        times = " | ".join(f"{seconds[key]:.3f}" for key in ("parse", "inspect_before", "clean", "inspect_after"))
        lines.append(f"| {name} | {count} | {times} |")
    if engine == "mineru":
        lines.extend(["", "MinerU 解析耗时包含导出记录的模型推理和结果写出时间，以及本脚本的结构转换时间。"])
        if reports and "export_config" in reports[0]:
            config = reports[0]["export_config"]
            formula = "开启" if config["formula"] else "关闭"
            lines.append(f"本轮使用 MinerU 2.7.6 pipeline 的 {config.get('mode', 'txt')} 模式，"
                         f"窗口 {config['window']} 页，{formula}独立公式识别。"
                         "窗口结果按原 PDF 页序拼接。逐行原页以 PDF 文字层唯一匹配为依据，"
                         "其他行仍保留表区定位供复核。")
        absent_tables = sum(sum(row.get("mineru_unstructured_tables_by_page", {}).values()) for row in reports)
        lines.append(f"MinerU 标作表格但未转换成结构化表格的区域共 {absent_tables} 个。逐页计数见 JSON 明细。")
        lines.append(f"已核验行出处 {sum(row.get('verified_rows', 0) for row in reports)} 行，"
                     f"其中 {sum(row.get('relocated_rows', 0) for row in reports)} 行定位到后续页。")
    if engine == "docling":
        lines.extend(["", "Docling 解析耗时含 SDK 调用、模型加载、推理及结构转换。"])
    if all("pdf_pages" in row for row in reports):
        physical_pages = sum(row["pdf_pages"] for row in reports)
        missing = [f'{row["file"]}（{", ".join(map(str, row["pages_without_supported_blocks"]))}）'
                   for row in reports if row["pages_without_supported_blocks"]]
        lines.extend(["", f"PDF 共 {physical_pages} 页。没有可巡检文本或表格块的物理页："
                      + ("、".join(missing) if missing else "无") + "。"])

    before, after = Counter(), Counter()
    for row in reports:
        before.update(row["before"]["findings"])
        after.update(row["after"]["findings"])
    lines.extend(["", "## 巡检提示", "",
                  "计数表示规则触发次数，仍需对照原页确认。", "",
                  "| 规则 | 清洗前 | 清洗后 |", "| --- | ---: | ---: |"])
    for code in sorted(before.keys() | after.keys()):
        lines.append(f"| {FINDING_LABELS.get(code, code)} | {before[code]} | {after[code]} |")
    lines.extend(["", "## 查看原页", "",
                  "[打开 HTML 抽检报告](samples.html)，并排查看完整 PDF 原页和解析结果。", "",
                  "[查看 JSON 明细](summary.json)，可用于脚本比较后续运行。", ""])
    (output_dir / "report.md").write_text("\n".join(lines), encoding="utf-8")


def _statistics(document, inspection):
    tables = (block for block in document.blocks if isinstance(block, TableBlock))
    return {
        "observed_pages": len(inspection.observed_pages),
        "text_blocks": inspection.text_blocks,
        "table_blocks": inspection.table_blocks,
        "cells": sum(len(table.cells) for table in tables),
        "findings": dict(Counter(item.code for item in inspection.findings)),
    }


def _table_html(table: TableBlock, page_number: int) -> str:
    """按原始行列索引呈现单元格，保留跨行跨列和空位。"""
    cells = {(cell.row_index, cell.column_index): cell for cell in table.cells
             if cell.source.pdf_page == page_number}
    row_indices = sorted({row for cell in cells.values()
                          for row in range(cell.row_index, cell.row_index + cell.row_span)})
    occupied = set()
    rows = []
    for row in row_indices:
        items = [f'<th scope="row" class="index">{row}</th>']
        for column in range(table.column_count):
            if (row, column) in occupied:
                continue
            cell = cells.get((row, column))
            if cell is None:
                items.append('<td class="missing" title="此位置无单元格">·</td>')
                continue
            occupied.update((r, c) for r in range(row, row + cell.row_span)
                            for c in range(column, column + cell.column_span))
            tag = "th" if cell.is_header else "td"
            value = escape(cell.text) if cell.text.strip() else '<span class="blank">空</span>'
            items.append(f'<{tag} rowspan="{cell.row_span}" colspan="{cell.column_span}" '
                         f'title="行 {row}，列 {column}">{value}</{tag}>')
        rows.append("<tr>" + "".join(items) + "</tr>")
    columns = "".join(f'<th scope="col">列 {i}</th>' for i in range(table.column_count))
    title = escape(table.title or "未关联表题")
    unit = escape(table.unit or "未关联单位")
    continuation = (f" · 续自第 {table.continuation_of.pdf_page} 页"
                    if table.continuation_of else "")
    return (f'<details open><summary>{title} · {table.row_count} 行 × {table.column_count} 列 · {unit}{continuation}</summary>'
            f'<div class="table-scroll"><table><thead><tr><th scope="col">行</th>{columns}</tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div></details>')


def _sample_html(path, page_number, raw, cleaned, inspection, unstructured_tables=0):
    """保留整页原图、原始块和清洗后块，便于人工对照。"""
    with pymupdf.open(path) as pdf:
        page = pdf[page_number - 1]
        pixmap = page.get_pixmap(dpi=125)
        encoded = base64.b64encode(pixmap.tobytes("png")).decode("ascii")
        width, height = page.rect.width, page.rect.height

    def aligned(content, source):
        if source.bbox is None:
            return f"<article>{content}</article>"
        coords = " ".join(str(value) for value in source.bbox)
        return (f"<article><button type='button' class='locate' data-box='{coords}'>"
                f"定位原文</button>{content}</article>")

    def page_blocks(document):
        parts = []
        for block in document.blocks:
            if isinstance(block, TextBlock):
                if block.source.pdf_page == page_number:
                    parts.append(aligned(f"<pre>{escape(block.text)}</pre>", block.source))
            else:
                source = next((s for s in block.sources if s.pdf_page == page_number), None)
                if source:
                    parts.append(aligned(_table_html(block, page_number), source))
        return "".join(parts)

    findings = Counter(FINDING_LABELS.get(item.code, item.code)
                       for item in inspection.findings if item.source.pdf_page == page_number)
    omitted = (f"<p>检出 {unstructured_tables} 个表格区域未形成可展示的单元格结构。</p>"
               if unstructured_tables else "")
    return (f"<section><h2>{escape(path.name)} · PDF 第 {page_number} 页</h2>{omitted}"
            f"<p>巡检提示：{escape(str(dict(findings)))}</p><div class='compare'>"
            f"<div class='original'><div class='canvas'><img alt='PDF 原页' src='data:image/png;base64,{encoded}'>"
            f"<svg viewBox='0 0 {width} {height}' aria-hidden='true'><rect visibility='hidden'/></svg></div></div>"
            f"<div><h3>清洗后</h3>{page_blocks(cleaned)}"
            f"<details><summary>清洗前</summary>{page_blocks(raw)}</details></div></div></section>")


def main() -> None:
    """逐份记录耗时和统计，并输出 JSON 与抽检 HTML。"""
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path, default=Path("data/reports/2023-2025"))
    cli.add_argument("--output", type=Path, default=Path("artifacts/parsing_audit"))
    cli.add_argument("--engine", choices=("pymupdf", "docling", "mineru"), default="pymupdf")
    cli.add_argument("--docling-ocr", action="store_true")
    cli.add_argument("--mineru-dir", type=Path, help="包含 CLI 导出目录和逐份 timing.json 的目录")
    cli.add_argument("--resume", action="store_true", help="复用同一 PDF 和配置的解析结果，重跑清洗及巡检")
    args = cli.parse_args()
    paths = sorted(args.source.glob("*.pdf"))
    if not paths:
        cli.error(f"目录中没有 PDF：{args.source}")
    args.output.mkdir(parents=True, exist_ok=True)
    reports, samples = [], []
    if args.engine == "mineru" and args.mineru_dir is None:
        cli.error("MinerU 需要 --mineru-dir")
    parser = DoclingParser(ocr=args.docling_ocr) if args.engine == "docling" else PyMuPdfParser()
    cache = args.output / "parsed"
    cleaned_dir = args.output / "cleaned"
    if args.engine != "pymupdf":
        cache.mkdir(exist_ok=True)
        cleaned_dir.mkdir(exist_ok=True)
    for path in paths:
        print(f"Inspecting {path.name}", flush=True)
        with path.open("rb") as source:
            digest = file_digest(source, "sha256").hexdigest()
        version = f"{args.engine}:{args.docling_ocr}:{digest}"
        checkpoint = cache / f"{path.stem}.json"
        exported_seconds = 0.0
        export_config = None
        if args.engine == "mineru":
            timing = json.loads((args.mineru_dir / f"{path.stem}.timing.json").read_text(encoding="utf-8"))
            mode = timing.get("mode", "txt")
            if mode not in {"txt", "auto", "ocr"}:
                raise ValueError(f"MinerU 导出模式不受支持：{mode}")
            export = args.mineru_dir / "exports" / path.stem / mode / f"{path.stem}_content_list.json"
            with export.open("rb") as content:
                version += ":row-source-v1:" + file_digest(content, "sha256").hexdigest()
            parser = MinerUParser(export)
            if timing["exit_code"] != 0:
                raise RuntimeError(f"MinerU 导出失败：{path.name}")
            if timing.get("sha256", digest) != digest:
                raise ValueError(f"MinerU 导出与当前 PDF 内容不匹配：{path.name}")
            if "window" in timing:
                export_config = {"window": timing["window"], "formula": timing["formula"], "mode": mode}
            exported_seconds = timing["seconds"]
        start = perf_counter()
        saved = json.loads(checkpoint.read_text(encoding="utf-8")) if args.resume and checkpoint.exists() else {}
        if saved.get("document", {}).get("document_version_id") == version:
            raw = ParsedDocument.model_validate(saved["document"])
            if raw.source_sha256 not in (None, digest):
                raise ValueError(f"解析缓存与当前 PDF 内容不匹配：{path.name}")
            if raw.source_sha256 is None:
                raw = raw.model_copy(update={"source_sha256": digest})
                checkpoint.write_text(json.dumps({"seconds": saved["seconds"], "document": raw.model_dump()},
                                                 ensure_ascii=False), encoding="utf-8")
            parse_seconds = saved["seconds"]
        else:
            raw = ParsedDocument(document_version_id=version, blocks=parser.parse(path), source_sha256=digest)
            parse_seconds = perf_counter() - start + exported_seconds
            if args.engine != "pymupdf":
                checkpoint.write_text(json.dumps({"seconds": parse_seconds, "document": raw.model_dump()},
                                                 ensure_ascii=False), encoding="utf-8")
        parsed = perf_counter()
        before = inspect_document(raw)
        inspected_before = perf_counter()
        cleaned = clean_document(raw)
        cleaned_at = perf_counter()
        after = inspect_document(cleaned)
        inspected_after = perf_counter()
        if args.engine != "pymupdf":
            (cleaned_dir / f"{path.stem}.json").write_text(cleaned.model_dump_json(), encoding="utf-8")
        with pymupdf.open(path) as pdf:
            page_count = len(pdf)
        observed = set(before.observed_pages)
        reports.append({
            "file": path.name,
            "pdf_pages": page_count,
            "pages_without_supported_blocks": sorted(set(range(1, page_count + 1)) - observed),
            "seconds": dict(parse=parse_seconds, clean=cleaned_at-inspected_before,
                            inspect_before=inspected_before-parsed, inspect_after=inspected_after-cleaned_at),
            "before": _statistics(raw, before), "after": _statistics(cleaned, after),
            "continuations": sum(isinstance(b, TableBlock) and b.continuation_of is not None
                                 for b in cleaned.blocks),
            "tables_unchanged": [b for b in raw.blocks if isinstance(b, TableBlock)] ==
                                [b for b in cleaned.blocks if isinstance(b, TableBlock)],
        })
        if export_config is not None:
            reports[-1]["export_config"] = export_config
        unstructured = {}
        if args.engine == "mineru":
            exported_tables = Counter(item["page_idx"] + 1 for item in
                                      json.loads(export.read_text(encoding="utf-8")) if item["type"] == "table")
            converted_tables = Counter(block.sources[0].pdf_page for block in raw.blocks
                                       if isinstance(block, TableBlock))
            unstructured = dict(exported_tables - converted_tables)
            reports[-1]["mineru_unstructured_tables_by_page"] = unstructured
            verified_rows, relocated_rows = 0, 0
            for block in cleaned.blocks:
                if isinstance(block, TableBlock):
                    verified_rows += len({cell.row_index for cell in block.cells if cell.row_source})
                    relocated_rows += len({cell.row_index for cell in block.cells if cell.row_source
                                           and cell.row_source.pdf_page != block.sources[0].pdf_page})
            reports[-1].update(verified_rows=verified_rows, relocated_rows=relocated_rows)
        sample_pages = (SAMPLES if args.engine == "pymupdf" else MODEL_SAMPLES).get(path.name)
        if sample_pages is None and args.engine != "pymupdf":
            tables = Counter(source.pdf_page for block in raw.blocks if isinstance(block, TableBlock)
                             for source in block.sources)
            sample_pages = (tables.most_common(1)[0][0],) if tables else (1,)
        for page_number in sample_pages or ():
            samples.append(_sample_html(path, page_number, raw, cleaned, after, unstructured.get(page_number, 0)))
        print(f"Completed {path.name}: {len(observed)}/{page_count} pages, {parse_seconds:.2f}s parse", flush=True)

    totals = {key: sum(row["seconds"][key] for row in reports) for key in reports[0]["seconds"]}
    (args.output / "summary.json").write_text(json.dumps({"engine": args.engine, "docling_ocr": args.docling_ocr,
                                                        "seconds": totals, "reports": reports},
                                                        ensure_ascii=False, indent=2), encoding="utf-8")
    write_readable_report(args.output, totals, reports, args.engine)
    (args.output / "samples.html").write_text(
        "<!doctype html><html lang='zh-CN'><meta charset='utf-8'><title>ReportWeave 样页抽检</title>"
        "<style>body{font:16px system-ui;margin:2rem}.compare{display:grid;grid-template-columns:1fr 1fr;gap:1rem}"
        "img{width:100%;height:auto}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f3f5f7;padding:.6rem}"
        ".compare>div{min-width:0}.table-scroll{overflow-x:auto;margin:.6rem 0 1.1rem}"
        "table{border-collapse:collapse;font-size:.88rem;min-width:100%;font-variant-numeric:tabular-nums}"
        "th,td{border:1px solid #cbd5e1;padding:.32rem .48rem;text-align:left;vertical-align:top;white-space:pre-wrap}"
        "th{background:#dbeafe}thead th,.index{white-space:nowrap;background:#edf2f7}"
        "td{min-width:2rem}.missing,.blank{color:#64748b;background:#f8fafc}.missing{text-align:center}"
        "section{margin-bottom:3rem}.original{position:sticky;top:1rem;align-self:start;max-height:90vh;overflow:auto}"
        ".canvas{position:relative}.canvas img{display:block}.canvas svg{position:absolute;inset:0;width:100%;height:100%;pointer-events:none}"
        ".canvas rect{fill:#ffd43b44;stroke:#e54b00;stroke-width:2}"
        "article{padding:.5rem;border-bottom:1px solid #ddd}.locate{cursor:pointer}"
        "@media(max-width:800px){.compare{grid-template-columns:1fr}.original{max-height:44vh;background:white}}</style>"
        f"<h1>{args.engine} 年报解析样页抽检</h1><p>行列从 0 开始。蓝底为解析器标记的表头。"
        "空表示已提取的空单元格，· 表示该位置无单元格。宽表可横向滚动。</p>"
        + ("<p>MinerU 合并后的跨页表格以导出的表块页号展示，个别行可能来自后续页面。</p>"
           if args.engine == "mineru" else "")
        + "".join(samples) + """<script>
        document.addEventListener('click', event => {
          const button = event.target.closest('.locate');
          if (!button) return;
          const panel = button.closest('.compare').querySelector('.original');
          const svg = panel.querySelector('svg');
          const box = svg.querySelector('rect');
          const [x, y, right, bottom] = button.dataset.box.split(' ').map(Number);
          box.setAttribute('x', x);
          box.setAttribute('y', y);
          box.setAttribute('width', right - x);
          box.setAttribute('height', bottom - y);
          box.setAttribute('visibility', 'visible');
          panel.scrollTop = (y + bottom) / 2 * svg.clientHeight / svg.viewBox.baseVal.height - panel.clientHeight / 2;
        });
        </script></html>""", encoding="utf-8")


if __name__ == "__main__":
    main()
