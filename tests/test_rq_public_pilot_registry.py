"""Provider-free bounded registry bridge regression; invoke from BLUE harness."""

import hashlib
import unittest
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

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
                self.assertEqual(frozen, bridge.freeze_registry_bridge(plan, plan["sha256"], **args))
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
                        bounded.validate_saved_arm(
                            {bounded.KEY: marker}, marker["project_path"]
                        )
                with self.assertRaises(ProjectError):
                    bridge.register_fixture_bridge(frozen, frozen["sha256"], **registration)


if __name__ == "__main__":
    unittest.main()
