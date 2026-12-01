"""Offline contract tests; synthetic declarations never establish actual custody."""

from __future__ import annotations

import unittest
from copy import deepcopy

from sigma import rq_benchmarks as rq
from sigma.rq_case_adjudication import freeze_case
from sigma.rq_general_case_protocol import (
    freeze_case_protocol,
    summarize_case_observations,
    validate_case_consent,
    validate_case_slot,
)


def case_fixture(key: str, category: str, partition: str) -> dict:
    return freeze_case(
        {
            "version": "rq-general-case-v1",
            "case_id": key,
            "category": category,
            "partition": partition,
            "objective": "Fixture only: evaluate a finite claim.",
            "evaluator_id": "fixture-expert-v1",
            "rubric": rq.RUBRIC_VERSION,
            "advances": [{"id": "claim", "criterion": "Check a finite claim."}],
            **{
                field: rq.freeze({"case": key, "field": field})
                for field in (
                    "starting_state_sha256",
                    "access_sha256",
                    "source_snapshot_sha256",
                    "custody_commitment_sha256",
                )
            },
        }
    )


class GeneralCaseProtocolTests(unittest.TestCase):
    def setUp(self):
        self.cases = {
            key: case_fixture(key, "onp", "historical_exploratory")
            for key in ("pre_stagnation", "blocked")
        }
        self.snapshots = {key: rq.freeze({"snapshot": key}) for key in self.cases}
        self.args = {
            "phase": "historical_calibration",
            "cases": self.cases,
            "snapshots": self.snapshots,
            "reviewer_seed": 17,
        }
        self.plan = freeze_case_protocol(**self.args)
        self.slot = self.plan["slots"][0]
        self.observed = self.plan["bindings"][self.slot["case_key"]]
        self.consent = {
            "mode": "bounded_live",
            "case_protocol_sha256": self.plan["sha256"],
            "authorization_sha256": "a" * 64,
            "campaign_sha256": "b" * 64,
        }

    def validate(self, **changes):
        return validate_case_slot(
            **{
                "protocol": self.plan,
                "expected_protocol_sha256": self.plan["sha256"],
                **self.args,
                "slot_id": self.slot["slot_id"],
                "observed_commitments": self.observed,
                **changes,
            }
        )

    def check_consent(self, **changes):
        validate_case_consent(
            **{
                "protocol": self.plan,
                "expected_protocol_sha256": self.plan["sha256"],
                "consent": self.consent,
                "expected_authorization_sha256": "a" * 64,
                "expected_campaign_sha256": "b" * 64,
                **changes,
            }
        )

    def test_exact_calibration_and_no_authority(self):
        self.assertEqual(len(self.plan["slots"]), 8)
        self.assertEqual(len({s["slot_id"] for s in self.plan["slots"]}), 8)
        for stage in self.cases:
            rows = [s for s in self.plan["slots"] if s["case_key"] == stage]
            self.assertEqual([s["arm"] for s in rows].count("paired_control"), 2)
            self.assertEqual([s["arm"] for s in rows].count("unaided_single_model"), 2)
            for row in rows:
                if row["arm"] == "unaided_single_model":
                    self.assertIsNone(row["profile_environment"])
        self.assertEqual(self.validate(), self.slot)
        self.check_consent()
        for key in (
            "custody_authenticated",
            "production_launch_authorized",
            "confirmatory_eligible",
        ):
            self.assertIs(self.plan[key], False)

    def test_slot_rejects_each_changed_commitment(self):
        for key in self.observed:
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.validate(observed_commitments={**self.observed, key: "c" * 64})
        with self.assertRaises(ValueError):
            self.validate(slot_id="c" * 64)
        with self.assertRaises(ValueError):
            self.validate(expected_protocol_sha256="c" * 64)
        with self.assertRaises(ValueError):
            self.validate(reviewer_seed=18)
        with self.assertRaises(ValueError):
            self.validate(snapshots={**self.snapshots, "blocked": "c" * 64})

    def test_rehashed_roster_is_not_an_independent_protocol(self):
        changed = deepcopy(self.plan)
        changed["slots"].reverse()
        changed["sha256"] = rq.freeze({k: v for k, v in changed.items() if k != "sha256"})
        with self.assertRaises(ValueError):
            self.validate(protocol=changed, expected_protocol_sha256=changed["sha256"])
        case = deepcopy(self.cases["blocked"])
        case["advances"][0]["criterion"] = "Changed scientific criterion."
        case = freeze_case({k: v for k, v in case.items() if k != "sha256"})
        with self.assertRaises(ValueError):
            self.validate(cases={**self.cases, "blocked": case})

    def test_reject_missing_mock_or_changed_consent(self):
        for value in (
            None,
            {**self.consent, "mode": "mock_fixture_only"},
            {**self.consent, "campaign_sha256": "c" * 64},
            {**self.consent, "authorization_sha256": "c" * 64},
            {**self.consent, "extra": True},
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.check_consent(consent=value)
        with self.assertRaises(ValueError):
            self.check_consent(expected_campaign_sha256="c" * 64)

    def test_exploratory_and_sealed_preserve_frozen_order_profiles(self):
        exploratory = freeze_case_protocol(**{**self.args, "phase": "historical_exploratory"})
        self.assertEqual(len(exploratory["slots"]), 16)
        self.assertEqual(
            {s["arm"] for s in exploratory["slots"]},
            {"paired_control", "combined_deterministic_v2"},
        )
        cases = {
            key: case_fixture(key, key, "sealed_candidate")
            for key in ("onp", "mathematical", "computational", "evidence-limited")
        }
        pilot = freeze_case_protocol("sealed_pilot", cases, reviewer_seed=17)
        self.assertEqual(len(pilot["slots"]), 32)
        self.assertEqual(
            {s["arm"] for s in pilot["slots"]}, {"paired_control", "combined_deterministic"}
        )
        with self.assertRaises(ValueError):
            freeze_case_protocol(
                "sealed_pilot", {**cases, "onp": self.cases["blocked"]}, reviewer_seed=17
            )
        with self.assertRaises(ValueError):
            freeze_case_protocol(
                "historical_calibration",
                {**self.cases, "blocked": self.cases["pre_stagnation"]},
                snapshots=self.snapshots,
                reviewer_seed=17,
            )

    def test_sealed_calibration_and_ablation_are_independent_counterbalanced_slots(self):
        cases = {
            key: case_fixture(key, key, "sealed_candidate")
            for key in ("onp", "mathematical", "computational", "evidence-limited")
        }
        plans = {
            phase: freeze_case_protocol(phase, cases, reviewer_seed=17)
            for phase in ("sealed_calibration", "sealed_pilot", "sealed_ablation")
        }
        self.assertEqual([len(plan["slots"]) for plan in plans.values()], [16, 32, 64])
        all_slots = [row["slot_id"] for plan in plans.values() for row in plan["slots"]]
        self.assertEqual(len(set(all_slots)), 112)
        for phase in ("sealed_calibration", "sealed_ablation"):
            plan = plans[phase]
            for key in cases:
                rows = [
                    row for row in plan["order"]["blocks"] if row["case_category"] == key
                ]
                for contrast in {row["contrast"] for row in rows}:
                    pair = [row for row in rows if row["contrast"] == contrast]
                    self.assertEqual(len(pair), 2)
                    self.assertEqual(pair[0]["arms"], pair[1]["arms"][::-1])
                    self.assertEqual(
                        set(pair[0]["arms"]), {pair[0]["control"], pair[0]["treatment"]}
                    )
                    if contrast == "scheduler":
                        self.assertEqual(pair[0]["control"], "iteration")
                        self.assertEqual(pair[0]["treatment"], "iteration_schedule")
            slot = plan["slots"][0]
            self.assertEqual(
                validate_case_slot(
                    plan,
                    plan["sha256"],
                    phase=phase,
                    cases=cases,
                    snapshots=None,
                    reviewer_seed=17,
                    slot_id=slot["slot_id"],
                    observed_commitments=plan["bindings"][slot["case_key"]],
                ),
                slot,
            )
        with self.assertRaises(ValueError):
            validate_case_slot(
                plans["sealed_ablation"],
                plans["sealed_ablation"]["sha256"],
                phase="sealed_ablation",
                cases=cases,
                snapshots=None,
                reviewer_seed=17,
                slot_id=plans["sealed_calibration"]["slots"][0]["slot_id"],
                observed_commitments=plans["sealed_calibration"]["bindings"]["onp"],
            )



    def test_descriptive_analysis_missingness_and_calibration(self):
        def summarize(rows):
            return summarize_case_observations(
                self.plan, self.plan["sha256"], **self.args, observations=rows
            )

        rows = [
            {
                "slot_id": slot["slot_id"],
                "report_sha256": rq.freeze({"report": slot["slot_id"]}),
                "advance_count": 0,
                "full_success": False,
                "validity_regression": False,
            }
            for slot in self.plan["slots"]
        ]
        report = summarize(rows)
        self.assertEqual(report["comparisons"][0]["complete_pairs"], 4)
        self.assertEqual(
            {row["screen"] for row in report["comparisons"][0]["calibration_screens"]},
            {"floor"},
        )
        self.assertFalse(report["primary_rates_verified"])
        incomplete = summarize(rows[:-1])
        self.assertEqual(incomplete["missing_slots"], 1)
        self.assertEqual(incomplete["comparisons"][0]["complete_pairs"], 3)
        self.assertEqual(
            incomplete["comparisons"][0]["disposition"], "inconclusive_missing_evidence"
        )
        altered = deepcopy(rows)
        for row in altered:
            if next(
                slot for slot in self.plan["slots"] if slot["slot_id"] == row["slot_id"]
            )["arm"] == "unaided_single_model":
                row["validity_regression"] = True
        self.assertEqual(
            summarize(altered)["comparisons"][0]["disposition"],
            "disable_or_tune_pending_review",
        )
        with self.assertRaises(ValueError):
            summarize(rows + [rows[0]])
        with self.assertRaises(ValueError):
            summarize([{**rows[0], "advance_count": 2}])


if __name__ == "__main__":
    unittest.main()
