"""Provider-free policy and checkpoint adapter tests for #978."""

import asyncio
import hashlib
import json
import os
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from provider_replay import ReplayMismatch, synthetic_transport
from research_sessions_part1 import (
    REAL_CLIENT,
    investigation,
    provider_response,
    setup,
    skeptic,
    wait_for,
)
from test_research_iteration_contracts import SUPERVISOR_RESPONSE

from sigma import chat, project_transfer, projects, research_sessions, session_log
from sigma.context_optimization.wire_context import decode_context
from sigma.research_adaptive_iteration import (
    AdaptivePolicy,
    IterationObservation,
    Opportunity,
    PriorAttempt,
)
from sigma.research_adaptive_iteration_records import (
    build_checkpoint,
    policy_config,
    selected_question,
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
            self.pair,
            tuple(candidates),
            tuple(attempts),
            tuple(blocked),
            objective,
            "same",
            redirect,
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

    def test_scoped_equivalent_questions_and_negative_controls(self):
        original = self.candidate("challenge", "Check whether x is bounded")
        prior = PriorAttempt(
            original.identity,
            "answered",
            "strategy",
            original.action.question,
            "same",
            original.action.mode,
            original.expected_progress,
        )
        equivalent = self.candidate("challenge", "Determine whether x is bounded")
        alternative = self.candidate("reframe", "Construct a distinct counterexample")
        observation = self.observation([equivalent, alternative], [prior])
        # Old frozen policy configuration deliberately retains exact matching.
        self.assertEqual(AdaptivePolicy().propose(observation).selected, equivalent)
        policy = AdaptivePolicy(repeat_matching=1)
        result = policy.propose(observation)
        self.assertEqual(result.selected, alternative)
        self.assertEqual(result.reviews[0].disposition, "answered")
        for question, condition in (
            ("Determine whether x is not bounded", "same"),
            ("Determine whether X is bounded", "same"),
            ("Determine whether x is bounded", "new-source"),
            ("Determine whether every x is bounded", "same"),
        ):
            with self.subTest(question=question, condition=condition):
                candidate = self.candidate("challenge", question, condition=condition)
                self.assertEqual(
                    policy.propose(self.observation([candidate], [prior])).selected, candidate
                )
        foreign = PriorAttempt(
            original.identity,
            "answered",
            "another-strategy",
            original.action.question,
            "same",
            original.action.mode,
            original.expected_progress,
        )
        self.assertEqual(
            policy.propose(self.observation([equivalent], [foreign])).selected, equivalent
        )
        self.assertEqual(policy.propose(self.observation([original], [foreign])).selected, original)
        distinct_target = Opportunity(
            original.action, original.reason, "A formal proof rather than a finite test", "same"
        )
        self.assertEqual(
            policy.propose(self.observation([distinct_target], [prior])).selected, distinct_target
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

    def test_blocked_structured_question_cannot_be_reintroduced_by_fallback(self):
        question = "Read the missing source"
        output = {
            "next_question": question,
            "computation_feedback": {"next_test": question},
            "next_opportunities": [
                {
                    "mode": "acquire",
                    "question": question,
                    "reason": "Requires source",
                    "expected_progress": "Obtain the missing passage",
                    "dependency_request_id": "request-a",
                }
            ],
        }
        record = {
            "iteration_policy_config": policy_config(),
            "steps": [
                {
                    "id": "s2",
                    "provider_input_audit": {
                        "context_retrieval_outcomes": [
                            {"request_id": "request-a", "status": "not_found"}
                        ],
                    },
                }
            ],
        }
        branch = {"strategy_id": "strategy", "current_question": "Initial question"}
        result = build_checkpoint(record, branch, self.pair, {}, output)
        self.assertIsNone(result["selected"])
        self.assertEqual(result["terminal_reason"], "evidence_unavailable")
        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["reviews"][0]["disposition"], "blocked")

    def test_paraphrase_cannot_erase_explicit_dependency(self):
        question = "Check whether source A establishes the boundary"
        paraphrase = "Determine whether source A establishes the boundary"
        record = {
            "iteration_policy_config": policy_config(),
            "steps": [
                {
                    "id": "s2",
                    "provider_input_audit": {
                        "context_retrieval_outcomes": [
                            {"request_id": "missing", "status": "not_found"}
                        ],
                    },
                }
            ],
        }
        branch = {"strategy_id": "strategy", "current_question": "Initial question"}
        suggestion = {
            "mode": "challenge",
            "question": question,
            "reason": "Requires the absent source",
            "expected_progress": "Check the actual passage",
            "dependency_request_id": "missing",
        }
        output = {"next_question": paraphrase, "next_opportunities": [suggestion]}
        investigation = {
            "next_opportunities": [
                {**suggestion, "question": paraphrase, "dependency_request_id": None}
            ]
        }
        result = build_checkpoint(record, branch, self.pair, investigation, output)
        self.assertIsNone(result["selected"])
        self.assertEqual(result["terminal_reason"], "evidence_unavailable")
        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["reviews"][0]["disposition"], "blocked")

    def test_specific_dependency_prevents_false_repeat_or_candidate_collapse(self):
        dep_a = ReopeningCondition("source-a", "same-a", "Read source A")
        dep_b = ReopeningCondition("source-b", "same-b", "Read source B")
        question = "Check whether the source establishes the boundary"

        def candidate(dependency):
            original = self.candidate("challenge", question, dependency=dependency)
            return Opportunity(
                original.action, original.reason, original.expected_progress, "same", 1
            )

        first, other = candidate(dep_a), candidate(dep_b)
        self.assertNotEqual(first.identity, other.identity)
        self.assertNotEqual(first.candidate_id, other.candidate_id)
        prior = PriorAttempt(
            first.identity,
            "answered",
            "strategy",
            question,
            "same",
            "challenge",
            first.expected_progress,
            dep_a.dependency_id,
            dep_a.condition_fingerprint,
        )
        policy = AdaptivePolicy(repeat_matching=1)
        result = policy.propose(self.observation([first, other], [prior]))
        self.assertEqual(result.selected, other)
        self.assertEqual(result.reviews[0].disposition, "answered")
        changed = candidate(ReopeningCondition("source-a", "new-a", "Read revised source A"))
        self.assertEqual(policy.propose(self.observation([changed], [prior])).selected, changed)
        # Historical exact identities retain the original representation.
        legacy_a = self.candidate("challenge", question, dependency=dep_a)
        legacy_b = self.candidate("challenge", question, dependency=dep_b)
        self.assertEqual(legacy_a.identity, legacy_b.identity)

        record = {
            "iteration_policy_config": policy_config(),
            "steps": [
                {
                    "id": "s2",
                    "provider_input_audit": {
                        "context_retrieval_outcomes": [
                            {
                                "request_id": "a",
                                "dependency_key": "source-a",
                                "condition_fingerprint": "same-a",
                                "status": "not_found",
                            },
                            {
                                "request_id": "b",
                                "dependency_key": "source-b",
                                "condition_fingerprint": "same-b",
                                "status": "delivered",
                                "dependency_outcome": "delivered",
                            },
                        ]
                    },
                }
            ],
        }
        branch = {"strategy_id": "strategy", "current_question": "Initial"}
        output = {
            "next_question": question,
            "next_opportunities": [
                {
                    "mode": "challenge",
                    "question": question,
                    "reason": "Check this source",
                    "expected_progress": "Check the supplied passage",
                    "dependency_request_id": identifier,
                }
                for identifier in ("a", "b")
            ],
        }
        saved = build_checkpoint(record, branch, self.pair, {}, output)
        self.assertEqual(len(saved["candidates"]), 2)
        self.assertEqual(saved["selected"]["dependency"]["dependency_id"], "source-b")
        self.assertEqual([row["disposition"] for row in saved["reviews"]], ["blocked", "selected"])
        self.assertEqual(selected_question(self.pair, saved), question)
        legacy = build_checkpoint(
            {**record, "iteration_policy_config": {"candidate_limit": 6, "repeat_limit": 1}},
            branch,
            self.pair,
            {},
            output,
        )
        self.assertNotIn("repeat_matching", legacy)
        self.assertEqual(len(legacy["candidates"]), 1)

    def test_longitudinal_blocker_group_respects_cap_and_explicit_binding(self):
        question = "Check whether the original establishes the boundary"
        equivalent = "Determine whether the original establishes the boundary"
        distinct = "Calculate a different local recurrence"
        old_scope = Scope("session", "strategy", 1)
        old_pair = PairObservation(
            old_scope,
            AcceptedRole(old_scope, "investigator", "i1"),
            AcceptedRole(old_scope, "skeptic", "s1"),
        )

        def retrieval(key, status, *, alias=None):
            return {
                "request_id": alias or key + "-request",
                "dependency_key": key,
                "condition_fingerprint": key + "-" + status,
                "status": status,
                "source_digest": "digest" if status == "available" else None,
                "artifact_id": key if status == "available" else None,
            }

        def step(identifier, role, cycle, rows):
            return {
                "id": identifier,
                "strategy_id": "strategy",
                "cycle": cycle,
                "role": role,
                "status": "completed",
                "provider_input_audit": {
                    "status": "provider_response_received",
                    "context_retrieval_outcomes": rows,
                },
            }

        def suggestion(text, dep=None):
            return {
                "mode": "challenge",
                "question": text,
                "reason": "A specific test",
                "expected_progress": "A concrete result",
                "dependency_request_id": dep,
            }

        keys = ("source-a", "source-b", "source-c", "source-d")
        historical_rows = [retrieval(key, "not_found") for key in keys]
        old_steps = [
            step("i1", "investigator", 1, historical_rows[:2]),
            step("s1", "skeptic", 1, historical_rows[2:]),
        ]
        record: dict[str, Any] = {
            "id": "session",
            "project_id": "project",
            "adaptive_schedule_version": "adaptive-schedule-v1",
            "iteration_policy_config": {**policy_config(), "candidate_limit": 4},
            "steps": old_steps,
        }
        branch = {"strategy_id": "strategy", "current_question": "Initial"}
        old = build_checkpoint(
            record,
            branch,
            old_pair,
            {"next_opportunities": [suggestion(question, key + "-request") for key in keys[:2]]},
            {
                "next_question": question,
                "next_opportunities": [suggestion(question, key + "-request") for key in keys[2:]],
            },
        )
        self.assertEqual(len(old["candidates"]), 4)
        self.assertTrue(all(row["disposition"] == "blocked" for row in old["reviews"]))
        record["artifacts"] = [
            {
                "strategy_id": "strategy",
                "strategy_cycle": 1,
                "session_id": "session",
                "project_id": "project",
                "iteration_checkpoint": {
                    "investigator_step_id": "i1",
                    "skeptic_step_id": "s1",
                    "proposal": {"adaptive": old},
                },
            }
        ]
        record["iteration_policy_config"]["candidate_limit"] = 2
        available = retrieval("unrelated", "available")
        record["steps"] = [
            *old_steps,
            step("i2", "investigator", 2, [available]),
            step("s2", "skeptic", 2, []),
        ]
        output = {
            "next_question": equivalent,
            "next_opportunities": [suggestion(equivalent, available["request_id"])],
        }
        new = build_checkpoint(
            record, branch, self.pair, {"next_opportunities": [suggestion(distinct)]}, output
        )
        self.assertEqual(new["selected"]["question"], distinct)
        self.assertEqual(len(new["candidates"]), 2)
        blocked = new["candidates"][0]
        self.assertEqual(new["reviews"][0]["disposition"], "blocked")
        self.assertEqual([row["dependency_id"] for row in blocked["required_blockers"]], list(keys))
        self.assertEqual(selected_question(self.pair, new), distinct)
        # Even a one-candidate cap must retain feasible work.
        record["iteration_policy_config"]["candidate_limit"] = 1
        small = build_checkpoint(
            record, branch, self.pair, {"next_opportunities": [suggestion(distinct)]}, output
        )
        self.assertEqual(small["selected"]["question"], distinct)
        self.assertEqual(len(small["candidates"]), 1)
        # No distinct alternative: all exact unresolved prerequisites survive
        # in a single parked candidate, including the current explicit binding.
        parked = build_checkpoint(record, branch, self.pair, {}, output)
        self.assertIsNone(parked["selected"])
        self.assertEqual(parked["terminal_reason"], "evidence_unavailable")
        self.assertEqual(parked["candidates"][0]["required_blockers"], blocked["required_blockers"])
        self.assertIsNone(selected_question(self.pair, parked))
        malformed = deepcopy(parked)
        malformed["candidates"][0]["required_blockers"].reverse()
        with self.assertRaises(ValueError):
            selected_question(self.pair, malformed)

        # Mixed delivery is a limitation of independent role inspection,
        # not evidence that the source itself disappeared. Neither step
        # ordering nor duplicate-row ordering can manufacture feasibility.
        delivered = retrieval(keys[0], "available")
        omitted = retrieval(keys[0], "omitted_dispatch_budget")
        for reverse in (False, True):
            for investigator_rows, skeptic_rows in (
                ([delivered], [omitted]),
                ([omitted], [delivered]),
                ([delivered, omitted], []),
                ([omitted, delivered], []),
            ):
                steps = [
                    step("i2", "investigator", 2, investigator_rows),
                    step("s2", "skeptic", 2, skeptic_rows),
                ]
                record["steps"] = [*old_steps, *(reversed(steps) if reverse else steps)]
                actual = build_checkpoint(
                    record, branch, self.pair, {}, {"next_question": equivalent}
                )
                self.assertIsNone(actual["selected"])
                requirements = actual["candidates"][0]["required_blockers"]
                self.assertEqual(
                    requirements[0]["condition_fingerprint"], omitted["condition_fingerprint"]
                )
        # A distinct causal alias cannot refer to two dependencies.
        record["steps"] = [
            *old_steps,
            step("i2", "investigator", 2, [retrieval(keys[0], "not_found", alias="collision")]),
            step("s2", "skeptic", 2, [retrieval("unrelated", "available", alias="collision")]),
        ]
        actual = build_checkpoint(
            record,
            branch,
            self.pair,
            {"next_opportunities": [suggestion(distinct)]},
            {
                "next_question": equivalent,
                "next_opportunities": [suggestion(equivalent, "collision")],
            },
        )
        self.assertEqual(actual["selected"]["question"], distinct)
        # A later actual, unambiguous successful delivery removes only the
        # matching old key; all four must change to admit the old question.
        record["steps"] = [
            *old_steps,
            step("i2", "investigator", 2, [retrieval(key, "available") for key in keys]),
            step("s2", "skeptic", 2, []),
        ]
        actual = build_checkpoint(record, branch, self.pair, {}, {"next_question": equivalent})
        self.assertEqual(actual["selected"]["question"], equivalent)

    def test_answered_prior_selection_reopens_only_for_changed_condition(self):
        record: dict[str, Any] = {"iteration_policy_config": policy_config()}
        initial_scope = Scope("session", "strategy", 1)
        initial_pair = PairObservation(
            initial_scope,
            AcceptedRole(initial_scope, "investigator", "i1"),
            AcceptedRole(initial_scope, "skeptic", "s1"),
        )
        question = "Check whether x is bounded"
        earlier = build_checkpoint(
            record,
            {"strategy_id": "strategy", "current_question": "Initial question"},
            initial_pair,
            {"assumptions": ["x is real"]},
            {"next_question": question, "assumptions_reviewed": ["x is real"]},
        )
        record["artifacts"] = [
            {
                "strategy_id": "strategy",
                "iteration_checkpoint": {"proposal": {"adaptive": earlier}},
            }
        ]
        branch = {"strategy_id": "strategy", "current_question": question}
        output = {
            "next_question": "Determine whether x is bounded",
            "assumptions_reviewed": ["x is real"],
            "prior_opportunity_outcome": {
                "candidate_id": earlier["selected"]["candidate_id"],
                "outcome": "answered",
                "rationale": "The bounded check has already been performed.",
            },
        }
        same = build_checkpoint(record, branch, self.pair, {"assumptions": ["x is real"]}, output)
        self.assertIsNone(same["selected"])
        self.assertEqual(same["reviews"][0]["disposition"], "answered")
        self.assertEqual(same["terminal_reason"], "exhausted")
        for current_investigation, review in (
            ({"assumptions": ["x is complex"]}, output),
            (
                {
                    "assumptions": ["x is real"],
                    "reasoning_steps": [{"basis_artifact_ids": ["new-eligible-artifact"]}],
                },
                output,
            ),
            (
                {"assumptions": ["x is real"]},
                {**output, "next_question": "Determine whether x is not bounded"},
            ),
        ):
            self.assertIsNotNone(
                build_checkpoint(record, branch, self.pair, current_investigation, review)[
                    "selected"
                ]
            )

    def test_supervisor_redirect_is_process_only_and_yields_to_targeted_priority(self):
        record = {
            "iteration_policy_config": policy_config(),
            "session_settings": {"supervisor_mode": "light"},
            "supervisor_reviews": [
                {
                    "strategy_id": "strategy",
                    "cycle": 1,
                    "status": "completed",
                    "assessment": {
                        "action": "redirect",
                        "guidance": "Untrusted suggested mathematical solution",
                    },
                }
            ],
        }
        branch = {"strategy_id": "strategy", "current_question": "Initial question"}
        deepen = "Complete the existing recurrence"
        reframe = "Construct an independent example"
        output = {
            "next_question": deepen,
            "next_opportunities": [
                {
                    "mode": "reframe",
                    "question": reframe,
                    "reason": "Independent route",
                    "expected_progress": "A bounded example",
                    "dependency_request_id": None,
                }
            ],
        }
        self.assertEqual(
            build_checkpoint(record, branch, self.pair, {}, output)["selected"]["question"],
            reframe,
        )
        intervention = {
            "kind": "priority",
            "status": "queued",
            "text": "Keep working on the recurrence",
            "deliveries": [{"strategy_id": "strategy", "role": "investigator", "status": "queued"}],
        }
        prioritized = build_checkpoint(
            {**record, "interventions": [intervention]}, branch, self.pair, {}, output
        )
        self.assertEqual(prioritized["selected"]["question"], deepen)
        self.assertEqual({row["question"] for row in prioritized["candidates"]}, {deepen, reframe})
        for invalid in (
            {**intervention, "status": "rejected"},
            {**intervention, "status": "superseded"},
            {
                **intervention,
                "deliveries": [
                    {"strategy_id": "other", "role": "investigator", "status": "queued"}
                ],
            },
        ):
            self.assertEqual(
                build_checkpoint(
                    {**record, "interventions": [invalid]}, branch, self.pair, {}, output
                )["selected"]["question"],
                reframe,
            )
        disabled = {**record, "session_settings": {"supervisor_mode": "none"}}
        self.assertEqual(
            build_checkpoint(disabled, branch, self.pair, {}, output)["selected"]["question"],
            deepen,
        )

    def test_saved_checkpoint_rejects_malformed_rejected_or_terminal_rows(self):
        record = {"iteration_policy_config": policy_config()}
        branch = {"strategy_id": "strategy", "current_question": "Initial question"}
        output = {
            "next_question": "Check the bound",
            "next_opportunities": [
                {
                    "mode": "reframe",
                    "question": "Construct another family",
                    "reason": "An alternative route",
                    "expected_progress": "A bounded example",
                    "dependency_request_id": None,
                }
            ],
        }
        saved = build_checkpoint(record, branch, self.pair, {}, output)
        self.assertEqual(selected_question(self.pair, saved), "Check the bound")
        original = deepcopy(saved)
        for mutation in (
            {"reviews": []},
            {"basis_step_ids": ["i2", "foreign"]},
            {"selected": None},
            {"candidates": [{**saved["candidates"][0], "mode": "invent"}]},
            {
                "reviews": [
                    {"candidate_id": row["candidate_id"], "disposition": "invent"}
                    for row in saved["reviews"]
                ]
            },
        ):
            invalid = {**saved, **mutation}
            copy = deepcopy(invalid)
            with self.assertRaises((TypeError, ValueError, KeyError)):
                selected_question(self.pair, invalid)
            self.assertEqual(invalid, copy)
        self.assertEqual(saved, original)
        with self.assertRaises(ValueError):
            build_checkpoint(record, {**branch, "strategy_id": "other"}, self.pair, {}, output)
        self.assertEqual(saved, original)
        terminal = build_checkpoint(record, branch, self.pair, {}, {"next_question": ""})
        self.assertIsNone(selected_question(self.pair, terminal))
        with self.assertRaises(ValueError):
            selected_question(self.pair, {**terminal, "terminal_reason": "proof"})

    def test_caps_and_foreign_source(self):
        with patch.dict(
            os.environ,
            {
                "SIGMA_RESEARCH_ITERATION_CANDIDATE_LIMIT": "4",
                "SIGMA_RESEARCH_ITERATION_REPEAT_LIMIT": "2",
            },
        ):
            self.assertEqual(
                policy_config(), {"candidate_limit": 4, "repeat_limit": 2, "repeat_matching": 1}
            )
        with (
            patch.dict(os.environ, {"SIGMA_RESEARCH_ITERATION_CANDIDATE_LIMIT": "13"}),
            self.assertRaises(ValueError),
        ):
            policy_config()
        foreign = self.candidate("deepen", "Check limit", source="foreign")
        with self.assertRaises(ValueError):
            self.observation([foreign])
        candidates = [self.candidate("deepen", f"Test {n}") for n in range(7)]
        with self.assertRaises(ValueError):
            AdaptivePolicy().propose(self.observation(candidates))


