"""从 MinerU 已保存的解析结果生成按页巡检索引。"""

import argparse
import json
from collections import Counter, defaultdict
from html import escape
from pathlib import Path

from reportweave.domain.parsed_documents import ParsedDocument, TableBlock
from reportweave.evaluation.parsing.audit import FINDING_LABELS, _sample_html
from reportweave.rag.offline.parsing.inspection import inspect_document


STYLE = """<style>
body{font:16px system-ui;margin:1.5rem;color:#202124} a{color:#0645ad}
.compare{display:grid;grid-template-columns:1fr 1.3fr;gap:1rem}
.compare>div{min-width:0}.original{position:sticky;top:1rem;align-self:start;max-height:90vh;overflow:auto}
.canvas{position:relative}.canvas img{width:100%;display:block}
.canvas svg{position:absolute;inset:0;width:100%;height:100%;pointer-events:none}
.canvas rect{fill:#ffd43b44;stroke:#e54b00;stroke-width:2}
.table-scroll{overflow:auto}table{border-collapse:collapse}
td,th{border:1px solid #ccc;padding:.3em;white-space:pre-wrap}
article{padding:.5rem;border-bottom:1px solid #ddd}pre{white-space:pre-wrap}
@media(max-width:800px){.compare{grid-template-columns:1fr}.original{max-height:44vh;background:white}}
</style>"""

LOCATE = """<script>
document.addEventListener('click', event => {
  const button = event.target.closest('.locate');
  if (!button) return;
  const panel = document.querySelector('.original');
  const svg = panel.querySelector('svg');
  const box = svg.querySelector('rect');
  const [x,y,right,bottom] = button.dataset.box.split(' ').map(Number);
  for (const [key,value] of Object.entries({x,y,width:right-x,height:bottom-y,visibility:'visible'}))
    box.setAttribute(key,value);
  panel.scrollTop = (y+bottom)/2*svg.clientHeight/svg.viewBox.baseVal.height-panel.clientHeight/2;
});
</script>"""

LABELS = {
    **FINDING_LABELS,
    "unstructured": "未形成结构化网格",
    "row_provenance_example": "跨页合并的逐行出处示例",
    "ocr_example": "币种识别错误示例",
}


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--audit", type=Path, default=Path("docs/parsing_audit/mineru_continuations"))
    cli.add_argument("--source", type=Path, default=Path("data/reports/2023-2025"))
    args = cli.parse_args()
    output = args.audit / "findings"
    output.mkdir(exist_ok=True)
    summary = json.loads((args.audit / "summary.json").read_text(encoding="utf-8"))
    entries = []
    totals = Counter()
    for row in summary["reports"]:
        pdf = args.source / row["file"]
        raw = ParsedDocument.model_validate(
            json.loads((args.audit / "parsed" / f"{pdf.stem}.json").read_text(encoding="utf-8"))["document"])
        cleaned = ParsedDocument.model_validate_json((args.audit / "cleaned" / f"{pdf.stem}.json").read_bytes())
        inspected = inspect_document(cleaned)
        notes = defaultdict(list)
        for finding in inspected.findings:
            box = finding.source.bbox
            locate = ""
            if box:
                coords = " ".join(map(str, box))
                locate = f" <button type='button' class='locate' data-box='{coords}'>定位提示</button>"
            notes[finding.source.pdf_page].append((finding.code, escape(finding.excerpt) + locate))
        absent = {int(page): count for page, count in row["mineru_unstructured_tables_by_page"].items()}
        for page, count in absent.items():
            notes[page].extend([("unstructured", "该区域需要直接对照 PDF 原页。")] * count)
        if pdf.stem == "600519_2024":
            notes[63].append(("row_provenance_example", '合并利润表的导出表块位于本页，请与 <a href="600519_2024-64.html">第 64 页原文</a> 对照。'))
            notes[64].append(("row_provenance_example", '<a href="600519_2024-63.html">第 63 页的合并表格</a>可与本页续表对照。'))
        for block in cleaned.blocks:
            if isinstance(block, TableBlock) and any("大民币" in cell.text for cell in block.cells):
                notes[block.sources[0].pdf_page].append(("ocr_example", "表格单元格含「大民币」，请对照原页币种。"))
        for page, issues in sorted(notes.items()):
            codes = Counter(code for code, _ in issues)
            totals.update(codes.keys())
            name = f"{pdf.stem}-{page}.html"
            headline = f"{pdf.name} · PDF 第 {page} 页"
            detail = "".join(f"<li>{LABELS[code]}：{note}</li>" for code, note in dict.fromkeys(issues))
            (output / name).write_text(
                f"<!doctype html><html lang='zh-CN'><meta charset='utf-8'><title>{headline}</title>{STYLE}"
                f"<p><a href='index.html'>返回问题索引</a></p><ul>{detail}</ul>"
                + _sample_html(pdf, page, raw, cleaned, inspected, absent.get(page, 0)) + LOCATE,
                encoding="utf-8")
            labels = "，".join(f"{LABELS[code]}（{count}）" for code, count in codes.items())
            entries.append(f"<li data-codes='{' '.join(codes)}'><a href='{name}'>{headline}</a> · {labels}</li>")
    options = "".join(f"<option value='{code}'>{LABELS[code]}（{count} 页）</option>"
                      for code, count in totals.items())
    (output / "index.html").write_text(
        f"<!doctype html><html lang='zh-CN'><meta charset='utf-8'><title>MinerU 问题页索引</title>{STYLE}"
        f"<h1>MinerU 问题页索引</h1><p>共 {len(entries)} 页。巡检提示供人工核验。逐行出处与币种示例为已定位样例。</p>"
        f"<label>筛选问题 <select id='kind'><option value=''>全部</option>{options}</select></label>"
        f"<ul>{''.join(entries)}</ul>"
        "<script>document.querySelector('#kind').addEventListener('change', event => {"
        "for (const item of document.querySelectorAll('[data-codes]')) "
        "item.hidden = !!event.target.value && !item.dataset.codes.split(' ').includes(event.target.value);"
        "});</script>",
        encoding="utf-8")
    print(f"{len(entries)} pages: {output / 'index.html'}")


if __name__ == "__main__":
    main()
