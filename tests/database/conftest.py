import pytest


@pytest.fixture
def session(db):
    """每个用例结束时回滚，包括预期触发约束失败的事务。"""
    with db.sessions() as current:
        yield current
