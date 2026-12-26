"""只处理面向读者的文字，不改动工具调用、结构化事实或原文引用。"""

import re

_TERMS = {
    "use_skill": "专业分析", "list_reports": "年报目录", "search_report_content": "年报检索",
    "verification_feedback": "核对意见", "row_evidence": "表格原文",
    "pending_review": "待核实资料", "reference_only": "定位线索",
    "document_version_id": "年报版本", "chunk_id": "原文位置",
    "fact_ids": "数据来源", "facts": "财务数据", "citations": "原文引用",
    "comparisons": "对比结果", "unavailable": "暂无资料",
}
_NAME = re.compile(r"(?<![A-Za-z0-9_])`?(" + "|".join(_TERMS) + r")(?:\(\))?`?(?![A-Za-z0-9_])", re.I)
_DIRECTORY_ASIDE = re.compile(
    r"[（(](?:依据|据|根据|来自)\s*`?list_reports`?(?:\(\))?\s*(?:工具)?(?:返回的)?(?:收录清单|结果|目录)?[）)]", re.I)
_DIRECTORY_NOTE = re.compile(
    r"可查范围来自\s*\x60?list_reports\x60?\s*工具返回的收录清单，该清单不含年报正文页码或段落出处，"
    r"因此未生成\s*\x60?facts\x60?、\x60?citations\x60?\s*引用项。?", re.I)


def reader_text(text: str) -> str:
    """清理已知工具名和纯实现说明，保留缺证、授权范围及财务口径等实质限制。"""
    lines = []
    for line in text.split("\n"):
        if line.startswith("限制：") and _DIRECTORY_NOTE.fullmatch(line[3:].strip()):
            continue
        line = _DIRECTORY_ASIDE.sub("", line)
        lines.append(_NAME.sub(lambda m: _TERMS[m[1].lower()], line))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
