"""Provider-free policy and checkpoint adapter tests for #978."""

import asyncio
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from research_sessions_part1 import (
    REAL_CLIENT,
    investigation,
    provider_response,
    setup,
    skeptic,
    wait_for,
)
from test_research_iteration_contracts import SUPERVISOR_RESPONSE

from sigma import chat, research_sessions
from sigma.research_adaptive_iteration import (
    AdaptivePolicy,
    IterationObservation,
    Opportunity,
    PriorAttempt,
)
from sigma.research_adaptive_iteration_records import build_checkpoint, policy_config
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
            original.identity, "answered", "strategy", original.action.question, "same"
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
            original.identity, "answered", "another-strategy", original.action.question, "same"
        )
        self.assertEqual(
            policy.propose(self.observation([equivalent], [foreign])).selected, equivalent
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

    def test_caps_and_foreign_source(self):
        foreign = self.candidate("deepen", "Check limit", source="foreign")
        with self.assertRaises(ValueError):
            self.observation([foreign])
        candidates = [self.candidate("deepen", f"Test {n}") for n in range(7)]
        with self.assertRaises(ValueError):
            AdaptivePolicy().propose(self.observation(candidates))


class AdaptiveProductionTests(unittest.IsolatedAsyncioTestCase):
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
                context = json.loads(payload["input"])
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
                [(cycle, role) for cycle, role, _ in calls],
                [(cycle, role) for cycle in range(1, 4) for role in ("investigator", "skeptic")],
            )
            self.assertEqual(calls[2][2], repeated)
            self.assertEqual(calls[4][2], alternative)
            self.assertEqual(len(final["artifacts"]), 3)
            self.assertEqual(final["artifacts"][1]["iteration_checkpoint"]["proposal"], pending)
            self.assertEqual(final["calls_used"], 9)
            self.assertEqual(
                final["artifacts"][1]["skeptic_output"]["next_question"], paraphrase
            )


if __name__ == "__main__":
    unittest.main()
