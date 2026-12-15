"""从 PDF 前部页面识别报告身份。"""

import re
from dataclasses import dataclass
from pathlib import Path

import pymupdf

from reportweave.domain.documents import (
    IdentificationEvidence,
    PendingIdentification,
    ReportIdentity,
    ReportType,
)


_FRONT_PAGE_LIMIT = 10
_FILENAME_PATTERN = re.compile(
    r"(?P<stock_code>[0-9]{6})[_-](?P<report_year>[1-9][0-9]{3})"
)
_TITLE_PATTERN = re.compile(
    r"(?:[^：:。]{1,60}公司\s*)?"
    r"(?P<year>[1-9][0-9]{3})\s*(?:年\s*)?年度报告"
    r"(?:\s*(?P<edition>全文|摘要)|\s*[（(]\s*(?P<parenthesized_edition>全文|摘要)\s*[）)])?"
)
_STOCK_CODE_PATTERN = re.compile(
    r"(?:证券代码|股票代码|公司代码)\s*[:：]?\s*(?P<code>[0-9]{6})(?![0-9])"
)
_FINANCIAL_SECTION_PATTERN = re.compile(r"^第[一二三四五六七八九十0-9]+节\s*财务报告")


@dataclass(frozen=True)
class IdentifiedReport:
    """识别成功的报告身份和依据，供版本登记使用。"""

    identity: ReportIdentity
    identification_evidence: tuple[IdentificationEvidence, ...]


def identify_report(
    pdf_path: Path, *, pdf_bytes: bytes | None = None
) -> IdentifiedReport | PendingIdentification:
    """读取本地 PDF，身份缺失或冲突时返回待核实结果。"""

    filename_hints = _extract_filename_hints(pdf_path)
    pages = _read_front_pages(pdf_path, pdf_bytes)
    return _resolve_identity(pdf_path, filename_hints, _extract_pdf_identity(pages))


def check_filename_identity(pdf_path: Path, identity: ReportIdentity) -> PendingIdentification | None:
    """检查当前文件名是否与已确认的 PDF 身份冲突。"""

    hints = _extract_filename_hints(pdf_path)
    confirmed = identity.model_dump(mode="json")
    conflicts = _filename_conflicts(hints, confirmed)
    if not conflicts:
        return None
    return PendingIdentification(
        source_path=pdf_path,
        reason="，".join(conflicts),
        observed_fields={
            **{f"filename_{field}": value for field, value in hints.items()},
            **{f"pdf_{field}": value for field, value in confirmed.items()},
        },
    )


def _extract_filename_hints(pdf_path: Path) -> dict[str, str | int]:
    """从符合命名约定的文件名提取代码和年度候选。"""

    match = _FILENAME_PATTERN.fullmatch(pdf_path.stem)
    if match is None:
        return {}
    return {"stock_code": match["stock_code"], "report_year": int(match["report_year"])}


def _read_front_pages(pdf_path: Path, pdf_bytes: bytes | None) -> list[tuple[int, str]]:
    """读取 PDF 前十页的文本，返回从 1 开始的物理页序。"""

    document = (
        pymupdf.open(pdf_path)
        if pdf_bytes is None
        else pymupdf.open(stream=pdf_bytes, filetype="pdf")
    )
    with document as pdf:
        return [
            (page.number + 1, page.get_text(sort=True))
            for page in pdf.pages(0, min(pdf.page_count, _FRONT_PAGE_LIMIT))
        ]


def _extract_pdf_identity(
    pages: list[tuple[int, str]],
) -> dict[str, dict[str | int, IdentificationEvidence]]:
    """按字段收集正文中的候选值，并为每个值保留首次出现的依据。"""

    stock_codes: dict[str | int, IdentificationEvidence] = {}
    report_years: dict[str | int, IdentificationEvidence] = {}
    report_types: dict[str | int, IdentificationEvidence] = {}
    financial_section: IdentificationEvidence | None = None

    for page_number, text in pages:
        for match in _STOCK_CODE_PATTERN.finditer(text):
            stock_codes.setdefault(
                match["code"],
                IdentificationEvidence(pdf_page=page_number, excerpt=match[0]),
            )

        for raw_line in text.splitlines():
            line = raw_line.strip()
            title = _TITLE_PATTERN.fullmatch(line)
            if title is not None:
                evidence = IdentificationEvidence(pdf_page=page_number, excerpt=line)
                report_years.setdefault(int(title["year"]), evidence)
                edition = title["edition"] or title["parenthesized_edition"]
                if edition == "全文":
                    report_types.setdefault(ReportType.ANNUAL_REPORT_FULL, evidence)
                elif edition == "摘要":
                    report_types.setdefault(ReportType.ANNUAL_REPORT_SUMMARY, evidence)
            elif financial_section is None and _FINANCIAL_SECTION_PATTERN.match(line):
                financial_section = IdentificationEvidence(pdf_page=page_number, excerpt=line)

    # 部分全文的标题只写「年度报告」，用财务报告章节补充类型依据。
    if report_years and not report_types and financial_section is not None:
        report_types[ReportType.ANNUAL_REPORT_FULL] = financial_section

    return {
        "stock_code": stock_codes,
        "report_year": report_years,
        "report_type": report_types,
    }


def _resolve_identity(
    pdf_path: Path,
    filename_hints: dict[str, str | int],
    pdf_identity: dict[str, dict[str | int, IdentificationEvidence]],
) -> IdentifiedReport | PendingIdentification:
    """核对正文和文件名，汇总缺失或冲突字段供人工确认。"""

    observed_fields = {f"filename_{field}": value for field, value in filename_hints.items()}
    confirmed: dict[str, str | int] = {}
    evidence: list[IdentificationEvidence] = []
    problems: list[str] = []

    for field, candidates in pdf_identity.items():
        if not candidates:
            problems.append(f"PDF 中未找到 {field}")
            continue
        if len(candidates) > 1:
            observed_fields[f"pdf_{field}"] = "、".join(map(str, candidates))
            problems.append(f"PDF 中的 {field} 存在冲突")
            continue

        value, source = next(iter(candidates.items()))
        observed_fields[f"pdf_{field}"] = value
        confirmed[field] = value
        if source not in evidence:
            evidence.append(source)

    problems.extend(_filename_conflicts(filename_hints, confirmed))
    if problems:
        return PendingIdentification(
            source_path=pdf_path, reason="，".join(problems), observed_fields=observed_fields
        )

    return IdentifiedReport(
        identity=ReportIdentity.model_validate(confirmed),
        identification_evidence=tuple(evidence),
    )


def _filename_conflicts(
    hints: dict[str, str | int], confirmed: dict[str, str | int]
) -> list[str]:
    """用同一规则检查新识别与复用场景中的文件名冲突。"""

    return [
        f"文件名与 PDF 的 {field} 不一致"
        for field, value in hints.items()
        if field in confirmed and confirmed[field] != value
    ]
