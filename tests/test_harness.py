from datetime import UTC, datetime
from types import SimpleNamespace as NS

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from reportweave.agent.runtime.guards import GuardPolicy, RunStopped
from reportweave.agent.runtime.harness import RunHarness, initial_budget
from reportweave.agent.runtime.spend import current, request_meter
from reportweave.agent.tools.contracts import SearchReportResult, ReportSearchHit
from reportweave.application.verification.tasks import TaskState
from reportweave.domain.requirements import TaskRequirements


def setup_run(mode="adaptive"):
    review = NS(task=TaskRequirements(original_question="测试", answer_mode="open"), state=TaskState())
    guards = NS(context=NS(max_model_calls=12, max_tool_calls=20), model_calls=1, tool_calls=1,
                policy=GuardPolicy(mode=mode))
    return RunHarness(review, guards), guards


def test_archive_is_local_reversible_and_preserves_evidence():
    h, g = setup_run("offload")
    raw = SearchReportResult(hits=(ReportSearchHit(chunk_id="c", document_version_id="doc", text="证"*3000,
                                    sources=[dict(pdf_page=2)], usage="evidence"),)).model_dump_json()
    messages = [AIMessage(content="", tool_calls=[dict(name="search_report_content", id="1", args={})]),
                ToolMessage(content=raw, tool_call_id="1")]
    views, tools, _ = h.prepare(messages, g, [], NS(count_request=lambda *args: 3000))
    assert len(views[-1].content) < len(raw) and messages[-1].content == raw
    assert views[-1].tool_call_id == "1" and len(h.seen) == 1
    assert "证"*3000 in tools[-1].invoke(dict(artifact_id="r1", chunk_ids=["c"]))
    assert "证" not in setup_run("offload")[0].read_artifact("r1", ["c"])
    assert "证" not in h.read_artifact("r1", ["c", "foreign"])


def test_replan_pairs_all_ids_once():
    h, g = setup_run()
    g.tool_calls = 11
    h.prepare([], g, [], None)
    ai = AIMessage(content="", tool_calls=[dict(name="x", id=str(i), args={}) for i in range(2)])
    messages = []
    assert h.reject_batch(ai, messages, g)
    assert [m.tool_call_id for m in messages] == ["0","1"] and g.tool_calls == 11
    with pytest.raises(RunStopped):
        h.reject_batch(ai, messages, g)


def test_progress_extends_once_and_reserves_delivery():
    h, g = setup_run()
    assert initial_budget(TaskRequirements(original_question="测试")) == (3, 3)
    g.model_calls = h.last_progress = 7
    h.prepare([], g, [], None)
    assert h.models == 10
    g.model_calls = 9
    assert not h.prepare([], g, [], None)[1]
    assert h.models == 10


def test_meter_isolation_and_limits():
    at = datetime.now(UTC)
    with request_meter(GuardPolicy(mode="adaptive", max_total_tokens=100)):
        m = current.get()
        m.charge("deepseek-flash", dict(prompt_tokens=70, completion_tokens=10), at)
        with pytest.raises(RunStopped):
            m.check("deepseek-flash", 20, 1, at)
        with request_meter(GuardPolicy(mode="fixed")):
            assert current.get() is None
        with request_meter(GuardPolicy()):
            assert current.get() is not None and current.get() is not m
        assert current.get() is m
    assert current.get() is None


def test_note_is_optional_and_never_changes_verified_state():
    h, g = setup_run()
    _, tools, _ = h.prepare([], g, [], None)
    tools[0].invoke({"note": "x"*500})
    assert len(h.note) == 240 and not h.review.state.verified
    assert not setup_run()[0].note


@pytest.mark.parametrize("sources, expected", [([2024], (3,3)), ([2024,2024], (4,5)),
                                              ([2023,2024], (6,10))])
def test_source_budget(sources, expected):
    task = NS(answer_mode="structured", semantic_requirements=[],
              facts=[NS(stock_code="000001", year=year, report_year=None) for year in sources])
    assert initial_budget(task) == expected


def test_soft_extension_cannot_override_caller():
    h, g = setup_run()
    g.context.max_model_calls, g.context.max_tool_calls = 8, 12
    h.last_progress = g.model_calls = 7
    _, tools, _ = h.prepare([], g, ["search"], None)
    assert not tools and (h.models, h.tools) == (8,12)
    assert not h.review.state.harness[-1]["extended"]


def test_fee_preflight_fails_closed_for_unpriced_models():
    with request_meter(GuardPolicy(mode="offload", max_cost_usd=.000001)):
        for name in ("deepseek-flash", "unknown"):
            with pytest.raises(RunStopped):
                current.get().check(name, 1000, 1000, datetime.now(UTC))


def test_reserve_closes_tools_before_last_window():
    h, g = setup_run()
    with request_meter(g.policy):
        current.get().tokens = 95000
        _, tools, hint = h.prepare([], g, ["search"], None, 32000)
        assert not tools and "55000" in hint and h.review.state.harness[-1]["token_reserve"]
