import pytest

from reportweave.domain.answers import Answer


def test_text_and_limitations():
    assert Answer(text="你好").facts == ()
    assert Answer(text="暂无法确认", limitations=["缺证"]).limitations == ("缺证",)


@pytest.mark.parametrize("fields", [{"table": ["unknown"]}, {"chart": {"kind": "line", "fact_ids": ["a", "b"]}},
                                    {"script": "invalid"}])
def test_broken_answer(fields):
    with pytest.raises(ValueError):
        Answer(text="回答", **fields)
