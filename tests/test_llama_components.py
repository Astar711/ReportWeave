"""可选框架试验的兼容性和异常边界。"""
import pytest

from reportweave.domain.parsed_documents import SourceLocation, TextBlock
from reportweave.rag.offline.chunking import llama_text
from reportweave.rag.online.contracts import RetrievalHit
from reportweave.rag.online.retrieval.llama_fusion import llama_rrf
from reportweave.rag.online.retrieval.fusion import reciprocal_rank_fusion


def paragraph(page, text):
    return TextBlock(kind="paragraph",text=text,source=SourceLocation(pdf_page=page))


def test_invalid_rank_and_budget():
    assert llama_rrf([],k=60,limit=1) == ()
    with pytest.raises(ValueError):
        llama_rrf([],k=1,limit=10)
    with pytest.raises(ValueError):
        llama_rrf([RetrievalHit("x","dense",1.,2)],k=60,limit=1)
    with pytest.raises(ValueError):
        llama_text.split_llama((),(),overlap=500)


def test_reject_dropped_text(monkeypatch):
    class Broken:
        def split_text(self,text):
            return ["尾部"]
    monkeypatch.setattr(llama_text,"_splitter",lambda _: Broken())
    with pytest.raises(ValueError):
        llama_text.split_llama((paragraph(1,"丢失尾部"),),())


def test_ties_duplicates_and_single_channel(monkeypatch):
    pytest.importorskip("llama_index.core")
    from llama_index.core.llms import MockLLM
    def forbidden(*args,**kwargs):
        raise AssertionError("融合不可生成查询")
    monkeypatch.setattr(MockLLM,"complete",forbidden)
    hits = [RetrievalHit("b","dense",1.,1),RetrievalHit("a","dense",0.,2),
            RetrievalHit("a","bm25",-1.,1),RetrievalHit("b","bm25",-2.,2)]
    for items in (hits,hits[:2],hits+[hits[0]]):
        assert llama_rrf(items,k=60,limit=2)==reciprocal_rank_fusion(items,k=59,limit=2)


def test_repeated_pages_and_amounts():
    pytest.importorskip("llama_index.core")
    text = "营业收入12.34元。"
    blocks = tuple(paragraph(i,text) for i in (1,2))
    drafts = llama_text.split_llama(blocks,(),max_chars=len(text))
    assert [d.text for d in drafts] == [text,text]
    assert [d.sources for d in drafts] == [(b.source,) for b in blocks]
