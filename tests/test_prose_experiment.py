"""Provider-free tests of the preregistered prose experiment metric."""
import unittest

from sigma.prose_experiment import Rating, Ratings, blind, metrics
from sigma.projects import ProjectError


class ProseStudyTests(unittest.TestCase):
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
