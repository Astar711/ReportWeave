"""将同一组 PDF 样页的原图与各解析器的原始结构并排展示。"""

import argparse
import base64
import json
from hashlib import sha256
from html import escape
from importlib.metadata import version
from pathlib import Path
from time import perf_counter

import pymupdf

from reportweave.domain.parsed_documents import ParsedDocument, TableBlock, TextBlock
from reportweave.evaluation.parsing.audit import _table_html
from reportweave.rag.offline.parsing.adapters import DeepDocParser, DoclingParser, MinerUParser
from reportweave.rag.offline.parsing.parser import PyMuPdfParser


STYLES = """
body{font:15px system-ui,sans-serif;margin:24px;color:#233042;background:#f6f8fb}
.comparison{display:grid;grid-template-columns: minmax(350px, 1fr) minmax(490px, 1.5fr);gap:20px}
img{width:100%;height:auto;border:1px solid #ccd5df}
article{margin-top:12px;padding:12px;background:white;border:1px solid #ccd5df;border-radius:6px}
details{margin:.5rem 0} summary{cursor:pointer} pre{white-space:pre-wrap;overflow-wrap:anywhere}
.table-scroll{overflow:auto;max-height:450px} table{border-collapse:collapse;font-size:13px}
td,th{border:1px solid #ccd5df;padding:4px 8px;white-space:pre-wrap} th{background:#eaf1fa}
thead{position:sticky;top:0} .blank,.missing{color:#8591a2} .status{color:#89501b}
@media(max-width:900px){.comparison{grid-template-columns:1fr}}
"""


def run_parser(parser, pdf_path, name, page_count):
    start = perf_counter()
    try:
        blocks = parser.parse(pdf_path)
        pages = {location.pdf_page for block in blocks for location in
                 ((block.source,) if isinstance(block, TextBlock) else block.sources)}
        if not pages or max(pages) > page_count:
            raise ValueError("结果为空或页号超出样页范围，请检查导出文件是否来自样页 PDF")
        status = {"state": "available", "sample_pages": sorted(pages),
                  "seconds": round(perf_counter() - start, 3)}
        return ParsedDocument(document_version_id=name, blocks=blocks), status
    except Exception as exc:
        return None, {"state": "error", "detail": f"{type(exc).__name__}: {exc}"}


def render_engine(label, document, status, page):
    heading = f"<h3>{escape(label)}</h3>"
    article = f'<article data-engine="{label}">'
    if document is None:
        return f'{article}{heading}<p class="status">{escape(status["detail"])}</p></article>'
    parts = []
    for block in document.blocks:
        if isinstance(block, TableBlock) and any(s.pdf_page == page for s in block.sources):
            parts.append(_table_html(block, page))
        elif isinstance(block, TextBlock) and block.source.pdf_page == page:
            parts.append(f"<pre>{escape(block.text)}</pre>")
    message = "".join(parts) or '<p class="status">本页未返回解析块。</p>'
    return f"{article}{heading}{message}</article>"


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--pdf", type=Path, default=Path("data/reports/2023-2025/000858_2025.pdf"))
    cli.add_argument("--pages", nargs=2, type=int, default=(56, 57), metavar=("START", "END"))
    cli.add_argument("--output", type=Path, default=Path("docs/parser_comparison"))
    cli.add_argument("--mineru-json", type=Path, help="由同一份样页 PDF 生成的 Content List V1 JSON")
    cli.add_argument("--deepdoc-json", type=Path, help="由同一份样页 PDF 生成的 RAGFlow DocItem JSON")
    cli.add_argument("--skip-docling", action="store_true", help="跳过本地 Docling 模型推理")
    cli.add_argument("--docling-ocr", action="store_true", help="启用 Docling OCR；样页默认读取原生文字")
    args = cli.parse_args()
    first, last = args.pages
    output = args.output
    output.mkdir(parents=True, exist_ok=True)
    sample_path = output / f"sample_{first}_{last}.pdf"
    with pymupdf.open(args.pdf) as original, pymupdf.open() as sample:
        if not 1 <= first <= last <= len(original):
            cli.error("页码应使用原 PDF 的物理页序并且位于有效范围内")
        sample.insert_pdf(original, from_page=first - 1, to_page=last - 1)
        sample.save(sample_path, no_new_id=True)

    engines = {
        "PyMuPDF": (PyMuPdfParser(), ""),
        "Docling": (None if args.skip_docling else DoclingParser(ocr=args.docling_ocr),
                    "本次运行跳过本地模型推理。"),
        "MinerU": (MinerUParser(args.mineru_json) if args.mineru_json else None,
                   "缺少这份样页的 MinerU Content List V1 导出。"),
        "DeepDoc": (DeepDocParser(args.deepdoc_json) if args.deepdoc_json else None,
                    "缺少这份样页的 RAGFlow DeepDoc DocItem 导出。"),
    }
    sample_digest = sha256(sample_path.read_bytes()).hexdigest()
    summary = {"pdf": str(args.pdf), "original_pages": list(range(first, last + 1)),
               "sample_sha256": sample_digest, "engines": {}}
    documents = {}
    for label, (parser, unavailable) in engines.items():
        name = f"{args.pdf.stem}:{first}-{last}:{sample_digest}"
        document, status = (run_parser(parser, sample_path, name, last - first + 1) if parser else
                            (None, {"state": "unavailable", "detail": unavailable}))
        summary["engines"][label] = status
        if label in {"MinerU", "DeepDoc"}:
            status["execution"] = "export_import"
        else:
            status["execution"] = "local_parser"
        if label == "Docling":
            status["ocr"] = args.docling_ocr
        documents[label] = document
        if document is not None:
            if label in {"PyMuPDF", "Docling"}:
                status["version"] = version(label)
            artifact = output / f"{label.lower()}.json"
            artifact.write_text(document.model_dump_json(indent=2), encoding="utf-8")
            status["artifact"] = artifact.name
        print(f"{label}: {status['state']}", flush=True)

    sections = []
    with pymupdf.open(sample_path) as sample:
        for index, page in enumerate(sample, start=1):
            png = base64.b64encode(page.get_pixmap(dpi=125).tobytes("png")).decode("ascii")
            engines_html = "".join(render_engine(label, documents[label], status, index)
                                   for label, status in summary["engines"].items())
            sections.append(f'<section><h2>原 PDF 第 {first + index - 1} 页</h2>'
                            f'<div class="comparison"><div><img alt="PDF 原页" '
                            f'src="data:image/png;base64,{png}"></div><div>{engines_html}</div></div></section>')

    title = f"{args.pdf.name} · 第 {first}–{last} 页解析对照"
    choices = "".join(f'<option value="{label}">{label}</option>' for label in engines)
    html = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width"><title>{escape(title)}</title>'
            f'<style>{STYLES}</style><h1>{escape(title)}</h1>'
            '<p>四种入口使用同一份样页。展示清洗前的解析结果，JSON 中的页号从样页第 1 页开始。'
            '表格保留各引擎的行列及合并单元格，可直接检查年度与金额是否同列。'
            '外部 JSON 的计时仅覆盖导入和转换。</p>'
            f'<label>显示解析器 <select id="engine"><option value="">全部</option>{choices}</select></label>'
            + "".join(sections)
            + """<script>
            const select = document.querySelector('#engine');
            select.addEventListener('change', () => {
              for (const card of document.querySelectorAll('[data-engine]')) {
                card.hidden = !!select.value && card.dataset.engine !== select.value;
              }
            });
            </script></html>""")
    (output / "comparison.html").write_text(html, encoding="utf-8")
    (output / "summary.json").write_text(json.dumps(summary, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main()
