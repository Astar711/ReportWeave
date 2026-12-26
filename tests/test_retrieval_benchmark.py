from math import log2
from types import SimpleNamespace as NS

import pytest
from reportweave.evaluation.retrieval.benchmark import score, compare
from reportweave.rag.core.configuration import Retrieval


def test_binary_ndcg_and_fact_coverage():
    labels = {"doc": {"a": {"f1"}, "b": {"f1", "f2"}}}
    result = score(["f1", "f2"], labels, {"doc": ["x", "b", "b", "a"]}, 3)
    assert result["ndcg"] == pytest.approx((1/log2(3))/(1 + 1/log2(3)))
    assert result["recall"] == result["complete"] == 1
    assert result["rr"] == .5
    assert score(["f1", "f2"], labels, {"doc": ["a", "b"]}, 1)["recall"] == .5
    assert score(["f1"], {"doc": {}}, {}, 5)["ndcg"] == 0


def test_failing_trial_keeps_denominator():
    case = NS(id="1", kind="text", targets=["target"], question="负责人")
    chunk = NS(document_version_id="d", chunk_id="a", text="负责人张三", usage="evidence",
               sources=[NS(pdf_page=1)])
    reader = NS(index_version_id="idx", read=lambda doc: NS(chunks=[chunk]))
    facts = {"target": dict(value="张三", sources=[dict(doc="ref", page=1, quote="负责人张三")])}
    def search(**kwargs):
        if kwargs["query"] == "失败":
            raise RuntimeError("failure")
        kwargs["observe"](NS(document_version_id="d"), {"context": [chunk], "dense": []})
    second = NS(id="2", kind="text", targets=["target"], question="失败")
    report, = compare([case, second], facts, {"ref":"d"}, reader, search, {"test":Retrieval(mode="bm25", rerank=False)}, 5, lambda d: None)
    assert set(report["summary"]["stages"]) == {"context", "bm25", "rrf"}
    assert report["summary"]["failed"] == 1
    assert report["summary"]["stages"]["context"]["recall"] == .5
    assert report["rows"][1]["ms"] is None
