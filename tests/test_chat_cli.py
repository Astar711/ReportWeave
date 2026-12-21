import json

from typer.testing import CliRunner

from reportweave.interfaces.cli import app


def test_demo_trace(tmp_path):
    runner = CliRunner()
    db = ["--database", str(tmp_path / "runs.db")]
    result = runner.invoke(app, ["chat-demo", *db])
    assert result.exit_code == 0, result.output
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert len(rows) == 2 and "2023" in rows[1]["answer"]
    assert all(r["repairs"] == 1 for r in rows)
    trace = runner.invoke(app, ["trace", rows[0]["run_id"], *db])
    assert trace.exit_code == 0 and "万元" not in trace.stdout
    events = [json.loads(line) for line in trace.stdout.splitlines()]
    assert [e["status"] for e in events if e["event_type"] == "verification"] == ["repair", "pass"]
    assert events[-1]["status"] == "committed"
    assert runner.invoke(app, ["trace", "missing", *db]).exit_code == 1


def test_cli_scenarios(tmp_path):
    runner = CliRunner()
    for scenario, expected in [("trim", "completed"), ("revoke", "completed"),
                                ("cancel", "cancelled"), ("timeout", "timed_out")]:
        db = ["--database", str(tmp_path / f"{scenario}.db")]
        result = runner.invoke(app, ["chat-demo", "--scenario", scenario, *db])
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        assert result.exit_code == int(expected != "completed"), result.output
        assert rows[-1]["status"] == expected
        if scenario == "revoke":
            assert "请指定" in rows[-1]["answer"]
        if scenario == "trim":
            trace = runner.invoke(app, ["trace", rows[-1]["run_id"], *db])
            assert any((json.loads(line)["context_stats"] or {}).get("removed_groups", 0)
                       for line in trace.stdout.splitlines())
