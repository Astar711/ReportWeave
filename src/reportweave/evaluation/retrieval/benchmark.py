"""在固定文档范围内比较在线检索方案。标注仅用于离线判分。"""
from math import ceil, log2
from statistics import mean
from time import perf_counter

from reportweave.domain.access import AccessDenied
from ..grading import rank_metrics, supports


def documents_for(case, facts):
    """与 V2 独立检索基线相同，按每个事实首个来源确定检索范围。"""
    return sorted({facts[key]["sources"][0]["doc"] for key in case.targets})


def relevance(chunks, doc, targets, facts, versions):
    """全量切片确定二元相关性，避免仅用本次返回的候选构造理想排序。"""
    relevant = {}
    for chunk in chunks:
        if chunk.document_version_id != doc:
            raise AccessDenied()
        row = dict(text=chunk.text, pages=[s.pdf_page for s in chunk.sources], usage=chunk.usage)
        matches = {key for key in targets if supports(facts[key], doc, row, versions)}
        if matches:
            relevant[chunk.chunk_id] = matches
    return relevant


def score(targets, labels, ranked, k):
    """事实最佳名次跨文档取最小值。二元 nDCG 先逐文档计算，再按题平均。"""
    ranks = dict.fromkeys(targets)
    gains = []
    for doc, relevant in labels.items():
        ideal = sum(1 / log2(i + 2) for i in range(min(k, len(relevant))))
        dcg, seen = 0.0, set()
        for position, key in enumerate(ranked.get(doc, ())[:k], 1):
            if key in seen or key not in relevant:
                continue
            seen.add(key)
            dcg += 1 / log2(position + 1)
            for fact in relevant[key]:
                if ranks[fact] is None or position < ranks[fact]:
                    ranks[fact] = position
        gains.append(dcg / ideal if ideal else 0.0)
    return dict(**rank_metrics(ranks), ndcg=mean(gains))


def summary(rows):
    """缺失或失败按零保留在质量分母，延迟只统计成功执行的题目。"""
    times = sorted(r["ms"] for r in rows if not r["failed"])
    stages = {}
    for stage in sorted({s for row in rows for s in row["stages"]}):
        stages[stage] = {name: mean(r["stages"].get(stage, {}).get(key, 0) for r in rows)
                         for name, key in (("recall", "recall"), ("mrr", "rr"), ("ndcg", "ndcg"),
                                           ("hit", "hit"), ("complete", "complete"))}
    return dict(total=len(rows), failed=len(rows)-len(times), stages=stages,
                p50_ms=times[ceil(.5*len(times))-1] if times else None,
                p95_ms=times[ceil(.95*len(times))-1] if times else None)


def compare(cases, facts, versions, reader, search, strategies, k, authorize):
    """同题轮换方案顺序。计时只覆盖检索调用，不含标注构建与权限复查。"""
    results = {name: [] for name in strategies}
    names = list(strategies)
    for offset, case in enumerate(cases):
        docs = [versions[key] for key in documents_for(case, facts)]
        labels = {}
        for doc in docs:
            authorize(doc)
            labels[doc] = relevance(reader.read(doc).chunks, doc, case.targets, facts, versions)
        start = offset % len(names)
        for name in names[start:] + names[:start]:
            elapsed, failed = 0.0, False
            plan = strategies[name]
            enabled = ["context", "rrf"]
            enabled.extend(["bm25", "dense"] if plan.mode == "hybrid" else [plan.mode])
            if plan.rerank:
                enabled.append("rerank")
            stages = {stage: {} for stage in enabled}
            for doc in docs:
                authorize(doc)

                def observe(request, items):
                    if request.document_version_id != doc:
                        raise AccessDenied()
                    for stage, chunks in items.items():
                        if any(c.document_version_id != doc for c in chunks):
                            raise AccessDenied()
                        if stage in stages:
                            stages[stage][doc] = [c.chunk_id for c in chunks[:k]]

                begin = perf_counter()
                try:
                    search(profile=strategies[name], observe=observe, query=case.question, limit=k,
                           index_version_id=reader.index_version_id, document_version_id=doc)
                except PermissionError:
                    raise
                except Exception:
                    failed = True
                    stages = {stage: {} for stage in enabled}
                    break
                elapsed += (perf_counter()-begin)*1000
            metrics = {s: score(case.targets, labels, ranks, k) for s, ranks in stages.items()}
            results[name].append(dict(id=case.id, kind=case.kind, question=case.question,
                                      failed=failed, ms=None if failed else round(elapsed, 2),
                                      no_evidence=[doc for doc in docs if not labels[doc]],
                                      stages=metrics, context=stages["context"]))
    return [dict(name=name, config=strategies[name].model_dump(), summary=summary(rows), rows=rows)
            for name, rows in results.items()]
