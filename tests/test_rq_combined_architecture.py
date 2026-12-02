"""Integrated deterministic architecture replay through the real paired worker.

The mock provider reacts to actual selected questions; these assertions concern
behavior and provenance, not measured research quality or scientific validity.
"""

import asyncio
import json
import os
import shutil
import unittest
from contextlib import AsyncExitStack
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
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
from test_research_obligation_attention import row

from sigma import chat, global_research_settings, research_curation_service, session_log
from sigma import research_sessions as sessions
from sigma.projects import create_strategy
from sigma.research_adaptive_iteration import AdaptivePolicy
from sigma.research_budget import totals
from sigma.rq_architecture_profiles import profiles
from sigma.rq_matched_runs import bind_saved_run, freeze_protocol


class CombinedArchitectureTests(unittest.IsolatedAsyncioTestCase):
    async def test_matched_legacy_and_isolated_profiles_through_real_entrypoint(self):
        """Same frozen project bytes, role transport, budget and starting question."""
        async with AsyncExitStack() as cleanup:
            directory = cleanup.enter_context(TemporaryDirectory())
            # Session completion does not imply queued transcript writes have drained.
            cleanup.push_async_callback(asyncio.to_thread, session_log.flush)
            self.enterContext(
                patch.object(
                    global_research_settings,
                    "_path",
                    return_value=Path(directory) / "settings.json",
                )
            )
            path = Path(directory) / "matched.sigma"
            view, first, credential, config = await setup(path)
            sessions.save_limits(
                str(path),
                {
                    **sessions.NEW_DEFAULT_LIMITS,
                    "maximum_estimated_cost_usd": 10.0,
                    "maximum_input_tokens_per_session": 1_000_000,
                },
            )
            pristine = Path(directory) / "pristine"
            shutil.copytree(path, pristine)
            arms = [
                "paired_control",
                "iteration",
                "attention",
                "targeted",
                "iteration_schedule",
                "combined_deterministic",
                "combined_auxiliary",
                "attention_v2",
                "combined_deterministic_v2",
                "combined_auxiliary_v2",
            ]
            protocol = None
            run_ids = set()
            original_save = sessions._save
            for arm in arms:
                with self.subTest(arm=arm):
                    await asyncio.to_thread(session_log.flush)
                    shutil.rmtree(path)
                    shutil.copytree(pristine, path)
                    profile = profiles()[arm]
                    admitted = []
                    requests = []

                    def capture(project_path, record, *, capture_list=admitted):
                        original_save(project_path, record)
                        if record["status"] == "queued" and not capture_list:
                            capture_list.append(deepcopy(record))

                    async def handler(request, *, seen=requests):
                        payload = json.loads(request.content)
                        context = json.loads(payload["input"])
                        role = payload["text"]["format"]["name"].removeprefix("research_")
                        cycle = context["cycle"]
                        seen.append((role, cycle, context["question"]))
                        output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                        if "adaptive_iteration" in context:
                            output["next_opportunities"] = []
                            if role == "skeptic":
                                output["prior_opportunity_outcome"] = None
                        if "context_retrieval_results" in context:
                            output["context_requests"] = []
                        return httpx.Response(200, json=provider_response(output))

                    with (
                        patch.dict(os.environ, profile.experiment_environment()),
                        patch.object(
                            sessions, "auth_context", new=AsyncMock(return_value=credential)
                        ),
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
                        patch.object(sessions, "_save", side_effect=capture),
                        patch.object(
                            sessions,
                            "select_method_sources",
                            return_value={"sources": [], "status": "selected"},
                        ),
                    ):
                        started = await sessions.start_session(
                            str(path),
                            first.id,
                            str(uuid4()),
                            view.project.id,
                            credential["identity"],
                            session_settings={"turn_limit": 1, "supervisor_mode": "none"},
                        )
                        await wait_for(path, started["id"])
                        saved = sessions._read(str(path), started["id"])
                    self.assertEqual(len(admitted), 1)
                    admission = admitted[0]
                    profile.verify_saved(saved)
                    if profile.iteration:
                        self.assertEqual(
                            admission["iteration_policy_config"],
                            {"candidate_limit": 6, "repeat_limit": 1, "repeat_matching": 1},
                        )
                        self.assertEqual(
                            saved["iteration_policy_config"], admission["iteration_policy_config"]
                        )
                    self.assertEqual(saved["status"], "ended", saved.get("message"))
                    self.assertEqual(len(saved["artifacts"]), 1, saved.get("message"))
                    self.assertEqual(
                        [item[:2] for item in requests], [("investigator", 1), ("skeptic", 1)]
                    )
                    self.assertNotIn(started["id"], run_ids)
                    run_ids.add(started["id"])
                    if protocol is None:
                        protocol = freeze_protocol(
                            admission,
                            case_sha256="a" * 64,
                            starting_state_sha256=admission["guard_hash"],
                            access_sha256="b" * 64,
                            arms=arms,
                            seeds=[1],
                            reviewer_seed=7,
                        )
                    bound = bind_saved_run(
                        protocol,
                        expected_protocol_sha256=protocol["sha256"],
                        arm=arm,
                        seed=1,
                        admission=admission,
                        result=saved,
                    )
                    marker = (
                        "verification-result-v1"
                        if arm in ("combined_deterministic_v2", "combined_auxiliary_v2")
                        else None
                    )
                    self.assertEqual(protocol["version"], "rq-matched-run-v3")
                    self.assertEqual(protocol["verification_dependency_version"][arm], marker)
                    self.assertEqual(bound["verification_dependency_version"], marker)
                    for record in (admission, saved):
                        if marker is None:
                            self.assertNotIn("verification_dependency_version", record)
                        else:
                            self.assertEqual(record["verification_dependency_version"], marker)
                    replacements = (None, "unknown-verification-version")
                    if marker is None:
                        replacements = (*replacements, "verification-result-v1")
                    for replacement in replacements:
                        changed_admission = deepcopy(admission)
                        changed_result = deepcopy(saved)
                        for changed in (changed_admission, changed_result):
                            if replacement is None and marker is not None:
                                changed.pop("verification_dependency_version")
                            else:
                                changed["verification_dependency_version"] = replacement
                        for left, right in (
                            (changed_admission, saved),
                            (admission, changed_result),
                            (changed_admission, changed_result),
                        ):
                            with self.assertRaises(ValueError):
                                bind_saved_run(
                                    protocol,
                                    expected_protocol_sha256=protocol["sha256"],
                                    arm=arm,
                                    seed=1,
                                    admission=left,
                                    result=right,
                                )
                    self.assertTrue(bound["usage"]["attempt_inventory_complete"])
                    self.assertFalse(bound["budget_exceeded"])
                    wire = bound["wire_diagnostics"]
                    self.assertEqual(wire["role_context_attempts_observed"], 2)
                    self.assertGreater(wire["role_context_bytes"], 0)
                    self.assertEqual(len(wire["observed_dispatch_output_caps"]), 2)
            self.assertEqual(len(run_ids), len(arms))

    async def test_combined_profile_three_strategy_dispatch(self):
        await self._exercise_combined(restart=False)

    async def test_combined_v2_three_strategy_dispatch(self):
        await self._exercise_combined(restart=False, arm="combined_deterministic_v2")

    async def test_combined_v2_auxiliary_pressure_through_real_entrypoint(self):
        await self._exercise_combined(restart=False, arm="combined_auxiliary_v2")

    async def test_combined_profile_recovers_committed_parked_pair(self):
        await self._exercise_combined(restart=True)

    async def test_combined_profile_cannot_close_unresolved_objective(self):
        await self._exercise_closure("combined_deterministic")

    async def test_combined_v2_cannot_close_unresolved_objective(self):
        await self._exercise_closure("combined_deterministic_v2")

    async def test_combined_v2_all_three_park_and_user_stop_without_replay(self):
        async with AsyncExitStack() as cleanup:
            directory = cleanup.enter_context(TemporaryDirectory())
            # Session completion does not imply queued transcript writes have drained.
            cleanup.push_async_callback(asyncio.to_thread, session_log.flush)
            self.enterContext(
                patch.object(
                    global_research_settings,
                    "_path",
                    return_value=Path(directory) / "settings.json",
                )
            )
            path = Path(directory) / "all-parked.sigma"
            view, first, credential, config = await setup(path)
            second = create_strategy(path, "Second", "Test an independent boundary.")
            third = create_strategy(path, "Third", "Construct a distinct finite case.")
            strategy_ids = [
                first.id,
                second.project.strategies[-1].id,
                third.project.strategies[-1].id,
            ]
            profile = profiles()["combined_deterministic_v2"]
            sessions.save_limits(
                str(path),
                {
                    **sessions.NEW_DEFAULT_LIMITS,
                    "research_rounds": 1,
                    "turns_per_round": 3,
                    "model_calls": 6,
                    "maximum_input_tokens_per_session": 600_000,
                    "maximum_estimated_cost_usd": 10.0,
                },
            )
            seen = set()

            async def handler(request):
                payload = json.loads(request.content)
                context = json.loads(payload["input"])
                role = payload["text"]["format"]["name"].removeprefix("research_")
                strategy_id = context["strategy"]["id"]
                cycle = context["cycle"]
                slot = (strategy_id, role, cycle)
                self.assertIn(strategy_id, strategy_ids)
                self.assertEqual(cycle, 1)
                self.assertIn(role, ("investigator", "skeptic"))
                self.assertNotIn(slot, seen)
                if role == "skeptic":
                    self.assertIn((strategy_id, "investigator", 1), seen)
                seen.add(slot)
                missing = {"kind": "historical_artifact", "target": f"absent-{strategy_id}"}
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                output["next_opportunities"] = []
                output["context_requests"] = [missing]
                if role == "skeptic":
                    output["prior_opportunity_outcome"] = None
                    output["next_question"] = ""
                    result = next(
                        row
                        for row in context["context_retrieval_results"]
                        if row["target"] == missing["target"]
                    )
                    self.assertNotEqual(result["dependency_outcome"], "delivered")
                    output["next_opportunities"] = [
                        {
                            "mode": "acquire",
                            "question": "Evaluate the missing lane-specific historical artifact.",
                            "reason": "The source is necessary for the local test.",
                            "expected_progress": "A grounded comparison.",
                            "dependency_request_id": result["request_id"],
                        }
                    ]
                return httpx.Response(200, json=provider_response(output))

            with (
                patch.dict(os.environ, profile.experiment_environment()),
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
                    new=AsyncMock(return_value={"usage": {"input_tokens": 7, "output_tokens": 2}}),
                ),
                patch.object(chat, "_response_text", return_value=SUPERVISOR_RESPONSE),
                patch.object(sessions, "execution_capabilities", return_value=[]),
            ):
                started = await sessions.start_session(
                    str(path),
                    first.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                    strategy_ids=strategy_ids,
                    session_settings={"turn_limit": 3, "supervisor_mode": "none"},
                )
                session_id = started["id"]
                await wait_for(path, session_id)
                parked = sessions._read(str(path), session_id)
                self.assertEqual(parked["status"], "paused", parked.get("message"))
                self.assertEqual(parked["termination_reason_code"], "adaptive_dependencies_parked")
                self.assertEqual(len(parked["artifacts"]), 3)
                self.assertEqual(len(seen), 6)
                self.assertEqual(parked["strategy_ids"], strategy_ids)
                for branch in parked["strategy_runs"]:
                    self.assertEqual(branch["adaptive_schedule"]["state"], "parked")
                ledger = parked["hard_budget_ledger"]
                self.assertTrue(all(row["status"] == "settled" for row in ledger["calls"]))
                self.assertLessEqual(
                    totals(ledger)["calls_including_unknown"], ledger["call_limit"]
                )
                await sessions.control_session(str(path), session_id, "resume")
                await wait_for(path, session_id)
                unchanged = sessions._read(str(path), session_id)
                self.assertEqual(unchanged["status"], "paused")
                self.assertEqual(len(seen), 6)
                self.assertEqual(unchanged["artifacts"], parked["artifacts"])
                self.assertEqual(unchanged["hard_budget_ledger"], ledger)
                await sessions.control_session(str(path), session_id, "stop")
                await wait_for(path, session_id)
                stopped = sessions._read(str(path), session_id)
            profile.verify_saved(stopped)
            self.assertEqual(stopped["status"], "stopped")
            self.assertEqual(len(seen), 6)
            self.assertEqual(stopped["artifacts"], parked["artifacts"])
            self.assertEqual(stopped["steps"], parked["steps"])
            self.assertEqual(stopped["hard_budget_ledger"], ledger)

    async def _exercise_closure(self, arm):
        async with AsyncExitStack() as cleanup:
            directory = cleanup.enter_context(TemporaryDirectory())
            # Session completion does not imply queued transcript writes have drained.
            cleanup.push_async_callback(asyncio.to_thread, session_log.flush)
            self.enterContext(
                patch.object(
                    global_research_settings,
                    "_path",
                    return_value=Path(directory) / "settings.json",
                )
            )
            path = Path(directory) / "false-conclusion.sigma"
            view, strategy, credential, config = await setup(path)
            profile = profiles()[arm]
            critical = "Prove the boundary assumption for every admissible input"
            ledger = [
                row(
                    "critical",
                    strategy_id=strategy.id,
                    text=critical,
                    kind="substantive",
                    importance={"level": "objective_blocking"},
                    source_refs=[
                        {
                            "project_id": view.project.id,
                            "strategy_id": strategy.id,
                            "artifact_id": "prior-critical",
                        }
                    ],
                ),
                row(
                    "admin",
                    strategy_id=strategy.id,
                    text="Routine formatting reminder",
                    kind="administrative",
                    importance={"level": "nonblocking_followup"},
                ),
            ]
            requests = []

            async def handler(request):
                payload = json.loads(request.content)
                context = json.loads(payload["input"])
                role = payload["text"]["format"]["name"].removeprefix("research_")
                cycle = context["cycle"]
                requests.append((cycle, role))
                ids = {entry["obligation_id"] for entry in context["obligation_ledger"]}
                self.assertIn("critical", ids)
                self.assertNotIn("admin", ids)
                if role == "investigator":
                    output = investigation(cycle)
                    output["claim"] = "The recurrence is valid for every admissible input."
                    output["assumptions"] = ["The boundary assumption holds."]
                    output["open_obligations"] = [critical]
                else:
                    output = skeptic(cycle, "stop", "productive_conclusion")
                    # A plausible but unsupported global closure request: the local
                    # deduction is accepted, but the indispensable premise is not proved.
                    output.update(
                        objective_status="achieved",
                        strategy_contribution="solution",
                        solution_claim="The recurrence is valid for every admissible input.",
                        remaining_obligations=[],
                        objections=[],
                        unresolved_objections=[],
                        next_question="Independently test the boundary assumption.",
                        assumptions_reviewed=["The boundary assumption holds."],
                        proof_obligations=[critical],
                        prior_opportunity_outcome=None,
                    )
                output["next_opportunities"] = []
                output["context_requests"] = []
                return httpx.Response(200, json=provider_response(output))

            with (
                patch.dict(os.environ, profile.experiment_environment()),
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
                    strategy.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                    session_settings={"turn_limit": 2, "supervisor_mode": "none"},
                )
                await wait_for(path, started["id"])
                saved = sessions._read(str(path), started["id"])

            profile.verify_saved(saved)
            self.assertEqual(saved["status"], "ended", saved.get("message"))
            self.assertEqual(
                requests, [(1, "investigator"), (1, "skeptic"), (2, "investigator"), (2, "skeptic")]
            )
            self.assertEqual(len(saved["artifacts"]), 2)
            self.assertEqual(saved["prior_session_obligations"], ledger)
            for artifact in saved["artifacts"]:
                self.assertEqual(artifact["skeptic_output"]["objective_status"], "achieved")
                self.assertFalse(artifact["scientific_objective_review"]["candidate_complete"])
                self.assertIn(
                    "objective_dependency_open",
                    artifact["scientific_objective_review"]["blocking_reasons"],
                )
                self.assertIn(critical, artifact["open_obligations"])
                self.assertFalse(
                    artifact["skeptic_output"]["coordinator_global_closure"]["accepted"]
                )
                self.assertNotEqual(artifact["objective_review"]["status"], "achieved")
                self.assertNotEqual(artifact["strategy_review"]["assessment"], "solution")
                self.assertNotEqual(artifact["coordinator_decision"], "stop_productive_conclusion")

    async def _exercise_combined(self, *, restart, arm="combined_deterministic"):
        async with AsyncExitStack() as cleanup:
            directory = cleanup.enter_context(TemporaryDirectory())
            # Session completion does not imply queued transcript writes have drained.
            cleanup.push_async_callback(asyncio.to_thread, session_log.flush)
            self.enterContext(
                patch.object(
                    global_research_settings,
                    "_path",
                    return_value=Path(directory) / "settings.json",
                )
            )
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
            profile = profiles()[arm]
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
            if profile.auxiliary:
                ledger.extend(
                    row(
                        f"pressure-{index:02}",
                        strategy_id=first.id,
                        text=f"Check whether independent boundary condition {index} holds",
                        kind="substantive",
                        importance={"level": "undetermined"},
                        scope_assumptions=[],
                        source_refs=[
                            {
                                "project_id": view.project.id,
                                "strategy_id": first.id,
                                "artifact_id": f"pressure-source-{index}",
                            }
                        ],
                    )
                    for index in range(55)
                )
            requests = {}
            auxiliary_requests = []
            original_save = sessions._save
            crash_images: list[dict[str, Any]] = []
            admissions: list[dict[str, Any]] = []
            sessions.save_limits(
                str(path),
                {
                    **sessions.NEW_DEFAULT_LIMITS,
                    "maximum_estimated_cost_usd": 10.0,
                    "maximum_input_tokens_per_session": 1_000_000,
                },
            )

            def save_then_interrupt(project_path, record):
                original_save(project_path, record)
                if record["status"] == "queued" and not admissions:
                    admissions.append(deepcopy(record))
                if (
                    restart
                    and not crash_images
                    and record["status"] == "running"
                    and len(record["artifacts"]) == 3
                    and all(step.get("status") != "running" for step in record["steps"])
                    and any(
                        branch.get("adaptive_schedule", {}).get("state") == "parked"
                        for branch in record["strategy_runs"]
                    )
                ):
                    crash_images.append(sessions._read(str(path), record["id"]))
                    raise asyncio.CancelledError

            async def handler(request):
                payload = json.loads(request.content)
                context = json.loads(payload["input"])
                name = payload["text"]["format"]["name"]
                if name == "administrative_obligation_curation":
                    auxiliary_requests.append((context, len(request.content)))
                    candidate = next(
                        item
                        for item in context["obligations"]
                        if item["obligation_id"].startswith("pressure-")
                    )
                    return httpx.Response(
                        200,
                        json=provider_response(
                            {
                                "base_revision": context["base_revision"],
                                "groups": [],
                                "attention": [
                                    {
                                        "operation": "prioritize",
                                        "obligation_id": candidate["obligation_id"],
                                        "exact_text": candidate["text"],
                                        "rationale": "Retain a feasible independent requirement.",
                                    }
                                ],
                            }
                        ),
                    )
                role = name.removeprefix("research_")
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
                patch.dict(os.environ, profile.experiment_environment()),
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
                patch.object(sessions, "_save", side_effect=save_then_interrupt),
                patch.object(
                    research_curation_service,
                    "models",
                    new=AsyncMock(
                        return_value={"models": [{"id": "gpt-6-luna", "availability": "available"}]}
                    ),
                ),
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
                if restart:
                    self.assertEqual(
                        len(crash_images), 1, "Expected committed parked-pair boundary"
                    )
                    crash_snapshot = crash_images[0]
                    self.assertEqual(len(requests), 6)
                    preserved = [row["id"] for row in crash_snapshot["artifacts"]]
                    self.assertEqual(len(preserved), 3)
                    ledger_before = crash_snapshot["hard_budget_ledger"]
                    self.assertIsNotNone(ledger_before)
                    self.assertTrue(
                        all(item["status"] == "settled" for item in ledger_before["calls"])
                    )
                    original_save(str(path), crash_snapshot)
                    sessions._recover(sessions._read(str(path), started["id"]))
                    paused = sessions._read(str(path), started["id"])
                    self.assertEqual(paused["status"], "paused")
                    self.assertEqual(paused["hard_budget_ledger"], ledger_before)
                    os.environ.update(profiles()["paired_control"].environment())
                    original_propose = AdaptivePolicy.propose

                    def guard_replay(policy, observation):
                        self.assertGreater(observation.pair.scope.cycle, 1)
                        return original_propose(policy, observation)

                    with patch.object(AdaptivePolicy, "propose", new=guard_replay):
                        await sessions.control_session(str(path), started["id"], "resume")
                        await wait_for(path, started["id"])
                saved = sessions._read(str(path), started["id"])

            profile.verify_saved(saved)
            self.assertEqual(saved["status"], "ended", saved.get("message"))
            self.assertEqual(len(saved["artifacts"]), 8, saved.get("message"))
            self.assertEqual(len(requests), 16, saved.get("message"))
            self.assertEqual(saved["prior_session_obligations"], ledger)
            initial = requests[(first.id, "investigator", 1)][0]
            ids = [item["obligation_id"] for item in initial["obligation_ledger"]]
            self.assertIn("critical", ids)
            if not profile.auxiliary:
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
            self.assertEqual(len({artifact["id"] for artifact in saved["artifacts"]}), 8)
            if not restart:
                self.assertEqual(len(admissions), 1)
                admission = admissions[0]
                protocol = freeze_protocol(
                    admission,
                    case_sha256="a" * 64,
                    starting_state_sha256=admission["guard_hash"],
                    access_sha256="b" * 64,
                    arms=["paired_control", arm],
                    seeds=[1],
                    reviewer_seed=7,
                )
                bound = bind_saved_run(
                    protocol,
                    expected_protocol_sha256=protocol["sha256"],
                    arm=arm,
                    seed=1,
                    admission=admission,
                    result=saved,
                )
                self.assertEqual(bound["run_id"], started["id"])
                self.assertTrue(bound["usage"]["attempt_inventory_complete"])
                self.assertFalse(bound["budget_exceeded"])
                if profile.auxiliary:
                    self.assertGreater(
                        len(auxiliary_requests), 0, saved.get("obligation_curation_decisions")
                    )
                    attempts = saved["obligation_curation_attempts"]
                    self.assertEqual(len(attempts), len(auxiliary_requests))
                    for attempt in attempts:
                        self.assertEqual(attempt["status"], "completed")
                        self.assertEqual(attempt["attempt_status"], "settled")
                        self.assertEqual(attempt["delta"]["version"], "curation-request-v2")
                        receipt = next(
                            row
                            for row in saved["hard_budget_ledger"]["calls"]
                            if row["call_id"] == attempt["request_id"]
                        )
                        self.assertEqual(receipt["purpose"], "obligation_curation")
                        self.assertEqual(
                            receipt["request_body_bytes"], attempt["request_body_bytes"]
                        )
                        self.assertEqual(receipt["input_tokens"], 120)
                        self.assertEqual(receipt["output_tokens"], 80)
                    usage = bound["usage"]
                    self.assertTrue(usage["settled_usage_consistent"])
                    self.assertEqual(
                        usage["by_role"]["obligation_curation"]["attempts"], len(attempts)
                    )
                    self.assertIsNone(usage["reported_total_tokens"])
                    self.assertFalse(usage["settled_receipts_complete"])
                    receipts = saved["hard_budget_ledger"]["calls"]
                    research = [row for row in receipts if row.get("purpose") in (None, "research")]
                    supervisor = [row for row in receipts if row.get("purpose") == "supervisor"]
                    compiler = [
                        row
                        for row in receipts
                        if row.get("purpose") in ("compiler", "reference_compiler")
                    ]
                    self.assertEqual(len(research), 16)
                    self.assertEqual(len(supervisor), 8)
                    self.assertEqual(compiler, [])
                    self.assertEqual(len(receipts), len(research) + len(supervisor) + len(attempts))
                    for receipt in research:
                        self.assertEqual(receipt["status"], "settled")
                        self.assertEqual(receipt["input_tokens"], 120)
                        self.assertEqual(receipt["output_tokens"], 80)
                    for receipt in supervisor:
                        self.assertEqual(receipt["status"], "settled")
                        self.assertEqual(receipt["input_tokens"], 7)
                        self.assertEqual(receipt["output_tokens"], 2)
                    groups = usage["by_role"]
                    for role in ("investigator", "skeptic"):
                        self.assertEqual(groups[role]["attempts"], 8)
                        self.assertEqual(groups[role]["settled_tokens"], 8 * 200)
                    self.assertEqual(groups["supervisor"]["attempts"], len(supervisor))
                    self.assertEqual(groups["supervisor"]["settled_tokens"], len(supervisor) * 9)
                    self.assertEqual(
                        groups["obligation_curation"]["settled_tokens"], len(attempts) * 200
                    )
                    self.assertNotIn("reference_compiler", groups)
                    self.assertEqual(
                        usage["known_input_tokens"], (16 + len(attempts)) * 120 + 8 * 7
                    )
                    self.assertEqual(
                        usage["known_output_tokens"], (16 + len(attempts)) * 80 + 8 * 2
                    )
                else:
                    self.assertEqual(auxiliary_requests, [])
            if restart:
                crash_snapshot = crash_images[0]
                before = crash_snapshot["hard_budget_ledger"]
                after = saved["hard_budget_ledger"]
                self.assertEqual(saved["artifacts"][:3], crash_snapshot["artifacts"])
                self.assertEqual(after["calls"][: len(before["calls"])], before["calls"])
                self.assertEqual(after["call_limit"], before["call_limit"])
                self.assertEqual(after["input_token_limit"], before["input_token_limit"])
                self.assertEqual(after["cost_limit_usd"], before["cost_limit_usd"])
                self.assertTrue(all(row["status"] == "settled" for row in after["calls"]))
                observed = totals(after)
                self.assertLessEqual(observed["calls_including_unknown"], after["call_limit"])
                self.assertLessEqual(
                    observed["input_tokens_used_or_reserved"], after["input_token_limit"]
                )
                self.assertLessEqual(observed["cost_usd_used_or_reserved"], after["cost_limit_usd"])
                self.assertEqual(
                    len({row["call_id"] for row in after["calls"]}), len(after["calls"])
                )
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
