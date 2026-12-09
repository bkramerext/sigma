"""Provider-free coverage for the absolute residual gate."""

from dataclasses import dataclass

from sigma.prose_campaign_eighteen import ResidualCategory, absolute_gate
from sigma.prose_campaign_ten import ANTIPATTERNS


@dataclass
class ResidualFixture:
    residuals: list[ResidualCategory]


def fixture():
    rows = [
        ResidualCategory(category=name, defects_a=[], defects_b=[], reason="No defect.")
        for name in ANTIPATTERNS
    ]
    return (
        ResidualFixture(residuals=rows),
        {"candidate_side": "B"},
        {
            "pairs": [{"id": "real", "A": "a", "B": "b"}],
            "texts": {"a": "A heading", "b": "The clock is ticking."},
        },
    )


def test_absolute_gate_rejects_target_residual_even_without_comparative_loss():
    review, key, packet = fixture()
    assert absolute_gate(review, key, packet)["passed"]
    row = next(row for row in review.residuals if row.category == "theatrical_prose")
    row.defects_b = ["The clock is ticking."]
    result = absolute_gate(review, key, packet)
    assert result["valid"]
    assert not result["passed"]
    assert result["blocked_categories"] == ["theatrical_prose"]


def test_absolute_gate_requires_complete_coverage_and_exact_quotes():
    review, key, packet = fixture()
    review.residuals.pop()
    assert not absolute_gate(review, key, packet)["valid"]
    review, key, packet = fixture()
    review.residuals[0].defects_b = ["unverifiable quotation"]
    assert not absolute_gate(review, key, packet)["valid"]
