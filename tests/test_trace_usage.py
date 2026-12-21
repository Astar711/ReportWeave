"""检查调用去重、实际缓存计费、并行检索和异常隔离。"""
import json
from datetime import UTC, datetime
from unittest.mock import Mock

import pytest
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from reportweave.infrastructure.deepseek import DeepSeekChat, DeepSeekError
from reportweave.observability import tracing as obs
from reportweave.observability.usage import estimate
from reportweave.rag.online.contracts import ProcessedQuery
from reportweave.rag.online.retrieval.hybrid import hybrid_retrieve


@pytest.fixture
def exporter(monkeypatch):
    """仅在内存中检查导出内容。"""
    provider = obs._provider()
    sink = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(sink))
    monkeypatch.setattr(obs, "provider", provider)
    yield sink
    provider.shutdown()


def test_actual_usage(monkeypatch, exporter):
    """模拟一次失败请求和两次成功请求，缓存只计入输入一次。"""
    connection = Mock()
    monkeypatch.setattr("reportweave.infrastructure.deepseek.HTTPSConnection", connection)
    response = connection.return_value.getresponse.return_value
    response.status = 503
    llm = DeepSeekChat(api_key="private-key")
    task = obs.begin_task()
    with obs.task_scope(task):
        with pytest.raises(DeepSeekError):
            llm._request([], "agent")
        response.status = 200
        for stage in ["agent", "judge"]:
            response.read.return_value = json.dumps({
                "usage": {"prompt_tokens": 100, "completion_tokens": 10, "prompt_cache_hit_tokens": 30,
                          "prompt_cache_miss_tokens": 70},
                "choices": [{"finish_reason": "stop", "message": {"content": "sensitive-result"}}]})
            llm._request([], stage)
    obs.finish_task(task, "completed")
    spans = exporter.get_finished_spans()
    assert len(spans) == 4 and all(s.parent.span_id == task.root.context.span_id for s in spans[:-1])
    attrs = spans[-1].attributes
    assert attrs["rw.calls"] == 3 and attrs["rw.measured_calls"] == attrs["rw.priced_calls"] == 2
    assert attrs["rw.input_tokens"] == 200 and attrs["rw.cache_hit_tokens"] == 60
    assert not attrs["rw.cost_complete"] and not attrs["rw.usage_complete"]
    assert all("private-key" not in s.to_json() and "sensitive-result" not in s.to_json() for s in spans)


def test_price_boundaries():
    """工作日高峰按区间，非高峰按单值，陌生模型不套价。"""
    monday = datetime(2026, 12, 21, 2, tzinfo=UTC)
    assert estimate("deepseek-flash", 0, 1000000, 0, monday) == (.15, .3)
    assert estimate("deepseek-flash", 0, 1000000, 0, monday.replace(hour=10)) == (.15, .15)
    assert estimate("unknown", 1, 1, 1, monday) is None


def test_retrieval_propagation(exporter):
    """词法线程和向量分支必须拥有同一父节点。"""
    fts, vectors, embedder = Mock(), Mock(), Mock()
    fts.search.return_value = vectors.search.return_value = []
    embedder.embed.return_value = [[0.1]]
    hybrid_retrieve(ProcessedQuery("private", "private", ("x",), "private"), "v",
                    fts=fts, vectors=vectors, embedder=embedder, limit=4)
    spans = {s.name: s for s in exporter.get_finished_spans()}
    for name in ["rag.bm25", "rag.dense", "rag.embed"]:
        assert spans[name].parent.span_id == spans["rag.hybrid"].context.span_id
        assert "private" not in spans[name].to_json()
