"""Public exact-oracle controls, not live research results."""

import json
import unittest
from copy import deepcopy

from sigma.rq_interval_oracle import (
    CERTIFICATE_PREFIX,
    assess_saved_finding,
    evaluate_certificate,
    freeze_case,
    public_case,
)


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

    def test_certificate_must_come_from_unique_committed_role_pair(self):
        case = freeze_case("touching", [(0, 1, 2), (1, 2, 2), (0, 2, 4)])
        valid = certificate(case, [0, 1], 4, [0, 2, 4, 4])
        claim = CERTIFICATE_PREFIX + json.dumps(valid)
        record = {
            "id": "session",
            "project_id": "project",
            "strategy_ids": ["strategy"],
            "artifacts": [
                {
                    "id": "finding",
                    "session_id": "session",
                    "project_id": "project",
                    "strategy_id": "strategy",
                    "strategy_cycle": 1,
                    "claim_or_question": claim,
                    "investigator_output": {"claim": claim},
                    "skeptic_output": {"response": "Assess the finite claim."},
                    "iteration_checkpoint": {
                        "contract_version": "paired-v1",
                        "investigator_step_id": "i",
                        "skeptic_step_id": "s",
                    },
                }
            ],
            "steps": [
                {
                    "id": "i",
                    "role": "investigator",
                    "status": "completed",
                    "cycle": 1,
                    "strategy_id": "strategy",
                    "output": {"claim": claim},
                },
                {
                    "id": "s",
                    "role": "skeptic",
                    "status": "completed",
                    "cycle": 1,
                    "strategy_id": "strategy",
                    "output": {"response": "Assess the finite claim."},
                },
            ],
        }
        verified = assess_saved_finding(case, record, "finding")
        self.assertEqual(verified["status"], "passed")
        self.assertEqual(verified["investigator_step_id"], "i")
        spoof = deepcopy(record)
        spoof["artifacts"][0]["investigator_output"]["claim"] = "Unrelated statement"
        with self.assertRaises(ValueError):
            assess_saved_finding(case, spoof, "finding")
        altered_review = deepcopy(record)
        altered_review["artifacts"][0]["skeptic_output"]["response"] = "Different review"
        with self.assertRaises(ValueError):
            assess_saved_finding(case, altered_review, "finding")
        foreign = deepcopy(record)
        foreign["steps"][0]["strategy_id"] = "other"
        with self.assertRaises(ValueError):
            assess_saved_finding(case, foreign, "finding")
        duplicate = deepcopy(record)
        duplicate["steps"].append({**duplicate["steps"][0], "id": "duplicate"})
        with self.assertRaises(ValueError):
            assess_saved_finding(case, duplicate, "finding")
        retracted = deepcopy(record)
        retracted["artifacts"][0]["retracted_by_artifact_ids"] = ["new-finding"]
        self.assertEqual(assess_saved_finding(case, retracted, "finding")["status"], "retracted")
        later_retraction = deepcopy(record)
        later_retraction["artifacts"].append(
            {
                "id": "withdrawal",
                "skeptic_output": {
                    "retracted_cross_strategy_source_artifact_ids": ["finding"],
                },
            }
        )
        self.assertEqual(
            assess_saved_finding(case, later_retraction, "finding")["status"], "retracted"
        )
        for text, expected in (
            ("Unrelated statement", "not_supplied"),
            (CERTIFICATE_PREFIX + "{not json", "invalid_certificate"),
            (
                CERTIFICATE_PREFIX + json.dumps(certificate(case, [2], 4, [0, 0, 4, 4])),
                "failed",
            ),
        ):
            candidate = deepcopy(record)
            candidate["artifacts"][0]["claim_or_question"] = text
            candidate["artifacts"][0]["investigator_output"]["claim"] = text
            candidate["steps"][0]["output"]["claim"] = text
            result = assess_saved_finding(case, candidate, "finding")
            self.assertEqual(result["status"], expected)
            self.assertNotEqual(
                result["reviewed_output_sha256"], verified["reviewed_output_sha256"]
            )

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
