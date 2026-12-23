"""从原页独立制备年报标注，供检索与整轮问答共用。"""

import json
import re
from hashlib import sha256
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_serializer

from reportweave.infrastructure.companies import Company

from .generation import build_cases
from .sources import CONFIG, extract_facts, inputs

ROOT = Path("evaluation_data")


class Case(BaseModel):
    """一题可有多轮。前一轮和最后一轮分别验收。"""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z]+-[0-9]+$")
    kind: Literal[
        "analysis",
        "single",
        "text",
        "cross",
        "multi",
        "calc",
        "follow",
        "chart",
        "table",
        "access",
        "missing",
        "directory",
    ]
    question: str = Field(min_length=1)
    level: int = Field(ge=1, le=3)
    targets: list[str] = []
    previous: str = ""
    first: str = ""
    denied: str = ""
    operation: Literal["", "growth", "difference"] = ""
    split: Literal["dev", "holdout", "regression", "test"] = "dev"
    reviewed: bool = False
    tags: list[str] = []
    required: list[str] = []
    forbidden: list[str] = []

    @model_serializer(mode="wrap")
    def serialize_case(self, handler):
        """新字段为空时沿用旧版字节表示，保留历史题库指纹。"""
        row = handler(self)
        for key in ("tags", "required", "forbidden"):
            if not row.get(key):
                row.pop(key, None)
        return row


def digest(obj):
    """稳定序列化后计算题库指纹。"""
    return sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def write_lines(path, rows):
    """每行独立可读，保留中文。"""
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf8")


def build(root=ROOT, directory=None, config=CONFIG):
    """只生成新目录，保留既有人工标注。"""
    catalog, reports, _, plan = inputs(config)
    facts, hashes = extract_facts(directory, config)
    cases = build_cases(facts, config)
    manifest = dict(version=plan["version"], pdf=hashes, cases=len(cases))
    if manifest["version"] > 1:
        manifest["companies"] = {r.code: catalog[r.code].model_dump() for r in reports}
    validate_bank(manifest, facts, cases)
    root.mkdir(parents=True, exist_ok=False)
    write_lines(root / "facts.jsonl", [dict(id=k, **v) for k, v in facts.items()])
    for name, multi in (("cases", False), ("scenarios", True)):
        write_lines(root / (name + ".jsonl"), [c.model_dump() for c in cases if bool(c.previous) == multi])
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf8")


def load(root=ROOT):
    """拒绝重复题号、悬空标签和未知授权对象。"""

    def read(name):
        """读取一组结构化行。"""
        return [json.loads(s) for s in (root / (name + ".jsonl")).read_text(encoding="utf8").splitlines()]

    manifest = json.loads((root / "manifest.json").read_bytes())
    rows = read("facts")
    facts = {r.pop("id"): r for r in rows}
    cases = [Case(**r) for r in read("cases") + read("scenarios")]
    if (
        len(facts) != len(rows)
        or len(set(c.id for c in cases)) != len(cases)
        or len(cases) != manifest["cases"]
    ):
        raise ValueError("标注数量或主键异常")
    validate_bank(manifest, facts, cases)
    return manifest, facts, cases


def validate_bank(manifest, facts, cases):
    """拒绝错配的原件、事实和问题，目录题允许不绑定具体事实。"""
    if not cases or not manifest["pdf"] or len({c.id for c in cases}) != len(cases):
        raise ValueError("空题集或题号重复")
    if manifest["version"] > 1:
        registry = manifest["companies"]
        if set(registry) != {doc[:6] for doc in manifest["pdf"]} or any(
            Company.model_validate(row).code != key for key, row in registry.items()
        ):
            raise ValueError("企业快照与语料范围不匹配")
    for doc, sha in manifest["pdf"].items():
        if not re.fullmatch(r"[0-9]{6}_[0-9]{4}", doc) or not re.fullmatch("[0-9a-f]{64}", sha):
            raise ValueError(doc)
    for key, f in facts.items():
        if not f["sources"] or any(
            s["doc"] not in manifest["pdf"]
            or s["doc"][:6] != f["code"]
            or s["page"] < 1
            or not s["quote"].strip()
            for s in f["sources"]
        ):
            raise ValueError(key)
    splits = {}
    for c in cases:
        if (
            any(i not in facts for i in c.targets + ([c.first] if c.first else []))
            or bool(c.previous) != bool(c.first)
            or (c.denied and c.denied not in manifest["pdf"])
            or bool(c.denied) != (c.kind == "access")
            or bool(c.operation) != (c.kind == "calc")
            or (c.operation and len(c.targets) != 2)
            or len(set(c.targets)) != len(c.targets)
            or bool(c.targets) == (c.kind in ("access", "directory", "missing"))
            or (c.kind == "analysis" and not c.required)
            or (c.kind == "single" and len(c.targets) != 1)
            or (c.kind == "follow" and not c.first)
            or (c.kind == "single" and "unit" not in facts[c.targets[0]])
            or set(c.required).intersection(c.forbidden)
            or any(not item.strip() for item in c.tags + c.required + c.forbidden)
        ):
            raise ValueError(c.id)
        for key in c.targets + ([c.first] if c.first else []):
            if splits.setdefault(key, c.split) != c.split:
                raise ValueError(f"同一事实跨集合 {key}")
