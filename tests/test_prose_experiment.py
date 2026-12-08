"""Provider-free tests of the preregistered prose experiment metric."""
import unittest

from sigma import papers
from sigma.projects import ProjectError
from sigma.prose_experiment import (
    Alternatives, Ledgers, PairVerdict, PairVerdicts, Rating, Ratings, blind, metrics,
    pair_metrics, pair_packets,
)


class ProseStudyTests(unittest.TestCase):
    def test_provider_wire_schema_is_closed_and_required(self):
        def check(node):
            if isinstance(node, dict):
                if node.get("type") == "object":
                    self.assertIs(node.get("additionalProperties"), False)
                    self.assertEqual(set(node["required"]), set(node["properties"]))
                for value in node.values():
                    check(value)
            elif isinstance(node, list):
                for value in node:
                    check(value)

        for model in (Alternatives, Ratings, Ledgers, PairVerdicts):
            with self.subTest(model=model.__name__):
                check(papers._paper_response_schema(model))

    def test_pairwise_metric_and_identical_control(self):
        rows = [{"id": "s1", "heading": "Heading", "text": "Original"}]
        versions = {
            "original": {"s1": "Original"},
            "demonstration": {"s1": "Better"},
            "reconstruction": {"s1": "Misleading"},
        }
        packets, key = pair_packets(rows, versions)
        self.assertEqual(len(packets), 4)
        verdicts = []
        for identifier, pair in key.items():
            a, b = pair["A"], pair["B"]
            verdicts.append(PairVerdict(
                id=identifier,
                fidelity_a="fail" if a == "reconstruction" else "pass",
                fidelity_b="fail" if b == "reconstruction" else "pass",
                fidelity_reason_a="fixture", fidelity_reason_b="fixture",
                preference="tie" if a == b else "A",
                magnitude="tie" if a == b else "substantial",
                editorial_reason="fixture",
            ))
        result = pair_metrics(PairVerdicts(verdicts=verdicts), key, versions)
        self.assertTrue(result["calibration_passed"])
        self.assertEqual(
            result["substantial_fidelity_gated_comparisons"]["original vs reconstruction"],
            {"original": 1},
        )

    def test_question_led_control_and_word_patterns(self):
        text = "Neither approval nor arrival establishes completion. [C1]"
        rows = [{"id": "s1", "heading": "Heading", "text": text}]
        versions = {
            "original": {"s1": text},
            "demonstration": {"s1": text},
            "question_led": {"s1": text},
        }
        packets, key = pair_packets(rows, versions, "question_led")
        self.assertEqual(len(packets), 4)
        verdicts = [
            PairVerdict(
                id=identifier, fidelity_a="pass",
                fidelity_b="fail" if pair["B"] == "fidelity_control" else "pass",
                fidelity_reason_a="fixture", fidelity_reason_b="fixture",
                preference="tie", magnitude="tie", editorial_reason="fixture",
            )
            for identifier, pair in key.items()
        ]
        result = pair_metrics(PairVerdicts(verdicts=verdicts), key, versions)
        self.assertTrue(result["calibration_passed"])
        counts = result["word_and_marker_counts"]["original"]
        self.assertEqual(counts["neither"], 1)
        self.assertEqual(counts["nor"], 1)
        self.assertEqual(counts["establish_variants"], 1)
        self.assertEqual(counts["citation_labels_preserved"], 1)

    def test_fidelity_gate_and_blind_key(self):
        rows = [{"id": "s1", "heading": "Heading", "text": "Original"}]
        versions = {
            "original": {"s1": "Original"},
            "direct": {"s1": "Clearer"},
            "demonstration": {"s1": "Misleading"},
        }
        packets, key = blind(rows, versions)
        self.assertEqual(len(packets[0]["options"]), 3)
        ratings = []
        for label, method in key["s1"].items():
            value = 2 if method == "original" else 4
            ratings.append(Rating(
                id="s1", option=label,
                fidelity="fail" if method == "demonstration" else "pass",
                fidelity_reason="fixture", clarity=value, naturalness=value,
                density=value, coherence=value, editorial_reason="fixture",
            ))
        result = metrics(Ratings(ratings=ratings), key, versions)["summary"]
        self.assertEqual(result["original"]["mean_quality"], 50)
        self.assertEqual(result["direct"]["mean_gated_quality"], 100)
        self.assertEqual(result["demonstration"]["mean_gated_quality"], 0)
        self.assertEqual(result["demonstration"]["outcomes_vs_original"]["loss"], 1)
        with self.assertRaises(ProjectError):
            metrics(Ratings(ratings=ratings[:-1]), key, versions)
