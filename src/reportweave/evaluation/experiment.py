"""隔离运行、版本锁定、逐题落盘和离线重评。"""

import json
from functools import partial
from pathlib import Path
from time import monotonic

from .dataset import ROOT, digest, load


def save(path, data):
    """同目录原子替换，意外退出后无需丢弃已完成样本。"""
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf8")
    tmp.replace(path)


def fingerprint():
    """包含工作区未提交的执行代码和配置，不读取密钥。"""
    from hashlib import sha256

    files = (
        sorted(Path("src/reportweave").rglob("*.py"))
        + sorted(Path("configs").glob("*.toml"))
        + [Path("configs/companies.json")]
    )
    return digest({str(p): sha256(p.read_bytes()).hexdigest() for p in files})


def select_versions(scope, documents, manifest):
    """允许索引包含额外年报，基准只看清单内唯一且摘要匹配的原件。"""
    versions = {}
    for report in scope.reports:
        key = f"{report.stock_code}_{report.report_year}"
        if key not in manifest["pdf"]:
            continue
        doc = documents.get_version(report.document_version_id)
        if key in versions or not doc or doc.sha256 != manifest["pdf"][key]:
            raise ValueError(f"{key} 存在重复或原件变更")
        versions[key] = report.document_version_id
    if versions.keys() != manifest["pdf"].keys():
        raise ValueError("基准报告缺失或不可见")
    return versions


def run(out, mode, cases, *, index=None, k=5, rerank=True, budget=0, resume=False, dataset=ROOT,
        fast_path=True):
    """校验原件哈希与发布版本，限制本次实验的物理模型调用次数。"""
    from reportweave.infrastructure.deepseek import DeepSeekChat
    from reportweave.interfaces.cli import _online_session

    from .runners import run_agent, run_search

    manifest, facts, bank = load(dataset)
    if not cases or mode not in ("agent", "search") or not 1 <= k <= 20:
        raise ValueError("检查模式、题目和 K")
    if len({c.id for c in cases}) != len(cases) or any(c not in bank for c in cases):
        raise ValueError("题目不属于当前题库或有重复")
    if mode == "agent" and budget <= 0:
        raise ValueError("Agent 需显式指定 --budget 模型调用次数")
    if mode == "search" and any(not c.targets or c.previous for c in cases):
        raise ValueError("独立检索需要单轮标注题")
    model = DeepSeekChat.from_env(max_calls=budget) if mode == "agent" else None
    documents, session = _online_session(index, rerank=rerank)
    with session as (search, scope, access):
        versions = select_versions(scope, documents, manifest)

        if manifest.get("companies"):
            run_agent = partial(run_agent, names={c: v["name"] for c, v in manifest["companies"].items()})
        config = dict(
            mode=mode,
            cases=[c.id for c in cases],
            index=scope.index_version_id,
            versions=versions,
            k=k if mode == "search" else None,
            rerank=rerank,
            model=model.model if model else None,
            code=fingerprint(),
            budget=budget,
            dataset=digest([manifest, facts, [c.model_dump() for c in bank]]),
        )
        if model:
            config.update(fast_path=fast_path, skills=False)
            if not fast_path:
                run_agent = partial(run_agent, fast_path=False)
        if resume:
            if json.loads((out / "manifest.json").read_bytes()) != config:
                raise ValueError("运行条件发生变化，不能续跑")
        else:
            out.mkdir(parents=True, exist_ok=False)
            save(out / "manifest.json", config)
        # 续跑时先扣除全部历史请求，避免中间缺页造成重复消费。
        for c in cases:
            path = out / (c.id + ".json")
            if path.exists():
                budget -= len(json.loads(path.read_bytes()).get("calls", []))
            elif (out / (c.id + ".pending")).exists():
                raise ValueError("上次付费调用被中断，无法确认消费，请另建实验")
        for c in cases:
            path = out / (c.id + ".json")
            if path.exists():
                continue
            if model:
                if budget <= 0:
                    break
                model.calls.clear()
                model.max_calls = budget
                (out / (c.id + ".pending")).touch(exist_ok=False)
            start = monotonic()
            try:
                result = (
                    run_agent(c, search, versions, documents, access, model)
                    if model
                    else run_search(c, search, versions, k, facts)
                )
            except Exception as exc:
                result = dict(execution_error=type(exc).__name__, calls=model.calls if model else [])
            budget -= len(result.get("calls", []))
            save(path, dict(id=c.id, seconds=round(monotonic() - start, 3), **result))
            if model:
                (out / (c.id + ".pending")).unlink()
            print(c.id, result.get("execution_error", "saved"), flush=True)
    return rescore(out, dataset)


def rescore(out, dataset=ROOT):
    """仅消费本地快照，无需 Qdrant 或模型。评分异常单列。"""
    from .grading import grade
    from .report import write_report

    manifest, facts, bank = load(dataset)
    config = json.loads((out / "manifest.json").read_bytes())
    if config["dataset"] != digest([manifest, facts, [c.model_dump() for c in bank]]):
        raise ValueError("题库发生变化")
    if not config["cases"] or len(set(config["cases"]) & {c.id for c in bank}) != len(config["cases"]):
        raise ValueError("题目清单异常")
    rows = []
    for c in bank:
        if c.id not in config["cases"]:
            continue
        path = out / (c.id + ".json")
        row = dict(id=c.id, tags=c.tags, kind=c.kind, level=c.level, split=c.split, reviewed=c.reviewed)
        rows.append(row)
        if not path.exists():
            row.update(status="not_run")
            continue
        try:
            raw = json.loads(path.read_bytes())
            row.update(seconds=raw["seconds"])
            if raw["id"] != c.id:
                raise ValueError(c.id)
            if "execution_error" in raw:
                row.update(status="execution_error", error=raw["execution_error"])
            else:
                if ("searches" in raw) != (config["mode"] == "search"):
                    raise ValueError("运行模式不符")
                row.update(grade(c, raw, facts, config["versions"], manifest.get("companies")))
        except Exception as exc:
            row.update(status="grading_error", error=type(exc).__name__)
    return write_report(out, rows, config)
