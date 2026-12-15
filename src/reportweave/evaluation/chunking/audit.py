"""生成可切换策略的正文及表格切分抽检页。"""

import argparse
import base64
import json
from functools import partial
from html import escape
from pathlib import Path
from random import Random

import pymupdf

from reportweave.domain.chunks import Chunk, TableChunkContent
from reportweave.domain.parsed_documents import ParsedDocument, TableBlock, TextBlock
from reportweave.rag.offline.chunking.chunker import ChunkingConfig, chunk_document
from reportweave.rag.offline.chunking.table import split_by_rows, split_by_token_budget, split_whole_table, table_data_tokens
from reportweave.rag.offline.chunking.text import split_by_section, split_fixed_size
from reportweave.rag.offline.chunking.token_count import TOKEN_ENCODING, count_tokens


_SAMPLES = {
    "000858_2023": (26, 57, 69), "000858_2024": (58, 59, 60), "000858_2025": (56, 57),
    "600519_2023": (63,), "600519_2024": (63, 64), "600519_2025": (61, 66, 67),
}
_STYLE = """<style>
*{box-sizing:border-box}body{font:16px/1.55 system-ui;margin:0;color:#192c3a;background:#f3f6f8}
header,main{max-width:1500px;margin:auto;padding:24px}header{padding-bottom:0}
h1,h2,h3{line-height:1.2}h1{margin-top:0}h2{margin-top:0}
label{display:inline-block;margin:0 18px 12px 0}select,button{font:inherit;padding:.34em .65em}
.page{display:grid;grid-template-columns:minmax(275px,1fr) minmax(360px,1.35fr);gap:20px}
.original{align-self:start;position:sticky;top:12px;max-height:92vh;overflow:auto;border:1px solid #c4d2da;background:white}
.canvas{position:relative}.canvas img{display:block;width:100%;height:auto}
.canvas svg{position:absolute;inset:0;width:100%;height:100%;pointer-events:none}
.canvas rect{fill:#ffb02744;stroke:#cb5300;stroke-width:2}
.results{min-width:0}.cards{display:grid;gap:12px}
article{min-width:0;background:white;border:1px solid #d4dfe5;border-radius:8px;padding:14px}
article:focus-within{border-color:#376f8a}article h3{font-size:1.05rem;margin:0 0 6px}
.subtle{color:#465d69;font-size:.9rem}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}
details{margin-top:8px}summary{cursor:pointer}.table-scroll{overflow:auto;margin:.65rem 0;max-height:33vh}
table{border-collapse:collapse;min-width:100%;font-size:.88rem;font-variant-numeric:tabular-nums}
th,td{border:1px solid #d4dfe5;text-align:left;padding:.3em .6em;vertical-align:top}
thead{position:sticky;top:0;background:#e6f0f4}
@media(max-width:800px){.page{grid-template-columns:1fr}.original{max-height:42vh;top:0}header,main{padding:14px}}
</style>"""


def _table_preview(table: TableChunkContent) -> str:
    """以真实行列展示当前片段，保留合并单元格。"""
    headers: dict[int, list[str]] = {}
    for cell in table.header_cells:
        for column in range(cell.column_index, cell.column_index + cell.column_span):
            if cell.text.strip():
                headers.setdefault(column, []).append(cell.text)
    if table.metadata:
        for column in table.metadata.columns:
            if column.raw_labels:
                headers[column.column_index] = list(column.raw_labels)
    columns = max((cell.column_index + cell.column_span for cell in table.cells), default=0)
    columns = max(columns, max(headers, default=-1) + 1)
    if not table.cells:
        return ""
    cells = {(cell.row_index, cell.column_index): cell for cell in table.cells}
    verified_pages = {cell.row_index: cell.row_source.pdf_page for cell in table.cells if cell.row_source}
    show_verified_pages = bool(verified_pages)
    rows = sorted({r for cell in table.cells for r in range(cell.row_index, cell.row_index + cell.row_span)})
    occupied = set()
    rendered = []
    for row in rows:
        items = [f"<th scope='row'>{row + 1}</th>"]
        if show_verified_pages:
            items.append(f"<td>{verified_pages.get(row, '待核验')}</td>")
        for column in range(columns):
            if (row, column) in occupied:
                continue
            cell = cells.get((row, column))
            if cell is None:
                items.append("<td></td>")
                continue
            occupied.update((r, c) for r in range(row, row + cell.row_span)
                            for c in range(column, column + cell.column_span))
            items.append(f"<td rowspan='{cell.row_span}' colspan='{cell.column_span}'>"
                         f"{escape(cell.text)}</td>")
        rendered.append("<tr>" + "".join(items) + "</tr>")
    labels = []
    for column in range(columns):
        label = " / ".join(dict.fromkeys(headers.get(column, ()))) or f"列 {column + 1}"
        labels.append(f"<th scope='col'>{escape(label)}</th>")
    return ("<div class='table-scroll'><table><thead><tr><th scope='col'>解析行</th>"
            + ("<th scope='col'>已核验 PDF 页</th>" if show_verified_pages else "")
            + "".join(labels) + "</tr></thead><tbody>" + "".join(rendered) + "</tbody></table></div>")


