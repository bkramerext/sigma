"""Offline architecture profile validation; no provider or environment mutation."""

import base64
import hashlib
import json
import unittest
import zlib
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from sigma import rq_benchmarks as rq
from sigma import rq_case_oracles as oracles
from sigma.research_budget import (
    mark_unknown,
    new_ledger,
    reserve_before_dispatch,
    settle_after_response,
)
from sigma.research_iteration import CONTRACT_VERSION
from sigma.rq_architecture_profiles import Profile, freeze_arm, profiles, validate_matched
from sigma.rq_benchmarks import RUBRIC_VERSION
from sigma.rq_matched_comparator import (
    freeze_comparator,
    replay_comparator,
    scientific_starting_input,
)
from sigma.rq_matched_review import bind_review, compare_runs, make_packet, ordered_packets
from sigma.rq_matched_runs import VERSION, VERSION_V2, bind_saved_run, freeze_protocol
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
            self.assertEqual(configuration["iteration_repeat_matching"], 1)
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
        self.assertNotIn("iteration_repeat_matching", legacy)
        protocol = self.protocol(admission)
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


if __name__ == "__main__":
    unittest.main()
