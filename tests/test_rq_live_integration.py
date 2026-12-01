"""Detached offline integration fixture for the general-case live admission train.

All inputs are synthetic and created through the actual zero-dispatch preview.
The fixture cannot assert historical ONP custody or authorize a live request.
"""

from __future__ import annotations

import os
import unittest
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from provider_replay import deny_network

from sigma import global_research_settings, project_types, rq_benchmarks
from sigma import research_sessions as sessions
from sigma import rq_bounded_admission as bounded
from sigma import rq_campaign_budget as campaign
from sigma.projects import create_strategy, initialize_project
from sigma.research_budget import BudgetExceeded
from sigma.rq_architecture_profiles import profiles
from sigma.rq_case_adjudication import freeze_case
from sigma.rq_general_case_protocol import (
    freeze_case_protocol,
    validate_case_consent,
    validate_case_slot,
)
from sigma.rq_historical_input import freeze_history_projection, validate_history_projection

MODEL = "gpt-6.1-sol"
EFFORT = "high"
SETTINGS = {"turn_limit": 1, "supervisor_mode": "none"}
STAGES = ("pre_stagnation", "blocked")


def configure_method_sources(root: Path) -> None:
    """Use actual project-type settings, with no remote methodology acquisition."""
    common = project_types.common_references()["research_standards_references"]
    mathematical = next(item for item in project_types.builtin_types() if item.id == "mathematical")
    project_types.replace_custom_types(
        [],
        reference_preferences_update={
            "common": {"research_standards_references": [row["url"] for row in common]},
            mathematical.id: {
                "research_standards_references": [
                    row["url"] for row in mathematical.research_standards_references
                ]
            },
        },
    )


