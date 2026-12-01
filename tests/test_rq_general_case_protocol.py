"""Offline contract tests; synthetic declarations never establish actual custody."""

from __future__ import annotations

import hashlib
import json
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from sigma import rq_benchmarks as rq
from sigma import rq_campaign_budget as campaign
from sigma.research_budget import (
    BudgetExceeded,
    new_ledger,
    reserve_before_dispatch,
    settle_after_response,
)
from sigma.rq_case_adjudication import freeze_case
from sigma.rq_general_case_protocol import (
    _category_counts,
    _comparator_time_to_supported_advance,
    _elapsed_to_supported_finding,
    _resource_diagnostics,
    _retrieval_diagnostics,
    _review_overhead,
    freeze_case_protocol,
    paired_adjudication_diagnostics,
    read_live_campaign_diagnostics,
    read_reconciled_case_accounting,
    summarize_case_observations,
    summarize_reconciled_rates,
    validate_case_consent,
    validate_case_slot,
)


def case_fixture(key: str, category: str, partition: str) -> dict:
    return freeze_case(
        {
            "version": "rq-general-case-v1",
            "case_id": key,
            "category": category,
            "partition": partition,
            "objective": "Fixture only: evaluate a finite claim.",
            "evaluator_id": "fixture-expert-v1",
            "rubric": rq.RUBRIC_VERSION,
            "advances": [{"id": "claim", "criterion": "Check a finite claim."}],
            **{
                field: rq.freeze({"case": key, "field": field})
                for field in (
                    "starting_state_sha256",
                    "access_sha256",
                    "source_snapshot_sha256",
                    "custody_commitment_sha256",
                )
            },
        }
    )


