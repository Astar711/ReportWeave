"""实验正文策略。框架划分边界，项目保留重叠和原始出处。"""
from functools import lru_cache

from reportweave.domain.parsed_documents import TextBlock
from reportweave.rag.offline.chunking.chunker import ChunkDraft
from reportweave.rag.offline.chunking.text import _build_draft, _join_blocks, _SENTENCE_END


def _sentences(text):
    # 框架把段间空行附在下一段前面。先拆出空白，避免刚好满长的金额行被再次拆分。
    start = len(text) - len(text.lstrip())
    result = [text[:start]] if start else []
    for match in _SENTENCE_END.finditer(text, start):
        result.append(text[start:match.end()])
        start = match.end()
    if start < len(text):
        result.append(text[start:])
    return result


@lru_cache(maxsize=8)
def _splitter(size):
    from llama_index.core.node_parser import SentenceSplitter
    # 与现有策略保持字符预算一致，不调用默认的英文句子分词器。
    return SentenceSplitter(chunk_size=size, chunk_overlap=0, tokenizer=list,
                            chunking_tokenizer_fn=_sentences, paragraph_separator="\n\n")


def split_llama(blocks: tuple[TextBlock, ...], section_path: tuple[str, ...], *,
                max_chars: int = 500, overlap: int = 0) -> tuple[ChunkDraft, ...]:
    if max_chars < 1 or not 0 <= overlap < max_chars:
        raise ValueError("无效字符预算")
    text, spans = _join_blocks(blocks)
    if not text:
        return ()
    drafts = []
    cursor = previous = 0
    for piece in _splitter(max_chars-overlap).split_text(text):
        # 顺序定位，禁止跳过非空文本或把重复段落绑定到前一页。
        start = text.find(piece,cursor)
        if start < 0 or text[cursor:start].strip():
            raise ValueError("切片无法连续回链到原文")
        cursor = start + len(piece)
        draft = _build_draft(text, spans, max(previous,start-overlap), cursor)
        if not draft or not draft.sources or len(draft.text)>max_chars:
            raise ValueError("无有效来源或切片超长")
        drafts.append(draft)
        previous = start
    if text[cursor:].strip():
        raise ValueError("正文尾部丢失")
    return tuple(drafts)
