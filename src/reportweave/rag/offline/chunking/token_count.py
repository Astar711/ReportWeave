"""使用固定参考编码计数，便于不同策略复现实验。"""

from functools import lru_cache

import tiktoken


TOKEN_ENCODING = "cl100k_base"


@lru_cache(maxsize=1)
def _encoding() -> tiktoken.Encoding:
    return tiktoken.get_encoding(TOKEN_ENCODING)


def count_tokens(text: str) -> int:
    """按参考编码精确计数，将原文中的特殊标记当作普通文本。"""
    return len(_encoding().encode_ordinary(text))