class GeneralCaseProtocolTests(unittest.TestCase):
    def setUp(self):
        self.cases = {
            key: case_fixture(key, "onp", "historical_exploratory")
            for key in ("pre_stagnation", "blocked")
        }
        self.snapshots = {key: rq.freeze({"snapshot": key}) for key in self.cases}
        self.args = {
            "phase": "historical_calibration",
            "cases": self.cases,
            "snapshots": self.snapshots,
            "reviewer_seed": 17,
        }
        self.plan = freeze_case_protocol(**self.args)
        self.slot = self.plan["slots"][0]
        self.observed = {
            **self.plan["bindings"][self.slot["case_key"]],
            "snapshot_sha256": self.snapshots[self.slot["case_key"]],
        }
        self.consent = {
            "mode": "bounded_live",
            "case_protocol_sha256": self.plan["sha256"],
            "authorization_sha256": "a" * 64,
            "campaign_sha256": "b" * 64,
        }

    def validate(self, **changes):
        return validate_case_slot(
            **{
                "protocol": self.plan,
                "expected_protocol_sha256": self.plan["sha256"],
                **self.args,
                "slot_id": self.slot["slot_id"],
                "observed_commitments": self.observed,
                **changes,
            }
        )

    def check_consent(self, **changes):
        validate_case_consent(
            **{
                "protocol": self.plan,
                "expected_protocol_sha256": self.plan["sha256"],
                "consent": self.consent,
                "expected_authorization_sha256": "a" * 64,
                "expected_campaign_sha256": "b" * 64,
                **changes,
            }
        )

    def test_exact_calibration_and_no_authority(self):
        self.assertEqual(len(self.plan["slots"]), 8)
        self.assertEqual(len({s["slot_id"] for s in self.plan["slots"]}), 8)
        for stage in self.cases:
            rows = [s for s in self.plan["slots"] if s["case_key"] == stage]
            self.assertEqual([s["arm"] for s in rows].count("paired_control"), 2)
            self.assertEqual([s["arm"] for s in rows].count("unaided_single_model"), 2)
            for row in rows:
                if row["arm"] == "unaided_single_model":
                    self.assertIsNone(row["profile_environment"])
        self.assertEqual(self.validate(), self.slot)
        self.check_consent()
        for key in (
            "custody_authenticated",
            "production_launch_authorized",
            "confirmatory_eligible",
        ):
            self.assertIs(self.plan[key], False)

    def test_invalid_case_type_is_rejected(self):
        with self.assertRaises(TypeError):
            self.validate(cases={**self.cases, "blocked": None})

    def test_slot_rejects_each_changed_commitment(self):
        for key in self.observed:
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.validate(observed_commitments={**self.observed, key: "c" * 64})
        with self.assertRaises(ValueError):
            self.validate(slot_id="c" * 64)
        with self.assertRaises(ValueError):
            self.validate(expected_protocol_sha256="c" * 64)
        with self.assertRaises(ValueError):
            self.validate(reviewer_seed=18)
        with self.assertRaises(ValueError):
            self.validate(snapshots={**self.snapshots, "blocked": "c" * 64})

    def test_observed_historical_snapshot_cannot_be_swapped_or_omitted(self):
        other = next(key for key in self.snapshots if key != self.slot["case_key"])
        with self.assertRaises(ValueError):
            self.validate(
                observed_commitments={
                    **self.observed,
                    "snapshot_sha256": self.snapshots[other],
                }
            )
        with self.assertRaises(ValueError):
            self.validate(
                observed_commitments={
                    key: value for key, value in self.observed.items() if key != "snapshot_sha256"
                }
            )

    def test_rehashed_roster_is_not_an_independent_protocol(self):
        changed = deepcopy(self.plan)
        changed["slots"].reverse()
        changed["sha256"] = rq.freeze({k: v for k, v in changed.items() if k != "sha256"})
        with self.assertRaises(ValueError):
            self.validate(protocol=changed, expected_protocol_sha256=changed["sha256"])
        case = deepcopy(self.cases["blocked"])
        case["advances"][0]["criterion"] = "Changed scientific criterion."
        case = freeze_case({k: v for k, v in case.items() if k != "sha256"})
        with self.assertRaises(ValueError):
            self.validate(cases={**self.cases, "blocked": case})

    def test_reject_missing_mock_or_changed_consent(self):
        for value in (
            None,
            {**self.consent, "mode": "mock_fixture_only"},
            {**self.consent, "campaign_sha256": "c" * 64},
            {**self.consent, "authorization_sha256": "c" * 64},
            {**self.consent, "extra": True},
        ):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.check_consent(consent=value)
        with self.assertRaises(ValueError):
            self.check_consent(expected_campaign_sha256="c" * 64)

    def test_exploratory_and_sealed_preserve_frozen_order_profiles(self):
        exploratory = freeze_case_protocol(**{**self.args, "phase": "historical_exploratory"})
        self.assertEqual(len(exploratory["slots"]), 16)
        self.assertEqual(
            {s["arm"] for s in exploratory["slots"]},
            {"paired_control", "combined_deterministic_v2"},
        )
        cases = {
            key: case_fixture(key, key, "sealed_candidate")
            for key in ("onp", "mathematical", "computational", "evidence-limited")
        }
        pilot = freeze_case_protocol("sealed_pilot", cases, reviewer_seed=17)
        self.assertEqual(len(pilot["slots"]), 32)
        self.assertEqual(
            {s["arm"] for s in pilot["slots"]}, {"paired_control", "combined_deterministic"}
        )
        with self.assertRaises(ValueError):
            freeze_case_protocol(
                "sealed_pilot", {**cases, "onp": self.cases["blocked"]}, reviewer_seed=17
            )
        with self.assertRaises(ValueError):
            freeze_case_protocol(
                "historical_calibration",
                {**self.cases, "blocked": self.cases["pre_stagnation"]},
                snapshots=self.snapshots,
                reviewer_seed=17,
            )

    def test_sealed_calibration_and_ablation_are_independent_counterbalanced_slots(self):
        cases = {
            key: case_fixture(key, key, "sealed_candidate")
            for key in ("onp", "mathematical", "computational", "evidence-limited")
        }
        plans = {
            phase: freeze_case_protocol(phase, cases, reviewer_seed=17)
            for phase in (
                "sealed_calibration",
                "sealed_pilot",
                "sealed_ablation",
                "sealed_replication",
            )
        }
        self.assertEqual([len(plan["slots"]) for plan in plans.values()], [16, 32, 64, 32])
        all_slots = [row["slot_id"] for plan in plans.values() for row in plan["slots"]]
        self.assertEqual(len(set(all_slots)), 144)
        for phase in ("sealed_calibration", "sealed_ablation"):
            plan = plans[phase]
            for key in cases:
                rows = [row for row in plan["order"]["blocks"] if row["case_category"] == key]
                for contrast in {row["contrast"] for row in rows}:
                    pair = [row for row in rows if row["contrast"] == contrast]
                    self.assertEqual(len(pair), 2)
                    self.assertEqual(pair[0]["arms"], pair[1]["arms"][::-1])
                    self.assertEqual(
                        set(pair[0]["arms"]), {pair[0]["control"], pair[0]["treatment"]}
                    )
                    if contrast == "scheduler":
                        self.assertEqual(pair[0]["control"], "iteration")
                        self.assertEqual(pair[0]["treatment"], "iteration_schedule")
            slot = plan["slots"][0]
            self.assertEqual(
                validate_case_slot(
                    plan,
                    plan["sha256"],
                    phase=phase,
                    cases=cases,
                    snapshots=None,
                    reviewer_seed=17,
                    slot_id=slot["slot_id"],
                    observed_commitments=plan["bindings"][slot["case_key"]],
                ),
                slot,
            )
        replication = plans["sealed_replication"]
        self.assertEqual(len(replication["order"]["blocks"]), 16)
        for key in cases:
            rows = [row for row in replication["slots"] if row["case_key"] == key]
            self.assertEqual(sum(row["arm"] == "paired_control" for row in rows), 4)
            self.assertEqual(sum(row["arm"] == "combined_deterministic" for row in rows), 4)
        with self.assertRaises(ValueError):
            validate_case_slot(
                plans["sealed_ablation"],
                plans["sealed_ablation"]["sha256"],
                phase="sealed_ablation",
                cases=cases,
                snapshots=None,
                reviewer_seed=17,
                slot_id=plans["sealed_calibration"]["slots"][0]["slot_id"],
                observed_commitments=plans["sealed_calibration"]["bindings"]["onp"],
            )

    def test_descriptive_analysis_missingness_and_calibration(self):
        def summarize(rows):
            return summarize_case_observations(
                self.plan, self.plan["sha256"], **self.args, observations=rows
            )

        rows = [
            {
                "slot_id": slot["slot_id"],
                "report_sha256": rq.freeze({"report": slot["slot_id"]}),
                "advance_count": 0,
                "full_success": False,
                "validity_regression": False,
            }
            for slot in self.plan["slots"]
        ]
        report = summarize(rows)
        self.assertEqual(report["comparisons"][0]["complete_pairs"], 4)
        self.assertEqual(
            {row["screen"] for row in report["comparisons"][0]["calibration_screens"]},
            {"floor"},
        )
        self.assertFalse(report["primary_rates_verified"])
        incomplete = summarize(rows[:-1])
        self.assertEqual(incomplete["missing_slots"], 1)
        self.assertEqual(incomplete["comparisons"][0]["complete_pairs"], 3)
        self.assertEqual(
            incomplete["comparisons"][0]["disposition"], "inconclusive_missing_evidence"
        )
        control = next(
            slot["slot_id"] for slot in self.plan["slots"] if slot["arm"] == "paired_control"
        )
        missing_validity = deepcopy(rows)
        for row in missing_validity:
            if row["slot_id"] == control:
                row["validity_regression"] = None
        comparison = summarize(missing_validity)["comparisons"][0]
        self.assertEqual(comparison["complete_pairs"], 4)
        self.assertFalse(comparison["all_validity_observations_present"])
        self.assertFalse(comparison["consequential_validity_regression_reported"])
        self.assertEqual(comparison["disposition"], "inconclusive_missing_evidence")
        missing_control = [row for row in rows if row["slot_id"] != control]
        self.assertFalse(
            summarize(missing_control)["comparisons"][0]["all_validity_observations_present"]
        )
        altered = deepcopy(rows)
        for row in altered:
            if (
                next(slot for slot in self.plan["slots"] if slot["slot_id"] == row["slot_id"])[
                    "arm"
                ]
                == "unaided_single_model"
            ):
                row["validity_regression"] = True
        self.assertEqual(
            summarize(altered)["comparisons"][0]["disposition"],
            "disable_or_tune_pending_review",
        )
        with self.assertRaises(ValueError):
            summarize(rows + [rows[0]])
        with self.assertRaises(ValueError):
            summarize([{**rows[0], "advance_count": 2}])

    def test_conditional_rates_require_complete_positive_denominators(self):
        observations = [
            {
                "slot_id": slot["slot_id"],
                "report_sha256": rq.freeze({"report": slot["slot_id"]}),
                "advance_count": 1 if slot["arm"] == "unaided_single_model" else 0,
                "full_success": False,
                "validity_regression": False,
            }
            for slot in self.plan["slots"]
        ]
        accounting = {
            slot["slot_id"]: {
                "reported_tokens": 1000,
                "equivalent_cost_usd": 1.0,
                "budget_exceeded": False,
                "missing_settled_receipts": 0,
                "unknown_or_reserved_calls": 0,
                "rejected_calls": 0,
            }
            for slot in self.plan["slots"]
        }

        def report(data):
            return summarize_reconciled_rates(
                self.plan,
                self.plan["sha256"],
                **self.args,
                observations=observations,
                accounting_by_slot=data,
            )

        complete = report(accounting)
        self.assertFalse(complete["primary_rates_verified"])
        self.assertEqual(
            complete["conditional_rate_comparisons"][0]["conditional_effect_screen"],
            "calibration_only_not_treatment_effect",
        )
        metrics = complete["conditional_rate_comparisons"][0]["metrics"]
        self.assertEqual(metrics["per_million_tokens"]["mean_delta"], 1000.0)
        self.assertIsNone(metrics["per_million_tokens"]["mean_relative_delta"])
        self.assertEqual(metrics["advance_count"]["complete_pairs"], 4)
        self.assertEqual(metrics["advance_count"]["descriptive_t_interval_95"], [1.0, 1.0])
        identifier = self.plan["slots"][0]["slot_id"]
        for change in (
            {"reported_tokens": None},
            {"equivalent_cost_usd": 0},
            {"missing_settled_receipts": 1},
            {"unknown_or_reserved_calls": 1},
            {"budget_exceeded": True},
        ):
            incomplete = report({**accounting, identifier: {**accounting[identifier], **change}})
            self.assertEqual(incomplete["missing_rate_slots"], [identifier])
            metric = incomplete["conditional_rate_comparisons"][0]["metrics"]["advance_count"]
            self.assertEqual(metric["complete_pairs"], 3)
            self.assertIsNone(metric["descriptive_t_interval_95"])
        with self.assertRaises(ValueError):
            report({**accounting, identifier: {**accounting[identifier], "reported_tokens": -1}})

    def test_rate_denominator_revalidated_from_actual_campaign_receipts(self):
        with TemporaryDirectory() as directory:
            path = Path(directory).resolve() / "campaign.json"
            limits = {
                "call_limit": 1,
                "input_token_limit": 20_000,
                "output_tokens_per_call": 32,
                "total_output_token_limit": 32,
                "cost_limit_usd": 1.0,
                "input_price_per_million": 1.0,
                "output_price_per_million": 2.0,
            }
            identifier = self.slot["slot_id"]
            binding = "a" * 64
            plan = campaign.freeze_campaign(
                [
                    {
                        "slot_id": identifier,
                        "binding_sha256": binding,
                        "kind": "paired",
                        "limits": limits,
                    },
                    {
                        "slot_id": "review",
                        "binding_sha256": "b" * 64,
                        "kind": "review",
                        "limits": limits,
                    },
                ],
                total_cost_nanos=2_000_000_000,
                total_calls=2,
                total_input=40_000,
                total_output=64,
            )
            digest = plan["sha256"]
            campaign.initialize(path, plan, digest)
            ledger = new_ledger(**limits, strict_output_cap=True)
            args = (path, plan, digest, identifier, binding, ledger)
            campaign.claim_slot(*args)
            row = reserve_before_dispatch(ledger, call_id="fixture", request_body=b"{}")
            row["request_body_sha256"] = hashlib.sha256(b"{}").hexdigest()
            row["purpose"] = "role"
            campaign.check_slot_dispatch(*args, call_id="fixture")
            raw = json.dumps(
                {"id": "fixture-only", "usage": {"input_tokens": 10, "output_tokens": 20}}
            ).encode()
            raw_sha = hashlib.sha256(raw).hexdigest()
            campaign.capture_slot_receipt(
                *args[:-1], call_id="fixture", raw=raw, sha256=raw_sha, http_status=200
            )
            settle_after_response(ledger, call_id="fixture", input_tokens=10, output_tokens=20)
            campaign.observe_slot_ledger(*args)
            receipts = [{"call_id": "fixture", "raw": raw, "sha256": raw_sha}]
            expected = campaign.reconcile_slot(*args, receipts)
            journal = path.read_bytes()
            actual = read_reconciled_case_accounting(*args, receipts)
            self.assertEqual(actual, expected)
            self.assertEqual(actual["reported_tokens"], 30)
            self.assertEqual(path.read_bytes(), journal)
            with self.assertRaises((ValueError, BudgetExceeded)):
                read_reconciled_case_accounting(*args, [])
            changed = deepcopy(ledger)
            changed["calls"][0]["cost_bound_usd"] = 0
            with self.assertRaises((ValueError, BudgetExceeded)):
                read_reconciled_case_accounting(*args[:-1], changed, receipts)
            self.assertEqual(path.read_bytes(), journal)

    def test_treatment_screen_requires_joint_practical_effect_and_complete_validity(self):
        categories = ("onp", "mathematical", "computational", "evidence-limited")
        cases = {}
        for category in categories:
            definition = case_fixture(category, category, "sealed_candidate")
            definition.pop("sha256")
            definition["advances"].append(
                {"id": "second", "criterion": "Independently verify a second finite claim."}
            )
            cases[category] = freeze_case(definition)
        plan = freeze_case_protocol("sealed_pilot", cases, reviewer_seed=17)
        observations = [
            {
                "slot_id": slot["slot_id"],
                "report_sha256": rq.freeze({"report": slot["slot_id"]}),
                "advance_count": 1 if slot["arm"] == "paired_control" else 2,
                "full_success": False,
                "validity_regression": False,
            }
            for slot in plan["slots"]
        ]
        accounting = {
            slot["slot_id"]: {
                "reported_tokens": 1000,
                "equivalent_cost_usd": 1.0,
                "budget_exceeded": False,
                "missing_settled_receipts": 0,
                "unknown_or_reserved_calls": 0,
                "rejected_calls": 0,
            }
            for slot in plan["slots"]
        }

        def screen(rows, resources):
            result = summarize_reconciled_rates(
                plan,
                plan["sha256"],
                phase="sealed_pilot",
                cases=cases,
                snapshots=None,
                reviewer_seed=17,
                observations=rows,
                accounting_by_slot=resources,
            )
            self.assertFalse(result["primary_rates_verified"])
            return result["conditional_rate_comparisons"][0]["conditional_effect_screen"]

        self.assertEqual(
            screen(observations, accounting), "conditional_threshold_met_not_acceptance"
        )
        self.assertEqual(screen(observations[:-1], accounting), "inconclusive_missing_evidence")
        treatment = {slot["slot_id"] for slot in plan["slots"] if slot["arm"] != "paired_control"}
        changed = deepcopy(observations)
        for row in changed:
            if row["slot_id"] in treatment:
                row["validity_regression"] = True
        self.assertEqual(
            screen(changed, accounting), "adverse_validity_tune_or_disable_pending_review"
        )
        for row in changed:
            row["validity_regression"] = False
            if row["slot_id"] not in treatment:
                row["advance_count"] = 0
        self.assertEqual(screen(changed, accounting), "inconclusive_relative_baseline_unavailable")
        expensive = deepcopy(accounting)
        for identifier in treatment:
            expensive[identifier]["equivalent_cost_usd"] = 3.0
        self.assertEqual(
            screen(observations, expensive), "no_positive_effect_in_conditional_interval"
        )

    def test_meaningful_timestamp_requires_supported_evidence_and_valid_actual_clock(self):
        record = {
            "started_at": "2026-11-30T00:00:00+00:00",
            "updated_at": "2026-11-30T00:01:00+00:00",
            "artifacts": [
                {"id": "administrative", "created_at": "2026-11-30T00:00:01+00:00"},
                {"id": "advance", "created_at": "2026-11-30T00:00:40+00:00"},
            ],
        }
        statuses = {"administrative": "unsupported", "advance": "supported"}
        self.assertEqual(_elapsed_to_supported_finding(record, statuses), 40)
        self.assertIsNone(_elapsed_to_supported_finding(record, {"advance": "retracted"}))
        self.assertIsNone(
            _elapsed_to_supported_finding(record, {**statuses, "absent": "supported"})
        )
        for timestamp in ("2026-11-30T00:00:40", "2026-11-30T00:02:00+00:00"):
            changed = deepcopy(record)
            changed["artifacts"][1]["created_at"] = timestamp
            self.assertIsNone(_elapsed_to_supported_finding(changed, statuses))

    def test_missing_terminal_roster_is_not_a_zero_scientific_result(self):
        with TemporaryDirectory() as directory:

            def read(digests):
                return read_live_campaign_diagnostics(
                    Path(directory).resolve(),
                    expected_result_sha256_by_slot=digests,
                    expected_authorization_sha256="a" * 64,
                    expected_campaign_sha256="b" * 64,
                    protocol=self.plan,
                    expected_protocol_sha256=self.plan["sha256"],
                    **self.args,
                )

            report = read({})
            self.assertEqual(report["planned_slots"], 8)
            self.assertEqual(report["bound_slots"], 0)
            self.assertEqual(report["missing_or_unbound_slots"], 8)
            self.assertTrue(all(row["diagnostic"] is None for row in report["slots"]))
            self.assertFalse(report["primary_rates_verified"])
            with self.assertRaises(ValueError):
                read({"unknown": "c" * 64})
            with self.assertRaises(ValueError):
                read({slot["slot_id"]: "c" * 64 for slot in self.plan["slots"]})

    def test_committed_pair_review_links_timestamp_to_existing_adjudicator(self):
        from sigma.research_iteration import CONTRACT_VERSION
        from sigma.rq_live_review import VERSION, _build_packet, evaluate_bound_science

        investigation = {"claim": "The bound is one.", "reasoning_steps": ["Derive it."]}
        skepticism = {"response": "The derivation supports the claim."}
        case = self.cases["blocked"]
        output = {
            "id": "fixture-session",
            "project_id": "fixture-project",
            "strategy_ids": ["fixture-strategy"],
            "started_at": "2026-11-30T00:00:00+00:00",
            "updated_at": "2026-11-30T00:01:00+00:00",
            "artifacts": [
                {
                    "id": "fixture-finding",
                    "project_id": "fixture-project",
                    "session_id": "fixture-session",
                    "strategy_id": "fixture-strategy",
                    "strategy_cycle": 1,
                    "created_at": "2026-11-30T00:00:40+00:00",
                    "claim_or_question": investigation["claim"],
                    "investigator_output": investigation,
                    "skeptic_output": skepticism,
                    "iteration_checkpoint": {
                        "contract_version": CONTRACT_VERSION,
                        "investigator_step_id": "fixture-investigation",
                        "skeptic_step_id": "fixture-skepticism",
                    },
                }
            ],
            "steps": [
                {
                    "id": identifier,
                    "strategy_id": "fixture-strategy",
                    "cycle": 1,
                    "role": role,
                    "status": "completed",
                    "output": value,
                }
                for identifier, role, value in (
                    ("fixture-investigation", "investigator", investigation),
                    ("fixture-skepticism", "skeptic", skepticism),
                )
            ],
        }
        terminal = {
            "binding": {
                "version": "rq-live-terminal-review-input-v1",
                "review_eligible": True,
                "scientific_result_accepted": False,
                "case_sha256": case["sha256"],
                "output_sha256": rq.freeze({"output": output}),
                "sha256": "b" * 64,
            },
            "private_output": output,
        }
        envelope = _build_packet(terminal, {"objective": case["objective"]}, case, 17)
        packet = envelope["packet"]
        group = packet["evidence_groups"][0]["ids"]
        digest = envelope["private_binding"]["packet_sha256"]
        review = {
            "version": VERSION,
            "reviewer_id": "fixture-reviewer",
            "packet_sha256": digest,
            "assessments": [
                {
                    "finding_id": group[0],
                    "advance_id": packet["criteria"][0]["id"],
                    "advance_verdict": "supported",
                    "reviewer_id": "fixture-reviewer",
                    "reviewer_kind": "human",
                    "reviewed_packet_sha256": digest,
                    "kind": "new",
                    "rigor": "supported",
                    "importance": "material",
                    "alignment": "objective",
                    "rationale": "Both accepted steps support the claim.",
                    "evidence_ids": group,
                }
            ],
            "validity": {
                "verdict": "valid",
                "rationale": "The accepted pair supports the derivation.",
                "evidence_ids": group,
            },
        }
        result = evaluate_bound_science(
            envelope, review, "fixture-reviewer", 12, case=case, actual_output=output
        )
        checked = paired_adjudication_diagnostics(case, output, result["verified_review"])
        self.assertEqual(checked["adjudication"], result["adjudication"])
        self.assertEqual(checked["time_to_first_supported_advance_seconds"], 40)
        changed = deepcopy(result["verified_review"])
        changed["evaluation"]["review_observations"][0]["reviewed_case_sha256"] = "c" * 64
        with self.assertRaises(ValueError):
            paired_adjudication_diagnostics(case, output, changed)

    def test_retrieval_diagnostics_preserve_producer_categories_and_missingness(self):
        from sigma.research_evidence_dependencies import classify

        outcomes = [
            ({"status": "available"}, "delivered"),
            ({"status": "omitted_result_budget"}, "budget_or_size"),
            ({"status": "denied"}, "inaccessible"),
            ({"acquisition_status": "pending"}, "uncertain_delivery"),
            ({"acquisition_retryable": True}, "transient_failure"),
            ({"status": "not_found_or_inaccessible"}, "absent_or_inaccessible"),
            ({"status": "not_found"}, "absent"),
            ({}, "unavailable"),
        ]
        counts = {}
        for index, (row, expected) in enumerate(outcomes, 1):
            actual = classify(row)
            self.assertEqual(actual, expected)
            counts[actual] = index
        wire = {
            "retrieval_outcome_occurrences": {**counts, "private historical category": 2},
            "retrieval_outcome_occurrences_complete": True,
            "retrieval_context_attempts_observed": 2,
            "role_context_attempts_parsed": 2,
            "retrieval_qualification": "Wire occurrences only.",
        }
        complete = _retrieval_diagnostics(wire)
        self.assertEqual(
            complete["retrieval_outcome_occurrences"], {**counts, "other_or_unknown": 2}
        )
        self.assertEqual(complete["retrieval_outcome_count"], 38)
        partial = _retrieval_diagnostics({**wire, "retrieval_outcome_occurrences_complete": False})
        self.assertIsNone(partial["retrieval_outcome_occurrences"])
        self.assertIsNone(partial["retrieval_outcome_count"])
        self.assertEqual(partial["retrieval_outcome_count_known"], 38)
        empty = {**wire, "retrieval_outcome_occurrences": {}}
        self.assertEqual(_retrieval_diagnostics(empty)["retrieval_outcome_count"], 0)
        missing = _retrieval_diagnostics(
            {
                **empty,
                "retrieval_outcome_occurrences_complete": False,
                "retrieval_context_attempts_observed": 0,
                "role_context_attempts_parsed": 0,
            }
        )
        self.assertIsNone(missing["retrieval_outcome_count"])
        self.assertEqual(missing["retrieval_outcome_count_known"], 0)
        self.assertEqual(missing["retrieval_context_attempts_observed"], 0)

    def test_comparator_timing_requires_bound_supported_valid_advance(self):
        terminal = {
            "binding": {"review_eligible": True},
            "private_comparator_elapsed_seconds": 12.5,
        }
        review = {
            "advance_count": 1,
            "validity_regression": False,
            "adjudication": {"adjudication_complete": True},
        }
        self.assertEqual(_comparator_time_to_supported_advance(terminal, review), 12.5)
        for change in (
            {"advance_count": 0},
            {"advance_count": None},
            {"validity_regression": True},
            {"validity_regression": None},
            {"adjudication": {"adjudication_complete": False}},
        ):
            self.assertIsNone(_comparator_time_to_supported_advance(terminal, {**review, **change}))
        for elapsed in (None, -1, float("inf"), float("nan"), True):
            self.assertIsNone(
                _comparator_time_to_supported_advance(
                    {**terminal, "private_comparator_elapsed_seconds": elapsed}, review
                )
            )
        self.assertIsNone(
            _comparator_time_to_supported_advance(
                {**terminal, "binding": {"review_eligible": False}}, review
            )
        )

    def test_diagnostics_preserve_held_liabilities_and_unknown_review_overhead(self):
        accounting = {
            "known_tokens": 30,
            "known_equivalent_cost_usd": 0.01,
            "held_tokens": 1000,
            "held_equivalent_cost_usd": 0.2,
            "reported_tokens": None,
            "equivalent_cost_usd": None,
            "unknown_or_reserved_calls": 1,
        }
        actual = _resource_diagnostics(accounting)
        self.assertEqual(actual["held_tokens"], 1000)
        self.assertEqual(actual["held_equivalent_cost_usd"], 0.2)
        self.assertIsNone(actual["reported_tokens"])
        self.assertIsNone(actual["equivalent_cost_usd"])
        self.assertFalse(actual["provider_invoice_verified"])
        self.assertEqual(
            _category_counts({"blocked": 2, "private text": 1}, {"blocked"}),
            {"blocked": 2, "other_or_unknown": 1},
        )
        assigned = {"primary": {}, "secondary": {}}
        human = {
            "review_accounting": {
                "known_tokens": 0,
                "known_equivalent_cost_usd": 0.0,
                "reported_tokens": 0,
                "equivalent_cost_usd": 0.0,
            }
        }
        partial = _review_overhead(assigned, {"primary": human})
        self.assertIsNone(partial["reported_provider_tokens"])
        self.assertIsNone(partial["provider_equivalent_cost_usd"])
        complete = _review_overhead(assigned, {"primary": human, "secondary": human})
        self.assertEqual(complete["reported_provider_tokens"], 0)
        self.assertIsNone(complete["human_labor_cost_usd"])
        self.assertIsNone(complete["human_review_elapsed_seconds"])


if __name__ == "__main__":
    unittest.main()
