"""按 PDF 原表的年度列分别建索引，绝不按金额或跨报告去重。"""
from collections import defaultdict
from decimal import Decimal, localcontext
from hashlib import sha256

from pydantic import BaseModel, ConfigDict

from reportweave.domain.finance.ontology import ontology
from reportweave.domain.parsed_documents import SourceLocation
from reportweave.rag.offline.chunking.chunk_builder import ChunkArtifact
from reportweave.rag.offline.chunking.row_headers import balance_dates


class Observation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    document: str
    chunk: str
    stock: str
    report_year: int
    fiscal_year: int
    metric: str
    basis: str
    statement: str
    parent: str | None
    concept: str | None
    label: str
    column: int
    raw: str
    multiplier: int
    currency: str | None
    amount: Decimal
    source: SourceLocation
    context: tuple[SourceLocation, ...]
    parent_chunk: str
    parent_source: SourceLocation | None

    @property
    def key(self):
        return self.document, self.chunk, self.fiscal_year


def _parent_context(table, positions, row):
    """只跨过连续的明示子项，遇到无标记的其他科目或缺行立即停止。"""
    allowed = ontology().parents(row.metric)
    index = table.cells[0].row_index
    for i in range(index-1, -1, -1):
        cell = positions.get(i)
        if cell is None:
            break
        label = "".join(cell.text.split()).replace("：", ":")
        candidate = row.normalize_label(label)
        if candidate in allowed:
            return candidate, cell.row_source or cell.source
        if not label.startswith("其中:"):
            break
    return None, None


def row_parents(artifact: ChunkArtifact):
    """从同一物理表还原父项。索引和无索引核验共享此证明，不能跨页或按金额推定。"""
    children = [c for c in artifact.chunks if c.row_evidence and ontology().parents(c.row_evidence.metric)]
    if not children:
        return {}
    chunks = {c.chunk_id: c for c in artifact.chunks}
    positions = defaultdict(dict)
    for c in artifact.chunks:
        t = c.table
        if t and t.title_source and not c.row_evidence:
            group = (t.title_source.model_dump_json(), t.title)
            for cell in t.cells:
                if cell.column_index == 0 and cell.source.pdf_page == t.title_source.pdf_page:
                    previous = positions[group].setdefault(cell.row_index, cell)
                    if previous != cell:
                        positions[group][cell.row_index] = None
    result = {}
    for c in children:
        row = c.row_evidence
        owner = chunks.get(row.parent_chunk_id)
        if (not owner or not owner.table or not owner.table.title_source or not c.table or not c.table.cells
                or owner.document_version_id != c.document_version_id or owner.row_evidence):
            continue
        group = (owner.table.title_source.model_dump_json(), owner.table.title)
        parent, anchor = _parent_context(c.table, positions[group], row)
        if (parent and anchor and anchor.bbox and row.source.bbox and anchor.pdf_page == row.source.pdf_page
                and anchor.bbox[3] <= row.source.bbox[1]):
            result[c.chunk_id] = parent, anchor
    return result


def observations(artifact: ChunkArtifact):
    """输入来自绑定归档版本的切片，保留原单元格精度、列位置及前页证明。"""
    if not any(c.row_evidence for c in artifact.chunks):
        return
    identity = artifact.report_identity
    if identity is None:
        raise ValueError("事实缺少年报身份")
    chunks = {c.chunk_id: c for c in artifact.chunks}
    parents = row_parents(artifact)
    for c in artifact.chunks:
        row, t = c.row_evidence, c.table
        if not row:
            continue
        owner = chunks.get(row.parent_chunk_id)
        if (not owner or not owner.table or owner.row_evidence or c.usage != "evidence"
                or c.document_version_id != artifact.document_version_id
                or owner.document_version_id != c.document_version_id or not t or not t.title or not t.title_source
                or len(t.cells) < 3 or t.unit != "元" or t.currency not in (None, "人民币", "CNY")
                or row.scope not in t.title or t.cells[-2].column_index >= t.cells[-1].column_index
                or row.label not in c.text or not any(x.source.pdf_page == row.source.pdf_page for x in owner.table.cells)):
            raise ValueError("年度行缺少一致的原块、出处、年份或计量单位")
        if t.metadata:
            kind = t.metadata.statement_type
            scale = t.metadata.measure.multiplier
            expected = {"consolidated":"合并", "parent_company":"母公司"}.get(t.metadata.scope)
            if expected != row.scope or t.metadata.measure.currency not in (None, "CNY"):
                raise ValueError("行口径与元数据冲突")
        elif "利润表" in t.title:
            kind = "income_statement"
            # 旧的并列表格只有原列和逐字单位说明，不按数值比率猜测单位。
            scale = 1000 if "原表人民币千元 " in c.text else 1
        else:
            raise ValueError("年度行缺少报表类型")
        if kind not in ("income_statement","balance_sheet","cash_flow") or scale not in (1,1000,10000,1000000,100000000):
            raise ValueError("不支持的报表或单位倍率")
        years = (identity.report_year, identity.report_year-1)
        if kind == "balance_sheet":
            dates = balance_dates(t.metadata, identity.report_year)
            if not dates:
                raise ValueError("资产负债表缺少明确的年末时点")
            years = tuple(d.year for d in dates if d.month == 12)
        if row.years != years:
            raise ValueError("年度行与报表列时点不一致")
        parent, anchor = parents.get(c.chunk_id, (None, None))
        concept = ontology().identify(row.metric, kind, row.scope, parent)
        for year, value, cell in zip(row.years, row.amounts, t.cells[-2:][:len(years)], strict=True):
            raw = "".join(cell.text.split())
            amount = Decimal(value.replace(",", ""))
            with localcontext() as ctx:
                ctx.prec = len(raw) + 16
                if (not amount.is_finite() or Decimal(raw.replace(",", ""))*scale != amount
                        or cell.row_source != row.source
                        or not any(f"{year}年{suffix}：{value}" in c.text for suffix in ("度", "12月31日"))):
                    raise ValueError("年度列、原始金额与标准金额不一致")
            yield Observation(document=artifact.document_version_id, stock=identity.stock_code,
                              report_year=identity.report_year, fiscal_year=year, metric=row.metric,
                              basis=row.scope, chunk=c.chunk_id, label=row.label, column=cell.column_index,
                              raw=raw, amount=amount, multiplier=scale, currency=t.currency,
                              statement=kind, concept=concept, parent=parent, parent_source=anchor,
                              source=row.source, context=t.context_sources, parent_chunk=row.parent_chunk_id)


def digest(records):
    h = sha256()
    for item in sorted(records, key=lambda v:v.key):
        h.update(item.model_dump_json().encode() + b"\n")
    return h.hexdigest()
