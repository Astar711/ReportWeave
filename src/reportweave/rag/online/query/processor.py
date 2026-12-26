"""与建库共用规范化、分词和词典，保留财务口径及时间限定。"""

from reportweave.rag.offline.indexing.lexical import LexicalTokenizer, normalize_text
from reportweave.rag.online.contracts import ProcessedQuery

_ALIASES = {"营收": "营业收入", "归母净利润": "归属于上市公司股东的净利润",
            "扣非净利润": "扣除非经常性损益的净利润", "经营现金流": "经营活动产生的现金流量"}


def process_query(query: str, tokenizer: LexicalTokenizer, *, aliases: bool = True) -> ProcessedQuery:
    """保留原词，追加命中的全称，不对数字或年份做推断。"""
    normalized = normalize_text(query)
    terms = [full for short, full in _ALIASES.items() if aliases and short in normalized and full not in normalized]
    semantic = " ".join([normalized, *terms])
    tokens = tuple(dict.fromkeys(tokenizer.tokenize(semantic)))
    return ProcessedQuery(query, normalized, tokens, semantic)
