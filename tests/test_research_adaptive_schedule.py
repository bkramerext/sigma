"""Provider-free scheduling decisions and actual worker pair dispatch."""

import asyncio
import hashlib
import io
import json
import os
import unittest
from contextlib import AsyncExitStack, redirect_stderr, redirect_stdout
from copy import deepcopy
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx
from provider_replay import ReplayMismatch, synthetic_transport
from research_sessions_part1 import (
    investigation,
    provider_response,
    setup,
    skeptic,
    wait_for,
)
from test_research_iteration_contracts import SUPERVISOR_RESPONSE

from sigma import (
    chat,
    papers,
    project_evidence,
    project_transfer,
    research_batch,
    research_context_access,
    research_curation_service,
    research_slot_progress,
    research_supplied_evidence,
    session_log,
)
from sigma import research_sessions as sessions
from sigma.context_optimization.wire_context import decode_context
from sigma.projects import ProjectError, create_strategy
from sigma.research_adaptive_schedule import (
    EvidenceReopeningFacts,
    HumanReopeningFacts,
    ReopeningAdmission,
    ReopeningProposal,
    ReparkProposal,
    after_pair,
    apply_reopening,
    apply_repark,
    diagnostics,
    evidence_reopening,
    evidence_reopening_facts,
    human_reopening,
    human_reopening_facts,
    intentionally_deferred,
    parked_portfolio_disposition,
    propose_evidence_reopening,
    propose_human_reopening,
    propose_repark,
    recheck_reopened_dispatch,
    reopening_admission,
    reopening_pending,
    reopening_wire_facts,
)
from sigma.research_budget import (
    abandon_unknown_curation,
    authorize_reference_compiler_recovery_after_unknown,
    authorize_supervisor_recovery_after_unknown,
    increase_call_limit,
    mark_unknown,
    new_ledger,
    reserve_before_dispatch,
    settle_after_response,
    settle_rejected,
)
from sigma.research_budget_extension import reassess_budget_stop
from sigma.rq_architecture_profiles import profiles


def checkpoint(reason="evidence_unavailable"):
    return {
        "basis_step_ids": ["i", "s"],
        "selected": None,
        "terminal_reason": reason,
        "reopening": {
            "dependency_id": "source",
            "condition_fingerprint": "condition",
            "description": "Source becomes available",
        },
    }


def configure_role_only(path, *, cap=3):
    sessions.save_limits(
        str(path),
        {
            **sessions.NEW_DEFAULT_LIMITS,
            "research_rounds": 1,
            "turns_per_round": cap,
            "model_calls": 2 * cap,
            "maximum_input_tokens_per_session": 600_000,
            "maximum_estimated_cost_usd": 10.0,
        },
    )


class ScheduleTests(unittest.TestCase):
    def test_parked_history_recheck_accepts_verified_compressed_wire(self):
        import base64
        import zlib

        from sigma.context_optimization import pipeline, structural
        from sigma.research_evidence_dependencies import EvidenceScope, annotate_final_outcomes

        context = {
            "strategy": {"id": "a"},
            "cycle": 1,
            "context_retrieval_results": [
                {
                    "kind": "historical_artifact",
                    "target": "artifact-x",
                    "request_id": "request-x",
                    "requested_by": "investigator",
                    "origin_cycle": 1,
                    "destination_role": "skeptic",
                    "destination_cycle": 1,
                    "status": "not_found_or_inaccessible",
                }
            ],
            "prior_artifacts": [
                {"description": "Repeated evidence. " * 40, "sequence": i} for i in range(20)
            ],
        }
        annotate_final_outcomes(EvidenceScope("p", "session", "a"), context)
        row = context["context_retrieval_results"][0]
        key = row["dependency_key"]
        original = json.dumps(context, ensure_ascii=False)
        encoded = pipeline.HEADER + structural.encode(original, len)
        pipeline.verify(original, encoded)
        self.assertLess(len(encoded), len(original))

        def audit(wire, role="skeptic"):
            body = sessions._serialized_role_request(
                {
                    "input": wire,
                    "text": {"format": {"name": f"research_{role}"}},
                }
            )
            return {
                "version": 1,
                "kind": "exact_provider_request_body",
                "status": "provider_response_received",
                "encoding": "zlib+base64-json",
                "request_body_bytes": len(body),
                "request_body_sha256": hashlib.sha256(body).hexdigest(),
                "request_body_compressed": base64.b64encode(zlib.compress(body)).decode("ascii"),
            }

        record = {
            "project_id": "p",
            "id": "session",
            "strategy_id": "a",
            "adaptive_schedule_version": "adaptive-schedule-v1",
            "strategy_runs": [
                {
                    "strategy_id": "a",
                    "adaptive_schedule": {
                        "state": "parked",
                        "cycle": 1,
                        "basis_step_ids": ["i", "s"],
                        "reopening": {
                            "dependency_id": key,
                            "condition_fingerprint": row["condition_fingerprint"],
                        },
                    },
                }
            ],
            "steps": [
                {
                    "id": "i",
                    "role": "investigator",
                    "status": "completed",
                    "strategy_id": "a",
                    "cycle": 1,
                },
                {
                    "id": "s",
                    "role": "skeptic",
                    "status": "completed",
                    "strategy_id": "a",
                    "cycle": 1,
                },
            ],
        }

        def recheck(saved_audit):
            record["steps"][1]["provider_input_audit"] = saved_audit
            unresolved = []
            result = research_context_access._parked_history_recheck(
                record, "investigator", 2, sessions._expand_role_input_audit, unresolved
            )
            return result, unresolved

        expected, unresolved = recheck(audit(original))
        self.assertEqual(unresolved, [])
        self.assertEqual(len(expected), 1)
        self.assertEqual(expected[0]["target"], "artifact-x")
        self.assertTrue(expected[0]["dependency_recheck"])
        self.assertEqual(recheck(audit(encoded)), (expected, []))
        self.assertEqual(recheck(audit(pipeline.HEADER + "not-json")), ([], [key]))
        self.assertEqual(recheck(audit(encoded, role="investigator")), ([], [key]))
        corrupt = audit(encoded)
        corrupt["request_body_sha256"] = "0" * 64
        self.assertEqual(recheck(corrupt), ([], [key]))

    def test_slot_accounting_rejects_false_completion(self):
        rows = [
            {"id": role, "role": role, "strategy_id": "a", "cycle": 1, "status": "completed"}
            for role in ("investigator", "skeptic")
        ]
        record = {
            "scheduler_version": 2,
            "status": "ended",
            "cycle_limit": 1,
            "call_ceiling_cycles": 2,
            "strategy_ids": ["a"],
            "strategy_runs": [{"strategy_id": "a", "cycle": 1, "status": "ended"}],
            "steps": rows,
        }
        progress = research_slot_progress.project(record)
        assert progress is not None
        self.assertEqual(progress["accepted"], 2)
        contradictory = deepcopy(record)
        contradictory["steps"][1]["attempt_status"] = "not_dispatched"
        progress = research_slot_progress.project(contradictory)
        assert progress is not None
        self.assertEqual(progress["unknown"], 1)
        self.assertFalse(sessions._mark_protocol_complete(contradictory))
        self.assertIsNone(sessions._protocol_completion_recovery_plan(contradictory)[0])
        historical = deepcopy(record)
        historical["steps"].append({**rows[0], "id": "i2", "cycle": 2})
        progress = research_slot_progress.project(historical)
        assert progress is not None
        self.assertEqual(progress["accepted"], 2)
        self.assertEqual(progress["historical_accepted"], 1)
        foreign = deepcopy(record)
        foreign["steps"].append({**rows[0], "id": "foreign", "strategy_id": "b"})
        self.assertIsNone(research_slot_progress.project(foreign))
        self.assertFalse(sessions._mark_protocol_complete(foreign))
        stale = {
            "status": "ended",
            "last_decision": "stop_budget_exhausted",
            "cycle": 6,
            "strategy_title": "Stranded",
        }
        at_limit = {**stale, "cycle": 8, "strategy_title": "Reached limit"}
        terminal = {"cycle": 8, "cycle_limit": 8, "calls_used": 57, "call_limit": 90}
        code, message = sessions._portfolio_termination(terminal, [stale, at_limit])
        self.assertEqual(code, "strategy_continuation_unavailable")
        self.assertIn("Stranded", message)

    def test_park_fresh_direction_and_hard_guards(self):
        decision = after_pair(
            checkpoint(),
            question=None,
            cycle=1,
            cycle_limit=3,
            remaining_calls=4,
            guidance_ids=["old"],
        )
        self.assertEqual(decision["state"], "parked")
        record = {
            "adaptive_schedule_version": "adaptive-schedule-v1",
            "status": "running",
            "cycle_limit": 3,
            "call_limit": 6,
            "calls_used": 2,
        }
        branch = {"status": "ended", "cycle": 1, "adaptive_schedule": decision}
        old = [{"intervention_id": "old", "text": "Old direction"}]
        fresh = [{"intervention_id": "new", "text": "New direction"}]
        self.assertIsNone(human_reopening(record, branch, old, time_remaining=True))
        reopened = human_reopening(record, branch, fresh, time_remaining=True)
        self.assertIsNotNone(reopened)
        assert reopened is not None
        self.assertEqual(reopened["state"], "reopened")
        queued = {**branch, "strategy_id": "a", "status": "queued", "adaptive_schedule": reopened}
        wire = {"strategy": {"id": "a"}, "cycle": 2, "human_guidance": fresh}
        self.assertIsNone(recheck_reopened_dispatch(queued, wire))
        result = recheck_reopened_dispatch(queued, {**wire, "human_guidance": []})
        assert result is not None
        self.assertEqual(result["state"], "parked")
        for overrides in (
            {"status": "stopped"},
            {"calls_used": 5},
            {"cycle_limit": 1},
            {"turn_limit_stop_requested": True},
            {"hard_budget_ledger": {"blocked_reason": "unknown call"}},
        ):
            self.assertIsNone(
                human_reopening({**record, **overrides}, branch, fresh, time_remaining=True)
            )
        self.assertIsNone(human_reopening(record, branch, fresh, time_remaining=False))
        self.assertIsNone(
            human_reopening(
                record, {**branch, "adaptive_schedule": reopened}, fresh, time_remaining=True
            )
        )

    def test_changed_evidence_must_match_parked_scope_and_next_wire(self):
        original = checkpoint()
        original["candidates"] = [
            {
                "candidate_id": "candidate",
                "question": "Test the exact supplied source",
                "dependency": original["reopening"],
            }
        ]
        original["reviews"] = [{"candidate_id": "candidate", "disposition": "blocked"}]
        decision = after_pair(
            original,
            question=None,
            cycle=1,
            cycle_limit=3,
            remaining_calls=4,
            guidance_ids=[],
        )
        record = {
            "adaptive_schedule_version": "adaptive-schedule-v1",
            "status": "running",
            "cycle_limit": 3,
            "call_limit": 6,
            "calls_used": 2,
        }
        branch = {
            "strategy_id": "a",
            "status": "ended",
            "cycle": 1,
            "adaptive_schedule": decision,
        }
        row = {
            "dependency_key": "source",
            "dependency_outcome": "delivered",
            "condition_fingerprint": "new-condition",
            "source_digest": "version",
            "passage_ids": ["passage"],
        }
        context = {
            "strategy": {"id": "a"},
            "cycle": 2,
            "question": "Test the exact supplied source",
            "context_retrieval_results": [row],
        }
        self.assertTrue(intentionally_deferred(branch))
        result = evidence_reopening(record, branch, context, time_remaining=True)
        assert result is not None
        self.assertEqual(result["question"], context["question"])
        queued = {**branch, "status": "queued", "adaptive_schedule": result}
        self.assertIsNone(recheck_reopened_dispatch(queued, context))
        self.assertTrue(reopening_pending(queued, "investigator", 2))
        self.assertFalse(reopening_pending(queued, "skeptic", 2))
        self.assertFalse(reopening_pending(queued, "investigator", 3))
        missing = {**context, "context_retrieval_results": []}
        reparked = recheck_reopened_dispatch(queued, missing)
        assert reparked is not None
        self.assertEqual(reparked["state"], "parked")
        self.assertIsNone(
            evidence_reopening(
                record, {**branch, "adaptive_schedule": reparked}, context, time_remaining=True
            )
        )
        fresh = [{"intervention_id": "new-guidance", "text": "Try a different approach"}]
        redirected = human_reopening(
            record, {**branch, "adaptive_schedule": reparked}, fresh, time_remaining=True
        )
        assert redirected is not None
        self.assertEqual(redirected["reopening_reason"], "fresh_targeted_human_guidance")
        self.assertNotIn("question", redirected)
        self.assertNotIn("reopening_condition_fingerprints", redirected)
        self.assertNotIn("reopening_qualification", redirected)
        self.assertNotIn("repark_reason", redirected)
        self.assertEqual(redirected["blocked_question"], context["question"])
        self.assertEqual(redirected["rejected_preview_fingerprints"], ["new-condition"])
        guidance_repark = recheck_reopened_dispatch(
            {**branch, "status": "queued", "adaptive_schedule": redirected},
            {**context, "human_guidance": []},
        )
        assert guidance_repark is not None
        changed = {
            **context,
            "context_retrieval_results": [{**row, "condition_fingerprint": "newer-condition"}],
        }
        evidence_again = evidence_reopening(
            record, {**branch, "adaptive_schedule": guidance_repark}, changed, time_remaining=True
        )
        assert evidence_again is not None
        self.assertEqual(evidence_again["question"], context["question"])
        self.assertNotIn("reopening_intervention_ids", evidence_again)
        self.assertNotIn("repark_reason", evidence_again)
        self.assertEqual(evidence_again["observed_guidance_ids"], ["new-guidance"])
        rejected_again = recheck_reopened_dispatch(
            {**branch, "status": "queued", "adaptive_schedule": evidence_again}, missing
        )
        assert rejected_again is not None
        self.assertEqual(
            rejected_again["rejected_preview_fingerprints"], ["new-condition", "newer-condition"]
        )
        for stale in (context, changed):
            self.assertIsNone(
                evidence_reopening(
                    record,
                    {**branch, "adaptive_schedule": rejected_again},
                    stale,
                    time_remaining=True,
                )
            )
        self.assertIsNotNone(
            evidence_reopening(
                record, {**branch, "adaptive_schedule": reparked}, changed, time_remaining=True
            )
        )
        for change in (
            {"dependency_key": "foreign"},
            {"dependency_outcome": "budget_or_size"},
            {"condition_fingerprint": "condition"},
            {"passage_ids": []},
            {"source_digest": None},
        ):
            self.assertIsNone(
                evidence_reopening(
                    record,
                    branch,
                    {**context, "context_retrieval_results": [{**row, **change}]},
                    time_remaining=True,
                )
            )
        self.assertIsNone(
            evidence_reopening(
                record, branch, {**context, "strategy": {"id": "b"}}, time_remaining=True
            )
        )
        self.assertIsNone(
            evidence_reopening(record, branch, {**context, "cycle": 1}, time_remaining=True)
        )

    def test_all_blocker_group_members_must_survive_reopening_wire(self):
        original = checkpoint()
        second = {
            "dependency_id": "source-b",
            "condition_fingerprint": "old-b",
            "description": "Second source becomes available",
        }
        original["candidates"] = [
            {
                "candidate_id": "candidate",
                "question": "Compare both exact originals",
                "dependency": original["reopening"],
                "required_blockers": [original["reopening"], second],
            }
        ]
        original["reviews"] = [{"candidate_id": "candidate", "disposition": "blocked"}]
        decision = after_pair(
            original,
            question=None,
            cycle=1,
            cycle_limit=3,
            remaining_calls=4,
            guidance_ids=[],
        )
        self.assertEqual(decision["reopening_dependencies"], [original["reopening"], second])
        record = {
            "adaptive_schedule_version": "adaptive-schedule-v1",
            "status": "running",
            "cycle_limit": 3,
            "call_limit": 6,
            "calls_used": 2,
        }
        branch = {
            "strategy_id": "a",
            "status": "ended",
            "cycle": 1,
            "adaptive_schedule": decision,
        }
        a = {
            "dependency_key": "source",
            "dependency_outcome": "delivered",
            "condition_fingerprint": "new-a",
            "source_digest": "version-a",
            "artifact_id": "original-a",
        }
        b = {
            **a,
            "dependency_key": "source-b",
            "condition_fingerprint": "new-b",
            "source_digest": "version-b",
            "artifact_id": "original-b",
        }
        wire = {
            "strategy": {"id": "a"},
            "cycle": 2,
            "question": "Compare both exact originals",
        }
        for rows in ([a], [b], [a, {**b, "dependency_outcome": "inaccessible"}]):
            self.assertIsNone(
                evidence_reopening(
                    record,
                    branch,
                    {**wire, "context_retrieval_results": rows},
                    time_remaining=True,
                )
            )
        full_wire = {**wire, "context_retrieval_results": [b, a]}
        reopened = evidence_reopening(record, branch, full_wire, time_remaining=True)
        assert reopened is not None
        self.assertEqual(reopened["reopening_condition_fingerprints"], ["new-a", "new-b"])
        queued = {**branch, "status": "queued", "adaptive_schedule": reopened}
        self.assertIsNone(recheck_reopened_dispatch(queued, full_wire))
        reparked = recheck_reopened_dispatch(queued, {**wire, "context_retrieval_results": [a]})
        assert reparked is not None
        self.assertEqual(reparked["state"], "parked")
        self.assertEqual(reparked["reopening_dependencies"], decision["reopening_dependencies"])
        self.assertIsNone(
            evidence_reopening(
                record, {**branch, "adaptive_schedule": reparked}, full_wire, time_remaining=True
            )
        )

    def test_scheduler_admission_and_proposals_are_detached(self):
        decision = after_pair(
            checkpoint(), question=None, cycle=1, cycle_limit=3, remaining_calls=4, guidance_ids=[]
        )
        decision["rejected_preview_fingerprints"] = ["prior"]
        branch = {
            "strategy_id": "a",
            "status": "ended",
            "cycle": 1,
            "adaptive_schedule": decision,
        }
        record = {
            "adaptive_schedule_version": "adaptive-schedule-v1",
            "status": "running",
            "cycle_limit": 3,
            "call_limit": 6,
            "calls_used": 2,
            "strategy_runs": [branch],
        }
        before = json.dumps(record, sort_keys=True)
        admission = reopening_admission(record, branch, time_remaining=True)
        self.assertTrue(admission.eligible())
        with self.assertRaises(FrozenInstanceError):
            admission.remaining_calls = 0  # type: ignore[misc]
        with self.assertRaises(ValueError):
            ReopeningAdmission(True, True, False, False, True, False, True, 2, True, True)
        self.assertEqual(json.dumps(record, sort_keys=True), before)
        guidance = [{"intervention_id": "new", "text": "Fresh direction"}]
        reopened = human_reopening(record, branch, guidance, time_remaining=True)
        assert reopened is not None
        reopened["reopening"]["description"] = "different"
        reopened["basis_step_ids"].append("foreign")
        reopened["rejected_preview_fingerprints"].append("unseen")
        self.assertEqual(json.dumps(record, sort_keys=True), before)
        queued = {**branch, "status": "queued", "adaptive_schedule": reopened}
        queued_before = json.dumps(queued, sort_keys=True)
        reparked = recheck_reopened_dispatch(queued, {"strategy": {"id": "a"}, "cycle": 2})
        assert reparked is not None
        reparked["reopening"]["description"] = "another"
        reparked["observed_guidance_ids"].append("different")
        self.assertEqual(json.dumps(queued, sort_keys=True), queued_before)
        report = diagnostics(record)
        report["strategies"][0]["reopening"]["description"] = "unowned"
        self.assertEqual(json.dumps(record, sort_keys=True), before)
        record["calls_used"] = 6
        self.assertTrue(admission.eligible())
        self.assertFalse(reopening_admission(record, branch, time_remaining=True).eligible())

    def test_typed_reopening_policy_and_wire_contract(self):
        source = checkpoint()
        source["candidates"] = [
            {
                "candidate_id": "candidate",
                "question": "Test the source",
                "dependency": source["reopening"],
            }
        ]
        source["reviews"] = [{"candidate_id": "candidate", "disposition": "blocked"}]
        decision = after_pair(
            source, question=None, cycle=1, cycle_limit=3, remaining_calls=4, guidance_ids=[]
        )
        branch = {
            "strategy_id": "a",
            "status": "ended",
            "cycle": 1,
            "adaptive_schedule": decision,
        }
        record = {
            "adaptive_schedule_version": "adaptive-schedule-v1",
            "status": "running",
            "cycle_limit": 3,
            "call_limit": 6,
            "calls_used": 2,
            "strategy_runs": [branch],
        }
        before = json.dumps(record, sort_keys=True)
        admission = reopening_admission(record, branch, time_remaining=True)
        guidance = [{"intervention_id": "fresh", "text": "New direction"}]
        human = human_reopening_facts(admission, decision, guidance)
        human_proposal = propose_human_reopening(human)
        assert human_proposal is not None
        self.assertEqual(
            apply_reopening(decision, human_proposal),
            human_reopening(record, branch, guidance, time_remaining=True),
        )
        guidance[0]["intervention_id"] = "changed"
        self.assertEqual(human.authorized_ids, frozenset({"fresh"}))
        with self.assertRaises(FrozenInstanceError):
            human_proposal.reason = "forged"  # type: ignore[misc]
        with self.assertRaises(ValueError):
            HumanReopeningFacts(admission, frozenset(), frozenset({1}))  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            ReopeningProposal("fresh_targeted_human_guidance", intervention_ids=("unknown",))
        context = {
            "strategy": {"id": "a"},
            "cycle": 2,
            "question": "Test the source",
            "context_retrieval_results": [
                {
                    "dependency_key": "source",
                    "dependency_outcome": "delivered",
                    "condition_fingerprint": "new-condition",
                    "source_digest": "digest",
                    "passage_ids": ["passage"],
                }
            ],
        }
        facts = evidence_reopening_facts(admission, branch, context)
        assert facts is not None
        proposal = propose_evidence_reopening(facts)
        assert proposal is not None
        opened = apply_reopening(decision, proposal)
        self.assertEqual(opened, evidence_reopening(record, branch, context, time_remaining=True))
        queued = {**branch, "status": "queued", "adaptive_schedule": opened}
        wire = reopening_wire_facts(queued, context)
        assert wire is not None
        self.assertIsNone(propose_repark(wire))
        self.assertIsNone(recheck_reopened_dispatch(queued, context))
        context["context_retrieval_results"][0]["condition_fingerprint"] = "stale"
        self.assertEqual(facts.delivered_fingerprints, frozenset({"new-condition"}))
        self.assertEqual(wire.delivered_fingerprints, frozenset({"new-condition"}))
        stale = reopening_wire_facts(queued, context)
        assert stale is not None
        repark = propose_repark(stale)
        assert repark is not None
        self.assertEqual(apply_repark(opened, repark), recheck_reopened_dispatch(queued, context))
        self.assertEqual(repark.rejected_fingerprints, ("new-condition",))
        with self.assertRaises(ValueError):
            ReparkProposal("unknown_reopening_basis", ("invalid",))
        with self.assertRaises(ValueError):
            EvidenceReopeningFacts(
                admission,
                True,
                "Test the source",
                "condition",
                frozenset({"new-condition"}),
                frozenset(str(index) for index in range(129)),
                False,
                True,
            )
        self.assertEqual(json.dumps(record, sort_keys=True), before)

    def test_diagnostics_preserves_actual_pairs_and_unused_caps(self):
        record = {
            "status": "paused",
            "cycle_limit": 3,
            "call_limit": 12,
            "calls_used": 7,
            "obligation_curation_attempts": [{"attempt_status": "unknown"}],
            "strategy_runs": [
                {
                    "strategy_id": "a",
                    "status": "ended",
                    "artifacts": ["one"],
                    "adaptive_schedule": {"state": "parked"},
                },
                {
                    "strategy_id": "b",
                    "status": "ended",
                    "artifacts": ["two", "three"],
                    "adaptive_schedule": {"state": "exhausted"},
                },
            ],
        }
        result = diagnostics(record)
        self.assertEqual(result["completed_pairs"], 3)
        self.assertEqual(result["pair_ceiling"], 6)
        self.assertEqual(result["attempts_used"], 7)
        self.assertEqual(result["remaining_attempt_slots"], 5)
        self.assertEqual(result["auxiliary_attempts"], 1)
        self.assertEqual(
            [row["lifecycle"] for row in result["strategies"]], ["parked", "exhausted"]
        )
        self.assertIsNone(result["hard_budget"])
        self.assertFalse(result["redistribution"])

    def test_parked_terminal_cause_precedence_and_active_sibling(self):
        decision = after_pair(
            checkpoint(), question=None, cycle=1, cycle_limit=3, remaining_calls=4, guidance_ids=[]
        )
        branch = {
            "strategy_id": "a",
            "status": "ended",
            "cycle": 1,
            "adaptive_schedule": decision,
        }
        record = {
            "adaptive_schedule_version": "adaptive-schedule-v1",
            "status": "running",
            "cycle_limit": 3,
            "call_limit": 6,
            "calls_used": 2,
            "strategy_runs": [branch],
        }
        ledger = new_ledger(
            call_limit=1,
            input_token_limit=200_000,
            output_tokens_per_call=1000,
            cost_limit_usd=5.0,
            input_price_per_million=2.5,
            output_price_per_million=10.0,
        )
        reserve_before_dispatch(ledger, call_id="aux", request_body=b"{}")
        settle_after_response(ledger, call_id="aux", input_tokens=10, output_tokens=3)
        cases = (
            ({}, True, "adaptive_dependencies_parked", "paused"),
            ({"hard_budget_ledger": ledger}, True, "budget_limit_reached", "ended"),
            ({"hard_budget_ledger": ledger}, False, "time_limit_reached", "ended"),
            ({"calls_used": 5}, True, "turn_limit_reached", "ended"),
            ({"cycle_limit": 1}, True, "round_limit_reached", "ended"),
            ({"turn_limit_stop_requested": True}, True, "round_limit_reached", "ended"),
            (
                {"hard_budget_ledger": {**ledger, "blocked_reason": "unknown attempt"}},
                True,
                "budget_limit_reached",
                "paused",
            ),
        )
        for changes, time_remaining, code, status in cases:
            with self.subTest(code=code, changes=changes):
                candidate = {**record, **changes}
                before = json.dumps(candidate, sort_keys=True)
                result = parked_portfolio_disposition(candidate, time_remaining=time_remaining)
                assert result is not None
                self.assertEqual(result["termination_reason_code"], code)
                self.assertEqual(result["status"], status)
                self.assertEqual(json.dumps(candidate, sort_keys=True), before)
        for changes in (
            {"status": "stopped"},
            {"provider_usage_limited": True},
            {"strategy_runs": [branch, {"status": "queued"}]},
            {"strategy_runs": [branch, {"status": "failed"}]},
        ):
            self.assertIsNone(
                parked_portfolio_disposition({**record, **changes}, time_remaining=True)
            )

    def test_budget_diagnostics_retains_all_uncertain_liability(self):
        ledger = new_ledger(
            call_limit=7,
            input_token_limit=200_000,
            output_tokens_per_call=1000,
            cost_limit_usd=5.0,
            input_price_per_million=2.5,
            output_price_per_million=10.0,
        )

        def reserve(identifier, purpose):
            entry = reserve_before_dispatch(
                ledger, call_id=identifier, request_body=b"{}", allow_concurrent=True
            )
            entry["purpose"] = purpose
            return entry

        reserve("accepted", "research")
        settle_after_response(ledger, call_id="accepted", input_tokens=12, output_tokens=3)
        reserve("rejected", "research")
        settle_rejected(ledger, call_id="rejected")
        reserve("curation", "obligation_curation")
        mark_unknown(ledger, call_id="curation")
        abandon_unknown_curation(ledger, call_id="curation")
        reserve("supervisor", "supervisor")
        mark_unknown(ledger, call_id="supervisor")
        authorize_supervisor_recovery_after_unknown(ledger, call_id="supervisor")
        reserve("compiler", "reference_compiler")
        mark_unknown(ledger, call_id="compiler")
        authorize_reference_compiler_recovery_after_unknown(ledger, call_id="compiler")
        reserve("in-flight", "research")
        before = json.dumps(ledger, sort_keys=True)
        decision = after_pair(
            checkpoint(), question=None, cycle=1, cycle_limit=3, remaining_calls=8, guidance_ids=[]
        )
        branch = {
            "strategy_id": "a",
            "status": "ended",
            "cycle": 1,
            "adaptive_schedule": decision,
            "artifacts": ["saved"],
        }
        record = {
            "adaptive_schedule_version": "adaptive-schedule-v1",
            "status": "running",
            "cycle_limit": 3,
            "call_limit": 12,
            "calls_used": 4,
            "hard_budget_ledger": ledger,
            "strategy_runs": [branch],
        }
        report = diagnostics(record)["hard_budget"]
        self.assertEqual(report["calls_including_unknown"], 6)
        self.assertEqual(report["settled_calls"], 1)
        self.assertEqual(report["rejected_calls"], 1)
        self.assertEqual(report["reserved_calls"], 1)
        self.assertEqual(report["unknown_calls"], 3)
        self.assertEqual(report["remaining_call_slots"], 1)
        unknown = report["liability_by_status"]["unknown"]
        self.assertEqual(unknown["input_tokens_used_or_reserved"], 3 * (8192 + 2))
        self.assertEqual(unknown["output_tokens_used_or_reserved"], 3000)
        self.assertGreater(unknown["cost_usd_used_or_reserved"], 0)
        self.assertEqual(
            report["remaining_input_tokens"],
            ledger["input_token_limit"] - report["input_tokens_used_or_reserved"],
        )
        self.assertAlmostEqual(
            report["remaining_cost_bound_usd"],
            ledger["cost_limit_usd"] - report["cost_usd_used_or_reserved"],
        )
        self.assertEqual(json.dumps(ledger, sort_keys=True), before)
        self.assertIsNone(
            human_reopening(
                record,
                branch,
                [{"intervention_id": "new", "text": "New direction"}],
                time_remaining=True,
            )
        )


