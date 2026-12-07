"""Provider-free tests for the extracted pure iteration policy."""

import ast
import asyncio
import json
import os
import unittest
from contextlib import ExitStack
from dataclasses import FrozenInstanceError
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
import test_validation_recovery_interruptions
from research_sessions_part1 import (
    REAL_CLIENT,
    investigation,
    provider_response,
    setup,
    skeptic,
    wait_for,
)

from sigma import (
    chat,
    project_transfer,
    projects,
    research_sessions,
    session_log,
    session_supervisor,
)
from sigma.context_optimization.wire_context import decode_context
from sigma.research_adaptive_iteration import AdaptivePolicy
from sigma.research_adaptive_iteration_records import selected_question
from sigma.research_iteration import (
    AcceptedRole,
    CandidateAction,
    ContinuationDecision,
    LegacyInput,
    LegacyPolicy,
    PairObservation,
    ReopeningCondition,
    Scope,
    coordinate_decision,
)
from sigma.research_iteration_checkpoints import (
    accepted_pair,
    dispatch_checkpoint,
    restore_proposal,
)
from sigma.research_targeted_context import (
    PeerSelectionScope,
    peer_selection_scope,
    select_peer_rows,
    select_prior_findings,
    targeted_peer_candidates,
)

SUPERVISOR_RESPONSE = json.dumps(
    {
        "assessment": "Fixture process review.",
        "dimensions": {
            "objective_alignment": 5,
            "originality": 5,
            "substantive_advancement": 5,
            "evidence_validation": 5,
            "research_health": 5,
        },
        "action": "continue",
        "recipient": None,
        "guidance": "",
        "breakthrough_candidate": False,
        "breakthrough_detail": "",
    }
)


