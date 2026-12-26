"""Evidence views are temporary. Authorization and submission use the raw receipt."""
import json
from types import SimpleNamespace as NS
import pytest
from langchain_core.messages import AIMessage, ToolMessage

from reportweave.agent.context.evidence_views import EvidenceViews, excerpt
from reportweave.agent.context.budget import ContextBudget
from reportweave.agent.runtime.guards import GuardPolicy
from reportweave.domain.chunks import Chunk
from test_turn_execution import app, ask
from test_row_delivery import setup, search
from test_fact_registry import row
from test_submission import submit


@pytest.mark.parametrize("mode", ["offload", "layered", "working"])
def test_loop_can_restore_and_keep_bound_row(app, mode):
    service, invoke, _ = app
    setup(service)
    service.policy = GuardPolicy(evidence_view=mode)
    service.budget = ContextBudget(context_window=32000, reserved_output=2048, safety_margin=1024)
    long = Chunk(document_version_id="a", chunk_id="long", kind="text", sources=[dict(pdf_page=2)],
                 text="年报的原始证据与背景材料。" * 220, usage="evidence")
    service.search_service.return_value = [row(), long]
    read = AIMessage(content="", tool_calls=[dict(name="read_evidence",args={"refs":["E2"]},id="back")])
    invoke.side_effect = [search("explore"), read, submit(bindings=[dict(id="f",ref="E1")])]
    result = ask(service, "2024年合并研发费用是多少？")
    assert result.answer and result.state.tool_calls == 2 and result.state.search_attempts == 1
    assert result.delivery.facts[0].value == 1200
    assert result.diagnostics["evidence_views"][1]["reduced_by"] > 0
    message = invoke.call_args_list[1].args[0][-1]
    visible = json.loads(message.content)["evidence_view"]
    assert visible[0]["row_evidence"]["label"] == "研发费用"
    assert visible[1]["level"] == ("index" if mode=="offload" else "excerpt")
    assert result.diagnostics["evidence_views"][1]["memo"] == (mode == "working")
    restored = json.loads(invoke.call_args_list[2].args[0][-1].content)["original"][0]
    assert restored["text"] == long.text[:2400] and restored["next"] == 2400
    assert len(service.store.load("u", "s")[0].evidence_refs) == 2


def test_read_is_scoped_and_paged():
    key = ("v", "k")
    hit = NS(document_version_id="v",chunk_id="k",text="x"*2400+"tail",usage="evidence",sources=[])
    session = NS(scope=NS(reports=[NS(document_version_id="v")]), refs={"E1":key}, hits={key:hit})
    views = EvidenceViews("layered", session, None)
    with pytest.raises(ValueError):
        views.read_evidence(["E1"])
    views.exposed.add("E1")
    assert json.loads(views.read_evidence(["E1"],2400))["original"][0]["text"]=="tail"
    for refs in ([],["E1","E1"],["E9"],["E1","E2","E3","E4","E5"]):
        with pytest.raises(ValueError):
            views.read_evidence(refs)
    hit.usage = "reference_only"
    with pytest.raises(ValueError):
        views.read_evidence(["E1"])
    hit.usage = "evidence"
    session.scope.reports.clear()
    with pytest.raises(ValueError):
        views.read_evidence(["E1"])


def test_excerpt_keeps_source_wording():
    text = "前文"*300+"尚未达到预期"+"后文"*300
    snippet = excerpt(text, ["预期"])
    assert snippet in text and "尚未达到预期" in snippet
    with pytest.raises(ValueError):
        GuardPolicy(mode="guided",evidence_view="working")


def test_layered_old_and_new_receipts_protect_candidates_and_leave_originals_untouched():
    session = NS(refs={f"E{i}": ("v",str(i)) for i in range(8)}, saved={})
    review = NS(task=NS(facts=[]), state=NS(conflicts=()))
    raw = []
    for n in range(2):
        rows = [dict(ref=f"E{4*n+i}",text="原始段落"*88,pages=[3]) for i in range(4)]
        raw.extend([search(key=str(n)),ToolMessage(name="search_report_content",tool_call_id=str(n),
                    content=json.dumps(dict(evidence_view=rows),ensure_ascii=False))])
    plan = EvidenceViews("layered", session, NS(size=len))
    def project(final=False):
        return plan.prepare(raw, review, {"f":[["E0"],["E1"]]}, NS(max_input_tokens=32000),
                            NS(pressure=False,forecast=0),final)[0]
    projected = project()
    first, last = [json.loads(projected[i].content)["evidence_view"] for i in [1,3]]
    assert "level" not in first[0] and "level" not in first[1]
    assert first[2]["level"] == "excerpt" and first[3]["level"] == "index"
    assert "level" not in last[3] and "level" not in raw[1].content
    assert project(True) == raw
    assert [m.tool_call_id for m in projected if isinstance(m, ToolMessage)] == ["0","1"]
