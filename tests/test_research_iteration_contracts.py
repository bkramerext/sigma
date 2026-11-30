"""Provider-free tests for the extracted pure iteration policy."""

import ast
import os
import unittest
from dataclasses import FrozenInstanceError
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from research_sessions_part1 import investigation, setup, skeptic, wait_for

from sigma import research_sessions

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
            node
            for node in ast.walk(ast.parse(path.read_text()))
            if isinstance(node, (ast.Import, ast.ImportFrom))
        ]
        self.assertTrue(
            all(
                isinstance(node, ast.ImportFrom)
                and node.module in {"__future__", "dataclasses", "typing"}
                for node in imports
            )
        )


class ProductionBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_saved_dispatch_and_pair_through_real_worker(self):
        results = []
        with TemporaryDirectory() as directory:
            for profile in ("legacy-v1", "paired-v1"):
                path = Path(directory) / f"{profile}.sigma"
                view, strategy, credential, config = await setup(path)
                calls = []

                async def provider(record, role, context, timeout_seconds=None, step_id=None):
                    del timeout_seconds
                    saved = research_sessions._read(str(path), record["id"])
                    step = next(item for item in saved["steps"] if item["id"] == step_id)
                    self.assertEqual(saved["iteration_contract_version"], profile)
                    self.assertEqual(step["status"], "running")
                    calls.append((role, context["question"]))
                    if profile == "paired-v1":
                        self.assertEqual(step["iteration_dispatch"]["question"], context["question"])
                        self.assertEqual(step["iteration_dispatch"]["action_cycle"], 1)
                        # Changing the process default must not change this session.
                        os.environ["SIGMA_RESEARCH_ITERATION_CONTRACT"] = "legacy-v1"
                    else:
                        self.assertNotIn("iteration_dispatch", step)
                    output = investigation(1) if role == "investigator" else skeptic(1)
                    return output, {"input_tokens": 120, "output_tokens": 90}

                with (
                    patch.dict(os.environ, {"SIGMA_RESEARCH_ITERATION_CONTRACT": profile}),
                    patch.object(
                        research_sessions, "auth_context", new=AsyncMock(return_value=credential)
                    ),
                    patch.object(
                        research_sessions, "configuration", new=AsyncMock(return_value=config)
                    ),
                    patch.object(research_sessions, "_call", new=AsyncMock(side_effect=provider)),
                    patch.object(research_sessions, "execution_capabilities", return_value=[]),
                ):
                    session = await research_sessions.start_session(
                        str(path),
                        strategy.id,
                        str(uuid4()),
                        view.project.id,
                        credential["identity"],
                        session_settings={"turn_limit": 1, "supervisor_mode": "none"},
                    )
                    await wait_for(path, session["id"])
                    saved = research_sessions._read(str(path), session["id"])
                self.assertEqual(saved["iteration_contract_version"], profile)
                self.assertEqual(saved["status"], "ended")
                self.assertEqual([role for role, _ in calls], ["investigator", "skeptic"])
                self.assertEqual(saved["calls_used"], 2)
                self.assertEqual(len(saved["artifacts"]), 1)
                artifact = saved["artifacts"][0]
                if profile == "paired-v1":
                    checkpoint = artifact["iteration_checkpoint"]
                    self.assertEqual(checkpoint["investigator_step_id"], saved["steps"][0]["id"])
                    self.assertEqual(checkpoint["skeptic_step_id"], saved["steps"][1]["id"])
                    self.assertEqual(checkpoint["next_question"], artifact["next_question"])
                    self.assertEqual(checkpoint["decision"], artifact["coordinator_decision"])
                else:
                    self.assertNotIn("iteration_checkpoint", artifact)
                results.append((calls, artifact["coordinator_decision"], artifact["next_question"]))
        self.assertEqual(results[0], results[1])


if __name__ == "__main__":
    unittest.main()
