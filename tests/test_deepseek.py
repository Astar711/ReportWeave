import json
from unittest.mock import Mock, patch

import pytest
from langchain_core.messages import HumanMessage

from reportweave.application.verification.llm import make_extractor, make_judge
from reportweave.application.verification.requirements import extract_requirements
from reportweave.domain.answers import Answer
from reportweave.infrastructure.deepseek import DeepSeekChat, DeepSeekError


def test_local_settings_and_tool_wire(tmp_path, monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_MODEL", raising=False)
    path = tmp_path / ".env"
    with pytest.raises(DeepSeekError):
        DeepSeekChat.from_env(path)
    path.write_text("DEEPSEEK_API_KEY=private-test-value", encoding="utf8")
    model = DeepSeekChat.from_env(path, max_calls=1)
    assert "private-test-value" not in repr(model) + str(model.model_dump())
    with patch("reportweave.infrastructure.deepseek.HTTPSConnection") as conn:
        response = conn.return_value.getresponse.return_value
        response.status = 200
        response.read.return_value = json.dumps(dict(choices=[dict(finish_reason="tool_calls",
            message=dict(tool_calls=[dict(id="t", function=dict(name="list_reports", arguments="{}"))]))]))
        reply = model.invoke([HumanMessage(content="目录")])
        assert reply.tool_calls[0]["name"] == "list_reports"
        body = json.loads(conn.return_value.request.call_args.args[2])
        assert body["model"] == "deepseek-v4-flash" and "private-test-value" not in str(body)
        assert conn.call_args.args == ("api.deepseek.com",)
        with pytest.raises(DeepSeekError, match="上限"):
            model.invoke("超过上限")


def test_http_error_does_not_leak_key_or_payload():
    model = DeepSeekChat(api_key="private-test-value")
    with patch("reportweave.infrastructure.deepseek.HTTPSConnection") as conn:
        conn.return_value.getresponse.return_value.status = 401
        with pytest.raises(DeepSeekError, match="401") as caught:
            model.invoke("秘密材料")
    assert "private-test-value" not in str(caught.value) and "秘密材料" not in repr(model.calls)


def test_extraction_and_judgment_are_independent():
    call = Mock(side_effect=[json.dumps({"original_question": "分析风险"}), '{"status":"pass","issues":[]}'])
    task = extract_requirements("分析风险", extractor=make_extractor(call))
    assert make_judge(call)(task, Answer(text="分析"), ()).status == "pass"
    assert [entry.args[0] for entry in call.call_args_list] == ["extract", "judge"]


def test_followup_does_not_duplicate_reference_year():
    from reportweave.agent.memory.session import SessionTurn

    history = [SessionTurn(run_id="r", question="五粮液2024年营收？", answer="模拟回答",
                           index_version_id="demo", document_version_ids={"2024"})]
    names = {"000858": "五粮液"}
    for question in ("那上一年呢？", "请比较上一年和本年的营收"):
        raw = dict(original_question=question, facts=[
            dict(id=f"f{i}", stock_code="000858", year=y, metric="营业收入", source=question)
            for i, y in enumerate((2024, 2023), 1)
        ])
        call = Mock(return_value=json.dumps(raw))
        task = extract_requirements(question, history, companies=names, extractor=make_extractor(call, names))
        assert [f.year for f in task.facts] == ([2023] if question.startswith("那") else [2024, 2023])


def test_live_pipeline_offline_wire_replay(tmp_path):
    from reportweave.interfaces.chat_demo import run_demo
    from reportweave.observability.sqlite_run_store import SQLiteRunStore

    def reply(content=None, calls=None):
        message = {"content": content, "tool_calls": calls or []}
        data = dict(model="deepseek-flash", choices=[dict(message=message, finish_reason="tool_calls" if calls else "stop")])
        response = Mock(status=200)
        response.read.return_value = json.dumps(data)
        return response

    responses = []
    for year, value, question in [(2024, 120, "五粮液2024年营收？"), (2023, 100, "那上一年呢？")]:
        facts = [dict(id=f"f{i}", stock_code="000858", year=y, metric="营业收入", source=question)
                 for i, y in enumerate(range(2024, year - 1, -1), 1)]
        responses.append(reply(json.dumps(dict(original_question=question, facts=facts))))
        params = json.dumps(dict(query="营业收入", stock_code="000858", report_year=year))
        responses.append(reply(calls=[dict(id="t", type="function", function=dict(
            name="search_report_content", arguments=params))]))
        quote = f"{year}年营业收入为{value}万元"
        citation = dict(document_version_id=str(year), chunk_id="revenue", pdf_page=3, quote=quote)
        fact = dict(id="f1", metric="营业收入", year=year, value=value, unit="万元", citation=citation)
        responses.append(reply(json.dumps(dict(text=quote, facts=[fact]))))
        responses.append(reply('{"status":"pass","issues":[]}'))

    model = DeepSeekChat(api_key="private-test-value")
    with patch("reportweave.infrastructure.deepseek.HTTPSConnection") as conn:
        conn.return_value.getresponse.side_effect = responses
        rows = list(run_demo(SQLiteRunStore(tmp_path / "demo.sqlite3"), live_model=model))
        assert len(rows) == 2 and all(r["status"] == "completed" for r in rows)
        assert "2023" in rows[-1]["answer"]
        assert [s["stage"] for s in model.calls] == ["extract", "agent", "agent", "judge"] * 2
        for req in conn.return_value.request.call_args_list:
            assert b"private-test-value" not in req.args[2]


@pytest.mark.parametrize("bad", ["{}", '{"original_question":"改写"}',
    '{"original_question":"原问","facts":[{"id":"f1","metric":"营业收入","stock_code":"000858","year":2024,"source":"伪造片段"}]}'])
def test_extract_repairs_invalid_contract_once(bad):
    """失败后只补一次，修复提示不拼入未经验证的候选。"""
    call = Mock(side_effect=[bad, '{"original_question":"原问"}'])
    assert make_extractor(call)("原问", ()).original_question == "原问"
    assert call.call_count == 2 and "伪造片段" not in call.call_args.args[1]
    failed = Mock(return_value=bad)
    with pytest.raises(ValueError):
        make_extractor(failed)("原问", ())
    assert failed.call_count == 2
