from hashlib import sha256
from secrets import token_urlsafe


def generate_token() -> str:
    """使用 32 字节随机数签发不含身份信息的凭证。"""
    return token_urlsafe(32)


def hash_token(token: str) -> str:
    """仅保存摘要，数据库查询不使用原始令牌。"""
    return sha256(token.encode()).hexdigest()
