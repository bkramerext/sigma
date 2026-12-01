"""Offline contract tests; synthetic declarations never establish actual custody."""

from __future__ import annotations

import unittest
from copy import deepcopy

from sigma import rq_benchmarks as rq
from sigma.rq_case_adjudication import freeze_case
from sigma.rq_general_case_protocol import (
    freeze_case_protocol,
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


if __name__ == "__main__":
    unittest.main()
