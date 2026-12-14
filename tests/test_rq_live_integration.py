"""Detached offline integration fixture for the general-case live admission train.

All inputs are synthetic and created through the actual zero-dispatch preview.
The fixture cannot assert historical ONP custody or authorize a live request.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import inspect
import io
import json
import os
import shutil
import subprocess
import tarfile
import unittest
from collections import Counter
from contextlib import redirect_stdout
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import httpx
from provider_replay import deny_network, synthetic_transport
from research_sessions_part1 import investigation, provider_response, skeptic, wait_for
from test_research_iteration_contracts import SUPERVISOR_RESPONSE
from test_rq_local_empirical import exercise_actual_live_review_packet

from sigma import (
    chat,
    chatgpt_auth,
    global_research_settings,
    project_bundle,
    project_transfer,
    project_types,
    rq_benchmarks,
    session_log,
)
from sigma import research_sessions as sessions
from sigma import rq_bounded_admission as bounded
from sigma import rq_campaign_budget as campaign
from sigma import rq_historical_prepare as prepare
from sigma import rq_historical_runner as runner
from sigma import rq_live_calibration as live
from sigma import rq_live_review as review_port
from sigma import rq_local_empirical as local
from sigma.projects import ProjectError, create_strategy, initialize_project, inspect_project
from sigma.research_budget import BudgetExceeded, new_ledger
from sigma.rq_architecture_profiles import profiles
from sigma.rq_case_adjudication import freeze_case
from sigma.rq_general_case_protocol import (
    freeze_case_protocol,
    read_live_scientific_report,
    validate_case_consent,
    validate_case_slot,
)
from sigma.rq_historical_input import freeze_history_projection, validate_history_projection
from sigma.rq_historical_restore import (
    HistoricalRestoreError,
    _rebind,
    decode_historical_export,
    restore_historical_project,
    verify_historical_restore,
)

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


def canonical_bytes(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


async def create_historical_stage(root: Path, stage: str, *, v4: bool = False) -> dict[str, Any]:
    """Run one ordinary synthetic pair, retain its complete export and independent indexes."""
    fresh = await actual_preview(root, stage)
    path = Path(fresh["project_path"])
    strategy_id = fresh["strategy_runs"][0]["strategy_id"]
    credential = {
        "mode": "api_key",
        "identity": "api_key",
        "token": "fixture-only-key",
        "status": "connected",
    }
    config = {"available": True, "model": MODEL, "reasoning_effort": EFFORT}
    # Retain a real unsuccessful attempt with known usage before the accepted pair.
    failed_requests = []

    def invalid_response(_request):
        failed_requests.append(1)
        raw = provider_response({"invalid": "synthetic malformed scientific output"})
        raw.update({"id": f"historical-failure-{uuid4()}", "model": MODEL})
        return httpx.Response(200, json=raw)

    with synthetic_transport(credential, config, invalid_response):
        failed_start = await sessions.start_session(
            str(path),
            strategy_id,
            str(uuid4()),
            fresh["project_id"],
            "api_key",
            session_settings=SETTINGS,
        )
        await wait_for(path, failed_start["id"])
        session_log.flush()
    failed = sessions._read(str(path), failed_start["id"])
    assert failed_requests and failed["status"] == "failed"
    assert all(
        row["status"] in {"settled", "rejected"} for row in failed["hard_budget_ledger"]["calls"]
    )
    failed_attempt = next(step["id"] for step in failed["steps"] if step["status"] == "failed")
    seen: list[str | None] = []

    def handler(request):
        payload = json.loads(request.content)
        name = (payload.get("text") or {}).get("format", {}).get("name")
        seen.append(name)
        if name is None:
            response = provider_response(json.loads(SUPERVISOR_RESPONSE))
        elif name == "research_investigator":
            inquiry = investigation(1)
            inquiry["prior_session_failure_attempt_ids"] = [failed_attempt]
            response = provider_response(inquiry)
        elif name == "research_skeptic":
            response = provider_response(skeptic(1))
        else:
            raise AssertionError(f"Unexpected ordinary historical route: {name}")
        response.update({"id": f"historical-fixture-{uuid4()}", "model": MODEL})
        for item in response.get("output", []):
            if item.get("type") == "message":
                item["role"] = "assistant"
        return httpx.Response(200, json=response)

    # Ordinary Supervisor uses chat's independent auth and model discovery ports.
    # Use the real isolated preference store and synthetic discovery metadata;
    # all three actual response requests still traverse the same mock HTTP seam.
    with (
        TemporaryDirectory() as auth_home,
        patch.dict(
            os.environ,
            {"OPENAI_API_KEY": credential["token"], "SIGMA_AUTH_HOME": auth_home},
        ),
        patch.object(
            chat,
            "models",
            return_value={
                "connection": {"status": "connected"},
                "models": [{"id": MODEL, "availability": "available"}],
            },
        ),
        synthetic_transport(credential, config, handler),
    ):
        await chatgpt_auth.select("api_key")
        started = await sessions.start_session(
            str(path),
            strategy_id,
            str(uuid4()),
            fresh["project_id"],
            "api_key",
            session_settings=SETTINGS,
        )
        await wait_for(path, started["id"])
        session_log.flush()
    saved = sessions._read(str(path), started["id"])
    assert saved["status"] == "ended"
    assert len(saved["artifacts"]) == 1
    ledger = saved["hard_budget_ledger"]
    assert isinstance(ledger, dict)
    assert ledger.get("strict_output_cap") is not True
    statuses = [row.get("status") for row in ledger["calls"]]
    assert statuses == ["settled", "settled", "settled"], (
        statuses,
        seen,
        saved.get("supervisor_reviews"),
    )
    assert seen == ["research_investigator", "research_skeptic", None], seen
    prior_id = str(uuid4())
    obligations = sessions._prior_session_obligations_index(str(path), prior_id, [strategy_id])
    findings = sessions._prior_session_findings_index(
        str(path),
        prior_id,
        strategy_ids=[strategy_id],
        obligation_source_ids={
            artifact_id
            for row in obligations[0]
            for artifact_id in row.get("source_artifact_ids", [])
        },
    )
    failures = sessions._prior_session_failures_index(str(path), prior_id)
    assert findings[0] and obligations[0] and failures[0]
    assert (findings[1], obligations[1], failures[1]) == (0, 0, 0)
    original_records, unavailable = sessions.read_session_snapshot(str(path))
    assert unavailable == 0
    followup = sessions._saved_followup_questions(original_records, [strategy_id], findings[0])[
        strategy_id
    ]
    if v4:
        # The real product exporter archives binary and JSON artifacts. These
        # are neutral fixture artifacts, not new scientific inputs.
        archive = path / "artifacts" / "fixture-preservation"
        archive.mkdir(parents=True)
        (archive / "binary.dat").write_bytes(bytes(range(256)) * 16)
        (archive / "metadata.json").write_bytes(
            canonical_bytes({"description": "synthetic archive", "rows": [1, 2, 3]})
        )
        (archive / "notes.txt").write_bytes(b"synthetic UTF-8 artifact\n")
        raw = project_transfer.export_project(path)
        assert json.loads(raw)["version"] == 4
    else:
        raw = project_bundle.encode(path)
    return {
        "followup": followup,
        "path": path,
        "strategy_id": strategy_id,
        "objective": fresh["problem"],
        "raw": raw,
        "snapshot_sha256": hashlib.sha256(raw).hexdigest(),
        "findings": findings[0],
        "obligations": obligations[0],
        "failures": failures[0],
        "custody_bytes": canonical_bytes({"synthetic_fixture_only": stage}),
    }


async def restore_stage_preview(
    root: Path, stage: dict[str, Any], name: str, deadline: str
) -> dict[str, Any]:
    """Make a real independent physical copy; never splice a positive admission record."""
    target = root / f"{name}.json"
    receipt = restore_historical_project(stage["raw"], stage["snapshot_sha256"], target)
    restored = inspect_project(target)
    with (
        patch.object(sessions, "_worker", side_effect=AssertionError("preview dispatch")),
        patch.object(sessions, "configuration", side_effect=AssertionError("discovery")),
        patch.object(sessions, "auth_context", side_effect=AssertionError("auth")),
    ):
        queued = await sessions.preview_bounded_arm(
            str(target),
            stage["strategy_id"],
            str(uuid4()),
            restored.project.id,
            session_id=str(uuid4()),
            model=MODEL,
            reasoning_effort=EFFORT,
            deadline_at=deadline,
            session_settings=SETTINGS,
            total_output_token_limit=8000,
            historical_restore_receipt=receipt,
            expected_restore_sha256=receipt["sha256"],
        )
    mapping = receipt["identity_mapping"]
    inventory = {
        "prior_session_findings": _rebind(stage["findings"], mapping),
        "prior_session_obligations": _rebind(stage["obligations"], mapping),
        "prior_session_failures": _rebind(stage["failures"], mapping),
        "approved_continuations": None,
        "initial_question_provenance": {
            "primary": _rebind(stage["followup"], mapping),
            "strategies": [
                {
                    "strategy_id": stage["strategy_id"],
                    "source": _rebind(stage["followup"], mapping),
                }
            ],
        },
    }
    logical_source = live._logical_starting(
        {
            "methodology": queued["research_method_sources"],
            "uploaded": queued.get("uploaded_project_evidence", []),
        },
        receipt,
    )
    source_bytes = canonical_bytes(logical_source)
    access = {
        **source_access(queued),
        "source_sha256": hashlib.sha256(source_bytes).hexdigest(),
    }
    # Independent source rows must survive the exact physical copy projection.
    # A useful failure identifies the actual differing synthetic field, rather
    # than retrying blind or weakening the complete inventory equality.
    for key in ("prior_session_findings", "prior_session_obligations", "prior_session_failures"):
        expected_rows = inventory[key]
        actual_rows = queued[key]
        assert len(actual_rows) == len(expected_rows), (
            key,
            len(expected_rows),
            len(actual_rows),
        )
        for expected, actual in zip(expected_rows, actual_rows, strict=True):
            differences = {
                field: (expected.get(field), actual.get(field))
                for field in set(expected) | set(actual)
                if expected.get(field) != actual.get(field)
            }
            assert not differences, (key, differences)
    projection = freeze_history_projection(
        queued,
        access=access,
        expected_source_sha256=access["source_sha256"],
        history_inventory=inventory,
    )
    logical = live._logical_starting(projection["starting_input"], receipt)
    assert logical["prior_findings"] == stage["findings"]
    assert logical["prior_obligations"] == stage["obligations"]
    assert logical["prior_failures"] == stage["failures"]
    assert logical["objective"] == stage["objective"]
    assert logical["initial_question_provenance"]["primary"] == stage["followup"]
    records, unavailable = sessions.read_session_snapshot(str(target))
    assert unavailable == 0
    verify_historical_restore(target, receipt, receipt["sha256"], records)
    return {
        "preview": queued,
        "projection": projection,
        "inventory": inventory,
        "receipt": receipt,
        "source_bytes": source_bytes,
        "access": access,
        "logical": logical,
    }


class HistoricalPhysicalBindingTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_eight_slots_bind_distinct_physical_restores_and_exact_raw_sources(self):
        await self._exercise_roster(fault=True)

    async def test_complete_historical_transport_and_preassigned_review_roundtrip(self):
        await self._exercise_roster(fault=False)

    async def test_historical_bridge_rejects_interrupted_active_claim(self):
        await self._exercise_roster(fault=False, ambiguous=True)

    async def test_v4_archive_preservation_legacy_and_rejection(self):
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with (
                patch.dict(
                    os.environ,
                    {
                        **profiles()["paired_control"].experiment_environment(),
                        "SIGMA_PROJECTS_ROOT": str(root),
                        "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
                    },
                ),
                patch.object(project_types, "_store_path", return_value=root / "types.json"),
                patch.object(
                    global_research_settings, "_path", return_value=root / "settings.json"
                ),
                deny_network(),
            ):
                configure_method_sources(root)
                stage = await create_historical_stage(root, "archive-compatibility", v4=True)
                payload = json.loads(stage["raw"])
                members = project_transfer.decode_bundle(payload)
                self.assertEqual(members, decode_historical_export(stage["raw"]))
                rows = prepare.restore._sessions(members)
                self.assertGreaterEqual(len(rows), 2)
                # A structurally valid old saved record can contain source or
                # omission metadata that is NOT eligible for bounded preview.
                # Preserve it without inventing scientific completeness.
                record = max(rows.values(), key=lambda row: row["session_number"])
                name = f"research-sessions/{record['id']}.json"
                old = deepcopy(record)
                old["prior_session_findings_omitted"] = 3
                old["prior_session_findings_omitted_source_ids"] = ["synthetic-omitted-source"]
                old["research_method_sources"] = {
                    **old.get("research_method_sources", {}),
                    "sources": [{"url": "https://example.invalid/retained"}],
                }
                # Older saves may omit later optional fields. Do not fill them.
                old.pop("prior_session_failure_omitted_attempt_ids", None)
                old.pop("backend_build_commit", None)
                old_project = json.loads(members["project.json"])
                old_project["schema_version"] = 12
                old_project.pop("desired_outcomes")
                old_project.pop("paper_requirements")
                legacy_members = {
                    **members,
                    name: canonical_bytes(old),
                    "project.json": canonical_bytes(old_project),
                }
                archive_text = b"retained legacy paper attachment\n"
                legacy_members["artifacts/generated_papers/fixture-note.txt"] = archive_text
                older_v4 = canonical_bytes(project_transfer.make_bundle(legacy_members))
                destination = root / "older-v4.json"
                receipt = restore_historical_project(
                    older_v4, hashlib.sha256(older_v4).hexdigest(), destination
                )
                restored, unavailable = sessions.read_session_snapshot(str(destination))
                self.assertEqual(unavailable, 0)
                self.assertEqual(len(restored), len(rows))
                copied = next(
                    row for row in restored if row["id"] == receipt["identity_mapping"][old["id"]]
                )
                expected = _rebind(old, receipt["identity_mapping"])
                expected["continuation_history_origin"] = {
                    "kind": "rekeyed_copy",
                    "session_id": old["id"],
                    "project_id": old["project_id"],
                    "ancestors": [old["id"]],
                }
                self.assertEqual(copied, expected)
                self.assertEqual(
                    json.loads(project_bundle.read_file(destination, "project.json")),
                    _rebind(old_project, receipt["identity_mapping"]),
                )
                self.assertEqual(
                    project_bundle.read_file(destination, "artifacts/papers/fixture-note.txt"),
                    archive_text,
                )
                self.assertIn(
                    "artifacts/generated_papers/fixture-note.txt", receipt["original_members"]
                )
                self.assertIn("artifacts/papers/fixture-note.txt", receipt["restored_members"])
                self.assertFalse(receipt["dispatch_authorized"])
                verify_historical_restore(destination, receipt, receipt["sha256"], restored)
                # Exact legacy v1/v2/v3 formats remain supported, not migrated
                # through v4's canonical interchange naming path.
                for version in (1, 2, 3):
                    if version == 1:
                        files = {
                            key: base64.b64encode(value).decode("ascii")
                            for key, value in members.items()
                        }
                        raw = canonical_bytes(
                            {"format": project_bundle.FORMAT, "version": version, "files": files}
                        )
                    elif version == 2:
                        files = {
                            key: {
                                "$sigma_bundle_encoding": "base64",
                                "data": base64.b64encode(value).decode("ascii"),
                            }
                            for key, value in members.items()
                        }
                        raw = canonical_bytes(
                            {"format": project_bundle.FORMAT, "version": version, "files": files}
                        )
                    else:
                        raw = canonical_bytes(project_bundle.portable_bundle(members))
                    target = root / f"legacy-{version}.json"
                    legacy_receipt = restore_historical_project(
                        raw, hashlib.sha256(raw).hexdigest(), target
                    )
                    self.assertEqual(len(legacy_receipt["history_record_sha256"]), len(rows))
                    self.assertEqual(
                        project_bundle.read_file(
                            target, "artifacts/fixture-preservation/binary.dat"
                        ),
                        bytes(range(256)) * 16,
                    )

                # Exercise the real v4 archive reader, not a mocked decoder.
                def archive_entry(names):
                    stream = io.BytesIO()
                    with tarfile.open(fileobj=stream, mode="w") as tar:
                        for member_name, kind in names:
                            info = tarfile.TarInfo(member_name)
                            info.type = kind
                            if kind == tarfile.REGTYPE:
                                info.size = 1
                                tar.addfile(info, io.BytesIO(b"x"))
                            else:
                                info.linkname = "/private/fixture"
                                tar.addfile(info)
                    data = stream.getvalue()
                    packed = project_transfer.compress_archive(
                        data, project_transfer.MAX_ARCHIVE_FRAME_BYTES
                    )
                    return {
                        "encoding": project_transfer.ARCHIVE_ENCODING,
                        "uncompressed_size": len(data),
                        "sha256": hashlib.sha256(data).hexdigest(),
                        "data": base64.b64encode(packed).decode("ascii"),
                    }

                archive = payload["artifacts"]
                malformed = [
                    {**payload, "artifacts": {**archive, "sha256": "0" * 64}},
                    {**payload, "artifacts": {**archive, "uncompressed_size": -1}},
                    {
                        **payload,
                        "artifacts": {
                            **archive,
                            "uncompressed_size": project_transfer.MAX_ARCHIVE_BYTES + 1,
                        },
                    },
                    {
                        **payload,
                        "artifacts": {
                            **archive,
                            "uncompressed_size": archive["uncompressed_size"] + 1,
                        },
                    },
                    {**payload, "artifacts": {**archive, "data": "not base64"}},
                ]
                for entries in (
                    [("artifacts/../escape", tarfile.REGTYPE)],
                    [("artifacts/link", tarfile.SYMTYPE)],
                    [("artifacts/a", tarfile.REGTYPE), ("artifacts/a", tarfile.REGTYPE)],
                    [("artifacts/a", tarfile.REGTYPE), ("artifacts/a/b", tarfile.REGTYPE)],
                    [("outside", tarfile.REGTYPE)],
                ):
                    malformed.append({**payload, "artifacts": archive_entry(entries)})
                for index, invalid in enumerate(malformed):
                    raw = canonical_bytes(invalid)
                    target = root / f"rejected-{index}.json"
                    with self.assertRaises(HistoricalRestoreError) as rejected:
                        restore_historical_project(raw, hashlib.sha256(raw).hexdigest(), target)
                    self.assertEqual(rejected.exception.reason, "EXPORT_DECODER_REJECTED")
                    self.assertFalse(target.exists())
                diagnostics = canonical_bytes({**payload, "diagnostics": {}})
                with self.assertRaises(HistoricalRestoreError) as rejected:
                    restore_historical_project(
                        diagnostics,
                        hashlib.sha256(diagnostics).hexdigest(),
                        root / "diagnostics-rejected.json",
                    )
                self.assertEqual(rejected.exception.reason, "PRIVATE_DIAGNOSTICS_UNSUPPORTED")
                duplicate_json = stage["raw"].replace(
                    b'"version": 4', b'"version": 4, "version": 4'
                )
                self.assertNotEqual(duplicate_json, stage["raw"])
                with self.assertRaises(HistoricalRestoreError) as rejected:
                    decode_historical_export(duplicate_json)
                self.assertEqual(rejected.exception.reason, "EXPORT_DECODER_REJECTED")
                # A rehashed active history is still ineligible for structural
                # restore; decoder acceptance cannot bypass the history gate.
                active = canonical_bytes(
                    project_transfer.make_bundle(
                        {**members, name: canonical_bytes({**record, "status": "running"})}
                    )
                )
                with self.assertRaises(HistoricalRestoreError) as rejected:
                    restore_historical_project(
                        active, hashlib.sha256(active).hexdigest(), root / "active-rejected.json"
                    )
                self.assertEqual(
                    rejected.exception.reason, "HISTORICAL_PROJECT_OR_SESSION_REJECTED"
                )
                self.assertFalse((root / "active-rejected.json").exists())
                # Original source export is still generated from unmodified
                # ordinary research and exactly retained bytes.
                self.assertEqual(project_transfer.export_project(stage["path"]), stage["raw"])

    async def test_provider_free_preparation_of_actual_historical_originals(self):
        """Exercise the public utility with original ordinary-session exports."""
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with (
                patch.dict(
                    os.environ,
                    {
                        **profiles()["paired_control"].experiment_environment(),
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
                stages = {key: await create_historical_stage(root, key, v4=True) for key in STAGES}
                deadline = (datetime.now(UTC) + timedelta(minutes=9)).isoformat()
                originals: dict[str, Any] = {}
                stage_inputs: dict[str, Any] = {}
                input_names: set[str] = set()
                expected_limits: dict[str, Any] = {}
                starting_by_stage: dict[str, Any] = {}
                frozen_cases: dict[str, Any] = {}

                def raw_ref(name, raw):
                    live._write_once(root / name, raw)
                    input_names.add(name)
                    return {"file": name, "sha256": hashlib.sha256(raw).hexdigest()}

                def record_ref(name, value):
                    return raw_ref(name, live._record_bytes(value))

                for key, stage in stages.items():
                    original_ref = raw_ref(key + "-original.json", stage["raw"])
                    originals[key] = {
                        "path": str(root / original_ref["file"]),
                        "sha256": original_ref["sha256"],
                    }
                    # Synthetic source-side fixture has independently captured complete
                    # original finding/obligation/failure and question rows.
                    clone = await restore_stage_preview(
                        root, stage, key + "-expected-input", deadline
                    )
                    logical = clone["logical"]
                    restored_path = Path(clone["preview"]["project_path"])
                    self.assertEqual(
                        project_bundle.read_file(
                            restored_path, "artifacts/fixture-preservation/binary.dat"
                        ),
                        bytes(range(256)) * 16,
                    )
                    self.assertEqual(
                        project_bundle.read_file(
                            restored_path, "artifacts/fixture-preservation/notes.txt"
                        ),
                        b"synthetic UTF-8 artifact\n",
                    )
                    self.assertEqual(logical["prior_findings"], stage["findings"])
                    self.assertEqual(logical["prior_obligations"], stage["obligations"])
                    self.assertEqual(logical["prior_failures"], stage["failures"])
                    starting_by_stage[key] = logical
                    mapping = clone["receipt"]["identity_mapping"]
                    inventory = _rebind(
                        clone["inventory"], {value: name for name, value in mapping.items()}
                    )
                    self.assertEqual(inventory["prior_session_findings"], stage["findings"])
                    ledger = clone["preview"]["hard_budget_ledger"]
                    limits = {name: ledger[name] for name in campaign.LIMITS}
                    if expected_limits:
                        self.assertEqual(expected_limits, limits)
                    expected_limits = limits
                    members = decode_historical_export(stage["raw"])
                    self.assertEqual(
                        members["artifacts/fixture-preservation/binary.dat"],
                        bytes(range(256)) * 16,
                    )
                    records = prepare.restore._sessions(members)
                    boundary = max(records.values(), key=lambda row: row["session_number"])
                    boundary_file = f"research-sessions/{boundary['id']}.json"
                    sidecar = raw_ref(key + "-scientific.bin", b"fixture-hidden-oracle-sentinel")
                    evaluator = {
                        "version": "rq-historical-evaluator-input-v1",
                        "stage": key,
                        "case_id": "fixture-" + key,
                        "evaluator_id": "fixture-evaluator",
                        "objective": logical["objective"],
                        "advances": [
                            {"id": "finite", "criterion": "Independently check the finite claim."}
                        ],
                        "scientific_sidecar_sha256": sidecar["sha256"],
                    }
                    stage_input = {
                        "stage": key,
                        "original_sha256": original_ref["sha256"],
                        "project_id": boundary["project_id"],
                        "boundary_session_id": boundary["id"],
                        "boundary_session_sha256": hashlib.sha256(
                            members[boundary_file]
                        ).hexdigest(),
                        "strategy_id": stage["strategy_id"],
                        "inventory": record_ref(key + "-inventory.json", inventory),
                        "starting": record_ref(key + "-starting.json", logical),
                        "access": record_ref(key + "-access.json", clone["access"]),
                        "source": raw_ref(key + "-source.bin", clone["source_bytes"]),
                        "custody": raw_ref(key + "-custody.bin", stage["custody_bytes"]),
                        "evaluator": record_ref(key + "-evaluator.json", evaluator),
                        "scientific_sidecar": sidecar,
                    }
                    stage_inputs[key] = stage_input
                    frozen_cases[key] = freeze_case(
                        {
                            "version": "rq-general-case-v1",
                            "case_id": evaluator["case_id"],
                            "category": "onp",
                            "partition": "historical_exploratory",
                            "objective": evaluator["objective"],
                            "evaluator_id": evaluator["evaluator_id"],
                            "rubric": rq_benchmarks.RUBRIC_VERSION,
                            "advances": evaluator["advances"],
                            "starting_state_sha256": rq_benchmarks.freeze(logical),
                            "access_sha256": rq_benchmarks.freeze(clone["access"]),
                            "source_snapshot_sha256": stage_input["source"]["sha256"],
                            "custody_commitment_sha256": stage_input["custody"]["sha256"],
                        }
                    )
                expected_protocol = freeze_case_protocol(
                    "historical_calibration",
                    frozen_cases,
                    snapshots={key: row["sha256"] for key, row in originals.items()},
                    reviewer_seed=17,
                )
                reviewers = ["fixture-review-one", "fixture-review-two"]
                reviewer_consents = {
                    identifier: record_ref(
                        identifier + "-consent.json",
                        {
                            "version": "rq-historical-review-consent-v1",
                            "reviewer_id": identifier,
                            "phase": "historical_calibration",
                            "protocol_sha256": expected_protocol["sha256"],
                            "qualified": True,
                            "independent": True,
                            "prior_answer_exposure": False,
                            "consents": True,
                        },
                    )
                    for identifier in reviewers
                }
                review_limits = {**expected_limits, "call_limit": 1, "cost_limit_usd": 0.8}
                runtime: dict[str, Any] = {
                    "model": MODEL,
                    "reasoning_effort": EFFORT,
                    "session_settings": SETTINGS,
                    "total_output_token_limit": expected_limits["total_output_token_limit"],
                    "deadline_at": deadline,
                    "expected_limits": expected_limits,
                    "pricing_reviewed_at": datetime.now(UTC).isoformat(),
                    "schedule_seconds": [1] * 8,
                    "contingency_seconds": 5,
                }
                specification: dict[str, Any] = {
                    "version": prepare.VERSION,
                    "stages": {
                        key: record_ref(key + "-input.json", value)
                        for key, value in stage_inputs.items()
                    },
                    "runtime": runtime,
                    "credential_digest": bounded.credential_fingerprint("fixture-only-key"),
                    "custodian": "fixture-independent-custodian",
                    "reviewer_seed": 17,
                    "review": {
                        "reviewers": reviewers,
                        "consents": reviewer_consents,
                        "producers": ["fixture-producer"],
                        "blocks": [
                            {
                                "case_key": key,
                                "block": block,
                                "primary": reviewers[0],
                                "secondary": (
                                    reviewers[1] if key == STAGES[0] and block == 1 else None
                                ),
                            }
                            for key in STAGES
                            for block in (1, 2)
                        ],
                        "limits": review_limits,
                    },
                    "campaign": {
                        "total_cost_nanos": 40_000_000_000,
                        "total_calls": 4 * expected_limits["call_limit"] + 4 + 10,
                        "total_input": 18 * expected_limits["input_token_limit"],
                        "total_output": (
                            14 * expected_limits["total_output_token_limit"]
                            + 4 * expected_limits["output_tokens_per_call"]
                        ),
                    },
                }
                spec_ref = record_ref("prepare-input.json", specification)
                checkout = Path(__file__).resolve().parents[1]
                head = (
                    await asyncio.to_thread(
                        subprocess.check_output,
                        ["git", "rev-parse", "HEAD"],
                        cwd=checkout,
                        text=True,
                    )
                ).strip()
                originals_before = {
                    key: Path(ref["path"]).read_bytes() for key, ref in originals.items()
                }
                os.environ.pop("OPENAI_API_KEY", None)
                forbidden = AssertionError("Preparation must not dispatch or authorize")
                real_start = sessions.start_session

                async def preview_only_start(*args, **kwargs):
                    # preview_bounded_arm delegates to the real start_session;
                    # allow its explicit private preview marker, never a start.
                    call = inspect.signature(real_start).bind(*args, **kwargs)
                    call.apply_defaults()
                    values = call.arguments
                    preview = values["_bounded_preview"]
                    self.assertIsInstance(preview, dict)
                    self.assertEqual(
                        set(preview),
                        {"session_id", "model", "reasoning_effort", "deadline_at", "limits"},
                    )
                    self.assertEqual(values["expected_binding"], "api_key")
                    self.assertIsNone(values["matched_arm_slot"])
                    self.assertIsNone(values["_bounded_queued_capture"])
                    self.assertFalse(values["browser_presence_required"])
                    self.assertFalse(values["continue_using_saved_type_settings"])
                    receipt, expected = values["_bounded_historical_restore"]
                    self.assertEqual(receipt["sha256"], expected)
                    self.assertEqual(preview["model"], MODEL)
                    self.assertEqual(preview["reasoning_effort"], EFFORT)
                    self.assertEqual(preview["deadline_at"], deadline)
                    path = values["path"]
                    self.assertTrue(Path(path).is_relative_to(root))
                    before = sessions.read_session_snapshot(path)
                    with patch.object(sessions, "_save", side_effect=forbidden) as save:
                        result = await real_start(*args, **kwargs)
                        save.assert_not_called()
                    self.assertEqual(sessions.read_session_snapshot(path), before)
                    self.assertEqual(result["id"], preview["session_id"])
                    self.assertEqual(result["hard_budget_ledger"]["calls"], [])
                    self.assertNotIn(bounded.KEY, result)
                    return result

                with (
                    patch.object(sessions, "_worker", side_effect=forbidden) as worker,
                    patch.object(sessions, "configuration", side_effect=forbidden) as discovery,
                    patch.object(sessions, "auth_context", side_effect=forbidden) as auth_context,
                    patch.object(
                        sessions, "start_session", side_effect=preview_only_start
                    ) as start,
                    patch.object(bounded, "register_arm", side_effect=forbidden) as register,
                    patch.object(campaign, "initialize", side_effect=forbidden) as initialize,
                    patch.object(campaign, "claim_slot", side_effect=forbidden) as claim,
                    patch.object(live, "run_paired_slot", side_effect=forbidden) as paired,
                    patch.object(live, "run_unaided_slot", side_effect=forbidden) as comparator,
                ):

                    async def invoke(ref, *, action="prepare", run_root=root, files=originals):
                        return await prepare.prepare_historical(
                            run_root, checkout, head, files, action=action, specification=ref
                        )

                    cli_args = [
                        "--root",
                        str(root),
                        "--checkout-sha",
                        head,
                        "--pre-stagnation",
                        originals[STAGES[0]]["path"],
                        "--pre-sha256",
                        originals[STAGES[0]]["sha256"],
                        "--blocked",
                        originals[STAGES[1]]["path"],
                        "--blocked-sha256",
                        originals[STAGES[1]]["sha256"],
                    ]
                    # First invocation needs no reviewer, model, key or invented case.
                    with redirect_stdout(io.StringIO()) as output:
                        result = await asyncio.to_thread(
                            prepare.main, ["--action", "check", *cli_args]
                        )
                    self.assertEqual(result, 2)
                    check = json.loads(output.getvalue())
                    self.assertEqual(check["provider_calls"], 0)
                    self.assertFalse(check["launch_authorized"])
                    self.assertEqual(
                        set(check["stages"].values()),
                        {"STRUCTURE_VERIFIED_BOUNDED_INPUT_UNVERIFIED"},
                    )
                    # A malformed earlier export must not prevent checking
                    # the other independently pinned original.
                    invalid_root = root / "independent-check"
                    invalid_root.mkdir(mode=0o700)
                    invalid = json.loads(stages[STAGES[0]]["raw"])
                    invalid["artifacts"]["sha256"] = "0" * 64
                    invalid_raw = canonical_bytes(invalid)
                    invalid_path = invalid_root / "invalid.json"
                    live._write_once(invalid_path, invalid_raw)
                    independent = {
                        **originals,
                        STAGES[0]: {
                            "path": str(invalid_path),
                            "sha256": hashlib.sha256(invalid_raw).hexdigest(),
                        },
                    }
                    mixed = await invoke(
                        None, action="check", run_root=invalid_root, files=independent
                    )
                    self.assertEqual(mixed["status"], "NO_GO_REJECTED")
                    self.assertEqual(
                        mixed["stages"],
                        {
                            STAGES[0]: "EXPORT_DECODER_REJECTED",
                            STAGES[1]: "STRUCTURE_VERIFIED_BOUNDED_INPUT_UNVERIFIED",
                        },
                    )
                    self.assertFalse(mixed["launch_authorized"])
                    self.assertFalse((invalid_root / "unsigned-preparation.json").exists())
                    self.assertFalse((invalid_root / "campaign-journal.json").exists())
                    self.assertEqual(invalid_path.read_bytes(), invalid_raw)
                    key = STAGES[0]
                    wrong = deepcopy(originals)
                    wrong[key]["sha256"] = "0" * 64
                    with self.assertRaises(ValueError):
                        await invoke(spec_ref, files=wrong)
                    with self.assertRaises(ValueError):
                        await invoke(spec_ref, files=dict.fromkeys(STAGES, originals[key]))
                    link = root / "original-link.json"
                    link.symlink_to(originals[key]["path"])
                    wrong = deepcopy(originals)
                    wrong[key]["path"] = str(link)
                    with self.assertRaises(ValueError):
                        await invoke(spec_ref, files=wrong)
                    link.unlink()
                    link.hardlink_to(originals[key]["path"])
                    with self.assertRaises(ValueError):
                        await invoke(spec_ref, files=wrong)
                    link.unlink()

                    wrong_stage = {**stage_inputs[key], "stage": STAGES[1]}
                    wrong_boundary = {**stage_inputs[key], "boundary_session_sha256": "0" * 64}
                    wrong_source = {
                        **stage_inputs[key],
                        "source": raw_ref("changed-source.bin", b"changed original source"),
                    }
                    evaluator = prepare._json_ref(root, stage_inputs[key]["evaluator"])
                    wrong_evaluator = {
                        **stage_inputs[key],
                        "evaluator": record_ref(
                            "wrong-evaluator.json", {**evaluator, "objective": "changed objective"}
                        ),
                    }
                    wrong_access = {
                        **stage_inputs[key],
                        "access": record_ref(
                            "external-access.json",
                            {
                                **prepare._json_ref(root, stage_inputs[key]["access"]),
                                "external_tools": True,
                            },
                        ),
                    }
                    wrong_criteria = {
                        **stage_inputs[key],
                        "evaluator": record_ref(
                            "empty-criteria.json", {**evaluator, "advances": []}
                        ),
                    }
                    evaluator_conflict = {
                        **stage_inputs[key],
                        "evaluator": record_ref(
                            "conflicting-evaluator.json",
                            {**evaluator, "evaluator_id": "fixture-producer"},
                        ),
                    }
                    duplicate_criteria = {
                        **stage_inputs[key],
                        "evaluator": record_ref(
                            "duplicate-criteria.json",
                            {
                                **evaluator,
                                "advances": [
                                    {"id": "a", "criterion": "Finite claim"},
                                    {"id": "b", "criterion": " finite  CLAIM "},
                                ],
                            },
                        ),
                    }
                    wrong_sidecar = {
                        **stage_inputs[key],
                        "scientific_sidecar": {
                            **stage_inputs[key]["scientific_sidecar"],
                            "sha256": "0" * 64,
                        },
                    }
                    for index, wrong_input in enumerate(
                        (
                            evaluator_conflict,
                            duplicate_criteria,
                            wrong_sidecar,
                            wrong_stage,
                            wrong_boundary,
                            wrong_source,
                            wrong_evaluator,
                            wrong_access,
                            wrong_criteria,
                        )
                    ):
                        wrong_spec = {
                            **specification,
                            "stages": {
                                **specification["stages"],
                                key: record_ref(f"wrong-stage-{index}.json", wrong_input),
                            },
                        }
                        with self.assertRaises(ValueError):
                            await invoke(record_ref(f"wrong-spec-{index}.json", wrong_spec))
                    bad_runtime = (
                        {**runtime, "model": "not-a-real-model"},
                        {**runtime, "reasoning_effort": "not-a-real-effort"},
                        {**runtime, "schedule_seconds": [100] * 8},
                        {
                            **runtime,
                            "expected_limits": {
                                **expected_limits,
                                "input_price_per_million": (
                                    expected_limits["input_price_per_million"] + 1
                                ),
                            },
                        },
                        {**runtime, "schedule_seconds": [3600] * 8},
                        {**runtime, "deadline_at": "2000-01-01T00:00:00+00:00"},
                        {
                            **runtime,
                            "expected_limits": {
                                **expected_limits,
                                "input_price_per_million": 0,
                            },
                        },
                    )
                    for index, bad in enumerate(bad_runtime):
                        with self.assertRaises((ValueError, KeyError)):
                            await invoke(
                                record_ref(
                                    f"wrong-runtime-{index}.json", {**specification, "runtime": bad}
                                )
                            )
                    for index, bad in enumerate(
                        (
                            {
                                **specification,
                                "review": {
                                    **specification["review"],
                                    "consents": {},
                                },
                            },
                            {
                                **specification,
                                "review": {
                                    **specification["review"],
                                    "producers": [reviewers[0]],
                                },
                            },
                            {
                                **specification,
                                "campaign": {
                                    **specification["campaign"],
                                    "total_cost_nanos": 41_000_000_000,
                                },
                            },
                            {
                                **specification,
                                "campaign": {
                                    **specification["campaign"],
                                    "total_calls": 1,
                                },
                            },
                        )
                    ):
                        with self.assertRaises(ValueError):
                            await invoke(record_ref(f"wrong-phase-{index}.json", bad))
                    # Exact protocol-specific consent, not just a valid raw hash.
                    review_spec = specification["review"]
                    changed_cases = deepcopy(frozen_cases)
                    changed_case = changed_cases[key]
                    changed_case["advances"] = [
                        {"id": "changed", "criterion": "A distinct synthetic criterion."}
                    ]
                    changed_cases[key] = freeze_case(
                        {k: v for k, v in changed_case.items() if k != "sha256"}
                    )
                    changed_protocol = freeze_case_protocol(
                        "historical_calibration",
                        changed_cases,
                        snapshots={stage: row["sha256"] for stage, row in originals.items()},
                        reviewer_seed=17,
                    )
                    with self.assertRaises(ValueError):
                        prepare._review_plan(root, changed_protocol, review_spec)
                    reviewer = reviewers[0]
                    old_consent = prepare._json_ref(root, reviewer_consents[reviewer])
                    bad_consent = record_ref(
                        "wrong-consent.json", {**old_consent, "protocol_sha256": "0" * 64}
                    )
                    conflicting_blocks = deepcopy(review_spec["blocks"])
                    conflicting_blocks[0]["secondary"] = reviewer
                    for index, review_input in enumerate(
                        (
                            {
                                **review_spec,
                                "consents": {**reviewer_consents, reviewer: bad_consent},
                            },
                            {**review_spec, "blocks": conflicting_blocks},
                        )
                    ):
                        ref = record_ref(
                            f"cli-invalid-review-{index}.json",
                            {**specification, "review": review_input},
                        )
                        with redirect_stdout(io.StringIO()) as output:
                            result = await asyncio.to_thread(
                                prepare.main,
                                [
                                    "--action",
                                    "prepare",
                                    *cli_args,
                                    "--spec",
                                    ref["file"],
                                    "--spec-sha256",
                                    ref["sha256"],
                                ],
                            )
                        self.assertEqual(result, 2)
                        self.assertEqual(json.loads(output.getvalue())["status"], "NO_GO_REJECTED")
                        self.assertNotIn(reviewer, output.getvalue())
                        self.assertFalse((root / "unsigned-preparation.json").exists())
                    plan, allocations = prepare._review_plan(root, expected_protocol, review_spec)
                    reversed_plan, reversed_allocations = prepare._review_plan(
                        root,
                        expected_protocol,
                        {**review_spec, "blocks": review_spec["blocks"][::-1]},
                    )
                    self.assertEqual(plan, reversed_plan)
                    self.assertEqual(allocations, reversed_allocations)
                    ranks = [
                        rq_benchmarks.freeze(
                            {
                                "purpose": "rq-review-presentation-v1",
                                "seed": 17,
                                "protocol_sha256": expected_protocol["sha256"],
                                "review_slot_id": row["slot_id"],
                            }
                        )
                        for row in allocations
                    ]
                    self.assertEqual(ranks, sorted(ranks))
                    self.assertFalse((root / "prepare-projects").exists())
                    occupied = root / "protocol.json"
                    live._write_once(occupied, b"fixture-existing-output")
                    with self.assertRaises(ValueError):
                        await invoke(spec_ref)
                    self.assertEqual(occupied.read_bytes(), b"fixture-existing-output")
                    occupied.unlink()
                    self.assertFalse((root / "prepare-projects").exists())
                    # Fully rehashed independent inventory that omits a real original
                    # failure must be rejected by the actual projection, not just a hash.
                    bad_root = root / "wrong-projection"
                    bad_root.mkdir(mode=0o700)
                    bad_inventory = prepare._json_ref(root, stage_inputs[key]["inventory"])
                    self.assertTrue(bad_inventory["prior_session_failures"])
                    bad_inventory["prior_session_failures"] = []
                    bad_input = {
                        **stage_inputs[key],
                        "inventory": record_ref("missing-failure.json", bad_inventory),
                    }
                    bad_spec = {
                        **specification,
                        "stages": {
                            **specification["stages"],
                            key: record_ref("missing-failure-input.json", bad_input),
                        },
                    }
                    bad_ref = record_ref("missing-failure-spec.json", bad_spec)
                    for name in input_names:
                        shutil.copy2(root / name, bad_root / name)
                    with self.assertRaises(ValueError):
                        await invoke(bad_ref, run_root=bad_root)
                    self.assertFalse((bad_root / "unsigned-preparation.json").exists())

                    # Check and partial preparation never certify a supplied but
                    # unvalidated review/campaign. Use separate exclusive roots.
                    missing_root = root / "missing-evaluator"
                    missing_root.mkdir(mode=0o700)
                    absent = {
                        **stage_inputs[key],
                        "evaluator": None,
                        "scientific_sidecar": None,
                    }
                    missing_ref = record_ref(
                        "missing-evaluator-spec.json",
                        {
                            **specification,
                            "stages": {
                                **specification["stages"],
                                key: record_ref("missing-evaluator-stage.json", absent),
                            },
                        },
                    )
                    for name in input_names:
                        shutil.copy2(root / name, missing_root / name)
                    try:
                        pending = await invoke(missing_ref, run_root=missing_root)
                    except prepare.PreparationError as exc:
                        raise AssertionError(
                            "Synthetic evaluator-pending draft failed"
                        ) from exc.__context__
                    self.assertIn(key + "_independent_evaluator", pending["missing"])
                    self.assertFalse((missing_root / "draft-protocol.json").exists())
                    self.assertFalse((missing_root / "unsigned-preparation.json").exists())
                    pending_root = root / "unchecked-review"
                    pending_root.mkdir(mode=0o700)
                    pending_spec = {
                        **specification,
                        "review": {**review_spec, "consents": {}},
                        "campaign": {**specification["campaign"], "total_calls": 1},
                    }
                    pending_ref = record_ref("unchecked-input.json", pending_spec)
                    for name in input_names:
                        shutil.copy2(root / name, pending_root / name)
                    pending = await invoke(pending_ref, action="check", run_root=pending_root)
                    self.assertIn("full_unsigned_native_assembly", pending["missing"])
                    self.assertIn("review_supplied_not_validated", pending["missing"])
                    self.assertIn("campaign_supplied_not_validated", pending["missing"])
                    self.assertFalse((pending_root / "unsigned-preparation.json").exists())
                    try:
                        draft = await invoke(
                            record_ref(
                                "draft-input.json", {**specification, "credential_digest": None}
                            )
                        )
                    except prepare.PreparationError as exc:
                        # These exports are wholly synthetic; show the real cause in CI.
                        raise AssertionError("Synthetic draft failed") from exc.__context__
                    self.assertEqual(draft["status"], "NO_GO_INPUTS_OR_APPROVAL_PENDING")
                    self.assertIn("credential_digest", draft["missing"])
                    self.assertIn("full_unsigned_native_assembly", draft["missing"])
                    self.assertIn("review_supplied_not_validated", draft["missing"])
                    self.assertIn("campaign_supplied_not_validated", draft["missing"])
                    self.assertTrue((root / "draft-protocol.json").is_file())
                    self.assertFalse((root / "unsigned-preparation.json").exists())

                    # Actual full unsigned assembly must fence an expired deadline
                    # after final artifact writes, not merely at the first preview.
                    expired_root = root / "late-expiry"
                    expired_root.mkdir(mode=0o700)
                    for name in input_names:
                        shutil.copy2(root / name, expired_root / name)
                    real_write = prepare._write_ref
                    writes = []
                    with patch.object(prepare, "datetime", wraps=datetime) as clock:

                        def late_write(target, name, value):
                            reference = real_write(target, name, value)
                            writes.append(name)
                            if len(writes) == 16:
                                clock.now.return_value = datetime.fromisoformat(
                                    deadline
                                ) + timedelta(seconds=1)
                            return reference

                        with (
                            patch.object(prepare, "_write_ref", side_effect=late_write),
                            self.assertRaises(ValueError),
                        ):
                            await invoke(spec_ref, run_root=expired_root)
                    self.assertEqual(len(writes), 16)
                    self.assertFalse((expired_root / "unsigned-preparation.json").exists())
                    self.assertFalse((expired_root / "campaign-journal.json").exists())

                    # Capture the cause only in this wholly synthetic fixture; the
                    # actual CLI still uses finite, privacy-preserving output.
                    actual_prepare = prepare.prepare_historical
                    synthetic_errors = []

                    async def observed_prepare(*args, **kwargs):
                        try:
                            return await actual_prepare(*args, **kwargs)
                        except (ValueError, OSError, KeyError, ProjectError) as exc:
                            synthetic_errors.append(exc.__context__ or exc)
                            raise

                    with (
                        redirect_stdout(io.StringIO()) as output,
                        patch.object(prepare, "prepare_historical", side_effect=observed_prepare),
                    ):
                        result = await asyncio.to_thread(
                            prepare.main,
                            [
                                "--action",
                                "prepare",
                                *cli_args,
                                "--spec",
                                spec_ref["file"],
                                "--spec-sha256",
                                spec_ref["sha256"],
                            ],
                        )
                    if synthetic_errors:
                        raise AssertionError(
                            "Synthetic full preparation failed"
                        ) from synthetic_errors[0]
                    self.assertEqual(result, 0)
                    report = json.loads(output.getvalue())
                    self.assertEqual(report["status"], "UNSIGNED_CANDIDATE_PREPARED")
                    self.assertEqual(report["prepared_treatments"], 8)
                    self.assertEqual(report["prepared_reviews"], 10)
                    self.assertEqual(report["comparator_reservations_verified"], 4)
                    self.assertFalse(report["launch_authorized"])
                    self.assertFalse(report["custody_authenticated"])
                    self.assertEqual(report["provider_calls"], 0)
                    self.assertNotIn(str(root), output.getvalue())
                    self.assertNotIn("fixture-review", output.getvalue())
                    self.assertNotIn("fixture-hidden-oracle-sentinel", output.getvalue())
                    for name in ("authorization.json", "run-spec.json", "campaign-journal.json"):
                        self.assertFalse((root / name).exists())
                    unsigned = local._json((root / "unsigned-preparation.json").read_bytes())
                    self.assertFalse(unsigned["launch_authorized"])
                    self.assertNotIn("approved_at", unsigned)
                    self.assertNotIn("consent", unsigned)
                    artifacts = {
                        name: local._json(prepare._ref(root, ref))
                        for name, ref in unsigned["artifacts"].items()
                    }
                    protocol = artifacts["protocol"]
                    self.assertEqual(
                        protocol,
                        freeze_case_protocol(
                            "historical_calibration",
                            artifacts["cases"],
                            snapshots=artifacts["snapshots"],
                            reviewer_seed=17,
                        ),
                    )
                    self.assertEqual(len(unsigned["slots"]), 8)
                    self.assertEqual(len(artifacts["review_plan"]["slots"]), 10)
                    self.assertEqual(protocol, expected_protocol)
                    self.assertEqual(artifacts["review_plan"], plan)
                    actual_plan = artifacts["campaign"]
                    self.assertEqual(actual_plan["sha256"], unsigned["campaign_sha256"])
                    self.assertEqual(len(actual_plan["slots"]), 18)
                    self.assertEqual(actual_plan["slots"][8:], allocations)
                    self.assertLessEqual(actual_plan["total_cost_nanos"], 40_000_000_000)
                    self.assertFalse((root / "campaign-journal.json.lock").exists())
                    self.assertFalse(list(root.glob("checkpoint-*.json")))
                    self.assertEqual(
                        sum(
                            campaign._nanos(row["limits"]["cost_limit_usd"]) for row in allocations
                        ),
                        8_000_000_000,
                    )
                    self.assertLessEqual(
                        sum(
                            campaign._nanos(row["limits"]["cost_limit_usd"])
                            for row in actual_plan["slots"][:8]
                        ),
                        32_000_000_000,
                    )
                    for field, cap in (
                        ("call_limit", "total_calls"),
                        ("input_token_limit", "total_input"),
                        ("total_output_token_limit", "total_output"),
                    ):
                        self.assertLessEqual(
                            sum(row["limits"][field] for row in actual_plan["slots"]),
                            actual_plan[cap],
                        )
                    self.assertFalse(report["scientific_result_accepted"])
                    self.assertFalse(report["campaign_enforcement_verified"])
                    self.assertEqual(
                        [row["slot_id"] for row in artifacts["campaign"]["slots"][:8]],
                        [row["slot_id"] for row in protocol["slots"]],
                    )
                    for slot in protocol["slots"]:
                        context = prepare._json_ref(root, unsigned["slots"][slot["slot_id"]])
                        self.assertNotIn("fixture-hidden-oracle-sentinel", str(context))
                        self.assertNotIn("Independently check the finite claim.", str(context))
                        self.assertNotIn("fixture-evaluator", str(context))
                        self.assertEqual(
                            live._logical_starting(
                                context["history_projection"]["starting_input"],
                                context["restore_receipt"],
                            ),
                            starting_by_stage[slot["case_key"]],
                        )
                    # Real comparator reservation must reject even one token below
                    # the exact required input ceiling on an independent copied ledger.
                    comparator_binding = next(
                        row
                        for row in artifacts["bindings"].values()
                        if row["arm"] == "unaided_single_model"
                    )
                    comparator_slot = next(
                        row
                        for row in protocol["slots"]
                        if row["slot_id"] == comparator_binding["slot_id"]
                    )
                    wire = live._unaided_wire(
                        comparator_binding, starting_by_stage[comparator_slot["case_key"]]
                    )
                    insufficient = {
                        **comparator_binding["limits"],
                        "input_token_limit": len(wire) + 8191,
                    }
                    with self.assertRaises(BudgetExceeded):
                        prepare.reserve_before_dispatch(
                            new_ledger(**insufficient, strict_output_cap=True),
                            call_id="fixture-short-reservation",
                            request_body=wire,
                            output_token_reservation=insufficient["output_tokens_per_call"],
                        )
                    # Rebuild actual full native validators after a separate SYNTHETIC
                    # test-only authorization. The utility itself cannot issue it.
                    auth = {
                        "version": local.VERSION,
                        "mode": "bounded_live",
                        "checkout_sha": unsigned["checkout_sha"],
                        "lock_sha256": unsigned["lock_sha256"],
                        "operator": "fixture-only-operator",
                        "custodian": unsigned["custodian"],
                        "approved_at": datetime.now(UTC).isoformat(),
                        "credential_mode": "api_key",
                        "fallback": False,
                        "retry_unknown": False,
                        "protocol_sha256": unsigned["protocol_sha256"],
                        "campaign_sha256": unsigned["campaign_sha256"],
                        "artifacts": unsigned["artifacts"],
                    }
                    local.write_new(root, "authorization.json", auth)
                    auth_raw = (root / "authorization.json").read_bytes()
                    auth_sha = hashlib.sha256(auth_raw).hexdigest()
                    manifest, retained = local.load_authorization(
                        root, checkout, "authorization.json", auth_sha
                    )
                    local.validate_protocol(manifest, retained)
                    consent = {
                        "mode": "bounded_live",
                        "case_protocol_sha256": protocol["sha256"],
                        "authorization_sha256": auth_sha,
                        "campaign_sha256": auth["campaign_sha256"],
                    }
                    with patch.dict(os.environ, {"SIGMA_PROJECTS_ROOT": unsigned["projects_root"]}):
                        for identifier, ref in unsigned["slots"].items():
                            binding = retained["bindings"][identifier]
                            context = runner._context(
                                root, ref, binding, retained, auth_raw, auth_sha, consent
                            )
                            self.assertEqual(
                                live.validate_live_binding(binding, binding["sha256"], **context),
                                binding,
                            )
                            live._validate_binding_roster(
                                manifest, retained, root / "campaign-journal.json", binding
                            )
                    self.assertFalse((root / "campaign-journal.json").exists())
                    for key, ref in originals.items():
                        self.assertEqual(Path(ref["path"]).read_bytes(), originals_before[key])
                    start.assert_awaited()
                    self.assertGreaterEqual(start.await_count, 20)
                    for forbidden_port in (
                        worker,
                        discovery,
                        auth_context,
                        register,
                        initialize,
                        claim,
                        paired,
                        comparator,
                    ):
                        forbidden_port.assert_not_called()

    async def _exercise_roster(self, *, fault: bool, ambiguous: bool = False):
        """Actual historical I/S fixtures and complete case/physical allocation roster.

        This is offline admission evidence, not an ONP export or authenticated custody.
        No live authorization or scientific-review eligibility is asserted.
        """
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with (
                patch.dict(
                    os.environ,
                    {
                        **profiles()["paired_control"].experiment_environment(),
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
                stages = {key: await create_historical_stage(root, key) for key in STAGES}
                deadline = (datetime.now(UTC) + timedelta(minutes=10)).isoformat()
                clones = {
                    key: [
                        await restore_stage_preview(root, stages[key], f"{key}-{n}", deadline)
                        for n in range(4)
                    ]
                    for key in STAGES
                }
                cases = {}
                for key in STAGES:
                    stage = stages[key]
                    initial = clones[key][0]
                    cases[key] = freeze_case(
                        {
                            "version": "rq-general-case-v1",
                            "case_id": f"synthetic-restored-{key}",
                            "category": "onp",
                            "partition": "historical_exploratory",
                            "objective": stage["objective"],
                            "evaluator_id": "synthetic-independent-fixture",
                            "rubric": rq_benchmarks.RUBRIC_VERSION,
                            "advances": [
                                {"id": "material-1", "criterion": "Support the local finite claim."}
                            ],
                            "starting_state_sha256": rq_benchmarks.freeze(initial["logical"]),
                            "access_sha256": rq_benchmarks.freeze(initial["access"]),
                            "source_snapshot_sha256": hashlib.sha256(
                                initial["source_bytes"]
                            ).hexdigest(),
                            "custody_commitment_sha256": hashlib.sha256(
                                stage["custody_bytes"]
                            ).hexdigest(),
                        }
                    )
                    for clone in clones[key]:
                        self.assertEqual(clone["logical"], initial["logical"])
                        self.assertEqual(clone["source_bytes"], initial["source_bytes"])
                        self.assertEqual(clone["access"], initial["access"])
                snapshots = {key: stage["snapshot_sha256"] for key, stage in stages.items()}
                protocol = freeze_case_protocol(
                    "historical_calibration", cases, snapshots=snapshots, reviewer_seed=17
                )
                positions = dict.fromkeys(STAGES, 0)
                bindings = []
                contexts = {}
                for slot in protocol["slots"]:
                    key = slot["case_key"]
                    clone = clones[key][positions[key]]
                    positions[key] += 1
                    projection = clone["projection"]
                    receipt = clone["receipt"]
                    kwargs = {
                        "expected_history_sha256": projection["sha256"],
                        "access": clone["access"],
                        "history_inventory": clone["inventory"],
                        "source_bytes": clone["source_bytes"],
                        "custody_bytes": stages[key]["custody_bytes"],
                        "credential_digest": bounded.credential_fingerprint("fixture-only-key"),
                        "campaign_journal": str(root / "campaign-journal.json"),
                        "restore_receipt": receipt,
                        "expected_restore_sha256": receipt["sha256"],
                    }
                    binding = live.freeze_live_binding(slot, clone["preview"], projection, **kwargs)
                    self.assertEqual(binding["snapshot_sha256"], snapshots[key])
                    self.assertEqual(
                        binding["starting_state_sha256"], cases[key]["starting_state_sha256"]
                    )
                    self.assertEqual(
                        binding["preview_sha256"], rq_benchmarks.freeze(clone["preview"])
                    )
                    self.assertEqual(
                        binding["source_snapshot_sha256"], cases[key]["source_snapshot_sha256"]
                    )
                    with self.assertRaises(ValueError):
                        live.freeze_live_binding(
                            slot,
                            clone["preview"],
                            projection,
                            **{**kwargs, "source_bytes": b"changed exact source"},
                        )
                    with self.assertRaises(ValueError):
                        live.freeze_live_binding(
                            slot,
                            clone["preview"],
                            projection,
                            **{**kwargs, "custody_bytes": b"changed custody bytes"},
                        )
                    with self.assertRaises(ValueError):
                        live.freeze_live_binding(
                            {**slot, "snapshot_sha256": "f" * 64},
                            clone["preview"],
                            projection,
                            **kwargs,
                        )
                    self.assertEqual(clone["preview"]["hard_budget_ledger"]["calls"], [])
                    bindings.append(binding)
                    contexts[binding["slot_id"]] = {
                        **kwargs,
                        "preview": clone["preview"],
                        "history_projection": projection,
                    }
                self.assertEqual(positions, dict.fromkeys(STAGES, 4))
                self.assertEqual(len({b["physical_slot_id"] for b in bindings}), 8)
                self.assertEqual(len({b["restore_sha256"] for b in bindings}), 8)
                self.assertEqual(len({b["preview_sha256"] for b in bindings}), 8)
                self.assertFalse((root / "campaign-journal.json").exists())
                for stage in stages.values():
                    self.assertEqual(project_bundle.encode(stage["path"]), stage["raw"])
                await self._exercise_actual_transport(
                    root,
                    protocol,
                    cases,
                    snapshots,
                    bindings,
                    contexts,
                    fault=fault,
                    ambiguous=ambiguous,
                )

    async def _exercise_actual_transport(
        self, root, protocol, cases, snapshots, bindings, contexts, *, fault, ambiguous=False
    ):
        """Use real local authorization, registry, HTTP seam, raw custody and journal."""
        journal = root / "campaign-journal.json"
        allocations = [
            {
                "slot_id": binding["slot_id"],
                "kind": "comparator" if binding["arm"] == "unaided_single_model" else "paired",
                "binding_sha256": binding["sha256"],
                "limits": binding["limits"],
            }
            for binding in bindings
        ]
        reviewers = ["synthetic-reviewer-one", "synthetic-reviewer-two"]
        review_slots = {}
        assignments = [(binding["slot_id"], reviewers[0], "primary") for binding in bindings] + [
            (binding["slot_id"], reviewers[1], "secondary") for binding in bindings[:2]
        ]
        for treatment_slot_id, reviewer, position in assignments:
            binding_sha256 = rq_benchmarks.freeze(
                {
                    "version": "rq-live-review-allocation-v1",
                    "protocol_sha256": protocol["sha256"],
                    "treatment_slot_id": treatment_slot_id,
                    "reviewer_id": reviewer,
                    "position": position,
                }
            )
            slot = rq_benchmarks.freeze({"review_allocation": binding_sha256})
            limits = dict(bindings[0]["base_limits"])
            limits["call_limit"] = 1
            limits["cost_limit_usd"] = 0.8
            allocations.append(
                {
                    "slot_id": slot,
                    "kind": "review",
                    "binding_sha256": binding_sha256,
                    "limits": limits,
                }
            )
            review_slots[slot] = {"binding_sha256": binding_sha256, "reviewer_id": reviewer}
        plan = campaign.freeze_campaign(
            allocations,
            total_cost_nanos=40_000_000_000,
            total_calls=sum(row["limits"]["call_limit"] for row in allocations),
            total_input=sum(row["limits"]["input_token_limit"] for row in allocations),
            total_output=sum(row["limits"]["total_output_token_limit"] for row in allocations),
        )
        custodian = "synthetic-independent-custodian"
        custody_keys = (
            "history_projection_sha256",
            "restore_sha256",
            "source_snapshot_sha256",
            "custody_commitment_sha256",
            "starting_state_sha256",
            "access_sha256",
        )
        artifacts = {
            "protocol": protocol,
            "cases": cases,
            "snapshots": snapshots,
            "campaign": plan,
            "bindings": {binding["slot_id"]: binding for binding in bindings},
            "custody": {
                "version": "rq-live-custody-v1",
                "protocol_sha256": protocol["sha256"],
                "custodian": custodian,
                "slot_commitments": {
                    binding["slot_id"]: {key: binding[key] for key in custody_keys}
                    for binding in bindings
                },
            },
            "pricing": {
                "version": "rq-live-pricing-v1",
                "models": {
                    MODEL: {key: bindings[0]["limits"][key] for key in campaign.LIMITS[-2:]}
                },
                "reviewed_at": datetime.now(UTC).isoformat(),
            },
            "review_plan": {
                "version": "rq-live-human-review-v1",
                "protocol_sha256": protocol["sha256"],
                "reviewers": reviewers,
                "slots": review_slots,
                "provider_mode": "human_only",
            },
        }
        references = {}
        for name, value in artifacts.items():
            filename = f"{name}.json"
            local.write_new(root, filename, value)
            references[name] = {
                "file": filename,
                "sha256": hashlib.sha256((root / filename).read_bytes()).hexdigest(),
            }
        checkout = Path(__file__).resolve().parents[1]
        manifest = {
            "version": local.VERSION,
            "mode": "bounded_live",
            "checkout_sha": (
                await asyncio.to_thread(
                    subprocess.check_output, ["git", "rev-parse", "HEAD"], cwd=checkout, text=True
                )
            ).strip(),
            "lock_sha256": hashlib.sha256((checkout / "uv.lock").read_bytes()).hexdigest(),
            "operator": "synthetic-operator-fixture",
            "custodian": custodian,
            "approved_at": datetime.now(UTC).isoformat(),
            "credential_mode": "api_key",
            "fallback": False,
            "retry_unknown": False,
            "protocol_sha256": protocol["sha256"],
            "campaign_sha256": plan["sha256"],
            "artifacts": references,
        }
        local.write_new(root, "authorization.json", manifest)
        auth_raw = (root / "authorization.json").read_bytes()
        auth_sha = hashlib.sha256(auth_raw).hexdigest()
        observed, retained = local.load_authorization(
            root, checkout, "authorization.json", auth_sha
        )
        self.assertEqual(observed, manifest)
        self.assertEqual(retained, artifacts)
        local.validate_protocol(observed, retained)
        local.validate_manifest_roster(
            observed, retained, root, bounded.credential_fingerprint("fixture-only-key")
        )
        consent = {
            "mode": "bounded_live",
            "case_protocol_sha256": protocol["sha256"],
            "authorization_sha256": auth_sha,
            "campaign_sha256": plan["sha256"],
        }

        def artifact_ref(name, value):
            local.write_new(root, name, value)
            return {"file": name, "sha256": hashlib.sha256((root / name).read_bytes()).hexdigest()}

        sidecars = {}
        for binding in bindings:
            identifier = binding["slot_id"]
            context = contexts[identifier]
            refs = {}
            for kind in ("source", "custody"):
                name = f"{identifier}-{kind}.bin"
                raw = context[f"{kind}_bytes"]
                live._write_once(root / name, raw)
                refs[kind] = {"file": name, "sha256": hashlib.sha256(raw).hexdigest()}
            sidecars[identifier] = artifact_ref(
                f"{identifier}-context.json",
                {
                    **{
                        key: context[key]
                        for key in (
                            "preview",
                            "history_projection",
                            "history_inventory",
                            "access",
                            "restore_receipt",
                        )
                    },
                    **refs,
                },
            )
        run_spec = {
            "version": runner.VERSION,
            "authorization_sha256": auth_sha,
            "consent": consent,
            "slots": sidecars,
        }
        run_ref = artifact_ref("run-spec.json", run_spec)
        checkpoint = None
        credential = {
            "mode": "api_key",
            "identity": "api_key",
            "token": "fixture-only-key",
            "status": "connected",
        }
        config = {"available": True, "model": MODEL, "reasoning_effort": EFFORT}
        results = []
        observed_wires = []
        result_digests = {}
        calls_by_slot = {binding["slot_id"]: [] for binding in bindings}
        for position, binding in enumerate(bindings[:3] if fault else bindings):
            identifier = binding["slot_id"]
            directory = root / identifier
            if not directory.exists():
                directory.mkdir(mode=0o700)
            validation = {
                **contexts[identifier],
                "protocol": protocol,
                "expected_protocol_sha256": protocol["sha256"],
                "cases": cases,
                "snapshots": snapshots,
                "reviewer_seed": protocol["reviewer_seed"],
                "authorization_bytes": auth_raw,
                "expected_authorization_sha256": auth_sha,
                "consent": consent,
                "campaign_plan": plan,
                "expected_campaign_sha256": plan["sha256"],
            }
            preview = validation["preview"]
            calls = calls_by_slot[identifier]
            collision: list[Path] = []

            async def invoke(
                journal_path, slot_directory, inputs, *, binding=binding, preview=preview
            ):
                args = {
                    "journal": journal_path,
                    "directory": slot_directory,
                    "validation": inputs,
                }
                if binding["arm"] == "unaided_single_model":
                    return await live.run_unaided_slot(binding, binding["sha256"], **args)
                return await live.run_paired_slot(
                    binding,
                    binding["sha256"],
                    **args,
                    start_args={
                        "path": preview["project_path"],
                        "strategy_id": preview["strategy_ids"][0],
                        "strategy_ids": preview["strategy_ids"],
                        "idempotency_key": preview["idempotency_key"],
                        "expected_project_id": preview["project_id"],
                        "session_settings": preview["session_settings"],
                    },
                )

            def handler(request, *, collision=collision):
                state = json.loads(journal.read_bytes())
                active = [key for key, row in state["claims"].items() if not row["terminal"]]
                self.assertEqual(len(active), 1)
                identifier = active[0]
                binding = artifacts["bindings"][identifier]
                calls = calls_by_slot[identifier]
                directory = root / identifier
                position = next(i for i, row in enumerate(bindings) if row["slot_id"] == identifier)
                payload = json.loads(request.content)
                self.assertEqual(payload["model"], MODEL)
                self.assertEqual(payload["reasoning"]["effort"], EFFORT)
                self.assertLessEqual(
                    payload["max_output_tokens"], binding["limits"]["output_tokens_per_call"]
                )
                self.assertFalse(payload.get("tools"))
                claim = state["claims"][identifier]
                self.assertFalse(claim["terminal"])
                call_id = claim["dispatched_call_ids"][-1]
                self.assertNotIn(call_id, [row["call_id"] for row in calls])
                self.assertIn(call_id, claim["reservations"])
                name = (payload.get("text") or {}).get("format", {}).get("name")
                if binding["arm"] == "unaided_single_model":
                    self.assertIsNone(name)
                    output = {"claim": "Synthetic independent result; not human-adjudicated."}
                else:
                    self.assertIn(name, ("research_investigator", "research_skeptic", None))
                    output = investigation(2) if name == "research_investigator" else skeptic(2)
                    if name == "research_skeptic":
                        output["supporting_cycles"] = [1]
                if binding["arm"] != "unaided_single_model" and name is None:
                    response = provider_response(json.loads(SUPERVISOR_RESPONSE))
                else:
                    response = provider_response(output)
                response.update({"id": f"fixture-{identifier}-{len(calls)}", "model": MODEL})
                for item in response.get("output", []):
                    if item.get("type") == "message":
                        item["role"] = "assistant"
                raw = canonical_bytes(response) + b"\n"
                calls.append(
                    {
                        "call_id": call_id,
                        "name": name,
                        "raw": raw,
                        "wire_sha256": hashlib.sha256(request.content).hexdigest(),
                        "slot_id": identifier,
                        "context": (
                            json.loads(payload["input"])
                            if name in ("research_investigator", "research_skeptic")
                            else None
                        ),
                    }
                )
                if fault and position == 2:
                    # Actual transport reached after durable reservation. Fail the exclusive
                    # response file write without patching admission or the capture function.
                    target = directory / (
                        hashlib.sha256(call_id.encode()).hexdigest() + ".response"
                    )
                    target.write_bytes(b"existing-private-capture")
                    target.chmod(0o600)
                    collision.append(target)
                return httpx.Response(
                    200, content=raw, headers={"Content-Type": "application/json"}
                )

            with (
                TemporaryDirectory() as auth_home,
                patch.dict(
                    os.environ,
                    {
                        "OPENAI_API_KEY": "fixture-only-key",
                        "SIGMA_AUTH_HOME": auth_home,
                        "SIGMA_RQ_BOUNDED_ARMS_ENABLED": "1",
                    },
                ),
                synthetic_transport(credential, config, handler),
            ):
                await chatgpt_auth.select("api_key")
                if position == 0:
                    self.assertFalse(journal.exists())
                    with patch.dict(os.environ, {"SIGMA_RQ_BOUNDED_ARMS_ENABLED": "0"}):
                        report = await local.preflight(
                            root, checkout, "authorization.json", auth_sha
                        )
                        self.assertEqual(report["provider_calls"], 0)
                        self.assertFalse(report["launch_authorized"])
                        with self.assertRaises(ValueError):
                            await runner.run_historical_calibration(
                                root, checkout, auth_sha, run_spec=run_ref
                            )
                    self.assertEqual(calls, [])
                    self.assertFalse(journal.exists())
                    original = None

                    def journal_bytes():
                        return journal.read_bytes() if journal.exists() else None

                    alternate = root / "alternate"
                    alternate.mkdir(mode=0o700)
                    alternate_journal = alternate / journal.name
                    campaign.initialize(alternate_journal, plan, plan["sha256"])
                    names = [
                        "authorization.json",
                        "run-spec.json",
                        *(row["file"] for row in references.values()),
                    ]
                    for name in names:
                        shutil.copy2(root / name, alternate / name)
                    alternate_directory = alternate / identifier
                    alternate_directory.mkdir(mode=0o700)
                    alternate_before = alternate_journal.read_bytes()
                    with self.assertRaises((ValueError, ProjectError, OSError)):
                        await invoke(alternate_journal, alternate_directory, validation)
                    with self.assertRaises((ValueError, OSError)):
                        await runner.run_historical_calibration(
                            alternate, checkout, auth_sha, run_spec=run_ref
                        )
                    self.assertEqual(alternate_before, alternate_journal.read_bytes())
                    self.assertEqual(original, journal_bytes())
                    self.assertEqual(calls, [])
                    for altered in (
                        {**validation, "consent": {**consent, "mode": "mock_fixture_only"}},
                        {**validation, "source_bytes": b"changed actual source"},
                        {**validation, "expected_authorization_sha256": "0" * 64},
                    ):
                        with self.assertRaises((ValueError, ProjectError)):
                            await invoke(journal, directory, altered)
                    self.assertEqual(original, journal_bytes())
                    self.assertEqual(calls, [])
                    self.assertFalse(list(directory.iterdir()))
                    other = bindings[1]["slot_id"]
                    invalid_specs = (
                        {
                            **run_spec,
                            "slots": {
                                **sidecars,
                                identifier: sidecars[other],
                                other: sidecars[identifier],
                            },
                        },
                        {**run_spec, "consent": None},
                        {**run_spec, "consent": {**consent, "mode": "mock_fixture_only"}},
                        {**run_spec, "authorization_sha256": "0" * 64},
                        {**run_spec, "slots": {}},
                        {
                            **run_spec,
                            "slots": {
                                **sidecars,
                                identifier: {**sidecars[identifier], "sha256": "0" * 64},
                            },
                        },
                        {
                            **run_spec,
                            "slots": {
                                **sidecars,
                                identifier: {
                                    **sidecars[identifier],
                                    "file": "../authorization.json",
                                },
                            },
                        },
                    )
                    for index, invalid in enumerate(invalid_specs):
                        ref = artifact_ref(f"invalid-run-{index}.json", invalid)
                        with self.assertRaises((ValueError, OSError)):
                            await runner.run_historical_calibration(
                                root, checkout, auth_sha, run_spec=ref
                            )
                        self.assertEqual(journal_bytes(), original)
                        self.assertEqual(calls, [])
                    with self.assertRaises((ValueError, OSError)):
                        await runner.run_historical_calibration(
                            root, checkout, auth_sha, run_spec={**run_ref, "sha256": "0" * 64}
                        )
                    with patch.object(live, "datetime", wraps=datetime) as clock:
                        clock.now.return_value = datetime.now(UTC) + timedelta(hours=2)
                        with self.assertRaises(ValueError):
                            await runner.run_historical_calibration(
                                root, checkout, auth_sha, run_spec=run_ref
                            )
                    self.assertEqual(journal_bytes(), original)
                    self.assertEqual(calls, [])
                    self.assertEqual(
                        runner.historical_status(root, checkout, auth_sha)["status"],
                        "NOT_INITIALIZED",
                    )
                    status_args = [
                        "--action",
                        "historical-status",
                        "--root",
                        str(root),
                        "--manifest",
                        "authorization.json",
                        "--expected-sha256",
                        auth_sha,
                        "--out",
                        "status-before.json",
                    ]
                    self.assertEqual(local.main(status_args), 0)
                    self.assertEqual(
                        json.loads((root / "status-before.json").read_bytes())["status"],
                        "NOT_INITIALIZED",
                    )
                    self.assertFalse(journal.exists())
                    # Re-freeze a structurally valid but interleaved campaign, with
                    # independently recomputed manifest and consent commitments.
                    interleaved = campaign.freeze_campaign(
                        [allocations[0], allocations[8], *allocations[1:8], *allocations[9:]],
                        total_cost_nanos=plan["total_cost_nanos"],
                        total_calls=plan["total_calls"],
                        total_input=plan["total_input"],
                        total_output=plan["total_output"],
                    )
                    bad_plan_ref = artifact_ref("interleaved-campaign.json", interleaved)
                    bad_manifest = {
                        **manifest,
                        "campaign_sha256": interleaved["sha256"],
                        "artifacts": {**references, "campaign": bad_plan_ref},
                    }
                    bad_auth = live._record_bytes(bad_manifest)
                    bad_auth_sha = hashlib.sha256(bad_auth).hexdigest()
                    bad_spec_ref = artifact_ref(
                        "interleaved-run.json",
                        {
                            **run_spec,
                            "authorization_sha256": bad_auth_sha,
                            "consent": {
                                **consent,
                                "authorization_sha256": bad_auth_sha,
                                "campaign_sha256": interleaved["sha256"],
                            },
                        },
                    )
                    auth_path = root / "authorization.json"
                    try:
                        auth_path.write_bytes(bad_auth)
                        bad_observed, bad_artifacts = local.load_authorization(
                            root, checkout, "authorization.json", bad_auth_sha
                        )
                        local.validate_protocol(bad_observed, bad_artifacts)
                        local.validate_manifest_roster(
                            bad_observed,
                            bad_artifacts,
                            root,
                            bounded.credential_fingerprint("fixture-only-key"),
                        )
                        with self.assertRaises(ValueError):
                            await runner.run_historical_calibration(
                                root, checkout, bad_auth_sha, run_spec=bad_spec_ref
                            )
                        self.assertFalse(journal.exists())
                        self.assertEqual(calls, [])
                    finally:
                        auth_path.write_bytes(auth_raw)
                    # Neither command may create a future allocated directory as a file.
                    future = bindings[-1]["slot_id"]
                    future_review = allocations[-1]["slot_id"]
                    for reserved in (future, future_review):
                        self.assertFalse((root / reserved).exists())
                        for action in ("historical-status", "run-historical"):
                            args = [
                                "--action",
                                action,
                                "--root",
                                str(root),
                                "--manifest",
                                "authorization.json",
                                "--expected-sha256",
                                auth_sha,
                                "--out",
                                reserved,
                                "--run-spec",
                                run_ref["file"],
                                "--run-spec-sha256",
                                run_ref["sha256"],
                            ]
                            with self.assertRaises(SystemExit) as rejected:
                                await asyncio.to_thread(local.main, args)
                            self.assertEqual(rejected.exception.code, 2)
                            self.assertFalse((root / reserved).exists())
                            self.assertFalse(journal.exists())
                            self.assertEqual(calls, [])
                    if ambiguous:
                        campaign.initialize(journal, plan, plan["sha256"])
                        campaign.claim_slot(
                            journal,
                            plan,
                            plan["sha256"],
                            identifier,
                            binding["sha256"],
                            new_ledger(**binding["limits"], strict_output_cap=True),
                        )
                        before = journal.read_bytes()
                        with self.assertRaises(ValueError):
                            await runner.run_historical_calibration(
                                root, checkout, auth_sha, run_spec=run_ref
                            )
                        self.assertEqual(journal.read_bytes(), before)
                        self.assertEqual(calls, [])
                        status = runner.historical_status(root, checkout, auth_sha)
                        self.assertEqual(status["status"], "FENCED_OR_ACTIVE")
                        self.assertEqual(status["active_claims"], 1)
                        self.assertFalse(status["stopped"])
                        return
                if not fault or position < 2:
                    if position == 1 or (fault and position):
                        self.assertIsNotNone(checkpoint)
                        assert checkpoint is not None
                        before = journal.read_bytes()
                        for invalid_checkpoint in (
                            None,
                            {**checkpoint, "sha256": "0" * 64},
                        ):
                            with self.assertRaises(ValueError):
                                await runner.run_historical_calibration(
                                    root,
                                    checkout,
                                    auth_sha,
                                    run_spec=run_ref,
                                    checkpoint=invalid_checkpoint,
                                    max_slots=1,
                                )
                            self.assertEqual(journal.read_bytes(), before)
                            self.assertEqual(calls, [])
                    if fault or position < 2:
                        if fault:
                            phase = await runner.run_historical_calibration(
                                root,
                                checkout,
                                auth_sha,
                                run_spec=run_ref,
                                checkpoint=checkpoint,
                                max_slots=1,
                            )
                        else:
                            name = f"cli-run-{position}.json"
                            args = [
                                "--action",
                                "run-historical",
                                "--root",
                                str(root),
                                "--manifest",
                                "authorization.json",
                                "--expected-sha256",
                                auth_sha,
                                "--run-spec",
                                run_ref["file"],
                                "--run-spec-sha256",
                                run_ref["sha256"],
                                "--max-slots",
                                "1" if position == 0 else "8",
                                "--out",
                                name,
                            ]
                            if checkpoint is not None:
                                args.extend(
                                    [
                                        "--checkpoint",
                                        checkpoint["file"],
                                        "--checkpoint-sha256",
                                        checkpoint["sha256"],
                                    ]
                                )
                            self.assertEqual(await asyncio.to_thread(local.main, args), 0)
                            phase = json.loads((root / name).read_bytes())
                        checkpoint = phase["checkpoint"]
                        self.assertEqual(
                            hashlib.sha256((root / checkpoint["file"]).read_bytes()).hexdigest(),
                            checkpoint["sha256"],
                        )
                        expected_terminal = position + 1 if fault or position == 0 else 8
                        self.assertEqual(phase["terminal_treatments"], expected_terminal)
                    result = json.loads((directory / "result.json").read_bytes())
                    results.append(result)
                    result_digests[identifier] = hashlib.sha256(
                        (directory / "result.json").read_bytes()
                    ).hexdigest()
                    self.assertFalse(result["scientific_result_accepted"])
                    expected_count = 1 if binding["arm"] == "unaided_single_model" else 3
                    self.assertEqual(len(calls), expected_count)
                    completed_state = json.loads(journal.read_bytes())
                    claim = completed_state["claims"][identifier]
                    if binding["arm"] == "unaided_single_model":
                        terminal = {}
                        ledger = json.loads((directory / "terminal-ledger.json").read_bytes())
                    else:
                        terminal = json.loads((directory / "terminal.json").read_bytes())
                        ledger = terminal["hard_budget_ledger"]
                        self._assert_independent_wire_binding(terminal)
                    self.assertFalse(
                        completed_state["stopped"],
                        {
                            "arm": binding["arm"],
                            "position": position,
                            "terminal_status": terminal.get("status"),
                            "termination_reason_code": terminal.get("termination_reason_code"),
                            "ledger_blocked_reason": ledger.get("blocked_reason"),
                            "strict_integrity_error": ledger.get("strict_integrity_error"),
                            "accounting": claim.get("accounting"),
                        },
                    )
                    self.assertTrue(claim["terminal"])
                    self.assertEqual(len(claim["captures"]), expected_count)
                    for call in calls:
                        name = hashlib.sha256(call["call_id"].encode()).hexdigest()
                        self.assertEqual(
                            (directory / (name + ".response")).read_bytes(), call["raw"]
                        )
                    before_replay = journal.read_bytes()
                    with self.assertRaises((ValueError, ProjectError, OSError)):
                        await invoke(journal, directory, validation)
                    self.assertEqual(before_replay, journal.read_bytes())
                    self.assertEqual(len(calls), expected_count)
                    if not fault and position == len(bindings) - 1:
                        with self.assertRaises(ValueError):
                            await runner.run_historical_calibration(
                                root, checkout, auth_sha, run_spec=run_ref, checkpoint=checkpoint
                            )
                        self.assertEqual(before_replay, journal.read_bytes())
                        self.assertEqual(len(calls), expected_count)
                    observed_wires.extend(calls)
                    if fault:
                        exercise_actual_live_review_packet(self, directory, auth_sha)
                else:
                    try:
                        await runner.run_historical_calibration(
                            root,
                            checkout,
                            auth_sha,
                            run_spec=run_ref,
                            checkpoint=checkpoint,
                            max_slots=1,
                        )
                        result = json.loads((directory / "result.json").read_bytes())
                    except (ValueError, ProjectError, OSError):
                        pass
                    else:
                        self.assertFalse(result["scientific_result_accepted"])
                    self.assertEqual(len(calls), 1)
                    self.assertEqual(len(collision), 1)
                    self.assertEqual(collision[0].read_bytes(), b"existing-private-capture")
                    state = json.loads(journal.read_bytes())
                    self.assertTrue(state["stopped"])
                    before = journal.read_bytes()
                    with self.assertRaises(ValueError):
                        await runner.run_historical_calibration(
                            root, checkout, auth_sha, run_spec=run_ref, checkpoint=checkpoint
                        )
                    self.assertEqual(journal.read_bytes(), before)
                    self.assertEqual(len(calls), 1)
                    claim = state["claims"][identifier]
                    self.assertEqual(len(claim["dispatched_call_ids"]), 1)
                    self.assertNotIn(calls[0]["call_id"], claim["captures"])
                    if claim["terminal"]:
                        self.assertIsNone(claim["accounting"]["reported_tokens"])
                        self.assertGreater(claim["accounting"]["held_tokens"], 0)
                    else:
                        self.assertIsNone(claim["accounting"])
        self.assertEqual(
            {row["version"] for row in results}, {"rq-live-paired-v1", "rq-live-unaided-v1"}
        )
        report = campaign.campaign_report(journal, plan, plan["sha256"])
        phase_status = runner.historical_status(root, checkout, auth_sha)
        if fault:
            self.assertEqual(phase_status["status"], "FENCED_OR_ACTIVE")
            self.assertFalse((root / "checkpoint-3.json").exists())
            self.assertEqual(len(observed_wires), 4)
            self.assertTrue(report["stopped"])
            self.assertIsNone(report["groups"]["treatment"]["reported_tokens"])
            self.assertIsNone(report["groups"]["review"]["reported_tokens"])
        else:
            self.assertEqual(phase_status["status"], "TREATMENTS_COMPLETE")
            self.assertEqual(phase_status["terminal_treatments"], 8)
            self.assertEqual(len(observed_wires), 16)
            self.assertFalse(report["stopped"])
            self.assertEqual(report["groups"]["treatment"]["closed_slots"], 8)
            self.assertGreater(report["groups"]["treatment"]["reported_tokens"], 0)
            self.assertIsNone(report["groups"]["review"]["reported_tokens"])
            self._exercise_independent_review(
                root,
                protocol,
                plan,
                artifacts["review_plan"],
                auth_sha,
                result_digests,
                observed_wires,
            )

    def _assert_independent_wire_binding(self, terminal):
        import base64
        import zlib

        from sigma.rq_matched_runs import _retrieval_wire_counts, _wire_diagnostics

        limit = terminal["hard_budget_ledger"]["output_tokens_per_call"]
        original = _wire_diagnostics(terminal, limit)
        self.assertEqual(original["role_context_attempts_parsed"], 2)
        self.assertFalse(original["request_ledger_hash_contradiction_ids"])
        self.assertFalse(original["request_ledger_hash_missing_ids"])
        self.assertIsNotNone(terminal.get("matched_arm_admission"))
        step = next(row for row in terminal["steps"] if row["role"] == "investigator")
        identifier = step["id"]
        for variant in ("tampered", "missing_hash", "missing_audit"):
            changed = deepcopy(terminal)
            target = next(row for row in changed["steps"] if row["id"] == identifier)
            reservation = next(
                row
                for row in changed["hard_budget_ledger"]["calls"]
                if row["call_id"] == identifier
            )
            audit = target["provider_input_audit"]
            self.assertEqual(audit["request_body_sha256"], reservation["request_body_sha256"])
            if variant == "tampered":
                original_bytes = zlib.decompress(base64.b64decode(audit["request_body_compressed"]))
                # A same-size, internally rehashed request audit is not the
                # independently reserved request. Keep valid JSON and length.
                modified = original_bytes.replace(b"gpt-6.1-sol", b"gpt-6.1-sox", 1)
                self.assertNotEqual(modified, original_bytes)
                self.assertEqual(len(modified), len(original_bytes))
                self.assertIsInstance(json.loads(modified), dict)
                audit["request_body_sha256"] = hashlib.sha256(modified).hexdigest()
                audit["request_body_compressed"] = base64.b64encode(zlib.compress(modified)).decode(
                    "ascii"
                )
            elif variant == "missing_hash":
                reservation.pop("request_body_sha256")
            else:
                target.pop("provider_input_audit")
            diagnostics = _wire_diagnostics(changed, limit)
            self.assertEqual(diagnostics["role_context_attempts_parsed"], 1)
            self.assertIsNone(diagnostics["role_context_bytes"])
            self.assertIn(identifier, diagnostics["unverified_dispatch_output_cap_ids"])
            self.assertFalse(diagnostics["retrieval_outcome_occurrences_complete"])
            self.assertIsNone(diagnostics["attention_projection_counts"])
            if variant == "tampered":
                self.assertIn(identifier, diagnostics["request_ledger_hash_contradiction_ids"])
            elif variant == "missing_hash":
                self.assertIn(identifier, diagnostics["request_ledger_hash_missing_ids"])

        # Production transport contexts are asserted independently below;
        # these malformed/legacy controls isolate completeness semantics.
        self.assertEqual(_retrieval_wire_counts({}), (Counter(), False, Counter(), False, 0))
        self.assertEqual(
            _retrieval_wire_counts({"context_retrieval_results": []}),
            (Counter(), True, Counter(), True, 0),
        )
        mixed = {
            "context_retrieval_results": [
                {"status": "available", "dependency_outcome": "delivered"},
                {"status": "selected_for_dispatch"},
                {"status": "omitted_dispatch_budget", "dependency_outcome": "budget_or_size"},
                {"status": "private unexpected label", "dependency_outcome": "private text"},
                None,
            ]
        }
        self.assertEqual(
            _retrieval_wire_counts(mixed),
            (
                Counter({"delivered": 1, "budget_or_size": 1}),
                False,
                Counter({"available": 1, "selected_for_dispatch": 1, "omitted_dispatch_budget": 1}),
                False,
                1,
            ),
        )

    def _exercise_independent_review(
        self, root, protocol, plan, review_plan, auth_sha, result_digests, observed_wires
    ):
        """Exercise actual local review allocation, export, import and read.

        Review records are explicitly synthetic test declarations. They are not
        scientific findings, authenticated human identities, or empirical evidence.
        """
        journal = root / "campaign-journal.json"
        assignments = review_port.validate_review_allocations(protocol, review_plan)
        by_review_slot = {
            row["review_slot_id"]: (treatment, position, row)
            for treatment, positions in assignments.items()
            for position, row in positions.items()
        }
        refs = {}
        accounts = json.loads(journal.read_bytes())["claims"]
        slots = {row["slot_id"]: row for row in protocol["slots"]}
        supported_pairs = {
            (slot["case_key"], slot["block"])
            for slot in slots.values()
            if len(assignments[slot["slot_id"]]) == 1
        }
        supported_pair = next(
            pair
            for pair in sorted(supported_pairs)
            if all(
                len(assignments[slot["slot_id"]]) == 1
                for slot in slots.values()
                if (slot["case_key"], slot["block"]) == pair
            )
        )
        supported_slots = {
            slot["slot_id"]
            for slot in slots.values()
            if (slot["case_key"], slot["block"]) == supported_pair
        }
        self.assertEqual(len(supported_slots), 2)
        missing = read_live_scientific_report(
            root,
            expected_authorization_sha256=auth_sha,
            expected_result_sha256_by_slot=result_digests,
            review_inputs_by_slot={},
        )
        self.assertEqual(len(missing["review_slots"]), 8)
        self.assertTrue(all(row["bound_review_count"] == 0 for row in missing["review_slots"]))
        self.assertFalse(missing["primary_rates_verified"])
        self.assertTrue(
            all(
                row["review_overhead"]["reported_provider_tokens"] is None
                for row in missing["review_slots"]
            )
        )
        self.assertEqual(
            missing["campaign_accounting"], campaign.campaign_report(journal, plan, plan["sha256"])
        )
        for allocation in plan["slots"]:
            if allocation["kind"] != "review":
                continue
            slot_id, position, assigned = by_review_slot[allocation["slot_id"]]
            directory = root / slot_id
            common = {
                "expected_result_sha256": result_digests[slot_id],
                "expected_authorization_sha256": auth_sha,
            }
            envelope = review_port.rebuild_live_packet(directory, **common)
            digest = envelope["private_binding"]["packet_sha256"]
            packet = envelope["packet"]
            before = journal.read_bytes()
            with self.assertRaises(ValueError):
                review_port.export_live_packet(
                    directory, **common, independently_approved_packet_sha256="0" * 64
                )
            self.assertEqual(before, journal.read_bytes())
            self.assertEqual(
                review_port.export_live_packet(
                    directory, **common, independently_approved_packet_sha256=digest
                ),
                packet,
            )
            self.assertNotIn("private_binding", packet)
            self.assertNotIn(slot_id, str(packet))
            starting = packet["starting"]
            for obligation in starting["prior_obligations"]:
                for source in obligation["source_refs"]:
                    self.assertEqual(len(source["project_id"]), 32)
            self.assertEqual(
                review_port.claim_live_review(
                    directory,
                    **common,
                    independently_approved_packet_sha256=digest,
                    position=position,
                ),
                packet,
            )
            claimed = journal.read_bytes()
            with self.assertRaises(ValueError):
                review_port.claim_live_review(
                    directory,
                    **common,
                    independently_approved_packet_sha256=digest,
                    position=position,
                )
            self.assertEqual(claimed, journal.read_bytes())
            arm = slots[slot_id]["arm"]
            supported = slot_id in supported_slots
            rows = []
            for group in packet["evidence_groups"]:
                # Exercise both conditional supported rates and absent/unknown review
                # outcomes using synthetic declarations, never scientific evidence.
                evidence = group["ids"]
                verdict = "supported" if supported and not group["withdrawn"] else "unsupported"
                row = {
                    "finding_id": (
                        packet["criteria"][0]["id"]
                        if arm == "unaided_single_model"
                        else evidence[0]
                    ),
                    "reviewer_id": assigned["reviewer_id"],
                    "reviewer_kind": "human",
                    "reviewed_packet_sha256": digest,
                    "kind": "new",
                    "rigor": verdict,
                    "importance": "material",
                    "alignment": "objective",
                    "rationale": "Synthetic review declaration; not empirical evidence.",
                    "evidence_ids": evidence,
                    "advance_verdict": verdict,
                }
                if arm != "unaided_single_model":
                    row["advance_id"] = packet["criteria"][0]["id"]
                rows.append(row)
            validity = {
                "verdict": "unknown" if position == "secondary" else "valid",
                "rationale": "Synthetic validity fixture; no claim of scientific validation.",
                "evidence_ids": [packet["evidence"][0]["id"]] if position == "primary" else [],
            }
            review = {
                "version": review_port.VERSION,
                "reviewer_id": assigned["reviewer_id"],
                "packet_sha256": digest,
                "assessments": rows,
                "validity": validity,
            }

            def write_review(name, value, *, directory=directory, assigned=assigned, digest=digest):
                review_name = name + ".review.json"
                attestation_name = name + ".attestation.json"
                local.write_new(directory, review_name, value)
                review_sha = hashlib.sha256((directory / review_name).read_bytes()).hexdigest()
                local.write_new(
                    directory,
                    attestation_name,
                    {
                        "version": "rq-human-review-zero-provider-v1",
                        "slot_id": assigned["review_slot_id"],
                        "binding_sha256": assigned["binding_sha256"],
                        "reviewer_id": assigned["reviewer_id"],
                        "review_sha256": review_sha,
                        "provider_calls": 0,
                        "provider_input_tokens": 0,
                        "provider_output_tokens": 0,
                        "provider_cost_nanos": 0,
                    },
                )
                return {
                    "independently_approved_packet_sha256": digest,
                    "review_name": review_name,
                    "expected_review_sha256": review_sha,
                    "attestation_name": attestation_name,
                    "expected_attestation_sha256": hashlib.sha256(
                        (directory / attestation_name).read_bytes()
                    ).hexdigest(),
                }

            invalid = write_review(position + "-wrong", {**review, "reviewer_id": "unassigned"})
            with self.assertRaises(ValueError):
                review_port.import_live_review(directory, **common, position=position, **invalid)
            self.assertEqual(claimed, journal.read_bytes())
            reference = write_review(position, review)
            imported = review_port.import_live_review(
                directory, **common, position=position, **reference
            )
            self.assertEqual(imported["advance_count"], int(supported))
            self.assertFalse(imported["scientific_result_accepted"])
            self.assertEqual(imported["review_accounting"]["reported_tokens"], 0)
            self.assertIs(
                imported["validity_regression"], None if position == "secondary" else False
            )
            settled = journal.read_bytes()
            self.assertEqual(
                review_port.read_live_review(directory, **common, position=position, **reference),
                imported,
            )
            self.assertEqual(settled, journal.read_bytes())
            with self.assertRaises(ValueError):
                review_port.import_live_review(directory, **common, position=position, **reference)
            self.assertEqual(settled, journal.read_bytes())
            refs.setdefault(slot_id, {})[position] = reference
        report = read_live_scientific_report(
            root,
            expected_authorization_sha256=auth_sha,
            expected_result_sha256_by_slot=result_digests,
            review_inputs_by_slot=refs,
        )
        self.assertEqual(sum(row["bound_review_count"] for row in report["review_slots"]), 10)
        self.assertFalse(report["primary_rates_verified"])
        self.assertFalse(report["confirmatory_eligible"])
        self.assertFalse(report["independent_custody_authenticated_here"])
        self.assertTrue(all(row["complete_review_positions"] for row in report["review_slots"]))
        diagnostics = report["terminal_diagnostics"]
        self.assertEqual(diagnostics["bound_slots"], 8)
        self.assertEqual(diagnostics["missing_or_unbound_slots"], 0)
        for row in diagnostics["slots"]:
            identifier = row["slot_id"]
            observed = row["diagnostic"]
            contexts = [
                call["context"]
                for call in observed_wires
                if call["slot_id"] == identifier and call["context"] is not None
            ]
            if slots[identifier]["arm"] == "unaided_single_model":
                self.assertIsNone(observed["process_diagnostics"])
                self.assertIsNone(observed["wire_diagnostics"])
                continue
            self.assertEqual(len(contexts), 2)
            wire = observed["wire_diagnostics"]
            process = observed["process_diagnostics"]
            self.assertEqual(wire["role_context_attempts_parsed"], len(contexts))
            projected = Counter()
            projections = 0
            for context in contexts:
                attention = context.get("context_manifest", {}).get("obligation_attention")
                if not isinstance(attention, dict):
                    continue
                projections += 1
                for key in (
                    "available_ledger_count",
                    "open_count",
                    "active_count_before_wire_budget",
                    "deferred_count",
                    "deprioritized_count",
                    "prerequisite_deferred_count",
                    "protected_overflow",
                    "alias_count",
                ):
                    projected[key] += attention.get(key, 0)
                projected["wire_obligation_count"] += len(context["obligation_ledger"])
            self.assertEqual(process["attention_projection_attempts_observed"], projections)
            self.assertEqual(
                process["attention_projection_counts_known"],
                dict(projected) if projections else None,
            )
            self.assertEqual(
                process["attention_projection_counts"],
                dict(projected) if projections == len(contexts) else None,
            )
            expected_retrieval = Counter()
            complete_contexts = 0
            categories = {
                "delivered",
                "budget_or_size",
                "inaccessible",
                "uncertain_delivery",
                "transient_failure",
                "absent_or_inaccessible",
                "absent",
                "unavailable",
            }
            for context in contexts:
                entries = context.get("context_retrieval_results")
                if not isinstance(entries, list):
                    continue
                complete = True
                for entry in entries:
                    outcome = entry.get("dependency_outcome") if isinstance(entry, dict) else None
                    if isinstance(outcome, str) and outcome in categories:
                        expected_retrieval[outcome] += 1
                    else:
                        complete = False
                if complete:
                    complete_contexts += 1
            known = wire["retrieval_outcome_occurrences_known"]
            self.assertEqual(known, dict(expected_retrieval))
            self.assertEqual(wire["retrieval_outcome_count_known"], sum(known.values()))
            self.assertEqual(wire["retrieval_context_attempts_observed"], complete_contexts)
            self.assertEqual(
                wire["retrieval_outcome_occurrences_complete"], complete_contexts == len(contexts)
            )
            if wire["retrieval_outcome_occurrences_complete"]:
                self.assertEqual(wire["retrieval_outcome_occurrences"], known)
            else:
                self.assertIsNone(wire["retrieval_outcome_occurrences"])
                self.assertIsNone(wire["retrieval_outcome_count"])
        for row in diagnostics["slots"]:
            actual = row["diagnostic"]["resource_accounting"]
            authoritative = accounts[row["slot_id"]]["accounting"]
            for key in actual.keys() - {"provider_invoice_verified"}:
                self.assertEqual(actual[key], authoritative[key])
            self.assertFalse(actual["provider_invoice_verified"])
        rates = {
            row["slot_id"]: row for row in report["conditional_comparison"]["conditional_rate_rows"]
        }
        for row in report["review_slots"]:
            slot_id = row["slot_id"]
            overhead = row["review_overhead"]
            self.assertEqual(overhead["bound_review_slots"], overhead["allocated_review_slots"])
            self.assertEqual(overhead["reported_provider_tokens"], 0)
            self.assertEqual(overhead["provider_equivalent_cost_usd"], 0)
            self.assertIsNone(overhead["human_labor_cost_usd"])
            self.assertIsNone(overhead["human_review_elapsed_seconds"])
            bound = live.bind_terminal_live_result(
                root / slot_id,
                expected_result_sha256=result_digests[slot_id],
                expected_authorization_sha256=auth_sha,
            )
            elapsed = row["time_to_first_supported_advance_seconds"]
            if slots[slot_id]["arm"] == "unaided_single_model":
                retained = json.loads((root / slot_id / "result.json").read_bytes())
                expected_elapsed = (
                    datetime.fromisoformat(retained["response_received_at"])
                    - datetime.fromisoformat(retained["dispatch_started_at"])
                ).total_seconds()
                self.assertEqual(bound["private_comparator_elapsed_seconds"], expected_elapsed)
                if slot_id in supported_slots:
                    self.assertEqual(elapsed, expected_elapsed)
                    self.assertEqual(
                        row["time_to_advance_basis"], "local_dispatch_to_complete_response"
                    )
            else:
                self.assertIsNone(bound["private_comparator_elapsed_seconds"])
                if slot_id in supported_slots:
                    saved = bound["private_output"]
                    self.assertEqual(len(saved["artifacts"]), 1)
                    expected_elapsed = (
                        datetime.fromisoformat(saved["artifacts"][0]["created_at"])
                        - datetime.fromisoformat(saved["started_at"])
                    ).total_seconds()
                    self.assertEqual(elapsed, expected_elapsed)
                    self.assertEqual(
                        row["time_to_advance_basis"], "saved_session_start_to_supported_finding"
                    )
            if slot_id not in supported_slots:
                self.assertIsNone(elapsed)
                self.assertIsNone(row["time_to_advance_basis"])
            if slot_id in supported_slots:
                accounting = accounts[slot_id]["accounting"]
                self.assertEqual(row["advance_count"], 1)
                self.assertIs(row["validity_regression"], False)
                self.assertAlmostEqual(
                    rates[slot_id]["per_million_tokens"], 1_000_000 / accounting["reported_tokens"]
                )
                self.assertAlmostEqual(
                    rates[slot_id]["per_equivalent_dollar"], 1 / accounting["equivalent_cost_usd"]
                )
            if row["validity_regression"] is None:
                self.assertIsNone(rates[slot_id]["per_million_tokens"])
                self.assertIsNone(rates[slot_id]["per_equivalent_dollar"])
        wrong_refs = deepcopy(refs)
        first, second = list(refs)[:2]
        wrong_refs[first]["primary"] = refs[second]["primary"]
        before = journal.read_bytes()
        with self.assertRaises((ValueError, OSError)):
            read_live_scientific_report(
                root,
                expected_authorization_sha256=auth_sha,
                expected_result_sha256_by_slot=result_digests,
                review_inputs_by_slot=wrong_refs,
            )
        self.assertEqual(before, journal.read_bytes())
        final = campaign.campaign_report(journal, plan, plan["sha256"])
        self.assertEqual(report["campaign_accounting"], final)
        self.assertEqual(final["groups"]["review"]["closed_slots"], 10)
        self.assertEqual(final["groups"]["review"]["reported_tokens"], 0)


if __name__ == "__main__":
    unittest.main()
