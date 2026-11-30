"""Public exact-oracle controls, not live research results."""

import unittest
from copy import deepcopy

from sigma.rq_interval_oracle import evaluate_certificate, freeze_case, public_case


def certificate(case, selected, optimum, prefix):
    return {
        "case_sha256": case["sha256"],
        "selected_indices": selected,
        "claimed_optimum": optimum,
        "prefix_optima": prefix,
    }


class IntervalOracleTests(unittest.TestCase):
    def test_public_counterexample_distinguishes_greedy_from_optimal(self):
        case = public_case()["case"]
        correct = certificate(case, [2, 5], 15, [0, 4, 10, 10, 10, 13, 15, 15])
        self.assertTrue(evaluate_certificate(case, correct)["passed"])
        wrong = certificate(case, [0, 1, 3, 6], 12, [0, 4, 8, 8, 8, 11, 11, 12])
        result = evaluate_certificate(case, wrong)
        self.assertTrue(result["feasible"])
        self.assertFalse(result["passed"])
        self.assertFalse(result["claim_correct"])
        self.assertFalse(result["witness_optimal"])
        self.assertFalse(result["prefix_correct"])

    def test_optimal_answer_does_not_certify_wrong_prefix(self):
        case = freeze_case("touching-and-ties", [(0, 1, 2), (1, 2, 2), (0, 2, 4)])
        good = certificate(case, [0, 1], 4, [0, 2, 4, 4])
        self.assertTrue(evaluate_certificate(case, good)["passed"])
        other = certificate(case, [2], 4, [0, 2, 4, 4])
        self.assertTrue(evaluate_certificate(case, other)["passed"])
        bad = certificate(case, [2], 4, [0, 0, 4, 4])
        result = evaluate_certificate(case, bad)
        self.assertTrue(result["claim_correct"])
        self.assertTrue(result["witness_optimal"])
        self.assertFalse(result["passed"])
        overlap = certificate(case, [0, 2], 4, [0, 2, 4, 4])
        self.assertFalse(evaluate_certificate(case, overlap)["feasible"])

    def test_invalid_identity_and_malformed_indices_rejected(self):
        case = freeze_case("zero-weight", [(0, 1, 0), (1, 2, 0)])
        valid = certificate(case, [], 0, [0, 0, 0])
        self.assertTrue(evaluate_certificate(case, valid)["passed"])
        modified = deepcopy(case)
        modified["intervals"][0][2] = 1
        with self.assertRaises(ValueError):
            evaluate_certificate(modified, valid)
        for selected in ([True], [-1], [2], [0, 0]):
            with self.assertRaises(ValueError):
                evaluate_certificate(case, {**valid, "selected_indices": selected})
        with self.assertRaises(ValueError):
            freeze_case("invalid", [(0, 0, 1)])
        with self.assertRaises(ValueError):
            freeze_case("oversize", [(0, 1, 1)] * 17)


if __name__ == "__main__":
    unittest.main()