class SupervisorParserTests(unittest.TestCase):
    def test_frozen_supervisor_objective_keeps_both_fields_within_existing_limit(self):
        subject = "Distinct frozen subject"
        outcomes = "Distinct frozen outcomes"
        objective = session_supervisor.research_objective(
            {"problem": subject, "desired_outcomes": outcomes}
        )
        self.assertEqual(
            objective,
            f"Frozen Research Subject:\n{subject}\n\nFrozen Desired Outcomes:\n{outcomes}",
        )
        self.assertEqual(session_supervisor.research_objective({"problem": subject}), subject)
        self.assertEqual(
            session_supervisor.research_objective({"desired_outcomes": outcomes}), outcomes
        )
        for long_subject, long_outcomes in (
            (subject * 1000, outcomes),
            (subject, outcomes * 1000),
            (subject * 1000, outcomes * 1000),
        ):
            bounded = session_supervisor.research_objective(
                {"problem": long_subject, "desired_outcomes": long_outcomes}
            )
            self.assertLessEqual(len(bounded), session_supervisor.OBJECTIVE_CHARS)
            self.assertIn(f"Frozen Research Subject:\n{subject}", bounded)
            self.assertIn(f"Frozen Desired Outcomes:\n{outcomes}", bounded)
            self.assertIn("Truncated to fit the Supervisor objective budget.", bounded)
            if long_subject == subject:
                self.assertIn(subject + "\n\nFrozen Desired Outcomes:", bounded)
            if long_outcomes == outcomes:
                self.assertTrue(bounded.endswith(outcomes))

    def test_versioned_steering_configuration_and_legacy_wires(self):
        normalize = research_sessions._session_configuration
        requested = research_sessions._requested_session_configuration
        edit = research_sessions._edited_session_configuration
        key = session_supervisor.STEERING_KEY
        for mode, legacy_text in (
            ("none", "Observation only; never inject nudges, redirects or guidance."),
            ("light", "Light, restrained process supervision."),
            ("heavy", "Heavy, attentive process supervision."),
        ):
            legacy = normalize({"supervisor_mode": mode})
            self.assertNotIn(key, legacy)
            self.assertEqual(session_supervisor.steering_prompt(mode, False), legacy_text)
            unchanged = edit({**legacy, "name": "Renamed"}, legacy, default_turn_limit=20)
            self.assertNotIn(key, unchanged)
            context = {"session_settings": legacy}
            instructions = research_sessions._role_instructions("investigator", context)
            if mode == "heavy":
                self.assertIn("HEAVY PROCESS SUPERVISION: In addition to", instructions)
            if mode == "light":
                self.assertIn("LIGHT PROCESS SUPERVISION: Quietly", instructions)
        heavy = normalize({"supervisor_mode": "heavy"})
        medium = edit({**heavy, "supervisor_mode": "medium"}, heavy, default_turn_limit=20)
        self.assertEqual(medium[key], "steering-v2")
        strengthened = edit(heavy, medium, default_turn_limit=20)
        self.assertEqual(strengthened[key], "steering-v2")
        self.assertNotEqual(
            session_supervisor.steering_prompt("heavy", True),
            session_supervisor.steering_prompt("heavy", False),
        )
        self.assertIn("two comparable pairs", session_supervisor.steering_prompt("medium", True))
        self.assertIn(
            "At each existing accepted", session_supervisor.steering_prompt("heavy", True)
        )
        self.assertEqual(requested({"supervisor_mode": "medium"})[key], "steering-v2")
        for invalid in (
            {"supervisor_mode": "medium"},
            {"supervisor_mode": "heavy", key: "unknown"},
            {"supervisor_mode": "light", key: None},
            {"supervisor_mode": [], key: "steering-v2"},
        ):
            with self.assertRaises(projects.ProjectError):
                normalize(invalid)
        direct = edit({**heavy, key: "steering-v2"}, heavy, default_turn_limit=20)
        self.assertEqual(direct[key], "steering-v2")
        historical = {"session_settings": heavy, "supervisor_ceiling_calls": 4}
        self.assertTrue(research_sessions._effective_steering_v2(historical))
        self.assertEqual(
            research_sessions._steering_execution_settings(historical)[key], "steering-v2"
        )
        self.assertNotIn(key, historical["session_settings"])

    def test_malformed_assessment_rejected_with_fixed_code(self):
        original = json.loads(SUPERVISOR_RESPONSE)
        self.assertEqual(
            session_supervisor.parse_assessment(SUPERVISOR_RESPONSE)["action"], "continue"
        )
        for changes, code in (
            ({"action": []}, "field_validation"),
            ({"action": {"private": "sentinel"}}, "field_validation"),
            ({"action": "nudge", "recipient": [], "guidance": "clarify"}, "guidance_recipient"),
            ({"action": "nudge", "recipient": {}, "guidance": "clarify"}, "guidance_recipient"),
            ({"assessment": "x" * 1001}, "field_validation"),
            ({"guidance": "x" * 701}, "field_validation"),
            ({"breakthrough_detail": "x" * 1201}, "field_validation"),
            ({"guidance": "private sentinel"}, "continue_guidance"),
            ({"breakthrough_candidate": True}, "candidate_description"),
            ({"breakthrough_detail": "private sentinel"}, "unexpected_candidate"),
            (
                {"dimensions": {**original["dimensions"], "originality": 10**400}},
                "dimension_scores",
            ),
            (
                {"dimensions": {**original["dimensions"], "originality": float("nan")}},
                "dimension_scores",
            ),
            ({"extra": "private sentinel"}, "response_shape"),
        ):
            with (
                self.subTest(code=code),
                self.assertRaises(session_supervisor.AssessmentError) as caught,
            ):
                session_supervisor.parse_assessment(json.dumps({**original, **changes}))
            self.assertEqual(caught.exception.code, code)
            self.assertNotIn("private sentinel", str(caught.exception))
        for raw, code in (
            ("private sentinel", "invalid_json"),
            ("[" * 2000, "invalid_json"),
            ("x" * 10001, "response_size_or_type"),
        ):
            with self.assertRaises(session_supervisor.AssessmentError) as caught:
                session_supervisor.parse_assessment(raw)
            self.assertEqual(caught.exception.code, code)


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
            observation.next_question = "changed"  # type: ignore[misc]
        foreign = AcceptedRole(Scope("session", "other", 1), "skeptic", "other-step")
        with self.assertRaises(ValueError):
            PairObservation(scope, pair.investigator, foreign)

    def test_candidate_and_reopening_validation(self):
        scope = Scope("session", "strategy", 1)
        dependency = ReopeningCondition("source", "hash", "A new source revision")
        deferred = CandidateAction(scope, "skeptic-step", "defer", "Check source", dependency)
        self.assertEqual(deferred.reopening, dependency)
        with self.assertRaises(ValueError):
            CandidateAction(scope, "skeptic-step", "defer", "Check source")
        with self.assertRaises(ValueError):
            ContinuationDecision(
                Scope("session", "other", 1),
                "continue",
                "Check source",
                candidate=deferred,
            )

    def test_checkpoint_rejects_stale_foreign_and_unaccepted_pairs(self):
        from copy import deepcopy

        scope = Scope("session", "strategy", 1)
        inv, sk = {"claim": "x"}, {"response": "y"}
        branch = {
            "strategy_id": scope.strategy_id,
            "cycle": 1,
            "pending_investigation": inv,
            "pending_skeptic": sk,
        }
        steps = [
            {
                "strategy_id": scope.strategy_id,
                "cycle": 1,
                "role": role,
                "status": "completed",
                "id": role,
                "output": output,
            }
            for role, output in (("investigator", inv), ("skeptic", sk))
        ]
        record = {"id": scope.session_id, "steps": steps}
        original = deepcopy(record)
        pair = accepted_pair(record, branch, scope.session_id, 1)
        self.assertEqual(pair.investigator.step_id, "investigator")
        self.assertEqual(record, original)
        with self.assertRaises(ValueError):
            accepted_pair(record, branch, scope.session_id, 2)
        with self.assertRaises(ValueError):
            accepted_pair({**record, "steps": list(reversed(steps))}, branch, scope.session_id, 1)
        with self.assertRaises(ValueError):
            accepted_pair(
                {**record, "steps": [steps[0], {**steps[1], "strategy_id": "other"}]},
                branch,
                scope.session_id,
                1,
            )
        with self.assertRaises(ValueError):
            accepted_pair(
                record, {**branch, "pending_skeptic": {"response": "changed"}}, scope.session_id, 1
            )
        first = dispatch_checkpoint(scope, "investigator", "Check boundary", ["evidence"])
        second = dispatch_checkpoint(scope, "investigator", "Check boundary", ["evidence"])
        self.assertEqual(first, second)
        self.assertNotEqual(
            first["action_id"],
            dispatch_checkpoint(scope, "skeptic", "Check boundary", [])["action_id"],
        )
        for role, question, basis, version in (
            ("third_agent", "Check boundary", [], "legacy-v1"),
            ("investigator", "", [], "legacy-v1"),
            ("investigator", "Check boundary", cast(list[str], [None]), "legacy-v1"),
            ("investigator", "Check boundary", [], "unknown-policy"),
        ):
            with self.assertRaises(ValueError):
                dispatch_checkpoint(scope, role, question, basis, policy_version=version)
        self.assertEqual(record, original)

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

    def test_targeted_selection_scope_and_nested_copies(self):
        from copy import deepcopy

        peer: dict[str, Any] = {
            "id": "peer",
            "strategy_id": "b",
            "project_id": "project",
            "session_id": "session",
            "assumptions": ["original"],
            "evidence": {"refs": [{"id": "evidence"}]},
        }
        foreign = {**peer, "id": "foreign", "project_id": "other"}
        duplicate = {**peer, "id": "duplicate"}
        local = {**peer, "id": "local", "strategy_id": "a"}
        record: dict[str, Any] = {
            "id": "session",
            "project_id": "project",
            "strategy_runs": [{"strategy_id": name} for name in ("a", "b", "c")],
            "artifacts": [peer, foreign, duplicate, deepcopy(duplicate), local],
        }
        before = deepcopy(record)
        scope = peer_selection_scope(record, "a")
        assert scope is not None
        self.assertEqual(scope.allowed_strategy_ids, frozenset({"b", "c"}))
        self.assertEqual(scope.artifact_owners, frozenset({("peer", "b")}))
        with self.assertRaises(FrozenInstanceError):
            scope.project_id = "other"  # type: ignore[misc]
        with self.assertRaises(ValueError):
            PeerSelectionScope("", "session", frozenset({"b"}), frozenset({("peer", "b")}))
        with self.assertRaises(ValueError):
            PeerSelectionScope(
                "project", "session", cast(frozenset[str], {"b"}), frozenset({("peer", "b")})
            )
        with self.assertRaises(ValueError):
            PeerSelectionScope(
                "project",
                "session",
                frozenset({"b", "c"}),
                frozenset({("peer", "b"), ("peer", "c")}),
            )
        rows = [peer, foreign, duplicate, local]
        self.assertEqual(select_peer_rows(scope, [peer, deepcopy(peer)]), [])
        self.assertEqual(select_peer_rows(scope, [{**peer, "strategy_id": "c"}]), [])
        self.assertEqual(targeted_peer_candidates(record, "unknown", rows), [])
        selected = targeted_peer_candidates(record, "a", rows)
        self.assertEqual(selected, [peer])
        self.assertEqual(select_peer_rows(scope, rows), [peer])
        selected[0]["assumptions"].append("changed")
        selected[0]["evidence"]["refs"][0]["id"] = "changed"
        self.assertEqual(record, before)
        self.assertEqual(targeted_peer_candidates({**record, "id": None}, "a", rows), [])

        prior, omitted, excluded = select_prior_findings(
            [peer, foreign, duplicate, deepcopy(duplicate)],
            receiving_strategy="a",
            question="",
            required_ids={"foreign"},
            approved_ids={"peer"},
        )
        self.assertEqual([row["id"] for row in prior], ["peer"])
        self.assertEqual(omitted, [])
        self.assertEqual(excluded, 3)
        prior[0]["evidence"]["refs"][0]["id"] = "changed"
        self.assertEqual(record, before)
        # The identity-only snapshot does not retain mutable record membership.
        record["strategy_runs"].append({"strategy_id": "foreign"})
        self.assertEqual(scope.allowed_strategy_ids, frozenset({"b", "c"}))

    def test_policy_import_boundary(self):
        root = Path(__file__).resolve().parents[1] / "src/sigma"
        permitted = {
            "research_iteration.py": {"__future__", "dataclasses", "typing"},
            "research_targeted_context.py": {
                "__future__",
                "collections",
                "collections.abc",
                "copy",
                "dataclasses",
                "typing",
                "sigma.research_context_access",
            },
            "research_adaptive_iteration.py": {
                "__future__",
                "dataclasses",
                "hashlib",
                "typing",
                "sigma.research_iteration",
            },
        }
        for filename, allowed in permitted.items():
            with self.subTest(module=filename):
                imports = [
                    node
                    for node in ast.walk(ast.parse((root / filename).read_text()))
                    if isinstance(node, (ast.Import, ast.ImportFrom))
                ]
                self.assertTrue(
                    all(
                        isinstance(node, ast.ImportFrom) and node.module in allowed
                        for node in imports
                    )
                )

    def test_child_module_dependency_direction(self):
        """Policy/projection modules cannot acquire orchestration or provider authority."""
        root = Path(__file__).resolve().parents[1] / "src/sigma"
        dependencies = {
            "research_iteration": set(),
            "research_iteration_checkpoints": {"research_iteration"},
            "research_adaptive_iteration": {"research_iteration"},
            "research_adaptive_iteration_records": {
                "research_adaptive_iteration",
                "research_evidence_dependencies",
                "research_iteration",
            },
            "research_adaptive_schedule": {"research_budget", "research_iteration"},
            "research_budget_extension": {
                "research_adaptive_iteration_records",
                "research_adaptive_schedule",
                "research_iteration_checkpoints",
            },
            "research_budget": set(),
            "research_evidence_dependencies": set(),
            "research_targeted_context": {"research_context_access"},
            "research_context_budget": {
                "research_context_access",
                "research_evidence_catalog",
            },
            "research_obligation_attention": {"obligation_lifecycle"},
            "research_obligation_curation": {
                "obligation_lifecycle",
                "research_obligation_attention",
            },
            "research_curation_requests": {
                "obligation_lifecycle",
                "research_obligation_attention",
                "research_obligation_curation",
            },
            "research_context_access": {
                "context_optimization",
                "research_evidence_catalog",
                "research_evidence_dependencies",
            },
            "research_evidence_catalog": {"continuations", "projects"},
            "research_verification_observations": {
                "context_optimization",
                "projects",
                "python_sandbox",
                "research_evidence_catalog",
                "research_evidence_dependencies",
            },
            "research_curation_port": {"research_budget"},
            "research_curation_transport": {"model_dispatch", "plan_stream", "projects"},
            "research_curation_funding": {
                "cloud_research",
                "research_budget",
                "research_curation_port",
                "research_curation_transport",
            },
            "research_curation_service": {
                "cloud_research",
                "cloud_workspaces",
                "model_catalog",
                "openai_connection",
                "projects",
                "research_budget",
                "research_curation_funding",
                "research_curation_port",
                "research_curation_requests",
                "research_curation_transport",
                "research_evidence_catalog",
                "research_obligation_attention",
            },
            "research_reference_content": {"research_robots", "research_source_quality"},
            "research_robots": set(),
            "research_source_quality": {"research_source_versions"},
            "research_source_versions": {"projects"},
            "scholarly_metadata": set(),
            "research_supplied_evidence": {
                "project_evidence",
                "projects",
                "research_reference_content",
                "research_robots",
                "research_source_quality",
                "research_evidence_dependencies",
                "scholarly_metadata",
            },
            "scholarly_references": {
                "project_evidence",
                "projects",
                "research_supplied_evidence",
                "scholarly_metadata",
            },
        }
        # The codec package is a lower-level dependency. Inspect every source file,
        # not just its initializer: no codec may import orchestration or provider modules.
        dependencies["context_optimization"] = set()
        graph = {}
        for module, allowed in dependencies.items():
            with self.subTest(module=module):
                paths = (
                    sorted((root / module).rglob("*.py"))
                    if module == "context_optimization"
                    else [root / f"{module}.py"]
                )
                self.assertTrue(paths)
                imports = (node for path in paths for node in ast.walk(ast.parse(path.read_text())))
                actual = set()
                for node in imports:
                    if isinstance(node, ast.ImportFrom):
                        if node.module == "sigma" or node.level:
                            actual.update(alias.name for alias in node.names)
                        elif node.module and node.module.startswith("sigma."):
                            actual.add(node.module.split(".")[1])
                    elif isinstance(node, ast.Import):
                        actual.update(
                            alias.name.split(".")[1]
                            for alias in node.names
                            if alias.name.startswith("sigma.")
                        )
                if module == "context_optimization":
                    # Intra-package imports are not external graph edges.
                    actual.discard(module)
                graph[module] = actual & dependencies.keys()
                self.assertEqual(actual, allowed)

        def visit(module, ancestors):
            self.assertNotIn(module, ancestors, "Child dependency cycle")
            for target in graph[module]:
                visit(target, ancestors | {module})

        for module in graph:
            visit(module, set())