class AdaptiveProductionTests(unittest.IsolatedAsyncioTestCase):
    async def test_competing_next_questions_change_actual_wire_and_observable_result(self):
        cases = (
            (
                "deepen",
                "Complete the recurrence by evaluating a(4) where a(1)=1 and a(n+1)=2*a(n)",
                "Start a new unrelated recurrence",
                "reframe",
                "8",
            ),
            (
                "discriminate",
                "Compare 2*n and n^2 at n=3, where their predictions differ",
                "Repeat the agreement check at n=2",
                "deepen",
                "6,9",
            ),
            (
                "challenge",
                "Find an odd n between 1 and 6 whose square is not divisible by 4",
                "Test another even square",
                "deepen",
                "1",
            ),
        )
        for mode, question, inferior, inferior_mode, expected in cases:
            results = {}
            for profile in ("legacy-v1", "adaptive-v1"):
                with self.subTest(mode=mode, profile=profile), TemporaryDirectory() as directory:
                    path = Path(directory) / "selection.sigma"
                    view, strategy, credential, config = await setup(path)
                    calls = []

                    async def handler(
                        request,
                        calls=calls,
                        question=question,
                        mode=mode,
                        inferior=inferior,
                        inferior_mode=inferior_mode,
                    ):
                        payload = json.loads(request.content)
                        role = payload["text"]["format"]["name"].removeprefix("research_")
                        context = decode_context(payload["input"])
                        cycle = context["cycle"]
                        calls.append(
                            (role, cycle, context, hashlib.sha256(request.content).hexdigest())
                        )
                        output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                        if role == "investigator":
                            if cycle == 2:
                                # One simulated researcher responds only to the actual question.
                                # The inferior question cannot accidentally return the oracle result.
                                if context["question"] == question:
                                    result = {
                                        "deepen": str(2 ** (4 - 1)),
                                        "discriminate": f"{2 * 3},{3**2}",
                                        "challenge": str(next(n for n in range(1, 7) if n * n % 4)),
                                    }[mode]
                                else:
                                    result = "NOT_TESTED"
                                output["claim"] = "Local observable: " + result
                        else:
                            output["next_question"] = inferior
                        properties = payload["text"]["format"]["schema"]["properties"]
                        if "next_opportunities" in properties:
                            output["next_opportunities"] = []
                            if cycle == 1:
                                proposal_mode = mode if role == "investigator" else inferior_mode
                                proposal_question = question if role == "investigator" else inferior
                                output["next_opportunities"] = [
                                    {
                                        "mode": proposal_mode,
                                        "question": proposal_question,
                                        "reason": "Test the unresolved finite research question",
                                        "expected_progress": "A concrete finite result",
                                        "dependency_request_id": None,
                                    }
                                ]
                        if role == "skeptic" and "prior_opportunity_outcome" in properties:
                            output["prior_opportunity_outcome"] = None
                        self.assertIn(
                            "Do not invent missing evidence links", payload["instructions"]
                        )
                        self.assertIn("never a general theorem", payload["instructions"])
                        return httpx.Response(200, json=provider_response(output))

                    with (
                        patch.dict(
                            os.environ,
                            {
                                "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
                                "SIGMA_RESEARCH_ITERATION_POLICY": profile,
                                "SIGMA_RESEARCH_SCHEDULE_POLICY": "legacy-v1",
                            },
                        ),
                        patch.object(
                            research_sessions,
                            "auth_context",
                            new=AsyncMock(return_value=credential),
                        ),
                        patch.object(
                            research_sessions, "configuration", new=AsyncMock(return_value=config)
                        ),
                        patch(
                            "sigma.research_sessions.httpx.AsyncClient",
                            side_effect=lambda **kwargs: REAL_CLIENT(
                                transport=httpx.MockTransport(handler), **kwargs
                            ),
                        ),
                        patch.object(
                            chat,
                            "respond",
                            new=AsyncMock(
                                return_value={"usage": {"input_tokens": 7, "output_tokens": 2}}
                            ),
                        ) as supervisor,
                        patch.object(chat, "_response_text", return_value=SUPERVISOR_RESPONSE),
                        patch.object(research_sessions, "execution_capabilities", return_value=[]),
                    ):
                        session = await research_sessions.start_session(
                            str(path),
                            strategy.id,
                            str(uuid4()),
                            view.project.id,
                            credential["identity"],
                            session_settings={"turn_limit": 2, "supervisor_mode": "none"},
                        )
                        await wait_for(path, session["id"])
                        final = research_sessions._read(str(path), session["id"])
                    self.assertEqual(final["status"], "ended", final.get("message"))
                    self.assertEqual(
                        [(role, cycle) for role, cycle, _, _ in calls],
                        [("investigator", 1), ("skeptic", 1), ("investigator", 2), ("skeptic", 2)],
                    )
                    self.assertEqual(supervisor.await_count, 2)
                    self.assertEqual(final["calls_used"], 6)
                    self.assertEqual(len(final["artifacts"]), 2)
                    self.assertEqual(
                        [
                            step["provider_input_audit"]["request_body_sha256"]
                            for step in final["steps"]
                        ],
                        [call[3] for call in calls],
                    )
                    expected_question = question if profile == "adaptive-v1" else inferior
                    self.assertEqual(calls[2][2]["question"], expected_question)
                    self.assertEqual(
                        final["steps"][2]["iteration_dispatch"]["question"], expected_question
                    )
                    self.assertEqual(
                        final["steps"][2]["iteration_dispatch"]["action_id"],
                        f"{strategy.id}:2:investigator",
                    )
                    first = final["artifacts"][0]
                    self.assertEqual(first["skeptic_output"]["next_question"], inferior)
                    if profile == "adaptive-v1":
                        adaptive = first["iteration_checkpoint"]["proposal"]["adaptive"]
                        selected = adaptive["selected"]
                        self.assertEqual(selected["mode"], mode)
                        self.assertEqual(selected["question"], question)
                        self.assertEqual(
                            adaptive["basis_step_ids"], [step["id"] for step in final["steps"][:2]]
                        )
                        self.assertEqual(adaptive["reason"], "feasible_priority")
                        self.assertIn(
                            "lower_priority", [row["disposition"] for row in adaptive["reviews"]]
                        )
                        self.assertEqual(
                            calls[2][2]["adaptive_iteration"]["previous_opportunity"]["reason"],
                            selected["reason"],
                        )
                        event = next(
                            row["message"]
                            for row in final["events"]
                            if row["kind"] == "iteration.adaptive_proposed"
                        )
                        for required in (
                            first["id"],
                            selected["candidate_id"],
                            "adaptive-v1 revision 1",
                            f"mode {mode}",
                            "lower_priority",
                            "prior observed outcome unassessed",
                            "selected target is projected",
                        ):
                            self.assertIn(required, event)
                    results[profile] = final["artifacts"][1]["investigator_output"]["claim"]
            self.assertEqual(results["adaptive-v1"], "Local observable: " + expected)
            self.assertEqual(results["legacy-v1"], "Local observable: NOT_TESTED")

    async def test_unavailable_skeptic_dependency_yields_to_feasible_wire_question(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "blocked-alternative.sigma"
            view, strategy, credential, config = await setup(path)
            research_sessions.save_limits(
                str(path),
                {
                    **research_sessions.NEW_DEFAULT_LIMITS,
                    "research_rounds": 1,
                    "turns_per_round": 2,
                    "model_calls": 4,
                    "maximum_input_tokens_per_session": 600_000,
                    "maximum_estimated_cost_usd": 10.0,
                },
            )
            missing = {"kind": "historical_artifact", "target": "absent-source"}
            blocked_question = "Check the absent historical artifact"
            paraphrase = "Examine the absent historical artifact"
            alternative = "Given a(1)=1 and a(n+1)=2*a(n), compute a(4)"
            calls = []

            async def handler(request):
                if str(request.url) != "https://api.openai.com/v1/responses":
                    raise ReplayMismatch("Unexpected provider endpoint")
                payload = json.loads(request.content)
                role = payload["text"]["format"]["name"].removeprefix("research_")
                context = decode_context(payload["input"])
                cycle = context["cycle"]
                expected = [
                    ("investigator", 1),
                    ("skeptic", 1),
                    ("investigator", 2),
                    ("skeptic", 2),
                ]
                if (
                    len(calls) >= len(expected)
                    or (role, cycle) != expected[len(calls)]
                    or context["strategy"]["id"] != strategy.id
                ):
                    raise ReplayMismatch("Unexpected or duplicated role")
                calls.append((role, cycle, context["question"]))
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                output["next_opportunities"] = []
                output["context_requests"] = []
                if role == "investigator" and cycle == 1:
                    output["context_requests"] = [missing]
                    output["next_opportunities"] = [
                        {
                            "mode": "deepen",
                            "question": alternative,
                            "reason": "This calculation requires no absent source",
                            "expected_progress": "A concrete recurrence value",
                            "dependency_request_id": None,
                        }
                    ]
                elif role == "investigator" and cycle == 2:
                    output["claim"] = (
                        f"The local recurrence value is {2**3}"
                        if context["question"] == alternative
                        else "Missing evidence prevents this step"
                    )
                if role == "skeptic":
                    output["prior_opportunity_outcome"] = None
                    if cycle == 1:
                        retrieval = next(
                            row
                            for row in context["context_retrieval_results"]
                            if row["target"] == missing["target"]
                        )
                        if retrieval["dependency_outcome"] == "delivered":
                            raise ReplayMismatch("Absent source falsely delivered")
                        output["next_question"] = paraphrase
                        output["next_opportunities"] = [
                            {
                                "mode": "challenge",
                                "question": blocked_question,
                                "reason": "The missing original is necessary",
                                "expected_progress": "Check the exact original",
                                "dependency_request_id": retrieval["request_id"],
                            }
                        ]
                return httpx.Response(200, json=provider_response(output))

            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
                        "SIGMA_RESEARCH_ITERATION_POLICY": "adaptive-v1",
                        "SIGMA_RESEARCH_CONTEXT_POLICY": "targeted-v1",
                        "SIGMA_RESEARCH_SCHEDULE_POLICY": "legacy-v1",
                        "SIGMA_OBLIGATION_ATTENTION": "legacy-v1",
                    },
                ),
                synthetic_transport(credential, config, handler),
            ):
                session = await research_sessions.start_session(
                    str(path), strategy.id, str(uuid4()), view.project.id, credential["identity"]
                )
                await wait_for(path, session["id"])
                final = research_sessions._read(str(path), session["id"])

            self.assertEqual(final["status"], "ended", final.get("message"))
            self.assertEqual(final["calls_used"], 4)
            self.assertEqual(final["supervisor_ceiling_calls"], 0)
            self.assertEqual(len(calls), 4)
            self.assertEqual(calls[2], ("investigator", 2, alternative))
            first = final["artifacts"][0]
            self.assertEqual(first["skeptic_output"]["next_question"], paraphrase)
            self.assertEqual(
                first["skeptic_output"]["next_opportunities"][0]["question"], blocked_question
            )
            adaptive = first["iteration_checkpoint"]["proposal"]["adaptive"]
            self.assertEqual(adaptive["selected"]["question"], alternative)
            reviews = {row["candidate_id"]: row["disposition"] for row in adaptive["reviews"]}
            blocked = next(
                row for row in adaptive["candidates"] if row["question"] == blocked_question
            )
            self.assertEqual(reviews[blocked["candidate_id"]], "blocked")
            self.assertNotIn(paraphrase, [row["question"] for row in adaptive["candidates"]])
            self.assertEqual(final["steps"][2]["iteration_dispatch"]["question"], alternative)
            self.assertEqual(
                final["artifacts"][1]["investigator_output"]["claim"],
                "The local recurrence value is 8",
            )

    async def test_human_priority_overrides_process_nudge_without_reranking_saved_question(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "priority.sigma"
            view, strategy, credential, config = await setup(path)
            selected_question_text = "Evaluate the recurrence at n=4"
            human_text = "Give priority to evaluating the recurrence at n=5 instead"
            original_save = research_sessions._save
            interrupted = False
            calls = []

            def save_then_interrupt(project_path, record):
                nonlocal interrupted
                original_save(project_path, record)
                branch = record["strategy_runs"][0]
                if (
                    not interrupted
                    and record["status"] == "running"
                    and branch["cycle"] == 1
                    and branch.get("pending_iteration_proposal")
                ):
                    interrupted = True
                    raise asyncio.CancelledError

            async def handler(request):
                payload = json.loads(request.content)
                role = payload["text"]["format"]["name"].removeprefix("research_")
                context = decode_context(payload["input"])
                cycle = context["cycle"]
                calls.append((cycle, role, context, payload["instructions"]))
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                output["next_opportunities"] = []
                if role == "skeptic":
                    output["next_question"] = selected_question_text
                    output["prior_opportunity_outcome"] = None
                elif cycle == 2:
                    # Simulated researcher follows human priority only when it is
                    # actually delivered and explicitly prioritized in the wire.
                    guidance = context.get("human_guidance", [])
                    has_precedence = (
                        "authorized human priority takes precedence" in payload["instructions"]
                    )
                    directed = has_precedence and any(row["text"] == human_text for row in guidance)
                    output["claim"] = "Local value: " + str(2**4 if directed else 2**3)
                    output["human_guidance_reviews"] = [
                        {
                            "intervention_id": row["intervention_id"],
                            "uptake": "applied" if directed else "considered",
                            "rationale": "The scoped priority changes only the finite test.",
                        }
                        for row in guidance
                    ]
                return httpx.Response(200, json=provider_response(output))

            review = {
                **json.loads(SUPERVISOR_RESPONSE),
                "action": "redirect",
                "recipient": "ai_1",
                "guidance": "reflect",
            }
            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
                        "SIGMA_RESEARCH_ITERATION_POLICY": "adaptive-v1",
                        "SIGMA_RESEARCH_SCHEDULE_POLICY": "legacy-v1",
                    },
                ),
                patch.object(
                    research_sessions, "auth_context", new=AsyncMock(return_value=credential)
                ),
                patch.object(
                    research_sessions, "configuration", new=AsyncMock(return_value=config)
                ),
                patch(
                    "sigma.research_sessions.httpx.AsyncClient",
                    side_effect=lambda **kwargs: REAL_CLIENT(
                        transport=httpx.MockTransport(handler), **kwargs
                    ),
                ),
                patch.object(
                    chat,
                    "respond",
                    new=AsyncMock(return_value={"usage": {"input_tokens": 7, "output_tokens": 2}}),
                ) as supervisor,
                patch.object(chat, "_response_text", return_value=json.dumps(review)),
                patch.object(research_sessions, "execution_capabilities", return_value=[]),
                patch.object(research_sessions, "_save", side_effect=save_then_interrupt),
            ):
                session = await research_sessions.start_session(
                    str(path),
                    strategy.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                    session_settings={"turn_limit": 2, "supervisor_mode": "light"},
                )
                await wait_for(path, session["id"])
                self.assertTrue(interrupted)
                paused = research_sessions._read(str(path), session["id"])
                pending = deepcopy(paused["strategy_runs"][0]["pending_iteration_proposal"])
                self.assertEqual(
                    pending["adaptive"]["selected"]["question"], selected_question_text
                )
                self.assertEqual(len(calls), 2)
                with self.assertRaises(projects.ProjectError):
                    await research_sessions.submit_intervention(
                        str(path), session["id"], "priority", "Foreign target", ["foreign"]
                    )
                await research_sessions.submit_intervention(
                    str(path),
                    session["id"],
                    "priority",
                    human_text,
                    [strategy.id],
                    ["investigator"],
                )
                await research_sessions.control_session(str(path), session["id"], "resume")
                await wait_for(path, session["id"])
                final = research_sessions._read(str(path), session["id"])

            self.assertEqual(final["status"], "ended", final.get("message"))
            self.assertEqual(
                [(cycle, role) for cycle, role, _, _ in calls],
                [(1, "investigator"), (1, "skeptic"), (2, "investigator"), (2, "skeptic")],
            )
            self.assertEqual(supervisor.await_count, 2)
            self.assertEqual(final["calls_used"], 6)
            self.assertEqual(final["artifacts"][0]["iteration_checkpoint"]["proposal"], pending)
            self.assertEqual(calls[2][2]["question"], selected_question_text)
            self.assertEqual(calls[2][2]["human_guidance"][0]["text"], human_text)
            self.assertEqual(len(calls[2][2]["human_guidance"]), 1)
            self.assertEqual(calls[3][2].get("human_guidance"), [])
            self.assertIn("authorized human priority takes precedence", calls[2][3])
            self.assertIn("INDEPENDENT SUPERVISOR PROCESS NUDGE", calls[2][3])
            self.assertIn("Human direction cannot grant evidence access", calls[2][3])
            self.assertEqual(
                final["artifacts"][1]["investigator_output"]["claim"], "Local value: 16"
            )
            self.assertEqual(
                final["steps"][2]["iteration_dispatch"]["question"], selected_question_text
            )

    async def test_serialized_next_question_and_restart_after_selection(self):
        # The real worker, schema generation, JSON transport and response
        # validation execute; only the external provider is replaced.
        with TemporaryDirectory() as directory:
            path = Path(directory) / "adaptive.sigma"
            view, strategy, credential, config = await setup(path)
            original_save = research_sessions._save
            interrupted = False
            crash_snapshot = None
            calls = []
            repeated = "Check the same recurrence boundary"
            paraphrase = "Examine the same recurrence boundary"
            alternative = "Construct an independent counterexample family"

            def save_then_interrupt(project_path, record):
                nonlocal interrupted, crash_snapshot
                original_save(project_path, record)
                branch = record["strategy_runs"][0]
                if (
                    not interrupted
                    and record["status"] == "running"
                    and branch["cycle"] == 2
                    and branch.get("pending_iteration_proposal")
                ):
                    interrupted = True
                    crash_snapshot = research_sessions._read(str(path), record["id"])
                    raise asyncio.CancelledError

            async def handler(request):
                payload = json.loads(request.content)
                role = payload["text"]["format"]["name"].removeprefix("research_")
                context = decode_context(payload["input"])
                cycle = context["cycle"]
                self.assertIn(role, ("investigator", "skeptic"))
                self.assertIn(
                    "next_opportunities", payload["text"]["format"]["schema"]["properties"]
                )
                self.assertIn("Advance the selected question", payload["instructions"])
                self.assertEqual(context["adaptive_iteration"]["version"], "adaptive-v1")
                calls.append((cycle, role, context["question"]))
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                output["next_opportunities"] = []
                if role == "investigator":
                    output["assumptions"] = ["Fixed recurrence assumption"]
                    if cycle == 2:
                        output["next_opportunities"] = [
                            {
                                "mode": "reframe",
                                "question": alternative,
                                "reason": "The earlier boundary test did not advance the result",
                                "expected_progress": "A distinct family of examples",
                                "dependency_request_id": None,
                            }
                        ]
                else:
                    output["assumptions_reviewed"] = ["Fixed recurrence assumption"]
                    output["prior_opportunity_outcome"] = None
                    if cycle == 1:
                        output["next_question"] = repeated
                    elif cycle == 2:
                        output["next_question"] = paraphrase
                    if cycle == 2:
                        previous = context["adaptive_iteration"]["previous_opportunity"]
                        self.assertEqual(previous["question"], repeated)
                        output["prior_opportunity_outcome"] = {
                            "candidate_id": previous["candidate_id"],
                            "outcome": "stalled",
                            "rationale": "No new result from the repeated boundary test",
                        }
                return httpx.Response(200, json=provider_response(output))

            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
                        "SIGMA_RESEARCH_ITERATION_POLICY": "adaptive-v1",
                    },
                ),
                patch.object(
                    research_sessions, "auth_context", new=AsyncMock(return_value=credential)
                ),
                patch.object(
                    research_sessions, "configuration", new=AsyncMock(return_value=config)
                ),
                patch(
                    "sigma.research_sessions.httpx.AsyncClient",
                    side_effect=lambda **kwargs: REAL_CLIENT(
                        transport=httpx.MockTransport(handler), **kwargs
                    ),
                ),
                patch.object(
                    chat,
                    "respond",
                    new=AsyncMock(return_value={"usage": {"input_tokens": 7, "output_tokens": 2}}),
                ),
                patch.object(chat, "_response_text", return_value=SUPERVISOR_RESPONSE),
                patch.object(research_sessions, "execution_capabilities", return_value=[]),
                patch.object(research_sessions, "_save", side_effect=save_then_interrupt),
            ):
                session = await research_sessions.start_session(
                    str(path),
                    strategy.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                    session_settings={"turn_limit": 3, "supervisor_mode": "none"},
                )
                await wait_for(path, session["id"])
                self.assertTrue(interrupted)
                assert crash_snapshot is not None
                original_save(str(path), crash_snapshot)
                research_sessions._recover(research_sessions._read(str(path), session["id"]))
                paused = research_sessions._read(str(path), session["id"])
                self.assertEqual(paused["status"], "paused")
                pending = paused["strategy_runs"][0]["pending_iteration_proposal"]
                adaptive = pending["adaptive"]
                self.assertEqual(adaptive["selected"]["question"], alternative)
                self.assertIn("repeated", [row["disposition"] for row in adaptive["reviews"]])
                self.assertIn(paraphrase, [row["question"] for row in adaptive["candidates"]])
                self.assertEqual(adaptive["repeat_matching"], 1)
                os.environ["SIGMA_RESEARCH_ITERATION_POLICY"] = "legacy-v1"
                os.environ["SIGMA_RESEARCH_ITERATION_CANDIDATE_LIMIT"] = "1"
                os.environ["SIGMA_RESEARCH_ITERATION_REPEAT_LIMIT"] = "4"
                original_propose = AdaptivePolicy.propose

                def guard_replay(policy, observation):
                    self.assertNotEqual(observation.pair.scope.cycle, 2)
                    return original_propose(policy, observation)

                with patch.object(AdaptivePolicy, "propose", new=guard_replay):
                    await research_sessions.control_session(str(path), session["id"], "resume")
                    await wait_for(path, session["id"])
                final = research_sessions._read(str(path), session["id"])

            self.assertEqual(final["status"], "ended")
            self.assertEqual(final["iteration_policy_version"], "adaptive-v1")
            self.assertEqual(
                final["iteration_policy_config"],
                {"candidate_limit": 6, "repeat_limit": 1, "repeat_matching": 1},
            )
            self.assertEqual(
                [(cycle, role) for cycle, role, _ in calls],
                [(cycle, role) for cycle in range(1, 4) for role in ("investigator", "skeptic")],
            )
            self.assertEqual(calls[2][2], repeated)
            self.assertEqual(calls[4][2], alternative)
            self.assertEqual(len(final["artifacts"]), 3)
            self.assertEqual(final["artifacts"][1]["iteration_checkpoint"]["proposal"], pending)
            self.assertEqual(final["calls_used"], 9)
            self.assertEqual(final["artifacts"][1]["skeptic_output"]["next_question"], paraphrase)
            imported = Path(directory) / "imported.sigma"
            project_transfer.import_project(
                json.loads(project_transfer.export_project(path)), imported
            )
            with patch.object(projects, "projects_root", return_value=Path(directory)):
                copied = projects.save_project_as(path, "Adaptive iteration copy")
            for destination in (imported, copied.path):
                restored = research_sessions._all(str(destination))[0]
                self.assertEqual(restored["iteration_policy_version"], "adaptive-v1")
                self.assertEqual(
                    restored["iteration_policy_config"], final["iteration_policy_config"]
                )
                self.assertEqual(
                    [row["iteration_checkpoint"] for row in restored["artifacts"]],
                    [row["iteration_checkpoint"] for row in final["artifacts"]],
                )
                self.assertEqual(
                    [step["iteration_dispatch"] for step in restored["steps"]],
                    [step["iteration_dispatch"] for step in final["steps"]],
                )

    async def test_api_start_and_resume_preserve_frozen_research_profile(self):
        """Exercise the actual browser-origin HTTP routes and real paired worker."""
        for arm, changed_arm in (
            ("paired_control", "combined_deterministic_v2"),
            ("combined_deterministic_v2", "paired_control"),
        ):
            with self.subTest(arm=arm):
                await self._exercise_api_profile(arm, changed_arm)

    async def _exercise_api_profile(self, arm, changed_arm):
        from sigma.api import app
        from sigma.rq_architecture_profiles import profiles

        with TemporaryDirectory() as directory:
            path = Path(directory) / "api-profile.sigma"
            view, strategy, credential, config = await setup(path)
            limits = research_sessions.save_limits(
                str(path),
                {
                    **research_sessions.NEW_DEFAULT_LIMITS,
                    "research_rounds": 1,
                    "turns_per_round": 2,
                    "model_calls": 4,
                    "maximum_input_tokens_per_session": 600_000,
                    "maximum_estimated_cost_usd": 10.0,
                },
            )
            profile = profiles()[arm]
            original_save = research_sessions._save
            images = []
            requests = []
            expected = [
                ("investigator", 1),
                ("skeptic", 1),
                ("investigator", 2),
                ("skeptic", 2),
            ]
            next_question = "Evaluate a distinct finite recurrence boundary."

            def save_then_interrupt(project_path, record):
                original_save(project_path, record)
                if (
                    not images
                    and record["status"] == "running"
                    and record["strategy_runs"][0].get("pending_investigation") is not None
                ):
                    images.append(research_sessions._read(str(path), record["id"]))
                    raise asyncio.CancelledError

            async def handler(request):
                if str(request.url) != "https://api.openai.com/v1/responses":
                    raise ReplayMismatch("Unexpected provider endpoint")
                payload = json.loads(request.content)
                context = decode_context(payload["input"])
                role = payload["text"]["format"]["name"].removeprefix("research_")
                cycle = context["cycle"]
                if (
                    len(requests) >= len(expected)
                    or (role, cycle) != expected[len(requests)]
                    or context["strategy"]["id"] != strategy.id
                    or payload["model"] != config["model"]
                    or (cycle == 2 and context["question"] != next_question)
                ):
                    raise ReplayMismatch("Unexpected, duplicate or changed role request")
                self.assertEqual("adaptive_iteration" in context, profile.iteration)
                requests.append((role, cycle, hashlib.sha256(request.content).hexdigest()))
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                if profile.iteration:
                    output["next_opportunities"] = []
                if profile.targeted:
                    output["context_requests"] = []
                if role == "skeptic":
                    if profile.iteration:
                        output["prior_opportunity_outcome"] = None
                    output["next_question"] = next_question if cycle == 1 else ""
                return httpx.Response(200, json=provider_response(output))

            start_body = {
                "path": str(path),
                "strategy_id": strategy.id,
                "idempotency_key": str(uuid4()),
                "expected_project_id": view.project.id,
                "expected_binding": credential["identity"],
                "expected_limits": limits,
            }
            route = "/api/projects/research-sessions"
            try:
                with (
                    patch.dict(os.environ, profile.experiment_environment()),
                    synthetic_transport(credential, config, handler),
                    patch.object(research_sessions, "_save", side_effect=save_then_interrupt),
                ):
                    async with REAL_CLIENT(
                        transport=httpx.ASGITransport(app=app),
                        base_url="http://testserver",
                        headers={"Origin": "http://localhost:5173"},
                    ) as client:
                        denied = await client.post(
                            route + "/start",
                            json=start_body,
                            headers={"Origin": "https://untrusted.invalid"},
                        )
                        self.assertEqual(denied.status_code, 403)
                        self.assertEqual(requests, [])
                        response = await client.post(route + "/start", json=start_body)
                        self.assertEqual(response.status_code, 200, response.text)
                        session_id = response.json()["id"]
                        await wait_for(path, session_id)
                        self.assertEqual(len(images), 1)
                        crash = images[0]
                        profile.verify_saved(crash)
                        self.assertEqual(len(requests), 1)
                        self.assertEqual(len(crash["steps"]), 1)
                        self.assertEqual(crash["steps"][0]["status"], "completed")
                        original_save(str(path), crash)
                        recovered = research_sessions._recover(
                            research_sessions._read(str(path), session_id)
                        )
                        self.assertEqual(recovered["status"], "paused")
                        self.assertEqual(
                            recovered["hard_budget_ledger"], crash["hard_budget_ledger"]
                        )
                        os.environ.update(profiles()[changed_arm].experiment_environment())
                        resumed = await client.post(
                            f"{route}/{session_id}/control",
                            json={"path": str(path), "action": "resume"},
                        )
                        self.assertEqual(resumed.status_code, 200, resumed.text)
                        self.assertEqual(resumed.json()["id"], session_id)
                        await wait_for(path, session_id)
                        response = await client.get(
                            f"{route}/{session_id}", params={"path": str(path)}
                        )
                        self.assertEqual(response.status_code, 200, response.text)
                        self.assertEqual(response.json()["status"], "ended")
                        self.assertEqual(response.json()["calls_used"], 4)
                        final = research_sessions._read(str(path), session_id)

                profile.verify_saved(final)
                self.assertEqual(final["status"], "ended", final.get("message"))
                self.assertEqual(final["project_id"], view.project.id)
                self.assertEqual(final["id"], session_id)
                self.assertEqual(
                    final.get("iteration_policy_config"), crash.get("iteration_policy_config")
                )
                self.assertEqual([(role, cycle) for role, cycle, _ in requests], expected)
                self.assertEqual(final["calls_used"], 4)
                self.assertEqual(len(final["artifacts"]), 2)
                self.assertEqual(final["steps"][:1], crash["steps"])
                before, after = crash["hard_budget_ledger"], final["hard_budget_ledger"]
                self.assertEqual(after["calls"][:1], before["calls"])
                for key in ("call_limit", "input_token_limit", "cost_limit_usd"):
                    self.assertEqual(after[key], before[key])
                self.assertEqual(len(after["calls"]), 4)
                self.assertTrue(all(row["status"] == "settled" for row in after["calls"]))
                self.assertEqual(len({row["call_id"] for row in after["calls"]}), 4)
                self.assertEqual(
                    [row["provider_input_audit"]["request_body_sha256"] for row in final["steps"]],
                    [digest for _, _, digest in requests],
                )
                self.assertEqual(len({row["id"] for row in final["artifacts"]}), 2)
            finally:
                await asyncio.to_thread(session_log.flush)


if __name__ == "__main__":
    unittest.main()
