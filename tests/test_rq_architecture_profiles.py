"""Offline architecture profile validation; no provider or environment mutation."""

import unittest
from copy import deepcopy

from sigma.research_iteration import CONTRACT_VERSION
from sigma.rq_architecture_profiles import Profile, freeze_arm, profiles, validate_matched
from sigma.rq_benchmarks import RUBRIC_VERSION


class ArchitectureProfileTests(unittest.TestCase):
    def test_isolated_profiles_and_dependency_guards(self):
        arms = profiles()
        baseline = arms["paired_control"].environment()
        for name, changed in (
            ("iteration", {"SIGMA_RESEARCH_ITERATION_POLICY"}),
            ("attention", {"SIGMA_OBLIGATION_ATTENTION"}),
            ("targeted", {"SIGMA_RESEARCH_CONTEXT_POLICY"}),
        ):
            env = arms[name].environment()
            self.assertEqual({key for key in env if env[key] != baseline[key]}, changed)
        with self.assertRaises(ValueError):
            Profile(schedule=True)
        with self.assertRaises(ValueError):
            Profile(auxiliary=True)
        combined = arms["combined_deterministic"].environment()
        auxiliary = arms["combined_auxiliary"].environment()
        self.assertEqual(
            {key for key in combined if combined[key] != auxiliary[key]},
            {"SIGMA_OBLIGATION_MODEL_CURATION"},
        )

    def test_validate_saved_arm(self):
        record = {"iteration_contract_version": CONTRACT_VERSION}
        profiles()["paired_control"].verify_saved(record)
        with self.assertRaises(ValueError):
            profiles()["iteration"].verify_saved(record)
        record["iteration_policy_version"] = "adaptive-v1"
        profiles()["iteration"].verify_saved(record)
        with self.assertRaises(ValueError):
            profiles()["paired_control"].verify_saved(record)

    def test_controls_and_arm_digest_must_match(self):
        controls = {
            "starting_sha256": "a" * 64,
            "source_snapshot_sha256": "b" * 64,
            "access_sha256": "c" * 64,
            "strategy_ids": ["a", "b", "c"],
            "model": "fixture",
            "effort": "medium",
            "hard_budget": {"calls": 12, "input_tokens": 100000, "cost_microusd": 1000},
            "review_rubric": RUBRIC_VERSION,
        }
        left = freeze_arm("paired_control", controls)
        right = freeze_arm("combined_deterministic", controls)
        validate_matched(left, right)
        self.assertEqual(left, freeze_arm("paired_control", controls))
        changed = deepcopy(right)
        changed["environment"]["SIGMA_OBLIGATION_MODEL_CURATION"] = "true"
        with self.assertRaises(ValueError):
            validate_matched(left, changed)
        controls["hard_budget"]["calls"] += 2
        with self.assertRaises(ValueError):
            validate_matched(left, freeze_arm("combined_deterministic", controls))


if __name__ == "__main__":
    unittest.main()