class ScheduleWireTests(unittest.IsolatedAsyncioTestCase):
    async def test_longitudinal_blocker_does_not_become_feasible_when_retrieval_is_silent(self):
        for scenario in (
            "unchanged",
            "changed",
            "administrative",
            "negative",
            "post_park",
            "mixed",
        ):
            with self.subTest(scenario=scenario):
                await self._exercise_longitudinal_blocker(scenario)

    async def test_grouped_older_dependencies_reopen_without_request_renewal(self):
        for scenario in ("grouped_restart", "grouped_omitted"):
            with self.subTest(scenario=scenario):
                await self._exercise_longitudinal_blocker(scenario)

    async def _exercise_longitudinal_blocker(self, scenario):
        async with AsyncExitStack() as cleanup:
            directory = cleanup.enter_context(TemporaryDirectory())
            # Drain asynchronous transcript writes before deleting the fixture.
            cleanup.push_async_callback(asyncio.to_thread, session_log.flush)
            path = Path(directory) / "longitudinal-blocker.sigma"
            view, strategy, credential, config = await setup(path)
            configure_role_only(path, cap=4)
            missing = (
                {"kind": "historical_query", "target": "cyclotomic discriminator"}
                if scenario == "changed"
                else {"kind": "historical_artifact", "target": "absent-source"}
            )
            grouped = scenario in {"grouped_restart", "grouped_omitted"}
            missing_requests = [missing]
            if grouped:
                missing_requests.append({"kind": "historical_artifact", "target": "absent-second"})
            targets = {row["target"] for row in missing_requests}
            blocked = "Check whether the original establishes the boundary"
            equivalent = "Determine whether the original establishes the boundary"
            first_alternative = "Calculate the first local recurrence value"
            second_alternative = "Calculate the second local recurrence value"
            new_test = "Test the distinct revised recurrence"
            calls = []
            source_rows = []
            crash_images = []
            omit_on_final = False
            original_select = sessions.select_requested_history
            original_save = sessions._save

            def select_history(requests, candidates, *, unavailable_history):
                # Exercise the real exact resolver and final wire; the test
                # fixture represents an authorized source becoming available.
                return original_select(
                    requests,
                    [*candidates, *(source_rows[:1] if omit_on_final else source_rows)],
                    unavailable_history=unavailable_history,
                )

            def save_then_interrupt(project_path, record):
                original_save(project_path, record)
                nonlocal omit_on_final
                if (
                    scenario in {"post_park", "grouped_restart", "grouped_omitted"}
                    and not crash_images
                    and source_rows
                    and record["status"] in {"running", "queued"}
                    and record["strategy_runs"][0].get("adaptive_schedule", {}).get("state")
                    == "reopened"
                ):
                    crash_images.append(sessions._read(str(path), record["id"]))
                    if scenario == "grouped_omitted":
                        # Source disappears at the actual authorization boundary
                        # after preview; do not fabricate a missing wire row.
                        omit_on_final = True
                    else:
                        raise asyncio.CancelledError

            async def handler(request):
                if str(request.url) != "https://api.openai.com/v1/responses":
                    raise ReplayMismatch("Unexpected provider endpoint")
                payload = json.loads(request.content)
                context = decode_context(payload["input"])
                role = payload["text"]["format"]["name"].removeprefix("research_")
                cycle = context["cycle"]
                if len(calls) >= 8 or (role, cycle) != (
                    ("investigator", "skeptic")[len(calls) % 2],
                    len(calls) // 2 + 1,
                ):
                    raise ReplayMismatch("Unexpected or duplicated role")
                self.assertEqual(context["strategy"]["id"], strategy.id)
                calls.append((role, cycle, context))
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                output["next_opportunities"] = []
                output["context_requests"] = []
                output["human_guidance_reviews"] = [
                    {
                        "intervention_id": guidance["intervention_id"],
                        "uptake": "considered",
                        "rationale": "Test the different finite recurrence without the source.",
                    }
                    for guidance in context.get("human_guidance", [])
                ]
                if role == "investigator" and cycle == 1:
                    output["context_requests"] = missing_requests
                    output["next_opportunities"] = [
                        {
                            "mode": "deepen",
                            "question": first_alternative,
                            "reason": "A local calculation needs no missing original",
                            "expected_progress": "A concrete recurrence value",
                            "dependency_request_id": None,
                        }
                    ]
                    if scenario == "changed":
                        output["claim"] = "A cyclotomic discriminator has a local consequence."
                        output["method"] = "Derive a cyclotomic discriminator."
                if role == "investigator" and cycle == 3 and scenario == "mixed":
                    saved = sessions._read(str(path), session_id)
                    output["context_requests"] = [
                        {"kind": "historical_artifact", "target": saved["artifacts"][0]["id"]}
                    ]
                if role == "investigator" and cycle == 3 and scenario == "negative":
                    output["claim"] = "At n=2, n squared is 4, disproving n squared equals n."
                    output["method"] = "Substitute n=2 and compare 4 with 2."
                    output["reasoning_steps"][0]["argument"] = "2 squared is 4, not 2."
                if role == "skeptic":
                    output["prior_opportunity_outcome"] = None
                    if cycle == 1:
                        retrievals = [
                            row
                            for row in context["context_retrieval_results"]
                            if row["target"] in targets
                        ]
                        self.assertEqual({row["target"] for row in retrievals}, targets)
                        self.assertTrue(
                            all(row["dependency_outcome"] != "delivered" for row in retrievals)
                        )
                        output["next_question"] = blocked
                        output["next_opportunities"] = [
                            {
                                "mode": "challenge",
                                "question": blocked,
                                "reason": "Requires the missing original",
                                "expected_progress": "Inspect the exact original",
                                "dependency_request_id": retrieval["request_id"],
                            }
                            for retrieval in retrievals
                        ]
                    elif cycle == 2:
                        output["next_question"] = second_alternative
                    elif cycle == 3:
                        output["next_question"] = equivalent
                        if scenario == "administrative":
                            output.update(
                                assessment="stop",
                                stop_reason="no_progress",
                                next_question="Defer until additional evidence is available",
                            )
                        elif scenario == "mixed":
                            available = next(
                                row
                                for row in context["context_retrieval_results"]
                                if row.get("dependency_outcome") == "delivered"
                            )
                            output["next_opportunities"] = [
                                {
                                    "mode": "challenge",
                                    "question": equivalent,
                                    "reason": "An additional source is now available",
                                    "expected_progress": "Compare both originals",
                                    "dependency_request_id": available["request_id"],
                                },
                                {
                                    "mode": "reframe",
                                    "question": new_test,
                                    "reason": "Distinct test needs neither original",
                                    "expected_progress": "A finite local result",
                                    "dependency_request_id": None,
                                },
                            ]
                        elif scenario == "post_park":
                            # Explicitly renew the exact request for the next slot.
                            # Carry-forward without a renewal belongs to #1090.
                            output["context_requests"] = [missing]
                        elif scenario == "negative":
                            output["solution_claim"] = "The local equality fails at n=2."
                            output["argument_summary"] = "Substitution yields 4 rather than 2."
                            output["negative_target"] = "strategy_claim"
                            output["negative_rationale"] = "The claimed equality fails at n=2."
                            output["next_opportunities"] = [
                                {
                                    "mode": "challenge",
                                    "question": new_test,
                                    "reason": "Investigate a distinct revised local claim",
                                    "expected_progress": "A new falsifiable finite test",
                                    "dependency_request_id": None,
                                }
                            ]
                    else:
                        output["next_question"] = ""
                return httpx.Response(200, json=provider_response(output))

            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
                        "SIGMA_RESEARCH_ITERATION_POLICY": "adaptive-v1",
                        "SIGMA_RESEARCH_SCHEDULE_POLICY": "adaptive-schedule-v1",
                        "SIGMA_RESEARCH_CONTEXT_POLICY": "targeted-v1",
                        "SIGMA_OBLIGATION_ATTENTION": "legacy-v1",
                    },
                ),
                synthetic_transport(credential, config, handler),
                patch.object(sessions, "select_requested_history", side_effect=select_history),
                patch.object(sessions, "_save", side_effect=save_then_interrupt),
            ):
                session = await sessions.start_session(
                    str(path), strategy.id, str(uuid4()), view.project.id, credential["identity"]
                )
                session_id = session["id"]
                await wait_for(path, session_id)
                final = sessions._read(str(path), session_id)
                expected_calls = 8 if scenario in ("changed", "negative", "mixed") else 6
                self.assertEqual(final["calls_used"], expected_calls)
                self.assertEqual(len(calls), expected_calls)
                self.assertEqual(final["supervisor_ceiling_calls"], 0)
                self.assertEqual(calls[2][2]["question"], first_alternative)
                self.assertEqual(calls[4][2]["question"], second_alternative)
                self.assertFalse(calls[4][2].get("context_retrieval_results"))
                if scenario != "mixed":
                    self.assertFalse(calls[5][2].get("context_retrieval_results"))
                self.assertEqual(len(final["artifacts"]), expected_calls // 2)
                third = final["artifacts"][2]
                adaptive = third["iteration_checkpoint"]["proposal"]["adaptive"]
                if scenario == "changed":
                    delivered = [
                        row
                        for row in calls[2][2]["context_retrieval_results"]
                        if row["target"] == missing["target"]
                    ]
                    self.assertTrue(delivered)
                    self.assertTrue(
                        all(row["dependency_outcome"] == "delivered" for row in delivered)
                    )
                    self.assertEqual(calls[6][2]["question"], equivalent)
                elif scenario == "mixed":
                    self.assertEqual(calls[6][2]["question"], new_test)
                    rows = calls[5][2]["context_retrieval_results"]
                    self.assertTrue(any(row["dependency_outcome"] == "delivered" for row in rows))
                    candidate = next(
                        row for row in adaptive["candidates"] if row["question"] == equivalent
                    )
                    initial = final["artifacts"][0]["iteration_checkpoint"]["proposal"]["adaptive"]
                    old = next(row for row in initial["candidates"] if row["question"] == blocked)
                    self.assertEqual(candidate["dependency"], old["dependency"])
                    self.assertEqual(
                        next(
                            row["disposition"]
                            for row in adaptive["reviews"]
                            if row["candidate_id"] == candidate["candidate_id"]
                        ),
                        "blocked",
                    )
                elif scenario == "negative":
                    self.assertEqual(calls[6][2]["question"], new_test)
                    self.assertIn("disproving", third["investigator_output"]["claim"])
                    self.assertEqual(third["strategy_review"]["assessment"], "productive")
                elif scenario == "administrative":
                    self.assertIsNone(adaptive["selected"])
                    self.assertEqual(
                        adaptive["unstructured_stop_disposition"], "administrative_no_progress"
                    )
                    self.assertEqual(third["adaptive_schedule"]["state"], "exhausted")
                    self.assertEqual(
                        third["skeptic_output"]["next_question"],
                        "Defer until additional evidence is available",
                    )
                else:
                    self.assertEqual(final["status"], "paused", final.get("message"))
                    self.assertEqual(
                        final["termination_reason_code"], "adaptive_dependencies_parked"
                    )
                    self.assertEqual(third["adaptive_schedule"]["state"], "parked")
                    self.assertEqual(adaptive["terminal_reason"], "evidence_unavailable")
                    self.assertEqual(third["adaptive_schedule"]["blocked_question"], equivalent)
                    initial = final["artifacts"][0]["iteration_checkpoint"]["proposal"]["adaptive"]
                    original = next(
                        row for row in initial["candidates"] if row["question"] == blocked
                    )
                    if grouped:
                        original_keys = {
                            row["dependency"]["dependency_id"]
                            for row in initial["candidates"]
                            if row["question"] == blocked
                        }
                        conditions = third["adaptive_schedule"]["reopening_dependencies"]
                        self.assertEqual(len(original_keys), 2)
                        self.assertEqual(
                            {row["dependency_id"] for row in conditions}, original_keys
                        )
                        self.assertFalse(third["skeptic_output"]["context_requests"])
                        self.assertFalse(third["investigator_output"]["context_requests"])
                    else:
                        self.assertEqual(
                            adaptive["reopening"]["dependency_id"],
                            original["dependency"]["dependency_id"],
                        )
                    # Re-read persisted state and use ordinary explicit Resume.
                    # No fabricated calls or accepted-pair replay on unchanged evidence.
                    await sessions.control_session(str(path), session_id, "resume")
                    await wait_for(path, session_id)
                    resumed = sessions._read(str(path), session_id)
                    self.assertEqual(len(calls), 6)
                    self.assertEqual(resumed["artifacts"], final["artifacts"])
                    self.assertEqual(resumed["steps"], final["steps"])
                    self.assertEqual(
                        resumed["hard_budget_ledger"]["calls"], final["hard_budget_ledger"]["calls"]
                    )
                    if scenario == "post_park" or grouped:
                        # Inject authorized originals at the candidate boundary;
                        # actual native retrieval determines final delivery.
                        for request in missing_requests:
                            source = deepcopy(resumed["artifacts"][0])
                            source["id"] = request["target"]
                            source["session_id"] = str(uuid4())
                            source["source_session_id"] = source["session_id"]
                            source_rows.append(("prior", source))
                            if grouped and len(source_rows) == 1:
                                await sessions.control_session(str(path), session_id, "resume")
                                await wait_for(path, session_id)
                                partial = sessions._read(str(path), session_id)
                                self.assertEqual(len(calls), 6)
                                self.assertEqual(partial["status"], "paused")
                                self.assertEqual(partial["artifacts"], resumed["artifacts"])
                                self.assertEqual(partial["steps"], resumed["steps"])
                                self.assertFalse(crash_images)
                        await sessions.control_session(str(path), session_id, "resume")
                        await wait_for(path, session_id)
                        self.assertEqual(len(crash_images), 1)
                        self.assertEqual(len(calls), 6)
                        if scenario == "grouped_omitted":
                            parked = sessions._read(str(path), session_id)
                            branch = parked["strategy_runs"][0]
                            self.assertEqual(branch["adaptive_schedule"]["state"], "parked")
                            self.assertEqual(
                                branch["adaptive_schedule"]["repark_reason"],
                                "evidence_not_in_final_wire",
                            )
                            self.assertEqual(parked["artifacts"], resumed["artifacts"])
                            self.assertEqual(parked["steps"], resumed["steps"])
                            self.assertEqual(parked["calls_used"], 6)
                            self.assertEqual(
                                parked["hard_budget_ledger"]["calls"],
                                resumed["hard_budget_ledger"]["calls"],
                            )
                            progress = research_slot_progress.project(parked)
                            assert progress is not None
                            self.assertEqual(progress["accepted"], 6)
                            self.assertEqual(progress["skipped"], progress["target"] - 6)
                            self.assertEqual(diagnostics(parked)["hard_budget"]["unknown_calls"], 0)
                            return
                        crash = crash_images[0]
                        self.assertEqual(crash["artifacts"], resumed["artifacts"])
                        self.assertEqual(crash["steps"], resumed["steps"])
                        self.assertEqual(
                            crash["hard_budget_ledger"]["calls"],
                            resumed["hard_budget_ledger"]["calls"],
                        )
                        original_save(str(path), crash)
                        recovered = sessions._recover(sessions._read(str(path), session_id))
                        self.assertEqual(recovered["status"], "paused")
                        self.assertEqual(
                            recovered["strategy_runs"][0]["adaptive_schedule"]["state"],
                            "reopened",
                        )
                    else:
                        await sessions.submit_intervention(
                            str(path),
                            session_id,
                            "priority",
                            "Test a different finite recurrence without the missing original.",
                            [strategy.id],
                            ["investigator"],
                        )
                    await sessions.control_session(str(path), session_id, "resume")
                    await wait_for(path, session_id)
                    final = sessions._read(str(path), session_id)
                    self.assertEqual(len(calls), 8)
                    self.assertEqual(final["calls_used"], 8)
                    self.assertEqual(final["artifacts"][:3], resumed["artifacts"])
                    if scenario == "post_park" or grouped:
                        wire = calls[6][2]
                        self.assertEqual(wire["question"], equivalent)
                        delivered = [
                            row
                            for row in wire["context_retrieval_results"]
                            if row["target"] in targets
                        ]
                        self.assertEqual({row["target"] for row in delivered}, targets)
                        self.assertTrue(
                            all(
                                row["dependency_outcome"] == "delivered"
                                and row.get("artifact_id") == row["target"]
                                and row.get("source_digest")
                                for row in delivered
                            )
                        )
                        self.assertTrue(
                            targets <= {row["id"] for row in wire["prior_session_findings"]}
                        )
                        if grouped:
                            initial_rows = calls[1][2]["context_retrieval_results"]
                            by_target = {row["target"]: row for row in initial_rows}
                            self.assertTrue(
                                all(
                                    row["request_id"] == by_target[row["target"]]["request_id"]
                                    and row["dependency_key"]
                                    == by_target[row["target"]]["dependency_key"]
                                    and row["condition_fingerprint"]
                                    != by_target[row["target"]]["condition_fingerprint"]
                                    for row in delivered
                                )
                            )
                            paired = [
                                row
                                for row in calls[7][2]["context_retrieval_results"]
                                if row["target"] in targets
                            ]
                            self.assertEqual(
                                {(row["target"], row["source_digest"]) for row in delivered},
                                {
                                    (row["target"], row["source_digest"])
                                    for row in paired
                                    if row["dependency_outcome"] == "delivered"
                                },
                            )
                    else:
                        self.assertTrue(calls[6][2]["human_guidance"])
                self.assertEqual(diagnostics(final)["hard_budget"]["unknown_calls"], 0)
                progress = research_slot_progress.project(final)
                assert progress is not None
                self.assertEqual(progress["accepted"], final["calls_used"])
                self.assertEqual(progress["skipped"], progress["target"] - progress["accepted"])

    async def test_parked_session_resumes_with_fresh_targeted_guidance(self):
        await self._run_reopening_case("guidance")

    async def test_parked_preflight_preserves_stop_and_hard_ceiling(self):
        for scenario in ("stop", "deadline", "budget", "round"):
            with self.subTest(scenario=scenario):
                await self._run_reopening_case(scenario)

    async def test_newly_committed_history_reopens_matching_dependency(self):
        await self._run_reopening_case("new_history")

    async def _run_reopening_case(self, scenario):
        async with AsyncExitStack() as cleanup:
            directory = cleanup.enter_context(TemporaryDirectory())
            # Drain asynchronous transcript writes before deleting the fixture.
            cleanup.push_async_callback(asyncio.to_thread, session_log.flush)
            path = Path(directory) / "parked.sigma"
            view, strategy, credential, config = await setup(path)
            configure_role_only(path)
            calls = []
            missing = (
                {"kind": "historical_query", "target": "cyclotomic discriminator"}
                if scenario == "new_history"
                else {"kind": "historical_artifact", "target": "absent-source"}
            )
            question = "Evaluate the missing historical artifact"

            async def handler(request):
                payload = json.loads(request.content)
                context = decode_context(payload["input"])
                role = payload["text"]["format"]["name"].removeprefix("research_")
                cycle = context["cycle"]
                calls.append((role, cycle, context))
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                output["next_opportunities"] = []
                output["context_requests"] = []
                output["human_guidance_reviews"] = [
                    {
                        "intervention_id": guidance["intervention_id"],
                        "uptake": "considered",
                        "rationale": "Use a different finite construction without the missing source.",
                    }
                    for guidance in context.get("human_guidance", [])
                ]
                if role == "investigator" and cycle == 1:
                    output["context_requests"] = [missing]
                    if scenario == "new_history":
                        output["claim"] = "A cyclotomic discriminator has a local consequence."
                        output["method"] = "Derive a cyclotomic discriminator."
                if role == "investigator" and cycle == 2 and scenario == "new_history":
                    delivered = [
                        item
                        for item in context["context_retrieval_results"]
                        if item["target"] == missing["target"]
                    ]
                    self.assertTrue(delivered)
                    self.assertTrue(
                        all(item["dependency_outcome"] == "delivered" for item in delivered)
                    )
                    self.assertEqual(context["question"], question)
                if role == "skeptic":
                    output["prior_opportunity_outcome"] = None
                    if cycle == 1:
                        result = next(
                            item
                            for item in context["context_retrieval_results"]
                            if item["target"] == missing["target"]
                        )
                        self.assertNotEqual(result["dependency_outcome"], "delivered")
                        output["next_question"] = question
                        output["context_requests"] = [missing]
                        output["next_opportunities"] = [
                            {
                                "mode": "acquire",
                                "question": question,
                                "reason": "The original source is necessary for this test",
                                "expected_progress": "A grounded source-specific test",
                                "dependency_request_id": result["request_id"],
                            }
                        ]
                    else:
                        output["next_question"] = ""
                return httpx.Response(200, json=provider_response(output))

            optional_evidence = AsyncMock(wraps=sessions._service_optional_role_evidence)
            optional_curation = AsyncMock(wraps=research_curation_service.service_optional_curation)

            def assert_reopening_did_not_start_optional_work():
                self.assertTrue(
                    any(
                        call.args[3:5] == ("investigator", 1)
                        for call in optional_evidence.await_args_list
                    )
                )
                self.assertFalse(
                    any(
                        call.args[3:5] == ("investigator", 2)
                        for call in optional_evidence.await_args_list
                    )
                )
                self.assertTrue(
                    any(call.args[3] == 1 for call in optional_curation.await_args_list)
                )
                self.assertFalse(
                    any(call.args[3] == 2 for call in optional_curation.await_args_list)
                )

            with (
                patch.object(sessions, "_service_optional_role_evidence", new=optional_evidence),
                patch.object(
                    research_curation_service, "service_optional_curation", new=optional_curation
                ),
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
                        "SIGMA_RESEARCH_ITERATION_POLICY": "adaptive-v1",
                        "SIGMA_RESEARCH_SCHEDULE_POLICY": "adaptive-schedule-v1",
                        "SIGMA_RESEARCH_CONTEXT_POLICY": "targeted-v1",
                        "SIGMA_OBLIGATION_ATTENTION": "legacy-v1",
                    },
                ),
                synthetic_transport(credential, config, handler),
            ):
                started = await sessions.start_session(
                    str(path),
                    strategy.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                )
                session_id = started["id"]
                await wait_for(path, session_id)
                parked = sessions._read(str(path), session_id)
                self.assertEqual(parked["supervisor_ceiling_calls"], 0)
                self.assertEqual(parked["call_limit"], 6)
                self.assertEqual(diagnostics(parked)["hard_budget"]["unknown_calls"], 0)
                if scenario == "new_history":
                    self.assertEqual(
                        [(role, cycle) for role, cycle, _ in calls],
                        [("investigator", 1), ("skeptic", 1), ("investigator", 2), ("skeptic", 2)],
                    )
                    self.assertEqual(len(parked["artifacts"]), 2)
                    self.assertEqual(parked["artifacts"][0]["adaptive_schedule"]["state"], "parked")
                    self.assertTrue(
                        any(event["kind"] == "iteration.reopened" for event in parked["events"])
                    )
                    self.assertEqual(
                        parked["strategy_runs"][0]["adaptive_schedule"]["state"], "exhausted"
                    )
                    assert_reopening_did_not_start_optional_work()
                    return
                self.assertEqual(parked["status"], "paused")
                self.assertEqual(parked["termination_reason_code"], "adaptive_dependencies_parked")
                public = sessions.get_session(str(path), session_id)
                report = public["adaptive_schedule_diagnostics"]
                self.assertEqual(report["completed_pairs"], 1)
                self.assertEqual(report["pair_ceiling"], 3)
                self.assertEqual(report["strategies"][0]["lifecycle"], "parked")
                self.assertIn("deferred, not resolved", public["next_step_guidance"])
                self.assertEqual(parked["strategy_runs"][0]["adaptive_schedule"]["state"], "parked")
                if scenario == "guidance":
                    self._assert_parked_projections(path, parked, public)
                self.assertEqual(
                    [(role, cycle) for role, cycle, _ in calls],
                    [("investigator", 1), ("skeptic", 1)],
                )
                if scenario in {"stop", "deadline", "budget", "round"}:
                    if scenario == "stop":
                        await sessions.control_session(str(path), session_id, "stop")
                        expected_code = None
                        expected_status = "stopped"
                    else:
                        # Inject a persisted scheduler boundary after the genuine pair.
                        # The preflight must not start a compiler or another role.
                        parked["status"] = "queued"
                        parked.pop("stopped_at", None)
                        if scenario == "deadline":
                            parked["deadline_at"] = "2000-01-01T00:00:00+00:00"
                            expected_code = "time_limit_reached"
                        elif scenario == "budget":
                            parked["hard_budget_ledger"]["call_limit"] = len(
                                parked["hard_budget_ledger"]["calls"]
                            )
                            expected_code = "budget_limit_reached"
                        else:
                            parked["turn_limit_stop_requested"] = True
                            expected_code = "round_limit_reached"
                        expected_status = "ended"
                        sessions._save(str(path), parked)
                        self.assertFalse(
                            await sessions._ensure_mandatory_dispatch_preflight(
                                session_id, str(path)
                            )
                        )
                    terminal = sessions._read(str(path), session_id)
                    self.assertEqual(terminal["status"], expected_status)
                    self.assertEqual(terminal.get("termination_reason_code"), expected_code)
                    self.assertEqual(terminal["artifacts"], parked["artifacts"])
                    self.assertEqual(terminal["steps"], parked["steps"])
                    self.assertEqual(terminal["hard_budget_ledger"], parked["hard_budget_ledger"])
                    self.assertEqual(len(calls), 2)
                    return
                # Reload the durable parked session through ordinary Resume.
                # No changed evidence or guidance: no additional research call.
                await sessions.control_session(str(path), session_id, "resume")
                await wait_for(path, session_id)
                self.assertEqual(len(calls), 2)
                unchanged = sessions._read(str(path), session_id)
                self.assertEqual(unchanged["status"], "paused")
                self.assertEqual(
                    unchanged["termination_reason_code"], "adaptive_dependencies_parked"
                )
                await sessions.submit_intervention(
                    str(path),
                    session_id,
                    "priority",
                    "Try a distinct finite construction without the missing source.",
                    [strategy.id],
                    ["investigator"],
                )
                os.environ["SIGMA_RESEARCH_SCHEDULE_POLICY"] = "legacy-v1"
                await sessions.control_session(str(path), session_id, "resume")
                await wait_for(path, session_id)
                final = sessions._read(str(path), session_id)

            self.assertEqual(final["adaptive_schedule_version"], "adaptive-schedule-v1")
            self.assertEqual(
                [(role, cycle) for role, cycle, _ in calls],
                [("investigator", 1), ("skeptic", 1), ("investigator", 2), ("skeptic", 2)],
            )
            self.assertEqual(len(final["artifacts"]), 2)
            self.assertEqual(final["artifacts"][0], parked["artifacts"][0])
            self.assertIn("distinct finite construction", calls[2][2]["human_guidance"][0]["text"])
            self.assertEqual(final["strategy_runs"][0]["adaptive_schedule"]["state"], "exhausted")
            self.assertNotEqual(
                final.get("termination_reason_code"), "adaptive_dependencies_parked"
            )
            assert_reopening_did_not_start_optional_work()

    def _assert_parked_projections(self, path, parked, public):
        entry = {
            "name": "Parked research",
            "project_path": str(path),
            "project_id": parked["project_id"],
            "session_id": parked["id"],
            "additional_calls": 0,
        }
        snapshot = research_batch._snapshot(entry)
        report = research_batch._report(snapshot)
        self.assertEqual(report["accepted_turns"], 2)
        self.assertEqual(report["target_turns"], 6)
        self.assertEqual(report["percent_complete"], 33)
        self.assertEqual(
            report["adaptive_schedule_diagnostics"], public["adaptive_schedule_diagnostics"]
        )
        self.assertFalse(report["batch_resume_supported"])
        self.assertNotIn("_record", report)
        with self.assertRaisesRegex(ProjectError, "outside the fixed 12-slot"):
            research_batch._validate_resume(snapshot)

        spec = path.parent / "batch.json"
        spec.write_text(json.dumps({"schema_version": 1, "projects": [entry]}))
        output, errors = io.StringIO(), io.StringIO()
        with (
            patch.object(research_batch, "load_local_config"),
            patch.object(research_batch, "control_session", new=AsyncMock()) as resume,
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            self.assertEqual(research_batch.run(str(spec), dry_run=True), 0)
            self.assertEqual(json.loads(output.getvalue())["projects"], [report])
            self.assertEqual(research_batch.run(str(spec)), 2)
            self.assertIn("outside the fixed 12-slot", errors.getvalue())
            resume.assert_not_awaited()
        self.assertEqual(sessions._read(str(path), parked["id"]), parked)

        package, _digest = papers._snapshot(str(path))
        source = next(
            row
            for row in package["sources"]
            if row["kind"] == "session" and row["data"]["id"] == parked["id"]
        )
        self.assertEqual(source["data"]["status"], "paused")
        self.assertEqual(source["data"]["termination_reason_code"], "adaptive_dependencies_parked")
        self.assertEqual(
            source["data"]["adaptive_schedule_diagnostics"],
            public["adaptive_schedule_diagnostics"],
        )
        artifacts = [row["data"] for row in package["sources"] if row["kind"] == "artifact"]
        self.assertEqual(
            [row["id"] for row in artifacts], [row["id"] for row in parked["artifacts"]]
        )
        notes = papers._research_completion_limitations(package)
        self.assertTrue(any("1 of 3 configured" in note for note in notes), notes)
        self.assertTrue(
            any("deferred directions are not resolved" in note for note in notes), notes
        )
        self.assertFalse(any("was not successfully completed" in note for note in notes), notes)

    async def test_rejected_obligation_recovers_without_losing_sibling_or_later_pairs(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "validation-recovery.sigma"
            view, first, credential, config = await setup(path)
            second = create_strategy(
                path, "Second", "Find a different consequence."
            ).project.strategies[-1]
            configure_role_only(path, cap=3)
            requests = []

            async def handler(request):
                payload = json.loads(request.content)
                context = decode_context(payload["input"])
                role = payload["text"]["format"]["name"].removeprefix("research_")
                strategy = context["strategy"]["id"]
                cycle = context["cycle"]
                slot = (strategy, role, cycle)
                repeated = slot in requests
                requests.append(slot)
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                output["next_opportunities"] = []
                affected = strategy == first.id and cycle == 1
                if role == "investigator" and affected:
                    output["reasoning_steps"] = []
                if role == "skeptic":
                    output["prior_opportunity_outcome"] = None
                    if cycle >= 2:
                        output["next_question"] = ""
                        if strategy == first.id:
                            output.update(
                                assessment="stop",
                                stop_reason="decisive_counterexample",
                                supporting_cycles=[2, 8],
                            )
                    self.assertEqual(
                        bool(context.get("retry_after_obligation_validation")),
                        affected and repeated,
                    )
                    if affected:
                        output["reasoning_assessments"] = []
                        current = context["evidence_catalog"]["current_investigator"]
                        self.assertFalse(current["closure_argument"])
                        output["obligation_reviews"] = [
                            {
                                "obligation_id": context["obligation_ledger"][0]["obligation_id"],
                                "status": "unresolved" if repeated else "addressed",
                                "basis_artifact_ids": [],
                                "basis_step_ids": [] if repeated else [current["step_id"]],
                                "rationale": "The supplied argument does not settle the obligation.",
                            }
                        ]
                properties = payload["text"]["format"]["schema"]["properties"]
                output = {
                    key: value for key, value in output.items() if key in properties or value != []
                }
                response = provider_response(output)
                response["id"] = f"adaptive-fixture-{len(requests)}"
                return httpx.Response(200, json=response)

            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
                        "SIGMA_RESEARCH_ITERATION_POLICY": "adaptive-v1",
                        "SIGMA_RESEARCH_SCHEDULE_POLICY": "adaptive-schedule-v1",
                        "SIGMA_OBLIGATION_ATTENTION": "legacy-v1",
                        "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
                    },
                ),
                synthetic_transport(credential, config, handler),
            ):
                started = await sessions.start_session(
                    str(path),
                    first.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                    strategy_ids=[first.id, second.id],
                )
                await wait_for(path, started["id"])
                saved = sessions._read(str(path), started["id"])
            self.assertEqual(saved["adaptive_schedule_version"], "adaptive-schedule-v1")
            self.assertEqual(saved["call_limit"], started["call_limit"])
            steps = saved["steps"]
            accepted = [
                (step["strategy_id"], step["role"], step["cycle"])
                for step in steps
                if step["status"] == "completed"
            ]
            expected = {
                (identifier, role, cycle)
                for identifier in (first.id, second.id)
                for role in ("investigator", "skeptic")
                for cycle in (1, 2)
            }
            self.assertEqual(set(accepted), expected)
            self.assertEqual(len(accepted), len(expected))
            failed = [step for step in steps if step["status"] == "failed"]
            self.assertEqual(failed, [])
            self.assertFalse(any(step.get("automatic_retry_of") for step in steps))
            affected_step = next(
                step
                for step in steps
                if (step["strategy_id"], step["role"], step["cycle"]) == (first.id, "skeptic", 1)
            )
            self.assertEqual(affected_step["output"]["ignored_obligation_review_count"], 1)
            self.assertEqual(affected_step["output"]["obligation_reviews"], [])
            self.assertEqual(len(requests), 8)
            self.assertEqual(set(requests), expected)
            self.assertEqual(saved["calls_used"], 8)
            self.assertEqual(len(saved["artifacts"]), 4)
            invalid = next(
                item
                for item in saved["artifacts"]
                if item["strategy_id"] == first.id and item["strategy_cycle"] == 2
            )
            self.assertEqual(invalid["invalid_supporting_cycles"], [8])
            self.assertEqual(invalid["skeptic_output"]["supporting_cycles"], [2, 8])
            self.assertNotEqual(invalid["coordinator_decision"], "stop_decisive_counterexample")
            self.assertNotEqual(invalid["objective_review"]["status"], "achieved")
            self.assertEqual(saved["tokens_used"], 1600)
            self.assertEqual(diagnostics(saved)["hard_budget"]["settled_calls"], 8)
            self.assertEqual(diagnostics(saved)["hard_budget"]["unknown_calls"], 0)

    async def test_extended_budget_stop_recovers_saved_opportunity(self):
        # Real native paired worker, settings and explicit Resume, with an
        # ended branch alongside a genuine scientifically exhausted sibling.
        for stopped, boundary in (
            (False, "normal"),
            (True, "normal"),
            (True, "interrupted"),
            (True, "cost"),
            (True, "input"),
            (True, "slots"),
        ):
            with self.subTest(stopped=stopped, boundary=boundary):
                await self._exercise_extended_budget_stop(stopped, boundary)

    async def _exercise_extended_budget_stop(self, stopped, boundary):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "extension.sigma"
            with patch(
                "sigma.global_research_settings._path",
                return_value=Path(directory) / "research-settings.json",
            ):
                view, first, credential, config = await setup(path)
                second = create_strategy(
                    path, "Second", "Test a separate construction."
                ).project.strategies[-1]
                configure_role_only(path, cap=2)
                seen = []
                supervisor_calls = []
                crash_images = []
                uncertain_id = ""
                unknown = None
                replacement = None
                needed = 0

                async def handler(request):
                    payload = json.loads(request.content)
                    if "text" not in payload:
                        supervisor_calls.append(True)
                        return httpx.Response(
                            200,
                            json={
                                "model": config["model"],
                                "status": "completed",
                                "output": [
                                    {
                                        "type": "message",
                                        "content": [
                                            {"type": "output_text", "text": SUPERVISOR_RESPONSE}
                                        ],
                                    }
                                ],
                                "usage": {"input_tokens": 120, "output_tokens": 80},
                            },
                        )
                    context = decode_context(payload["input"])
                    role = payload["text"]["format"]["name"].removeprefix("research_")
                    sid, cycle = context["strategy"]["id"], context["cycle"]
                    seen.append((sid, role, cycle))
                    if (
                        boundary == "interrupted"
                        and (sid, role, cycle) == (first.id, "investigator", 3)
                        and not crash_images
                    ):
                        crash_images.append(sessions._read(str(path), identifier))
                        raise asyncio.CancelledError
                    output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                    output["next_opportunities"] = []
                    if role == "skeptic":
                        output["prior_opportunity_outcome"] = None
                        output["next_question"] = (
                            "Compare a finite recurrence with its distinct dual construction."
                            if sid == first.id and cycle == 1
                            else "Check the inverse mapping for a boundary counterexample."
                            if sid == first.id and cycle == 2
                            else "Check an independent finite parity invariant."
                            if sid == first.id and cycle == 3 and boundary == "interrupted"
                            else ""
                        )
                    return httpx.Response(200, json=provider_response(output))

                with (
                    patch.dict(
                        os.environ,
                        {
                            "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
                            "SIGMA_RESEARCH_ITERATION_POLICY": "adaptive-v1",
                            "SIGMA_RESEARCH_SCHEDULE_POLICY": "adaptive-schedule-v1",
                            "SIGMA_OBLIGATION_ATTENTION": "legacy-v1",
                            "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
                        },
                    ),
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
                    synthetic_transport(credential, config, handler),
                ):
                    started = await sessions.start_session(
                        str(path),
                        first.id,
                        str(uuid4()),
                        view.project.id,
                        credential["identity"],
                        strategy_ids=[first.id, second.id],
                    )
                    identifier = started["id"]
                    await wait_for(path, identifier)
                    before = sessions._read(str(path), identifier)
                    self.assertEqual(before["strategy_runs"][0]["cycle"], 2)
                    self.assertEqual(
                        before["strategy_runs"][0]["adaptive_schedule"]["state"],
                        "budget_exhausted",
                    )
                    self.assertEqual(
                        before["strategy_runs"][1]["adaptive_schedule"]["state"], "exhausted"
                    )
                    if stopped:
                        # Reconstruct a sanitized legacy stopped checkpoint:
                        # completed pairs and terminal sibling metadata are unchanged.
                        sessions._save(str(path), {**before, "status": "stopped"})
                    updated = await sessions.update_session_configuration(
                        str(path),
                        identifier,
                        {**sessions._public(before)["session_settings"], "turn_limit": 3},
                    )
                    self.assertEqual(updated["cycle_limit"], 3)
                    self.assertEqual(updated["protocol_slot_progress"]["accepted"], 6)
                    self.assertEqual(updated["protocol_slot_progress"]["skipped"], 4)
                    checkpoint = sessions._read(str(path), identifier)
                    branch = checkpoint["strategy_runs"][0]
                    decision = reassess_budget_stop(checkpoint, branch)
                    assert decision is not None
                    self.assertEqual(decision["state"], "continue")
                    denied = {
                        "id": str(uuid4()),
                        "strategy_id": first.id,
                        "role": "investigator",
                        "cycle": 3,
                        "status": "failed",
                        "failure_kind": "budget_denied",
                        "attempt_status": "not_dispatched",
                        "provider_input_audit": {"status": "prepared_before_dispatch"},
                    }
                    checkpoint["steps"].append(denied)
                    decision = reassess_budget_stop(checkpoint, branch)
                    assert decision is not None
                    self.assertFalse(decision["requires_protocol_recovery"])
                    plan, error = sessions._protocol_completion_recovery_plan(checkpoint)
                    self.assertIsNone(error)
                    assert plan is not None
                    self.assertEqual(
                        plan["branches"][0]["budget_extension"]["question"], decision["question"]
                    )
                    uncertain = deepcopy(checkpoint)
                    uncertain["steps"][-1].update(
                        status="interrupted",
                        failure_kind="transport_interrupted",
                        attempt_status="unknown",
                        provider_input_audit={"status": "call_interrupted_dispatch_unknown"},
                    )
                    plan, error = sessions._protocol_completion_recovery_plan(uncertain)
                    self.assertIsNone(error)
                    assert plan is not None
                    self.assertEqual(
                        plan["branches"][0]["recovery_context"]["prior_attempt_ids"], [denied["id"]]
                    )
                    self.assertTrue(
                        plan["branches"][0]["budget_extension"]["requires_protocol_recovery"]
                    )
                    if boundary in {"cost", "input", "slots"}:
                        # A saved historical extension is not permission to
                        # run auxiliary compilation when no full pair can fit.
                        denied_record = sessions._read(str(path), identifier)
                        ledger = denied_record["hard_budget_ledger"]
                        budget = diagnostics(denied_record)["hard_budget"]
                        if boundary == "cost":
                            ledger["cost_limit_usd"] = (
                                budget["cost_usd_used_or_reserved"] + 0.000001
                            )
                        elif boundary == "input":
                            ledger["input_token_limit"] = (
                                budget["input_tokens_used_or_reserved"] + 8193
                            )
                        else:
                            ledger["call_limit"] = budget["calls_including_unknown"] + 1
                            denied_record["call_limit"] = denied_record["calls_used"] + 1
                        sessions._save(str(path), denied_record)
                        prior_requests = len(seen) + len(supervisor_calls)
                        with (
                            patch.object(
                                sessions,
                                "_ensure_supplied_evidence_compilation",
                                new=AsyncMock(return_value=True),
                            ) as supplied,
                            patch.object(
                                sessions,
                                "_ensure_reference_compilation",
                                new=AsyncMock(return_value=True),
                            ) as reference,
                        ):
                            try:
                                await sessions.control_session(str(path), identifier, "resume")
                            except ProjectError:
                                pass
                            else:
                                await wait_for(path, identifier)
                            supplied.assert_not_awaited()
                            reference.assert_not_awaited()
                        denied_final = sessions._read(str(path), identifier)
                        self.assertEqual(len(seen) + len(supervisor_calls), prior_requests)
                        self.assertEqual(denied_final["artifacts"], before["artifacts"])
                        self.assertEqual(
                            denied_final["hard_budget_ledger"]["calls"], ledger["calls"]
                        )
                        return

                    await sessions.control_session(str(path), identifier, "resume")
                    await wait_for(path, identifier)
                    if boundary == "interrupted":
                        self.assertEqual(len(crash_images), 1)
                        crash = crash_images[0]
                        uncertain_step = crash["steps"][-1]
                        self.assertEqual(uncertain_step["status"], "running")
                        self.assertEqual(uncertain_step["role"], "investigator")
                        self.assertEqual(uncertain_step["cycle"], 3)
                        sessions._save(str(path), crash)
                        recovered = sessions._recover(sessions._read(str(path), identifier))
                        uncertain_id = uncertain_step["id"]
                        unknown = next(
                            item
                            for item in recovered["hard_budget_ledger"]["calls"]
                            if item["call_id"] == uncertain_id
                        )
                        self.assertEqual(unknown["status"], "unknown")
                        self.assertEqual(recovered["artifacts"], before["artifacts"])
                        self.assertEqual(
                            recovered["hard_budget_ledger"]["blocked_reason"],
                            "Provider call outcome or usage is unknown",
                        )
                        plan, error = sessions._protocol_completion_recovery_plan(recovered)
                        self.assertIsNone(error)
                        assert plan is not None
                        self.assertIn(
                            uncertain_id,
                            plan["branches"][0]["recovery_context"]["prior_attempt_ids"],
                        )
                        needed = max(
                            0,
                            plan["required_calls"]
                            - (recovered["call_limit"] - recovered["calls_used"]),
                        )
                        incorrect = 1 if needed == 0 else 0
                        prior_requests = len(seen) + len(supervisor_calls)
                        with self.assertRaises(ProjectError):
                            await sessions.control_session(
                                str(path), identifier, "repair", additional_calls=incorrect
                            )
                        self.assertEqual(len(seen) + len(supervisor_calls), prior_requests)
                        self.assertEqual(
                            sessions._read(str(path), identifier)["hard_budget_ledger"],
                            recovered["hard_budget_ledger"],
                        )
                        await sessions.control_session(
                            str(path), identifier, "repair", additional_calls=needed
                        )
                        await wait_for(path, identifier)
                    final = sessions._read(str(path), identifier)
                    if boundary == "interrupted":
                        final_unknown = next(
                            item
                            for item in final["hard_budget_ledger"]["calls"]
                            if item["call_id"] == uncertain_id
                        )
                        self.assertEqual(final_unknown, unknown)
                        replacement = next(
                            step
                            for step in final["steps"]
                            if step["strategy_id"] == first.id
                            and step["role"] == "investigator"
                            and step["cycle"] == 3
                            and step["status"] == "completed"
                        )
                        self.assertNotEqual(replacement["id"], uncertain_id)
                        self.assertEqual(final["calls_used"], len(seen) + len(supervisor_calls))
                        # The existing roster is settled; the later explicit
                        # Resume authorizes a new turn, not a replay of turn 3.
                        plan, error = sessions._protocol_completion_recovery_plan(final)
                        self.assertIsNone(plan)
                        self.assertEqual(
                            error, "No missing configured Investigator/Skeptic turns remain."
                        )
                    self.assertEqual(
                        seen[-2:], [(first.id, "investigator", 3), (first.id, "skeptic", 3)]
                    )
                    self.assertEqual(len(seen), 9 if boundary == "interrupted" else 8)
                    self.assertEqual(len(set(seen)), 8)
                    self.assertEqual(final["artifacts"][:3], before["artifacts"])
                    self.assertEqual(final["steps"][:6], before["steps"])
                    self.assertEqual(
                        final["call_limit"],
                        updated["call_limit"] + (needed if boundary == "interrupted" else 0),
                    )
                    self.assertEqual(
                        final["strategy_runs"][1]["adaptive_schedule"],
                        before["strategy_runs"][1]["adaptive_schedule"],
                    )
                    self.assertEqual(
                        final["strategy_runs"][1]["artifacts"],
                        before["strategy_runs"][1]["artifacts"],
                    )
                    progress = sessions.get_session(str(path), identifier)["protocol_slot_progress"]
                    self.assertEqual(
                        (progress["accepted"], progress["skipped"], progress["unstarted"]),
                        (8, 4, 0),
                    )
                    self.assertEqual(progress["resolved"], progress["target"])

                    if boundary == "interrupted":
                        # A successfully authorized replacement must not make
                        # its historical unknown liability disappear, nor
                        # permanently block subsequent authorized new work.
                        at_three = sessions._read(str(path), identifier)
                        self.assertEqual(
                            sessions._reconciled_unknown_role_ids(at_three), {uncertain_id}
                        )
                        without_proof = deepcopy(at_three)
                        for step in without_proof["steps"]:
                            step.pop("protocol_recovery_authorized_unknown_ids", None)
                        self.assertEqual(
                            sessions._reconciled_unknown_role_ids(without_proof), set()
                        )
                        old_steps = deepcopy(at_three["steps"])
                        old_artifacts = deepcopy(at_three["artifacts"])
                        old_calls = deepcopy(at_three["hard_budget_ledger"]["calls"])
                        old_requests = list(seen)
                        old_supervisors = len(supervisor_calls)
                        old_call_count = at_three["calls_used"]
                        self.assertEqual(
                            at_three["strategy_runs"][0]["adaptive_schedule"]["state"],
                            "budget_exhausted",
                        )
                        # A recipient clone is a different billing boundary:
                        # independent import forces a provider rebind, even
                        # for the same nominal API-key transport. Unknown
                        # reservations must never transfer to that recipient.
                        bundle = json.loads(project_transfer.export_project(path))
                        imported = Path(directory) / "reconciled-unknown.sigma"
                        project_transfer.import_project(bundle, imported)
                        cloned = sessions._all(str(imported))[0]
                        self.assertNotEqual(cloned["id"], identifier)
                        self.assertTrue(cloned["imported_via_bundle"])
                        self.assertEqual(cloned["hard_budget_ledger"]["calls"], old_calls)
                        await sessions.update_session_configuration(
                            str(imported),
                            cloned["id"],
                            {**cloned["session_settings"], "turn_limit": 4},
                        )
                        with self.assertRaisesRegex(
                            ProjectError, "Cannot change provider transport"
                        ):
                            await sessions.control_session(str(imported), cloned["id"], "resume")
                        self.assertEqual(seen, old_requests)
                        self.assertEqual(len(supervisor_calls), old_supervisors)
                        self.assertEqual(
                            sessions._read(str(imported), cloned["id"])["hard_budget_ledger"][
                                "calls"
                            ],
                            old_calls,
                        )
                        # Restore the original project at its original path
                        # from the same portable checkpoint. This is not a
                        # recipient clone or a rebind. Retain the synthetic
                        # source directory as a separate backup.
                        path.rename(Path(directory) / "extension-original.backup")
                        project_transfer.import_project(bundle, path, independent=False)
                        restored = sessions._read(str(path), identifier)
                        self.assertEqual(restored["id"], at_three["id"])
                        self.assertEqual(restored["project_id"], at_three["project_id"])
                        self.assertEqual(restored["identity_hash"], at_three["identity_hash"])
                        self.assertFalse(restored.get("imported_via_bundle", False))
                        self.assertEqual(restored["hard_budget_ledger"]["calls"], old_calls)
                        restored_steps = deepcopy(restored["steps"])
                        restored_artifacts = deepcopy(restored["artifacts"])
                        self.assertEqual(
                            [step["id"] for step in restored_steps],
                            [step["id"] for step in old_steps],
                        )
                        self.assertEqual(
                            [artifact["id"] for artifact in restored_artifacts],
                            [artifact["id"] for artifact in old_artifacts],
                        )
                        fourth = await sessions.update_session_configuration(
                            str(path),
                            identifier,
                            {**restored["session_settings"], "turn_limit": 4},
                        )
                        self.assertEqual(fourth["cycle_limit"], 4)
                        with (
                            patch.object(
                                sessions,
                                "auth_context",
                                new=AsyncMock(
                                    return_value={
                                        **credential,
                                        "identity": "different-fixture-account",
                                    }
                                ),
                            ),
                            self.assertRaisesRegex(
                                ProjectError, "Cannot change provider transport"
                            ),
                        ):
                            await sessions.control_session(str(path), identifier, "resume")
                        self.assertEqual(seen, old_requests)
                        self.assertEqual(len(supervisor_calls), old_supervisors)
                        self.assertEqual(
                            sessions._read(str(path), identifier)["hard_budget_ledger"]["calls"],
                            old_calls,
                        )
                        # Ordinary Resume: no new repair or replacement
                        # authorization for the previously reconciled call.
                        await sessions.control_session(str(path), identifier, "resume")
                        await wait_for(path, identifier)
                        continued = sessions._read(str(path), identifier)
                        self.assertEqual(
                            seen[len(old_requests) :],
                            [(first.id, "investigator", 4), (first.id, "skeptic", 4)],
                        )
                        self.assertEqual(seen[: len(old_requests)], old_requests)
                        self.assertEqual(
                            continued["calls_used"],
                            old_call_count + 2 + len(supervisor_calls) - old_supervisors,
                        )
                        self.assertEqual(continued["call_limit"], fourth["call_limit"])
                        self.assertEqual(continued["steps"][: len(restored_steps)], restored_steps)
                        self.assertEqual(
                            continued["artifacts"][: len(restored_artifacts)], restored_artifacts
                        )
                        self.assertEqual(
                            continued["hard_budget_ledger"]["calls"][: len(old_calls)],
                            old_calls,
                        )
                        retained_unknown = next(
                            item
                            for item in continued["hard_budget_ledger"]["calls"]
                            if item["call_id"] == uncertain_id
                        )
                        self.assertEqual(retained_unknown, unknown)
                        self.assertEqual(retained_unknown["status"], "unknown")
                        progress = sessions.get_session(str(path), identifier)[
                            "protocol_slot_progress"
                        ]
                        self.assertEqual(
                            (progress["accepted"], progress["skipped"], progress["unstarted"]),
                            (10, 6, 0),
                        )
                        self.assertEqual(progress["resolved"], 16)
                        self.assertEqual(progress["unknown"], 0)
                        accepted_ids = [
                            step["id"]
                            for step in continued["steps"]
                            if step["status"] == "completed"
                        ]
                        assert replacement is not None
                        self.assertIn(replacement["id"], accepted_ids)
                        self.assertNotIn(uncertain_id, accepted_ids)
                        self.assertEqual(len(set(accepted_ids)), 10)
                        self.assertEqual(len(accepted_ids), 10)
                        self.assertEqual(diagnostics(continued)["hard_budget"]["unknown_calls"], 1)

    async def test_fresh_eight_and_imported_historical_extension_fresh(self):
        await self._exercise_historical_extension("fresh")

    async def test_fresh_eight_and_imported_historical_extension_productive(self):
        await self._exercise_historical_extension("productive")

    async def test_fresh_eight_and_imported_historical_extension_scientific_exhaustion(self):
        await self._exercise_historical_extension("scientific_exhaustion")

    async def test_fresh_eight_and_imported_historical_extension_all_exhausted(self):
        await self._exercise_historical_extension("all_exhausted")

    async def _exercise_historical_extension(self, scenario):
        # All accepted pairs and Supervisor reviews are generated by the real
        # worker against a benign provider-free transport. The three earlier
        # known rejections and historical 90-attempt high-water mark are
        # explicitly reconstructed fixture metadata, not private export data.
        async with AsyncExitStack() as cleanup:
            directory = cleanup.enter_context(TemporaryDirectory())
            cleanup.enter_context(
                patch(
                    "sigma.global_research_settings._path",
                    return_value=Path(directory) / "research-settings.json",
                )
            )
            # Research workers settle before assertions, but transcript writes
            # are queued independently. Drain them before deleting the fixture.
            cleanup.push_async_callback(asyncio.to_thread, session_log.flush)
            path = Path(directory) / "history.sigma"
            view, first, credential, config = await setup(path)
            second = create_strategy(
                path, "Second", "Inspect a finite mapping."
            ).project.strategies[-1]
            third = create_strategy(
                path, "Third", "Compare a different finite construction."
            ).project.strategies[-1]
            ids = [first.id, second.id, third.id]
            fresh = scenario == "fresh"
            exhausted = scenario == "scientific_exhaustion"
            all_exhausted = scenario == "all_exhausted"
            cap = 8 if fresh else 6
            configure_role_only(path, cap=cap)
            seen = []
            supervisors = []
            questions = [
                "Test the inverse mapping.",
                "Compare the finite recurrence to a dual construction.",
                "Check the boundary counterexample.",
                "Inspect the independent parity invariant.",
                "Derive the alternate finite enumeration.",
                "Test a nontrivial composition of the two maps.",
                "Check the exceptional degenerate input.",
                "Examine the remaining coefficient identity.",
                "Test the separate finite symmetry invariant.",
                "Compare two independent enumerations of the boundary set.",
            ]

            async def handler(request):
                payload = json.loads(request.content)
                if "text" not in payload:
                    supervisors.append(True)
                    return httpx.Response(
                        200,
                        json={
                            "model": config["model"],
                            "status": "completed",
                            "output": [
                                {
                                    "type": "message",
                                    "content": [
                                        {"type": "output_text", "text": SUPERVISOR_RESPONSE}
                                    ],
                                }
                            ],
                            "usage": {"input_tokens": 120, "output_tokens": 80},
                        },
                    )
                context = decode_context(payload["input"])
                role = payload["text"]["format"]["name"].removeprefix("research_")
                sid, cycle = context["strategy"]["id"], context["cycle"]
                slot = (sid, role, cycle)
                self.assertNotIn(slot, seen, "Accepted role was replayed")
                seen.append(slot)
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                output["next_opportunities"] = []
                if role == "skeptic":
                    output["prior_opportunity_outcome"] = None
                    output["next_question"] = (
                        ""
                        if cycle >= 6 and (all_exhausted or (exhausted and sid == third.id))
                        else questions[cycle - 1]
                    )
                return httpx.Response(200, json=provider_response(output))

            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
                        "SIGMA_RESEARCH_ITERATION_POLICY": "adaptive-v1",
                        "SIGMA_RESEARCH_SCHEDULE_POLICY": "adaptive-schedule-v1",
                        "SIGMA_OBLIGATION_ATTENTION": "legacy-v1",
                        "SIGMA_REFERENCE_COMPILATION_ENABLED": "false",
                    },
                ),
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
                synthetic_transport(credential, config, handler),
            ):
                started = await sessions.start_session(
                    str(path),
                    first.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                    strategy_ids=ids,
                    session_settings={"turn_limit": cap, "supervisor_mode": "none"},
                )
                identifier = started["id"]
                await wait_for(path, identifier, timeout_seconds=30)
                before = sessions._read(str(path), identifier)
                self.assertEqual(before["calls_used"], 9 * cap)
                self.assertEqual(before["call_limit"], 9 * cap)
                self.assertEqual(len(seen), 6 * cap)
                self.assertEqual(len(supervisors), 3 * cap)
                self.assertEqual(len(before["artifacts"]), 3 * cap)
                if not fresh:
                    history = sessions._read(str(path), identifier)
                    # Reconstruct a previously authorized 90-attempt ceiling
                    # and three metered earlier rejections. No live path is
                    # permitted to invent that authorization or those calls.
                    history["call_limit"] = 90
                    history["call_ceiling_cycles"] = 10
                    history["supervisor_ceiling_calls"] = 30
                    history.setdefault("call_limit_adjustments", []).append(
                        {
                            "from": 54,
                            "to": 90,
                            "additional_calls": 36,
                            "purpose": "synthetic historical authorization",
                        }
                    )
                    ledger = history["hard_budget_ledger"]
                    increase_call_limit(ledger, 90)
                    for sid in ids:
                        rejected = {
                            "id": str(uuid4()),
                            "strategy_id": sid,
                            "role": "skeptic",
                            "cycle": 1,
                            "status": "failed",
                            "failure_kind": "response_invalid",
                            "attempt_status": "usage_estimated",
                            "hard_budget_status": "settled",
                            "token_usage_status": "reported",
                            "token_usage": {"input_tokens": 120, "output_tokens": 80},
                            "provider_input_audit": {"status": "provider_response_invalid"},
                        }
                        reserve_before_dispatch(
                            ledger, call_id=rejected["id"], request_body=b"synthetic rejection"
                        )
                        settle_after_response(
                            ledger, call_id=rejected["id"], input_tokens=120, output_tokens=80
                        )
                        history["steps"].insert(0, rejected)
                        history["calls_used"] += 1
                        next(run for run in history["strategy_runs"] if run["strategy_id"] == sid)[
                            "calls_used"
                        ] += 1
                    sessions._refresh_token_accounting(history)
                    history["status"] = "stopped"
                    history["termination_reason_code"] = "round_limit_reached"
                    sessions._save(str(path), history)
                    self.assertEqual(history["calls_used"], 57)
                    self.assertEqual(len(history["steps"]), 39)
                    self.assertEqual(len(history["supervisor_reviews"]), 18)
                    print(f"HISTORICAL_EXTENSION {scenario} turn=6 accepted=36 attempts=57")
                    # Actual portable bundle import into a new project; the
                    # saved historical session has no running worker to replay.
                    imported = Path(directory) / "restored.sigma"
                    project_transfer.import_project(
                        json.loads(project_transfer.export_project(path)), imported
                    )
                    path = imported
                    restored = sessions._all(str(path))[0]
                    identifier = restored["id"]
                    snapshot = sessions.get_session(str(path), identifier)
                    progress = snapshot["protocol_slot_progress"]
                    self.assertEqual((progress["accepted"], progress["unstarted"]), (36, 0))
                    self.assertEqual(progress["target"], 36)
                    self.assertEqual(snapshot["calls_used"], 57)
                    attempts = snapshot["protocol_attempt_progress"]
                    self.assertEqual(attempts["role_attempts"], 39)
                    self.assertEqual(attempts["failed_role_attempts"], 3)
                    self.assertEqual(attempts["supervisor_attempts"], 18)
                    self.assertEqual(len(restored["hard_budget_ledger"]["calls"]), 57)
                    final = restored
                    for turn in (7, 8):
                        previous = deepcopy(final)
                        saved_ids = [step["id"] for step in previous["steps"]]
                        saved_artifacts = deepcopy(previous["artifacts"])
                        saved_ledger = deepcopy(previous["hard_budget_ledger"]["calls"])
                        updated = await sessions.update_session_configuration(
                            str(path),
                            identifier,
                            {**previous["session_settings"], "turn_limit": turn},
                        )
                        self.assertEqual(updated["cycle_limit"], turn)
                        self.assertEqual(updated["call_limit"], 90)
                        if turn == 7:
                            # The historical terminal clock exists, but the old
                            # lifecycle omitted stopped_at. Inactive time is
                            # not authorization for new active execution time.
                            historical = sessions._read(str(path), identifier)
                            terminal = datetime.now(UTC) - timedelta(hours=2)
                            started = terminal - timedelta(minutes=20)
                            historical.update(
                                status="ended",
                                created_at=started.isoformat(),
                                started_at=started.isoformat(),
                                updated_at=terminal.isoformat(),
                                deadline_at=(terminal + timedelta(seconds=138)).isoformat(),
                                observability_clock={
                                    "version": 1,
                                    "active_seconds": 1200.0,
                                    "active_since": None,
                                    "active_uncertain": False,
                                    "inactive_since": terminal.isoformat(),
                                    "terminal_at": terminal.isoformat(),
                                },
                            )
                            historical.pop("stopped_at", None)
                            sessions._save(str(path), historical)
                        await sessions.control_session(str(path), identifier, "resume")
                        await wait_for(path, identifier, timeout_seconds=45)
                        final = sessions._read(str(path), identifier)
                        checkpoint = sessions.get_session(str(path), identifier)
                        progress = checkpoint["protocol_slot_progress"]
                        continuing = 0 if all_exhausted else (2 if exhausted else 3)
                        expected_roles = 36 + 2 * continuing * (turn - 6)
                        expected_supervisors = expected_roles // 2
                        expected_attempts = expected_roles + expected_supervisors + 3
                        self.assertEqual(progress["accepted"], expected_roles)
                        self.assertEqual(progress["target"], 6 * turn)
                        self.assertEqual(progress["skipped"], 6 * turn - expected_roles)
                        self.assertEqual(progress["resolved"], 6 * turn)
                        self.assertEqual(progress["resolved_turns"], turn)
                        self.assertEqual(checkpoint["protocol_resolved_cycle"], turn)
                        if turn == 7 and not all_exhausted:
                            self.assertGreaterEqual(final["stopped_duration_seconds"], 7200)
                            self.assertEqual(
                                final.get("protocol_completion_time_extensions", []), []
                            )
                        for key in ("unstarted", "failed", "cancelled", "in_progress", "unknown"):
                            self.assertEqual(progress[key], 0, key)
                        self.assertEqual(final["calls_used"], expected_attempts)
                        self.assertEqual(len(seen), expected_roles)
                        self.assertEqual(len(set(seen)), expected_roles)
                        self.assertEqual(len(supervisors), expected_supervisors)
                        self.assertEqual(
                            [step["id"] for step in final["steps"][: len(saved_ids)]],
                            saved_ids,
                        )
                        self.assertEqual(
                            final["artifacts"][: len(saved_artifacts)], saved_artifacts
                        )
                        self.assertEqual(
                            final["hard_budget_ledger"]["calls"][: len(saved_ledger)],
                            saved_ledger,
                        )
                        self.assertEqual(final["call_limit"], 90)
                        accepted = [
                            step for step in final["steps"] if step["status"] == "completed"
                        ]
                        accepted_slots = {
                            (step["strategy_id"], step["role"], step["cycle"]) for step in accepted
                        }
                        self.assertEqual(len(accepted_slots), expected_roles)
                        self.assertEqual(len(accepted), expected_roles)
                        for role in ("investigator", "skeptic"):
                            self.assertEqual(
                                sum(step["role"] == role for step in accepted),
                                expected_roles // 2,
                            )
                        inventory = checkpoint["protocol_attempt_progress"]
                        self.assertEqual(inventory["role_attempts"], expected_roles + 3)
                        self.assertEqual(inventory["supervisor_attempts"], expected_supervisors)
                        self.assertEqual(inventory["failed_role_attempts"], 3)
                        self.assertEqual(inventory["unknown_role_attempts"], 0)
                        call_ids = [row["call_id"] for row in final["hard_budget_ledger"]["calls"]]
                        self.assertEqual(len(call_ids), expected_attempts)
                        self.assertEqual(len(set(call_ids)), expected_attempts)
                        if all_exhausted:
                            self.assertEqual(final["status"], "ended")
                            self.assertNotIn(
                                final.get("termination_reason_code"),
                                {"round_limit_reached", "protocol_complete"},
                            )
                        print(
                            f"HISTORICAL_EXTENSION {scenario} turn={turn} "
                            f"accepted={expected_roles} attempts={expected_attempts} "
                            f"skipped={progress['skipped']}"
                        )
                else:
                    final = before

                snapshot = sessions.get_session(str(path), identifier)
                progress = snapshot["protocol_slot_progress"]
                target = 36 if all_exhausted else (44 if exhausted else 48)
                self.assertEqual(progress["accepted"], target)
                self.assertEqual(progress["skipped"], 48 - target)
                self.assertEqual(progress["resolved"], 48)
                for key in ("unstarted", "failed", "cancelled", "in_progress", "unknown"):
                    self.assertEqual(progress[key], 0, key)
                self.assertEqual(len(seen), target)
                self.assertEqual(len(set(seen)), target)
                self.assertEqual(len(supervisors), target // 2)
                self.assertEqual(
                    [run["cycle"] for run in final["strategy_runs"]],
                    [6, 6, 6] if all_exhausted else ([8, 8, 6] if exhausted else [8, 8, 8]),
                )
                self.assertEqual(final["calls_used"], target + target // 2 + (0 if fresh else 3))
                self.assertEqual(
                    snapshot["protocol_attempt_progress"]["failed_role_attempts"],
                    0 if fresh else 3,
                )
                self.assertEqual(
                    snapshot["protocol_attempt_progress"]["supervisor_attempts"], target // 2
                )
                warnings = [
                    event["scientific_exhaustion"]
                    for event in final["events"]
                    if "scientific_exhaustion" in event
                ]
                self.assertEqual(len(warnings), 3 if all_exhausted else int(exhausted))
                if exhausted or all_exhausted:
                    self.assertEqual(
                        {warning["strategy_id"] for warning in warnings},
                        set(ids) if all_exhausted else {third.id},
                    )
                    for warning in warnings:
                        self.assertEqual(warning["completed_turns"], 6)
                        self.assertEqual(warning["configured_turn_limit"], 7)

                # Explicit Resume is a new turn authorization, even when the
                # unattended watermark was lowered below admitted history.
                lowered = await sessions.update_session_configuration(
                    str(path),
                    identifier,
                    {**final["session_settings"], "turn_limit": 7},
                )
                self.assertEqual(lowered["cycle_limit"], 8)
                self.assertEqual(lowered["session_settings"]["turn_limit"], 7)
                continuing = 0 if all_exhausted else (2 if exhausted else 3)
                for turn in (9, 10):
                    previous = sessions._read(str(path), identifier)
                    saved_requests = list(seen)
                    saved_steps = deepcopy(previous["steps"])
                    saved_artifacts = deepcopy(previous["artifacts"])
                    saved_calls = deepcopy(previous["hard_budget_ledger"]["calls"])
                    await sessions.control_session(str(path), identifier, "resume")
                    await wait_for(path, identifier, timeout_seconds=45)
                    final = sessions._read(str(path), identifier)
                    public = sessions.get_session(str(path), identifier)
                    progress = public["protocol_slot_progress"]
                    expected_roles = target + 2 * continuing * (turn - 8)
                    self.assertEqual(final["session_settings"]["turn_limit"], 7)
                    self.assertEqual(final["cycle_limit"], turn)
                    self.assertEqual(public["protocol_resolved_cycle"], turn)
                    self.assertEqual(progress["target"], 6 * turn)
                    self.assertEqual(progress["accepted"], expected_roles)
                    self.assertEqual(progress["skipped"], 6 * turn - expected_roles)
                    self.assertEqual(progress["resolved"], 6 * turn)
                    self.assertEqual(progress["resolved_turns"], turn)
                    self.assertEqual(progress["unstarted"], 0)
                    self.assertEqual(
                        final["calls_used"],
                        expected_roles + expected_roles // 2 + (0 if fresh else 3),
                    )
                    self.assertEqual(len(seen), expected_roles)
                    self.assertEqual(len(set(seen)), expected_roles)
                    self.assertEqual(seen[: len(saved_requests)], saved_requests)
                    self.assertEqual(final["steps"][: len(saved_steps)], saved_steps)
                    self.assertEqual(final["artifacts"][: len(saved_artifacts)], saved_artifacts)
                    self.assertEqual(
                        final["hard_budget_ledger"]["calls"][: len(saved_calls)], saved_calls
                    )
                    self.assertEqual(len(supervisors), expected_roles // 2)

    async def test_exhausted_strategy_does_not_consume_unused_pairs(self):
        async with AsyncExitStack() as cleanup:
            directory = cleanup.enter_context(TemporaryDirectory())
            # Drain independent transcript writes before removing the fixture.
            cleanup.push_async_callback(asyncio.to_thread, session_log.flush)
            path = Path(directory) / "schedule.sigma"
            view, first, credential, config = await setup(path)
            second = create_strategy(
                path, "Second", "Find a different consequence."
            ).project.strategies[-1]
            third = create_strategy(path, "Third", "Find a distinct reframe.").project.strategies[
                -1
            ]
            configure_role_only(path, cap=2)
            requests = []

            async def handler(request):
                payload = json.loads(request.content)
                context = decode_context(payload["input"])
                role = payload["text"]["format"]["name"].removeprefix("research_")
                strategy = context["strategy"]["id"]
                cycle = context["cycle"]
                requests.append((strategy, role, cycle))
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                output["next_opportunities"] = []
                if role == "skeptic":
                    output["prior_opportunity_outcome"] = None
                    if strategy == first.id:
                        output["next_question"] = ""
                    elif strategy == third.id:
                        output["next_question"] = ""
                        output["next_opportunities"] = [
                            {
                                "mode": "reframe",
                                "question": "Examine a distinct finite construction.",
                                "reason": "Alternative concrete direction",
                                "expected_progress": "A different scoped test",
                                "dependency_request_id": None,
                            }
                        ]
                return httpx.Response(200, json=provider_response(output))

            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_RESEARCH_ITERATION_CONTRACT": "paired-v1",
                        "SIGMA_RESEARCH_ITERATION_POLICY": "adaptive-v1",
                        "SIGMA_RESEARCH_SCHEDULE_POLICY": "adaptive-schedule-v1",
                        "SIGMA_OBLIGATION_ATTENTION": "legacy-v1",
                    },
                ),
                synthetic_transport(credential, config, handler),
            ):
                started = await sessions.start_session(
                    str(path),
                    first.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                    strategy_ids=[first.id, second.id, third.id],
                )
                await wait_for(path, started["id"])
                saved = sessions._read(str(path), started["id"])
            self.assertEqual(saved["adaptive_schedule_version"], "adaptive-schedule-v1")
            self.assertEqual(saved["supervisor_ceiling_calls"], 0)
            self.assertEqual(diagnostics(saved)["hard_budget"]["unknown_calls"], 0)
            self.assertEqual(len([row for row in requests if row[0] == first.id]), 2)
            self.assertEqual(len([row for row in requests if row[0] == second.id]), 4)
            self.assertEqual(len([row for row in requests if row[0] == third.id]), 4)
            self.assertEqual(len(saved["artifacts"]), 5)
            branch = next(row for row in saved["strategy_runs"] if row["strategy_id"] == first.id)
            self.assertEqual(branch["adaptive_schedule"]["state"], "exhausted")
            self.assertNotEqual(saved.get("termination_reason_code"), "protocol_complete")
            exhausted = [
                event["scientific_exhaustion"]
                for event in saved["events"]
                if "scientific_exhaustion" in event
            ]
            self.assertEqual(len(exhausted), 1)
            self.assertEqual(exhausted[0]["strategy_id"], first.id)
            self.assertEqual(exhausted[0]["completed_turns"], 1)
            self.assertEqual(exhausted[0]["configured_turn_limit"], 2)
            self.assertEqual(exhausted[0]["reason_code"], "exhausted")


