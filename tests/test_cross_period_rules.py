from decimal import Decimal

import pytest

from reportweave.application.workflows.cross_period_check.rules import compare
from reportweave.domain.answers import Fact


def test_cross_period_and_conversion():
    a = Fact(id="a", metric="营业收入", year=2024, unit="万元", value=120, basis="合并", restated=False,
             citation=dict(document_version_id="d", chunk_id="c", pdf_page=1, quote="年报"))
    b = a.model_copy(update=dict(year=2023, value=Decimal(1000000), unit="元"))
    assert compare(a, b, "difference") == (20, "万元")
    assert compare(a, b, "growth") == (20, "%")
    for change in [dict(basis="母公司"), dict(restated=None), dict(restated=True), dict(value=0),
                   dict(unit="股"), dict(metric="净利润")]:
        with pytest.raises(ValueError):
            compare(a, b.model_copy(update=change), "growth")
