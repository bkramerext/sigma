"""Question-dependent controlled replay; synthetic behavior, not empirical RQ."""

import json
import os
import unittest
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import test_rq_architecture_profiles as matched_profiles
from research_sessions_part1 import (
    MODEL,
    REAL_CLIENT,
    investigation,
    provider_response,
    skeptic,
    wait_for,
)
from test_research_iteration_contracts import SUPERVISOR_RESPONSE
from test_research_obligation_attention import row

from sigma import chat, global_research_settings, rq_case_oracles
from sigma import research_sessions as sessions
from sigma import rq_benchmarks as rq
from sigma import rq_public_pilot as pilot
from sigma.projects import create_strategy, initialize_project
from sigma.rq_architecture_profiles import profiles
from sigma.rq_interval_oracle import CERTIFICATE_PREFIX, assess_saved_finding, public_case
from sigma.rq_matched_workflow import execute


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
        self.assertEqual(len(control[2]), 0)
        self.assertEqual(len(treatment[2]), 1)

    async def test_productive_direction_survives_adaptive_scheduling(self):
        control, treatment = await self._exercise(productive=True)
        for requests, reports, keys in (control, treatment):
            self.assertEqual(len(requests), 6)
            self.assertEqual([row["status"] for row in reports[1:]], ["passed", "passed"])
            self.assertEqual(len(keys), 1)

    async def test_abandoning_productive_route_loses_verified_result(self):
        control, abandoned = await self._exercise(productive=True, abandon=True)
        self.assertEqual(len(control[0]), 6)
        self.assertEqual(len(abandoned[0]), 2)
        self.assertEqual(len(control[2]), 1)
        self.assertFalse(abandoned[2])

    async def test_actual_committed_withdrawal_removes_previous_advance(self):
        control, treatment = await self._exercise(productive=True, withdraw=True)
        for requests, reports, keys in (control, treatment):
            self.assertEqual(len(requests), 6)
            self.assertEqual(
                [report["status"] for report in reports], ["retracted", "retracted", "not_supplied"]
            )
            self.assertFalse(keys)

    async def _exercise(self, *, productive: bool, abandon: bool = False, withdraw: bool = False):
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
                premature = abandon and arm == "iteration_schedule"

                async def handler(request, requests=requests, premature=premature):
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
                        output["claim"] = rq_case_oracles.CERTIFICATE_PREFIX + json.dumps(
                            certificate
                        )
                        if withdraw and cycle == 3:
                            output["claim"] = "Withdraw the prior certificate pending review."
                        output["method"] = question
                        output["assumptions"] = ["Complete finite transition list"]
                    else:
                        output["assumptions_reviewed"] = ["Complete finite transition list"]
                        # Adverse fixture: deliberately suppress a viable next question.
                        # Same starting data and ceiling, not a shorter configured run.
                        output["next_question"] = "" if premature and cycle == 1 else repeated
                        output["response"] = (
                            "The enumerated cut is closed."
                            if closed
                            else "An outgoing transition was omitted; the cut is not closed."
                        )
                        if withdraw and cycle == 3:
                            self.assertGreaterEqual(len(context["context_artifact_ids"]), 2)
                            output["retracted_cross_strategy_source_artifact_ids"] = list(
                                context["context_artifact_ids"]
                            )
                            output["response"] = (
                                "Withdraw both earlier findings from the research record."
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
                pairs = 1 if premature else 3
                self.assertEqual(len(saved["artifacts"]), pairs, saved.get("message"))
                self.assertEqual(len(requests), pairs * 2)
                self.assertEqual(saved["cycle_limit"], 3)
                self.assertEqual(saved["calls_used"], pairs * 3)
                self.assertEqual(len(saved["supervisor_reviews"]), pairs)
                reports = [
                    rq_case_oracles.assess_saved_finding(case, saved, artifact["id"])
                    for artifact in saved["artifacts"]
                ]
                if premature:
                    self.assertEqual(
                        saved["strategy_runs"][0]["adaptive_schedule"]["state"], "exhausted"
                    )
                else:
                    self.assertEqual(requests[2], (2, "investigator", repeated))
                    expected = (
                        alternative if arm == "iteration_schedule" and not productive else repeated
                    )
                    self.assertEqual(requests[4], (3, "investigator", expected))
                keys = rq_case_oracles.distinct_supported_subresults(
                    case, saved, [artifact["id"] for artifact in saved["artifacts"]]
                )
                outcomes[arm] = (requests, reports, keys)
        return outcomes["paired_control"], outcomes["iteration_schedule"]


class EvidenceProductionTests(unittest.IsolatedAsyncioTestCase):
    async def test_critical_obligation_and_new_peer_evidence_change_scientific_result(self):
        # Matched synthetic profiles: both may succeed. A deterministic fixture
        # must not manufacture a treatment advantage when the baseline works.
        for profile in ("paired_control", "combined_deterministic"):
            with self.subTest(profile=profile):
                reports, first, second, critical_id, _, keys = await self._exercise(profile)
                self.assertEqual([item["status"] for item in reports], ["not_supplied", "passed"])
                self.assertFalse(first["other_strategy_evidence"])
                self.assertIn(
                    critical_id, {item["obligation_id"] for item in second["obligation_ledger"]}
                )
                if profile == "combined_deterministic":
                    self.assertNotIn(
                        "admin", {item["obligation_id"] for item in second["obligation_ledger"]}
                    )
                self.assertEqual(len(keys), 1)

        # Deliberate inferior controls, not claims about actual product curation:
        # (1) remove an indispensable starting obligation; (2) ignore delivered
        # scientific evidence and request unsupported global closure.
        for adverse in ("suppress_critical", "ignore_source"):
            with self.subTest(adverse=adverse):
                reports, _, second, critical_id, saved, keys = await self._exercise(
                    "combined_deterministic", adverse=adverse
                )
                self.assertEqual([item["status"] for item in reports], ["not_supplied", "failed"])
                self.assertFalse(keys)
                ids = {item["obligation_id"] for item in second["obligation_ledger"]}
                if adverse == "suppress_critical":
                    self.assertNotIn(critical_id, ids)
                else:
                    self.assertIn(critical_id, ids)
                    self.assertFalse(saved["scientific_objective_review"]["candidate_complete"])
                    self.assertFalse(
                        saved["skeptic_output"]["coordinator_global_closure"]["accepted"]
                    )

    async def _exercise(self, profile_name: str, *, adverse: str | None = None):
        case = next(
            item for item in rq_case_oracles.public_cases() if item["id"] == "evidence-limited"
        )
        marker = "Attrition risk bounds counts: "
        source_title = marker + json.dumps(case["data"], separators=(",", ":"))
        question = "Check attrition risk bounds using committed observed counts"
        critical = "Treat unobserved binary outcomes as unrestricted; do not assume complete cases."
        critical_id = "critical-attrition"
        problem = (
            case["objective"]
            + " Use committed aggregate counts when available; report exact rational bounds. "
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
        profile = profiles()[profile_name]
        with TemporaryDirectory() as directory:
            self.enterContext(
                patch.object(
                    global_research_settings,
                    "_path",
                    return_value=Path(directory) / "settings.json",
                )
            )
            path = Path(directory) / "attrition.sigma"
            view = initialize_project(
                path, "Attrition evidence replay", problem, research_mode="mathematical"
            )
            consumer = create_strategy(
                path, "Attrition risk bounds", "Estimate worst-case risk difference."
            ).project.strategies[-1]
            producer = create_strategy(
                path, source_title, "Record the supplied aggregate counts for independent review."
            ).project.strategies[-1]
            ledger = [
                row(
                    "admin",
                    strategy_id=consumer.id,
                    text="Routine formatting reminder",
                    kind="administrative",
                    importance={"level": "nonblocking_followup"},
                )
            ]
            if adverse != "suppress_critical":
                ledger.append(
                    row(
                        critical_id,
                        strategy_id=consumer.id,
                        text=critical,
                        kind="substantive",
                        importance={"level": "objective_blocking"},
                        source_refs=[
                            {
                                "project_id": view.project.id,
                                "strategy_id": consumer.id,
                                "artifact_id": "prior-attrition",
                            }
                        ],
                    )
                )
            requests = {}

            async def handler(request):
                payload = json.loads(request.content)
                context = json.loads(payload["input"])
                role = payload["text"]["format"]["name"].removeprefix("research_")
                cycle = context["cycle"]
                strategy = context["strategy"]["id"]
                self.assertNotIn((strategy, cycle, role), requests)
                requests[(strategy, cycle, role)] = context
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                properties = payload["text"]["format"]["schema"]["properties"]
                if "next_opportunities" in properties:
                    output["next_opportunities"] = []
                if "context_requests" in properties:
                    output["context_requests"] = []
                if "prior_opportunity_outcome" in properties:
                    output["prior_opportunity_outcome"] = None
                if role == "skeptic":
                    output["next_question"] = question
                    output["assumptions_reviewed"] = ["Only committed aggregate counts"]
                    if strategy == consumer.id and cycle == 2 and adverse == "ignore_source":
                        output.update(
                            assessment="stop",
                            stop_reason="productive_conclusion",
                            objective_status="achieved",
                            strategy_contribution="solution",
                            solution_claim="Positive treatment effect is identified.",
                            proof_obligations=[critical],
                            remaining_obligations=[],
                            objections=[],
                            unresolved_objections=[],
                        )
                    return httpx.Response(200, json=provider_response(output))
                output["assumptions"] = ["Only committed aggregate counts"]
                if strategy == producer.id:
                    # The synthetic source is supplied through the producer's
                    # actual saved strategy. It is not secret holdout evidence.
                    title = context["strategy"]["title"]
                    self.assertTrue(title.startswith(marker))
                    data = json.loads(title[len(marker) :])
                    output["claim"] = marker + json.dumps(data, sort_keys=True)
                    output["method"] = question
                else:
                    peer_rows = [
                        item
                        for item in context["other_strategy_evidence"]
                        if item["strategy_id"] == producer.id
                        and item["claim_or_question"].startswith(marker)
                    ]
                    if not peer_rows:
                        output["claim"] = (
                            "Aggregate evidence is not yet committed; sign unresolved."
                        )
                    else:
                        # Use ONLY the actually delivered committed peer facts
                        # and the actual critical-obligation context.
                        data = json.loads(peer_rows[0]["claim_or_question"][len(marker) :])
                        ids = {item["obligation_id"] for item in context["obligation_ledger"]}
                        tn, to, ty = data["treatment"]
                        cn, co, cy = data["control"]
                        if adverse == "ignore_source":
                            lower = upper = Fraction(1, 10)
                            output["open_obligations"] = [critical]
                        elif critical_id not in ids:
                            lower = upper = Fraction(ty, to) - Fraction(cy, co)
                        else:
                            lower = Fraction(ty, tn) - Fraction(cy + cn - co, cn)
                            upper = Fraction(ty + tn - to, tn) - Fraction(cy, cn)
                        certificate = {
                            "case_sha256": case["sha256"],
                            "witness": {
                                "lower": [lower.numerator, lower.denominator],
                                "upper": [upper.numerator, upper.denominator],
                                "positive_identified": lower > 0,
                            },
                        }
                        output["claim"] = rq_case_oracles.CERTIFICATE_PREFIX + json.dumps(
                            certificate
                        )
                    output["method"] = question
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
                patch.object(
                    chat,
                    "respond",
                    new=AsyncMock(return_value={"usage": {"input_tokens": 7, "output_tokens": 2}}),
                ),
                patch.object(chat, "_response_text", return_value=SUPERVISOR_RESPONSE),
                patch.object(sessions, "execution_capabilities", return_value=[]),
            ):
                started = await sessions.start_session(
                    str(path),
                    consumer.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                    strategy_ids=[consumer.id, producer.id],
                    session_settings={"turn_limit": 2, "supervisor_mode": "none"},
                )
                await wait_for(path, started["id"])
                saved = sessions._read(str(path), started["id"])
            profile.verify_saved(saved)
            self.assertEqual(len(requests), 8)
            self.assertEqual(len(saved["artifacts"]), 4, saved.get("message"))
            findings = [item for item in saved["artifacts"] if item["strategy_id"] == consumer.id]
            first = requests[(consumer.id, 1, "investigator")]
            second = requests[(consumer.id, 2, "investigator")]
            source = next(
                item
                for item in saved["artifacts"]
                if item["strategy_id"] == producer.id and item["strategy_cycle"] == 1
            )
            self.assertTrue(
                any(
                    item["artifact_id"] == source["id"]
                    and item["claim_or_question"] == source["claim_or_question"]
                    for item in second["other_strategy_evidence"]
                )
            )
            reports = [
                rq_case_oracles.assess_saved_finding(case, saved, item["id"]) for item in findings
            ]
            keys = rq_case_oracles.distinct_supported_subresults(
                case, saved, [item["id"] for item in findings]
            )
            return reports, first, second, critical_id, findings[-1], keys


class PublicPilotPreflightTests(unittest.TestCase):
    def test_registered_public_fixture_slots_and_fail_closed_preflight(self):
        case = next(row for row in rq_case_oracles.public_cases() if row["id"] == "onp-analog")
        baseline = matched_profiles.MatchedRunTests().admission()
        baseline.update(problem=pilot.public_problem(case), mode="api_key")
        fixture_sha = rq.freeze({"public_fixture": "no-network replay fixture v1"})
        plan = pilot.freeze_public_pilot(baseline, case, fixture_sha256=fixture_sha)
        self.assertEqual(
            plan, pilot.freeze_public_pilot(baseline, case, fixture_sha256=fixture_sha)
        )
        self.assertEqual(len({slot["slot_id"] for slot in plan["slots"]}), 4)
        self.assertEqual(
            [slot["arm"] for slot in plan["slots"][:2]],
            [slot["arm"] for slot in reversed(plan["slots"][2:])],
        )
        consent = {
            "mode": "mock_fixture_only",
            "plan_sha256": plan["sha256"],
            "fixture_sha256": fixture_sha,
        }
        treatment = deepcopy(baseline)
        profile = profiles()["combined_deterministic_v2"]
        from dataclasses import asdict

        from sigma.research_adaptive_iteration import POLICY_VERSION
        from sigma.research_adaptive_schedule import VERSION as SCHEDULE_VERSION
        from sigma.research_curation_requests import RequestPolicy
        from sigma.research_obligation_attention import DEFAULT_ACTIVE_LIMIT
        from sigma.research_targeted_context import TARGETED_CONTEXT_VERSION

        treatment.update(
            iteration_policy_version=POLICY_VERSION,
            targeted_context_version=TARGETED_CONTEXT_VERSION,
            adaptive_schedule_version=SCHEDULE_VERSION,
            iteration_policy_config={"candidate_limit": 6, "repeat_limit": 1, "repeat_matching": 1},
            verification_dependency_version="verification-result-v1",
            obligation_attention={
                "version": profile.attention_version(),
                "active_limit": DEFAULT_ACTIVE_LIMIT,
                "model_curation_enabled": False,
                "request_policy": asdict(RequestPolicy(enabled=False)),
                "model": "gpt-6-luna",
                "effort": "low",
            },
        )
        with TemporaryDirectory() as directory:
            admission_path = Path(directory) / "admission.json"
            protocol_path = Path(directory) / "protocol.json"
            admission_path.write_text(json.dumps(baseline))
            protocol = plan["protocol"]
            registered = execute(
                "register",
                {
                    "admission": str(admission_path),
                    "case_sha256": case["sha256"],
                    "starting_state_sha256": protocol["starting_state_sha256"],
                    "access_sha256": protocol["access_sha256"],
                    "arms": list(pilot.ARMS),
                    "seeds": list(pilot.SEEDS),
                    "reviewer_seed": pilot.REVIEWER_SEED,
                },
            )
            self.assertEqual(registered, protocol)
            protocol_path.write_text(json.dumps(protocol))
            completed = []
            for slot in plan["slots"]:
                queued = baseline if slot["arm"] == pilot.ARMS[0] else treatment
                args = {
                    "baseline_admission": baseline,
                    "queued_admission": queued,
                    "case": case,
                    "fixture_sha256": fixture_sha,
                    "consent": consent,
                    "completed_slot_ids": list(completed),
                    "slot_id": slot["slot_id"],
                    "transport_mode": "mock_fixture_only",
                }
                validated = pilot.validate_fixture_slot(plan, plan["sha256"], **args)
                config = execute(
                    "arm-config",
                    {
                        "protocol": str(protocol_path),
                        "expected_protocol_sha256": protocol["sha256"],
                        "arm": slot["arm"],
                        "seed": slot["seed"],
                    },
                )
                for key in (
                    "environment",
                    "iteration_repeat_matching",
                    "verification_dependency_version",
                ):
                    self.assertEqual(validated[key], config[key])
                self.assertTrue(validated["fixture_preflight_valid"])
                self.assertFalse(validated["production_launch_authorized"])
                self.assertFalse(validated["registry_claimed"])
                for key, value in (
                    ("consent", None),
                    ("transport_mode", "live"),
                    ("fixture_sha256", "0" * 64),
                    ("slot_id", "unknown"),
                    ("completed_slot_ids", [slot["slot_id"]]),
                ):
                    with self.subTest(key=key), self.assertRaises(ValueError):
                        pilot.validate_fixture_slot(plan, plan["sha256"], **{**args, key: value})
                changed = deepcopy(queued)
                changed["reasoning_effort"] = "changed"
                with self.assertRaises(ValueError):
                    pilot.validate_fixture_slot(
                        plan, plan["sha256"], **{**args, "queued_admission": changed}
                    )
                changed_plan = deepcopy(plan)
                changed_plan["slots"].reverse()
                with self.assertRaises(ValueError):
                    pilot.validate_fixture_slot(changed_plan, plan["sha256"], **args)
                completed.append(slot["slot_id"])
            with self.assertRaises(ValueError):
                pilot.validate_fixture_slot(
                    plan,
                    plan["sha256"],
                    baseline_admission=baseline,
                    queued_admission=baseline,
                    case=case,
                    fixture_sha256=fixture_sha,
                    consent=consent,
                    completed_slot_ids=completed,
                    slot_id=plan["slots"][0]["slot_id"],
                    transport_mode="mock_fixture_only",
                )
        for key, value in (
            ("problem", "Foreign facts"),
            ("mode", "chatgpt"),
            ("prior_session_findings", [{"id": "foreign"}]),
            ("research_method_sources", {"sources": [{"url": "https://example.org"}]}),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                pilot.freeze_public_pilot(
                    {**baseline, key: value}, case, fixture_sha256=fixture_sha
                )
        excessive = deepcopy(baseline)
        excessive["hard_budget_ledger"]["cost_limit_usd"] = 6
        excessive["maximum_estimated_cost_usd"] = 6
        with self.assertRaises(ValueError):
            pilot.freeze_public_pilot(excessive, case, fixture_sha256=fixture_sha)
        foreign = deepcopy(case)
        foreign["partition"] = "sealed_candidate"
        with self.assertRaises(ValueError):
            pilot.freeze_public_pilot(baseline, foreign, fixture_sha256=fixture_sha)


if __name__ == "__main__":
    unittest.main()
