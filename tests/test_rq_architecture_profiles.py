"""Offline architecture profile validation; no provider or environment mutation."""

import base64
import hashlib
import json
import unittest
import zlib
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from sigma import rq_benchmarks as rq
from sigma import rq_case_oracles as oracles
from sigma.increment22_baseline import dispatch_turn
from sigma.research_budget import (
    BudgetExceeded,
    mark_unknown,
    new_ledger,
    reserve_before_dispatch,
    settle_after_response,
)
from sigma.research_iteration import CONTRACT_VERSION
from sigma.rq_architecture_profiles import Profile, freeze_arm, profiles, validate_matched
from sigma.rq_benchmarks import RUBRIC_VERSION
from sigma.rq_matched_comparator import (
    advance_persistent_fixture,
    freeze_comparator,
    replay_comparator,
    scientific_starting_input,
)
from sigma.rq_matched_review import bind_review, compare_runs, make_packet, ordered_packets
from sigma.rq_matched_runs import (
    OVERHEAD_VERSION,
    OVERHEAD_VERSION_V2,
    VERSION,
    VERSION_V2,
    VERSION_V3,
    account_experiment_usage,
    bind_saved_run,
    freeze_protocol,
)
from sigma.rq_matched_workflow import bind_onp_order
from sigma.rq_matched_workflow import main as workflow_main


class ArchitectureProfileTests(unittest.TestCase):
    def test_isolated_profiles_and_dependency_guards(self):
        arms = profiles()
        baseline = arms["paired_control"].environment()
        for name, changed in (
            ("iteration", {"SIGMA_RESEARCH_ITERATION_POLICY"}),
            ("attention", {"SIGMA_OBLIGATION_ATTENTION"}),
            ("targeted", {"SIGMA_RESEARCH_CONTEXT_POLICY"}),
        ):
            env = arms[name].environment()
            self.assertEqual({key for key in env if env[key] != baseline[key]}, changed)
        with self.assertRaises(ValueError):
            Profile(schedule=True)
        with self.assertRaises(ValueError):
            Profile(auxiliary=True)
        combined = arms["combined_deterministic"].environment()
        auxiliary = arms["combined_auxiliary"].environment()
        self.assertEqual(
            {key for key in combined if combined[key] != auxiliary[key]},
            {"SIGMA_OBLIGATION_MODEL_CURATION"},
        )

    def test_validate_saved_arm(self):
        record = {"iteration_contract_version": CONTRACT_VERSION}
        profiles()["paired_control"].verify_saved(record)
        with self.assertRaises(ValueError):
            profiles()["iteration"].verify_saved(record)
        record["iteration_policy_version"] = "adaptive-v1"
        profiles()["iteration"].verify_saved(record)
        with self.assertRaises(ValueError):
            profiles()["paired_control"].verify_saved(record)

    def test_controls_and_arm_digest_must_match(self):
        controls = {
            "starting_sha256": "a" * 64,
            "source_snapshot_sha256": "b" * 64,
            "access_sha256": "c" * 64,
            "strategy_ids": ["a", "b", "c"],
            "model": "fixture",
            "effort": "medium",
            "hard_budget": {"calls": 12, "input_tokens": 100000, "cost_microusd": 1000},
            "review_rubric": RUBRIC_VERSION,
        }
        left = freeze_arm("paired_control", controls)
        right = freeze_arm("combined_deterministic", controls)
        validate_matched(left, right)
        self.assertEqual(left, freeze_arm("paired_control", controls))
        changed = deepcopy(right)
        changed["environment"]["SIGMA_OBLIGATION_MODEL_CURATION"] = "true"
        with self.assertRaises(ValueError):
            validate_matched(left, changed)
        controls["hard_budget"]["calls"] += 2
        with self.assertRaises(ValueError):
            validate_matched(left, freeze_arm("combined_deterministic", controls))


