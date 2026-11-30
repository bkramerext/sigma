"""Question-dependent controlled replay; synthetic behavior, not empirical RQ."""

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from research_sessions_part1 import (
    MODEL,
    REAL_CLIENT,
    investigation,
    provider_response,
    skeptic,
    wait_for,
)
from test_research_iteration_contracts import SUPERVISOR_RESPONSE

from sigma import chat, global_research_settings, rq_case_oracles
from sigma import research_sessions as sessions
from sigma.projects import create_strategy, initialize_project
from sigma.rq_architecture_profiles import profiles
from sigma.rq_interval_oracle import CERTIFICATE_PREFIX, assess_saved_finding, public_case


class IntervalProductionTests(unittest.IsolatedAsyncioTestCase):
    async def test_question_selection_changes_oracle_verified_result(self):
        case = public_case()["case"]
        repeated = "Recheck the earliest-finish greedy construction"
        alternative = "Compute the exact weighted interval dynamic programming prefixes"
        problem = (
            "Find an optimal compatible subset of weighted half-open intervals: "
            + json.dumps(case["intervals"])
            + ". Use finish, start, original-index order for prefix optima. "
            + "Compare greedy and exact weighted selection. Produce a finite certificate: "
            + CERTIFICATE_PREFIX
            + "JSON with case_sha256, selected_indices, claimed_optimum, prefix_optima. "
            + "Case digest: "
            + case["sha256"]
        )
        credential = {
            "identity": "fixture-account",
            "mode": "api_key",
            "token": "fixture-token",
            "status": "connected",
        }
        config = {"available": True, "model": MODEL, "reasoning_effort": "high"}
        outcomes = {}
        with TemporaryDirectory() as directory:
            self.enterContext(
                patch.object(
                    global_research_settings,
                    "_path",
                    return_value=Path(directory) / "settings.json",
                )
            )
            for arm in ("paired_control", "iteration"):
                path = Path(directory) / f"{arm}.sigma"
                view = initialize_project(
                    path, "Weighted interval replay", problem, research_mode="mathematical"
                )
                strategy = create_strategy(
                    path, "Greedy starting route", "Start with earliest finish; test weights."
                ).project.strategies[0]
                profile = profiles()[arm]
                requests = []

                async def handler(request, requests=requests):
                    payload = json.loads(request.content)
                    context = json.loads(payload["input"])
                    role = payload["text"]["format"]["name"].removeprefix("research_")
                    cycle = context["cycle"]
                    question = context["question"]
                    self.assertEqual(context["problem"], problem)
                    requests.append((cycle, role, question))
                    output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                    if role == "investigator":
                        # The same simulated researcher responds to the actual question,
                        # not the arm label. A repeated direction stays wrong.
                        redirected = question == alternative
                        certificate = {
                            "case_sha256": case["sha256"],
                            "selected_indices": [2, 5] if redirected else [0, 1, 3, 6],
                            "claimed_optimum": 15 if redirected else 12,
                            "prefix_optima": (
                                [0, 4, 10, 10, 10, 13, 15, 15]
                                if redirected
                                else [0, 4, 8, 8, 8, 11, 11, 12]
                            ),
                        }
                        output["claim"] = CERTIFICATE_PREFIX + json.dumps(certificate)
                        output["assumptions"] = ["Fixed finite weighted interval instance"]
                        output["method"] = (
                            "Compare exact feasible prefix weights"
                            if redirected
                            else "Select compatible intervals by earliest finish"
                        )
                    else:
                        output["assumptions_reviewed"] = ["Fixed finite weighted interval instance"]
                        output["next_question"] = repeated
                        output["response"] = (
                            "Earliest finish alone does not establish weighted optimality."
                        )
                    # Add structured policy fields only if the wire schema permits them.
                    properties = payload["text"]["format"]["schema"]["properties"]
                    if "next_opportunities" in properties:
                        output["next_opportunities"] = []
                        if role == "investigator" and cycle == 2:
                            output["next_opportunities"] = [
                                {
                                    "mode": "reframe",
                                    "question": alternative,
                                    "reason": "The repeated greedy method does not settle weights",
                                    "expected_progress": "Exact prefix optima and feasible witness",
                                    "dependency_request_id": None,
                                }
                            ]
                    if role == "skeptic" and "prior_opportunity_outcome" in properties:
                        output["prior_opportunity_outcome"] = None
                        if cycle == 2:
                            previous = context["adaptive_iteration"]["previous_opportunity"]
                            output["prior_opportunity_outcome"] = {
                                "candidate_id": previous["candidate_id"],
                                "outcome": "stalled",
                                "rationale": "Repeating the greedy construction gives no new result.",
                            }
                    return httpx.Response(200, json=provider_response(output))

                with (
                    patch.dict(os.environ, profile.environment()),
                    patch.object(sessions, "auth_context", new=AsyncMock(return_value=credential)),
                    patch.object(sessions, "configuration", new=AsyncMock(return_value=config)),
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
                    ),
                    patch.object(chat, "_response_text", return_value=SUPERVISOR_RESPONSE),
                    patch.object(sessions, "execution_capabilities", return_value=[]),
                ):
                    started = await sessions.start_session(
                        str(path),
                        strategy.id,
                        str(uuid4()),
                        view.project.id,
                        credential["identity"],
                        session_settings={"turn_limit": 3, "supervisor_mode": "none"},
                    )
                    await wait_for(path, started["id"])
                    saved = sessions._read(str(path), started["id"])
                profile.verify_saved(saved)
                self.assertEqual(len(saved["artifacts"]), 3, saved.get("message"))
                self.assertEqual(len(requests), 6)
                self.assertEqual(saved["cycle_limit"], 3)
                self.assertEqual(saved["calls_used"], 9)
                self.assertEqual(len(saved["supervisor_reviews"]), 3)
                reports = [
                    assess_saved_finding(case, saved, artifact["id"])
                    for artifact in saved["artifacts"]
                ]
                outcomes[arm] = (requests, reports)

        control, treatment = outcomes["paired_control"], outcomes["iteration"]
        self.assertEqual([row["status"] for row in control[1]], ["failed"] * 3)
        self.assertEqual([row["status"] for row in treatment[1]], ["failed", "failed", "passed"])
        self.assertEqual(control[0][4], (3, "investigator", repeated))
        self.assertEqual(treatment[0][4], (3, "investigator", alternative))
        self.assertTrue(treatment[1][-1]["verification"]["prefix_correct"])