class ValidationRecoveryInterruptionTests(
    test_validation_recovery_interruptions.ValidationRecoveryInterruptionTests
):
    """Run the interruption fixtures in the registered paired-contract CI suite."""


class ProductionBoundaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_role_only_rename_cannot_acquire_unreserved_supervisor(self):
        from provider_replay import ReplayMismatch, synthetic_transport

        with (
            TemporaryDirectory() as directory,
            patch(
                "sigma.global_research_settings._path",
                return_value=Path(directory) / "research-settings.json",
            ),
            patch.dict(
                os.environ,
                {
                    "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
                    "SIGMA_RESEARCH_ITERATION_POLICY": "legacy-v1",
                    "SIGMA_RESEARCH_SCHEDULE_POLICY": "legacy-v1",
                    "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
                },
            ),
            ExitStack() as cleanup,
        ):
            # Session diagnostics are written on a background thread.
            cleanup.callback(session_log.flush)
            path = Path(directory) / "role-only.sigma"
            view, strategy, credential, config = await setup(path)

            async def defer_worker(*_args, **_kwargs):
                return None

            async def reject_dispatch(_request):
                raise ReplayMismatch("Role-only admission test must not dispatch")

            with (
                synthetic_transport(credential, config, reject_dispatch),
                patch.object(research_sessions, "_worker", new=defer_worker),
                patch.object(chat, "auth_context", new=AsyncMock(return_value=credential)),
                patch.object(
                    chat,
                    "models",
                    new=AsyncMock(
                        return_value={
                            "connection": {"status": "connected"},
                            "models": [{"id": config["model"], "availability": "available"}],
                        }
                    ),
                ),
            ):
                started = await research_sessions.start_session(
                    str(path),
                    strategy.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                )
                await asyncio.sleep(0)
            identifier = started["id"]
            await research_sessions.control_session(str(path), identifier, "pause")
            original = research_sessions._read(str(path), identifier)
            self.assertEqual(original["supervisor_ceiling_calls"], 0)
            settings = {
                "name": "Renamed role-only session",
                "turn_limit": original["cycle_limit"],
                "supervisor_mode": "none",
            }
            renamed = await research_sessions.update_session_configuration(
                str(path), identifier, settings
            )
            self.assertEqual(renamed["call_limit"], original["call_limit"])
            with self.assertRaisesRegex(projects.ProjectError, "no existing Supervisor"):
                await research_sessions.update_session_configuration(
                    str(path), identifier, {**settings, "supervisor_mode": "medium"}
                )
            saved = research_sessions._read(str(path), identifier)
            self.assertEqual(saved["supervisor_ceiling_calls"], 0)
            self.assertNotIn(session_supervisor.STEERING_KEY, saved["session_settings"])
            session_log.flush()

    async def test_live_steering_changes_at_review_boundary_without_extra_calls(self):
        for historical in (False, True):
            with self.subTest(historical=historical):
                await self.exercise_live_steering(historical)

    async def exercise_live_steering(self, historical):
        from provider_replay import synthetic_transport

        with (
            TemporaryDirectory() as directory,
            patch(
                "sigma.global_research_settings._path",
                return_value=Path(directory) / "research-settings.json",
            ),
            patch.dict(
                os.environ,
                {
                    "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
                    "SIGMA_RESEARCH_ITERATION_POLICY": "legacy-v1",
                    "SIGMA_RESEARCH_SCHEDULE_POLICY": "legacy-v1",
                    "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
                },
            ),
        ):
            path = Path(directory) / "steering.sigma"
            outcomes = "Distinguish established claims from unresolved assumptions."
            view, strategy, credential, config = await setup(path, desired_outcomes=outcomes)
            key = session_supervisor.STEERING_KEY
            received = []
            role_wires = []
            identifier = ""
            first_review = asyncio.Event()
            release_review = asyncio.Event()
            second_review = asyncio.Event()
            release_second = asyncio.Event()
            third_review = asyncio.Event()
            release_third = asyncio.Event()

            async def handler(request):
                payload = json.loads(request.content)
                if "text" in payload:
                    role = payload["text"]["format"]["name"]
                    context = decode_context(payload["input"])
                    role_wires.append((role, context, payload["instructions"]))
                    turn = len(role_wires) // 2 + (len(role_wires) % 2)
                    output = (
                        investigation(turn) if role == "research_investigator" else skeptic(turn)
                    )
                    return httpx.Response(200, json=provider_response(output))
                received.append(payload)
                content = payload["input"][0]["content"]
                self.assertIn("Frozen Research Subject:\nA bounded mathematical question", content)
                self.assertIn(f"Frozen Desired Outcomes:\n{outcomes}", content)
                if len(received) == 1:
                    first_review.set()
                    await asyncio.wait_for(release_review.wait(), timeout=15)
                if len(received) == 2:
                    second_review.set()
                    await asyncio.wait_for(release_second.wait(), timeout=15)
                if len(received) == 3:
                    third_review.set()
                    await asyncio.wait_for(release_third.wait(), timeout=15)
                assessment = json.loads(SUPERVISOR_RESPONSE)
                if len(received) == 2:
                    assessment.update(action="nudge", recipient="ai_1", guidance="reflect")
                if len(received) == 3:
                    assessment.update(action="nudge", recipient="both", guidance="technical prose")
                if len(received) == 4:
                    assessment.update(action="nudge", recipient="both", guidance="clarify")
                return httpx.Response(
                    200,
                    json={
                        "status": "completed",
                        "model": config["model"],
                        "output_text": json.dumps(assessment),
                        "usage": {"input_tokens": 7, "output_tokens": 2},
                    },
                )

            with (
                synthetic_transport(credential, config, handler),
                patch.object(chat, "auth_context", new=AsyncMock(return_value=credential)),
                patch.object(
                    chat,
                    "models",
                    new=AsyncMock(
                        return_value={
                            "connection": {"status": "connected"},
                            "models": [{"id": config["model"], "availability": "available"}],
                        }
                    ),
                ),
            ):
                initial_mode = "heavy" if historical else "light"
                settings = {"turn_limit": 4, "supervisor_mode": initial_mode}

                async def admit():
                    return await research_sessions.start_session(
                        str(path),
                        strategy.id,
                        str(uuid4()),
                        view.project.id,
                        credential["identity"],
                        session_settings=settings,
                    )

                if historical:
                    # Reconstruct an unversioned ordinary saved checkpoint
                    # without modifying any user project or dispatch history.
                    async def defer_worker(*_args, **_kwargs):
                        return None

                    with patch.object(research_sessions, "_worker", new=defer_worker):
                        started = await admit()
                        await asyncio.sleep(0)
                    identifier = started["id"]
                    await research_sessions.control_session(str(path), identifier, "pause")
                    old = research_sessions._read(str(path), identifier)
                    self.assertEqual(old["calls_used"], 0)
                    old["session_settings"].pop(key)
                    research_sessions._save(str(path), old)
                    renamed = await research_sessions.update_session_configuration(
                        str(path), identifier, {**settings, "name": "Historical Heavy"}
                    )
                    self.assertNotIn(key, renamed["session_settings"])
                    self.assertEqual(renamed["call_limit"], old["call_limit"])
                    await research_sessions.control_session(str(path), identifier, "resume")
                else:
                    started = await admit()
                    identifier = started["id"]
                    self.assertEqual(started["session_settings"][key], "steering-v2")
                await asyncio.wait_for(first_review.wait(), timeout=20)
                first = research_sessions._read(str(path), identifier)
                cap = first["call_limit"]
                first_settings = first["supervisor_reviews"][0]["execution_settings"]
                self.assertEqual(first_settings[key], "steering-v2")
                await research_sessions.update_session_configuration(
                    str(path), identifier, {"turn_limit": 4, "supervisor_mode": "medium"}
                )
                release_review.set()
                await asyncio.wait_for(second_review.wait(), timeout=20)
                await research_sessions.update_session_configuration(
                    str(path), identifier, {"turn_limit": 4, "supervisor_mode": "heavy"}
                )
                release_second.set()
                await asyncio.wait_for(third_review.wait(), timeout=20)
                await research_sessions.update_session_configuration(
                    str(path), identifier, {"turn_limit": 4, "supervisor_mode": "none"}
                )
                release_third.set()
                await wait_for(path, identifier)
                saved = research_sessions._read(str(path), identifier)
            self.assertEqual(saved["calls_used"], 12)
            self.assertEqual(saved["call_limit"], cap)
            self.assertEqual(len(role_wires), 8)
            self.assertEqual(len(received), 4)
            reviews = saved["supervisor_reviews"]
            modes = (initial_mode, "medium", "heavy", "none")
            self.assertEqual(
                [review["execution_settings"]["supervisor_mode"] for review in reviews],
                list(modes),
            )
            self.assertEqual(reviews[0]["execution_settings"], first_settings)
            if historical:
                self.assertIn("HEAVY PROCESS SUPERVISION: Deliberately", role_wires[0][2])
            self.assertTrue(
                all(review["execution_settings"][key] == "steering-v2" for review in reviews[1:])
            )
            for payload, mode in zip(received, modes, strict=True):
                self.assertTrue(
                    payload["input"][0]["content"].startswith(
                        session_supervisor.steering_prompt(mode, True) + "\n\n"
                    )
                )
                self.assertEqual(payload["model"], config["model"])
                self.assertEqual(payload["reasoning"]["effort"], config["reasoning_effort"])
                self.assertEqual(
                    payload["instructions"],
                    session_supervisor.INSTRUCTIONS + session_supervisor.SAFE_GUIDANCE_INSTRUCTIONS,
                )
            self.assertEqual(
                reviews[1]["assessment"]["guidance"], session_supervisor.PROCESS_GUIDANCE["reflect"]
            )
            self.assertIn(session_supervisor.PROCESS_GUIDANCE["reflect"], role_wires[4][2])
            self.assertNotIn(session_supervisor.PROCESS_GUIDANCE["reflect"], role_wires[5][2])
            self.assertEqual(reviews[2]["assessment"]["action"], "continue")
            self.assertEqual(reviews[3]["assessment"]["action"], "continue")
            self.assertIsNone(reviews[3]["assessment"]["recipient"])
            self.assertEqual(reviews[3]["assessment"]["guidance"], "")
            self.assertNotIn("technical prose", role_wires[-1][2])
            self.assert_copy_roundtrip(path, saved, directory)

    async def test_known_invalid_obligation_recovery_uses_real_role_transport(self):
        # Compatibility test for the historical validation-recovery scheduler.
        # The live validator no longer rejects otherwise valid scientific output.
        original_accept = research_sessions._accept_obligation_reviews

        def legacy_reject(*args, **kwargs):
            accepted, ignored = original_accept(*args, **kwargs)
            if ignored:
                raise research_sessions.ProjectError(
                    "An addressed obligation needs a complete unretracted supplied argument"
                )
            return accepted, ignored

        with (
            TemporaryDirectory() as directory,
            patch(
                "sigma.global_research_settings._path",
                return_value=Path(directory) / "research-settings.json",
            ),
            ExitStack() as cleanup,
        ):
            # The worker has settled, but its asynchronous log writes may still be queued.
            cleanup.callback(session_log.flush)
            input_cap = 600_000
            for scenario in (
                "corrected",
                "repeated",
                "unknown_usage",
                "unknown_retry",
                "budget_calibration",
                "budget_refused",
            ):
                with self.subTest(scenario=scenario):
                    path = Path(directory) / f"{scenario}.sigma"
                    view, strategy, credential, config = await setup(path)
                    seen = []
                    retry_snapshots = []
                    wire_bounds = []
                    hard_budget = scenario in {"budget_calibration", "budget_refused"}
                    limits = None
                    if hard_budget:
                        limits = research_sessions.save_limits(
                            str(path),
                            {
                                **research_sessions.DEFAULT_LIMITS,
                                "maximum_estimated_cost_usd": 10.0,
                                "maximum_input_tokens_per_session": input_cap,
                            },
                        )
                    original_save = research_sessions._save

                    def inspect_save(
                        project_path, record, snapshots=retry_snapshots, save=original_save
                    ):
                        save(project_path, record)
                        if (
                            any(
                                step.get("validation_recovery_scheduled")
                                for step in record["steps"]
                            )
                            and len(record["steps"]) == 2
                        ):
                            snapshots.append((record["tokens_used"], list(record["current_steps"])))

                    async def handler(request, seen=seen, scenario=scenario, bounds=wire_bounds):
                        bounds.append(len(request.content) + 8192)
                        payload = json.loads(request.content)
                        context = decode_context(payload["input"])
                        role = payload["text"]["format"]["name"]
                        seen.append((role, context))
                        if role == "research_investigator":
                            output = investigation(1)
                            # A claim without a whole argument can be cited, but
                            # it cannot establish closure of an open obligation.
                            output["reasoning_steps"] = []
                        else:
                            self.assertIn("closure_argument=true", payload["instructions"])
                            current = context["evidence_catalog"]["current_investigator"]
                            self.assertFalse(current["closure_argument"])
                            self.assertTrue(current["step_id"])
                            obligation = context["obligation_ledger"][0]
                            retry = len(seen) == 3
                            self.assertEqual(
                                bool(context.get("retry_after_obligation_validation")), retry
                            )
                            if retry:
                                self.assertIn("was rejected", payload["instructions"])
                            if retry and scenario == "unknown_retry":
                                raise httpx.ReadTimeout("fixture timeout", request=request)
                            accepted = retry and scenario in {"corrected", "budget_calibration"}
                            output = skeptic(1)
                            output["reasoning_assessments"] = []
                            output["obligation_reviews"] = [
                                {
                                    "obligation_id": obligation["obligation_id"],
                                    "status": "unresolved" if accepted else "addressed",
                                    "basis_artifact_ids": [],
                                    "basis_step_ids": [] if accepted else [current["step_id"]],
                                    "rationale": "The available material does not settle the obligation.",
                                }
                            ]
                        properties = payload["text"]["format"]["schema"]["properties"]
                        output = {
                            key: value
                            for key, value in output.items()
                            if key in properties or value != []
                        }
                        response = provider_response(output)
                        response["id"] = f"fixture-{len(seen)}"
                        if role == "research_skeptic" and scenario == "unknown_usage":
                            response.pop("usage")
                        if (
                            role == "research_skeptic"
                            and len(seen) == 2
                            and scenario in {"budget_calibration", "budget_refused"}
                        ):
                            # Report known usage within the actual reserved input bound.
                            response["usage"]["input_tokens"] = bounds[-1] - 32
                        return httpx.Response(200, json=response)

                    with (
                        patch.dict(
                            os.environ,
                            {
                                "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
                                "SIGMA_RESEARCH_ITERATION_POLICY": "legacy-v1",
                                "SIGMA_RESEARCH_SCHEDULE_POLICY": "legacy-v1",
                                "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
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
                        patch.object(research_sessions, "execution_capabilities", return_value=[]),
                        patch.object(
                            chat,
                            "respond",
                            new=AsyncMock(
                                return_value={"usage": {"input_tokens": 7, "output_tokens": 2}}
                            ),
                        ),
                        patch.object(chat, "_response_text", return_value=SUPERVISOR_RESPONSE),
                        patch.object(research_sessions, "_save", side_effect=inspect_save),
                        patch.object(
                            research_sessions,
                            "_accept_obligation_reviews",
                            side_effect=legacy_reject,
                        ),
                    ):
                        started = await research_sessions.start_session(
                            str(path),
                            strategy.id,
                            str(uuid4()),
                            view.project.id,
                            credential["identity"],
                            expected_limits=limits,
                            session_settings={"turn_limit": 1, "supervisor_mode": "none"},
                        )
                        await wait_for(path, started["id"])
                        saved = research_sessions._read(str(path), started["id"])
                    attempts = saved["steps"]
                    no_correction = scenario in {"unknown_usage", "budget_refused"}
                    self.assertEqual(len(attempts), 2 if no_correction else 3)
                    self.assertEqual(len(seen), len(attempts))
                    first = attempts[1]
                    self.assertEqual(first["status"], "failed")
                    self.assertEqual(first["failure_kind"], "response_invalid")
                    self.assertEqual(
                        first["response_validation_kind"], "research_validation_failure"
                    )
                    self.assertNotIn("output", first)
                    self.assertEqual(
                        first["provider_input_audit"]["status"], "provider_response_invalid"
                    )
                    self.assertEqual(saved["call_limit"], started["call_limit"])
                    self.assertLessEqual(saved["calls_used"], saved["call_limit"])
                    self.assertEqual(
                        bool(first.get("validation_recovery_scheduled")),
                        scenario != "unknown_usage",
                    )
                    if scenario != "unknown_usage":
                        self.assertEqual(first["token_usage_status"], "reported")
                        self.assertEqual(first["attempt_status"], "usage_estimated")
                        self.assertTrue(retry_snapshots)
                        expected_tokens = 400 if not hard_budget else 200 + wire_bounds[1] + 48
                        self.assertEqual(retry_snapshots[0], (expected_tokens, []))
                    if scenario == "budget_calibration":
                        # Freeze a new session's input ceiling from the measured real wire
                        # bounds, not an in-flight budget mutation or a mocked refusal.
                        input_cap = max(wire_bounds[0], 120 + wire_bounds[1]) + 2048
                    if scenario == "budget_refused":
                        self.assertIn(
                            "No additional Skeptic attempt was dispatched", saved["message"]
                        )
                        self.assertEqual(
                            saved["hard_budget_ledger"]["input_token_limit"], input_cap
                        )
                        self.assertEqual(len(saved["hard_budget_ledger"]["calls"]), 2)
                        self.assertTrue(
                            all(
                                row["status"] == "settled"
                                for row in saved["hard_budget_ledger"]["calls"]
                            )
                        )
                        self.assertIsNotNone(saved["strategy_runs"][0]["pending_investigation"])
                        self.assertEqual(saved["calls_used"], 2)
                    if not no_correction:
                        retry = attempts[2]
                        self.assertEqual(retry["automatic_retry_of"], first["id"])
                        self.assertNotEqual(retry["id"], first["id"])
                        self.assertEqual(retry["cycle"], first["cycle"])
                        self.assertEqual(retry["role"], "skeptic")
                        self.assertFalse(retry.get("validation_recovery_scheduled"))
                    known_role_tokens = sum(
                        step["token_usage"]["input_tokens"] + step["token_usage"]["output_tokens"]
                        for step in attempts
                        if step.get("token_usage_status") == "reported"
                    )
                    known_review_tokens = sum(
                        review["token_usage"]["input_tokens"]
                        + review["token_usage"]["output_tokens"]
                        for review in saved["supervisor_reviews"]
                        if isinstance(review.get("token_usage"), dict)
                    )
                    self.assertEqual(saved["tokens_used"], known_role_tokens + known_review_tokens)
                    if scenario in {"corrected", "budget_calibration"}:
                        self.assertEqual(attempts[2]["status"], "completed")
                        self.assertEqual(len(saved["artifacts"]), 1)
                        self.assertEqual(
                            attempts[2]["output"]["obligation_reviews"][0]["status"], "unresolved"
                        )
                    else:
                        self.assertFalse(saved["artifacts"])
                        self.assertFalse(
                            any(step["status"] == "completed" for step in attempts[1:])
                        )

    async def test_supervisor_invalid_then_valid_pair_preserves_usage_and_research(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "supervisor-validation.sigma"
            view, strategy, credential, config = await setup(path)
            responses = [
                {
                    "usage": {"input_tokens": 7, "output_tokens": 2},
                    "status": "completed",
                    "model": config["model"],
                    "output_text": "private sentinel invalid JSON",
                },
                {
                    "usage": {"input_tokens": 11, "output_tokens": 3},
                    "status": "completed",
                    "model": config["model"],
                    "output_text": SUPERVISOR_RESPONSE,
                },
            ]

            async def provider(record, role, context, timeout_seconds=None, step_id=None):
                del context, timeout_seconds
                saved = research_sessions._read(str(path), record["id"])
                step = next(item for item in saved["steps"] if item["id"] == step_id)
                cycle = step["cycle"]
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                return output, {"input_tokens": 120, "output_tokens": 90}

            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
                        "SIGMA_RESEARCH_ITERATION_POLICY": "legacy-v1",
                        "SIGMA_RESEARCH_SCHEDULE_POLICY": "legacy-v1",
                    },
                ),
                patch.object(
                    research_sessions, "auth_context", new=AsyncMock(return_value=credential)
                ),
                patch.object(
                    research_sessions, "configuration", new=AsyncMock(return_value=config)
                ),
                patch.object(research_sessions, "_call", new=AsyncMock(side_effect=provider)),
                patch.object(chat, "respond", new=AsyncMock(side_effect=responses)) as supervisor,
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
                saved = research_sessions._read(str(path), session["id"])
            self.assertEqual(supervisor.await_count, 2)
            failed, completed = saved["supervisor_reviews"]
            self.assertEqual(failed["status"], "failed")
            self.assertEqual(failed["failure_stage"], "assessment_validation")
            self.assertEqual(failed["failure_kind"], "response_invalid")
            self.assertEqual(failed["validation_code"], "invalid_json")
            self.assertTrue(failed["provider_response_observed"])
            self.assertEqual(failed["attempt_status"], "settled")
            self.assertEqual(failed["token_usage"], responses[0]["usage"])
            self.assertNotIn("assessment", failed)
            self.assertNotIn("original_process_proposal", failed)
            self.assertNotIn("private sentinel", json.dumps(failed))
            self.assertEqual(completed["status"], "completed")
            self.assertEqual(completed["attempt_status"], "settled")
            self.assertEqual(completed["token_usage"], responses[1]["usage"])
            self.assertNotEqual(failed["id"], completed["id"])
            self.assertNotEqual(failed["pair_key"], completed["pair_key"])
            self.assertEqual(
                [call.kwargs["conversation_id"] for call in supervisor.await_args_list],
                [failed["id"], completed["id"]],
            )
            self.assertEqual(saved["calls_used"], 6)
            self.assertEqual(len(saved["artifacts"]), 2)
            self.assertEqual(
                len([step for step in saved["steps"] if step["status"] == "completed"]), 4
            )
            self.assertEqual(saved["tokens_reserved"], 0)

    async def test_saved_dispatch_and_pair_through_real_worker(self):
        results = []
        with TemporaryDirectory() as directory:
            for profile in ("legacy-v1", "paired-v1"):
                path = Path(directory) / f"{profile}.sigma"
                view, strategy, credential, config = await setup(path)
                calls = []

                async def provider(
                    record,
                    role,
                    context,
                    timeout_seconds=None,
                    step_id=None,
                    path=path,
                    profile=profile,
                    calls=calls,
                ):
                    del timeout_seconds
                    saved = research_sessions._read(str(path), record["id"])
                    step = next(item for item in saved["steps"] if item["id"] == step_id)
                    self.assertEqual(saved["iteration_contract_version"], profile)
                    self.assertEqual(step["status"], "running")
                    calls.append((role, context["question"]))
                    if profile == "paired-v1":
                        self.assertEqual(
                            step["iteration_dispatch"]["question"], context["question"]
                        )
                        self.assertEqual(
                            step["iteration_dispatch"]["action_id"],
                            f"{step['strategy_id']}:1:{role}",
                        )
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
                        session_settings={"turn_limit": 1, "supervisor_mode": "none"},
                    )
                    await wait_for(path, session["id"])
                    saved = research_sessions._read(str(path), session["id"])
                self.assertEqual(saved["iteration_contract_version"], profile)
                self.assertEqual(saved["status"], "ended")
                self.assertEqual([role for role, _ in calls], ["investigator", "skeptic"])
                self.assertEqual(saved["calls_used"], 3)
                self.assertEqual(supervisor.await_count, 1)
                self.assertEqual(saved["supervisor_reviews"][0]["status"], "completed")
                self.assertEqual(len(saved["artifacts"]), 1)
                artifact = saved["artifacts"][0]
                if profile == "paired-v1":
                    checkpoint = artifact["iteration_checkpoint"]
                    self.assertEqual(checkpoint["investigator_step_id"], saved["steps"][0]["id"])
                    self.assertEqual(checkpoint["skeptic_step_id"], saved["steps"][1]["id"])
                    self.assertEqual(checkpoint["next_question"], artifact["next_question"])
                    self.assertEqual(checkpoint["decision"], artifact["coordinator_decision"])
                    self.assert_copy_roundtrip(path, saved, directory)
                else:
                    self.assertNotIn("iteration_checkpoint", artifact)
                results.append((calls, artifact["coordinator_decision"], artifact["next_question"]))
        self.assertEqual(results[0], results[1])

    def assert_copy_roundtrip(self, path, saved, directory):
        imported = Path(directory) / "imported.sigma"
        project_transfer.import_project(json.loads(project_transfer.export_project(path)), imported)
        with patch.object(projects, "projects_root", return_value=Path(directory)):
            copied = projects.save_project_as(path, "Iteration contract copy")
        for destination in (imported, copied.path):
            records = research_sessions._all(str(destination))
            self.assertEqual(len(records), 1)
            restored = records[0]
            self.assertNotEqual(restored["id"], saved["id"])
            self.assertEqual(restored["iteration_contract_version"], "paired-v1")
            self.assertEqual(
                restored["artifacts"][0]["iteration_checkpoint"],
                saved["artifacts"][0]["iteration_checkpoint"],
            )
            self.assertEqual(
                [step["iteration_dispatch"] for step in restored["steps"]],
                [step["iteration_dispatch"] for step in saved["steps"]],
            )
            self.assertEqual(restored["calls_used"], saved["calls_used"])
            self.assertEqual(restored["session_settings"], saved["session_settings"])
            self.assertEqual(
                [review.get("execution_settings") for review in restored["supervisor_reviews"]],
                [review.get("execution_settings") for review in saved["supervisor_reviews"]],
            )

    async def test_cancel_and_resume_at_committed_boundaries(self):
        with TemporaryDirectory() as directory:
            for phase in (
                "before_dispatch",
                "investigator",
                "skeptic",
                "decision",
                "committed_pair",
            ):
                for restart in (False, True):
                    for profile in ("legacy-v1", "adaptive-v1"):
                        with self.subTest(phase=phase, restart=restart, profile=profile):
                            await self.exercise_resume_boundary(
                                Path(directory), phase, restart, profile
                            )

    async def exercise_resume_boundary(self, root, phase, restart, profile):
        path = root / f"{phase}-{restart}-{profile}.sigma"
        view, strategy, credential, config = await setup(path)
        original_save = research_sessions._save
        interrupted = False
        crash_snapshot = None
        calls = []

        def save_then_interrupt(project_path, record):
            nonlocal interrupted, crash_snapshot
            original_save(project_path, record)
            if interrupted or record["status"] != "running":
                return
            branch = record["strategy_runs"][0]
            hit = (
                phase == "before_dispatch"
                and not record["steps"]
                or phase == "investigator"
                and branch.get("pending_investigation") is not None
                or phase == "skeptic"
                and branch.get("pending_skeptic") is not None
                or phase == "decision"
                and branch.get("pending_iteration_proposal") is not None
                or phase == "committed_pair"
                and len(record["artifacts"]) == 1
            )
            if hit:
                interrupted = True
                crash_snapshot = research_sessions._read(str(path), record["id"])
                raise asyncio.CancelledError

        async def provider(record, role, _context, timeout_seconds=None, step_id=None):
            del timeout_seconds
            saved = research_sessions._read(str(path), record["id"])
            step = next(item for item in saved["steps"] if item["id"] == step_id)
            calls.append((step["cycle"], role, step_id))
            cycle = step["cycle"]
            self.assertEqual(step["iteration_dispatch"]["question"], _context["question"])
            output = investigation(cycle) if role == "investigator" else skeptic(cycle)
            if profile == "adaptive-v1":
                output["next_opportunities"] = []
                if role == "skeptic":
                    output["prior_opportunity_outcome"] = None
            return output, {"input_tokens": 120, "output_tokens": 90}

        with (
            patch.dict(
                os.environ,
                {
                    "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
                    "SIGMA_RESEARCH_ITERATION_POLICY": profile,
                    "SIGMA_RESEARCH_SCHEDULE_POLICY": "legacy-v1",
                },
            ),
            patch.object(research_sessions, "auth_context", new=AsyncMock(return_value=credential)),
            patch.object(research_sessions, "configuration", new=AsyncMock(return_value=config)),
            patch.object(research_sessions, "_call", new=AsyncMock(side_effect=provider)),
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
                session_settings={"turn_limit": 2, "supervisor_mode": "none"},
            )
            await wait_for(path, session["id"])
            self.assertTrue(interrupted, phase)
            if restart:
                # Restore the exact durable pre-crash image, not cancellation cleanup.
                assert crash_snapshot is not None
                original_save(str(path), crash_snapshot)
                research_sessions._recover(research_sessions._read(str(path), session["id"]))
            paused = research_sessions._read(str(path), session["id"])
            self.assertEqual(paused["status"], "paused")
            preserved = [
                step["id"] for step in paused["steps"] if step.get("status") == "completed"
            ]
            self.assertEqual(
                len(preserved),
                {
                    "before_dispatch": 0,
                    "investigator": 1,
                    "skeptic": 2,
                    "decision": 2,
                    "committed_pair": 2,
                }[phase],
            )
            pending = paused["strategy_runs"][0].get("pending_iteration_proposal")
            if phase == "decision":
                self.assertIsNotNone(pending)
                pair = accepted_pair(paused, paused["strategy_runs"][0], session["id"], 1)
                restore_proposal(pair, pending)
                if profile == "adaptive-v1":
                    self.assertEqual(
                        selected_question(pair, pending["adaptive"]), pending["next_question"]
                    )
                with self.assertRaises(ValueError):
                    restore_proposal(pair, {**pending, "cycle": 2})
            os.environ["SIGMA_RESEARCH_ITERATION_CONTRACT"] = "legacy-v1"
            os.environ["SIGMA_RESEARCH_ITERATION_POLICY"] = "legacy-v1"
            original_propose = LegacyPolicy.propose
            original_adaptive_propose = AdaptivePolicy.propose

            def guard_replay(policy, observation):
                if phase == "decision":
                    self.assertNotEqual(observation.pair.scope.cycle, 1)
                return original_propose(policy, observation)

            def guard_adaptive_replay(policy, observation):
                self.assertEqual(profile, "adaptive-v1")
                if phase == "decision":
                    self.assertNotEqual(observation.pair.scope.cycle, 1)
                return original_adaptive_propose(policy, observation)

            with (
                patch.object(LegacyPolicy, "propose", new=guard_replay),
                patch.object(AdaptivePolicy, "propose", new=guard_adaptive_replay),
            ):
                await research_sessions.control_session(str(path), session["id"], "resume")
                await wait_for(path, session["id"])
            final = research_sessions._read(str(path), session["id"])
        self.assertEqual(final["status"], "ended")
        self.assertEqual(final["iteration_contract_version"], "paired-v1")
        self.assertEqual(
            final.get("iteration_policy_version"),
            "adaptive-v1" if profile == "adaptive-v1" else None,
        )
        self.assertEqual(
            [(cycle, role) for cycle, role, _ in calls],
            [(1, "investigator"), (1, "skeptic"), (2, "investigator"), (2, "skeptic")],
        )
        self.assertEqual(len({step_id for _, _, step_id in calls}), 4)
        self.assertEqual(len(final["artifacts"]), 2)
        if phase == "decision":
            self.assertEqual(final["artifacts"][0]["iteration_checkpoint"]["proposal"], pending)
        self.assertEqual(final["calls_used"], 6)
        self.assertEqual([step["id"] for step in final["steps"]][: len(preserved)], preserved)
        for artifact in final["artifacts"]:
            checkpoint = artifact["iteration_checkpoint"]
            self.assertEqual(checkpoint["next_question"], artifact["next_question"])

    async def test_dispatched_unknown_restart_retains_liability(self):
        with TemporaryDirectory() as directory, ExitStack() as cleanup:
            cleanup.callback(session_log.flush)
            path = Path(directory) / "unknown.sigma"
            view, strategy, credential, config = await setup(path)
            limits = {
                **research_sessions.DEFAULT_LIMITS,
                "maximum_estimated_cost_usd": 10.0,
                "maximum_input_tokens_per_session": 600_000,
            }
            limits = research_sessions.save_limits(str(path), limits)
            crash_snapshot = None

            async def provider(record, role, context, timeout_seconds=None, step_id=None):
                nonlocal crash_snapshot
                del timeout_seconds
                self.assertEqual(role, "investigator")
                crash_snapshot = research_sessions._read(str(path), record["id"])
                step = crash_snapshot["steps"][-1]
                self.assertEqual(step["id"], step_id)
                self.assertEqual(step["iteration_dispatch"]["question"], context["question"])
                self.assertIsNotNone(crash_snapshot["hard_budget_ledger"])
                raise asyncio.CancelledError

            with (
                patch.dict(os.environ, {"SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1"}),
                patch.object(
                    research_sessions, "auth_context", new=AsyncMock(return_value=credential)
                ),
                patch.object(
                    research_sessions, "configuration", new=AsyncMock(return_value=config)
                ),
                patch.object(
                    research_sessions, "_call", new=AsyncMock(side_effect=provider)
                ) as transport,
                patch.object(research_sessions, "execution_capabilities", return_value=[]),
            ):
                session = await research_sessions.start_session(
                    str(path),
                    strategy.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                    expected_limits=limits,
                    session_settings={"turn_limit": 1, "supervisor_mode": "none"},
                )
                await wait_for(path, session["id"])
                assert crash_snapshot is not None
                research_sessions._save(str(path), crash_snapshot)
                recovered = research_sessions._recover(
                    research_sessions._read(str(path), session["id"])
                )
                self.assertEqual(recovered["status"], "paused")
                step = recovered["steps"][0]
                self.assertEqual(step["status"], "interrupted")
                self.assertEqual(
                    step["iteration_dispatch"], crash_snapshot["steps"][0]["iteration_dispatch"]
                )
                ledger = recovered["hard_budget_ledger"]
                self.assertEqual(ledger["calls"][0]["call_id"], step["id"])
                self.assertEqual(ledger["calls"][0]["status"], "unknown")
                self.assertEqual(
                    ledger["blocked_reason"], "Provider call outcome or usage is unknown"
                )
                self.assertEqual(recovered["artifacts"], [])
                await asyncio.sleep(0)
                self.assertEqual(transport.await_count, 1)


if __name__ == "__main__":
    unittest.main()
