"""工作台 V2 标注集入口。只使用当前库可见且摘要匹配的已登记年报。"""
from pathlib import Path

from reportweave.domain.access import AccessDenied, Permission
from reportweave.evaluation.dataset import digest, load
from reportweave.evaluation.retrieval.benchmark import compare, documents_for
from reportweave.infrastructure.settings import IndexSettings, load_settings
from reportweave.rag.online.context.chunk_reader import ChunkReader
from .builds import authorized_documents


def bank(workbench, token, library):

    with workbench.access.db.sessions() as session:
        actor = workbench.access.require_permission(session, token, Permission.DOCUMENT)
        allowed = authorized_documents(workbench.access, session, actor, library)
    manifest, facts, cases = load(Path("evaluation_data_v2"))
    reports = workbench.reports.list_reports(token)
    versions = dict.fromkeys(manifest["pdf"])
    for report in reports:
        key = f"{report.stock_code}_{report.report_year}"
        if key in versions and report.document_version_id in allowed:
            doc = workbench.reports.documents.get_version(report.document_version_id)
            if doc and doc.sha256 == manifest["pdf"][key]:
                versions[key] = doc.version_id
    eligible = {c.id: c for c in cases if c.targets and not c.previous and
                all(versions[key] for key in documents_for(c, facts))}
    fingerprint = digest([manifest, facts, [c.model_dump() for c in cases]])
    return eligible, facts, versions, fingerprint


def catalog(workbench, token, library):
    cases, _, _, fingerprint = bank(workbench, token, library)
    return dict(dataset=fingerprint, cases=[dict(id=c.id, kind=c.kind, split=c.split) for c in cases.values()])


def evaluate(workbench, token, library, body):
    cases, facts, versions, fingerprint = bank(workbench, token, library)
    manifest = workbench.reports.manifest()
    if (body.index_version != manifest.index_version_id or body.dataset != fingerprint
            or any(key not in cases for key in body.cases)):
        raise ValueError("评估范围已改变")
    selected = [cases[key] for key in body.cases]
    if len({c.split for c in selected}) != 1:
        raise ValueError("不同数据划分应分别评估")
    settings = load_settings(None, "index", IndexSettings, {})
    reader = ChunkReader(manifest, settings.chunk_directory)
    if workbench.debug_search is None:
        raise RuntimeError("检索服务未加载")

    def authorize(doc):
        access = workbench.access
        with access.db.sessions() as session:
            actor = access.require_permission(session, token, Permission.DOCUMENT)
            if doc not in authorized_documents(access, session, actor, library):
                raise AccessDenied()

    results = compare(selected, facts, versions, reader, workbench.debug_search,
                      body.strategies, body.k, authorize)
    for doc in {versions[key] for case in selected for key in documents_for(case, facts)}:
        authorize(doc)
    report = dict(index_version=manifest.index_version_id, dataset=fingerprint, split=selected[0].split,
                k=body.k, results=results)
    from .operations import record
    record(workbench, token, library, "benchmark", body, report,
           sorted({versions[key] for case in selected for key in documents_for(case, facts)}))
    return report
