"""Provider-free bounded registry bridge regression; invoke from BLUE harness."""

import hashlib
import unittest
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid4, uuid5

import test_rq_architecture_profiles as matched_profiles

from sigma import rq_benchmarks as rq
from sigma import rq_bounded_admission as bounded
from sigma import rq_public_pilot as pilot
from sigma import rq_public_pilot_registry as bridge
from sigma.projects import ProjectError
from sigma.research_budget import new_ledger
from sigma.research_method_sources import methodology_digest


class PublicRegistryBridgeTests(unittest.TestCase):
    def test_actual_registry_preregistration_and_rejection(self):
        from dataclasses import asdict

        from sigma.research_adaptive_iteration import POLICY_VERSION
        from sigma.research_adaptive_schedule import VERSION as SCHEDULE_VERSION
        from sigma.research_curation_requests import RequestPolicy
        from sigma.research_obligation_attention import DEFAULT_ACTIVE_LIMIT
        from sigma.research_targeted_context import TARGETED_CONTEXT_VERSION
        from sigma.rq_case_oracles import public_cases

        case = public_cases()[0]
        baseline = matched_profiles.MatchedRunTests().admission()
        baseline.update(
            problem=pilot.public_problem(case),
            mode="api_key",
            funding_source="api_key",
            cloud_sponsored=False,
            call_limit=6,
            identity_hash=hashlib.sha256(b"fixture-account").hexdigest(),
            hard_budget_ledger=new_ledger(
                call_limit=6,
                input_token_limit=100000,
                output_tokens_per_call=4000,
                total_output_token_limit=8000,
                cost_limit_usd=5,
                input_price_per_million=1,
                output_price_per_million=10,
                strict_output_cap=True,
            ),
        )
        baseline["matched_arm_initial_questions"] = [
            {"strategy_id": row["strategy_id"], "question": row["current_question"]}
            for row in baseline["strategy_runs"]
        ]
        sources = baseline["research_method_sources"]
        sources["sha256"] = methodology_digest(sources)
        fixture_sha = rq.freeze({"fixture": "public isolated mock"})
        plan = pilot.freeze_public_pilot(baseline, case, fixture_sha256=fixture_sha)
        consent = {
            "mode": "mock_fixture_only",
            "plan_sha256": plan["sha256"],
            "fixture_sha256": fixture_sha,
        }
        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            queued = {}
            for index, slot in enumerate(plan["slots"]):
                record = deepcopy(baseline)
                path = root / f"slot-{index}.sigma"
                path.mkdir()
                strategy_id = str(uuid4())
                now = datetime.now(UTC)
                record.update(
                    id=str(uuid4()),
                    project_id=str(uuid4()),
                    project_path=str(path),
                    idempotency_key=str(uuid4()),
                    strategy_ids=[strategy_id],
                    guard_hash=rq.freeze({"fixture": index}),
                    guard_state_hash=rq.freeze({"fixture_guard": index}),
                    started_at=now.isoformat(),
                    deadline_at=(now + timedelta(minutes=59, seconds=index)).isoformat(),
                )
                record["strategy_snapshot"][0]["id"] = strategy_id
                record["strategy_runs"][0]["strategy_id"] = strategy_id
                record["matched_arm_initial_questions"][0]["strategy_id"] = strategy_id
                if slot["arm"] != pilot.ARMS[0]:
                    record.update(
                        iteration_policy_version=POLICY_VERSION,
                        targeted_context_version=TARGETED_CONTEXT_VERSION,
                        adaptive_schedule_version=SCHEDULE_VERSION,
                        iteration_policy_config={
                            "candidate_limit": 6,
                            "repeat_limit": 1,
                            "repeat_matching": 1,
                        },
                        verification_dependency_version="verification-result-v1",
                        obligation_attention={
                            "version": "attention-v2",
                            "active_limit": DEFAULT_ACTIVE_LIMIT,
                            "model_curation_enabled": False,
                            "request_policy": asdict(RequestPolicy(enabled=False)),
                            "model": "gpt-6-luna",
                            "effort": "low",
                        },
                    )
                queued[slot["slot_id"]] = record
            args = {
                "baseline_admission": baseline,
                "case": case,
                "fixture_sha256": fixture_sha,
                "queued_by_slot": queued,
                "consent": consent,
                "transport_mode": "mock_fixture_only",
            }
            with patch.object(bounded, "local_projects_root", return_value=root):
                frozen = bridge.freeze_registry_bridge(plan, plan["sha256"], **args)
                self.assertEqual(
                    frozen, bridge.freeze_registry_bridge(plan, plan["sha256"], **args)
                )
                self.assertFalse(frozen["matched_v3_comparison_eligible"])
                projection = bridge.validate_logical_projection(
                    frozen, frozen["sha256"], plan=plan, expected_plan_sha256=plan["sha256"], **args
                )
                self.assertEqual(projection, frozen["logical_projection"])
                self.assertEqual(projection["version"], bridge.PROJECTION_VERSION)
                remaining = {
                    row["physical_manifest"]["remaining_wall_seconds"] for row in frozen["slots"]
                }
                self.assertEqual(len(remaining), 4)
                for row in frozen["slots"]:
                    self.assertEqual(
                        row["physical_manifest"]["logical_projection_sha256"], projection["sha256"]
                    )
                tampered = deepcopy(frozen)
                tampered["logical_projection"]["controls_sha256"] = "0" * 64
                with self.assertRaises(ValueError):
                    bridge.validate_logical_projection(
                        tampered,
                        frozen["sha256"],
                        plan=plan,
                        expected_plan_sha256=plan["sha256"],
                        **args,
                    )
                self.assertEqual(len({r["registry_marker"]["slot_id"] for r in frozen["slots"]}), 4)
                namespace = uuid5(
                    NAMESPACE_URL, "https://github.com/bkramerext/sigma/rq-public-pilot-registry"
                )
                for row in frozen["slots"]:
                    self.assertEqual(
                        row["registry_marker"]["slot_id"],
                        str(uuid5(namespace, row["pilot_slot_id"])),
                    )
                first = plan["slots"][0]["slot_id"]
                altered = deepcopy(queued)
                altered[first]["hard_budget_ledger"]["total_output_token_limit"] += 1
                with self.assertRaises(ValueError):
                    bridge.freeze_registry_bridge(
                        plan, plan["sha256"], **{**args, "queued_by_slot": altered}
                    )
                altered = deepcopy(queued)
                altered[first]["strategy_runs"][0]["current_question"] = "Changed"
                with self.assertRaises(ValueError):
                    bridge.freeze_registry_bridge(
                        plan, plan["sha256"], **{**args, "queued_by_slot": altered}
                    )
                altered = deepcopy(queued)
                altered[first]["matched_arm_initial_questions"][0]["question"] = "Changed roster"
                with self.assertRaises(ValueError):
                    bridge.freeze_registry_bridge(
                        plan, plan["sha256"], **{**args, "queued_by_slot": altered}
                    )
                for delta in (timedelta(0), timedelta(minutes=61)):
                    altered = deepcopy(queued)
                    start = datetime.fromisoformat(altered[first]["started_at"])
                    altered[first]["deadline_at"] = (start + delta).isoformat()
                    with self.assertRaises(ValueError):
                        bridge.freeze_registry_bridge(
                            plan, plan["sha256"], **{**args, "queued_by_slot": altered}
                        )
                fingerprint = bounded.credential_fingerprint("synthetic-fixture-credential")
                registration_consent = {
                    "mode": "mock_fixture_only",
                    "bridge_sha256": frozen["sha256"],
                    "plan_sha256": plan["sha256"],
                    "fixture_sha256": fixture_sha,
                    "credential_digest": fingerprint,
                }
                registration = {
                    "plan": plan,
                    "expected_plan_sha256": plan["sha256"],
                    "baseline_admission": baseline,
                    "case": case,
                    "fixture_sha256": fixture_sha,
                    "queued_by_slot": queued,
                    "plan_consent": consent,
                    "consent": registration_consent,
                    "credential_digest": fingerprint,
                    "transport_mode": "mock_fixture_only",
                }
                with self.assertRaises(ValueError):
                    bridge.register_fixture_bridge(
                        frozen, frozen["sha256"], **{**registration, "consent": None}
                    )
                with self.assertRaises(ValueError):
                    bridge.register_fixture_bridge(
                        frozen, frozen["sha256"], **{**registration, "credential_digest": "0" * 64}
                    )
                markers = bridge.register_fixture_bridge(frozen, frozen["sha256"], **registration)
                for marker, row in zip(markers, frozen["slots"], strict=True):
                    self.assertEqual(marker["manifest_digest"], rq.freeze(row["physical_manifest"]))
                    self.assertEqual(
                        bounded.registered_arm(marker["project_path"], marker["project_id"]), marker
                    )
                    with self.assertRaises(ProjectError):
                        bounded.validate_saved_arm({bounded.KEY: marker}, marker["project_path"])
                with self.assertRaises(ProjectError):
                    bridge.register_fixture_bridge(frozen, frozen["sha256"], **registration)


class PublicRegistryProductionPreviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_four_actual_previews_and_registry_no_dispatch(self):
        import json
        import os

        from provider_replay import deny_network
        from research_sessions_part1 import MODEL

        from sigma import global_research_settings, project_types
        from sigma import research_sessions as sessions
        from sigma.projects import create_strategy, initialize_project
        from sigma.rq_architecture_profiles import profiles
        from sigma.rq_case_oracles import public_cases

        case = public_cases()[0]
        fixture_sha = rq.freeze({"fixture": "actual local four-slot preview"})
        settings = {"turn_limit": 1, "supervisor_mode": "none"}

        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            with (
                patch.dict(
                    os.environ,
                    {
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
                common = project_types.common_references()["research_standards_references"]
                mathematical = next(
                    item for item in project_types.builtin_types() if item.id == "mathematical"
                )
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

                async def preview(name: str, arm: str) -> dict:
                    path = root / f"{name}.sigma"
                    view = initialize_project(
                        path,
                        "Public fixture",
                        pilot.public_problem(case),
                        research_mode="mathematical",
                    )
                    strategy = create_strategy(
                        path, "Saved approach", "Check the stated assumptions and finite claim."
                    ).project.strategies[0]
                    sessions.save_limits(
                        str(path),
                        {
                            **sessions.NEW_DEFAULT_LIMITS,
                            "session_duration_minutes": 10,
                            "maximum_estimated_cost_usd": 5.0,
                            "maximum_input_tokens_per_session": 200_000,
                            "output_tokens_per_call": 4000,
                        },
                    )
                    with patch.dict(os.environ, profiles()[arm].experiment_environment()):
                        record = await sessions.preview_bounded_arm(
                            str(path),
                            strategy.id,
                            str(uuid4()),
                            view.project.id,
                            session_id=str(uuid4()),
                            model=MODEL,
                            reasoning_effort="high",
                            deadline_at=(datetime.now(UTC) + timedelta(minutes=5)).isoformat(),
                            session_settings=settings,
                            total_output_token_limit=8000,
                        )
                    self.assertEqual(sessions._all(str(path)), [])
                    self.assertEqual(record["hard_budget_ledger"]["calls"], [])
                    self.assertNotIn(bounded.KEY, record)
                    return record

                with (
                    patch.object(sessions, "auth_context", side_effect=AssertionError("auth")),
                    patch.object(
                        sessions, "configuration", side_effect=AssertionError("discovery")
                    ),
                    patch.object(sessions, "_worker", side_effect=AssertionError("worker")),
                    patch.object(sessions, "_save", side_effect=AssertionError("session write")),
                ):
                    baseline = await preview("baseline", pilot.ARMS[0])
                    plan = pilot.freeze_public_pilot(baseline, case, fixture_sha256=fixture_sha)
                    queued = {}
                    for index, slot in enumerate(plan["slots"]):
                        queued[slot["slot_id"]] = await preview(f"slot-{index}", slot["arm"])
                    plan_consent = {
                        "mode": "mock_fixture_only",
                        "plan_sha256": plan["sha256"],
                        "fixture_sha256": fixture_sha,
                    }
                    inputs = {
                        "baseline_admission": baseline,
                        "case": case,
                        "fixture_sha256": fixture_sha,
                        "queued_by_slot": queued,
                        "consent": plan_consent,
                        "transport_mode": "mock_fixture_only",
                    }
                    frozen = bridge.freeze_registry_bridge(plan, plan["sha256"], **inputs)
                    projection = bridge.validate_logical_projection(
                        frozen,
                        frozen["sha256"],
                        plan=plan,
                        expected_plan_sha256=plan["sha256"],
                        **inputs,
                    )
                    self.assertEqual(projection, frozen["logical_projection"])
                    fingerprint = bounded.credential_fingerprint("mock-preview-only")
                    consent = {
                        "mode": "mock_fixture_only",
                        "bridge_sha256": frozen["sha256"],
                        "plan_sha256": plan["sha256"],
                        "fixture_sha256": fixture_sha,
                        "credential_digest": fingerprint,
                    }
                    markers = bridge.register_fixture_bridge(
                        frozen,
                        frozen["sha256"],
                        plan=plan,
                        expected_plan_sha256=plan["sha256"],
                        baseline_admission=baseline,
                        case=case,
                        fixture_sha256=fixture_sha,
                        queued_by_slot=queued,
                        plan_consent=plan_consent,
                        consent=consent,
                        credential_digest=fingerprint,
                        transport_mode="mock_fixture_only",
                    )
                    self.assertEqual(len(markers), 4)
                    for marker, slot in zip(markers, plan["slots"], strict=True):
                        record = queued[slot["slot_id"]]
                        self.assertEqual(
                            marker,
                            bounded.marker_from_preview(
                                record,
                                slot_id=marker["slot_id"],
                                manifest_digest=marker["manifest_digest"],
                            ),
                        )
                        entry = root / ".rq-bounded-arms" / f"{marker['slot_id']}.json"
                        self.assertIs(json.loads(entry.read_text())["claimed"], False)
                        self.assertEqual(sessions._all(marker["project_path"]), [])
                        self.assertEqual(record["deadline_at"], marker["deadline_at"])
                        self.assertEqual(
                            record["hard_budget_ledger"]["total_output_token_limit"], 8000
                        )


if __name__ == "__main__":
    unittest.main()