class AdaptiveAcceptanceTests(unittest.IsolatedAsyncioTestCase):
    """Real saved worker, strict offline HTTP, no Supervisor allowance."""

    def configure(self, path, *, cap=3):
        configure_role_only(path, cap=cap)

    async def test_legacy_preflight_and_recovery_ignore_new_adaptive_default(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.sigma"
            view, strategy, credential, config = await setup(path)
            self.configure(path, cap=2)
            profile = profiles()["paired_control"]
            original_save = sessions._save
            crash_images = []
            calls = []
            next_question = "Continue checking the original recurrence boundary."

            def save_then_interrupt(project_path, record):
                original_save(project_path, record)
                if (
                    not crash_images
                    and record["status"] == "running"
                    and record["strategy_runs"][0].get("pending_investigation") is not None
                ):
                    crash_images.append(sessions._read(str(path), record["id"]))
                    raise asyncio.CancelledError

            async def handler(request):
                if str(request.url) != "https://api.openai.com/v1/responses":
                    raise ReplayMismatch("Unexpected legacy provider endpoint")
                payload = json.loads(request.content)
                role = payload["text"]["format"]["name"].removeprefix("research_")
                context = decode_context(payload["input"])
                cycle = context["cycle"]
                expected = [
                    ("investigator", 1),
                    ("skeptic", 1),
                    ("investigator", 2),
                    ("skeptic", 2),
                ]
                if (
                    len(calls) >= len(expected)
                    or (role, cycle) != expected[len(calls)]
                    or context["strategy"]["id"] != strategy.id
                ):
                    raise ReplayMismatch("Unexpected or duplicate legacy role")
                calls.append((role, cycle, context["question"]))
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                if role == "skeptic":
                    output["next_question"] = next_question
                return httpx.Response(200, json=provider_response(output))

            with (
                patch.dict(os.environ, profile.environment()),
                synthetic_transport(credential, config, handler),
                patch.object(sessions, "_save", side_effect=save_then_interrupt),
            ):
                started = await sessions.start_session(
                    str(path), strategy.id, str(uuid4()), view.project.id, credential["identity"]
                )
                session_id = started["id"]
                await wait_for(path, session_id)
                self.assertEqual(len(crash_images), 1)
                crash = crash_images[0]
                profile.verify_saved(crash)
                self.assertEqual(len(calls), 1)
                self.assertEqual(crash["steps"][0]["status"], "completed")
                original_save(str(path), crash)
                recovered = sessions._recover(sessions._read(str(path), session_id))
                self.assertEqual(recovered["status"], "paused")
                profile.verify_saved(recovered)
                os.environ.update(profiles()["combined_deterministic"].environment())
                await sessions.control_session(str(path), session_id, "resume")
                await wait_for(path, session_id)
                final = sessions._read(str(path), session_id)

            profile.verify_saved(final)
            self.assertEqual(final["status"], "ended")
            self.assertEqual(final["cycle_limit"], 2)
            self.assertEqual(final["call_limit"], 4)
            self.assertEqual(final["calls_used"], 4)
            self.assertEqual(len(final["artifacts"]), 2)
            self.assertEqual(final["steps"][0], crash["steps"][0])
            self.assertEqual(calls[2], ("investigator", 2, next_question))
            self.assertEqual(final["supervisor_ceiling_calls"], 0)
            self.assertEqual(
                final["hard_budget_ledger"]["calls"][0], crash["hard_budget_ledger"]["calls"][0]
            )
            self.assertEqual(diagnostics(final)["hard_budget"]["settled_calls"], 4)
            self.assertEqual(diagnostics(final)["hard_budget"]["unknown_calls"], 0)
            self.assertNotIn(
                "adaptive_schedule_diagnostics", sessions.get_session(str(path), session_id)
            )
            self.assertTrue(
                all("adaptive_schedule" not in branch for branch in final["strategy_runs"])
            )
            legacy_report = research_batch._report(
                research_batch._snapshot(
                    {
                        "name": "Legacy research",
                        "project_path": str(path),
                        "project_id": final["project_id"],
                        "session_id": session_id,
                        "additional_calls": 0,
                    }
                )
            )
            self.assertEqual(legacy_report["target_turns"], 12)
            self.assertEqual(legacy_report["percent_complete"], 33)
            self.assertNotIn("adaptive_schedule_diagnostics", legacy_report)

    async def test_three_lanes_authorized_source_reopens_and_restart_matches(self):
        uninterrupted = await self._exercise_external_reopening(restart=False)
        resumed = await self._exercise_external_reopening(restart=True)
        self.assertEqual(uninterrupted, resumed)

    async def _exercise_external_reopening(self, *, restart):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "external-reopen.sigma"
            view, first, credential, config = await setup(path)
            second = create_strategy(
                path, "Productive", "Derive another finite boundary consequence."
            ).project.strategies[-1]
            third = create_strategy(
                path, "Reframe", "Construct an independent finite example."
            ).project.strategies[-1]
            lanes = {first.id: "blocked", second.id: "productive", third.id: "reframe"}
            self.configure(path, cap=3)
            profile = profiles()["combined_deterministic"]
            url = "https://example.invalid/discriminator"
            source_bytes = b"An exact finite discriminator: a conditional mathematical boundary."
            request_spec = {"kind": "external_evidence", "target": url}
            questions = {
                "blocked": "Evaluate the source's finite discriminator.",
                "productive": "Derive a fresh boundary consequence from the finite case.",
                "reframe": "Construct a distinct finite counterexample family.",
            }
            seen = {}
            acquisitions = []
            crash_images = []
            original_save = sessions._save
            session_id = ""
            authority = "SIGMA_OPTIONAL_EVIDENCE_AUTHORITY"

            def save_then_interrupt(project_path, record):
                original_save(project_path, record)
                if (
                    restart
                    and not crash_images
                    and record["status"] == "running"
                    and len(record["artifacts"]) == 5
                    and all(step.get("status") != "running" for step in record["steps"])
                    and record["strategy_runs"][0].get("adaptive_schedule", {}).get("state")
                    == "reopened"
                ):
                    crash_images.append(sessions._read(str(path), record["id"]))
                    raise asyncio.CancelledError

            def fetch(target):
                if target != url or acquisitions:
                    raise ReplayMismatch("Unexpected or repeated external transport")
                acquisitions.append(target)
                return source_bytes, "text/plain", target

            async def handler(request):
                payload = json.loads(request.content)
                role = payload["text"]["format"]["name"].removeprefix("research_")
                context = decode_context(payload["input"])
                lane = lanes[context["strategy"]["id"]]
                cycle = context["cycle"]
                key = (lane, role, cycle)
                if (
                    str(request.url) != "https://api.openai.com/v1/responses"
                    or role not in {"investigator", "skeptic"}
                    or cycle not in {1, 2}
                    or key in seen
                    or role == "skeptic"
                    and (lane, "investigator", cycle) not in seen
                ):
                    raise ReplayMismatch(f"Unexpected provider slot: {key}")
                seen[key] = (context, hashlib.sha256(request.content).hexdigest())
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                output["next_opportunities"] = []
                output["context_requests"] = []
                if role == "investigator":
                    if lane == "blocked" and cycle == 1:
                        output["context_requests"] = [request_spec]
                    elif lane == "productive" and cycle == 2:
                        saved = sessions._read(str(path), session_id)
                        branch = next(
                            row for row in saved["strategy_runs"] if row["strategy_id"] == first.id
                        )
                        if branch["adaptive_schedule"]["state"] != "parked" or acquisitions:
                            raise ReplayMismatch("Blocked lane reopened before authorized evidence")
                        # Trusted test authority changes only after all initial pairs.
                        # A different runnable lane now legitimately requests the source.
                        os.environ[authority] = json.dumps(
                            {
                                "project_id": saved["project_id"],
                                "project_path": saved["project_path"],
                                "session_id": session_id,
                                "approved_urls": [url],
                                "attempt_limit": 1,
                                "allow_live": True,
                            }
                        )
                        output["context_requests"] = [request_spec]
                    if cycle == 2 and context["question"] != questions[lane]:
                        raise ReplayMismatch(f"Unexpected selected question for {lane}")
                    if lane == "blocked" and cycle == 2:
                        delivered = [
                            row
                            for row in context["context_retrieval_results"]
                            if row["target"] == url
                        ]
                        if not delivered or not all(
                            row["dependency_outcome"] == "delivered" and row.get("passage_ids")
                            for row in delivered
                        ):
                            raise ReplayMismatch(
                                "Reopened Investigator lacks actual source passage"
                            )
                else:
                    output["prior_opportunity_outcome"] = None
                    output["next_question"] = ""
                    if cycle == 1:
                        dependency = None
                        if lane == "blocked":
                            matches = [
                                row
                                for row in context["context_retrieval_results"]
                                if row["target"] == url
                            ]
                            if not matches or any(
                                row["dependency_outcome"] == "delivered" for row in matches
                            ):
                                raise ReplayMismatch("Unapproved initial source was delivered")
                            dependency = matches[0]["request_id"]
                            output["context_requests"] = [request_spec]
                        mode = {"blocked": "acquire", "productive": "deepen", "reframe": "reframe"}
                        output["next_opportunities"] = [
                            {
                                "mode": mode[lane],
                                "question": questions[lane],
                                "reason": "Distinct bounded scientific direction.",
                                "expected_progress": "A concrete finite test.",
                                "dependency_request_id": dependency,
                            }
                        ]
                return httpx.Response(200, json=provider_response(output))

            async def defer_worker(*_args):
                return None

            with (
                patch.dict(os.environ, {**profile.environment(), authority: ""}),
                synthetic_transport(credential, config, handler),
                research_supplied_evidence.optional_acquisition_test_transport(fetch),
                patch.object(
                    research_supplied_evidence,
                    "_fetch_url_once",
                    side_effect=ReplayMismatch("Unexpected live acquisition"),
                ) as live,
                patch.object(sessions, "_save", side_effect=save_then_interrupt),
            ):
                with patch.object(sessions, "_worker", new=defer_worker):
                    started = await sessions.start_session(
                        str(path),
                        first.id,
                        str(uuid4()),
                        view.project.id,
                        credential["identity"],
                        strategy_ids=list(lanes),
                    )
                session_id = started["id"]
                worker = asyncio.create_task(sessions._worker(session_id, str(path)))
                sessions._tasks[session_id] = worker
                await wait_for(path, session_id)
                if restart:
                    self.assertEqual(len(crash_images), 1)
                    crash = crash_images[0]
                    self.assertEqual(len(seen), 10)
                    self.assertEqual(acquisitions, [url])
                    self.assertEqual(len(crash["optional_external_evidence"]), 1)
                    original_save(str(path), crash)
                    recovered = sessions._recover(sessions._read(str(path), session_id))
                    self.assertEqual(recovered["status"], "paused")
                    self.assertEqual(recovered["hard_budget_ledger"], crash["hard_budget_ledger"])
                    os.environ.update(profiles()["paired_control"].environment())
                    await sessions.control_session(str(path), session_id, "resume")
                    await wait_for(path, session_id)
                final = sessions._read(str(path), session_id)
                live.assert_not_called()

            profile.verify_saved(final)
            self.assertEqual(final["status"], "ended", final["message"])
            self.assertEqual(acquisitions, [url])
            self.assertEqual(len(seen), 12)
            self.assertEqual(len(final["artifacts"]), 6)
            self.assertEqual(len({row["id"] for row in final["artifacts"]}), 6)
            self.assertEqual(final["strategy_ids"], list(lanes))
            self.assertEqual(final["cycle_limit"], 3)
            self.assertEqual(final["call_limit"], 18)
            self.assertEqual(final["supervisor_ceiling_calls"], 0)
            self.assertEqual(final["calls_used"], 12)
            self.assertFalse(final["supervisor_reviews"])
            self.assertEqual(len(final["optional_external_evidence"]), 1)
            evidence = final["optional_external_evidence"][0]
            self.assertEqual(evidence["content_sha256"], hashlib.sha256(source_bytes).hexdigest())
            raw = project_evidence._read(
                str(path),
                f"artifacts/source_material/snapshots/{session_id}/optional/acquisition.json",
            )
            assert raw is not None
            ledger = json.loads(raw)
            self.assertEqual(ledger["attempt_limit"], 1)
            self.assertEqual(len(ledger["attempts"]), 1)
            self.assertEqual(ledger["attempts"][0]["status"], "finished")
            self.assertEqual(
                project_evidence._read(str(path), evidence["snapshot_path"]), source_bytes
            )
            report = diagnostics(final)
            self.assertEqual(report["completed_pairs"], 6)
            self.assertEqual(report["pair_ceiling"], 9)
            self.assertEqual(report["hard_budget"]["settled_calls"], 12)
            self.assertEqual(report["hard_budget"]["unknown_calls"], 0)
            self.assertFalse(report["redistribution"])
            batch_report = research_batch._report(
                research_batch._snapshot(
                    {
                        "name": "Three-lane research",
                        "project_path": str(path),
                        "project_id": final["project_id"],
                        "session_id": session_id,
                        "additional_calls": 0,
                    }
                )
            )
            self.assertEqual(batch_report["accepted_turns"], 12)
            self.assertEqual(batch_report["target_turns"], 18)
            self.assertEqual(batch_report["percent_complete"], 66)
            first_pair = next(row for row in final["artifacts"] if row["strategy_id"] == first.id)
            self.assertEqual(first_pair["adaptive_schedule"]["state"], "parked")
            self.assertTrue(any(event["kind"] == "iteration.reopened" for event in final["events"]))
            if restart:
                self.assertEqual(final["artifacts"][:5], crash_images[0]["artifacts"])
                self.assertEqual(
                    final["hard_budget_ledger"]["calls"][:10],
                    crash_images[0]["hard_budget_ledger"]["calls"],
                )
            for step in final["steps"]:
                key = (lanes[step["strategy_id"]], step["role"], step["cycle"])
                self.assertEqual(step["status"], "completed")
                self.assertEqual(step["provider_input_audit"]["request_body_sha256"], seen[key][1])
            # Compare logical trajectories across independent sessions; exact IDs
            # and hashes are checked against the actual saved prefix within each.
            return (
                sorted(
                    (lane, role, cycle, value[0]["question"])
                    for (lane, role, cycle), value in seen.items()
                ),
                sorted(
                    (
                        lanes[row["strategy_id"]],
                        row["strategy_cycle"],
                        row["adaptive_schedule"]["state"],
                    )
                    for row in final["artifacts"]
                ),
                report["hard_budget"]["calls_including_unknown"],
                report["hard_budget"]["input_tokens_used_or_reserved"],
                report["hard_budget"]["output_tokens_used_or_reserved"],
                report["hard_budget"]["cost_usd_used_or_reserved"],
            )

    async def test_every_selected_mode_dispatches_exact_question(self):
        for mode in ("deepen", "discriminate", "challenge", "acquire", "reframe", "integrate"):
            with self.subTest(mode=mode):
                await self._exercise_selected_mode(mode)

    async def _exercise_selected_mode(self, mode):
        async with AsyncExitStack() as cleanup:
            directory = cleanup.enter_context(TemporaryDirectory())
            # Diagnostic appends are queued independently of the settled worker.
            # Drain them before the temporary project's directory is removed.
            cleanup.push_async_callback(asyncio.to_thread, session_log.flush)
            path = Path(directory) / "modes.sigma"
            view, strategy, credential, config = await setup(path)
            self.configure(path)
            profile = profiles()["iteration_schedule"]
            question = f"Perform the distinct {mode} test of the boundary assumption."
            calls = []

            async def handler(request):
                payload = json.loads(request.content)
                role = payload["text"]["format"]["name"].removeprefix("research_")
                context = decode_context(payload["input"])
                cycle = context["cycle"]
                if (
                    str(request.url) != "https://api.openai.com/v1/responses"
                    or role not in ("investigator", "skeptic")
                    or context["strategy"]["id"] != strategy.id
                    or (role, cycle) in [(item[0], item[1]) for item in calls]
                ):
                    raise ReplayMismatch("Unexpected adaptive role dispatch")
                calls.append((role, cycle, context, hashlib.sha256(request.content).hexdigest()))
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                output["next_opportunities"] = []
                output["context_requests"] = []
                if role == "skeptic":
                    output["prior_opportunity_outcome"] = None
                    output["next_question"] = ""
                    if cycle == 1:
                        output["next_opportunities"] = [
                            {
                                "mode": mode,
                                "question": question,
                                "reason": "A concrete local research opportunity.",
                                "expected_progress": "A separate bounded test.",
                                "dependency_request_id": None,
                            }
                        ]
                return httpx.Response(200, json=provider_response(output))

            with (
                patch.dict(os.environ, profile.environment()),
                synthetic_transport(credential, config, handler),
            ):
                started = await sessions.start_session(
                    str(path), strategy.id, str(uuid4()), view.project.id, credential["identity"]
                )
                await wait_for(path, started["id"])
                saved = sessions._read(str(path), started["id"])
            profile.verify_saved(saved)
            self.assertEqual(saved["supervisor_ceiling_calls"], 0)
            self.assertEqual(saved["call_limit"], 6)
            self.assertEqual(saved["calls_used"], 4)
            self.assertEqual(
                [(role, cycle) for role, cycle, _, _ in calls],
                [("investigator", 1), ("skeptic", 1), ("investigator", 2), ("skeptic", 2)],
            )
            self.assertEqual(calls[2][2]["question"], question)
            self.assertEqual(len(saved["artifacts"]), 2)
            decision = saved["artifacts"][0]["adaptive_schedule"]
            self.assertEqual(decision["mode"], mode)
            self.assertEqual(decision["question"], question)
            self.assertEqual(decision["state"], "continue")
            self.assertEqual(saved["strategy_runs"][0]["adaptive_schedule"]["state"], "exhausted")
            self.assertNotEqual(saved["termination_reason_code"], "protocol_complete")
            self.assertEqual(
                [step["provider_input_audit"]["request_body_sha256"] for step in saved["steps"]],
                [item[3] for item in calls],
            )
            self.assertEqual(
                len({step["iteration_dispatch"]["action_id"] for step in saved["steps"]}), 4
            )
            report = sessions.get_session(str(path), started["id"])["adaptive_schedule_diagnostics"]
            self.assertEqual(report["completed_pairs"], 2)
            self.assertEqual(report["pair_ceiling"], 3)
            self.assertEqual(report["hard_budget"]["settled_calls"], 4)
            self.assertFalse(report["redistribution"])

    async def test_restart_after_persisted_reopening_and_user_stop(self):
        for stop in (False, True):
            with self.subTest(stop=stop):
                await self._exercise_restart_after_reopening(stop)

    async def _exercise_restart_after_reopening(self, stop):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "restart.sigma"
            view, strategy, credential, config = await setup(path)
            self.configure(path)
            profile = profiles()["combined_deterministic"]
            original_save = sessions._save
            crash_images = []
            calls = []
            missing = {"kind": "historical_artifact", "target": "absent-source"}

            def save_then_interrupt(project_path, record):
                original_save(project_path, record)
                if (
                    not crash_images
                    and record["status"] in {"running", "queued"}
                    and record["strategy_runs"][0].get("adaptive_schedule", {}).get("state")
                    == "reopened"
                ):
                    crash_images.append(sessions._read(str(path), record["id"]))
                    raise asyncio.CancelledError

            async def handler(request):
                payload = json.loads(request.content)
                role = payload["text"]["format"]["name"].removeprefix("research_")
                context = decode_context(payload["input"])
                cycle = context["cycle"]
                if (
                    role not in ("investigator", "skeptic")
                    or context["strategy"]["id"] != strategy.id
                    or (role, cycle) in [(item[0], item[1]) for item in calls]
                ):
                    raise ReplayMismatch("Unexpected duplicate or foreign reopened role")
                calls.append((role, cycle, hashlib.sha256(request.content).hexdigest()))
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                output["next_opportunities"] = []
                output["context_requests"] = []
                output["human_guidance_reviews"] = [
                    {
                        "intervention_id": item["intervention_id"],
                        "uptake": "considered",
                        "rationale": "Use the newly authorized direction.",
                    }
                    for item in context.get("human_guidance", [])
                ]
                if role == "investigator" and cycle == 1:
                    output["context_requests"] = [missing]
                if (
                    role == "investigator"
                    and cycle == 2
                    and not any(
                        "distinct finite construction" in item["text"]
                        for item in context.get("human_guidance", [])
                    )
                ):
                    raise ReplayMismatch("Reopened role lost its actual guidance")
                if role == "skeptic":
                    output["next_question"] = ""
                    output["prior_opportunity_outcome"] = None
                    if cycle == 1:
                        result = next(
                            item
                            for item in context["context_retrieval_results"]
                            if item["target"] == missing["target"]
                        )
                        if result["dependency_outcome"] == "delivered":
                            raise ReplayMismatch("Missing source falsely delivered")
                        output["context_requests"] = [missing]
                        output["next_opportunities"] = [
                            {
                                "mode": "acquire",
                                "question": "Check the missing historical artifact.",
                                "reason": "The source is necessary for this local test.",
                                "expected_progress": "A grounded comparison.",
                                "dependency_request_id": result["request_id"],
                            }
                        ]
                return httpx.Response(200, json=provider_response(output))

            with (
                patch.dict(os.environ, profile.environment()),
                synthetic_transport(credential, config, handler),
                patch.object(sessions, "_save", side_effect=save_then_interrupt),
            ):
                started = await sessions.start_session(
                    str(path), strategy.id, str(uuid4()), view.project.id, credential["identity"]
                )
                session_id = started["id"]
                await wait_for(path, session_id)
                parked = sessions._read(str(path), session_id)
                self.assertEqual(parked["status"], "paused")
                self.assertEqual(len(calls), 2)
                self.assertEqual(parked["termination_reason_code"], "adaptive_dependencies_parked")
                await sessions.control_session(str(path), session_id, "resume")
                await wait_for(path, session_id)
                self.assertEqual(len(calls), 2)
                await sessions.submit_intervention(
                    str(path),
                    session_id,
                    "priority",
                    "Try a distinct finite construction without that source.",
                    [strategy.id],
                    ["investigator"],
                )
                await sessions.control_session(str(path), session_id, "resume")
                await wait_for(path, session_id)
                self.assertEqual(len(crash_images), 1)
                crash = crash_images[0]
                self.assertEqual(len(calls), 2)
                self.assertEqual(crash["artifacts"], parked["artifacts"])
                self.assertEqual(crash["hard_budget_ledger"], parked["hard_budget_ledger"])
                original_save(str(path), crash)
                sessions._recover(sessions._read(str(path), session_id))
                paused = sessions._read(str(path), session_id)
                self.assertEqual(paused["status"], "paused")
                self.assertEqual(
                    paused["strategy_runs"][0]["adaptive_schedule"]["state"], "reopened"
                )
                # Changed process configuration must not select another policy.
                os.environ["SIGMA_RESEARCH_SCHEDULE_POLICY"] = "legacy-v1"
                if stop:
                    await sessions.control_session(str(path), session_id, "stop")
                    await wait_for(path, session_id)
                else:
                    await sessions.control_session(str(path), session_id, "resume")
                    await wait_for(path, session_id)
                final = sessions._read(str(path), session_id)
            profile.verify_saved(final)
            self.assertEqual(final["artifacts"][0], parked["artifacts"][0])
            self.assertEqual(
                final["hard_budget_ledger"]["calls"][:2], parked["hard_budget_ledger"]["calls"]
            )
            self.assertEqual(
                [step["id"] for step in final["steps"][:2]],
                [step["id"] for step in parked["steps"]],
            )
            if stop:
                self.assertEqual(final["status"], "stopped")
                self.assertEqual(len(calls), 2)
                self.assertEqual(len(final["artifacts"]), 1)
                self.assertEqual(final["hard_budget_ledger"], parked["hard_budget_ledger"])
            else:
                self.assertEqual(
                    [(role, cycle) for role, cycle, _ in calls],
                    [("investigator", 1), ("skeptic", 1), ("investigator", 2), ("skeptic", 2)],
                )
                self.assertEqual(len(final["artifacts"]), 2)
                self.assertEqual(final["calls_used"], 4)
            imported = Path(directory) / "roundtrip.sigma"
            project_transfer.import_project(
                json.loads(project_transfer.export_project(path)), imported
            )
            restored = sessions._all(str(imported))[0]
            profile.verify_saved(restored)
            self.assertEqual(restored["hard_budget_ledger"], final["hard_budget_ledger"])
            self.assertEqual(
                [row["adaptive_schedule"] for row in restored["artifacts"]],
                [row["adaptive_schedule"] for row in final["artifacts"]],
            )
            self.assertEqual(
                [row["iteration_dispatch"] for row in restored["steps"]],
                [row["iteration_dispatch"] for row in final["steps"]],
            )
            self.assertEqual(
                restored["strategy_runs"][0]["adaptive_schedule"],
                final["strategy_runs"][0]["adaptive_schedule"],
            )

    async def test_unlimited_three_strategy_budget_and_concurrent_user_stop(self):
        for stop in (False, True):
            with self.subTest(stop=stop):
                await self._exercise_unlimited_budget(stop)

    async def _exercise_unlimited_budget(self, stop):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "unlimited.sigma"
            view, first, credential, config = await setup(path)
            second = create_strategy(
                path, "Second", "Test a distinct independent boundary."
            ).project.strategies[-1]
            third = create_strategy(
                path, "Third", "Test a different finite construction."
            ).project.strategies[-1]
            strategy_ids = [first.id, second.id, third.id]
            input_limit = 140_000
            cost_limit = 10.0
            sessions.save_limits(
                str(path),
                {
                    **sessions.NEW_DEFAULT_LIMITS,
                    "maximum_input_tokens_per_session": input_limit,
                    "maximum_estimated_cost_usd": cost_limit,
                },
            )
            profile = profiles()["iteration_schedule"]
            calls = []
            active = 0
            peak = 0
            first_two = asyncio.Event()
            stop_gate = asyncio.Event()

            async def handler(request):
                nonlocal active, peak
                payload = json.loads(request.content)
                if str(request.url) != "https://api.openai.com/v1/responses":
                    raise ReplayMismatch("Unexpected unlimited-mode provider target")
                active += 1
                peak = max(peak, active)
                try:
                    if "text" in payload:
                        role = payload["text"]["format"]["name"].removeprefix("research_")
                        context = decode_context(payload["input"])
                        strategy_id = context["strategy"]["id"]
                        cycle = context["cycle"]
                        slot = (strategy_id, role, cycle)
                        if (
                            strategy_id not in strategy_ids
                            or role not in ("investigator", "skeptic")
                            or slot in calls
                            or role == "skeptic"
                            and (strategy_id, "investigator", cycle) not in calls
                        ):
                            raise ReplayMismatch("Foreign, repeated or out-of-order role")
                        calls.append(slot)
                        if role == "investigator" and cycle == 1 and not first_two.is_set():
                            if active == 2:
                                first_two.set()
                            await asyncio.wait_for(first_two.wait(), timeout=15)
                        if stop:
                            await stop_gate.wait()
                        output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                        output["next_opportunities"] = []
                        output["context_requests"] = []
                        if role == "skeptic":
                            output["prior_opportunity_outcome"] = None
                        raw = provider_response(output)
                    else:
                        # None steering is observation-only, not a bypass
                        # of the existing independently metered Supervisor.
                        if stop:
                            raise ReplayMismatch("Supervisor ran before the first pair")
                        calls.append((None, "supervisor", None))
                        raw = {
                            "model": config["model"],
                            "status": "completed",
                            "output": [
                                {
                                    "type": "message",
                                    "content": [
                                        {"type": "output_text", "text": SUPERVISOR_RESPONSE}
                                    ],
                                }
                            ],
                        }
                    # Each successful receipt consumes a known, strictly
                    # bounded input amount. Even Unlimited must stop.
                    raw["usage"] = {
                        "input_tokens": 8192,
                        "output_tokens": 80,
                        "input_tokens_details": {"cached_tokens": 0},
                    }
                    return httpx.Response(200, json=raw)
                finally:
                    active -= 1

            with (
                patch.dict(
                    os.environ,
                    {**profile.environment(), "SIGMA_RESEARCH_GLOBAL_INFLIGHT": "2"},
                ),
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
                synthetic_transport(credential, config, handler),
            ):
                started = await sessions.start_session(
                    str(path),
                    first.id,
                    str(uuid4()),
                    view.project.id,
                    credential["identity"],
                    strategy_ids=strategy_ids,
                    session_settings={
                        "turn_limit": 1,
                        "unlimited_turns": True,
                        "supervisor_mode": "none",
                    },
                )
                session_id = started["id"]
                if stop:
                    await asyncio.wait_for(first_two.wait(), timeout=15)
                    await sessions.control_session(str(path), session_id, "stop")
                await wait_for(path, session_id)
                saved = sessions._read(str(path), session_id)
            profile.verify_saved(saved)
            self.assertEqual(peak, 2)
            self.assertEqual(active, 0)
            self.assertEqual(saved["strategy_ids"], strategy_ids)
            self.assertEqual(
                {row["strategy_id"] for row in saved["strategy_runs"]}, set(strategy_ids)
            )
            self.assertTrue(saved["session_settings"]["unlimited_turns"])
            unlimited_report = research_batch._snapshot(
                {
                    "name": "Unlimited research",
                    "project_path": str(path),
                    "project_id": saved["project_id"],
                    "session_id": session_id,
                    "additional_calls": 0,
                }
            )
            self.assertTrue(unlimited_report["unlimited_turns"])
            self.assertIsNone(unlimited_report["target_turns"])
            self.assertIsNone(unlimited_report["percent_complete"])
            ledger = saved["hard_budget_ledger"]
            report = diagnostics(saved)
            hard = report["hard_budget"]
            self.assertFalse(report["redistribution"])
            self.assertEqual(ledger["input_token_limit"], input_limit)
            self.assertEqual(ledger["cost_limit_usd"], cost_limit)
            self.assertLessEqual(hard["input_tokens_used_or_reserved"], input_limit)
            self.assertLessEqual(hard["cost_usd_used_or_reserved"], cost_limit)
            self.assertLessEqual(hard["calls_including_unknown"], ledger["call_limit"])
            self.assertEqual(len({row["call_id"] for row in ledger["calls"]}), len(ledger["calls"]))
            if stop:
                self.assertEqual(saved["status"], "stopped")
                self.assertEqual(len(calls), 2)
                self.assertEqual(len(saved["artifacts"]), 0)
                self.assertEqual(hard["unknown_calls"], 2)
                self.assertGreater(
                    hard["liability_by_status"]["unknown"]["cost_usd_used_or_reserved"], 0
                )
                self.assertIsNotNone(ledger["blocked_reason"])
            else:
                self.assertNotIn(saved["status"], ("queued", "running"))
                self.assertGreater(saved["cycle_limit"], 1)
                self.assertEqual(
                    hard["settled_calls"],
                    len(calls),
                    "Every actual successful transport must have exactly one settlement",
                )
                self.assertLessEqual(len(calls), input_limit // 8192)
                self.assertEqual(
                    hard["unknown_calls"],
                    0,
                    (ledger["blocked_reason"], ledger["calls"], saved["supervisor_reviews"]),
                )
                self.assertTrue(
                    any(
                        row["current_action"] in ("Budget limit", "Token limit", "Cost limit")
                        for row in saved["strategy_runs"]
                    ),
                    [(row["current_action"], row.get("reason")) for row in saved["strategy_runs"]],
                )
                self.assertNotEqual(saved["termination_reason_code"], "protocol_complete")
                self.assertEqual(
                    len({row["id"] for row in saved["artifacts"]}), len(saved["artifacts"])
                )

    async def test_global_gate_shared_by_legacy_and_adaptive_sessions(self):
        """Two simultaneous real sessions share one process-wide dispatch cap."""
        async with AsyncExitStack() as cleanup:
            directory = cleanup.enter_context(TemporaryDirectory())
            # Drain independent transcript writes before removing the fixture.
            cleanup.push_async_callback(asyncio.to_thread, session_log.flush)
            root = Path(directory)
            cases = []
            ownership = {}
            for label in ("legacy", "adaptive"):
                path = root / f"{label}.sigma"
                view, first, credential, config = await setup(path)
                second = create_strategy(
                    path, f"{label} second", "Check an independent finite case."
                ).project.strategies[-1]
                lanes = [first.id, second.id]
                configure_role_only(path, cap=1)
                cases.append((label, path, view, first, lanes))
                ownership.update({lane: label for lane in lanes})
            active = 0
            peak = 0
            overlapped = asyncio.Event()
            roles = {}

            async def handler(request):
                nonlocal active, peak
                if str(request.url) != "https://api.openai.com/v1/responses":
                    raise ReplayMismatch("Unexpected provider endpoint")
                payload = json.loads(request.content)
                role = payload["text"]["format"]["name"].removeprefix("research_")
                context = decode_context(payload["input"])
                lane = context["strategy"]["id"]
                label = ownership[lane]
                sequence = roles.setdefault(lane, [])
                expected = ["investigator", "skeptic"]
                if len(sequence) >= 2 or role != expected[len(sequence)]:
                    raise ReplayMismatch("Duplicate or unordered role")
                if context["cycle"] != 1:
                    raise ReplayMismatch("Configured per-strategy ceiling exceeded")
                if ("adaptive_iteration" in context) != (label == "adaptive"):
                    raise ReplayMismatch("Frozen policy leaked between sessions")
                sequence.append(role)
                active += 1
                peak = max(peak, active)
                try:
                    if active >= 2:
                        overlapped.set()
                    await asyncio.wait_for(overlapped.wait(), timeout=15)
                    await asyncio.sleep(0.025)
                    output = investigation(1) if role == "investigator" else skeptic(1)
                    if label == "adaptive":
                        output["next_opportunities"] = []
                        output["context_requests"] = []
                        if role == "skeptic":
                            output["prior_opportunity_outcome"] = None
                    return httpx.Response(200, json=provider_response(output))
                finally:
                    active -= 1

            started = []
            with (
                patch.dict(
                    os.environ,
                    {
                        "SIGMA_RESEARCH_GLOBAL_INFLIGHT": "2",
                        "SIGMA_RESEARCH_SESSION_INFLIGHT": "3",
                    },
                ),
                synthetic_transport(credential, config, handler),
            ):
                for label, path, view, first, lanes in cases:
                    profile = profiles()[
                        "paired_control" if label == "legacy" else "iteration_schedule"
                    ]
                    with patch.dict(os.environ, profile.experiment_environment()):
                        result = await sessions.start_session(
                            str(path),
                            first.id,
                            str(uuid4()),
                            view.project.id,
                            credential["identity"],
                            strategy_ids=lanes,
                        )
                    started.append((profile, path, result["id"], lanes))
                await asyncio.wait_for(
                    asyncio.gather(*(wait_for(path, sid) for _, path, sid, _ in started)),
                    timeout=45,
                )
                for profile, path, sid, lanes in started:
                    saved = sessions._read(str(path), sid)
                    profile.verify_saved(saved)
                    self.assertEqual(saved["status"], "ended", saved.get("message"))
                    self.assertEqual(saved["calls_used"], 4)
                    self.assertEqual(saved["supervisor_ceiling_calls"], 0)
                    self.assertEqual(len(saved["artifacts"]), 2)
                    self.assertEqual({row["strategy_id"] for row in saved["artifacts"]}, set(lanes))
                    ledger = saved["hard_budget_ledger"]
                    self.assertEqual(len(ledger["calls"]), 4)
                    self.assertTrue(all(row["status"] == "settled" for row in ledger["calls"]))
            self.assertEqual(peak, 2)
            self.assertEqual(active, 0)
            self.assertEqual(set(roles), set(ownership))
            self.assertTrue(all(seq == ["investigator", "skeptic"] for seq in roles.values()))

    async def test_combined_wire_recovery_at_all_pair_boundaries(self):
        """Full frozen combined profile, actual HTTP validation, durable crash image."""
        for arm in ("combined_deterministic", "combined_deterministic_v2"):
            for phase in ("predispatch", "investigator", "skeptic", "decision", "commit"):
                with self.subTest(arm=arm, phase=phase):
                    await self._exercise_combined_boundary(phase, arm)

    async def _exercise_combined_boundary(self, phase, arm):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "combined-boundary.sigma"
            view, strategy, credential, config = await setup(path)
            self.configure(path, cap=2)
            profile = profiles()[arm]
            original_save = sessions._save
            images = []
            requests = []
            next_question = "Evaluate a distinct finite recurrence boundary."
            expected = [
                ("investigator", 1),
                ("skeptic", 1),
                ("investigator", 2),
                ("skeptic", 2),
            ]

            def save_then_interrupt(project_path, record):
                original_save(project_path, record)
                if images or record["status"] != "running":
                    return
                branch = record["strategy_runs"][0]
                hit = (
                    phase == "predispatch"
                    and not record["steps"]
                    or phase == "investigator"
                    and branch.get("pending_investigation") is not None
                    or phase == "skeptic"
                    and branch.get("pending_skeptic") is not None
                    or phase == "decision"
                    and branch.get("pending_iteration_proposal") is not None
                    or phase == "commit"
                    and len(record["artifacts"]) == 1
                )
                if hit:
                    images.append(sessions._read(str(path), record["id"]))
                    raise asyncio.CancelledError

            async def handler(request):
                if str(request.url) != "https://api.openai.com/v1/responses":
                    raise ReplayMismatch("Unexpected provider endpoint")
                payload = json.loads(request.content)
                role = payload["text"]["format"]["name"].removeprefix("research_")
                context = decode_context(payload["input"])
                cycle = context["cycle"]
                if (
                    len(requests) >= len(expected)
                    or (role, cycle) != expected[len(requests)]
                    or context["strategy"]["id"] != strategy.id
                    or cycle == 2
                    and context["question"] != next_question
                ):
                    raise ReplayMismatch("Unexpected, duplicated or redirected role")
                requests.append((role, cycle, hashlib.sha256(request.content).hexdigest()))
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                output["next_opportunities"] = []
                output["context_requests"] = []
                if role == "skeptic":
                    output["prior_opportunity_outcome"] = None
                    output["next_question"] = next_question if cycle == 1 else ""
                return httpx.Response(200, json=provider_response(output))

            with (
                patch.dict(os.environ, profile.experiment_environment()),
                synthetic_transport(credential, config, handler),
                patch.object(sessions, "_save", side_effect=save_then_interrupt),
            ):
                started = await sessions.start_session(
                    str(path), strategy.id, str(uuid4()), view.project.id, credential["identity"]
                )
                session_id = started["id"]
                await wait_for(path, session_id)
                self.assertEqual(len(images), 1, phase)
                crash = images[0]
                profile.verify_saved(crash)
                accepted_count = {
                    "predispatch": 0,
                    "investigator": 1,
                    "skeptic": 2,
                    "decision": 2,
                    "commit": 2,
                }[phase]
                self.assertEqual(len(requests), accepted_count)
                self.assertEqual(len(crash["steps"]), accepted_count)
                self.assertTrue(all(row["status"] == "completed" for row in crash["steps"]))
                self.assertEqual(len(crash["artifacts"]), int(phase == "commit"))
                original_save(str(path), crash)
                recovered = sessions._recover(sessions._read(str(path), session_id))
                self.assertEqual(recovered["status"], "paused")
                self.assertEqual(recovered["hard_budget_ledger"], crash["hard_budget_ledger"])
                os.environ.update(profiles()["paired_control"].environment())
                await sessions.control_session(str(path), session_id, "resume")
                await wait_for(path, session_id)
                final = sessions._read(str(path), session_id)

            profile.verify_saved(final)
            self.assertEqual(final["status"], "ended", final.get("message"))
            self.assertEqual([(role, cycle) for role, cycle, _ in requests], expected)
            self.assertEqual(final["calls_used"], 4)
            self.assertEqual(len(final["artifacts"]), 2)
            self.assertEqual(final["steps"][:accepted_count], crash["steps"])
            self.assertEqual(final["artifacts"][: len(crash["artifacts"])], crash["artifacts"])
            self.assertEqual(
                final["hard_budget_ledger"]["calls"][:accepted_count],
                crash["hard_budget_ledger"]["calls"],
            )
            self.assertEqual(
                [row["provider_input_audit"]["request_body_sha256"] for row in final["steps"]],
                [digest for _, _, digest in requests],
            )
            self.assertEqual(len({row["id"] for row in final["steps"]}), 4)
            self.assertEqual(len({row["id"] for row in final["artifacts"]}), 2)
            self.assertEqual(diagnostics(final)["hard_budget"]["settled_calls"], 4)
            self.assertEqual(diagnostics(final)["hard_budget"]["unknown_calls"], 0)
            if phase == "decision":
                pending = crash["strategy_runs"][0]["pending_iteration_proposal"]
                self.assertEqual(final["artifacts"][0]["iteration_checkpoint"]["proposal"], pending)

            imported = Path(directory) / "roundtrip.sigma"
            project_transfer.import_project(
                json.loads(project_transfer.export_project(path)), imported
            )
            restored = sessions._all(str(imported))[0]
            profile.verify_saved(restored)
            self.assertEqual(restored["hard_budget_ledger"], final["hard_budget_ledger"])
            self.assertEqual(
                [row["iteration_checkpoint"] for row in restored["artifacts"]],
                [row["iteration_checkpoint"] for row in final["artifacts"]],
            )
            self.assertEqual(
                [row["iteration_dispatch"] for row in restored["steps"]],
                [row["iteration_dispatch"] for row in final["steps"]],
            )

    async def test_combined_ambiguous_http_dispatch_preserves_accepted_history(self):
        """Recover a real in-flight transport without replay or erased liability."""
        for arm in ("combined_deterministic", "combined_deterministic_v2"):
            with self.subTest(arm=arm):
                await self._exercise_ambiguous_http_dispatch(arm)

    async def _exercise_ambiguous_http_dispatch(self, arm):
        async with AsyncExitStack() as cleanup:
            directory = cleanup.enter_context(TemporaryDirectory())
            # Drain independent transcript writes before removing the project.
            cleanup.push_async_callback(asyncio.to_thread, session_log.flush)
            path = Path(directory) / "combined-unknown.sigma"
            view, strategy, credential, config = await setup(path)
            self.configure(path, cap=3)
            profile = profiles()[arm]
            requests = []
            images = []
            next_question = "Check a separate finite construction."
            expected = [
                ("investigator", 1),
                ("skeptic", 1),
                ("investigator", 2),
                ("skeptic", 2),
            ]
            session_id = ""

            async def handler(request):
                if str(request.url) != "https://api.openai.com/v1/responses":
                    raise ReplayMismatch("Unexpected provider endpoint")
                payload = json.loads(request.content)
                role = payload["text"]["format"]["name"].removeprefix("research_")
                context = decode_context(payload["input"])
                cycle = context["cycle"]
                if (
                    len(requests) >= len(expected)
                    or (role, cycle) != expected[len(requests)]
                    or context["strategy"]["id"] != strategy.id
                    or cycle == 2
                    and context["question"] != next_question
                ):
                    raise ReplayMismatch("Unexpected or repeated role")
                requests.append((role, cycle, hashlib.sha256(request.content).hexdigest()))
                if role == "skeptic" and cycle == 2:
                    images.append(sessions._read(str(path), session_id))
                    raise asyncio.CancelledError
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                output["next_opportunities"] = []
                output["context_requests"] = []
                if role == "skeptic":
                    output["prior_opportunity_outcome"] = None
                    output["next_question"] = next_question
                return httpx.Response(200, json=provider_response(output))

            async def defer_worker(*_args):
                return None

            with (
                patch.dict(os.environ, profile.experiment_environment()),
                synthetic_transport(credential, config, handler),
            ):
                with patch.object(sessions, "_worker", new=defer_worker):
                    started = await sessions.start_session(
                        str(path),
                        strategy.id,
                        str(uuid4()),
                        view.project.id,
                        credential["identity"],
                    )
                session_id = started["id"]
                worker = asyncio.create_task(sessions._worker(session_id, str(path)))
                sessions._tasks[session_id] = worker
                await wait_for(path, session_id)
                self.assertEqual(len(images), 1)
                crash = images[0]
                self.assertEqual([(role, cycle) for role, cycle, _ in requests], expected)
                self.assertEqual(len(crash["artifacts"]), 1)
                self.assertEqual(len(crash["steps"]), 4)
                self.assertEqual(crash["steps"][-1]["status"], "running")
                self.assertEqual(crash["hard_budget_ledger"]["calls"][-1]["status"], "reserved")
                self.assertIsNotNone(crash["strategy_runs"][0]["pending_investigation"])
                sessions._save(str(path), crash)
                recovered = sessions._recover(sessions._read(str(path), session_id))
                await asyncio.sleep(0)
                self.assertEqual(len(requests), 4)

            profile.verify_saved(recovered)
            self.assertEqual(recovered["status"], "paused")
            self.assertEqual(recovered["artifacts"], crash["artifacts"])
            self.assertEqual(recovered["steps"][:3], crash["steps"][:3])
            step = recovered["steps"][-1]
            self.assertEqual(step["id"], crash["steps"][-1]["id"])
            self.assertEqual(step["status"], "interrupted")
            self.assertEqual(step["attempt_status"], "unknown")
            self.assertEqual(step["iteration_dispatch"], crash["steps"][-1]["iteration_dispatch"])
            self.assertEqual(step["provider_input_audit"]["request_body_sha256"], requests[-1][2])
            ledger = recovered["hard_budget_ledger"]
            prior_calls = crash["hard_budget_ledger"]["calls"]
            self.assertEqual(ledger["calls"][:3], prior_calls[:3])
            uncertain = ledger["calls"][-1]
            self.assertEqual(uncertain["call_id"], step["id"])
            self.assertEqual(uncertain["status"], "unknown")
            self.assertEqual(uncertain["cost_bound_usd"], prior_calls[-1]["cost_bound_usd"])
            self.assertEqual(uncertain["input_token_bound"], prior_calls[-1]["input_token_bound"])
            self.assertGreater(uncertain["cost_bound_usd"], 0)
            self.assertEqual(ledger["blocked_reason"], "Provider call outcome or usage is unknown")
            report = diagnostics(recovered)["hard_budget"]
            self.assertEqual(report["settled_calls"], 3)
            self.assertEqual(report["unknown_calls"], 1)
            self.assertEqual(recovered["calls_used"], 4)
            imported = Path(directory) / "unknown-roundtrip.sigma"
            project_transfer.import_project(
                json.loads(project_transfer.export_project(path)), imported
            )
            restored = sessions._all(str(imported))[0]
            profile.verify_saved(restored)
            self.assertEqual(restored["hard_budget_ledger"], ledger)
            self.assertEqual(restored["source_session_id"], recovered["id"])
            self.assertNotEqual(restored["id"], recovered["id"])
            self.assertNotEqual(restored["project_id"], recovered["project_id"])
            self.assertEqual(restored["project_path"], str(imported.resolve()))
            # Independent import rebinds project/session ownership, but local
            # artifact IDs and the exact scientific contents remain unchanged.
            original = recovered["artifacts"][0]
            copied = restored["artifacts"][0]
            self.assertEqual(len(restored["artifacts"]), 1)
            self.assertEqual(original["project_id"], recovered["project_id"])
            self.assertEqual(original["session_id"], recovered["id"])
            self.assertEqual(copied["project_id"], restored["project_id"])
            self.assertEqual(copied["session_id"], restored["id"])
            self.assertEqual(
                copied,
                {
                    **original,
                    "project_id": restored["project_id"],
                    "session_id": restored["id"],
                },
            )

    async def test_compiled_guide_and_legacy_paired_contract_parity(self):
        """Use the existing real compiler-enabled worker fixture in both contracts."""
        from reference_compiler_integration import verify_compilation

        control = profiles()["paired_control"]
        observations = []
        with TemporaryDirectory() as directory:
            try:
                for version in ("legacy-v1", "paired-v1"):
                    path = Path(directory) / f"compiled-{version}.sigma"
                    with patch.dict(
                        os.environ,
                        {
                            **control.experiment_environment(),
                            "SIGMA_RESEARCH_ITERATION_CONTRACT": version,
                        },
                    ):
                        await verify_compilation(path, multiple_strategies=True)
                    saved = sessions._all(str(path))[0]
                    self.assertEqual(saved["iteration_contract_version"], version)
                    self.assertEqual(len(saved["strategy_runs"]), 2)
                    self.assertEqual(len(saved["artifacts"]), 4)
                    self.assertEqual(saved["calls_used"], 8)
                    stage = saved["reference_compilation"]
                    self.assertEqual(stage["status"], "completed")
                    self.assertEqual(len(stage["attempts"]), 1)
                    self.assertEqual(
                        saved["outcome"]["source_material"]["compilation"]["guidance"],
                        stage["guidance"],
                    )
                    titles = {
                        row["strategy_id"]: row["strategy_title"] for row in saved["strategy_runs"]
                    }
                    outcomes = sorted(
                        (
                            titles[row["strategy_id"]],
                            row["strategy_cycle"],
                            row["claim_or_question"],
                            row["method"],
                            row["coordinator_decision"],
                            row["next_question"],
                        )
                        for row in saved["artifacts"]
                    )
                    observations.append(
                        (
                            stage["guidance"],
                            stage["guidance_sha256"],
                            stage["selected_source_ids"],
                            stage["omitted_source_ids"],
                            stage["token_usage"],
                            outcomes,
                        )
                    )
            finally:
                # wait_for() settles the research worker, but diagnostic writes
                # are independent daemon queues. Drain them before deleting the
                # temporary project, even if a parity assertion fails.
                await asyncio.to_thread(session_log.flush)
        self.assertEqual(observations[0], observations[1])

    async def test_attributable_peer_reopens_after_result_budget_changes(self):
        """Existing known peer identity, actual omission then exact delivered argument."""
        for arm in ("combined_deterministic", "combined_deterministic_v2"):
            with self.subTest(arm=arm):
                await self._exercise_attributable_peer_reopening(arm)

    async def _exercise_attributable_peer_reopening(self, arm):
        async with AsyncExitStack() as cleanup:
            directory = cleanup.enter_context(TemporaryDirectory())
            # Drain independent transcript writes before removing the project.
            cleanup.push_async_callback(asyncio.to_thread, session_log.flush)
            path = Path(directory) / "peer-reopen.sigma"
            view, first, credential, config = await setup(path)
            peer = create_strategy(
                path, "Peer recurrence", "Check the independent recurrence boundary."
            ).project.strategies[-1]
            self.configure(path, cap=3)
            profile = profiles()[arm]
            question = "Check the recurrence boundary using the exact peer argument."
            seen = {}
            target = None
            blocked_fingerprint = None
            session_id = ""

            async def handler(request):
                nonlocal target, blocked_fingerprint
                if str(request.url) != "https://api.openai.com/v1/responses":
                    raise ReplayMismatch("Unexpected provider endpoint")
                payload = json.loads(request.content)
                context = decode_context(payload["input"])
                role = payload["text"]["format"]["name"].removeprefix("research_")
                lane = context["strategy"]["id"]
                cycle = context["cycle"]
                slot = (lane, role, cycle)
                if slot in seen or lane not in {first.id, peer.id}:
                    raise ReplayMismatch("Duplicate or foreign role")
                if role == "skeptic" and (lane, "investigator", cycle) not in seen:
                    raise ReplayMismatch("Unpaired role")
                seen[slot] = (context, hashlib.sha256(request.content).hexdigest())
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                output["next_opportunities"] = []
                output["context_requests"] = []
                if role == "investigator":
                    if lane == peer.id:
                        self.assertEqual(cycle, 1)
                        output["claim"] = "A recurrence boundary has an independent finite test."
                        output["method"] = "Check the recurrence boundary."
                    elif cycle == 2:
                        rows = [
                            row
                            for row in context["other_strategy_evidence"]
                            if row["strategy_id"] == peer.id
                        ]
                        self.assertEqual(len(rows), 1)
                        target = rows[0]["artifact_id"]
                        output["context_requests"] = [{"kind": "peer_artifact", "target": target}]
                    elif cycle == 3:
                        self.assertEqual(context["question"], question)
                        matches = [
                            row
                            for row in context["context_retrieval_results"]
                            if row["target"] == target
                        ]
                        self.assertTrue(matches)
                        self.assertTrue(
                            all(
                                row["dependency_outcome"] == "delivered"
                                and row["source_strategy_id"] == peer.id
                                and row["artifact_id"] == target
                                and row["source_digest"]
                                and row["condition_fingerprint"] != blocked_fingerprint
                                for row in matches
                            )
                        )
                        saved = sessions._read(str(path), session_id)
                        original = next(row for row in saved["artifacts"] if row["id"] == target)
                        delivered = next(
                            row
                            for row in context["other_strategy_evidence"]
                            if row["artifact_id"] == target
                        )
                        self.assertEqual(
                            delivered["investigator_output"], original["investigator_output"]
                        )
                        self.assertEqual(delivered["skeptic_output"], original["skeptic_output"])
                        self.assertEqual(
                            delivered["approval_status"],
                            "peer_work_not_researcher_approved_transfer",
                        )
                else:
                    output["prior_opportunity_outcome"] = None
                    output["next_question"] = ""
                    if lane == first.id and cycle == 1:
                        output["next_question"] = question
                    elif lane == first.id and cycle == 2:
                        matches = [
                            row
                            for row in context["context_retrieval_results"]
                            if row["target"] == target
                        ]
                        self.assertEqual(len(matches), 1)
                        result = matches[0]
                        self.assertEqual(result["status"], "omitted_result_budget")
                        self.assertEqual(result["dependency_outcome"], "budget_or_size")
                        blocked_fingerprint = result["condition_fingerprint"]
                        output["context_requests"] = [{"kind": "peer_artifact", "target": target}]
                        output["next_opportunities"] = [
                            {
                                "mode": "integrate",
                                "question": question,
                                "reason": "The exact peer argument is needed.",
                                "expected_progress": "Check an attributable finite argument.",
                                "dependency_request_id": result["request_id"],
                            }
                        ]
                return httpx.Response(200, json=provider_response(output))

            async def defer_worker(*_args):
                return None

            # Only the bounded peer-result representation is constrained;
            # no authorization, saved digest or hard funding guard is patched.
            with (
                patch.dict(os.environ, profile.experiment_environment()),
                synthetic_transport(credential, config, handler),
            ):
                with patch.object(sessions, "_worker", new=defer_worker):
                    started = await sessions.start_session(
                        str(path),
                        first.id,
                        str(uuid4()),
                        view.project.id,
                        credential["identity"],
                        strategy_ids=[first.id, peer.id],
                    )
                session_id = started["id"]
                with patch.object(research_context_access, "MAX_HISTORY_RESULT_BYTES", 1):
                    worker = asyncio.create_task(sessions._worker(session_id, str(path)))
                    sessions._tasks[session_id] = worker
                    await wait_for(path, session_id)
                    parked = sessions._read(str(path), session_id)
                    self.assertEqual(parked["status"], "paused", parked.get("message"))
                    self.assertEqual(
                        parked["termination_reason_code"], "adaptive_dependencies_parked"
                    )
                    self.assertEqual(len(seen), 6)
                    self.assertEqual(len(parked["artifacts"]), 3)
                    branch = parked["strategy_runs"][0]
                    self.assertEqual(branch["adaptive_schedule"]["state"], "parked")
                    self.assertEqual(
                        branch["adaptive_schedule"]["reopening"]["condition_fingerprint"],
                        blocked_fingerprint,
                    )
                    await sessions.control_session(str(path), session_id, "resume")
                    await wait_for(path, session_id)
                    self.assertEqual(len(seen), 6)
                    self.assertEqual(sessions._read(str(path), session_id)["status"], "paused")
                # Restore the ordinary result representation ceiling. The peer
                # artifact and prior role's accepted lineage remain identical.
                await sessions.control_session(str(path), session_id, "resume")
                await wait_for(path, session_id)
                final = sessions._read(str(path), session_id)

            profile.verify_saved(final)
            self.assertEqual(final["status"], "ended", final.get("message"))
            self.assertEqual(len(seen), 8)
            self.assertEqual(len(final["artifacts"]), 4)
            self.assertEqual(final["artifacts"][:3], parked["artifacts"])
            self.assertEqual(
                final["hard_budget_ledger"]["calls"][:6], parked["hard_budget_ledger"]["calls"]
            )
            self.assertEqual(diagnostics(final)["hard_budget"]["settled_calls"], 8)
            self.assertEqual(diagnostics(final)["hard_budget"]["unknown_calls"], 0)
            self.assertTrue(any(event["kind"] == "iteration.reopened" for event in final["events"]))
            for step in final["steps"]:
                slot = (step["strategy_id"], step["role"], step["cycle"])
                self.assertEqual(step["provider_input_audit"]["request_body_sha256"], seen[slot][1])

    async def test_new_attributable_peer_result_reopens_parked_pair(self):
        """A later accepted peer result, not a guessed ID or another summary, reopens."""
        async with AsyncExitStack() as cleanup:
            directory = cleanup.enter_context(TemporaryDirectory())
            # Drain independent transcript writes even on cancellation or assertion failure.
            cleanup.push_async_callback(asyncio.to_thread, session_log.flush)
            path = Path(directory) / "peer-followup.sigma"
            view, first, credential, config = await setup(path)
            peer = create_strategy(
                path, "Peer recurrence", "Check the independent finite recurrence boundary."
            ).project.strategies[-1]
            self.configure(path, cap=3)
            profile = profiles()["combined_deterministic_v2"]
            question = "Check the finite recurrence boundary with a new peer result."
            peer_question = "Derive a distinct independent finite recurrence consequence."
            seen = {}
            selector = None
            target_id = None
            blocked = None
            crash_images = []
            session_id = ""
            original_save = sessions._save

            def save_then_interrupt(project_path, record):
                original_save(project_path, record)
                if (
                    not crash_images
                    and record["status"] == "running"
                    and len(record["artifacts"]) == 5
                    and record["strategy_runs"][0].get("adaptive_schedule", {}).get("state")
                    == "reopened"
                ):
                    crash_images.append(sessions._read(str(path), record["id"]))
                    raise asyncio.CancelledError

            async def handler(request):
                nonlocal selector, target_id, blocked
                payload = json.loads(request.content)
                context = decode_context(payload["input"])
                role = payload["text"]["format"]["name"].removeprefix("research_")
                lane = context["strategy"]["id"]
                cycle = context["cycle"]
                slot = (lane, role, cycle)
                self.assertIn(lane, (first.id, peer.id))
                self.assertNotIn(slot, seen)
                if role == "skeptic":
                    self.assertIn((lane, "investigator", cycle), seen)
                seen[slot] = hashlib.sha256(request.content).hexdigest()
                output = investigation(cycle) if role == "investigator" else skeptic(cycle)
                output["next_opportunities"] = []
                output["context_requests"] = []
                if role == "investigator":
                    output["claim"] = "A finite recurrence boundary has an independent test."
                    output["method"] = "Check the finite recurrence boundary."
                    if lane == first.id and cycle == 2:
                        anchor = next(
                            row
                            for row in context["other_strategy_evidence"]
                            if row["strategy_id"] == peer.id
                        )
                        selector = "followup:" + anchor["artifact_id"]
                        output["context_requests"] = [{"kind": "peer_artifact", "target": selector}]
                        self.assertIn("followup:", payload["instructions"])
                    elif lane == first.id and cycle == 3:
                        self.assertEqual(context["question"], question)
                        matches = [
                            row
                            for row in context["context_retrieval_results"]
                            if row["target"] == selector
                        ]
                        self.assertTrue(matches)
                        saved = sessions._read(str(path), session_id)
                        new = next(
                            row
                            for row in saved["artifacts"]
                            if row["strategy_id"] == peer.id and row["strategy_cycle"] == 3
                        )
                        self.assertTrue(
                            all(
                                row["dependency_outcome"] == "delivered"
                                and row["artifact_id"] == new["id"]
                                and row["source_strategy_id"] == peer.id
                                and row["source_digest"]
                                for row in matches
                            )
                        )
                        supplied = next(
                            row
                            for row in context["other_strategy_evidence"]
                            if row["artifact_id"] == new["id"]
                        )
                        self.assertEqual(
                            supplied["investigator_output"], new["investigator_output"]
                        )
                        self.assertEqual(supplied["skeptic_output"], new["skeptic_output"])
                        self.assertEqual(
                            supplied["approval_status"],
                            "peer_work_not_researcher_approved_transfer",
                        )
                else:
                    output["prior_opportunity_outcome"] = None
                    output["next_question"] = ""
                    if cycle == 1 or (lane == peer.id and cycle == 2):
                        next_question = peer_question if cycle == 2 else question
                        output["next_question"] = next_question
                        output["next_opportunities"] = [
                            {
                                "mode": "deepen",
                                "question": next_question,
                                "reason": "Independent finite test of the recurrence boundary.",
                                "expected_progress": "Check a distinct finite consequence.",
                                "dependency_request_id": None,
                            }
                        ]
                    elif lane == first.id and cycle == 2:
                        result = next(
                            row
                            for row in context["context_retrieval_results"]
                            if row["target"] == selector
                        )
                        self.assertEqual(result["status"], "peer_followup_unavailable")
                        output["context_requests"] = [{"kind": "peer_artifact", "target": selector}]
                        output["next_opportunities"] = [
                            {
                                "mode": "integrate",
                                "question": question,
                                "reason": "A new attributable peer result is required.",
                                "expected_progress": "Check the related finite argument.",
                                "dependency_request_id": result["request_id"],
                            }
                        ]
                    elif lane == peer.id and cycle == 3:
                        saved = sessions._read(str(path), session_id)
                        blocked = json.loads(json.dumps(saved["strategy_runs"][0]))
                        self.assertEqual(blocked["adaptive_schedule"]["state"], "parked")
                        target = next(
                            row
                            for row in saved["artifacts"]
                            if row["strategy_id"] == first.id and row["strategy_cycle"] == 2
                        )
                        target_id = target["id"]
                        self.assertIn(
                            target_id,
                            [row["artifact_id"] for row in context["other_strategy_evidence"]],
                        )
                        output["cross_strategy_relations"] = [
                            {
                                "strategy_id": first.id,
                                "artifact_id": target_id,
                                "relation": "complements",
                                "rationale": "An independent finite test of the blocked recurrence.",
                            }
                        ]
                return httpx.Response(200, json=provider_response(output))

            async def defer_worker(*_args):
                return None

            with (
                patch.dict(os.environ, profile.experiment_environment()),
                synthetic_transport(credential, config, handler),
                patch.object(sessions, "_save", side_effect=save_then_interrupt),
            ):
                with patch.object(sessions, "_worker", new=defer_worker):
                    started = await sessions.start_session(
                        str(path),
                        first.id,
                        str(uuid4()),
                        view.project.id,
                        credential["identity"],
                        strategy_ids=[first.id, peer.id],
                    )
                session_id = started["id"]
                worker = asyncio.create_task(sessions._worker(session_id, str(path)))
                sessions._tasks[session_id] = worker
                await wait_for(path, session_id)
                observed = sessions._read(str(path), session_id)
                self.assertEqual(
                    len(crash_images),
                    1,
                    (
                        observed["status"],
                        observed.get("message"),
                        list(seen),
                        [
                            (row.get("status"), row.get("reason"), row.get("adaptive_schedule"))
                            for row in observed["strategy_runs"]
                        ],
                    ),
                )
                crash = crash_images[0]
                self.assertEqual(len(seen), 10)
                self.assertIsNotNone(blocked)
                for variant in (
                    "unchanged",
                    "unrelated",
                    "foreign",
                    "retracted",
                    "corrupt",
                    "stale_target",
                    "target_retracted",
                    "duplicate_origin",
                    "stopped",
                ):
                    with self.subTest(variant=variant):
                        changed = json.loads(json.dumps(crash))
                        changed["strategy_runs"][0] = json.loads(json.dumps(blocked))
                        candidate = next(
                            row
                            for row in changed["artifacts"]
                            if row["strategy_id"] == peer.id and row["strategy_cycle"] == 3
                        )
                        if variant == "unchanged":
                            changed["artifacts"].remove(candidate)
                        elif variant == "unrelated":
                            candidate["skeptic_output"]["cross_strategy_relations"] = []
                        elif variant == "foreign":
                            candidate["project_id"] = str(uuid4())
                        elif variant == "retracted":
                            candidate["retracted_by_artifact_ids"] = [str(uuid4())]
                        elif variant == "corrupt":
                            step = next(
                                row
                                for row in changed["steps"]
                                if row["id"] == candidate["iteration_checkpoint"]["skeptic_step_id"]
                            )
                            step["provider_input_audit"]["request_body_compressed"] = "invalid"
                        elif variant in ("stale_target", "target_retracted", "duplicate_origin"):
                            target = next(
                                row for row in changed["artifacts"] if row["id"] == target_id
                            )
                            if variant == "stale_target":
                                target["investigator_output"]["claim"] += " Changed."
                            elif variant == "target_retracted":
                                target["skeptic_output"]["objective_retracted"] = True
                            else:
                                origin = next(
                                    row
                                    for row in changed["steps"]
                                    if row["id"]
                                    == target["iteration_checkpoint"]["skeptic_step_id"]
                                )
                                changed["steps"].append({**origin, "id": str(uuid4())})
                        else:
                            changed["status"] = "stopped"
                        sessions._reconsider_parked_strategies(changed)
                        self.assertEqual(
                            changed["strategy_runs"][0]["adaptive_schedule"]["state"], "parked"
                        )
                original_save(str(path), crash)
                recovered = sessions._recover(sessions._read(str(path), session_id))
                self.assertEqual(recovered["status"], "paused")
                self.assertEqual(recovered["hard_budget_ledger"], crash["hard_budget_ledger"])
                await sessions.control_session(str(path), session_id, "resume")
                await wait_for(path, session_id)
                final = sessions._read(str(path), session_id)

            profile.verify_saved(final)
            self.assertEqual(final["status"], "ended", final.get("message"))
            self.assertEqual(len(seen), 12)
            self.assertEqual(len(final["artifacts"]), 6)
            self.assertEqual(final["artifacts"][:5], crash["artifacts"])
            self.assertEqual(
                final["hard_budget_ledger"]["calls"][:10],
                crash["hard_budget_ledger"]["calls"],
            )
            self.assertEqual(diagnostics(final)["hard_budget"]["settled_calls"], 12)
            self.assertEqual(diagnostics(final)["hard_budget"]["unknown_calls"], 0)
            for step in final["steps"]:
                slot = (step["strategy_id"], step["role"], step["cycle"])
                self.assertEqual(step["provider_input_audit"]["request_body_sha256"], seen[slot])


async def create_parked_browser_fixture(path):
    """Create a genuinely parked project with offline HTTP for real browser verification."""
    view, strategy, credential, config = await setup(path)
    configure_role_only(path)
    profile = profiles()["combined_deterministic"]
    request_spec = {"kind": "historical_artifact", "target": "missing-browser-source"}
    question = "Check the unavailable source against the finite boundary."
    seen = []

    async def handler(request):
        if str(request.url) != "https://api.openai.com/v1/responses":
            raise ReplayMismatch("Unexpected provider endpoint")
        payload = json.loads(request.content)
        role = payload["text"]["format"]["name"].removeprefix("research_")
        context = decode_context(payload["input"])
        if context["cycle"] != 1 or context["strategy"]["id"] != strategy.id:
            raise ReplayMismatch("Unexpected role slot")
        seen.append(role)
        output = investigation(1) if role == "investigator" else skeptic(1)
        output["next_opportunities"] = []
        output["context_requests"] = [request_spec]
        if role == "skeptic":
            result = next(
                row
                for row in context["context_retrieval_results"]
                if row["target"] == request_spec["target"]
            )
            assert result["dependency_outcome"] != "delivered"
            output["next_question"] = question
            output["prior_opportunity_outcome"] = None
            output["next_opportunities"] = [
                {
                    "mode": "acquire",
                    "question": question,
                    "reason": "The source is necessary for this test.",
                    "expected_progress": "An attributable finite check.",
                    "dependency_request_id": result["request_id"],
                }
            ]
        return httpx.Response(200, json=provider_response(output))

    with (
        patch.dict(os.environ, profile.experiment_environment()),
        synthetic_transport(credential, config, handler),
    ):
        started = await sessions.start_session(
            str(path), strategy.id, str(uuid4()), view.project.id, credential["identity"]
        )
        await wait_for(path, started["id"])
        saved = sessions._read(str(path), started["id"])
    profile.verify_saved(saved)
    assert seen == ["investigator", "skeptic"]
    assert saved["status"] == "paused"
    assert saved["termination_reason_code"] == "adaptive_dependencies_parked"
    assert len(saved["artifacts"]) == 1
    assert saved["calls_used"] == 2 and saved["call_limit"] == 6
    return saved["id"]


if __name__ == "__main__":
    unittest.main()