def _chunk_card(chunk: Chunk, page: int, data_token_budget: int | None) -> str:
    locations = [source.bbox for source in chunk.sources if source.pdf_page == page and source.bbox]
    locate = (f"<button type='button' data-boxes='{escape(json.dumps(locations), quote=True)}'>定位本页原文</button>"
              if locations else "<span class='subtle'>本页暂无可高亮坐标</span>")
    source_pages = "、".join(map(str, sorted({source.pdf_page for source in chunk.sources})))
    usage = "可引用证据" if chunk.usage == "evidence" else "仅供定位与复核"
    if chunk.table:
        context = chunk.table
        title = context.title or "未关联表题"
        header_pages = "、".join(map(str, sorted({cell.source.pdf_page for cell in context.header_cells})))
        details = [f"单位 {context.unit or '待核验'}"]
        data_tokens = table_data_tokens(context)
        details.append(f"数据行 {data_tokens} token")
        if data_token_budget is not None and data_tokens > data_token_budget:
            details.append("不可分行组超预算")
        if context.currency:
            details.append(f"币种 {context.currency}")
        if header_pages:
            details.append(f"表头 PDF 第 {header_pages} 页")
        if context.continuation_of:
            details.append(f"续自 PDF 第 {context.continuation_of.pdf_page} 页")
        body = f"<p class='subtle'>{escape(' · '.join(details))}</p>{_table_preview(context)}"
        body += f"<details><summary>查看检索文本</summary><pre>{escape(chunk.text)}</pre></details>"
    else:
        title = " › ".join(chunk.section_path) or "正文"
        body = f"<pre>{escape(chunk.text)}</pre>"
    return (f"<article><h3>{escape(title)}</h3><p class='subtle'>{usage} · "
            f"来源 PDF 第 {source_pages} 页 · {len(chunk.text)} 字符 · 总计 {count_tokens(chunk.text)} token</p>"
            f"{locate}{body}</article>")


def _render_page(page, slug: str, panels: dict[str, tuple[Chunk, ...]], data_token_budget: int) -> str:
    pix = page.get_pixmap(dpi=125, alpha=False)
    image = base64.b64encode(pix.tobytes("png")).decode("ascii")
    views = []
    for key, chunks in panels.items():
        budget = data_token_budget if key.endswith("-tokens") else None
        cards = "".join(_chunk_card(chunk, page.number + 1, budget) for chunk in chunks)
        cards = cards or "<p>当前策略在该页没有对应证据块。</p>"
        views.append(f"<div data-strategy='{key}'><p>{len(chunks)} 个块涉及本页</p><div class='cards'>{cards}</div></div>")
    return (f"<section data-page='{slug}' hidden><h2>{escape(slug)}</h2><div class='page'>"
            "<div class='original'><div class='canvas'>"
            f"<img loading='lazy' alt='PDF 原页' src='data:image/png;base64,{image}'>"
            f"<svg viewBox='0 0 {page.rect.width} {page.rect.height}' aria-hidden='true'></svg></div></div>"
            f"<div class='results'>{''.join(views)}</div></div></section>")


