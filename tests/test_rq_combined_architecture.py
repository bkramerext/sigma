"""Integrated deterministic architecture replay through the real paired worker.

The mock provider reacts to actual selected questions; these assertions concern
behavior and provenance, not measured research quality or scientific validity.
"""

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
from test_research_obligation_attention import row

from sigma import research_sessions as sessions
from sigma.projects import create_strategy
from sigma.rq_architecture_profiles import profiles


class CombinedArchitectureTests(unittest.IsolatedAsyncioTestCase):
    async def test_combined_profile_three_strategy_dispatch(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "integrated.sigma"
            view, first, credential, config = await setup(path)
            second = create_strategy(
                path, "Spectral route", "Derive a spectral determinant."
            ).project.strategies[-1]
            third = create_strategy(
                path, "Coloring route", "Examine a cyclotomic discriminator."
            ).project.strategies[-1]
            repeated = "Check the spectral determinant boundary"
            alternative = "Construct an independent spectral determinant counterexample family"
            blocked = "Evaluate the cyclotomic discriminator"
            request_spec = {"kind": "historical_query", "target": "cyclotomic discriminator"}
            profile = profiles()["combined_deterministic"]
            ledger = [
                row(
                    identifier,
                    strategy_id=first.id,
                    text=description,
                    source_refs=[
                        {
                            "project_id": view.project.id,
                            "strategy_id": first.id,
                            "artifact_id": f"source-{identifier}",
                        }
                    ],
                    kind=kind,
                    importance={"level": importance},
                )
                for identifier, description, kind, importance in (
                    (
                        "critical",
                        "Prove the necessary boundary assumption",
                        "substantive",
                        "objective_blocking",
                    ),
                    (
                        "admin",
                        "Routine formatting reminder",
                        "administrative",
                        "nonblocking_followup",
                    ),
                    ("alias-a", "Check whether x is finite", "substantive", "undetermined"),
                    ("alias-b", "Verify whether x is finite", "substantive", "undetermined"),
                )
            ]
            requests = {}

            async def handler(request):
                payload = json.loads(request.content)
                context = json.loads(payload["input"])
                role = payload["text"]["format"]["name"].removeprefix("research_")
                strategy = context["strategy"]["id"]
                cycle = context["cycle"]
                self.assertNotIn((strategy, role, cycle), requests)
                requests[(strategy, role, cycle)] = (context, len(request.content))
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                output["next_opportunities"] = []
                output["context_requests"] = []
                if role == "investigator":
                    if strategy in (first.id, second.id):
                        output["claim"] = "A spectral determinant has a candidate consequence."
                        output["method"] = "Analyze the spectral determinant."
                        output["assumptions"] = ["Fixed recurrence assumption"]
                    if strategy == first.id and cycle == 2:
                        output["next_opportunities"] = [
                            {
                                "mode": "reframe",
                                "question": alternative,
                                "reason": "The repeated boundary direction is stalled.",
                                "expected_progress": "An independent family of examples",
                                "dependency_request_id": None,
                            }
                        ]
                    if strategy == third.id and cycle == 1:
                        output["claim"] = "A cyclotomic discriminator has a local consequence."
                        output["method"] = "Derive a cyclotomic discriminator."
                        output["context_requests"] = [request_spec]
                else:
                    output["prior_opportunity_outcome"] = None
                    if strategy in (first.id, second.id):
                        output["assumptions_reviewed"] = ["Fixed recurrence assumption"]
                    if strategy == first.id and cycle <= 2:
                        output["next_question"] = repeated
                        if cycle == 2:
                            previous = context["adaptive_iteration"]["previous_opportunity"]
                            output["prior_opportunity_outcome"] = {
                                "candidate_id": previous["candidate_id"],
                                "outcome": "stalled",
                                "rationale": "No new result from the repeated boundary test",
                            }
                    elif strategy == third.id:
                        output["next_question"] = ""
                        if cycle == 1:
                            result = next(
                                item
                                for item in context["context_retrieval_results"]
                                if item["target"] == request_spec["target"]
                            )
                            self.assertNotEqual(result["dependency_outcome"], "delivered")
                            output["next_question"] = blocked
                            output["context_requests"] = [request_spec]
                            output["next_opportunities"] = [
                                {
                                    "mode": "acquire",
                                    "question": blocked,
                                    "reason": "A specific historical argument is required",
                                    "expected_progress": "A grounded source-specific test",
                                    "dependency_request_id": result["request_id"],
                                }
                            ]
                    elif strategy == second.id and cycle == 1:
                        output["next_question"] = "Derive a fresh spectral determinant consequence"
                return httpx.Response(200, json=provider_response(output))

            with (
                patch.dict(os.environ, profile.environment()),
                patch.object(sessions, "auth_context", new=AsyncMock(return_value=credential)),
                patch.object(sessions, "configuration", new=AsyncMock(return_value=config)),
                patch.object(
                    sessions,
                    "_prior_session_obligations_index",
                    return_value=(ledger, 0, [], {}, {}, {}),
                ),
                patch(
                    "sigma.research_sessions.httpx.AsyncClient",
                    side_effect=lambda **kwargs: REAL_CLIENT(
                        transport=httpx.MockTransport(handler), **kwargs
                    ),
                ),
                patch.object(sessions, "execution_capabilities", return_value=[]),
            ):
                started = await sessions.start_session(
                    str(path),
                    first.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                    strategy_ids=[first.id, second.id, third.id],
                    session_settings={"turn_limit": 3, "supervisor_mode": "none"},
                )
                await wait_for(path, started["id"])
                saved = sessions._read(str(path), started["id"])

            profile.verify_saved(saved)
            self.assertEqual(saved["status"], "ended", saved.get("message"))
            self.assertEqual(saved["prior_session_obligations"], ledger)
            initial = requests[(first.id, "investigator", 1)][0]
            ids = [item["obligation_id"] for item in initial["obligation_ledger"]]
            self.assertIn("critical", ids)
            self.assertIn("alias-a", ids)
            self.assertNotIn("alias-b", ids)
            self.assertNotIn("admin", ids)
            self.assertEqual(requests[(first.id, "investigator", 2)][0]["question"], repeated)
            self.assertEqual(requests[(first.id, "investigator", 3)][0]["question"], alternative)
            relevant = requests[(first.id, "investigator", 2)][0]["other_strategy_evidence"]
            self.assertEqual({item["strategy_id"] for item in relevant}, {second.id})
            second_question = requests[(second.id, "investigator", 2)][0]["question"]
            self.assertEqual(second_question, "Derive a fresh spectral determinant consequence")
            reopened = requests[(third.id, "investigator", 2)][0]
            self.assertEqual(reopened["question"], blocked)
            self.assertTrue(
                any(
                    item["target"] == request_spec["target"]
                    and item["dependency_outcome"] == "delivered"
                    for item in reopened["context_retrieval_results"]
                )
            )
            self.assertNotIn((third.id, "investigator", 3), requests)
            self.assertEqual(len(saved["artifacts"]), 8)
            self.assertEqual(len(requests), 16)
            self.assertEqual(len({artifact["id"] for artifact in saved["artifacts"]}), 8)
            for key, (_, byte_count) in requests.items():
                self.assertLessEqual(byte_count, sessions._agent_wire_guard_bytes(saved))
                step = next(
                    item
                    for item in saved["steps"]
                    if (item["strategy_id"], item["role"], item["cycle"]) == key
                )
                self.assertEqual(step["status"], "completed")
                self.assertEqual(step["provider_input_audit"]["request_body_bytes"], byte_count)


if __name__ == "__main__":
    unittest.main()
