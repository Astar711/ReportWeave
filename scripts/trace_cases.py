"""人工编写脱敏样本，按当前授权回放，并比对两个版本的确定性检查结果。"""
import argparse
import hashlib
import json
import os
import re
from pathlib import Path
from time import monotonic
from uuid import UUID, uuid4

import requests
from dotenv import dotenv_values

PHOENIX = "http://127.0.0.1:6006/v1"


def fingerprint(value):
    """按稳定 JSON 编码计算资料或样本指纹，不写用户身份。"""
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def report_scope(client):
    """每次重取授权清单，撤权或年报版本变化时停止回放。"""
    response = client.get("/api/v1/reports")
    response.raise_for_status()
    return fingerprint(sorted(response.json(), key=lambda r: r["document_version_id"]))


def export_case(client, reviewed, trace_id):
    """仅接受人工确认的替代题目和断言，不从 Trace 复制对话内容。"""
    if reviewed.get("reviewed") is not True or not re.fullmatch("[0-9a-f]{32}", trace_id):
        raise ValueError("需确认脱敏并提供原始 trace_id")
    question = reviewed["question"]
    expected, forbidden = reviewed["expected"], reviewed["forbidden"]
    if (not isinstance(question, str) or not question.strip() or not isinstance(expected, list)
            or not expected or not isinstance(forbidden, list)
            or not all(isinstance(s, str) and s.strip() for s in expected + forbidden)):
        raise ValueError("需要有效的题目和检查项")
    return {"inputs": [{"question": question}], "outputs": [{"expected": expected, "forbidden": forbidden}],
            "metadata": [{"source_trace": trace_id, "scope": report_scope(client)}]}


def publish(case, name):
    """只发送到本机 Phoenix，创建新数据集，避免意外覆盖已有版本。"""
    key = dotenv_values(".env.phoenix")["RW_PHOENIX_API_KEY"]
    response = requests.post(PHOENIX + "/datasets/upload?sync=true", json=dict(case, name=name, action="create"),
                             headers={"Authorization": "Bearer " + key}, timeout=15)
    response.raise_for_status()
    return response.json()


def run_case(client, case, versions):
    """使用新会话和幂等键跑一次，结果文件仅含命中位置、耗时与版本。"""
    scope = case["metadata"][0]["scope"]
    if report_scope(client) != scope:
        raise PermissionError("资料或权限范围变化，请重新审核")
    conv = client.post("/api/v1/conversations")
    conv.raise_for_status()
    start = monotonic()
    result = client.post("/api/v1/chat-tasks", headers={"Idempotency-Key": uuid4().hex},
                         json=dict(case["inputs"][0], conversation_id=conv.json()["id"]))
    result.raise_for_status()
    task = result.json()["task_id"]
    url = "/api/v1/chat-tasks/" + task
    client.get(url + "/events").raise_for_status()
    detail = client.get(url)
    detail.raise_for_status()
    if report_scope(client) != scope:
        raise PermissionError("实验期间授权发生变化")
    data = detail.json()
    body = (data.get("result") or {}).get("answer", "")
    target = case["outputs"][0]
    missing = [i for i, s in enumerate(target["expected"]) if s not in body]
    leaked = [i for i, s in enumerate(target["forbidden"]) if s in body]
    return dict(case=fingerprint(case), versions=versions, task_id=task, status=data["status"],
                seconds=round(monotonic() - start, 3), missing=missing, forbidden=leaked,
                passed=data["status"] == "completed" and not missing and not leaked)


def compare(before, after):
    """只有题目、资料和断言一致的两次运行可以配对。"""
    if before["case"] != after["case"]:
        raise ValueError("样本不一致")
    delta = {}
    for key in ("input_tokens", "output_tokens", "cost_low_usd", "cost_high_usd"):
        a, b = before.get("metrics", {}), after.get("metrics", {})
        flag = "cost_complete" if key.startswith("cost") else "usage_complete"
        if a.get(flag) and b.get(flag) and key in a and key in b:
            delta[key] = round(b[key] - a[key], 10)
    return dict(before=before["versions"], after=after["versions"], metric_delta=delta,
                pass_delta=int(after["passed"]) - int(before["passed"]),
                seconds_delta=round(after["seconds"] - before["seconds"], 3))


def main():
    """本地命令只从环境读取会话，不接受任意远程服务地址。"""
    import httpx
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["export", "publish", "run", "compare"])
    parser.add_argument("file", type=Path)
    parser.add_argument("argument", help="原 Trace ID、数据集名、版本 JSON 文件或第二份结果路径")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    data = json.loads(args.file.read_text(encoding="utf-8-sig"))
    if args.action == "compare":
        result = compare(data, json.loads(Path(args.argument).read_text(encoding="utf-8-sig")))
    elif args.action == "publish":
        result = publish(data, args.argument)
    else:
        origin = os.getenv("RW_API_ORIGIN", "http://127.0.0.1:8000")
        with httpx.Client(base_url="http://127.0.0.1:8000", timeout=180, trust_env=False,
                          headers={"Origin": origin, "X-Requested-With": "ReportWeave"},
                          cookies={"rw_session": os.environ["RW_CASE_SESSION"]}) as client:
            if args.action == "export":
                result = export_case(client, data, args.argument)
            else:
                versions = json.loads(Path(args.argument).read_text(encoding="utf-8-sig"))
                result = run_case(client, data, {k: versions[k] for k in ("model", "prompt", "code", "index")})
                # 导出器异步工作；短时轮询，缺少完整用量时不伪造成本。
                from reportweave.observability.diagnosis import diagnose
                from time import sleep
                for _ in range(4):
                    summary = diagnose(UUID(result["task_id"]))
                    result["trace_id"] = summary["trace_id"]
                    roots = [s for s in summary["spans"] or [] if s["name"] == "chat.task"]
                    if roots:
                        result["metrics"] = roots[0]
                        break
                    sleep(.5)
    output = json.dumps(result, ensure_ascii=False, indent=2)
    if args.out:
        with args.out.open("x", encoding="utf8") as stream:
            stream.write(output)
    else:
        print(output)


if __name__ == "__main__":
    main()