_SCRIPT = """<script>
const pages=document.querySelector('#page'), text=document.querySelector('#text'), table=document.querySelector('#table');
function update(){
  const key=text.value+'-'+table.value;
  for(const page of document.querySelectorAll('[data-page]')){
    page.hidden=page.dataset.page!==pages.value;
    for(const view of page.querySelectorAll('[data-strategy]'))view.hidden=view.dataset.strategy!==key;
    page.querySelector('svg').replaceChildren();
  }
}
[pages,text,table].forEach(control=>control.addEventListener('change',update));
document.addEventListener('click',event=>{
  const button=event.target.closest('[data-boxes]');
  if(!button)return;
  const panel=button.closest('[data-page]').querySelector('.original'), svg=panel.querySelector('svg');
  const boxes=JSON.parse(button.dataset.boxes);
  svg.replaceChildren();
  for(const [x,y,r,b] of boxes){
    const rect=document.createElementNS('http://www.w3.org/2000/svg','rect');
    for(const [name,value] of Object.entries({x,y,width:r-x,height:b-y}))rect.setAttribute(name,value);
    svg.append(rect);
  }
  panel.scrollTop=Math.min(...boxes.map(box=>box[1]))*svg.clientHeight/svg.viewBox.baseVal.height-20;
});
update();
</script>"""


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--cleaned", type=Path, default=Path("docs/parsing_audit/mineru_row_sources/cleaned"))
    cli.add_argument("--source", type=Path, default=Path("data/reports/2023-2025"))
    cli.add_argument("--output", type=Path, default=Path("docs/chunking_audit/samples.html"))
    cli.add_argument("--max-chars", type=int, default=500)
    cli.add_argument("--overlap", type=int, default=40)
    cli.add_argument("--rows-per-chunk", type=int, default=8)
    cli.add_argument("--data-token-budget", type=int, default=256)
    cli.add_argument("--sample", choices=("fixed", "text", "financial-table"), default="fixed")
    cli.add_argument("--seed", type=int, default=42, help="随机抽样种子")
    args = cli.parse_args()
    if min(args.max_chars, args.rows_per_chunk, args.data_token_budget) < 1:
        cli.error("块长、行组大小和数据行 token 预算必须为正")
    if not 0 <= args.overlap < args.max_chars:
        cli.error("正文重叠长度须小于块长且不能为负")
    text_options = {"max_chars": args.max_chars, "overlap": args.overlap}
    texts = {"section": partial(split_by_section, **text_options),
             "section_path": partial(split_by_section, include_section_path=True, **text_options),
             "fixed": partial(split_fixed_size, **text_options)}
    tables = {"rows": partial(split_by_rows, rows_per_chunk=args.rows_per_chunk), "whole": split_whole_table,
              "tokens": partial(split_by_token_budget, data_token_budget=args.data_token_budget)}
    table_keys = {"rows": f"rows:{args.rows_per_chunk}", "whole": "whole",
                  "tokens": f"tokens:{TOKEN_ENCODING}:{args.data_token_budget}"}
    sections, options = [], []
    random = Random(args.seed)
    for stem, pages in _SAMPLES.items():
        document = ParsedDocument.model_validate_json((args.cleaned / f"{stem}.json").read_bytes())
        if args.sample != "fixed":
            table_pages = {source.pdf_page for block in document.blocks if isinstance(block, TableBlock)
                           for source in block.sources}
            if args.sample == "text":
                candidates = {block.source.pdf_page for block in document.blocks
                              if isinstance(block, TextBlock) and block.kind == "paragraph"
                              and len(block.text) >= 150} - table_pages
            else:
                candidates = {source.pdf_page for block in document.blocks
                              if isinstance(block, TableBlock) and block.metadata and block.metadata.statement_type
                              for source in block.sources}
            if not candidates:
                cli.error(f"{stem} 没有符合 {args.sample} 条件的样页")
            pages = (random.choice(sorted(candidates)),)
            print(f"{stem}: {pages[0]}")
        combinations = {
            f"{text_key}-{table_key}": chunk_document(document, ChunkingConfig(
                text_strategy, table_strategy, f"{text_key}:{args.max_chars}:overlap={args.overlap}",
                table_keys[table_key],
            ))
            for text_key, text_strategy in texts.items() for table_key, table_strategy in tables.items()
        }
        with pymupdf.open(args.source / f"{stem}.pdf") as pdf:
            for number in pages:
                slug = f"{stem} · 第 {number} 页"
                panels = {key: tuple(c for c in chunks if any(s.pdf_page == number for s in c.sources))
                          for key, chunks in combinations.items()}
                sections.append(_render_page(pdf[number - 1], slug, panels, args.data_token_budget))
                selected = " selected" if (stem, number) == ("000858_2025", 57) else ""
                options.append(f"<option{selected}>{slug}</option>")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        "<!doctype html><html lang='zh-CN'><meta charset='utf-8'><meta name='viewport' content='width=device-width'>"
        "<title>年报切分抽检</title>" + _STYLE + "<header><h1>年报切分抽检</h1>"
        "<p>左侧 PDF 原页，右侧显示当前策略在本页命中的证据块。可点击高亮来源。"
        "有明确行出处时高亮原文行，其余表格区域仍需核验。</p>"
        f"<p>计数采用 {TOKEN_ENCODING}。表格预算约束数据行，整块计数另含表头与单位。</p>"
        f"<label>样页 <select id='page'>{''.join(options)}</select></label>"
        f"<label>正文 <select id='text'><option value='section'>按章节</option>"
        "<option value='section_path'>按章节并在检索文本附路径</option><option value='fixed'>定长</option>"
        f"</select>（上限 {args.max_chars} 字符，重叠最多 {args.overlap} 字符）</label>"
        f"<label>表格 <select id='table'><option value='rows'>每 {args.rows_per_chunk} 行</option>"
        f"<option value='whole'>整表</option><option value='tokens'>{args.data_token_budget} token 预算</option>"
        "</select></label></header>"
        f"<main>{''.join(sections)}</main>{_SCRIPT}</html>", encoding="utf-8",
    )
    print(f"{len(sections)} sample pages: {args.output}")


if __name__ == "__main__":
    main()
