"""只用相邻、已授权的核验金额选择口径。历史决定查哪一列，本轮仍要重新取证。"""
from dataclasses import dataclass, field
from decimal import localcontext
import re

from pydantic import ValidationError

from reportweave.domain.answers import Fact
from reportweave.domain.finance.comparison import SCALES
from reportweave.domain.requirements import TaskRequirements


_HISTORY = re.compile(
    r"沿用|照旧|上次|之前|前面|上面|上述|上文|刚才|刚刚|主线|同一|上一年|前一年|"
    r"第\s*[一二三四五六七八九十\d]+\s*(?:轮|次|条)|[这那](?:家|笔|页|项|个口径)|"
    r"(?:同|原)口径|口径(?:不变|保留|照旧)|(?:前|最近|刚报的?)\s*[两二2](?:页|笔|轮|项|行|条)"
)
_PAIR = re.compile(r"(?:上面|上述|前面|刚才|刚刚|最近|前|上|刚报的?|这)(?:的|这)?[两二2](?:页|笔|轮|项|行|条|组|份|个)")
_ORDER = re.compile(r"(?:较|更|最|偏)([大小高低])|(?:金额|数值|数字)([大小高低])的")
CLARIFY = "无法唯一确定历史金额对应的口径，请明确采用合并还是母公司口径。"


def history_condition(question):
    """依赖信号只控制选史。不能从这个布尔值推导实际的财务要求。"""
    # 独立交付指令中被明确排除的旧表不是取数条件，其他分句仍逐一判断。
    question = re.sub(r"(?:跟|和|与)(?:刚才|上次|之前)的(?:表格?|任务|项目)分开", "", question)
    return bool(_HISTORY.search(question) or (_ORDER.search(question) and "口径" in question))


@dataclass(frozen=True)
class BasisChoice:
    """文本投影按原始轮号进入既有历史预算，不将数值写进诊断或新焦点。"""
    rows: dict[str, str] = field(default_factory=dict)
    basis: str | None = None

    def bind(self, task, local):
        """即使 QU 漏填或猜错也不能落到默认合并列。只补单一取数目标。"""
        def clarify():
            return TaskRequirements(original_question=task.original_question, answer_mode="open",
                                    ambiguities=(CLARIFY,))

        if (not self.basis or task.ambiguities or task.comparisons or task.claims or len(local.facts) > 1
                or len(task.facts) != 1 or task.facts[0].kind != "numeric"):
            return clarify()
        fact = task.facts[0]
        if local.facts:
            target = local.facts[0]
            if (fact.stock_code, fact.year, fact.metric) != (target.stock_code, target.year, target.metric):
                return clarify()
        return task.model_copy(update={"facts": (fact.model_copy(update={"basis": self.basis}),)})


def recent_basis(question, owner, scope, load):
    """仅接管明确按最近两笔金额高低选口径的单项目标，其他回指留给 QU 和历史工具。"""
    text = re.sub(r"\s+", "", question)
    orders = [a or b for a, b in _ORDER.findall(text)]
    if ("口径" not in text or not orders or not _PAIR.search(text)
            or re.search(r"第.+轮|绝对值|差额|增长|比率|不[取选要用]|改(?:用|为)|排除|合并|母公司", text)):
        return None
    if len(orders) != 1 or not load:
        return BasisChoice()
    # 用原始提交位置定位，不从过滤后的列表倒数。最新轮两项和连续两轮各一项均可。
    recent = {owner.order[r]: t for r, t in owner.available.items()
              if owner.number - 2 <= owner.order[r] < owner.number}
    latest = recent.get(owner.number - 1)
    if not latest:
        return BasisChoice()
    turns = [latest]
    if latest.memory and latest.memory.single_fact and len(latest.memory.targets) <= 1:
        previous = recent.get(owner.number - 2)
        if not previous:
            return BasisChoice()
        turns.insert(0, previous)
    codes = {r.document_version_id: r.stock_code for r in scope.reports}
    saved = load([t.run_id for t in turns])
    rows, items = {}, []
    for turn in turns:
        facts = saved.get(turn.run_id, ())
        if len(facts) != 2 // len(turns):
            return BasisChoice()
        lines = []
        for raw in facts:
            try:
                f = Fact.model_validate(raw)
            except ValidationError:
                return BasisChoice()
            doc = f.citation.document_version_id
            if (doc not in codes or doc not in turn.document_version_ids or f.unit not in SCALES
                    or not f.basis or len(f.metric) > 100
                    or not any(ref.document_version_id == doc and ref.chunk_id == f.citation.chunk_id
                               for ref in turn.evidence_refs)):
                return BasisChoice()
            with localcontext() as ctx:
                ctx.prec = 50
                amount = f.value * SCALES[f.unit]
            items.append(((codes[doc], f.year, f.metric, f.restated), amount, f.basis))
            lines.append(f"{codes[doc]} {f.year}年{f.basis}{f.metric}为{amount:f}元")
        rows[turn.run_id] = "\n".join(lines)
    left, right = items
    if left[0] != right[0] or left[2] == right[2]:
        return BasisChoice()
    if left[1] == right[1]:
        return BasisChoice(rows)
    winner = (max if orders[0] in "大高" else min)(items, key=lambda item: item[1])
    return BasisChoice(rows, winner[2])
