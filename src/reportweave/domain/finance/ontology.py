"""批准的年报概念、别名与父项。只做确定性绑定，禁止相似度决定等价。"""
from difflib import SequenceMatcher
from functools import lru_cache
from hashlib import sha256
from importlib.resources import files
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Concept(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    id: str = Field(pattern=r"^[a-z][a-z_]*$")
    label: str = Field(min_length=1)
    statement: Literal["income_statement", "cash_flow", "balance_sheet"]
    basis: Literal["合并", "母公司"] | None = None
    aliases: tuple[str, ...] = ()
    parent: str | None = None


class Ontology(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    version: str = Field(min_length=1)
    concepts: tuple[Concept, ...]
    ambiguous: dict[str, tuple[str, ...]]

    @model_validator(mode="after")
    def validate_terms(self):
        ids = {c.id for c in self.concepts}
        if not ids or len(ids) != len(self.concepts):
            raise ValueError("财务概念 ID 缺失或重复")
        labels = {c.label for c in self.concepts}
        names = set(self.ambiguous)
        if names & labels or any(len(set(v)) < 2 or not set(v) <= ids for v in self.ambiguous.values()):
            raise ValueError("歧义词的候选概念无效")
        for c in self.concepts:
            matches = [x for x in self.concepts if x.label == c.label]
            if len(matches) > 1 and (not c.parent or sum(x.parent == c.parent for x in matches) > 1):
                raise ValueError("重名概念需要不同的父项")
            if c.parent and (c.parent not in labels or c.parent == c.label):
                raise ValueError("父项无效")
            for word in c.aliases:
                if not word.strip() or word in names or word in labels:
                    raise ValueError("别名冲突")
                names.add(word)
        return self

    @property
    def digest(self):
        return sha256(self.model_dump_json().encode()).hexdigest()

    def candidates(self, metric: str) -> tuple[Concept, ...]:
        return tuple(c for c in self.concepts if c.label == metric or metric in c.aliases
                     or c.id in self.ambiguous.get(metric, ()))

    def suggest(self, metric: str, basis: str | None, limit=3) -> tuple[str, ...]:
        """从公开概念表给出少量搜索线索。相似度永远不能授权改写目标或交付金额。"""
        if limit <= 0 or self.candidates(metric) or not 2 <= len(metric) <= 64:
            return ()
        scores = {}
        for c in self.concepts:
            if basis and c.basis not in (None, basis):
                continue
            for term in (c.label, *c.aliases):
                match = SequenceMatcher(None, metric, term, autojunk=False)
                if match.ratio() >= 0.5 and sum(b.size for b in match.get_matching_blocks()) >= 2:
                    scores[c.label] = max(scores.get(c.label, 0), match.ratio())
        return tuple(sorted(scores, key=lambda s: (-scores[s], s))[:min(3, limit)])

    def parents(self, metric: str) -> frozenset[str]:
        return frozenset(c.parent for c in self.candidates(metric) if c.parent)

    def requested_parents(self, req, task) -> frozenset[str]:
        """多目标使用各自原话。QU 明示的上级必须能在原问中找到，避免凭空补父项。"""
        context = task.original_question if len(task.facts) == 1 else req.source
        if context not in task.original_question:
            return frozenset()
        text = "".join(context.split())
        roles = ("项下", "中", "下", "内", "里", "下列示")
        return frozenset(parent for parent in self.parents(req.metric)
                         if (req.parent == parent and parent in text and req.metric in text)
                         or any(parent + role + sep + req.metric in text for role in roles for sep in ("", "的")))

    def identify(self, label: str, statement: str, basis: str, parent: str | None):
        """入库要求正式科目名。问法别名不能作为原表科目等价的证明。"""
        matches = [c for c in self.candidates(label) if c.label == label and c.statement == statement
                   and c.basis in (None, basis) and c.parent in (None, parent)]
        return matches[0].id if len(matches) == 1 and label not in self.ambiguous else None


@lru_cache(maxsize=1)
def ontology() -> Ontology:
    return Ontology.model_validate_json(files(__package__).joinpath("concepts.json").read_bytes())
