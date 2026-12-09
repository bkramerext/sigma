"""Provider-free C12 anti-pattern gate tests."""

from dataclasses import dataclass

from sigma.prose_campaign_ten import ANTIPATTERNS, CategoryReview, antipattern_gate


@dataclass
class AntipatternFixture:
    antipatterns: list[CategoryReview]


def fixture():
    old = "The issue is a formulaic contrast."
    new = "The underlying judgment matters."
    packet = {"pairs": [{"id": "real", "A": "old", "B": "new"}], "texts": {"old": old, "new": new}}
    rows = [
        CategoryReview(
            category=name,
            preference="B" if name == "forced_contrast" else "tie",
            examples_a=[old] if name == "forced_contrast" else [],
            examples_b=[],
            unique_defects_a=[old] if name == "forced_contrast" else [],
            unique_defects_b=[],
            reason="fixture",
        )
        for name in ANTIPATTERNS
    ]
    return AntipatternFixture(antipatterns=rows), {"candidate_side": "B"}, packet


def test_gate_accepts_grounded_improvement():
    review, key, packet = fixture()
    assert antipattern_gate(review, key, packet)["passed"]


def test_gate_rejects_new_defect_even_with_improvement_elsewhere():
    review, key, packet = fixture()
    review.antipatterns[1].unique_defects_b = [packet["texts"]["new"]]
    result = antipattern_gate(review, key, packet)
    assert result["valid"]
    assert not result["passed"]


def test_gate_rejects_missing_category_or_invented_quote():
    review, key, packet = fixture()
    review.antipatterns[0].examples_a = ["Not in manuscript"]
    assert not antipattern_gate(review, key, packet)["valid"]
    review.antipatterns.pop()
    assert not antipattern_gate(review, key, packet)["valid"]
