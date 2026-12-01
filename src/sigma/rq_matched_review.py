"""Private, passive review transport for matched production records.

Use the existing independent rubric and scientific projection. All imports
rebuild from trusted local records; the administrator keeps the registration
and reviewer identities independently. No live execution, automatic review,
or claim that a digest authenticates the custodian or human reviewer.
"""

from __future__ import annotations

import hashlib
from copy import deepcopy
from datetime import datetime
from statistics import mean, stdev
from typing import Any

from sigma import rq_benchmarks as rq
from sigma import rq_case_adjudication as adjudication
from sigma import rq_case_oracles as oracles
from sigma import rq_experiment_packets as packets
from sigma.rq_matched_runs import (
    account_experiment_usage,
    bind_registered_run,
    bind_saved_run,
    saved_response_identities,
)

VERSION = "rq-matched-review-v1"
_SCIENTIFIC_ADDITIONS = frozenset(
    (
        "proof_obligations",
        "remaining_obligations",
        "unresolved_objections",
        "assumptions_reviewed",
        "solution_claim",
        "objective_retracted",
        "retracted_cross_strategy_source_artifact_ids",
        "retracted_by_artifact_ids",
    )
)


def _scientific_role(value: Any) -> dict[str, Any]:
    projected = packets._role_output(value)
    if isinstance(value, dict):
        projected.update(
            {
                key: packets._scientific(item)
                for key, item in value.items()
                if key in _SCIENTIFIC_ADDITIONS
            }
        )
    return projected


def make_packet(
    protocol: dict[str, Any],
    *,
    expected_protocol_sha256: str,
    arm: str,
    seed: int,
    admission: dict[str, Any],
    result: dict[str, Any],
) -> dict[str, Any]:
    run = bind_saved_run(
        protocol,
        expected_protocol_sha256=expected_protocol_sha256,
        arm=arm,
        seed=seed,
        admission=admission,
        result=result,
    )
    return _project_packet(run, protocol["reviewer_seed"], admission, result)


def make_registered_fixture_packet(
    *,
    reviewer_seed: int,
    admission: dict[str, Any],
    result: dict[str, Any],
    binding_inputs: dict[str, Any],
) -> dict[str, Any]:
    """Rebuild the actual V4 mock binding; never upgrade it to live eligibility."""
    if type(reviewer_seed) is not int:
        raise ValueError("Expected independently frozen reviewer seed")
    run = bind_registered_run(admission=admission, result=result, **binding_inputs)
    # Retain a commitment to the complete validated run, not its operational
    # accounting, call identifiers, or potentially sensitive diagnostics.
    accounting = run["registered_accounting"]
    commitment = {
        "mode": "mock_fixture_only",
        "sha256": run["sha256"],
        "slot_sha256": rq.freeze(run["pilot_slot_id"]),
        "run_id_sha256": rq.freeze(run["run_id"]),
        "saved_output_sha256": accounting["saved_output_sha256"],
        "usage": {"reported_total_tokens": accounting["usage"]["reported_total_tokens"]},
    }
    return _project_packet(commitment, reviewer_seed, admission, result)


def _project_packet(
    run: dict[str, Any],
    reviewer_seed: int,
    admission: dict[str, Any],
    result: dict[str, Any],
) -> dict[str, Any]:
    # Opaque identifier and randomized packet order use a separate private
    # reviewer seed. This is blinding, not an authenticated identity.
    blind_id = hashlib.sha256(f"{reviewer_seed}:{run['sha256']}".encode()).hexdigest()
    rq.replay_output(result)  # Reject ambiguous evidence identities.
    findings = [
        {
            "id": row["id"],
            "scientific": {
                key: (
                    _scientific_role(value)
                    if key in ("investigator_output", "skeptic_output")
                    else packets._scientific(value)
                )
                for key, value in row.items()
                if key in packets._ARTIFACT_FIELDS or key in _SCIENTIFIC_ADDITIONS
            },
        }
        for row in result["artifacts"]
    ]
    evidence = [
        {"id": row["id"], "role": row["role"], "scientific": _scientific_role(row["output"])}
        for row in result["steps"]
        if row.get("status") == "completed"
        and row.get("role") in ("investigator", "skeptic")
        and isinstance(row.get("output"), dict)
    ]
    packet = {
        "version": VERSION,
        "blind_id": blind_id,
        "objective": admission["problem"],
        "desired_outcomes": packets._scientific(admission.get("desired_outcomes")),
        "source_material": packets._scientific(admission.get("research_method_sources", {})),
        "starting_findings": packets._scientific(admission.get("prior_session_findings", [])),
        "starting_evidence": packets._scientific(admission.get("uploaded_project_evidence", [])),
        "starting_obligations": packets._scientific(admission.get("prior_session_obligations", [])),
        "findings": findings,
        "accepted_role_evidence": evidence,
        "rubric": rq.RUBRIC_VERSION,
        "review_status": "awaiting_independent_human_review",
    }
    packets._bounded(packet)
    binding = {
        "version": VERSION,
        "run": run,
        "packet_sha256": rq.freeze(packet),
    }
    packets._bounded(binding)
    return {"packet": packet, "private_binding": binding}


