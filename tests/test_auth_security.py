from secrets import token_urlsafe

import pytest

from reportweave.infrastructure.security.passwords import hash_password, needs_rehash, verify_password
from reportweave.infrastructure.security.tokens import generate_token, hash_token


def test_passwords():
    """同密码随机加盐，错误或损坏的凭据均拒绝。"""
    password = token_urlsafe()
    encoded = hash_password(password)
    assert encoded.startswith("$argon2id$") and encoded != hash_password(password)
    assert not needs_rehash(encoded) and verify_password(encoded, password)
    assert not verify_password(encoded, "wrong")
    assert not verify_password("invalid", password)
    assert not verify_password(None, password)
    with pytest.raises(ValueError):
        hash_password("short")


def test_tokens():
    """不同登录的随机材料独立，存储摘要可重算。"""
    token = generate_token()
    assert token != generate_token()
    assert len(hash_token(token)) == 64 and token != hash_token(token)


def test_six_character_password_policy():
    """创建、重置与改密均接受六位纯数字，拒绝过短或空白密码。"""
    from reportweave.interfaces.api.schemas.authentication import Change
    from reportweave.interfaces.api.schemas.employees import NewUser, Reset

    for schema, other in [(Change, {"old_password": "old"}), (Reset, {}),
                          (NewUser, {"username": "demo", "display_name": "员工"})]:
        assert schema(password="654321", **other).password.get_secret_value() == "654321"
        with pytest.raises(ValueError):
            schema(password="12345", **other)
    assert verify_password(hash_password("654321"), "654321")
    for invalid in ("12345", "      ", "x" * 257):
        with pytest.raises(ValueError):
            hash_password(invalid)
