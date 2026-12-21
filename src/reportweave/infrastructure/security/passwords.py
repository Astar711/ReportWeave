from functools import lru_cache
from secrets import token_urlsafe

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from argon2.low_level import Type

_hasher = PasswordHasher(type=Type.ID)


def hash_password(password: str) -> str:
    """创建或修改密码时检查长度，保留用户输入的空格。"""
    if not 6 <= len(password) <= 256 or not password.strip():
        raise ValueError("密码须为 6 至 256 个字符，不能全为空白")
    return _hasher.hash(password)


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    """未知账号也执行一次真实校验，降低可观察的耗时差异。"""
    return _hasher.hash(token_urlsafe(32))


def verify_password(encoded: str | None, password: str) -> bool:
    """未知账户、错误密码和损坏的哈希均拒绝登录。"""
    if len(password) > 256:
        return False
    try:
        return _hasher.verify(encoded or _dummy_hash(), password) and bool(encoded)
    except (InvalidHashError, VerificationError):
        return False


def needs_rehash(encoded: str) -> bool:
    """正确验证密码后判断是否需升级哈希参数。"""
    return _hasher.check_needs_rehash(encoded)
