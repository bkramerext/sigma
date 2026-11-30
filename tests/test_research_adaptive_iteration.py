"""Provider-free policy tests; production integration remains in #978."""

import unittest

from sigma.research_adaptive_iteration import (
    AdaptivePolicy,
    IterationObservation,
    Opportunity,
    PriorAttempt,
)
from sigma.research_iteration import (
    AcceptedRole,
    CandidateAction,
    PairObservation,
    ReopeningCondition,
    Scope,
)


class AdaptivePolicyTests(unittest.TestCase):
    def setUp(self):
        self.scope = Scope("session", "strategy", 2)
        self.pair = PairObservation(
            self.scope,
            AcceptedRole(self.scope, "investigator", "i2"),
            AcceptedRole(self.scope, "skeptic", "s2"),
        )

    def candidate(self, mode, question, *, source="s2", condition="same", dependency=None):
        return Opportunity(
            CandidateAction(self.scope, source, mode, question, dependency),
            "Concrete unresolved research step",
            "An independently checkable result",
            condition,
        )

    def observation(self, candidates, attempts=(), blocked=(), *, redirect=False, objective=False):
        return IterationObservation(
            self.pair, tuple(candidates), tuple(attempts), tuple(blocked), objective, "same", redirect
        )

    def test_deepen_before_reframe_without_stagnation(self):
        deepen = self.candidate("deepen", "Complete the bound")
        reframe = self.candidate("reframe", "Use a different recurrence", source="i2")
        result = AdaptivePolicy().propose(self.observation([deepen, reframe]))
        self.assertEqual(result.selected, deepen)

    def test_discriminating_check_before_routine_deepening(self):
        deepen = self.candidate("deepen", "Extend the bound")
        test = self.candidate("discriminate", "Compute both predictions at n=3")
        self.assertEqual(AdaptivePolicy().propose(self.observation([deepen, test])).selected, test)

    def test_repeated_question_yields_to_distinct_alternative(self):
        repeated = self.candidate("deepen", "Check the same bound")
        alternative = self.candidate("reframe", "Construct a counterexample", source="i2")
        prior = PriorAttempt(repeated.identity, "stalled")
        result = AdaptivePolicy().propose(self.observation([repeated, alternative], [prior]))
        self.assertEqual(result.selected, alternative)
        self.assertEqual(result.reviews[0].disposition, "repeated")
        changed = self.candidate("deepen", "Check the same bound", condition="new-source")
        self.assertEqual(
            AdaptivePolicy().propose(self.observation([changed], [prior])).selected, changed
        )

    def test_blocked_dependency_defers_and_changed_condition_reopens(self):
        old = ReopeningCondition("source-a", "missing", "Obtain the missing primary source")
        candidate = self.candidate("acquire", "Read source A", dependency=old)
        result = AdaptivePolicy().propose(self.observation([candidate], blocked=[old]))
        self.assertIsNone(result.selected)
        self.assertEqual(result.terminal_reason, "evidence_unavailable")
        self.assertEqual(result.reopening, old)
        new = ReopeningCondition("source-a", "new-version", "Obtain the revised source")
        reopened = self.candidate("acquire", "Read source A", dependency=new)
        self.assertEqual(
            AdaptivePolicy().propose(self.observation([reopened], blocked=[old])).selected, reopened
        )

    def test_answered_and_exhausted_are_not_scientific_closure(self):
        candidate = self.candidate("challenge", "Test boundary A")
        prior = PriorAttempt(candidate.identity, "answered")
        result = AdaptivePolicy().propose(self.observation([candidate], [prior]))
        self.assertIsNone(result.selected)
        self.assertEqual(result.terminal_reason, "exhausted")
        self.assertEqual(result.reviews[0].disposition, "answered")
        self.assertEqual(
            AdaptivePolicy().propose(self.observation([], objective=True)).terminal_reason,
            "objective_reported",
        )

    def test_caps_and_foreign_source(self):
        foreign = self.candidate("deepen", "Check limit", source="foreign")
        with self.assertRaises(ValueError):
            self.observation([foreign])
        candidates = [self.candidate("deepen", f"Test {n}") for n in range(7)]
        with self.assertRaises(ValueError):
            AdaptivePolicy().propose(self.observation(candidates))


if __name__ == "__main__":
    unittest.main()
