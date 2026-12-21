import pytest

from reportweave.application.verification.contracts import VerificationResult


def test_decision_contract():
    assert VerificationResult.problem("missing", "需要补查").status == "repair"
    assert VerificationResult.problem("unsafe", "拒绝", reject=True).status == "reject"
    with pytest.raises(ValueError):
        VerificationResult(status="repair")
    with pytest.raises(ValueError):
        VerificationResult(status="pass", issues=[dict(code="x", message="冲突")])
