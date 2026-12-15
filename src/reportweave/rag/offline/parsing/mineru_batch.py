"""本地导出整本年报的 MinerU 2.7.6 结果，限制单次载入的 PDF 页数。"""

import argparse
import json
from hashlib import sha256
from pathlib import Path
from time import perf_counter

import pymupdf
from reportweave.infrastructure.settings import MinerUBatchSettings, load_settings


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", type=Path, default=Path("data/reports/2023-2025"))
    cli.add_argument("--output", type=Path, default=Path("docs/parsing_audit/mineru"))
    cli.add_argument("--config", type=Path)
    cli.add_argument("--window", type=int)
    cli.add_argument("--mode", choices=("txt", "auto", "ocr"))
    cli.add_argument("--formula", action=argparse.BooleanOptionalAction, default=None)
    args = cli.parse_args()
    try:
        options = load_settings(args.config, "mineru", MinerUBatchSettings, {
            "window": args.window, "mode": args.mode, "formula": args.formula,
        })
    except (OSError, ValueError) as error:
        cli.error(str(error))
    from mineru.cli.common import do_parse

    paths = sorted(args.source.glob("*.pdf"))
    if not paths:
        cli.error("需要包含 PDF 的输入目录")
    args.output.mkdir(parents=True, exist_ok=True)
    for path in paths:
        pdf_bytes = path.read_bytes()
        digest = sha256(pdf_bytes).hexdigest()
        with pymupdf.open(stream=pdf_bytes) as pdf:
            pages = len(pdf)
        suffix = "" if options.mode == "txt" and not options.formula else f"-{options.mode}-f{int(options.formula)}"
        windows = args.output / "windows" / f"{path.stem}-{digest[:16]}-w{options.window}{suffix}"
        merged = []
        seconds = 0.0
        for begin in range(0, pages, options.window):
            end = min(begin + options.window, pages)
            name = f"{begin + 1:03d}-{end:03d}"
            export = windows / name / "txt" / f"{name}_content_list.json"
            timing = export.with_name("elapsed.json")
            if not timing.exists():
                start = perf_counter()
                do_parse(
                    str(windows), [name], [pdf_bytes], ["ch"], backend="pipeline", parse_method=options.mode,
                    formula_enable=options.formula, table_enable=True, start_page_id=begin, end_page_id=end - 1,
                    f_draw_layout_bbox=False, f_draw_span_bbox=False, f_dump_md=False,
                    f_dump_middle_json=False, f_dump_model_output=False, f_dump_orig_pdf=False,
                )
                timing.write_text(json.dumps(perf_counter() - start), encoding="utf-8")
            for item in json.loads(export.read_text(encoding="utf-8")):
                if not 0 <= item["page_idx"] < end - begin:
                    raise ValueError(f"{path.name}：窗口 {name} 导出页号超界")
                item["page_idx"] += begin
                merged.append(item)
            seconds += json.loads(timing.read_text(encoding="utf-8"))
            print(f"{path.name}: {end}/{pages} pages", flush=True)
        target = args.output / "exports" / path.stem / options.mode
        target.mkdir(parents=True, exist_ok=True)
        (target / f"{path.stem}_content_list.json").write_text(
            json.dumps(merged, ensure_ascii=False), encoding="utf-8",
        )
        (args.output / f"{path.stem}.timing.json").write_text(
            json.dumps({"seconds": seconds, "exit_code": 0, "pages": pages,
                        "formula": options.formula, "window": options.window, "mode": options.mode,
                        "sha256": digest}), encoding="utf-8",
        )


if __name__ == "__main__":
    main()