def bind_review(
    envelope: dict[str, Any],
    assessments: list[dict[str, Any]],
    *,
    reviewer_packet_sha256: str,
    reviewer_id: str,
    protocol: dict[str, Any],
    expected_protocol_sha256: str,
    admission: dict[str, Any],
    result: dict[str, Any],
) -> dict[str, Any]:
    """Rebuild exact visible material and recompute rubric, never import scores."""
    run = envelope["private_binding"]["run"]
    expected = make_packet(
        protocol,
        expected_protocol_sha256=expected_protocol_sha256,
        arm=run["arm"],
        seed=run["seed"],
        admission=admission,
        result=result,
    )
    return _evaluate_bound_review(
        expected, envelope, assessments, reviewer_packet_sha256, reviewer_id
    )


def bind_registered_fixture_review(
    envelope: dict[str, Any],
    assessments: list[dict[str, Any]],
    *,
    reviewer_packet_sha256: str,
    reviewer_id: str,
    reviewer_seed: int,
    admission: dict[str, Any],
    result: dict[str, Any],
    binding_inputs: dict[str, Any],
) -> dict[str, Any]:
    expected = make_registered_fixture_packet(
        reviewer_seed=reviewer_seed,
        admission=admission,
        result=result,
        binding_inputs=binding_inputs,
    )
    return _evaluate_bound_review(
        expected, envelope, assessments, reviewer_packet_sha256, reviewer_id
    )


def _evaluate_bound_review(
    expected: dict[str, Any],
    envelope: dict[str, Any],
    assessments: list[dict[str, Any]],
    reviewer_packet_sha256: str,
    reviewer_id: str,
) -> dict[str, Any]:
    if (
        expected != envelope
        or reviewer_packet_sha256 != expected["private_binding"]["packet_sha256"]
    ):
        raise ValueError("Changed packet or saved output")
    if not isinstance(reviewer_id, str) or not reviewer_id.strip():
        raise ValueError("An independent human reviewer identity is required")
    run = expected["private_binding"]["run"]
    usage = run["usage"]
    packet = expected["packet"]
    findings = {row["id"] for row in packet["findings"]}
    evidence = findings | {row["id"] for row in packet["accepted_role_evidence"]}
    if not isinstance(assessments, list):
        raise TypeError("Expected explicit independent assessments")
    for row in assessments:
        if (
            not rq._assessment(row, evidence)
            or row.get("reviewer_kind") != "human"
            or row.get("reviewer_id") != reviewer_id
            or row.get("finding_id") not in findings
            or row.get("reviewed_packet_sha256") != reviewer_packet_sha256
        ):
            raise ValueError("Assessment is not bound to visible evidence and reviewer")
    evaluation = rq.evaluate(
        assessments,
        finding_ids=findings,
        evidence_ids=evidence,
        total_tokens=usage["reported_total_tokens"],
    )
    body = {
        "version": VERSION,
        "run_sha256": run["sha256"],
        "reviewer_id": reviewer_id,
        "packet_sha256": reviewer_packet_sha256,
        "evaluation": evaluation,
    }
    packets._bounded(body)
    return {**body, "sha256": rq.freeze(body)}