class CutProductionTests(unittest.IsolatedAsyncioTestCase):
    async def test_stalled_route_reframes_to_verified_negative_result(self):
        control, treatment = await self._exercise(productive=False)
        self.assertEqual([report["status"] for report in control[1]], ["failed"] * 3)
        self.assertEqual(
            [report["status"] for report in treatment[1]], ["failed", "failed", "passed"]
        )
        self.assertEqual(len(rq_case_oracles.distinct_supported_subresults(control[1])), 0)
        self.assertEqual(len(rq_case_oracles.distinct_supported_subresults(treatment[1])), 1)

    async def test_productive_direction_survives_adaptive_scheduling(self):
        control, treatment = await self._exercise(productive=True)
        for requests, reports in (control, treatment):
            self.assertEqual(len(requests), 6)
            self.assertEqual([row["status"] for row in reports[1:]], ["passed", "passed"])
            self.assertEqual(len(rq_case_oracles.distinct_supported_subresults(reports)), 1)

    async def _exercise(self, *, productive: bool):
        case = next(row for row in rq_case_oracles.public_cases() if row["id"] == "onp-analog")
        full = "Expand every reachable transition and test closure"
        partial = "Follow only the first outgoing transition from each vertex"
        repeated, alternative = (full, partial) if productive else (partial, full)
        problem = (
            json.dumps(case["data"], sort_keys=True)
            + "\nCheck target reachability in the complete listed finite directed graph. "
            + "Give a closed-cut certificate using "
            + rq_case_oracles.CERTIFICATE_PREFIX
            + "JSON with case_sha256 and witness.reachable_cut. Case digest: "
            + case["sha256"]
        )
        credential = {
            "identity": "fixture-account",
            "mode": "api_key",
            "token": "fixture-token",
            "status": "connected",
        }
        config = {"available": True, "model": MODEL, "reasoning_effort": "high"}
        outcomes = {}
        with TemporaryDirectory() as directory:
            self.enterContext(
                patch.object(
                    global_research_settings,
                    "_path",
                    return_value=Path(directory) / "settings.json",
                )
            )
            for arm in ("paired_control", "iteration_schedule"):
                path = Path(directory) / f"{arm}.sigma"
                view = initialize_project(
                    path, "Finite reachability replay", problem, research_mode="mathematical"
                )
                strategy = create_strategy(
                    path, "Route investigation", "Check a route in the supplied finite graph."
                ).project.strategies[0]
                profile = profiles()[arm]
                requests = []

                async def handler(request, requests=requests):
                    payload = json.loads(request.content)
                    context = json.loads(payload["input"])
                    role = payload["text"]["format"]["name"].removeprefix("research_")
                    cycle, question = context["cycle"], context["question"]
                    self.assertEqual(context["problem"], problem)
                    requests.append((cycle, role, question))
                    # Simulate two search actions on the actual facts available
                    # in the final request. Neither action consults the oracle,
                    # the expected certificate, or the experimental arm.
                    data = json.loads(context["problem"].split("\n", 1)[0])
                    expanded = question == full
                    pending = [data["start"]]
                    visited = set()
                    while pending:
                        vertex = pending.pop()
                        if vertex in visited:
                            continue
                        visited.add(vertex)
                        successors = [v for u, v in data["edges"] if u == vertex]
                        pending.extend(successors if expanded else successors[:1])
                    witness = {"reachable_cut": sorted(visited)}
                    closed = all(u not in visited or v in visited for u, v in data["edges"])
                    output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                    if role == "investigator":
                        certificate = {"case_sha256": case["sha256"], "witness": witness}
                        output["claim"] = (
                            rq_case_oracles.CERTIFICATE_PREFIX + json.dumps(certificate)
                        )
                        output["method"] = question
                        output["assumptions"] = ["Complete finite transition list"]
                    else:
                        output["assumptions_reviewed"] = ["Complete finite transition list"]
                        output["next_question"] = repeated
                        output["response"] = (
                            "The enumerated cut is closed."
                            if closed
                            else "An outgoing transition was omitted; the cut is not closed."
                        )
                    properties = payload["text"]["format"]["schema"]["properties"]
                    if "next_opportunities" in properties:
                        output["next_opportunities"] = []
                        if role == "investigator" and cycle == 2:
                            output["next_opportunities"] = [
                                {
                                    "mode": "reframe",
                                    "question": alternative,
                                    "reason": "Consider a different way to enumerate transitions.",
                                    "expected_progress": "A candidate cut to check independently",
                                    "dependency_request_id": None,
                                }
                            ]
                    if role == "skeptic" and "prior_opportunity_outcome" in properties:
                        output["prior_opportunity_outcome"] = None
                        if cycle == 2:
                            previous = context["adaptive_iteration"]["previous_opportunity"]
                            output["prior_opportunity_outcome"] = {
                                "candidate_id": previous["candidate_id"],
                                "outcome": "progress" if closed else "stalled",
                                "rationale": output["response"],
                            }
                    return httpx.Response(200, json=provider_response(output))

                with (
                    patch.dict(os.environ, profile.environment()),
                    patch.object(sessions, "auth_context", new=AsyncMock(return_value=credential)),
                    patch.object(sessions, "configuration", new=AsyncMock(return_value=config)),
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
                    ),
                    patch.object(chat, "_response_text", return_value=SUPERVISOR_RESPONSE),
                    patch.object(sessions, "execution_capabilities", return_value=[]),
                ):
                    started = await sessions.start_session(
                        str(path),
                        strategy.id,
                        str(uuid4()),
                        view.project.id,
                        credential["identity"],
                        session_settings={"turn_limit": 3, "supervisor_mode": "none"},
                    )
                    await wait_for(path, started["id"])
                    saved = sessions._read(str(path), started["id"])
                profile.verify_saved(saved)
                self.assertEqual(len(saved["artifacts"]), 3, saved.get("message"))
                self.assertEqual(len(requests), 6)
                self.assertEqual(saved["calls_used"], 9)
                self.assertEqual(len(saved["supervisor_reviews"]), 3)
                reports = [
                    rq_case_oracles.assess_saved_finding(case, saved, artifact["id"])
                    for artifact in saved["artifacts"]
                ]
                self.assertEqual(requests[2], (2, "investigator", repeated))
                expected = alternative if arm == "iteration_schedule" and not productive else repeated
                self.assertEqual(requests[4], (3, "investigator", expected))
                outcomes[arm] = (requests, reports)
        return outcomes["paired_control"], outcomes["iteration_schedule"]


if __name__ == "__main__":
    unittest.main()
