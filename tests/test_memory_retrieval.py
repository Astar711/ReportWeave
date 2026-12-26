from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from reportweave.agent.context.budget import ContextBudget
from reportweave.agent.context.builder import build_context
from reportweave.agent.memory.managed import ManagedHistory
from reportweave.agent.memory.retrieval import fuse
from reportweave.agent.memory.session import SessionTurn, TurnMemory


def turn(n, text="初稿", doc="doc"):
    return SessionTurn(run_id=str(n), index_version_id="idx", question="项目Ｘ１２３",
                       answer=text, document_version_ids={doc}, memory=TurnMemory(number=n))


def test_lexical_fallback_and_equivalent_versions():
    rows = [turn(1), turn(2), turn(3,"终审"), turn(4,doc="other")]
    def offline(_):
        raise RuntimeError("offline")
    h = ManagedHistory(rows, rows, offline, None, "", retrieval="hybrid")
    hits = h.lookup("x123")
    assert set(hits) == set(h.available)
    assert h.trace.data["lookups"][0]["dense"] == []
    selected = fuse(h.available, [], hits, "diverse", 5)
    assert len(selected) == 3 and {"3","4"} <= set(selected)
    assert len(h.available) == 4


def test_exposure_after_trimming_and_copying_identical_messages():
    rows = [turn(i) for i in range(1,5)]
    h = ManagedHistory(rows, rows, None, None, "")
    h.trace.bind(rows[:2])
    pairs = [(HumanMessage(content="q"), AIMessage(content="a")) for _ in rows[:2]]
    view = build_context([HumanMessage(content="q")], history=pairs, tools=[],
                         counter=SimpleNamespace(is_estimated=False, count_request=lambda ms, _: len(ms)),
                         budget=ContextBudget(context_window=4,reserved_output=1,safety_margin=0))
    h.trace.agent(view.messages, view.history_indices)
    assert h.trace.data["agent"] == [[2]]
    h.used.add("3")
    tool = ToolMessage(name="read_conversation_turn", tool_call_id="read", content='{"turn":3}')
    h.trace.agent([tool], ())
    delivery = SimpleNamespace(citations=[SimpleNamespace(chunk_id="ref")])
    def close(value):
        call = dict(name="submit_answer", args=dict(history_turns=value))
        return h.trace.close(SimpleNamespace(tool_exchanges=lambda: [(call,None)]), delivery, rows)
    assert close([1,2,3,4]) == (("2","3"),("2","3"))
    assert close(None)[1] == ()
    assert h.trace.data["cited"] == ["ref"]
