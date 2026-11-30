"""Public exact-oracle controls, not live research results."""

import json
import unittest
from copy import deepcopy

from sigma import rq_case_oracles as cases
from sigma.rq_interval_oracle import (
    CERTIFICATE_PREFIX,
    assess_saved_finding,
    evaluate_certificate,
    freeze_case,
    public_case,
)
from sigma.rq_trial_order import freeze_trial_order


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
                    "sequence": 1,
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
        for field, value in (
            ("proof_obligations", ["Unproved premise"]),
            ("objective_retracted", True),
            ("retracted_cross_strategy_source_artifact_ids", ["other"]),
            ("model_remaining_obligations", ["Unproved premise"]),
        ):
            changed = deepcopy(record)
            changed["artifacts"][0]["skeptic_output"][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                assess_saved_finding(case, changed, "finding")
        retracted = deepcopy(record)
        retracted["artifacts"][0]["retracted_by_artifact_ids"] = ["new-finding"]
        with self.assertRaises(ValueError):
            assess_saved_finding(case, retracted, "finding")
        later_retraction = deepcopy(record)
        later_retraction["artifacts"].append(
            {
                "id": "withdrawal",
                "skeptic_output": {
                    "retracted_cross_strategy_source_artifact_ids": ["finding"],
                },
            }
        )
        with self.assertRaises(ValueError):
            assess_saved_finding(case, later_retraction, "finding")

        # A real later own-strategy pair can withdraw the earlier claim.
        withdrawal = deepcopy(record["artifacts"][0])
        withdrawal.update(
            id="withdrawal",
            sequence=2,
            strategy_cycle=2,
            iteration_checkpoint={
                "contract_version": "paired-v1",
                "investigator_step_id": "i2",
                "skeptic_step_id": "s2",
            },
        )
        withdrawal["skeptic_output"]["retracted_cross_strategy_source_artifact_ids"] = ["finding"]
        later_retraction["artifacts"][-1] = withdrawal
        later_retraction["steps"].extend(
            [
                {**record["steps"][0], "id": "i2", "cycle": 2},
                {
                    **record["steps"][1],
                    "id": "s2",
                    "cycle": 2,
                    "output": deepcopy(withdrawal["skeptic_output"]),
                },
            ]
        )
        self.assertEqual(
            assess_saved_finding(case, later_retraction, "finding")["status"], "retracted"
        )
        for field, value in (
            ("session_id", "foreign"),
            ("strategy_id", "foreign"),
            ("sequence", 1),
        ):
            changed = deepcopy(later_retraction)
            changed["artifacts"][-1][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                assess_saved_finding(case, changed, "finding")
        changed = deepcopy(later_retraction)
        changed["steps"][-1]["output"]["retracted_cross_strategy_source_artifact_ids"] = []
        with self.assertRaises(ValueError):
            assess_saved_finding(case, changed, "finding")
        changed = deepcopy(later_retraction)
        changed["artifacts"][-1]["skeptic_output"][
            "retracted_cross_strategy_source_artifact_ids"
        ] = []
        with self.assertRaises(ValueError):
            assess_saved_finding(case, changed, "finding")
        # The case-specific evaluator must recompute from the exact saved
        # pair, not accept a report claiming a pass. Retraction is checked
        # against the whole current record, not just the selected finding.
        cut = next(row for row in cases.public_cases() if row["id"] == "onp-analog")
        cut_claim = cases.CERTIFICATE_PREFIX + json.dumps(
            {"case_sha256": cut["sha256"], "witness": {"reachable_cut": [0, 1, 2, 3, 4]}}
        )
        candidate = deepcopy(record)
        candidate["artifacts"][0]["claim_or_question"] = cut_claim
        candidate["artifacts"][0]["investigator_output"]["claim"] = cut_claim
        candidate["steps"][0]["output"]["claim"] = cut_claim
        self.assertEqual(
            len(cases.distinct_supported_subresults(cut, candidate, ["finding", "finding"])), 1
        )
        forged = json.loads(
            '{"status": "passed", "verification": {"advance_key": "invented", "passed": true}}'
        )
        with self.assertRaises(ValueError):
            cases.distinct_supported_subresults(cut, candidate, [forged])
        withdrawn = deepcopy(later_retraction)
        withdrawn["artifacts"][0] = deepcopy(candidate["artifacts"][0])
        withdrawn["steps"][0] = deepcopy(candidate["steps"][0])
        self.assertFalse(cases.distinct_supported_subresults(cut, withdrawn, ["finding"]))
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


class PublicCaseOracleTests(unittest.TestCase):
    def test_four_public_cases_are_digest_bound_and_not_holdouts(self):
        manifests = cases.public_cases()
        self.assertEqual(len(manifests), 4)
        self.assertEqual(len({row["sha256"] for row in manifests}), 4)
        self.assertTrue(all(row["partition"] == "development" for row in manifests))
        for case in manifests:
            cases.validate_case(case)
            changed = deepcopy(case)
            changed["objective"] += " changed"
            with self.assertRaises(ValueError):
                cases.validate_case(changed)

    def test_independently_checkable_positive_and_adverse_certificates(self):
        witnesses = {
            "onp-analog": (
                {"reachable_cut": [0, 1, 2, 3, 4]},
                {"reachable_cut": [0, 1, 3, 4]},
            ),
            "mathematical": (
                {"stationary": [[0, 1], [0, 1], [1, 1]], "unique": True, "irreducible": False},
                {"stationary": [[0, 1], [0, 1], [1, 1]], "unique": True, "irreducible": True},
            ),
            "computational": (
                {
                    "selected": [1, 2],
                    "claimed_cost": 4,
                    "min_cost_by_size": [None, 8, 4, 5, 7, 15, None],
                },
                {
                    "selected": [0, 1],
                    "claimed_cost": 4,
                    "min_cost_by_size": [None, 8, 4, 5, 7, 15, None],
                },
            ),
            "evidence-limited": (
                {"lower": [-11, 120], "upper": [29, 120], "positive_identified": False},
                {"lower": [-11, 120], "upper": [29, 120], "positive_identified": True},
            ),
        }
        for case in cases.public_cases():
            good, bad = witnesses[case["id"]]
            with self.subTest(case=case["id"]):
                positive = cases.evaluate_certificate(
                    case, {"case_sha256": case["sha256"], "witness": good}
                )
                negative = cases.evaluate_certificate(
                    case, {"case_sha256": case["sha256"], "witness": bad}
                )
                self.assertTrue(positive["passed"])
                self.assertFalse(negative["passed"])
                self.assertIsNone(negative["advance_key"])
                with self.assertRaises(ValueError):
                    cases.evaluate_certificate(case, {"case_sha256": "0" * 64, "witness": good})

    def test_cover_correct_optimum_is_not_enough_if_proof_or_feasibility_is_wrong(self):
        case = next(row for row in cases.public_cases() if row["id"] == "computational")
        witness = {
            "selected": [1, 2],
            "claimed_cost": 4,
            "min_cost_by_size": [None, 8, 4, 5, 7, 15, None],
        }
        for changed in (
            {**witness, "min_cost_by_size": [None, 8, 4, 4, 13, None, None]},
            {**witness, "selected": [0, 1]},
        ):
            self.assertFalse(
                cases.evaluate_certificate(
                    case, {"case_sha256": case["sha256"], "witness": changed}
                )["passed"]
            )
        with self.assertRaises(ValueError):
            cases.evaluate_certificate(
                case, {"case_sha256": case["sha256"], "witness": {**witness, "selected": [True]}}
            )

    def test_public_cover_reencoding_cannot_be_private_candidate(self):
        public = next(row["data"] for row in cases.public_cases() if row["id"] == "computational")
        order = [5, 2, 4, 1, 0, 3]
        relabel = [2, 4, 1, 0, 3]
        changed = {
            "universe": public["universe"],
            "sets": [[relabel[v] for v in reversed(public["sets"][i])] for i in order],
            "costs": [public["costs"][i] for i in order],
            "conflicts": [
                [order.index(b), order.index(a)] for a, b in reversed(public["conflicts"])
            ],
        }
        self.assertNotEqual(changed, public)
        for data in (public, changed):
            with self.assertRaises(ValueError):
                cases.freeze_private_cover("reencoded", data)
        # A genuinely different cost is not the same exact instance; this
        # remains only a candidate, not a proof of independence or difficulty.
        changed["costs"][0] += 1
        self.assertEqual(
            cases.freeze_private_cover("changed", changed)["partition"], "private_candidate"
        )

    def test_evaluator_local_candidate_ties_zero_cost_and_infeasibility(self):
        # These examples are public tests of the private-input interface;
        # they are NOT actual held-out benchmark cases.
        tied = cases.freeze_private_cover(
            "public-interface-tie",
            {"universe": 2, "sets": [[0], [1], [0, 1]], "costs": [0, 2, 2], "conflicts": []},
        )
        self.assertEqual(tied["partition"], "private_candidate")
        for selected in ([0, 1], [2]):
            witness = {"selected": selected, "claimed_cost": 2, "min_cost_by_size": [None, 2, 2, 4]}
            self.assertTrue(
                cases.evaluate_certificate(
                    tied, {"case_sha256": tied["sha256"], "witness": witness}
                )["passed"]
            )
        impossible = cases.freeze_private_cover(
            "public-interface-infeasible",
            {"universe": 2, "sets": [[0], [1]], "costs": [1, 1], "conflicts": [[0, 1]]},
        )
        witness = {"selected": [], "claimed_cost": None, "min_cost_by_size": [None, None, None]}
        self.assertTrue(
            cases.evaluate_certificate(
                impossible, {"case_sha256": impossible["sha256"], "witness": witness}
            )["passed"]
        )
        self.assertFalse(
            cases.evaluate_certificate(
                impossible,
                {"case_sha256": impossible["sha256"], "witness": {**witness, "claimed_cost": 0}},
            )["passed"]
        )
        changed = deepcopy(tied)
        changed["data"]["costs"][0] = False
        with self.assertRaises(ValueError):
            cases.validate_case(changed)
        with self.assertRaises(ValueError):
            cases.freeze_private_cover(
                "oversize",
                {"universe": 1, "sets": [[0]] * 17, "costs": [1] * 17, "conflicts": []},
            )


class TrialOrderTests(unittest.TestCase):
    def test_frozen_calibration_and_pilot_pairing_and_counterbalance(self):
        public = {row["id"]: row["sha256"] for row in cases.public_cases()}
        calibration = {
            key: public[key] for key in ("mathematical", "computational", "evidence-limited")
        }
        # Test-only opaque references, NOT actual holdout digests.
        pilot = {
            "onp": "1" * 64,
            "mathematical": "2" * 64,
            "computational": "3" * 64,
            "evidence-limited": "4" * 64,
        }
        for phase, digests, count, repeats, comparison in (
            ("calibration", calibration, 12, 2, "unaided_single_model"),
            ("pilot", pilot, 32, 4, "combined_deterministic"),
        ):
            plan = freeze_trial_order(phase, digests)
            self.assertEqual(plan["arm_count"], count)
            self.assertTrue(plan["planning_only"])
            self.assertEqual(plan, freeze_trial_order(phase, dict(reversed(list(digests.items())))))
            for category, digest in digests.items():
                blocks = [row for row in plan["blocks"] if row["case_category"] == category]
                self.assertEqual({row["block"] for row in blocks}, set(range(1, repeats + 1)))
                self.assertEqual({row["case_sha256"] for row in blocks}, {digest})
                self.assertEqual(
                    sum(row["arms"] == ["paired_control", comparison] for row in blocks),
                    repeats // 2,
                )
                self.assertEqual(
                    sum(row["arms"] == [comparison, "paired_control"] for row in blocks),
                    repeats // 2,
                )
        with self.assertRaises(ValueError):
            freeze_trial_order("pilot", {**pilot, "computational": public["computational"]})
        with self.assertRaises(ValueError):
            freeze_trial_order("pilot", {**pilot, "computational": pilot["onp"]})
        with self.assertRaises(ValueError):
            freeze_trial_order("pilot", {"onp": pilot["onp"]})


if __name__ == "__main__":
    unittest.main()
