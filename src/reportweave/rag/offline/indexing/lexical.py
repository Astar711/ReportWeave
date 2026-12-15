"""将证据块和查询转换成关键词索引使用的词元。"""

import unicodedata
from pathlib import Path
from typing import Protocol

import jieba


def normalize_text(text: str) -> str:
    """统一兼容字符（含全半角）、大小写及空白，保留数字前导零。"""
    normalized = unicodedata.normalize("NFKC", text).casefold()
    return " ".join(normalized.split())


class LexicalTokenizer(Protocol):
    """建库与查询共用的关键词分词接口。"""

    def tokenize(self, text: str) -> tuple[str, ...]:
        """按原文顺序返回词元，并保留重复出现的词。"""
        ...


class JiebaTokenizer:
    """使用独立词典实例，避免实验之间共享自定义词汇。"""

    def __init__(self, user_dictionary: Path | None = None) -> None:
        """接受可选的 UTF-8 Jieba 用户词典。"""
        self._tokenizer = jieba.Tokenizer()
        if user_dictionary is not None:
            self._tokenizer.load_userdict(str(user_dictionary))

    def tokenize(self, text: str) -> tuple[str, ...]:
        """用搜索模式补充长词的子词，并过滤空白和纯标点。"""
        normalized = normalize_text(text)
        if not normalized:
            return ()
        tokens = self._tokenizer.cut_for_search(normalized)
        return tuple(token for token in tokens if any(char.isalnum() for char in token))
