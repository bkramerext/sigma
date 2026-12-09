"""Provider-free tests for the complementary anti-pattern corpus."""

import unittest
from copy import deepcopy

from sigma.projects import ProjectError
from sigma.prose_campaign_corpus import (
    CASES,
    SampleEdit,
    SampleEdits,
    SampleReviews,
    author_packet,
    evaluate,
    judge_packet,
)
from sigma.prose_campaign_ten import ANTIPATTERNS


class BenchmarkTests(unittest.TestCase):
    def test_all_categories_are_exercised_without_leaking_target_labels_to_author(self):
        assert set().union(*(set(case["targets"]) for case in CASES.values())) == set(ANTIPATTERNS)
        assert all("targets" not in row for row in author_packet()["cases"])

    def test_corpus_requires_complete_nonempty_revisions(self):
        edits = SampleEdits(cases=[SampleEdit(id="engineering", text="Revised.")])
        with self.assertRaisesRegex(ProjectError, "exactly once"):
            judge_packet(edits)

    def test_corpus_gate_rejects_unverified_quotes_and_detects_no_improvement(self):
        edits = SampleEdits(
            cases=[
                SampleEdit(id=identifier, text=case["text"])
                for identifier, case in CASES.items()
            ]
        )
        packet, key = judge_packet(edits)
        rows = []
        for pair in packet["cases"]:
            rows.append(
                {
                    "id": pair["id"],
                    "accuracy_a": True,
                    "accuracy_b": pair["id"] != "accuracy_control",
                    "coverage_a": True,
                    "coverage_b": True,
                    "findings": [
                        {
                            "category": category,
                            "preference": "tie",
                            "quote_a": "",
                            "quote_b": "",
                            "reason": "Identical.",
                        }
                        for category in pair["targets"]
                    ],
                    "defects_a": [],
                    "defects_b": [],
                    "reason": "Fixture.",
                }
            )
        response = SampleReviews.model_validate({"cases": rows})
        result = evaluate(response, packet, key)
        assert not result["passed"]
        assert result["calibrated"]
        bad = deepcopy(rows)
        bad[0]["findings"][0]["quote_a"] = "not an actual quotation"
        with self.assertRaisesRegex(ProjectError, "quotation"):
            evaluate(SampleReviews.model_validate({"cases": bad}), packet, key)
