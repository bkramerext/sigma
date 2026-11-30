"""Provider-free tests for the extracted pure iteration policy."""

import ast
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path

from sigma.research_iteration import (
    AcceptedRole,
    LegacyInput,
    LegacyPolicy,
    PairObservation,
    Scope,
    coordinate_decision,
)


class IterationContractTests(unittest.TestCase):
    def test_pure_policy_and_immutable_pair(self):
        scope = Scope("session", "strategy", 1)
        pair = PairObservation(
            scope,
            AcceptedRole(scope, "investigator", "investigator-step"),
            AcceptedRole(scope, "skeptic", "skeptic-step"),
        )
        observation = LegacyInput(
            pair, "continue", "recoverable_objection", "Check boundary", (), 4, 2, 8
        )
        proposal = LegacyPolicy().propose(observation)
        self.assertEqual((proposal.decision, proposal.question), ("continue", "Check boundary"))
        with self.assertRaises(FrozenInstanceError):
            setattr(observation, "next_question", "changed")
        foreign = AcceptedRole(Scope("session", "other", 1), "skeptic", "other-step")
        with self.assertRaises(ValueError):
            PairObservation(scope, pair.investigator, foreign)

    def test_legacy_decision_cases(self):
        cases = [
            ("stop", "decisive_counterexample", "next", ("stop_decisive_counterexample", "")),
            ("stop", "productive_conclusion", "", ("stop_productive_conclusion", "")),
            ("continue", "decisive_counterexample", "next", ("continue", "next")),
            ("revise", "recoverable_objection", "", ("revise", "obligation")),
        ]
        for assessment, stop, question, expected in cases:
            self.assertEqual(
                coordinate_decision(assessment, stop, question, ("obligation",), 1, 4, 2, 8),
                expected,
            )
        self.assertEqual(
            coordinate_decision("continue", "", "next", (), 4, 4, 2, 8),
            ("stop_budget_exhausted", ""),
        )

    def test_policy_import_boundary(self):
        path = Path(__file__).resolve().parents[1] / "src/sigma/research_iteration.py"
        imports = [
            node for node in ast.walk(ast.parse(path.read_text())) if isinstance(node, ast.ImportFrom)
        ]
        self.assertTrue(all(node.module in {"__future__", "dataclasses", "typing"} for node in imports))


if __name__ == "__main__":
    unittest.main()
