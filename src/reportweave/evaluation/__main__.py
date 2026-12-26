"""运行 python -m reportweave.evaluation --help。"""

import argparse
import json
from pathlib import Path

from .dataset import ROOT, build, load
from .experiment import rescore, run, save
from .report import compare
from .sources import CONFIG


def main():
    """付费模式必须显式选择，默认不发送题目或回答。"""
    parser = argparse.ArgumentParser(description="年报检索、问答和证据回归")
    cmds = parser.add_subparsers(dest="action", required=True)
    for action in ("build", "search", "agent", "rescore", "compare", "rewrite", "review", "draft", "verify"):
        p = cmds.add_parser(action)
        p.add_argument("path", type=Path)
        if action == "build":
            p.add_argument("--config", type=Path, default=CONFIG)
            p.add_argument("--reports", type=Path)
        elif action != "compare":
            p.add_argument("--dataset", type=Path, default=ROOT)
        if action == "compare":
            p.add_argument("after", type=Path)
        if action in ("rewrite", "review", "draft"):
            p.add_argument("case")
        if action in ("search", "agent"):
            p.add_argument("--ids", nargs="+")
            p.add_argument("--kind")
            p.add_argument("--tag")
            p.add_argument("--level", type=int, choices=[1, 2, 3])
            p.add_argument("--split", choices=["dev", "holdout", "regression", "test"])
            p.add_argument("--reviewed", action="store_true")
            p.add_argument("--index")
            p.add_argument("--no-rerank", action="store_true")
            p.add_argument("--resume", action="store_true")
            if action == "search":
                p.add_argument("--k", type=int, default=5)
            else:
                p.add_argument("--no-fast-path", action="store_true")
                p.add_argument("--budget", type=int, required=True, help="整个实验允许的 DeepSeek 请求数")
    args = parser.parse_args()
    if args.action == "verify":
        from .verifier_audit import audit

        result = audit(args.path, dataset=args.dataset)
        print(json.dumps({k: v for k, v in result.items() if k != "variants"}, indent=2))
        return int(bool(result["false_accept"]["errors"] or result["false_block"]["errors"]))
    if args.action == "build":
        return build(args.path, args.reports, args.config)
    if args.action == "rescore":
        metrics = rescore(args.path, args.dataset)
    elif args.action == "compare":
        delta = compare(args.path, args.after)
        print(json.dumps(delta, ensure_ascii=False, indent=2))
        return int(bool(delta["blocked"] or delta["regressions"]))
    else:
        _, facts, bank = load(args.dataset)
        if args.action in ("rewrite", "review", "draft"):
            from reportweave.infrastructure.deepseek import DeepSeekChat

            from .assist import draft, judge, paraphrase

            case = next((c for c in bank if c.id == args.case), None)
            if case is None:
                parser.error("未知题号")
            model = DeepSeekChat.from_env(max_calls=1)
            if args.action in ("rewrite", "draft"):
                if args.path.exists():
                    parser.error("请使用新文件")
                args.path.parent.mkdir(parents=True, exist_ok=True)
                save(
                    args.path,
                    paraphrase(model, case) if args.action == "rewrite" else draft(model, case, facts),
                )
            else:
                raw = json.loads((args.path / (case.id + ".json")).read_bytes())
                if raw["id"] != case.id or not raw["turns"][-1]["answer"]:
                    parser.error("没有可供复核的交付答案")
                result = judge(model, case, raw["turns"][-1]["answer"], facts)
                save(args.path / (case.id + ".review.json"), result)
            return
        cases = [
            c
            for c in bank
            if (args.action == "agent" or c.targets and not c.previous)
            and (not args.tag or args.tag in c.tags)
            and (not args.level or args.level == c.level)
            and (not args.kind or args.kind == c.kind)
            and (not args.ids or c.id in args.ids)
            and (not args.split or args.split == c.split)
            and (not args.reviewed or c.reviewed)
        ]
        if not cases or args.ids and set(args.ids) != {c.id for c in cases}:
            parser.error("未匹配全部指定题目，请检查筛选条件和运行模式")
        metrics = run(
            args.path,
            args.action,
            cases,
            index=args.index,
            k=getattr(args, "k", 5),
            budget=getattr(args, "budget", 0),
            rerank=not args.no_rerank,
            resume=args.resume,
            fast_path=not getattr(args, "no_fast_path", False),
            dataset=args.dataset,
        )
    print(json.dumps({k: v for k, v in metrics.items() if k != "groups"}, ensure_ascii=False, indent=2))
    return int(bool(metrics["blocked"] or metrics["scored"] != metrics["total"]))


if __name__ == "__main__":
    raise SystemExit(main())