async def actual_preview(root: Path, stage: str) -> dict:
    """Capture actual physical controls without registry claim, save, or provider calls."""
    path = root / f"{stage}.sigma"
    objective = f"Synthetic {stage} input: establish the finite claim from supplied facts."
    view = initialize_project(
        path,
        "Synthetic local calibration fixture",
        objective,
        research_mode="mathematical",
        ai_model=MODEL,
        reasoning_effort=EFFORT,
    )
    strategy = create_strategy(
        path, "Finite argument", "Check assumptions and derive a justified result."
    ).project.strategies[0]
    sessions.save_limits(
        str(path),
        {
            **sessions.NEW_DEFAULT_LIMITS,
            "session_duration_minutes": 10,
            "maximum_estimated_cost_usd": 4.0,
            "maximum_input_tokens_per_session": 200_000,
            "output_tokens_per_call": 4000,
        },
    )
    profile = profiles()["paired_control"]
    with (
        patch.dict(os.environ, profile.experiment_environment()),
        patch.object(sessions, "auth_context", side_effect=AssertionError("auth")),
        patch.object(sessions, "configuration", side_effect=AssertionError("discovery")),
        patch.object(sessions, "_worker", side_effect=AssertionError("worker")),
        patch.object(sessions, "_save", side_effect=AssertionError("session write")),
    ):
        queued = await sessions.preview_bounded_arm(
            str(path),
            strategy.id,
            str(uuid4()),
            view.project.id,
            session_id=str(uuid4()),
            model=MODEL,
            reasoning_effort=EFFORT,
            deadline_at=(datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
            session_settings=SETTINGS,
            total_output_token_limit=8000,
        )
    assert sessions._all(str(path)) == []
    assert bounded.KEY not in queued
    assert queued["hard_budget_ledger"]["calls"] == []
    assert queued["hard_budget_ledger"]["strict_output_cap"] is True
    profile.verify_saved(queued)
    return queued


def source_access(queued: dict) -> dict:
    source = {
        "methodology": queued["research_method_sources"],
        "uploaded": queued.get("uploaded_project_evidence", []),
    }
    return {
        "mode": "bounded_live",
        "source_sha256": rq_benchmarks.freeze(source),
        "external_acquisition": False,
        "external_tools": False,
        "external_synthesis": False,
    }


def fresh_inventory(queued: dict) -> dict:
    """The actual new synthetic projects have independently known empty history."""
    assert queued["prior_session_findings"] == []
    assert queued["prior_session_obligations"] == []
    assert queued["prior_session_failures"] == []
    return {
        "prior_session_findings": [],
        "prior_session_obligations": [],
        "prior_session_failures": [],
        "approved_continuations": deepcopy(queued.get("approved_continuations")),
        "initial_question_provenance": {
            "primary": deepcopy(queued.get("initial_question_source")),
            "strategies": [
                {
                    "strategy_id": row["strategy_id"],
                    "source": deepcopy(row.get("initial_question_source")),
                }
                for row in queued["strategy_runs"]
            ],
        },
    }


def historical_projection(queued: dict) -> dict:
    access = source_access(queued)
    return freeze_history_projection(
        queued,
        access=access,
        expected_source_sha256=access["source_sha256"],
        history_inventory=fresh_inventory(queued),
    )


def frozen_case_from_preview(stage: str, queued: dict) -> dict:
    """Use actual starting input and explicit synthetic no-external-access custody."""
    projection = historical_projection(queued)
    access = projection["access"]
    return freeze_case(
        {
            "version": "rq-general-case-v1",
            "case_id": f"synthetic-{stage}",
            "category": "onp",
            "partition": "historical_exploratory",
            "objective": queued["problem"],
            "evaluator_id": "synthetic-independent-fixture",
            "rubric": rq_benchmarks.RUBRIC_VERSION,
            "advances": [
                {"id": "material-1", "criterion": "Establish the claim with valid reasoning."}
            ],
            "starting_state_sha256": rq_benchmarks.freeze(projection["starting_input"]),
            "access_sha256": rq_benchmarks.freeze(access),
            "source_snapshot_sha256": access["source_sha256"],
            "custody_commitment_sha256": rq_benchmarks.freeze({"synthetic_fixture_only": stage}),
        }
    )


class LiveIntegrationPreviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_actual_preview_and_case_input_are_not_interchangeable(self):
        """Independently retain two real preview records, never claim private history."""
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_PROJECTS_ROOT": str(root),
                        "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
                        "SIGMA_RQ_BOUNDED_ARMS_ENABLED": "0",
                    },
                ),
                patch.object(project_types, "_store_path", return_value=root / "types.json"),
                patch.object(
                    global_research_settings, "_path", return_value=root / "settings.json"
                ),
                deny_network(),
            ):
                configure_method_sources(root)
                previews = {stage: await actual_preview(root, stage) for stage in STAGES}
                cases = {
                    stage: frozen_case_from_preview(stage, queued)
                    for stage, queued in previews.items()
                }
                snapshots = {
                    stage: rq_benchmarks.freeze(queued) for stage, queued in previews.items()
                }
                args: dict[str, Any] = {
                    "phase": "historical_calibration",
                    "cases": cases,
                    "snapshots": snapshots,
                    "reviewer_seed": 17,
                }
                protocol = freeze_case_protocol(**args)
                self.assertEqual(len(protocol["slots"]), 8)
                self.assertFalse(protocol["production_launch_authorized"])
                # Allocation ceilings come from real preview controls. These are
                # synthetic allocation bindings, not RED's physical live manifest.
                allocations: list[dict[str, Any]] = []
                for slot in protocol["slots"]:
                    queued = previews[slot["case_key"]]
                    limits = {key: queued["hard_budget_ledger"][key] for key in campaign.LIMITS}
                    kind = "paired" if slot["arm"] == "paired_control" else "comparator"
                    if kind == "comparator":
                        limits["call_limit"] = 1
                        limits["total_output_token_limit"] = limits["output_tokens_per_call"]
                    allocations.append(
                        {
                            "slot_id": slot["slot_id"],
                            "kind": kind,
                            "binding_sha256": rq_benchmarks.freeze(
                                {
                                    "synthetic_allocation_only": slot["slot_id"],
                                    "preview_sha256": snapshots[slot["case_key"]],
                                }
                            ),
                            "limits": limits,
                        }
                    )
                review_limits = {
                    **allocations[0]["limits"],
                    "call_limit": 1,
                    "cost_limit_usd": 8.0,
                }
                allocations.append(
                    {
                        "slot_id": "fixture-review",
                        "kind": "review",
                        "binding_sha256": rq_benchmarks.freeze(
                            {"synthetic_review_only": protocol["sha256"]}
                        ),
                        "limits": review_limits,
                    }
                )
                ceilings = {
                    "total_cost_nanos": 40_000_000_000,
                    "total_calls": sum(row["limits"]["call_limit"] for row in allocations),
                    "total_input": sum(row["limits"]["input_token_limit"] for row in allocations),
                    "total_output": sum(
                        row["limits"]["total_output_token_limit"] for row in allocations
                    ),
                }
                budget = campaign.freeze_campaign(allocations, **ceilings)
                budget_path = root / "fixture-campaign.json"
                campaign.initialize(budget_path, budget, budget["sha256"])
                report = campaign.campaign_report(budget_path, budget, budget["sha256"])
                self.assertEqual(report["unclaimed_slots"], 9)
                self.assertEqual(
                    report["groups"]["treatment"]["allocated_cost_nanos"], 32_000_000_000
                )
                self.assertEqual(report["groups"]["review"]["allocated_cost_nanos"], 8_000_000_000)
                self.assertIsNone(report["groups"]["treatment"]["reported_tokens"])
                with self.assertRaises(BudgetExceeded):
                    campaign.freeze_campaign(
                        allocations, **{**ceilings, "total_cost_nanos": 39_999_999_999}
                    )
                authorization_digest = rq_benchmarks.freeze(
                    {"synthetic_fixture_only": True, "campaign": budget["sha256"]}
                )
                consent = {
                    "mode": "bounded_live",
                    "case_protocol_sha256": protocol["sha256"],
                    "authorization_sha256": authorization_digest,
                    "campaign_sha256": budget["sha256"],
                }
                validate_case_consent(
                    protocol,
                    protocol["sha256"],
                    consent=consent,
                    expected_authorization_sha256=authorization_digest,
                    expected_campaign_sha256=budget["sha256"],
                )
                with self.assertRaises(ValueError):
                    validate_case_consent(
                        protocol,
                        protocol["sha256"],
                        consent=consent,
                        expected_authorization_sha256=authorization_digest,
                        expected_campaign_sha256="c" * 64,
                    )
                for slot in protocol["slots"]:
                    stage = slot["case_key"]
                    queued = previews[stage]
                    observed_case = frozen_case_from_preview(stage, queued)
                    observed = {
                        "case_sha256": observed_case["sha256"],
                        "snapshot_sha256": snapshots[stage],
                        **{
                            key: observed_case[key]
                            for key in (
                                "starting_state_sha256",
                                "access_sha256",
                                "source_snapshot_sha256",
                                "custody_commitment_sha256",
                            )
                        },
                    }
                    validation: dict[str, Any] = {
                        **args,
                        "slot_id": slot["slot_id"],
                        "observed_commitments": observed,
                    }
                    self.assertEqual(
                        validate_case_slot(protocol, protocol["sha256"], **validation), slot
                    )
                    other = STAGES[1] if stage == STAGES[0] else STAGES[0]
                    foreign = frozen_case_from_preview(other, previews[other])
                    with self.assertRaises(ValueError):
                        validate_case_slot(
                            protocol,
                            protocol["sha256"],
                            **{
                                **validation,
                                "observed_commitments": {
                                    "case_sha256": foreign["sha256"],
                                    **{
                                        key: foreign[key]
                                        for key in observed
                                        if key not in {"case_sha256", "snapshot_sha256"}
                                    },
                                    "snapshot_sha256": snapshots[other],
                                },
                            },
                        )
                    changed = deepcopy(queued)
                    changed["strategy_runs"][0]["current_question"] += " Changed."
                    changed["matched_arm_initial_questions"][0]["question"] += " Changed."
                    with self.assertRaises(ValueError):
                        validate_case_slot(
                            protocol,
                            protocol["sha256"],
                            **{
                                **validation,
                                "observed_commitments": {
                                    **observed,
                                    "starting_state_sha256": rq_benchmarks.freeze(
                                        historical_projection(changed)["starting_input"]
                                    ),
                                },
                            },
                        )
                with self.assertRaises(ValueError):
                    validate_case_consent(
                        protocol,
                        protocol["sha256"],
                        consent={
                            "mode": "mock_fixture_only",
                            "case_protocol_sha256": protocol["sha256"],
                            "authorization_sha256": "a" * 64,
                            "campaign_sha256": "b" * 64,
                        },
                        expected_authorization_sha256="a" * 64,
                        expected_campaign_sha256="b" * 64,
                    )
                self.assertNotEqual(
                    cases[STAGES[0]]["starting_state_sha256"],
                    cases[STAGES[1]]["starting_state_sha256"],
                )
                for stage, queued in previews.items():
                    original = deepcopy(queued)
                    projection = historical_projection(queued)
                    access = source_access(queued)
                    inventory = fresh_inventory(queued)
                    starting = validate_history_projection(
                        queued,
                        projection,
                        projection["sha256"],
                        access=access,
                        history_inventory=inventory,
                    )
                    self.assertEqual(
                        rq_benchmarks.freeze(starting), cases[stage]["starting_state_sha256"]
                    )
                    changed = deepcopy(queued)
                    changed["strategy_runs"][0]["current_question"] += " Changed."
                    with self.assertRaises(ValueError):
                        validate_history_projection(
                            changed,
                            projection,
                            projection["sha256"],
                            access=access,
                            history_inventory=inventory,
                        )
                    omitted = deepcopy(queued)
                    omitted["prior_session_findings_omitted"] = 1
                    with self.assertRaises(ValueError):
                        validate_history_projection(
                            omitted,
                            projection,
                            projection["sha256"],
                            access=access,
                            history_inventory=inventory,
                        )
                    with self.assertRaises(ValueError):
                        validate_history_projection(
                            queued,
                            projection,
                            projection["sha256"],
                            access={**access, "external_acquisition": True},
                            history_inventory=inventory,
                        )
                    self.assertEqual(queued, original)
                    self.assertEqual(sessions._all(queued["project_path"]), [])
                    self.assertIsNone(
                        bounded.registered_arm(queued["project_path"], queued["project_id"])
                    )


if __name__ == "__main__":
    unittest.main()