class MatchedRunTests(unittest.TestCase):
    def admission(self):
        return {
            "id": "fixture-run",
            "project_id": "fixture-project",
            "guard_hash": "a" * 64,
            "guard_state_hash": "b" * 64,
            "problem": "Prove or refute the finite claim.",
            "strategy_ids": ["s"],
            "strategy_snapshot": [{"id": "s", "title": "Test", "eligibility": "eligible"}],
            "prior_session_findings": [],
            "prior_session_obligations": [],
            "prior_session_failures": [],
            "started_at": "2026-01-01T00:00:00+00:00",
            "updated_at": "2026-01-01T00:00:01+00:00",
            "strategy_runs": [
                {
                    "strategy_id": "s",
                    "strategy_title": "Test",
                    "strategy_text": "Refute",
                    "status": "queued",
                    "cycle": 0,
                    "calls_used": 0,
                    "artifacts": [],
                    "current_question": "Test the claim.",
                    "pending_investigation": None,
                }
            ],
            "model": "fixture",
            "reasoning_effort": "medium",
            "identity_hash": "c" * 64,
            "session_settings": {"brainstorm_mode": False},
            "scheduler_version": 2,
            "iteration_contract_version": CONTRACT_VERSION,
            "research_method_sources": {"sources": []},
            "duration_limit_minutes": 60,
            "maximum_input_tokens_per_session": 100000,
            "maximum_estimated_cost_usd": 5.0,
            "output_token_limit": 4000,
            "calls_used": 0,
            "steps": [],
            "artifacts": [],
            "status": "queued",
            "hard_budget_ledger": new_ledger(
                call_limit=6,
                input_token_limit=100000,
                output_tokens_per_call=4000,
                cost_limit_usd=5.0,
                input_price_per_million=1.0,
                output_price_per_million=10.0,
            ),
        }

    def protocol(self, admission):
        return freeze_protocol(
            admission,
            case_sha256="d" * 64,
            starting_state_sha256="e" * 64,
            access_sha256="f" * 64,
            arms=["paired_control", "iteration"],
            seeds=[3],
            reviewer_seed=5,
        )

    def test_onp_order_binding_is_planning_only_and_preserves_stage(self):
        protocol = freeze_protocol(
            self.admission(),
            case_sha256="d" * 64,
            starting_state_sha256="e" * 64,
            access_sha256="f" * 64,
            arms=["paired_control", "combined_deterministic_v2"],
            seeds=[1, 2, 3, 4],
            reviewer_seed=5,
        )
        # Pinned canonical YELLOW order for these two synthetic digests.
        slots = [
            ("blocked", 3, 1),
            ("pre_stagnation", 4, 0),
            ("blocked", 2, 0),
            ("pre_stagnation", 2, 0),
            ("blocked", 4, 0),
            ("blocked", 1, 1),
            ("pre_stagnation", 3, 1),
            ("pre_stagnation", 1, 1),
        ]
        arms = ["paired_control", "combined_deterministic_v2"]
        body = {
            "version": "rq-onp-order-v1",
            "phase": "exploratory",
            "seed": 99620261129,
            "planning_only": True,
            "held_out": False,
            "confirmatory_eligible": False,
            "arm_count": 16,
            "blocks": [
                {
                    "stage": stage,
                    "snapshot_sha256": ("e" if stage == "blocked" else "a") * 64,
                    "block": block,
                    "arms": [arms[first], arms[1 - first]],
                }
                for stage, block, first in slots
            ],
        }
        order = {**body, "sha256": rq.freeze(body)}
        bound = bind_onp_order(protocol, order, order["sha256"], "blocked")
        self.assertEqual([row["block"] for row in bound["blocks"]], [3, 2, 4, 1])
        self.assertFalse(bound["confirmatory_eligible"])
        self.assertEqual(protocol["version"], VERSION_V3)
        self.assertEqual(
            protocol["verification_dependency_version"],
            {"paired_control": None, "combined_deterministic_v2": "verification-result-v1"},
        )
        historical = {key: value for key, value in protocol.items() if key != "sha256"}
        historical["version"] = VERSION_V2
        historical.pop("verification_dependency_version")
        historical["sha256"] = rq.freeze(historical)
        self.assertEqual(
            bind_onp_order(historical, order, order["sha256"], "blocked")["blocks"],
            bound["blocks"],
        )
        changed_protocol = deepcopy(protocol)
        changed_protocol["verification_dependency_version"]["combined_deterministic_v2"] = None
        changed_protocol["sha256"] = rq.freeze(
            {key: value for key, value in changed_protocol.items() if key != "sha256"}
        )
        with self.assertRaises(ValueError):
            bind_onp_order(changed_protocol, order, order["sha256"], "blocked")
        with self.assertRaises(ValueError):
            bind_onp_order(protocol, order, order["sha256"], "pre_stagnation")
        with self.assertRaises(ValueError):
            bind_onp_order(protocol, order, "0" * 64, "blocked")
        changed = deepcopy(body)
        changed["blocks"].reverse()
        for invalid in ({**body, "seed": 0}, changed):
            digest = rq.freeze(invalid)
            with self.assertRaises(ValueError):
                bind_onp_order(protocol, {**invalid, "sha256": digest}, digest, "blocked")
        for bad_digest in ("invalid", oracles.public_cases()[0]["sha256"]):
            invalid = deepcopy(body)
            for row in invalid["blocks"]:
                if row["stage"] == "pre_stagnation":
                    row["snapshot_sha256"] = bad_digest
            digest = rq.freeze(invalid)
            with self.assertRaises(ValueError):
                bind_onp_order(protocol, {**invalid, "sha256": digest}, digest, "blocked")
        legacy = {key: value for key, value in protocol.items() if key != "sha256"}
        legacy["version"] = VERSION
        legacy.pop("iteration_repeat_matching")
        legacy.pop("verification_dependency_version")
        legacy["sha256"] = rq.freeze(legacy)
        with self.assertRaises(ValueError):
            bind_onp_order(legacy, order, order["sha256"], "blocked")

    def test_local_offline_workflow_register_packet_compare_and_reject_overwrite(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)

            def write(name, obj):
                path = root / name
                path.write_text(json.dumps(obj))
                return str(path)

            def invoke(action, spec, name):
                out = root / name
                self.assertEqual(
                    workflow_main([action, "--spec", write("spec.json", spec), "--out", str(out)]),
                    0,
                )
                return out, json.loads(out.read_text())

            admission = self.admission()
            result = deepcopy(admission)
            result["status"] = "failed"
            admission_path = write("admission.json", admission)
            result_path = write("result.json", result)
            registration, protocol = invoke(
                "register",
                {
                    "admission": admission_path,
                    "case_sha256": "d" * 64,
                    "starting_state_sha256": "e" * 64,
                    "access_sha256": "f" * 64,
                    "arms": ["paired_control", "iteration"],
                    "seeds": [3],
                    "reviewer_seed": 5,
                },
                "protocol.json",
            )
            common = {
                "protocol": str(registration),
                "expected_protocol_sha256": protocol["sha256"],
            }
            packet_path, envelope = invoke(
                "packet",
                {
                    **common,
                    "arm": "paired_control",
                    "seed": 3,
                    "admission": admission_path,
                    "result": result_path,
                },
                "packet.json",
            )
            _, configuration = invoke(
                "arm-config", {**common, "arm": "iteration", "seed": 3}, "arm.json"
            )
            self.assertEqual(protocol["version"], VERSION_V3)
            self.assertEqual(configuration["iteration_repeat_matching"], 1)
            self.assertIn("verification_dependency_version", configuration)
            self.assertIsNone(configuration["verification_dependency_version"])
            changed_protocol = deepcopy(protocol)
            changed_protocol["verification_dependency_version"]["iteration"] = (
                "verification-result-v1"
            )
            changed_protocol["sha256"] = rq.freeze(
                {key: value for key, value in changed_protocol.items() if key != "sha256"}
            )
            with self.assertRaises(SystemExit):
                invoke(
                    "arm-config",
                    {
                        "protocol": write("changed-protocol.json", changed_protocol),
                        "expected_protocol_sha256": changed_protocol["sha256"],
                        "arm": "iteration",
                        "seed": 3,
                    },
                    "invalid-configuration.json",
                )
            baseline_path, baseline = invoke(
                "comparator-plan",
                {
                    **common,
                    "admission": admission_path,
                    "kind": "persistent_single_role",
                    "sample_count": 2,
                    "session_turns": [1, 1],
                    "seed": 3,
                },
                "baseline-plan.json",
            )
            baseline_spec = {
                **common,
                "admission": admission_path,
                "comparator": str(baseline_path),
                "expected_plan_sha256": baseline["plan"]["sha256"],
                "journal": str(root / "baseline-journal"),
            }
            _, status = invoke("baseline-fixture-status", baseline_spec, "baseline-status.json")
            self.assertEqual(status["turns_retained"], 0)
            response = {
                "id": "fixture-private-response",
                "model": admission["model"],
                "status": "completed",
                "usage": {"input_tokens": 12, "output_tokens": 4},
                "output": "PRIVATE BASELINE RESPONSE",
            }
            with self.assertRaises(SystemExit):
                invoke(
                    "baseline-fixture-step",
                    {
                        **baseline_spec,
                        "fixture": write(
                            "wrong-fixture.json", {"request_sha256": "0" * 64, "response": response}
                        ),
                    },
                    "bad-baseline.json",
                )
            self.assertFalse((root / "baseline-journal" / "0001-reservation.json").exists())
            for index in range(2):
                response["id"] = f"fixture-response-{index}"
                _, status = invoke(
                    "baseline-fixture-step",
                    {
                        **baseline_spec,
                        "fixture": write(
                            "fixture.json",
                            {"request_sha256": status["next_request_sha256"], "response": response},
                        ),
                    },
                    f"baseline-turn-{index}.json",
                )
            self.assertEqual(status["stop_reason"], "completed_schedule")
            self.assertEqual(status["accepted_turns"], 2)
            self.assertNotIn("PRIVATE BASELINE RESPONSE", json.dumps(status))
            _, visible = invoke(
                "review-export",
                {
                    **common,
                    "trials": [
                        {
                            "envelope": str(packet_path),
                            "admission": admission_path,
                            "result": result_path,
                        }
                    ],
                },
                "visible.json",
            )
            self.assertEqual(visible, [envelope["packet"]])
            self.assertNotIn("private_binding", visible[0])
            another_admission = deepcopy(admission)
            another_admission["id"] = "another-run"
            another_result = deepcopy(result)
            another_result["id"] = another_admission["id"]
            another_admission_path = write("another-admission.json", another_admission)
            another_result_path = write("another-result.json", another_result)
            another_packet, _ = invoke(
                "packet",
                {
                    **common,
                    "arm": "paired_control",
                    "seed": 3,
                    "admission": another_admission_path,
                    "result": another_result_path,
                },
                "another-packet.json",
            )
            with self.assertRaises(SystemExit):
                invoke(
                    "review-export",
                    {
                        **common,
                        "trials": [
                            {
                                "envelope": str(packet_path),
                                "admission": admission_path,
                                "result": result_path,
                            },
                            {
                                "envelope": str(another_packet),
                                "admission": another_admission_path,
                                "result": another_result_path,
                            },
                        ],
                    },
                    "duplicate.json",
                )
            self.assertFalse((root / "duplicate.json").exists())
            report_spec = {
                **common,
                "trials": [
                    {
                        "envelope": str(packet_path),
                        "admission": admission_path,
                        "result": result_path,
                        "assessments": write("assessment.json", []),
                        "reviewer_id": "fixture-reviewer",
                        "reviewer_packet_sha256": envelope["private_binding"]["packet_sha256"],
                    }
                ],
            }
            report_path, report = invoke("compare", report_spec, "report.json")
            self.assertEqual({row["status"] for row in report["runs"]}, {"failed", "missing"})
            self.assertFalse(report["confirmatory_eligible"])
            self.assertEqual(report_path.stat().st_mode & 0o777, 0o600)
            with self.assertRaises(SystemExit):
                invoke("compare", report_spec, "report.json")
            self.assertEqual(json.loads(report_path.read_text()), report)
            with self.assertRaises(SystemExit):
                invoke(
                    "compare",
                    {**report_spec, "expected_protocol_sha256": "0" * 64},
                    "bad.json",
                )
            self.assertFalse((root / "bad.json").exists())
            packet_digest = envelope["private_binding"]["packet_sha256"]
            bound_review = bind_review(
                envelope,
                [],
                reviewer_packet_sha256=packet_digest,
                reviewer_id="fixture-reviewer",
                protocol=protocol,
                expected_protocol_sha256=protocol["sha256"],
                admission=admission,
                result=result,
            )
            receipt = {
                "id": "fixture-synthesis-receipt",
                "usage": {"input_tokens": 10, "output_tokens": 2},
                "output": "PRIVATE OVERHEAD PAYLOAD",
            }
            recorded: dict[str, Any] = {
                "version": OVERHEAD_VERSION,
                "run_sha256": envelope["private_binding"]["run"]["sha256"],
                "packet_sha256": packet_digest,
                "review_sha256": bound_review["sha256"],
                "categories": {
                    key: {"inventory_status": "unknown", "calls": []}
                    for key in ("retrieval", "tool", "synthesis", "independent_review")
                },
            }
            recorded["categories"]["synthesis"] = {
                "inventory_status": "complete",
                "calls": [
                    {
                        "call_id": "fixture-synthesis-call",
                        "purpose": "synthesis",
                        "status": "settled",
                        "input_tokens": 10,
                        "output_tokens": 2,
                        "cost_bound_usd": 0.001,
                        "receipt": receipt,
                        "receipt_sha256": rq.freeze(receipt),
                    }
                ],
            }
            overhead_trial = {
                **report_spec["trials"][0],
                "recorded_overhead": write("overhead.json", recorded),
                "expected_overhead_sha256": rq.freeze(recorded),
            }
            _, overhead_report = invoke(
                "compare", {**common, "trials": [overhead_trial]}, "overhead-report.json"
            )
            failed = next(row for row in overhead_report["runs"] if row["status"] == "failed")
            self.assertEqual(
                failed["review_and_synthesis_usage"]["synthesis"]["known_input_tokens"], 10
            )
            self.assertFalse(failed["total_experiment_usage_complete"])
            self.assertNotIn("PRIVATE OVERHEAD PAYLOAD", json.dumps(overhead_report))
            with self.assertRaises(SystemExit):
                invoke(
                    "compare",
                    {
                        **common,
                        "trials": [{**overhead_trial, "expected_overhead_sha256": "0" * 64}],
                    },
                    "bad-overhead.json",
                )

    def test_versioned_iteration_revision_preserves_legacy_protocol(self):
        admission = self.admission()
        admission["iteration_policy_version"] = "adaptive-v1"
        admission["iteration_policy_config"] = {"candidate_limit": 6, "repeat_limit": 1}
        legacy = freeze_protocol(
            admission,
            case_sha256="d" * 64,
            starting_state_sha256="e" * 64,
            access_sha256="f" * 64,
            arms=["paired_control", "iteration"],
            seeds=[3],
            reviewer_seed=5,
            version=VERSION,
        )
        result = deepcopy(admission)
        result["status"] = "ended"
        old = bind_saved_run(
            legacy,
            expected_protocol_sha256=legacy["sha256"],
            arm="iteration",
            seed=3,
            admission=admission,
            result=result,
        )
        self.assertEqual(old["version"], VERSION)
        # Canonical digest independently reconstructed from the pre-v2 freeze
        # contract and fixture at d63942336edc8da104f2f8fefa7a3b12ada6725c.
        self.assertEqual(
            legacy["sha256"], "1444fa8685ebb5d1e1169e1969e94213dd97f4f29e9f2816a41be5ce2877fb7d"
        )
        self.assertNotIn("iteration_repeat_matching", legacy)
        historical = {key: value for key, value in legacy.items() if key != "sha256"}
        historical["version"] = VERSION_V2
        historical["iteration_repeat_matching"] = {"paired_control": None, "iteration": 1}
        protocol = freeze_protocol(
            admission,
            case_sha256="d" * 64,
            starting_state_sha256="e" * 64,
            access_sha256="f" * 64,
            arms=["paired_control", "iteration"],
            seeds=[3],
            reviewer_seed=5,
            version=VERSION_V2,
        )
        self.assertEqual(protocol, {**historical, "sha256": rq.freeze(historical)})
        self.assertEqual(protocol["version"], VERSION_V2)
        self.assertEqual(
            protocol["iteration_repeat_matching"], {"paired_control": None, "iteration": 1}
        )
        with self.assertRaises(ValueError):
            bind_saved_run(
                protocol,
                expected_protocol_sha256=protocol["sha256"],
                arm="iteration",
                seed=3,
                admission=admission,
                result=result,
            )
        admission["iteration_policy_config"]["repeat_matching"] = 1
        result["iteration_policy_config"]["repeat_matching"] = 1
        updated = bind_saved_run(
            protocol,
            expected_protocol_sha256=protocol["sha256"],
            arm="iteration",
            seed=3,
            admission=admission,
            result=result,
        )
        self.assertEqual(updated["version"], VERSION_V2)
        result["iteration_policy_config"]["repeat_matching"] = 0
        with self.assertRaises(ValueError):
            bind_saved_run(
                protocol,
                expected_protocol_sha256=protocol["sha256"],
                arm="iteration",
                seed=3,
                admission=admission,
                result=result,
            )

    def test_external_overhead_is_bound_separate_and_never_assumed_zero(self):
        admission = self.admission()
        protocol = self.protocol(admission)
        result = deepcopy(admission)
        result["status"] = "ended"
        run = bind_saved_run(
            protocol,
            expected_protocol_sha256=protocol["sha256"],
            arm="paired_control",
            seed=3,
            admission=admission,
            result=result,
        )
        kwargs = {"packet_sha256": "a" * 64, "review_sha256": "b" * 64}
        absent = account_experiment_usage(
            result,
            run,
            packet_sha256=kwargs["packet_sha256"],
            review_sha256=kwargs["review_sha256"],
        )
        self.assertIsNone(absent["recorded_treatment_tokens"])
        self.assertIsNone(absent["recorded_independent_reviewer_tokens"])
        receipt = {"id": "receipt-1", "usage": {"input_tokens": 12, "output_tokens": 4}}
        synthesis = {
            "call_id": "synthesis-1",
            "purpose": "synthesis",
            "status": "settled",
            "input_tokens": 12,
            "output_tokens": 4,
            "cost_bound_usd": 0.001,
            "receipt": receipt,
            "receipt_sha256": rq.freeze(receipt),
        }
        recorded: dict[str, Any] = {
            "version": OVERHEAD_VERSION,
            "run_sha256": run["sha256"],
            **kwargs,
            "categories": {
                "retrieval": {"inventory_status": "unknown", "calls": []},
                "tool": {"inventory_status": "complete", "calls": []},
                "synthesis": {"inventory_status": "complete", "calls": [synthesis]},
                "independent_review": {
                    "inventory_status": "complete",
                    "calls": [
                        {
                            "call_id": "review-1",
                            "purpose": "independent_review",
                            "status": "unknown",
                            "input_token_bound": 90,
                            "output_token_reservation": 40,
                            "cost_bound_usd": 0.03,
                        }
                    ],
                },
            },
        }

        def account(inventory):
            return account_experiment_usage(
                result,
                run,
                packet_sha256=kwargs["packet_sha256"],
                review_sha256=kwargs["review_sha256"],
                recorded=inventory,
                expected_sha256=rq.freeze(inventory),
            )

        accounted = account(recorded)
        self.assertEqual(accounted["treatment_known_and_held"]["known_input_tokens"], 12)
        self.assertEqual(accounted["treatment_known_and_held"]["known_output_tokens"], 4)
        self.assertEqual(accounted["treatment_known_and_held"]["held_input_tokens"], 0)
        reviewer = accounted["external_by_purpose"]["independent_review"]
        self.assertEqual(reviewer["held_input_tokens"], 90)
        self.assertEqual(reviewer["held_cost_usd"], 0.03)
        self.assertIsNone(accounted["recorded_independent_reviewer_tokens"])
        self.assertFalse(accounted["total_experiment_usage_complete"])
        self.assertFalse(accounted["combined_pre_dispatch_cap_verified"])
        for mutation in (
            "duplicate",
            "purpose",
            "receipt",
            "binding",
            "provider_identity",
            "understated_cost",
        ):
            changed = deepcopy(recorded)
            row = changed["categories"]["synthesis"]["calls"][0]
            if mutation == "duplicate":
                changed["categories"]["synthesis"]["calls"].append(deepcopy(row))
            elif mutation == "purpose":
                row["purpose"] = "retrieval"
            elif mutation == "receipt":
                row["receipt"]["usage"]["input_tokens"] = 13
            elif mutation == "provider_identity":
                second = deepcopy(row)
                second["call_id"] = "synthesis-2"
                second["receipt"]["other"] = "different payload"
                second["receipt_sha256"] = rq.freeze(second["receipt"])
                changed["categories"]["synthesis"]["calls"].append(second)
            elif mutation == "understated_cost":
                row["cost_bound_usd"] = 0
            else:
                changed["review_sha256"] = "0" * 64
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                account(changed)
        with self.assertRaises(ValueError):
            account_experiment_usage(
                result,
                run,
                packet_sha256=kwargs["packet_sha256"],
                review_sha256=kwargs["review_sha256"],
                recorded=recorded,
                expected_sha256="0" * 64,
            )
        changed = deepcopy(recorded)
        changed["categories"]["synthesis"]["calls"][0]["cost_bound_usd"] = 6.0
        self.assertTrue(account(changed)["treatment_budget_exceeded"])
        # Hold both liability bounds and enforce the per-call output ceiling.
        for status in ("reserved", "unknown"):
            for output_bound in (4000, 4001):
                changed = deepcopy(recorded)
                changed["categories"]["synthesis"]["calls"] = [
                    {
                        "call_id": "held-synthesis",
                        "purpose": "synthesis",
                        "status": status,
                        "input_token_bound": 90,
                        "output_token_reservation": output_bound,
                        "cost_bound_usd": 0.05,
                    }
                ]
                with self.subTest(status=status, output_bound=output_bound):
                    held = account(changed)
                    self.assertEqual(held["treatment_budget_exceeded"], output_bound > 4000)
                    self.assertEqual(
                        held["treatment_known_and_held"]["held_output_tokens"], output_bound
                    )
                    self.assertEqual(held["treatment_known_and_held"]["held_cost_usd"], 0.05)
        changed = deepcopy(recorded)
        row = changed["categories"]["synthesis"]["calls"][0]
        row.pop("receipt")
        row.pop("receipt_sha256")
        self.assertFalse(
            account(changed)["external_by_purpose"]["synthesis"]["recorded_receipts_complete"]
        )

    def test_external_request_caps_detect_hidden_overreservation(self):
        admission = self.admission()
        protocol = self.protocol(admission)
        result = deepcopy(admission)
        result["status"] = "ended"
        run = bind_saved_run(
            protocol,
            expected_protocol_sha256=protocol["sha256"],
            arm="paired_control",
            seed=3,
            admission=admission,
            result=result,
        )
        receipt = {"id": "synthesis-response", "usage": {"input_tokens": 12, "output_tokens": 4}}
        recorded: dict[str, Any] = {
            "version": OVERHEAD_VERSION_V2,
            "run_sha256": run["sha256"],
            "packet_sha256": "a" * 64,
            "review_sha256": "b" * 64,
            "categories": {
                key: {"inventory_status": "complete", "calls": []}
                for key in ("retrieval", "tool", "synthesis", "independent_review")
            },
        }

        def account(inventory):
            return account_experiment_usage(
                result,
                run,
                packet_sha256="a" * 64,
                review_sha256="b" * 64,
                recorded=inventory,
                expected_sha256=rq.freeze(inventory),
            )

        def request(cap, text="fixture"):
            body = json.dumps({"input": text, "max_output_tokens": cap})
            return {
                "request_body": body,
                "request_body_sha256": hashlib.sha256(body.encode()).hexdigest(),
            }

        row = {
            "call_id": "synthesis-call",
            "purpose": "synthesis",
            "status": "settled",
            "input_tokens": 12,
            "output_tokens": 4,
            "cost_bound_usd": 0.001,
            "receipt": receipt,
            "receipt_sha256": rq.freeze(receipt),
        }
        recorded["categories"]["synthesis"]["calls"] = [row]
        missing = account(recorded)
        self.assertFalse(missing["treatment_budget_exceeded"])
        self.assertFalse(missing["combined_pre_dispatch_cap_verified"])
        self.assertEqual(
            missing["external_by_purpose"]["synthesis"]["recorded_request_caps"]["missing"], 1
        )
        for cap, text, expected_exceeded in (
            (4000, "fixture", False),
            (4001, "fixture", True),
            (3, "fixture", True),
            (4000, "x" * 100_000, True),
        ):
            with self.subTest(cap=cap, length=len(text)):
                row.update(request(cap, text))
                accounted = account(recorded)
                self.assertEqual(accounted["treatment_budget_exceeded"], expected_exceeded)
                caps = accounted["external_by_purpose"]["synthesis"]["recorded_request_caps"]
                self.assertEqual(caps["observed"], [cap])
                self.assertEqual(caps["violations"], int(expected_exceeded))
                self.assertTrue(caps["inventory_complete"])
                self.assertFalse(accounted["combined_pre_dispatch_cap_verified"])
                self.assertNotIn("request_body", json.dumps(accounted))
        for text, expected_exceeded in (("fixture", False), ("x" * 100_000, True)):
            body = json.dumps({"input": text})
            row.update(
                request_body=body,
                request_body_sha256=hashlib.sha256(body.encode()).hexdigest(),
            )
            accounted = account(recorded)
            self.assertEqual(accounted["treatment_budget_exceeded"], expected_exceeded)
            caps = accounted["external_by_purpose"]["synthesis"]["recorded_request_caps"]
            self.assertEqual(caps["missing"], 1)
            self.assertEqual(caps["violations"], int(expected_exceeded))
            self.assertFalse(caps["inventory_complete"])
        for ambiguous in (
            '{"max_output_tokens":4001,"max_output_tokens":4000}',
            '{"max_output_tokens":4000,"input":NaN}',
            '{"max_output_tokens":Infinity}',
            '{"max_output_tokens":4000,"input":-Infinity}',
        ):
            row.update(
                request_body=ambiguous,
                request_body_sha256=hashlib.sha256(ambiguous.encode()).hexdigest(),
            )
            with (
                self.subTest(body=ambiguous),
                self.assertRaisesRegex(ValueError, "ambiguous external request body"),
            ):
                account(recorded)
        row.update(request(4000))
        row["request_body_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "Changed external request"):
            account(recorded)
        row.update(request(4001))
        historical = deepcopy(recorded)
        historical["version"] = OVERHEAD_VERSION
        legacy = account(historical)
        self.assertFalse(legacy["treatment_budget_exceeded"])
        self.assertIsNone(legacy["external_by_purpose"]["synthesis"]["recorded_request_caps"])

        # Unknown holds must cover the exact retained request reservation.
        held = {
            "call_id": "held-tool",
            "purpose": "tool",
            "status": "unknown",
            "input_token_bound": 90,
            "output_token_reservation": 40,
            "cost_bound_usd": 0.05,
            **request(40),
        }
        recorded["categories"]["synthesis"]["calls"] = []
        recorded["categories"]["tool"]["calls"] = [held]
        self.assertTrue(account(recorded)["treatment_budget_exceeded"])
        self.assertEqual(account(recorded)["treatment_known_and_held"]["held_input_tokens"], 90)
        body = json.dumps({"input": "fixture"})
        held.update(
            request_body=body,
            request_body_sha256=hashlib.sha256(body.encode()).hexdigest(),
        )
        missing_cap = account(recorded)
        self.assertTrue(missing_cap["treatment_budget_exceeded"])
        caps = missing_cap["external_by_purpose"]["tool"]["recorded_request_caps"]
        self.assertEqual(caps["missing"], 1)
        self.assertEqual(caps["violations"], 1)
        self.assertEqual(missing_cap["treatment_known_and_held"]["held_input_tokens"], 90)

    def test_external_receipt_cannot_reuse_saved_response_identity(self):
        admission = self.admission()
        protocol = freeze_protocol(
            admission,
            case_sha256="d" * 64,
            starting_state_sha256="e" * 64,
            access_sha256="f" * 64,
            arms=["paired_control", "iteration"],
            seeds=[3, 4],
            reviewer_seed=5,
        )
        result = deepcopy(admission)
        ledger = result["hard_budget_ledger"]
        reserve_before_dispatch(ledger, call_id="role-call", request_body=b"request")
        settle_after_response(ledger, call_id="role-call", input_tokens=12, output_tokens=4)
        result.update(status="ended", calls_used=1)
        result["steps"] = [
            {
                "id": "role-call",
                "role": "investigator",
                "status": "completed",
                "token_usage_status": "reported",
                "token_usage": {"input_tokens": 12, "output_tokens": 4},
                "provider_response_id": "saved-provider-response",
                "output": {"claim": "fixture"},
            }
        ]
        run = bind_saved_run(
            protocol,
            expected_protocol_sha256=protocol["sha256"],
            arm="paired_control",
            seed=3,
            admission=admission,
            result=result,
        )
        receipt = {
            "id": "saved-provider-response",
            "usage": {"input_tokens": 12, "output_tokens": 4},
        }
        recorded: dict[str, Any] = {
            "version": OVERHEAD_VERSION,
            "run_sha256": run["sha256"],
            "packet_sha256": "a" * 64,
            "review_sha256": "b" * 64,
            "categories": {
                key: {"inventory_status": "unknown", "calls": []}
                for key in ("retrieval", "tool", "synthesis", "independent_review")
            },
        }
        recorded["categories"]["synthesis"] = {
            "inventory_status": "complete",
            "calls": [
                {
                    "call_id": "new-external-call",
                    "purpose": "synthesis",
                    "status": "settled",
                    "input_tokens": 12,
                    "output_tokens": 4,
                    "cost_bound_usd": 0.001,
                    "receipt": receipt,
                    "receipt_sha256": rq.freeze(receipt),
                }
            ],
        }
        with self.assertRaisesRegex(ValueError, "Duplicate provider receipt"):
            account_experiment_usage(
                result,
                run,
                packet_sha256="a" * 64,
                review_sha256="b" * 64,
                recorded=recorded,
                expected_sha256=rq.freeze(recorded),
            )

        # Across distinct trial slots, the same receipt cannot be assigned
        # to a new external call in another arm's private overhead.
        def reviewed(saved_admission, saved_result, seed):
            envelope = make_packet(
                protocol,
                expected_protocol_sha256=protocol["sha256"],
                arm="paired_control",
                seed=seed,
                admission=saved_admission,
                result=saved_result,
            )
            packet_digest = envelope["private_binding"]["packet_sha256"]
            review = bind_review(
                envelope,
                [],
                reviewer_packet_sha256=packet_digest,
                reviewer_id="fixture-reviewer",
                protocol=protocol,
                expected_protocol_sha256=protocol["sha256"],
                admission=saved_admission,
                result=saved_result,
            )
            trial = {
                "envelope": envelope,
                "admission": saved_admission,
                "result": saved_result,
                "reviewer_id": "fixture-reviewer",
                "reviewer_packet_sha256": packet_digest,
                "assessments": [],
            }
            return trial, review

        first, _ = reviewed(admission, result, 3)
        other_admission = deepcopy(admission)
        other_admission["id"] = "other-run"
        other = deepcopy(other_admission)
        other["status"] = "ended"
        second, second_review = reviewed(other_admission, other, 4)
        foreign = deepcopy(recorded)
        foreign["run_sha256"] = second["envelope"]["private_binding"]["run"]["sha256"]
        foreign["packet_sha256"] = second["reviewer_packet_sha256"]
        foreign["review_sha256"] = second_review["sha256"]
        second["recorded_overhead"] = foreign
        second["expected_overhead_sha256"] = rq.freeze(foreign)
        with self.assertRaisesRegex(ValueError, "reused across trials"):
            compare_runs(protocol, protocol["sha256"], [second, first])

        # Independently bound run, distinct provider response and trial slot,
        # but the same saved call ID. Receipt identity alone is insufficient.
        duplicate = deepcopy(result)
        duplicate["id"] = other_admission["id"]
        duplicate["steps"][0]["provider_response_id"] = "different-response"
        duplicate["steps"][0]["output"] = {"claim": "different fixture"}
        duplicate_trial, _ = reviewed(other_admission, duplicate, 4)
        with self.assertRaisesRegex(ValueError, "Saved session call ID reused"):
            compare_runs(protocol, protocol["sha256"], [first, duplicate_trial])

    def test_persistent_fixture_journal_retains_cross_session_history_and_unknown(self):
        admission = self.admission()
        protocol = self.protocol(admission)
        starting = scientific_starting_input(admission)
        plan = freeze_comparator(
            protocol,
            protocol["sha256"],
            admission,
            kind="persistent_single_role",
            sample_count=4,
            starting_input=starting,
            session_turns=[2, 2],
            seed=3,
        )
        with TemporaryDirectory() as directory:
            journal = Path(directory) / "persistent"
            foreign = Path(directory) / "other"
            calls: list[dict[str, Any]] = []

            def fixture(raw: bytes) -> dict[str, Any]:
                body = json.loads(raw)
                calls.append(body)
                reserved = journal / f"{len(calls):04d}-reservation.json"
                saved = json.loads(reserved.read_text())
                self.assertEqual(saved["request_body"].encode(), raw)
                self.assertEqual(saved["request_sha256"], hashlib.sha256(raw).hexdigest())
                self.assertEqual(saved["ledger"]["calls"][-1]["status"], "reserved")
                self.assertEqual(reserved.stat().st_mode & 0o777, 0o600)
                return {
                    "id": f"fixture-response-{len(calls)}",
                    "model": plan["model"],
                    "status": "completed",
                    "usage": {"input_tokens": 12, "output_tokens": 4},
                    "output": f"prior result {len(calls)}",
                }

            def advance(transport=None):
                return advance_persistent_fixture(
                    plan, plan["sha256"], starting, journal, transport
                )

            report = advance()
            self.assertEqual(report["turns_retained"], 0)
            for _ in range(3):
                report = advance(fixture)
            self.assertEqual([row["session"] for row in calls], [1, 1, 2])
            self.assertEqual(
                [row["output"] for row in calls[2]["history"]],
                ["prior result 1", "prior result 2"],
            )
            self.assertEqual(report["accepted_turns"], 3)
            self.assertEqual(report["bounds"]["input_tokens_used_or_reserved"], 36)
            self.assertEqual(report["bounds"]["calls_including_unknown"], 3)
            separate = advance_persistent_fixture(plan, plan["sha256"], starting, foreign)
            self.assertEqual(separate["turns_retained"], 0)
            self.assertEqual(separate["accepted_turns"], 0)

            class InterruptedError(BaseException):
                pass

            def interrupt(_raw: bytes) -> dict[str, Any]:
                raise InterruptedError

            with self.assertRaises(InterruptedError):
                advance(interrupt)
            self.assertTrue((journal / "0004-reservation.json").exists())
            self.assertFalse((journal / "0004-result.json").exists())
            recovered = advance(fixture)
            self.assertEqual(recovered["stop_reason"], "unknown_usage_or_transport")
            self.assertEqual(recovered["turns_retained"], 4)
            self.assertEqual(recovered["accepted_turns"], 3)
            self.assertEqual(len(calls), 3)
            self.assertGreater(recovered["bounds"]["input_tokens_used_or_reserved"], 36)
            self.assertEqual(advance(fixture), recovered)
            self.assertEqual(len(calls), 3)
            with self.assertRaises(ValueError):
                advance_persistent_fixture(plan, "0" * 64, starting, journal, fixture)
            result_file = journal / "0001-result.json"
            altered = json.loads(result_file.read_text())
            altered["response"]["output"] = "changed"
            result_file.write_text(json.dumps(altered))
            with self.assertRaises(ValueError):
                advance(fixture)

    def test_persistent_fixture_refuses_frozen_aggregate_cap_before_transport(self):
        admission = self.admission()
        admission["maximum_input_tokens_per_session"] = 1
        admission["hard_budget_ledger"]["input_token_limit"] = 1
        protocol = self.protocol(admission)
        starting = scientific_starting_input(admission)
        plan = freeze_comparator(
            protocol,
            protocol["sha256"],
            admission,
            kind="persistent_single_role",
            sample_count=2,
            starting_input=starting,
            session_turns=[1, 1],
            seed=3,
        )
        calls = []

        def forbidden(raw):
            calls.append(raw)
            return {}

        with TemporaryDirectory() as directory:
            report = advance_persistent_fixture(
                plan, plan["sha256"], starting, Path(directory) / "capped", forbidden
            )
            self.assertEqual(report["stop_reason"], "budget_cap")
            self.assertEqual(report["turns_retained"], 0)
            self.assertEqual(calls, [])

    def test_single_role_adapter_shared_budget_across_caller_saved_turns(self):
        # Actual T146 transport boundary. The caller persists the transcript and
        # ledger here; this fixture is not a production longitudinal adapter.
        admission = self.admission()
        frozen = self.protocol(admission)
        plan = freeze_comparator(
            frozen,
            frozen["sha256"],
            admission,
            kind="independent_sampling",
            sample_count=2,
            starting_input=scientific_starting_input(admission),
        )
        budget = {key: value for key, value in plan["hard_budget"].items() if key != "version"}
        state: dict[str, Any] = {"ledger": new_ledger(**budget), "history": []}
        independent = new_ledger(**budget)
        with TemporaryDirectory() as directory:
            checkpoint = Path(directory) / "baseline.json"

            def transport(raw):
                wire = json.loads(raw)
                self.assertEqual(wire["history"], state["history"])
                self.assertEqual(wire["model"], admission["model"])
                self.assertEqual(wire["effort"], admission["reasoning_effort"])
                self.assertEqual(wire["input"], scientific_starting_input(admission))
                self.assertEqual(
                    wire["max_output_tokens"], state["ledger"]["output_tokens_per_call"]
                )
                self.assertEqual(state["ledger"]["calls"][-1]["status"], "reserved")
                self.assertEqual(state["ledger"]["calls"][-1]["request_body_bytes"], len(raw))
                return {"usage": {"input_tokens": 12, "output_tokens": 4}, "answer": "partial"}

            for index in range(2):
                body = json.dumps(
                    {
                        "history": state["history"],
                        "input": scientific_starting_input(admission),
                        "model": admission["model"],
                        "effort": admission["reasoning_effort"],
                        "max_output_tokens": state["ledger"]["output_tokens_per_call"],
                    }
                ).encode()
                response = dispatch_turn(state["ledger"], f"baseline-{index}", body, transport)
                state["history"].append(response["answer"])
                checkpoint.write_text(json.dumps(state))
                state = json.loads(checkpoint.read_text())
            self.assertEqual(state["history"], ["partial", "partial"])
            self.assertEqual(len(state["ledger"]["calls"]), 2)
            self.assertEqual(independent["calls"], [])

            def unavailable(_body):
                raise TimeoutError("uncertain")

            with self.assertRaises(TimeoutError):
                dispatch_turn(state["ledger"], "uncertain", b"next", unavailable)
            checkpoint.write_text(json.dumps(state))
            recovered = json.loads(checkpoint.read_text())
            with self.assertRaises(BudgetExceeded):
                dispatch_turn(recovered["ledger"], "no-retry", b"next", transport)
            self.assertEqual(recovered["ledger"]["calls"][-1]["status"], "unknown")
            self.assertEqual(len(recovered["ledger"]["calls"]), 3)

    def test_exact_saved_run_and_unknown_liability(self):
        admission = self.admission()
        protocol = self.protocol(admission)
        result = deepcopy(admission)
        ledger = result["hard_budget_ledger"]
        reserve_before_dispatch(ledger, call_id="role", request_body=b"role")
        settle_after_response(ledger, call_id="role", input_tokens=12, output_tokens=4)
        reserve_before_dispatch(ledger, call_id="auxiliary", request_body=b"curation")
        mark_unknown(ledger, call_id="auxiliary")
        result.update(status="failed", calls_used=1)
        bound = bind_saved_run(
            protocol,
            expected_protocol_sha256=protocol["sha256"],
            arm="paired_control",
            seed=3,
            admission=admission,
            result=result,
        )
        usage = bound["usage"]
        self.assertEqual(usage["attempts"], 2)
        self.assertEqual(usage["known_input_tokens"], 12)
        self.assertEqual(usage["known_output_tokens"], 4)
        self.assertIsNone(usage["reported_total_tokens"])
        self.assertIsNone(usage["accounted_equivalent_cost_usd"])
        self.assertGreater(usage["held_cost_usd"], 0)
        self.assertFalse(bound["confirmatory_eligible"])
        for key, value in (
            ("model", "different"),
            ("problem", "changed"),
            ("strategy_ids", ["other"]),
            ("research_method_sources", {"sources": ["changed"]}),
            ("duration_limit_minutes", 61),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                bind_saved_run(
                    protocol,
                    expected_protocol_sha256=protocol["sha256"],
                    arm="paired_control",
                    seed=3,
                    admission=admission,
                    result={**result, key: value},
                )
        with self.assertRaises(ValueError):
            self.protocol(result)
        with self.assertRaises(ValueError):
            bind_saved_run(
                protocol,
                expected_protocol_sha256="0" * 64,
                arm="paired_control",
                seed=3,
                admission=admission,
                result=result,
            )

    def test_blind_review_binding_and_missing_trials(self):
        admission = self.admission()
        protocol = self.protocol(admission)
        result = deepcopy(admission)
        ledger = result["hard_budget_ledger"]
        reserve_before_dispatch(ledger, call_id="role", request_body=b"role")
        settle_after_response(ledger, call_id="role", input_tokens=12, output_tokens=4)
        result.update(status="ended", calls_used=1)
        result["steps"] = [
            {
                "id": "role",
                "role": "investigator",
                "status": "completed",
                "token_usage_status": "reported",
                "token_usage": {"input_tokens": 12, "output_tokens": 4},
                "output": {"claim": "A finite counterexample", "model": "private"},
            }
        ]
        result["artifacts"] = [
            {"id": "finding", "claim": "A finite counterexample", "supervisor": "private"}
        ]
        envelope = make_packet(
            protocol,
            expected_protocol_sha256=protocol["sha256"],
            arm="paired_control",
            seed=3,
            admission=admission,
            result=result,
        )
        packet = envelope["packet"]
        self.assertNotIn("private", str(packet))
        self.assertNotIn("paired_control", str(packet))
        self.assertEqual(ordered_packets([envelope]), [packet])
        digest = envelope["private_binding"]["packet_sha256"]
        assessments = [
            {
                "reviewer_id": "reviewer",
                "reviewer_kind": "human",
                "finding_id": "finding",
                "kind": "correction",
                "rigor": "supported",
                "importance": "material",
                "alignment": "objective",
                "rationale": "Counterexample satisfies the finite assumptions.",
                "evidence_ids": ["role"],
                "reviewed_packet_sha256": digest,
            }
        ]
        kwargs = {
            "reviewer_packet_sha256": digest,
            "reviewer_id": "reviewer",
            "protocol": protocol,
            "expected_protocol_sha256": protocol["sha256"],
            "admission": admission,
            "result": result,
        }
        evaluation = bind_review(envelope, assessments, **kwargs)["evaluation"]
        self.assertEqual(evaluation["material_supported_objective_contributions"], 1)
        self.assertEqual(evaluation["total_tokens"], 16)
        changed = deepcopy(result)
        changed["artifacts"][0]["claim"] = "Altered"
        with self.assertRaises(ValueError):
            bind_review(envelope, assessments, **{**kwargs, "result": changed})
        with self.assertRaises(ValueError):
            bind_review(envelope, assessments, **{**kwargs, "reviewer_id": "other"})
        trial = {
            "envelope": envelope,
            "assessments": assessments,
            **{
                key: kwargs[key]
                for key in ("reviewer_packet_sha256", "reviewer_id", "admission", "result")
            },
        }
        report = compare_runs(protocol, protocol["sha256"], [trial])
        self.assertEqual({row["status"] for row in report["runs"]}, {"ended", "missing"})
        self.assertFalse(report["confirmatory_eligible"])
        self.assertTrue(all(row["available_pairs"] == 0 for row in report["comparisons"]))
        with self.assertRaises(ValueError):
            compare_runs(protocol, protocol["sha256"], [trial, trial])
        # A lost attempt inventory cannot be treated as complete metering.
        lost = deepcopy(result)
        lost["steps"] = []
        rebound = bind_saved_run(
            protocol,
            expected_protocol_sha256=protocol["sha256"],
            arm="paired_control",
            seed=3,
            admission=admission,
            result=lost,
        )
        self.assertIsNone(rebound["usage"]["reported_total_tokens"])
        self.assertFalse(rebound["usage"]["attempt_inventory_complete"])
        absent_receipt = deepcopy(result)
        absent_receipt["steps"][0].pop("token_usage_status")
        unverified = bind_saved_run(
            protocol,
            expected_protocol_sha256=protocol["sha256"],
            arm="paired_control",
            seed=3,
            admission=admission,
            result=absent_receipt,
        )
        self.assertIsNone(unverified["usage"]["reported_total_tokens"])
        wrong_purpose = deepcopy(result)
        wrong_purpose["hard_budget_ledger"]["calls"][0]["purpose"] = "obligation_curation"
        purpose_bound = bind_saved_run(
            protocol,
            expected_protocol_sha256=protocol["sha256"],
            arm="paired_control",
            seed=3,
            admission=admission,
            result=wrong_purpose,
        )
        self.assertIsNone(purpose_bound["usage"]["reported_total_tokens"])
        for key in ("pending_skeptic", "pending_iteration_proposal"):
            stale = deepcopy(admission)
            stale["strategy_runs"][0][key] = {"uncommitted": True}
            with self.assertRaises(ValueError):
                self.protocol(stale)
        changed_admission = deepcopy(admission)
        changed_admission["strategy_runs"][0]["current_question"] = "Different starting question"
        with self.assertRaises(ValueError):
            bind_saved_run(
                protocol,
                expected_protocol_sha256=protocol["sha256"],
                arm="paired_control",
                seed=3,
                admission=changed_admission,
                result=result,
            )

    def test_scientific_certificate_requires_independent_review_and_counts_once(self):
        case = next(row for row in oracles.public_cases() if row["id"] == "onp-analog")
        admission = self.admission()
        admission["problem"] = case["objective"]
        protocol = freeze_protocol(
            admission,
            case_sha256=case["sha256"],
            starting_state_sha256="e" * 64,
            access_sha256="f" * 64,
            arms=["paired_control", "iteration"],
            seeds=[3],
            reviewer_seed=5,
        )
        claim = oracles.CERTIFICATE_PREFIX + json.dumps(
            {"case_sha256": case["sha256"], "witness": {"reachable_cut": [0, 1, 2, 3, 4]}}
        )
        result = deepcopy(admission)
        result.update(status="ended", calls_used=4, updated_at="2026-01-01T00:00:03+00:00")
        for cycle in (1, 2):
            i, s = f"i{cycle}", f"s{cycle}"
            investigator = {"claim": claim}
            skeptic = {"response": "The cut is closed under the finite relation."}
            result["artifacts"].append(
                {
                    "id": f"f{cycle}",
                    "session_id": result["id"],
                    "project_id": result["project_id"],
                    "strategy_id": "s",
                    "strategy_cycle": cycle,
                    "sequence": cycle,
                    "created_at": f"2026-01-01T00:00:0{cycle}+00:00",
                    "claim_or_question": claim,
                    "investigator_output": investigator,
                    "skeptic_output": skeptic,
                    "iteration_checkpoint": {
                        "contract_version": CONTRACT_VERSION,
                        "investigator_step_id": i,
                        "skeptic_step_id": s,
                    },
                }
            )
            for identifier, role, output in (
                (i, "investigator", investigator),
                (s, "skeptic", skeptic),
            ):
                result["steps"].append(
                    {
                        "id": identifier,
                        "role": role,
                        "strategy_id": "s",
                        "cycle": cycle,
                        "status": "completed",
                        "token_usage_status": "reported",
                        "token_usage": {"input_tokens": 12, "output_tokens": 4},
                        "output": deepcopy(output),
                    }
                )
                ledger = result["hard_budget_ledger"]
                reserve_before_dispatch(ledger, call_id=identifier, request_body=b"role")
                settle_after_response(ledger, call_id=identifier, input_tokens=12, output_tokens=4)

        def reviewed_trial(saved, *, importance="material"):
            envelope = make_packet(
                protocol,
                expected_protocol_sha256=protocol["sha256"],
                arm="paired_control",
                seed=3,
                admission=admission,
                result=saved,
            )
            digest = envelope["private_binding"]["packet_sha256"]
            return {
                "envelope": envelope,
                "admission": admission,
                "result": saved,
                "reviewer_id": "reviewer",
                "reviewer_packet_sha256": digest,
                "assessments": [
                    {
                        "reviewer_id": "reviewer",
                        "reviewer_kind": "human",
                        "finding_id": f"f{cycle}",
                        "kind": "correction",
                        "rigor": "supported",
                        "importance": importance,
                        "alignment": "objective",
                        "rationale": "A material finite negative result.",
                        "evidence_ids": [f"i{cycle}", f"s{cycle}"],
                        "reviewed_packet_sha256": digest,
                    }
                    for cycle in (1, 2)
                ],
            }

        trial = reviewed_trial(result)
        report = compare_runs(protocol, protocol["sha256"], [trial], case=case)
        row = next(row for row in report["runs"] if row["arm"] == "paired_control")
        self.assertEqual(row["reviewed_contributions"], 2)
        self.assertEqual(row["distinct_verified_advances"], 1)
        self.assertEqual(row["descriptive_session_per_million_tokens"], 1_000_000 / 64)
        self.assertIsNone(row["per_million_tokens"])
        self.assertIsNone(row["comparable_distinct_advances"])
        self.assertFalse(row["comparable_session"])
        self.assertEqual(row["first_verified_material_advance_seconds"], 1.0)
        self.assertFalse(row["total_experiment_usage_complete"])
        self.assertFalse(row["dispatch_output_cap_verified"])
        exceeded = deepcopy(result)
        exceeded["updated_at"] = "2026-01-01T02:00:00+00:00"
        overrun = compare_runs(protocol, protocol["sha256"], [reviewed_trial(exceeded)], case=case)
        overrun_row = next(row for row in overrun["runs"] if row["arm"] == "paired_control")
        self.assertTrue(overrun_row["budget_exceeded"])
        self.assertEqual(overrun_row["distinct_verified_advances"], 1)
        self.assertIsNone(overrun_row["comparable_distinct_advances"])
        self.assertIsNone(overrun_row["per_million_tokens"])
        missing_time = deepcopy(result)
        missing_time.pop("updated_at")
        no_clock = compare_runs(
            protocol, protocol["sha256"], [reviewed_trial(missing_time)], case=case
        )
        clock_row = next(row for row in no_clock["runs"] if row["arm"] == "paired_control")
        self.assertIsNone(clock_row["per_million_tokens"])
        # Bounded synthetic receipt replay: actual compressed wire and ledger
        # sizes agree. Missing or excessive provider ceilings must not compare.
        metered = deepcopy(result)
        metered["hard_budget_ledger"] = deepcopy(admission["hard_budget_ledger"])
        for step in metered["steps"]:
            raw = json.dumps({"input": "{}", "max_output_tokens": 4000}).encode()
            step["provider_input_audit"] = {
                "version": 1,
                "encoding": "zlib+base64-json",
                "kind": "exact_provider_request_body",
                "status": "provider_response_received",
                "request_body_sha256": hashlib.sha256(raw).hexdigest(),
                "request_body_bytes": len(raw),
                "request_body_compressed": base64.b64encode(zlib.compress(raw)).decode(),
            }
            ledger = metered["hard_budget_ledger"]
            reserve_before_dispatch(ledger, call_id=step["id"], request_body=raw)
            settle_after_response(ledger, call_id=step["id"], input_tokens=12, output_tokens=4)
        checked = compare_runs(protocol, protocol["sha256"], [reviewed_trial(metered)], case=case)
        checked_row = next(row for row in checked["runs"] if row["arm"] == "paired_control")
        self.assertTrue(checked_row["comparable_session"])
        self.assertEqual(checked_row["per_million_tokens"], 1_000_000 / 64)
        # Same otherwise eligible saved session and review, with a small
        # synthesis settlement but a retained request above the frozen ceiling.
        external_trial = reviewed_trial(metered)
        review = bind_review(
            external_trial["envelope"],
            external_trial["assessments"],
            reviewer_packet_sha256=external_trial["reviewer_packet_sha256"],
            reviewer_id=external_trial["reviewer_id"],
            protocol=protocol,
            expected_protocol_sha256=protocol["sha256"],
            admission=admission,
            result=metered,
        )
        body = json.dumps({"input": "fixture synthesis", "max_output_tokens": 4001})
        receipt = {"id": "external-synthesis", "usage": {"input_tokens": 12, "output_tokens": 4}}
        overhead = {
            "version": OVERHEAD_VERSION_V2,
            "run_sha256": external_trial["envelope"]["private_binding"]["run"]["sha256"],
            "packet_sha256": external_trial["reviewer_packet_sha256"],
            "review_sha256": review["sha256"],
            "categories": {
                key: {"inventory_status": "unknown", "calls": []}
                for key in ("retrieval", "tool", "synthesis", "independent_review")
            },
        }
        overhead["categories"]["synthesis"] = {
            "inventory_status": "complete",
            "calls": [
                {
                    "call_id": "synthesis",
                    "purpose": "synthesis",
                    "status": "settled",
                    "input_tokens": 12,
                    "output_tokens": 4,
                    "cost_bound_usd": 0.001,
                    "receipt": receipt,
                    "receipt_sha256": rq.freeze(receipt),
                    "request_body": body,
                    "request_body_sha256": hashlib.sha256(body.encode()).hexdigest(),
                }
            ],
        }
        external_trial["recorded_overhead"] = overhead
        external_trial["expected_overhead_sha256"] = rq.freeze(overhead)
        external_report = compare_runs(protocol, protocol["sha256"], [external_trial], case=case)
        external_row = next(
            row for row in external_report["runs"] if row["arm"] == "paired_control"
        )
        self.assertTrue(external_row["experiment_accounting"]["treatment_budget_exceeded"])
        self.assertFalse(external_row["comparable_session"])
        self.assertIsNone(external_row["per_million_tokens"])
        self.assertNotIn("fixture synthesis", json.dumps(external_report))
        corrupted = deepcopy(metered)
        corrupted["steps"][0]["provider_input_audit"]["request_body_sha256"] = "0" * 64
        unchecked = compare_runs(
            protocol, protocol["sha256"], [reviewed_trial(corrupted)], case=case
        )
        unchecked_row = next(row for row in unchecked["runs"] if row["arm"] == "paired_control")
        self.assertFalse(unchecked_row["comparable_session"])
        self.assertIsNone(unchecked_row["per_million_tokens"])
        # Same-length wire cap change, verified envelope but excessive maximum.
        raw = json.dumps({"input": "{}", "max_output_tokens": 4001}).encode()
        excessive = deepcopy(metered)
        audit = excessive["steps"][0]["provider_input_audit"]
        audit["request_body_sha256"] = hashlib.sha256(raw).hexdigest()
        audit["request_body_compressed"] = base64.b64encode(zlib.compress(raw)).decode()
        rejected = compare_runs(
            protocol, protocol["sha256"], [reviewed_trial(excessive)], case=case
        )
        rejected_row = next(row for row in rejected["runs"] if row["arm"] == "paired_control")
        self.assertFalse(rejected_row["comparable_session"])
        self.assertIsNone(rejected_row["per_million_tokens"])
        self.assertEqual(
            rejected_row["wire_diagnostics"]["dispatch_caps_above_reservation"], ["i1"]
        )
        minor = compare_runs(
            protocol, protocol["sha256"], [reviewed_trial(result, importance="minor")], case=case
        )
        row = next(row for row in minor["runs"] if row["arm"] == "paired_control")
        self.assertEqual(row["distinct_verified_advances"], 0)
        # Retract the first certificate, and make the second certificate
        # objectively incorrect. A favorable reviewer cannot restore either.
        withdrawn = deepcopy(result)
        bad = oracles.CERTIFICATE_PREFIX + json.dumps(
            {"case_sha256": case["sha256"], "witness": {"reachable_cut": [0]}}
        )
        last = withdrawn["artifacts"][-1]
        last["claim_or_question"] = bad
        last["investigator_output"]["claim"] = bad
        withdrawn["steps"][-2]["output"]["claim"] = bad
        last["skeptic_output"]["retracted_cross_strategy_source_artifact_ids"] = ["f1"]
        withdrawn["steps"][-1]["output"] = deepcopy(last["skeptic_output"])
        adverse = compare_runs(protocol, protocol["sha256"], [reviewed_trial(withdrawn)], case=case)
        row = next(row for row in adverse["runs"] if row["arm"] == "paired_control")
        self.assertEqual(row["certificate_status_by_finding"], {"f1": "retracted", "f2": "failed"})
        self.assertEqual(row["distinct_verified_advances"], 0)
        with self.assertRaises(ValueError):
            compare_runs(protocol, protocol["sha256"], [trial], case=oracles.public_cases()[1])

    def test_independent_samples_share_input_and_budget_without_new_roles(self):
        admission = self.admission()
        protocol = self.protocol(admission)
        starting = scientific_starting_input(admission)
        plan = freeze_comparator(
            protocol,
            protocol["sha256"],
            admission,
            kind="independent_sampling",
            sample_count=2,
            starting_input=starting,
        )
        with self.assertRaises(ValueError):
            freeze_comparator(
                protocol,
                protocol["sha256"],
                admission,
                kind="independent_sampling",
                sample_count=2,
                starting_input={**starting, "prior_findings": ["Different evidence"]},
            )
        changed_question = deepcopy(admission)
        changed_question["strategy_runs"][0]["current_question"] = "Different initial question"
        with self.assertRaises(ValueError):
            freeze_comparator(
                protocol,
                protocol["sha256"],
                changed_question,
                kind="independent_sampling",
                sample_count=2,
                starting_input=scientific_starting_input(changed_question),
            )
        samples = [
            {
                "receipt_id": f"sample-{index}",
                "input_sha256": plan["input_sha256"],
                "model": admission["model"],
                "effort": admission["reasoning_effort"],
                "input_tokens": 100,
                "output_tokens": 20,
                "output": f"Recorded answer {index}",
            }
            for index in range(2)
        ]
        # Reserve a real input-token upper bound before each recorded sample.
        replay = replay_comparator(plan, plan["sha256"], starting, samples)
        self.assertEqual(len(replay["outputs"]), 2)
        self.assertEqual(replay["accounted_bounds"]["calls_including_unknown"], 2)
        self.assertEqual(replay["accounted_bounds"]["input_tokens_used_or_reserved"], 200)
        self.assertFalse(replay["confirmatory_eligible"])
        for changed in (
            [samples[0], samples[0]],
            [samples[0], {**samples[1], "input_sha256": "0" * 64}],
            [samples[0], {**samples[1], "output_tokens": 4001}],
            samples[:1],
        ):
            with self.assertRaises(ValueError):
                replay_comparator(plan, plan["sha256"], starting, changed)


class BoundedArmRegistryTests(unittest.TestCase):
    def test_registry_consumes_slot_once_and_rejects_drift(self):
        from concurrent.futures import ThreadPoolExecutor
        from datetime import UTC, datetime, timedelta
        from unittest.mock import patch
        from uuid import uuid4

        from sigma.projects import ProjectError
        from sigma.research_method_sources import methodology_digest
        from sigma.rq_bounded_admission import (
            KEY,
            admission_controls_digest,
            claim_arm,
            credential_fingerprint,
            freeze_marker,
            register_arm,
            registered_arm,
            validate_credential,
            validate_execution_record,
            validate_saved_arm,
            validate_wire_reservation,
        )

        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / "arm.sigma"
            path.mkdir()
            sources: dict[str, Any] = {"sources": []}
            sources["sha256"] = methodology_digest(sources)
            settings = {"brainstorm_mode": False, "supervisor_mode": "none"}
            limits = {
                "call_limit": 4,
                "input_token_limit": 100_000,
                "output_tokens_per_call": 256,
                "total_output_token_limit": 512,
                "cost_limit_usd": 1.0,
                "input_price_per_million": 1.0,
                "output_price_per_million": 5.0,
            }
            strategy_id = str(uuid4())
            questions = [{"strategy_id": strategy_id, "question": "Test the bounded claim."}]
            runs = [{"strategy_id": strategy_id, "current_question": questions[0]["question"]}]
            fields = {
                "slot_id": str(uuid4()),
                "project_id": str(uuid4()),
                "project_path": str(path),
                "session_id": str(uuid4()),
                "idempotency_key": str(uuid4()),
                "manifest_digest": "a" * 64,
                "source_digest": sources["sha256"],
                "identity_hash": hashlib.sha256(b"api_key").hexdigest(),
                "guard_state_hash": "c" * 64,
                "controls_digest": admission_controls_digest(
                    {
                        "scheduler_version": 2,
                        "strategy_runs": runs,
                        "matched_arm_initial_questions": questions,
                        "session_settings": settings,
                        "research_method_sources": sources,
                    }
                ),
                "settings_digest": rq.freeze({"settings": settings}),
                "strategy_ids": [strategy_id],
                "model": "gpt-6-luna",
                "reasoning_effort": "low",
                "mode": "api_key",
                "funding_source": "api_key",
                "deadline_at": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
                "limits": limits,
            }
            with patch("sigma.rq_bounded_admission.local_projects_root", return_value=root):
                marker = freeze_marker(fields)
                fingerprint = credential_fingerprint("synthetic-test-credential")
                register_arm(marker, credential_digest=fingerprint)
                self.assertEqual(registered_arm(str(path), fields["project_id"]), marker)
                with self.assertRaises(ProjectError):
                    register_arm(marker, credential_digest=fingerprint)

                def attempt_claim():
                    try:
                        claim_arm(marker)
                    except ProjectError:
                        return False
                    return True

                with ThreadPoolExecutor(max_workers=2) as workers:
                    self.assertEqual(
                        sorted(workers.map(lambda _: attempt_claim(), range(2))), [False, True]
                    )
                # A crash after the claim cannot grant a fresh claim.
                with self.assertRaises(ProjectError):
                    claim_arm(marker)

                record = {
                    **{
                        key: marker[key]
                        for key in (
                            "project_id",
                            "project_path",
                            "idempotency_key",
                            "model",
                            "reasoning_effort",
                            "identity_hash",
                            "mode",
                            "funding_source",
                            "deadline_at",
                            "guard_state_hash",
                            "strategy_ids",
                        )
                    },
                    "id": marker["session_id"],
                    "cloud_sponsored": False,
                    "scheduler_version": 2,
                    "strategy_runs": runs,
                    "matched_arm_initial_questions": questions,
                    "session_settings": settings,
                    "research_method_sources": sources,
                    "hard_budget_ledger": {**limits, "version": 1, "strict_output_cap": True},
                    "call_limit": limits["call_limit"],
                    "output_token_limit": limits["output_tokens_per_call"],
                    "maximum_input_tokens_per_session": limits["input_token_limit"],
                    "maximum_estimated_cost_usd": limits["cost_limit_usd"],
                    KEY: marker,
                }
                self.assertEqual(validate_saved_arm(record, str(path)), marker)
                wire = b"{}"
                call_id = str(uuid4())
                row = {
                    "call_id": call_id,
                    "status": "reserved",
                    "purpose": "role",
                    "request_body_bytes": len(wire),
                    "request_body_sha256": hashlib.sha256(wire).hexdigest(),
                    "output_token_reservation": 256,
                }
                record["hard_budget_ledger"]["calls"] = [row]
                validate_wire_reservation(record, call_id, wire, 256)
                for key, value in (
                    ("purpose", "supervisor"),
                    ("request_body_bytes", 3),
                    ("status", "unknown"),
                    ("output_token_reservation", 255),
                    ("request_body_sha256", "0" * 64),
                ):
                    with self.subTest(reservation_field=key), self.assertRaises(ProjectError):
                        record["hard_budget_ledger"]["calls"] = [{**row, key: value}]
                        validate_wire_reservation(record, call_id, wire, 256)
                record["hard_budget_ledger"]["calls"] = [row]
                validate_credential(marker, "synthetic-test-credential", "api_key")
                with self.assertRaises(ProjectError):
                    validate_credential(marker, "different-credential", "api_key")
                without_marker = {key: value for key, value in record.items() if key != KEY}
                with self.assertRaises(ProjectError):
                    validate_execution_record(without_marker, str(path))
                with self.assertRaises(ProjectError):
                    validate_execution_record(
                        {**without_marker, "project_id": str(uuid4())},
                        str(root / "relocated.sigma"),
                    )
                altered = deepcopy(record)
                altered["status"] = "paused"
                altered["strategy_runs"][0]["current_question"] = "Unauthorized question"
                with self.assertRaises(ProjectError):
                    validate_saved_arm(altered, str(path))
                for field, replacement in (
                    ("model", "different"),
                    ("matched_arm_initial_questions", []),
                    ("deadline_at", "2027-01-01T00:00:00+00:00"),
                    ("call_limit", 100),
                    (KEY, None),
                ):
                    with self.subTest(field=field), self.assertRaises(ProjectError):
                        validate_saved_arm({**record, field: replacement}, str(path))
                with self.assertRaises(ProjectError):
                    validate_saved_arm(record, str(root / "copied.sigma"))
                with self.assertRaises(ProjectError):
                    registered_arm(str(path), str(uuid4()))


class BoundedProductionPreviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_preview_preregister_and_ordinary_admission_denial(self):
        import os
        from datetime import UTC, datetime, timedelta
        from unittest.mock import patch
        from uuid import uuid4

        from provider_replay import deny_network
        from research_sessions_part1 import setup

        from sigma import global_research_settings, project_types, research_reference_content
        from sigma import research_sessions as sessions
        from sigma import rq_bounded_admission as bounded
        from sigma.projects import ProjectError

        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            path = root / "preview.sigma"
            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_PROJECTS_ROOT": str(root),
                        "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
                        "SIGMA_OBLIGATION_ATTENTION": "legacy-v1",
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
                view, strategy, _, config = await setup(path)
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
                session_id, idempotency_key, slot_id = (str(uuid4()) for _ in range(3))
                settings = {"turn_limit": 1, "supervisor_mode": "none"}
                deadline = (datetime.now(UTC) + timedelta(minutes=5)).isoformat()
                with (
                    patch.object(sessions, "auth_context", side_effect=AssertionError("auth")),
                    patch.object(
                        sessions, "configuration", side_effect=AssertionError("discovery")
                    ),
                    patch.object(sessions, "_worker", side_effect=AssertionError("worker")),
                    patch.object(sessions, "_save", side_effect=AssertionError("session write")),
                    patch.object(
                        research_reference_content,
                        "_read_remote",
                        side_effect=AssertionError("reference fetch"),
                    ),
                ):
                    preview = await sessions.preview_bounded_arm(
                        str(path),
                        strategy.id,
                        idempotency_key,
                        view.project.id,
                        session_id=session_id,
                        model=config["model"],
                        reasoning_effort=config["reasoning_effort"],
                        deadline_at=deadline,
                        session_settings=settings,
                        total_output_token_limit=8000,
                    )
                    self.assertEqual(preview["id"], session_id)
                    self.assertEqual(preview["status"], "queued")
                    self.assertEqual(preview["research_method_sources"]["sources"], [])
                    self.assertEqual(preview["hard_budget_ledger"]["calls"], [])
                    self.assertIs(preview["hard_budget_ledger"]["strict_output_cap"], True)
                    self.assertEqual(
                        preview["hard_budget_ledger"]["total_output_token_limit"], 8000
                    )
                    self.assertNotIn(bounded.KEY, preview)
                    self.assertEqual(sessions._all(str(path)), [])
                    marker = bounded.marker_from_preview(
                        preview, slot_id=slot_id, manifest_digest="a" * 64
                    )
                    bounded.register_arm(
                        marker, credential_digest=bounded.credential_fingerprint("fixture-only")
                    )
                    changed = deepcopy(preview)
                    changed["strategy_runs"][0]["current_question"] = "Different question"
                    with self.assertRaises(ProjectError):
                        bounded.validate_record(marker, changed, str(path))
                    with self.assertRaises(ProjectError):
                        await sessions.start_session(
                            str(path),
                            strategy.id,
                            idempotency_key,
                            view.project.id,
                            "api_key",
                            session_settings=settings,
                        )
                    with (
                        patch.dict(os.environ, {"SIGMA_RQ_BOUNDED_ARMS_ENABLED": "0"}),
                        self.assertRaisesRegex(ProjectError, "activation is not enabled"),
                    ):
                        await sessions.start_session(
                            str(path),
                            strategy.id,
                            idempotency_key,
                            view.project.id,
                            "api_key",
                            session_settings=settings,
                            matched_arm_slot=slot_id,
                        )
                    entry = root / ".rq-bounded-arms" / f"{slot_id}.json"
                    self.assertIs(json.loads(entry.read_text())["claimed"], False)
                    self.assertEqual(sessions._all(str(path)), [])


def load_tests(loader, tests, pattern):
    """Preserve the mandatory suite and add bounded-arm and campaign fixtures."""
    import test_rq_bounded_arm_integration
    import test_rq_campaign_budget
    import test_rq_campaign_external_output
    import test_rq_general_case_protocol
    import test_rq_historical_input
    import test_rq_historical_restore
    import test_rq_live_calibration
    import test_rq_live_integration
    import test_rq_local_empirical
    import test_rq_public_pilot_registry
    import test_rq_supervisor_fault_integration

    tests.addTests(loader.loadTestsFromModule(test_rq_public_pilot_registry))
    tests.addTests(loader.loadTestsFromModule(test_rq_bounded_arm_integration))
    tests.addTests(loader.loadTestsFromModule(test_rq_campaign_budget))
    tests.addTests(loader.loadTestsFromModule(test_rq_general_case_protocol))
    tests.addTests(loader.loadTestsFromModule(test_rq_historical_input))
    tests.addTests(loader.loadTestsFromModule(test_rq_historical_restore))
    tests.addTests(loader.loadTestsFromModule(test_rq_live_calibration))
    tests.addTests(loader.loadTestsFromModule(test_rq_live_integration))
    tests.addTests(loader.loadTestsFromModule(test_rq_local_empirical))
    tests.addTests(loader.loadTestsFromModule(test_rq_campaign_external_output))
    tests.addTests(loader.loadTestsFromModule(test_rq_supervisor_fault_integration))
    return tests


if __name__ == "__main__":
    from sys import argv, modules

    if len(argv) == 1 or not argv[1].startswith("--ci-"):
        unittest.main()
    else:
        from ci_serial_cases import architecture_main

        raise SystemExit(architecture_main(modules[__name__], argv[1:]))