def ordered_packets(envelopes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Administrator exports only visible packets, not private arm bindings."""
    visible = [deepcopy(row["packet"]) for row in envelopes]
    if len({row["blind_id"] for row in visible}) != len(visible):
        raise ValueError("Duplicate blinded packet")
    for packet in visible:
        packets._bounded(packet)
    return sorted(visible, key=lambda row: row["blind_id"])


def registered_fixture_export(
    trials: list[dict[str, Any]], *, reviewer_seed: int
) -> list[dict[str, Any]]:
    """Rebuild all supplied registered fixture envelopes; return visible packets only."""
    if not isinstance(trials, list) or not trials:
        raise ValueError("Expected registered fixture trials")
    slots: set[str] = set()
    runs: set[str] = set()
    outputs: set[str] = set()
    envelopes = []
    for trial in trials:
        rebuilt = make_registered_fixture_packet(
            reviewer_seed=reviewer_seed,
            admission=trial["admission"],
            result=trial["result"],
            binding_inputs=trial["binding_inputs"],
        )
        if rebuilt != trial["envelope"]:
            raise ValueError("Changed registered fixture packet")
        run = rebuilt["private_binding"]["run"]
        slot = run["slot_sha256"]
        run_id = run["run_id_sha256"]
        output = run["saved_output_sha256"]
        if slot in slots or run_id in runs or output in outputs:
            raise ValueError("Duplicate registered fixture trial")
        slots.add(slot)
        runs.add(run_id)
        outputs.add(output)
        envelopes.append(rebuilt)
    return ordered_packets(envelopes)


def fixture_agreement(
    *,
    envelope: dict[str, Any],
    reviews: list[dict[str, Any]],
    expected_reviewer_ids: list[str],
    reviewer_seed: int,
    admission: dict[str, Any],
    result: dict[str, Any],
    binding_inputs: dict[str, Any],
) -> dict[str, Any]:
    """Compare two independently bound rubric reviews; missing is never agreement."""
    if (
        len(expected_reviewer_ids) != 2
        or any(not isinstance(value, str) or not value.strip() for value in expected_reviewer_ids)
        or len(set(expected_reviewer_ids)) != 2
        or len(reviews) != 2
        or [row["reviewer_id"] for row in reviews] != expected_reviewer_ids
    ):
        raise ValueError("Expected two preassigned distinct reviewers")
    bound = [
        bind_registered_fixture_review(
            envelope,
            row["assessments"],
            reviewer_packet_sha256=row["reviewer_packet_sha256"],
            reviewer_id=row["reviewer_id"],
            reviewer_seed=reviewer_seed,
            admission=admission,
            result=result,
            binding_inputs=binding_inputs,
        )
        for row in reviews
    ]
    fields = ("kind", "rigor", "importance", "alignment")
    maps = []
    for review in bound:
        observations = review["evaluation"]["review_observations"]
        indexed = {row["finding_id"]: row for row in observations}
        if len(indexed) != len(observations):
            raise ValueError("Duplicate reviewer finding")
        maps.append(indexed)
    agreed = disagreed = missing = 0
    discrepancies = []
    for finding in envelope["packet"]["findings"]:
        identifier = finding["id"]
        left, right = (mapping.get(identifier) for mapping in maps)
        for field in fields:
            a = left.get(field) if left is not None else None
            b = right.get(field) if right is not None else None
            if a is None or b is None or "unknown" in (a, b):
                missing += 1
            elif a == b:
                agreed += 1
            else:
                disagreed += 1
                discrepancies.append({"finding_id": identifier, "field": field})
    comparable = agreed + disagreed
    return {
        "version": "rq-fixture-review-agreement-v1",
        "blind_id": envelope["packet"]["blind_id"],
        "packet_sha256": envelope["private_binding"]["packet_sha256"],
        "agreed": agreed,
        "disagreed": disagreed,
        "missing_or_unknown": missing,
        "raw_agreement": agreed / comparable if comparable else None,
        "discrepancies": discrepancies,
        "reviewer_identity_authenticated": False,
        "empirical_eligible": False,
    }


def compare_runs(
    protocol: dict[str, Any],
    expected_protocol_sha256: str,
    trials: list[dict[str, Any]],
    *,
    case: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Recompute every review against local records; retain all planned slots.

    Missing/failed arms stay in the inventory. No outcome-based exclusion.
    Distinct contribution adjudication beyond the existing qualitative rubric,
    independent reviewer verification and genuine trial eligibility remain open.
    """
    if (
        protocol["sha256"] != expected_protocol_sha256
        or rq.freeze({key: value for key, value in protocol.items() if key != "sha256"})
        != expected_protocol_sha256
    ):
        raise ValueError("Changed protocol")
    general_case = case is not None and case.get("version") == adjudication.VERSION
    if case is not None:
        if general_case:
            adjudication.validate_case(case, protocol)
        else:
            oracles.validate_case(case)
            if case["sha256"] != protocol["case_sha256"]:
                raise ValueError("Scientific case differs from registered protocol")
    slots = {(arm, seed) for arm in protocol["arms"] for seed in protocol["seeds"]}
    observed: dict[tuple[str, int], dict[str, Any]] = {}
    run_ids: set[str] = set()
    output_digests: set[str] = set()
    external_ids: set[str] = set()
    external_receipts: set[str] = set()
    external_receipt_ids: set[str] = set()
    session_ids: set[str] = set()
    saved_receipt_ids: set[str] = set()
    saved_receipt_inventory_complete = True
    for trial in trials:
        for row in trial["result"]["hard_budget_ledger"]["calls"]:
            identifier = row["call_id"]
            if identifier in session_ids:
                raise ValueError("Saved session call ID reused across trials")
            session_ids.add(identifier)
        identities, complete = saved_response_identities(trial["result"])
        if identities.intersection(saved_receipt_ids):
            raise ValueError("Saved provider receipt reused across trials")
        saved_receipt_ids.update(identities)
        saved_receipt_inventory_complete = saved_receipt_inventory_complete and complete
    for trial in trials:
        envelope = trial["envelope"]
        run = envelope["private_binding"]["run"]
        slot = (run["arm"], run["seed"])
        if (
            slot not in slots
            or slot in observed
            or run["run_id"] in run_ids
            or run["saved_output_sha256"] in output_digests
        ):
            raise ValueError("Duplicate or unregistered trial")
        review = bind_review(
            envelope,
            trial["assessments"],
            reviewer_packet_sha256=trial["reviewer_packet_sha256"],
            reviewer_id=trial["reviewer_id"],
            protocol=protocol,
            expected_protocol_sha256=expected_protocol_sha256,
            admission=trial["admission"],
            result=trial["result"],
        )
        run_ids.add(run["run_id"])
        output_digests.add(run["saved_output_sha256"])
        accounting = account_experiment_usage(
            trial["result"],
            run,
            packet_sha256=trial["reviewer_packet_sha256"],
            review_sha256=review["sha256"],
            recorded=trial.get("recorded_overhead"),
            expected_sha256=trial.get("expected_overhead_sha256"),
        )
        ids = set(accounting.pop("external_call_ids"))
        receipts = set(accounting.pop("external_receipt_sha256s"))
        receipt_ids = set(accounting.pop("external_receipt_identity_sha256s"))
        if (
            ids.intersection(session_ids | external_ids)
            or receipts.intersection(external_receipts)
            or receipt_ids.intersection(external_receipt_ids | saved_receipt_ids)
        ):
            raise ValueError("External call or receipt reused across trials")
        external_ids.update(ids)
        external_receipts.update(receipts)
        external_receipt_ids.update(receipt_ids)
        accounting["all_saved_response_identity_inventories_complete"] = (
            saved_receipt_inventory_complete
        )
        if not saved_receipt_inventory_complete:
            accounting["recorded_experiment_inventory_complete"] = False
        evaluation = review["evaluation"]
        reviewed_count = (
            evaluation["material_supported_objective_contributions"]
            if evaluation["assessment_complete"]
            else None
        )
        # The existing rubric supplies novelty, significance and alignment.
        # A passed finite certificate supplies only validity and an identity
        # for deduplication. Neither replaces the other.
        qualifying_ids = [
            row["finding_id"]
            for row in evaluation["evidence"]
            if row["kind"] in ("new", "refinement", "correction")
            and row["rigor"] == "supported"
            and row["importance"] == "material"
            and row["alignment"] == "objective"
        ]
        count = None
        meaningful_times: list[float] = []
        verification_status: dict[str, str] = {}
        general_result = None
        if case is not None and general_case:
            if trial["admission"]["problem"] != case["objective"]:
                raise ValueError("General case objective differs from admission")
            general_result = adjudication.adjudicate(case, trial["result"], review)
        elif case is not None:
            for identifier in evaluation["finding_ids"]:
                verification = oracles.assess_saved_finding(case, trial["result"], identifier)
                verification_status[identifier] = verification["status"]
            if evaluation["assessment_complete"]:
                keys = oracles.distinct_supported_subresults(case, trial["result"], qualifying_ids)
                count = len(keys)
                for finding in trial["result"]["artifacts"]:
                    identifier = finding["id"]
                    if (
                        identifier not in qualifying_ids
                        or verification_status[identifier] != "passed"
                    ):
                        continue
                    try:
                        started = datetime.fromisoformat(trial["admission"]["started_at"])
                        committed = datetime.fromisoformat(finding["created_at"])
                        if (
                            started.tzinfo is not None
                            and committed.tzinfo is not None
                            and committed >= started
                        ):
                            meaningful_times.append((committed - started).total_seconds())
                    except (KeyError, TypeError, ValueError):
                        continue
        usage = run["usage"]
        tokens, cost = usage["reported_total_tokens"], usage["accounted_equivalent_cost_usd"]
        eligible = (
            not accounting["treatment_budget_exceeded"]
            and run["wall_cap_verified"]
            and run["dispatch_output_cap_verified"]
            and run["status"] in ("ended", "completed")
            and count is not None
            and tokens is not None
            and cost is not None
        )
        observed[slot] = {
            "status": run["status"],
            "budget_exceeded": run["budget_exceeded"],
            "reviewed_contributions": reviewed_count,
            "comparable_session": eligible,
            "comparable_distinct_advances": count if eligible else None,
            "distinct_verified_advances": count,
            "general_rq_advance_count": (
                general_result["distinct_expert_adjudicated_advances"]
                if general_result is not None
                else None
            ),
            **({"general_case_adjudication": general_result} if general_result is not None else {}),
            "certificate_inventory_complete": (
                bool(verification_status)
                and all(
                    status in ("passed", "failed", "retracted")
                    for status in verification_status.values()
                )
            ),
            "certificate_status_by_finding": verification_status,
            "dimensions": evaluation["dimensions"],
            "usage": usage,
            "wire_diagnostics": run["wire_diagnostics"],
            "process_diagnostics": run["process_diagnostics"],
            "dispatch_output_cap_verified": run["dispatch_output_cap_verified"],
            "first_verified_material_advance_seconds": (
                min(meaningful_times) if meaningful_times else None
            ),
            "review_and_synthesis_usage": (
                {
                    purpose: accounting["external_by_purpose"][purpose]
                    for purpose in ("synthesis", "independent_review")
                }
                if trial.get("recorded_overhead") is not None
                else None
            ),
            "experiment_accounting": accounting,
            "total_experiment_usage_complete": accounting["total_experiment_usage_complete"],
            "descriptive_session_per_million_tokens": count * 1_000_000 / tokens
            if count is not None and tokens
            else None,
            "per_million_tokens": count * 1_000_000 / tokens
            if count is not None and eligible and tokens
            else None,
            "per_accounted_dollar": count / cost
            if count is not None and eligible and cost
            else None,
        }
    rows = [
        {"arm": arm, "seed": seed, **observed.get((arm, seed), {"status": "missing"})}
        for arm, seed in sorted(slots)
    ]
    comparisons = []
    baseline = "paired_control"
    if baseline in protocol["arms"]:
        for arm in protocol["arms"]:
            if arm == baseline:
                continue
            for metric in (
                "comparable_distinct_advances",
                "per_million_tokens",
                "per_accounted_dollar",
            ):
                deltas = []
                for seed in protocol["seeds"]:
                    left = observed.get((baseline, seed), {}).get(metric)
                    right = observed.get((arm, seed), {}).get(metric)
                    if left is not None and right is not None:
                        deltas.append(right - left)
                comparisons.append(
                    {
                        "arm": arm,
                        "metric": metric,
                        "available_pairs": len(deltas),
                        "complete_pairs_only": True,
                        "planned_pairs": len(protocol["seeds"]),
                        "mean_delta": mean(deltas) if deltas else None,
                        "sample_stddev": stdev(deltas) if len(deltas) > 1 else None,
                    }
                )
    return {
        "protocol_sha256": expected_protocol_sha256,
        "runs": rows,
        "comparisons": comparisons,
        "confirmatory_eligible": False,
        "qualification": (
            "Rates use only reconciled saved session usage, not total experiment cost. "
            "External overhead is separately reported when recorded; combined enforcement and "
            "custody remain unverified. Offline finite certificates do not establish "
            "general scientific validity or independently measured live RQ effect. "
            "Only complete cap-verified session pairs contribute to deltas; "
            "finite certificate counts are not general research quality."
            + (
                " General expert-adjudicated counts are descriptive only; no primary "
                "rate or comparable count is established for general cases."
                if general_case
                else ""
            )
        ),
    }
