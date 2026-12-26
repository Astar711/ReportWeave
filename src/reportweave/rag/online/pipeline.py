"""每次请求生成独立执行视图，共享只读模型，保持原有预算和取消检查。"""
from dataclasses import replace
from reportweave.rag.core.configuration import Retrieval
from reportweave.rag.online.retrieval.reranker import BgeReranker


def configure(search, options: Retrieval):
    settings = search.settings.model_copy(update=options.model_dump(
        exclude={"rerank","result_limit","mode","aliases"}))
    model = search.reranker if options.rerank else None
    if options.rerank and model is None:
        raise RuntimeError("精排服务未加载")
    if isinstance(model, BgeReranker):
        from copy import copy
        model = copy(model)
        model.batch_size = options.rerank_batch_size
        model.max_length = options.rerank_max_length
    return replace(search, settings=settings, reranker=model, mode=options.mode, aliases=options.aliases)


def execute(search, options: Retrieval, **request):
    request["limit"] = min(request["limit"],options.result_limit)
    return configure(search,options)(**request)
