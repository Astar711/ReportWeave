"""本地维护人员按排查编号查询受控字段，不对工作台公开原始轨迹。"""
from uuid import UUID

import requests
from dotenv import dotenv_values
from sqlalchemy import select

from reportweave.infrastructure.database.connection import Database, DatabaseSettings
from reportweave.infrastructure.database.models.jobs import JobRecord


def read_spans(trace_id):
    """分页读取一个 Trace，只返回明确允许的业务指标与状态。"""
    key = dotenv_values(".env.phoenix").get("RW_PHOENIX_API_KEY")
    if not key:
        return []
    cursor = None
    spans = []
    while True:
        response = requests.get("http://127.0.0.1:6006/v1/projects/ReportWeave/spans",
                                headers={"Authorization": "Bearer " + key}, timeout=4,
                                params={"trace_id": trace_id, "limit": 100, "cursor": cursor})
        response.raise_for_status()
        page = response.json()
        for row in page["data"]:
            if row["context"]["trace_id"] != trace_id:
                continue
            attrs = row["attributes"]
            spans.append(dict(name=row["name"], status=row["status_code"], **{
                k.removeprefix("rw."): attrs[k] for k in (
                    "rw.verdict", "rw.issue_categories", "rw.first_issue", "rw.blocker", "rw.repairs",
                    "rw.calls", "rw.measured_calls", "rw.input_tokens", "rw.output_tokens",
                    "rw.cost_low_usd", "rw.cost_high_usd", "rw.usage_complete", "rw.cost_complete",
                    "rw.count", "rw.directory_count", "rw.queue_ms") if k in attrs}))
        cursor = page.get("next_cursor")
        if not cursor:
            return spans


def diagnose(task_id: UUID):
    """短事务获得最小摘要，查询 Phoenix 前先释放业务连接。"""
    db = Database(DatabaseSettings.load())
    try:
        with db.sessions() as session:
            row = session.execute(select(JobRecord.status, JobRecord.trace_id, JobRecord.run_id,
                                         JobRecord.attempted_run_id, JobRecord.failure_code)
                                  .filter_by(task_id=task_id)).one()
            summary = dict(status=row.status, trace_id=row.trace_id, run_id=row.run_id or row.attempted_run_id,
                           blocker=row.failure_code)
    finally:
        db.close()
    try:
        summary["spans"] = read_spans(summary["trace_id"]) if summary["trace_id"] else []
    except (requests.RequestException, KeyError, ValueError):
        summary["spans"] = None
    return summary


if __name__ == "__main__":
    import json
    import sys
    print(json.dumps(diagnose(UUID(sys.argv[1])), ensure_ascii=False, indent=2))
